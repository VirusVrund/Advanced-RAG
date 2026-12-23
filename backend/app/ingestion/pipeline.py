"""Run an existing ingestion job through the document or repository pipeline.

The caller supplies a dedicated session and an authenticated owner ID. This
module does not schedule jobs or expose an HTTP interface.
"""

import hashlib
import logging
import os
from dataclasses import dataclass
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.embeddings.embedding_service import embed_chunks
from app.embeddings.vector_store import VectorStore
from app.ingestion.code.chunker import chunk_code
from app.ingestion.code.file_discovery import discover_repository_files
from app.ingestion.code.parser import parse_source
from app.ingestion.code.text_chunker import chunk_repository_text
from app.ingestion.documents.chunker import chunk_content_units
from app.ingestion.documents.extractor import extract_document
from app.ingestion.documents.preprocessor import preprocess_extracted_content
from app.models.ingestion_job import IngestionJob
from app.models.project import Project
from app.services.github_service import (
    _get_stored_repository_directory,
    find_stored_repository_reference,
)
from app.services.ingestion_service import (
    IngestionJobNotFoundError,
    _lock_job_and_project,
    _validate_project_source,
    complete_ingestion_job,
    fail_ingestion_job,
    start_ingestion_job,
    update_ingestion_progress,
)
from app.services.storage_service import get_project_file_path
from app.services.project_lifecycle import project_activity

logger = logging.getLogger(__name__)


class IngestionPipelineError(RuntimeError):
    """The ingestion pipeline could not safely run or complete a job."""


@dataclass(frozen=True)
class IngestionPipelineResult:
    job_id: UUID
    total_files: int
    processed_files: int
    generated_chunks: int
    stored_chunks: int


@dataclass(frozen=True)
class _Source:
    user_id: UUID
    project_id: UUID
    mode: str
    source_type: str
    location: str
    revision: str | None
    retry: bool


def _claim_job(db: Session, job_id: UUID, user_id: UUID) -> _Source:
    """Serialize with source changes and other workers before starting the job."""
    try:
        project, job = _lock_job_and_project(db, job_id)
        if project.user_id != user_id:
            raise IngestionJobNotFoundError("Ingestion job not found.")
        if job.status != "queued":
            raise IngestionPipelineError("Only a queued job can be started.")
        previous = db.scalars(
            select(IngestionJob.status).where(
                IngestionJob.project_id == project.id,
                IngestionJob.id != job.id,
            )
        ).all()
        if job.kind != "initial" or project.active_generation is not None or "completed" in previous or project.status == "ready":
            raise IngestionPipelineError("A successfully indexed project cannot be ingested again.")
        if any(status in {"queued", "processing"} for status in previous):
            raise IngestionPipelineError("Another ingestion job is active for this project.")
        source = _Source(project.user_id, project.id, project.mode, project.source_type,
                         project.source_location, project.source_revision, "failed" in previous)
        start_ingestion_job(db, job_id)
        # The service refresh opens a new read transaction after its commit.
        db.rollback()
        return source
    except Exception:
        db.rollback()
        raise


def _batch_size() -> int:
    try:
        size = int(os.getenv("EMBEDDING_BATCH_SIZE", "4"))
    except ValueError as exc:
        raise IngestionPipelineError("Invalid embedding batch size.") from exc
    if size <= 0:
        raise IngestionPipelineError("Invalid embedding batch size.")
    return size


def document_chunks(document):
    extracted = extract_document(document, source_root=document.parent)
    cleaned = preprocess_extracted_content(extracted)
    if cleaned.replacement_character_reports:
        logger.warning("Document contains Unicode replacement characters.")
    chunks = chunk_content_units(cleaned.content_units)
    return chunks


def repository_chunks(repository, file):
    # Discovery provides repository-relative paths. Recheck containment and
    # symlinks before reading in case the filesystem changed after discovery.
    relative = PurePosixPath(file.file_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise IngestionPipelineError("Invalid discovered file path.")
    path = repository.joinpath(*relative.parts)
    if any(repository.joinpath(*relative.parts[:i]).is_symlink()
           for i in range(1, len(relative.parts) + 1)):
        raise IngestionPipelineError("A repository file became a symbolic link.")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(repository.resolve()) or not resolved.is_file():
        raise IngestionPipelineError("A repository file is outside managed storage.")
    content = resolved.read_bytes()
    if file.file_category == "source_code":
        chunks = chunk_code(parse_source(file, content))
    else:
        chunks = chunk_repository_text(file, content)
    return chunks


def run_ingestion_pipeline(
    db: Session, job_id: UUID, *, user_id: UUID,
    vector_store: VectorStore | None = None,
) -> IngestionPipelineResult:
    """Run initial ingestion or a failed-job retry using a dedicated DB session.

    Source and ownership are loaded from the database under a project lock.
    Generated/stored counts are returned on success and are not persisted.
    """
    if not isinstance(user_id, UUID) or not isinstance(job_id, UUID):
        raise ValueError("user_id and job_id must be UUID objects.")
    project_id = db.scalar(select(IngestionJob.project_id).where(IngestionJob.id == job_id))
    db.rollback()
    if project_id is None:
        raise IngestionJobNotFoundError("Ingestion job not found.")
    with project_activity(user_id, project_id, wait=True):
        source = _claim_job(db, job_id, user_id)
        return _index_source(db, job_id, source, vector_store)


def _index_source(db: Session, job_id: UUID, source: _Source, vector_store: VectorStore | None) -> IngestionPipelineResult:
    store = vector_store
    cleanup_allowed = False
    completion_attempted = False
    generated = stored = processed = 0
    total_files = 0
    try:
        size = _batch_size()
        if store is None:
            store = VectorStore()
        existing = store.count_project_chunks(user_id=source.user_id, project_id=source.project_id)
        if existing and not source.retry:
            raise IngestionPipelineError("Existing project vectors cannot be overwritten by initial ingestion.")
        cleanup_allowed = True
        if existing:
            store.delete_project_chunks(user_id=source.user_id, project_id=source.project_id)

        project = db.get(Project, source.project_id)
        if project is None or project.user_id != source.user_id:
            raise IngestionPipelineError("Project is no longer available.")
        _validate_project_source(project)
        db.rollback()

        revision = source.revision
        if source.mode == "documentation":
            filename = source.location.rsplit("/", 1)[-1]
            document = get_project_file_path(source.user_id, source.project_id, filename)
            revision = hashlib.sha256(document.read_bytes()).hexdigest()
            total_files = 1
            files = [None]
        else:
            reference = find_stored_repository_reference(source.user_id, source.project_id)
            repository = _get_stored_repository_directory(source.user_id, source.project_id, reference)
            files = discover_repository_files(repository)
            total_files = len(files)
        update_ingestion_progress(db, job_id, total_files, 0)
        db.rollback()

        for file in files:
            chunks = document_chunks(document) if file is None else repository_chunks(repository, file)

            digest = hashlib.sha256((repository / file.file_path).read_bytes()).hexdigest() if file else None
            generated += len(chunks)
            for offset in range(0, len(chunks), size):
                embedded = embed_chunks(chunks[offset:offset + size])
                store.upsert_chunks(
                    embedded, user_id=source.user_id, project_id=source.project_id,
                    mode=source.mode, source_type=source.source_type,
                    source_revision=revision, file_digest=digest, file_chunk_count=len(chunks),
                )
                stored += len(embedded)
            processed += 1
            update_ingestion_progress(db, job_id, total_files, processed)
            db.rollback()

        if not generated or stored != generated:
            raise IngestionPipelineError("Source produced no indexable chunks.")
        if store.count_project_chunks(user_id=source.user_id, project_id=source.project_id) != stored:
            raise IngestionPipelineError("Stored chunk count does not match generated chunks.")
        completion_attempted = True
        complete_ingestion_job(db, job_id, revision=revision)
        db.rollback()
        return IngestionPipelineResult(job_id, total_files, processed, generated, stored)
    except Exception as exc:
        db.rollback()
        if completion_attempted:
            # A commit can succeed even if its acknowledgement or refresh fails.
            # Never delete vectors until the persisted outcome is known.
            try:
                persisted_status = db.scalar(
                    select(IngestionJob.status).where(IngestionJob.id == job_id)
                )
                db.rollback()
            except Exception:
                db.rollback()
                logger.exception("Could not determine completion outcome for job %s.", job_id)
                raise IngestionPipelineError(
                    "Ingestion completion outcome is unknown; manual inspection is required."
                ) from exc
            if persisted_status == "completed":
                return IngestionPipelineResult(job_id, total_files, processed, generated, stored)
            if persisted_status != "processing":
                raise IngestionPipelineError(
                    "Ingestion job state changed; manual inspection is required."
                ) from exc
        logger.exception("Ingestion failed for job %s.", job_id)
        if cleanup_allowed and store is not None:
            try:
                store.delete_project_chunks(user_id=source.user_id, project_id=source.project_id)
            except Exception:
                logger.exception("Partial vector cleanup failed for job %s.", job_id)
        try:
            fail_ingestion_job(db, job_id, "Ingestion failed. Check server logs for details.")
            db.rollback()
        except Exception:
            db.rollback()
            logger.exception("Could not mark ingestion job %s as failed.", job_id)
        raise IngestionPipelineError("Ingestion failed. Check server logs for details.") from exc

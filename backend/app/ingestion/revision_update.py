"""Build an isolated index generation and publish its SQL pointer after verification."""
import hashlib
import logging
import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import select, update

from app.core.database import SessionLocal
from app.embeddings.embedding_service import embed_chunks
from app.embeddings.vector_store import VectorStore
from app.ingestion.code.file_discovery import discover_repository_files
from app.ingestion.pipeline import _batch_size, document_chunks, repository_chunks
from app.models.ingestion_job import IngestionJob
from app.models.project import Project
from app.retrieval.sparse_retriever import invalidate_project
from app.services.github_service import (
    _get_clone_timeout, _git_environment, clone_public_repository,
    GitHubStoredRepositoryError, find_stored_repository_reference, get_remote_default_branch_commit,
)
from app.services.project_lifecycle import ProjectBusyError, project_activity
from app.services.project_service import get_project
from app.services.storage_service import (
    create_project_storage_directory, delete_project_file, delete_source_directory,
    get_project_file_path, StoredFileNotFoundError,
)

logger = logging.getLogger(__name__)
ACTIVE = ("queued", "processing")


def ready_project(db, owner, project_id, mode, *, lock=False):
    project = get_project(db, owner, project_id, lock=lock)
    if project.status != "ready" or project.mode != mode:
        raise ProjectBusyError(f"This operation requires a ready {mode} project.")
    return project


def _repo_source(owner, project_id, generation):
    base = (f"update-{generation.hex}/repository" if generation else
            find_stored_repository_reference(owner, project_id).rsplit("/", 1)[1])
    root = create_project_storage_directory(owner, project_id)
    return base, _repository(root, base)


def _branch(repository):
    try:
        return subprocess.check_output(
            ["git", "-C", str(repository), "symbolic-ref", "--short", "HEAD"],
            env=_git_environment(Path(os.devnull)), stderr=subprocess.DEVNULL, timeout=_get_clone_timeout(),
        ).decode().strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise GitHubStoredRepositoryError("Could not resolve the managed repository branch.") from None


def availability(db, owner, project_id):
    project = ready_project(db, owner, project_id, "code")
    current, url, generation = project.source_revision, project.source_location, project.active_generation
    db.rollback()
    _, repository = _repo_source(owner, project_id, generation)
    latest = get_remote_default_branch_commit(url, branch=_branch(repository))
    return {"active_revision": current, "latest_revision": latest, "update_available": current != latest}


def _repository(root, name):
    if not (re.fullmatch(r"github-[0-9a-f]{32}", name) or re.fullmatch(r"update-[0-9a-f]{32}/repository", name)):
        raise ValueError("Invalid managed repository reference.")
    path = root / name
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("Invalid managed repository directory.")
    return path


def queue_update(db, owner, project_id, *, document=None):
    """Reserve a generation before writing any staging resources."""
    kind = "replacement" if document is not None else "sync"
    mode = "documentation" if document is not None else "code"
    with project_activity(owner, project_id, update=True), project_activity(owner, project_id):
        project = ready_project(db, owner, project_id, mode)
        current, generation, location = project.source_revision, project.active_generation, project.source_location
        db.rollback()
        if document is None:
            base, repository = _repo_source(owner, project_id, generation)
            target = get_remote_default_branch_commit(location, branch=_branch(repository))
        else:
            extension, content = document
            if extension not in {".pdf", ".txt"}:
                raise ValueError("Unsupported staged document type.")
            target = hashlib.sha256(content).hexdigest()
            base = location.rsplit("/", 1)[1]
            if current is None:
                current = hashlib.sha256(get_project_file_path(owner, project_id, base).read_bytes()).hexdigest()
        project = ready_project(db, owner, project_id, mode, lock=True)
        if project.active_generation != generation or db.scalar(select(IngestionJob.id).where(
            IngestionJob.project_id == project_id, IngestionJob.status.in_(ACTIVE)).limit(1)):
            raise ProjectBusyError("Another update is active.")
        if current == target:
            db.rollback()
            return None
        job_id = uuid4()
        filename = job_id.hex + extension if document is not None else None
        job = IngestionJob(id=job_id, project_id=project_id, kind=kind, status="queued",
                           base_generation=generation, base_source=base, target_revision=target,
                           staged_filename=filename)
        db.add(job)
        db.commit()
        if document is not None:
            try:
                # The committed job owns this unique name. Even a partial write
                # after a process crash is identifiable and never active.
                staged = create_project_storage_directory(owner, project_id) / filename
                with staged.open("xb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
            except Exception:
                _fail(db, job_id)
                _cleanup(db, owner, project_id, job_id)
                raise
        db.refresh(job)
        return job


def _diff(old, new, previous, target):
    """Compare commit trees across shallow clones using Git's alternate object store."""
    env = _git_environment(Path(os.devnull))
    env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(old / ".git" / "objects")
    result = subprocess.run(
        ["git", "-C", str(new), "diff", "--no-ext-diff", "--no-textconv", "--name-status",
         "-z", "-M", previous, target, "--"], env=env, check=True, timeout=_get_clone_timeout(),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    tokens = iter(result.stdout.split(b"\0")[:-1])
    changes = {}
    counts = Counter()
    for token in tokens:
        status = chr(token[0])
        path = os.fsdecode(next(tokens))
        changes[path] = status
        if status in {"R", "C"}:
            changes[os.fsdecode(next(tokens))] = status
        counts[status] += 1
    return changes, counts


def _fail(db, job_id):
    db.rollback()
    db.execute(update(IngestionJob).where(IngestionJob.id == job_id, IngestionJob.status.in_(ACTIVE)).values(
        status="failed", error_message="Update did not finish. The previous index remains available.",
        cleanup_pending=True, completed_at=datetime.now(timezone.utc)))
    db.commit()


def _cleanup(db, owner, project_id, job_id):
    with project_activity(owner, project_id, wait=True):
        project = get_project(db, owner, project_id)
        job = db.get(IngestionJob, job_id)
        if not job or job.project_id != project_id or not job.cleanup_pending:
            db.rollback()
            return
        completed = job.status == "completed"
        generation = job.base_generation if completed else job.id
        if generation == project.active_generation:
            raise RuntimeError("Refusing to clean the active generation.")
        source = job.base_source if completed else job.staged_filename
        kind = job.kind
        if kind == "replacement" and project.source_location.rsplit("/", 1)[-1] == source:
            raise RuntimeError("Refusing to remove the active document.")
        db.rollback()
        VectorStore().drop_generation(owner, project_id, generation)
        if kind == "sync":
            directory = f"update-{generation.hex}" if generation else source
            if not re.fullmatch(r"(github|update)-[0-9a-f]{32}", directory):
                raise ValueError("Invalid obsolete repository.")
            delete_source_directory(owner, project_id, directory)
        else:
            try:
                delete_project_file(owner, project_id, source)
            except StoredFileNotFoundError:
                pass
        db.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(cleanup_pending=False))
        db.commit()
        logger.info("Revision cleanup completed job=%s", job_id)


def _build(db, owner, project_id, job_id):
    project = get_project(db, owner, project_id, lock=True)
    job = db.get(IngestionJob, job_id)
    if not job or job.project_id != project_id or job.status != "queued":
        raise ValueError("Update job is unavailable.")
    if project.status != "ready" or project.active_generation != job.base_generation:
        raise ValueError("Update base is no longer active.")
    mode, source_type, location = project.mode, project.source_type, project.source_location
    previous, generation = project.source_revision, project.active_generation
    target, base, filename = job.target_revision, job.base_source, job.staged_filename
    job.status = "processing"
    job.started_at = datetime.now(timezone.utc)
    db.commit()
    scope = dict(user_id=owner, project_id=project_id)
    root_store = VectorStore()
    active = root_store.at_generation(owner, project_id, generation)
    staged = root_store.at_generation(owner, project_id, job_id, create=True)
    reusable_paths = set()
    if mode == "code":
        root = create_project_storage_directory(owner, project_id)
        old = _repository(root, base)
        clone = clone_public_repository(location, owner, project_id, generation=job_id, branch=_branch(old))
        if clone.commit_sha != target:
            raise ValueError("Remote revision changed during staging.")
        new = _repository(root, f"update-{job_id.hex}/repository")
        changes, counts = _diff(old, new, previous, target)
        files = discover_repository_files(new)
        old_files = {f.file_path: f for f in discover_repository_files(old)}
        reusable_paths = {f.file_path for f in files if f.file_path not in changes and old_files.get(f.file_path) == f}
        logger.info("Revision diff previous=%s target=%s added=%d modified=%d deleted=%d renamed=%d unchanged=%d",
                    previous, target, counts["A"], counts["M"] + counts["T"], counts["D"], counts["R"], len(reusable_paths))
    else:
        document = get_project_file_path(owner, project_id, filename)
        if hashlib.sha256(document.read_bytes()).hexdigest() != target:
            raise ValueError("Staged document digest mismatch.")
        files = [None]

    db.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(total_files=len(files)))
    db.commit()
    file_counts = {}
    copied_chunks = reused = generated = 0
    size = _batch_size()
    for processed, file in enumerate(files, 1):
        digest = None
        copied = None
        if file is not None:
            path = new / file.file_path
            if not path.resolve(strict=True).is_relative_to(new) or path.is_symlink():
                raise ValueError("Invalid staged repository path.")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if file.file_path in reusable_paths:
                copied = active.copy_unchanged_file(staged, file, file_digest=digest, previous=previous, target=target, **scope)
        if copied is None:
            chunks = repository_chunks(new, file) if file is not None else document_chunks(document)
        else:
            reused += copied
            copied_chunks += copied
            chunks = []
        for offset in range(0, len(chunks), size):
            batch = chunks[offset:offset + size]
            cached = active.reusable_embeddings(batch, revision=previous, **scope) if file and file.file_path in reusable_paths else {}
            missing = [c for c in batch if c.chunk_id not in cached]
            embedded = list(cached.values())
            if missing:
                embedded.extend(embed_chunks(missing))
            if {item.chunk.chunk_id for item in embedded} != {c.chunk_id for c in batch}:
                raise ValueError("Incomplete embedding batch.")
            staged.upsert_chunks(embedded, mode=mode, source_type=source_type, source_revision=target,
                                 file_digest=digest, file_chunk_count=len(chunks), **scope)
            reused += len(cached)
            generated += len(missing)
        if copied or chunks:
            file_counts[file.file_path if file else filename] = copied or len(chunks)
        db.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(processed_files=processed))
        db.commit()
    staged.verify_generation(file_counts, target, **scope)
    expected = sum(file_counts.values())
    # Exclusive project lock waits for entire in-flight chat turns, including persistence.
    with project_activity(owner, project_id, deleting=True, wait=True):
        project = get_project(db, owner, project_id, lock=True)
        job = db.get(IngestionJob, job_id)
        if project.status != "ready" or project.active_generation != generation or job.status != "processing":
            raise ValueError("Active generation changed.")
        project.active_generation = job_id
        project.source_revision = target
        if filename:
            project.source_location = f"storage://{owner}/{project_id}/{filename}"
        project.updated_at = job.completed_at = datetime.now(timezone.utc)
        job.status = "completed"
        job.cleanup_pending = True
        db.commit()
        invalidate_project(**scope)
        logger.info("Activated revision previous=%s target=%s copied_chunks=%d reused_embeddings=%d generated_embeddings=%d chunks=%d",
                    previous, target, copied_chunks, reused, generated, expected)


def run_update(owner, project_id, job_id):
    started = monotonic()
    try:
        with project_activity(owner, project_id, update=True, wait=True), SessionLocal() as db:
            job = db.scalar(select(IngestionJob).join(Project).where(
                IngestionJob.id == job_id, Project.id == project_id, Project.user_id == owner))
            if not job or job.kind == "initial":
                return
            status = job.status
            db.rollback()
            if status == "processing":
                # Only a crashed worker can leave this state without owning the update lock.
                _fail(db, job_id)
            elif status == "queued":
                try:
                    _build(db, owner, project_id, job_id)
                except Exception as exc:
                    logger.error("Revision build failed job=%s error=%s", job_id, type(exc).__name__)
                    _fail(db, job_id)
            _cleanup(db, owner, project_id, job_id)
    except ProjectBusyError:
        return
    except Exception as exc:
        logger.error("Revision recovery or cleanup pending job=%s error=%s", job_id, type(exc).__name__)
    finally:
        logger.info("Revision worker job=%s elapsed_seconds=%.2f", job_id, monotonic() - started)


def recover_updates():
    with SessionLocal() as db:
        rows = db.execute(select(Project.user_id, Project.id, IngestionJob.id).join(IngestionJob).where(
            Project.status == "ready", IngestionJob.kind != "initial",
            (IngestionJob.status.in_(ACTIVE)) | IngestionJob.cleanup_pending,
        )).all()
    for owner, project_id, job_id in rows:
        run_update(owner, project_id, job_id)

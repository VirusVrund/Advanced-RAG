"""Recover in-process initial indexing tasks lost when the API worker exited."""

import logging

from sqlalchemy import select

from app.core.database import SessionLocal
from app.embeddings.vector_store import VectorStore
from app.models.ingestion_job import IngestionJob
from app.models.project import Project
from app.services.ingestion_service import _lock_job_and_project, fail_ingestion_job
from app.services.project_lifecycle import ProjectBusyError, project_activity

logger = logging.getLogger(__name__)
_ACTIVE = ("queued", "processing")
_INTERRUPTED = "Indexing interrupted due to backend restart. Please retry."


def recover_initial_jobs() -> None:
    with SessionLocal() as db:
        candidates = db.execute(
            select(Project.user_id, Project.id, IngestionJob.id)
            .join(IngestionJob, IngestionJob.project_id == Project.id)
            .where(IngestionJob.kind == "initial", IngestionJob.status.in_(_ACTIVE))
        ).all()

    for owner, project_id, job_id in candidates:
        try:
            with project_activity(owner, project_id, deleting=True), SessionLocal() as db:
                project, job = _lock_job_and_project(db, job_id)
                if (project.id != project_id or project.user_id != owner
                        or job.kind != "initial" or job.status not in _ACTIVE):
                    continue
                completed = db.scalar(select(IngestionJob.id).where(
                    IngestionJob.project_id == project_id, IngestionJob.status == "completed",
                ).limit(1))
                indexed = project.active_generation is not None or project.status == "ready" or completed is not None
                removed = 0
                # Initial jobs write the shared collection only after recording total_files.
                # Revision jobs alone own staged collections and managed source directories.
                if not indexed and job.status == "processing" and job.total_files > 0:
                    store = VectorStore()
                    scope = dict(user_id=owner, project_id=project_id)
                    removed = store.count_project_chunks(**scope)
                    if removed:
                        store.delete_project_chunks(**scope)
                        if store.count_project_chunks(**scope):
                            raise RuntimeError("Incomplete vector cleanup.")
                fail_ingestion_job(db, job_id, _INTERRUPTED, has_active_index=indexed)
                logger.info("Recovered interrupted initial job=%s removed_chunks=%d", job_id, removed)
        except ProjectBusyError:
            logger.info("Skipped busy project during initial ingestion recovery job=%s", job_id)
        except Exception as exc:
            logger.error("Initial ingestion recovery pending job=%s error=%s", job_id, type(exc).__name__)

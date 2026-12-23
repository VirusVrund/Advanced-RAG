import re
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ingestion_job import IngestionJob
from app.models.project import Project
from app.services.project_lifecycle import ProjectBusyError
from app.services.github_service import (
    GitHubStoredRepositoryError,
    find_stored_repository_reference,
    normalize_github_repository_url,
)
from app.services.storage_service import (
    StoragePathError,
    StoredFileNotFoundError,
    get_project_file_path,
)

_ACTIVE_JOB_STATUSES = ("queued", "processing")
_LEGAL_TRANSITIONS = {
    "queued": {"processing", "failed"},
    "processing": {"completed", "failed"},
    "completed": set(),
    "failed": set(),
}
_DOCUMENT_FILENAME_PATTERN = re.compile(r"[0-9a-f]{32}\.(?:pdf|txt)\Z")


class IngestionError(RuntimeError):
    """Base error for ingestion job operations."""


class IngestionProjectNotFoundError(IngestionError):
    """Raised when a requested project does not exist or is not owned by the user."""


class IngestionJobNotFoundError(IngestionError):
    """Raised when an ingestion job does not exist or is not visible to the user."""


class IngestionSourceNotFoundError(IngestionError):
    """Raised when a project does not have a valid source in managed storage."""


class ActiveIngestionJobExistsError(IngestionError):
    """Raised when a project already has a queued or processing ingestion job."""


class ProjectAlreadyIndexedError(IngestionError):
    """Raised when a project is ready or has previously completed ingestion."""


class InvalidIngestionJobTransitionError(IngestionError):
    """Raised when a job cannot transition from its current status."""


class IngestionProgressError(ValueError):
    """Raised when file progress values are invalid."""


def _lock_project(db: Session, project_id: UUID) -> Project:
    project = db.scalar(
        select(Project)
        .where(Project.id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if project is None:
        raise IngestionProjectNotFoundError("Project not found.")
    return project


def _lock_job_and_project(db: Session, job_id: UUID) -> tuple[Project, IngestionJob]:
    project_id = db.scalar(
        select(IngestionJob.project_id).where(IngestionJob.id == job_id)
    )
    if project_id is None:
        raise IngestionJobNotFoundError("Ingestion job not found.")

    project = _lock_project(db, project_id)
    job = db.scalar(
        select(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.project_id == project_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise IngestionJobNotFoundError("Ingestion job not found.")
    return project, job


def _validate_project_source(project: Project) -> None:
    if project.mode == "documentation" and project.source_type == "uploaded_file":
        reference_prefix = f"storage://{project.user_id}/{project.id}/"
        if not project.source_location.startswith(reference_prefix):
            raise IngestionSourceNotFoundError(
                "The project does not have a valid stored document source."
            )
        filename = project.source_location[len(reference_prefix) :]
        if not _DOCUMENT_FILENAME_PATTERN.fullmatch(filename):
            raise IngestionSourceNotFoundError(
                "The project does not have a valid stored document source."
            )
        try:
            get_project_file_path(project.user_id, project.id, filename)
        except (StoredFileNotFoundError, StoragePathError, OSError) as exc:
            raise IngestionSourceNotFoundError(
                "The project's stored document source could not be found."
            ) from exc
        return

    if project.mode == "code" and project.source_type == "github_repo":
        if project.source_revision is None:
            raise IngestionSourceNotFoundError(
                "The GitHub repository has not been connected."
            )
        try:
            normalize_github_repository_url(project.source_location)
            find_stored_repository_reference(project.user_id, project.id)
        except (ValueError, GitHubStoredRepositoryError, OSError) as exc:
            raise IngestionSourceNotFoundError(
                "The project's connected GitHub source could not be found."
            ) from exc
        return

    raise IngestionSourceNotFoundError(
        "The project does not have a supported source."
    )


def _transition_job(job: IngestionJob, target_status: str) -> None:
    allowed_statuses = _LEGAL_TRANSITIONS.get(job.status)
    if allowed_statuses is None or target_status not in allowed_statuses:
        raise InvalidIngestionJobTransitionError(
            f"An ingestion job cannot transition from '{job.status}' "
            f"to '{target_status}'."
        )
    job.status = target_status


def _rollback(db: Session) -> None:
    db.rollback()


def create_ingestion_job(db: Session, project_id: UUID) -> IngestionJob:
    """Queue initial ingestion or an eligible retry for a stored source."""
    try:
        project = _lock_project(db, project_id)
        if project.status == "deleting":
            raise ProjectBusyError("Project deletion is in progress.")
        if project.status == "ready" or db.scalar(
            select(IngestionJob.id)
            .where(
                IngestionJob.project_id == project.id,
                IngestionJob.status == "completed",
            )
            .limit(1)
        ) is not None:
            raise ProjectAlreadyIndexedError(
                "A successfully indexed project cannot be ingested again."
            )

        active_job_id = db.scalar(
            select(IngestionJob.id)
            .where(
                IngestionJob.project_id == project.id,
                IngestionJob.status.in_(_ACTIVE_JOB_STATUSES),
            )
            .limit(1)
        )
        if active_job_id is not None:
            raise ActiveIngestionJobExistsError(
                "The project already has an active ingestion job."
            )
        _validate_project_source(project)

        job = IngestionJob(project_id=project.id, status="queued")
        project.status = "pending"
        project.updated_at = datetime.now(timezone.utc)
        db.add(job)
        db.commit()
        db.refresh(job)
        return job
    except Exception:
        _rollback(db)
        raise


def start_ingestion_job(db: Session, job_id: UUID) -> IngestionJob:
    """Start a queued job and synchronize its project's status."""
    try:
        project, job = _lock_job_and_project(db, job_id)
        _transition_job(job, "processing")
        job.started_at = datetime.now(timezone.utc)
        project.status = "processing"
        project.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(job)
        return job
    except Exception:
        _rollback(db)
        raise


def update_ingestion_progress(
    db: Session,
    job_id: UUID,
    total_files: int,
    processed_files: int,
) -> IngestionJob:
    """Update file counts for a processing job without exceeding its total."""
    if (
        not isinstance(total_files, int)
        or isinstance(total_files, bool)
        or not isinstance(processed_files, int)
        or isinstance(processed_files, bool)
        or total_files < 0
        or processed_files < 0
        or processed_files > total_files
    ):
        raise IngestionProgressError(
            "File counts must be non-negative and processed_files "
            "must not exceed total_files."
        )

    try:
        _, job = _lock_job_and_project(db, job_id)
        if job.status != "processing":
            raise InvalidIngestionJobTransitionError(
                "Progress can only be updated for a processing job."
            )
        job.total_files = total_files
        job.processed_files = processed_files
        db.commit()
        db.refresh(job)
        return job
    except Exception:
        _rollback(db)
        raise


def complete_ingestion_job(db: Session, job_id: UUID, *, revision: str | None = None) -> IngestionJob:
    """Complete a processing job and mark its project ready."""
    try:
        project, job = _lock_job_and_project(db, job_id)
        _transition_job(job, "completed")
        job.completed_at = datetime.now(timezone.utc)
        if revision is not None:
            project.source_revision = revision
        project.status = "ready"
        project.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(job)
        return job
    except Exception:
        _rollback(db)
        raise


def fail_ingestion_job(
    db: Session, job_id: UUID, error_message: str, *, has_active_index: bool = False
) -> IngestionJob:
    """Record failure atomically, keeping an already indexed project available."""
    try:
        project, job = _lock_job_and_project(db, job_id)
        _transition_job(job, "failed")
        job.error_message = error_message
        job.completed_at = datetime.now(timezone.utc)
        if project.status != "deleting":
            project.status = "ready" if has_active_index else "failed"
        project.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(job)
        return job
    except Exception:
        _rollback(db)
        raise


def get_ingestion_job(
    db: Session, user_id: UUID, job_id: UUID
) -> IngestionJob:
    """Retrieve a job only when its project belongs to the requesting user."""
    job = db.scalar(
        select(IngestionJob)
        .join(Project, IngestionJob.project_id == Project.id)
        .where(IngestionJob.id == job_id, Project.user_id == user_id)
    )
    if job is None:
        raise IngestionJobNotFoundError("Ingestion job not found.")
    return job


def get_project_ingestion_jobs(
    db: Session, user_id: UUID, project_id: UUID
) -> list[IngestionJob]:
    """Return newest-first ingestion history for a project owned by the user."""
    owns_project = db.scalar(
        select(Project.id).where(
            Project.id == project_id,
            Project.user_id == user_id,
        )
    )
    if owns_project is None:
        raise IngestionProjectNotFoundError("Project not found.")
    jobs = db.scalars(
        select(IngestionJob)
        .where(IngestionJob.project_id == project_id)
        .order_by(IngestionJob.created_at.desc())
    ).all()
    return list(jobs)

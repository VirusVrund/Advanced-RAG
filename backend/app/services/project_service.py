import logging
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.ingestion_job import IngestionJob
from app.models.project import Project
from app.services.project_lifecycle import ProjectBusyError, project_activity
from app.schemas.project import ProjectCreate, ProjectUpdate
from app.services.github_service import (
    GitHubCloneResult,
    GitHubRepositoryMove,
    clone_public_repository,
    delete_cloned_repository,
    find_stored_repository_reference,
    get_remote_default_branch_commit,
    move_stored_repository_to_temporary,
    normalize_github_repository_url,
    permanently_delete_stored_repository,
    restore_stored_repository,
)
from app.services.storage_service import delete_project_storage

_COMPATIBLE_SOURCE_TYPES = {
    "code": {"github_repo"},
    "documentation": {"uploaded_file"},
}
logger = logging.getLogger(__name__)


class ProjectNotFoundError(LookupError):
    """Raised when a project does not exist or is not owned by the user."""


class InvalidProjectSourceError(ValueError):
    """Raised when a source type is incompatible with the project mode."""


class ProjectDeletionNotAllowedError(ValueError):
    """Raised when a project is not eligible for deletion."""


class ProjectAlreadyConnectedError(ValueError):
    """Raised when a GitHub repository is already connected to the project."""


class ProjectSyncNotAllowedError(ValueError):
    """Raised when a project is not eligible for GitHub synchronization."""


def create_project(
    db: Session, user_id: UUID, project_data: ProjectCreate
) -> Project:
    if project_data.source_type not in _COMPATIBLE_SOURCE_TYPES[project_data.mode]:
        raise InvalidProjectSourceError(
            f"Source type '{project_data.source_type}' is not compatible "
            f"with mode '{project_data.mode}'."
        )

    project = Project(
        user_id=user_id,
        name=project_data.name,
        description=project_data.description,
        mode=project_data.mode,
        source_type=project_data.source_type,
        source_location=project_data.source_location,
        source_revision=None,
        status="pending",
    )
    try:
        db.add(project)
        db.commit()
        db.refresh(project)
    except Exception:
        db.rollback()
        raise
    return project


def get_projects(db: Session, user_id: UUID) -> list[Project]:
    statement = (
        select(Project)
        .where(Project.user_id == user_id)
        .order_by(Project.created_at.desc())
    )
    return list(db.scalars(statement).all())


def get_project(
    db: Session, user_id: UUID, project_id: UUID, *, lock: bool = False,
) -> Project:
    statement = select(Project).where(
        Project.id == project_id,
        Project.user_id == user_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    project = db.scalar(statement)
    if project is None:
        raise ProjectNotFoundError("Project not found.")
    return project


def update_project(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    project_data: ProjectUpdate,
) -> Project:
    project = get_project(db, user_id, project_id)
    updates = project_data.model_dump(exclude_unset=True)
    if "name" in updates:
        if updates["name"] is None:
            raise ValueError("Project name cannot be null.")
        project.name = updates["name"]
    if "description" in updates:
        project.description = updates["description"]
    project.updated_at = datetime.now(timezone.utc)

    try:
        db.commit()
        db.refresh(project)
    except Exception:
        db.rollback()
        raise
    return project


class ProjectCleanupError(RuntimeError):
    """External cleanup failed; the durable deletion marker permits a retry."""


def delete_project(db: Session, user_id: UUID, project_id: UUID) -> None:
    from app.embeddings.vector_store import VectorStore
    from app.retrieval.sparse_retriever import invalidate_project

    with project_activity(user_id, project_id, deleting=True):
        try:
            project = get_project(db, user_id, project_id, lock=True)
            if project.status not in {"pending", "ready", "failed", "deleting"} or db.scalar(
                select(IngestionJob.id).where(
                    IngestionJob.project_id == project_id,
                    IngestionJob.status.in_(("queued", "processing")),
                ).limit(1)
            ) is not None:
                raise ProjectDeletionNotAllowedError("Cannot delete a project during ingestion.")
            project.status = "deleting"
            db.commit()
        except Exception:
            db.rollback()
            raise

        stage = "vectors"
        try:
            store = VectorStore()
            store.delete_project_chunks(user_id=user_id, project_id=project_id)
            generations = db.scalars(select(IngestionJob.id).where(
                IngestionJob.project_id == project_id, IngestionJob.kind != "initial",
            )).all()
            db.rollback()
            for generation in generations:
                store.drop_generation(user_id, project_id, generation)
            if store.count_project_chunks(user_id=user_id, project_id=project_id):
                raise ProjectCleanupError("Project vectors remain.")
            stage = "bm25"
            invalidate_project(user_id=user_id, project_id=project_id)
            stage = "storage"
            delete_project_storage(user_id, project_id)
        except Exception as error:
            logger.error("Project cleanup failed project_id=%s stage=%s error_type=%s",
                         project_id, stage, type(error).__name__)
            raise ProjectCleanupError("Project cleanup is incomplete. Retry deletion.") from None

        try:
            # Use the database FK cascades, including the branch/anchor relationships.
            deleted = db.execute(delete(Project).where(
                Project.id == project_id, Project.user_id == user_id, Project.status == "deleting",
            ).returning(Project.id)).scalar_one()
            db.commit()
        except Exception:
            db.rollback()
            logger.error("Project deletion finalization failed project_id=%s", project_id)
            raise
        logger.info("Project cleanup completed project_id=%s", deleted)


def connect_github_project(
    db: Session, user_id: UUID, project_id: UUID
) -> Project:
    """Clone and attach a project's public GitHub repository while serializing connections."""
    project = get_project(db, user_id, project_id)
    project = db.scalar(
        select(Project)
        .where(
            Project.id == project.id,
            Project.user_id == user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if project is None:
        raise ProjectNotFoundError("Project not found.")
    if project.status == "deleting":
        raise ProjectBusyError("Project deletion is in progress.")
    if project.mode != "code" or project.source_type != "github_repo":
        raise InvalidProjectSourceError(
            "GitHub repositories can only be connected to code projects."
        )
    if project.source_revision is not None:
        raise ProjectAlreadyConnectedError(
            "A GitHub repository is already connected to this project."
        )

    normalized_url = normalize_github_repository_url(project.source_location)
    clone_result: GitHubCloneResult = clone_public_repository(
        normalized_url, user_id, project_id
    )

    project.source_location = normalized_url
    project.source_revision = clone_result.commit_sha
    project.updated_at = datetime.now(timezone.utc)
    project.status = "pending"

    try:
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            logger.exception("Failed to roll back GitHub connection transaction.")
        try:
            delete_cloned_repository(
                user_id, project_id, clone_result.storage_reference
            )
        except Exception:
            logger.exception("Failed to clean up repository after database failure.")
        raise

    db.refresh(project)
    return project


def sync_github_project(db: Session, user_id: UUID, project_id: UUID) -> Project:
    """Synchronize a connected GitHub repository while preserving the previous clone on failure."""
    project = get_project(db, user_id, project_id)
    project = db.scalar(
        select(Project)
        .where(
            Project.id == project.id,
            Project.user_id == user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if project is None:
        raise ProjectNotFoundError("Project not found.")
    if project.mode != "code" or project.source_type != "github_repo":
        raise InvalidProjectSourceError(
            "Only GitHub code projects can be synchronized."
        )
    if project.source_revision is None:
        raise ProjectAlreadyConnectedError(
            "Connect a GitHub repository before synchronizing it."
        )
    if project.status != "pending":
        raise ProjectSyncNotAllowedError(
            "Only pending projects can be synchronized."
        )

    has_ingestion_job = db.scalar(
        select(IngestionJob.id)
        .where(IngestionJob.project_id == project.id)
        .limit(1)
    )
    if has_ingestion_job is not None:
        raise ProjectSyncNotAllowedError(
            "Projects with ingestion jobs cannot be synchronized."
        )

    repository_url = normalize_github_repository_url(project.source_location)
    existing_reference = find_stored_repository_reference(user_id, project_id)
    remote_commit_sha = get_remote_default_branch_commit(repository_url)
    if remote_commit_sha == project.source_revision:
        return project

    clone_result: GitHubCloneResult | None = None
    old_repository_move: GitHubRepositoryMove | None = None
    try:
        clone_result = clone_public_repository(
            repository_url, user_id, project_id
        )
        old_repository_move = move_stored_repository_to_temporary(
            user_id, project_id, existing_reference
        )
        project.source_revision = clone_result.commit_sha
        project.updated_at = datetime.now(timezone.utc)
        project.status = "pending"
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            logger.exception("Failed to roll back GitHub synchronization transaction.")
        if old_repository_move is not None:
            try:
                restore_stored_repository(old_repository_move)
            except Exception:
                logger.exception(
                    "Failed to restore the previous repository after sync failure."
                )
        if clone_result is not None:
            try:
                delete_cloned_repository(
                    user_id, project_id, clone_result.storage_reference
                )
            except Exception:
                logger.exception(
                    "Failed to remove the new repository after sync failure."
                )
        raise

    if old_repository_move is not None:
        try:
            permanently_delete_stored_repository(old_repository_move)
        except Exception:
            logger.exception(
                "GitHub synchronization committed, but old repository cleanup failed."
            )

    db.refresh(project)
    return project

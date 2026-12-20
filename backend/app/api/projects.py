import logging
from collections.abc import Iterator
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.database import SessionLocal, get_db
from app.embeddings.vector_store import VectorStore, VectorStoreError
from app.ingestion.pipeline import run_ingestion_pipeline
from app.models.ingestion_job import IngestionJob
from app.models.project import Project
from app.models.user import User
from app.schemas.project import IndexedFileResponse, ProjectCreate, ProjectResponse, ProjectUpdate
from app.schemas.ingestion_job import IngestionJobResponse
from app.services.ingestion_service import (
    ActiveIngestionJobExistsError,
    IngestionJobNotFoundError,
    IngestionProjectNotFoundError,
    IngestionSourceNotFoundError,
    ProjectAlreadyIndexedError,
    create_ingestion_job,
    get_ingestion_job,
    get_project_ingestion_jobs,
)
from app.services.project_service import (
    InvalidProjectSourceError,
    ProjectAlreadyConnectedError,
    ProjectCleanupError,
    ProjectDeletionNotAllowedError,
    ProjectNotFoundError,
    ProjectSyncNotAllowedError,
    connect_github_project,
    create_project,
    delete_project,
    get_project,
    get_projects,
    sync_github_project,
    update_project,
)
from app.services.github_service import (
    GitHubCloneError,
    GitHubCloneTimeoutError,
    GitHubRepositoryUnavailableError,
    GitInstallationError,
    InvalidGitHubRepositoryURLError,
)
from app.services.upload_service import (
    ExistingProjectSourceNotFoundError,
    InvalidDocumentUploadError,
    ProjectUploadNotAllowedError,
    ProjectSourceReplacementNotAllowedError,
    UnsupportedDocumentTypeError,
    UploadConfigurationError,
    UploadTooLargeError,
    UploadedSourceAlreadyExistsError,
    replace_project_document,
    upload_project_document,
)
from app.services.storage_service import StoragePathError
from app.services.project_lifecycle import project_activity

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects", tags=["projects"])


def _project_activity(
    project_id: UUID, current_user: Annotated[User, Depends(get_current_user)],
) -> Iterator[None]:
    # Keep deletion out of file listing and post-commit source cleanup.
    with project_activity(current_user.id, project_id):
        yield


def _raise_database_error(operation: str) -> NoReturn:
    logger.exception("Database error during project %s.", operation)
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Project operation could not be completed.",
    ) from None


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
def create(
    project_data: ProjectCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    try:
        return create_project(db, current_user.id, project_data)
    except InvalidProjectSourceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("creation")


@router.get("", response_model=list[ProjectResponse])
def list_projects(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[Project]:
    try:
        return get_projects(db, current_user.id)
    except SQLAlchemyError:
        _raise_database_error("listing")


@router.get("/{project_id}", response_model=ProjectResponse)
def read_project(
    project_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    try:
        return get_project(db, current_user.id, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("retrieval")


@router.get("/{project_id}/files", response_model=list[IndexedFileResponse], dependencies=[Depends(_project_activity)])
def list_indexed_files(
    project_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[IndexedFileResponse]:
    """List the repository files represented in a ready project's index."""
    try:
        user_id = current_user.id
        project = get_project(db, user_id, project_id)
        if project.mode != "code":
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "File listing requires a code project.")
        if project.status != "ready":
            raise HTTPException(status.HTTP_409_CONFLICT, "Project is not ready.")
        generation = project.active_generation
        db.rollback()  # Release the read transaction before scanning the vector index.
        return VectorStore().at_generation(user_id, project_id, generation).list_project_files(user_id=user_id, project_id=project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found.") from exc
    except VectorStoreError:
        logger.exception("Indexed project file listing failed.")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Indexed project files are unavailable."
        ) from None
    except SQLAlchemyError:
        _raise_database_error("indexed file listing")


@router.patch("/{project_id}", response_model=ProjectResponse)
def edit_project(
    project_id: UUID,
    project_data: ProjectUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    try:
        return update_project(db, current_user.id, project_id, project_data)
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("update")


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def remove_project(
    project_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    try:
        delete_project(db, current_user.id, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except ProjectDeletionNotAllowedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ProjectCleanupError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Project cleanup is incomplete. Retry deletion.",
        ) from None
    except SQLAlchemyError:
        _raise_database_error("deletion")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{project_id}/upload", response_model=ProjectResponse, dependencies=[Depends(_project_activity)])
async def upload_project_source(
    project_id: UUID,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    try:
        return await upload_project_document(
            db, current_user.id, project_id, file
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except ProjectUploadNotAllowedError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except UploadedSourceAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except UploadTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except (
        InvalidDocumentUploadError,
        UnsupportedDocumentTypeError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except (UploadConfigurationError, StoragePathError, OSError):
        logger.exception("Storage error during project document upload.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document upload could not be completed.",
        ) from None
    except SQLAlchemyError:
        _raise_database_error("document upload")


@router.put("/{project_id}/source", response_model=ProjectResponse, dependencies=[Depends(_project_activity)])
async def replace_project_source(
    project_id: UUID,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    try:
        return await replace_project_document(
            db, current_user.id, project_id, file
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except (
        ProjectSourceReplacementNotAllowedError,
        ExistingProjectSourceNotFoundError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except UploadTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except (
        InvalidDocumentUploadError,
        UnsupportedDocumentTypeError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except (UploadConfigurationError, StoragePathError, OSError):
        logger.exception("Storage error during project source replacement.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Project source replacement could not be completed.",
        ) from None
    except SQLAlchemyError:
        _raise_database_error("source replacement")


@router.post(
    "/{project_id}/connect-github",
    dependencies=[Depends(_project_activity)],
    response_model=ProjectResponse,
)
def connect_github(
    project_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    try:
        return connect_github_project(db, current_user.id, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except ProjectAlreadyConnectedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except (InvalidProjectSourceError, InvalidGitHubRepositoryURLError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except GitHubRepositoryUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The public GitHub repository is unavailable or could not be cloned.",
        ) from exc
    except GitHubCloneTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Cloning the GitHub repository exceeded the configured timeout.",
        ) from exc
    except GitInstallationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Git is not available on the server.",
        ) from exc
    except GitHubCloneError:
        logger.exception("GitHub repository connection failed.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GitHub repository connection could not be completed.",
        ) from None
    except SQLAlchemyError:
        _raise_database_error("GitHub connection")


@router.post("/{project_id}/sync", response_model=ProjectResponse, dependencies=[Depends(_project_activity)])
def sync_github(
    project_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    try:
        return sync_github_project(db, current_user.id, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except (
        ProjectAlreadyConnectedError,
        ProjectSyncNotAllowedError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except InvalidProjectSourceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except GitHubRepositoryUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The public GitHub repository is unavailable or could not be synchronized.",
        ) from exc
    except GitHubCloneTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="GitHub synchronization exceeded the configured timeout.",
        ) from exc
    except GitInstallationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Git is not available on the server.",
        ) from exc
    except (StoragePathError, OSError):
        logger.exception("Storage error during GitHub repository synchronization.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GitHub repository synchronization could not be completed.",
        ) from None
    except GitHubCloneError:
        logger.exception("GitHub repository synchronization failed.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GitHub repository synchronization could not be completed.",
        ) from None
    except SQLAlchemyError:
        _raise_database_error("GitHub synchronization")


def _run_ingestion_in_background(job_id: UUID, user_id: UUID) -> None:
    """Run synchronous ingestion in FastAPI's thread pool with its own session."""
    try:
        with SessionLocal() as db:
            run_ingestion_pipeline(db, job_id, user_id=user_id)
    except Exception:
        logger.exception("Background ingestion failed for job %s.", job_id)


@router.post(
    "/{project_id}/ingest",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def ingest_project(
    project_id: UUID,
    background_tasks: BackgroundTasks,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> IngestionJobResponse:
    user_id = current_user.id
    try:
        project = get_project(db, user_id, project_id)
        job = create_ingestion_job(db, project.id)
        response = IngestionJobResponse.model_validate(job)
        db.rollback()
    except (ProjectNotFoundError, IngestionProjectNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except (ProjectAlreadyIndexedError, ActiveIngestionJobExistsError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except IngestionSourceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("ingestion job creation")

    background_tasks.add_task(_run_ingestion_in_background, response.id, user_id)
    return response


@router.get(
    "/{project_id}/ingestion-jobs",
    response_model=list[IngestionJobResponse],
)
def list_project_ingestion_jobs(
    project_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[IngestionJob]:
    try:
        return get_project_ingestion_jobs(db, current_user.id, project_id)
    except IngestionProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("ingestion history retrieval")


@router.get(
    "/{project_id}/ingestion-jobs/{job_id}",
    response_model=IngestionJobResponse,
)
def read_project_ingestion_job(
    project_id: UUID,
    job_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> IngestionJob:
    try:
        project = get_project(db, current_user.id, project_id)
        job = get_ingestion_job(db, current_user.id, job_id)
        if job.project_id != project.id:
            raise IngestionJobNotFoundError("Ingestion job not found.")
        return job
    except (ProjectNotFoundError, IngestionJobNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ingestion job not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("ingestion job retrieval")

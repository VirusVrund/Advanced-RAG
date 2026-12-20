"""Update ready projects while their previous source remains searchable."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.database import get_db
from app.ingestion.revision_update import availability, queue_update, ready_project, run_update
from app.models.ingestion_job import IngestionJob
from app.models.user import User
from app.schemas.project import RevisionAvailabilityResponse
from app.schemas.ingestion_job import IngestionJobResponse
from app.services.github_service import GitHubCloneError
from app.services.project_lifecycle import project_activity
from app.services.project_service import ProjectNotFoundError, get_project
from app.services.upload_service import (
    InvalidDocumentUploadError, UnsupportedDocumentTypeError, UploadTooLargeError, read_validated_document,
)

router = APIRouter(prefix="/projects", tags=["projects"])
Owner = Annotated[User, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]


@router.get("/{project_id}/updates/availability", response_model=RevisionAvailabilityResponse)
def check(project_id: UUID, current_user: Owner, db: Database):
    try:
        owner = current_user.id
        with project_activity(owner, project_id):
            return availability(db, owner, project_id)
    except ProjectNotFoundError:
        raise HTTPException(404, "Project not found.") from None
    except GitHubCloneError:
        raise HTTPException(503, "Could not check the remote repository.") from None


def _start(db, owner, project_id, tasks, document=None):
    try:
        job = queue_update(db, owner, project_id, document=document)
        if job is None:
            return Response(status_code=204)
        result = IngestionJobResponse.model_validate(job)
        db.rollback()
        tasks.add_task(run_update, owner, project_id, result.id)
        return result
    except ProjectNotFoundError:
        raise HTTPException(404, "Project not found.") from None
    except GitHubCloneError:
        raise HTTPException(503, "Repository revision is unavailable.") from None


@router.post("/{project_id}/updates/sync", status_code=202, response_model=IngestionJobResponse,
             responses={204: {"description": "Already up to date"}})
def synchronize(project_id: UUID, current_user: Owner, db: Database, tasks: BackgroundTasks):
    return _start(db, current_user.id, project_id, tasks)


@router.post("/{project_id}/updates/document", status_code=202, response_model=IngestionJobResponse,
             responses={204: {"description": "Identical document"}})
async def replace_document(project_id: UUID, current_user: Owner, db: Database, tasks: BackgroundTasks,
                           file: Annotated[UploadFile, File()]):
    owner = current_user.id
    try:
        ready_project(db, owner, project_id, "documentation")
        db.rollback()
        document = await read_validated_document(file)
    except ProjectNotFoundError:
        raise HTTPException(404, "Project not found.") from None
    except UploadTooLargeError as exc:
        raise HTTPException(413, str(exc)) from None
    except (UnsupportedDocumentTypeError, InvalidDocumentUploadError) as exc:
        raise HTTPException(422, str(exc)) from None
    return await run_in_threadpool(_start, db, owner, project_id, tasks, document)


@router.post("/{project_id}/updates/{job_id}/recover", status_code=202)
def recover(project_id: UUID, job_id: UUID, current_user: Owner, db: Database, tasks: BackgroundTasks):
    try:
        project = get_project(db, current_user.id, project_id)
    except ProjectNotFoundError:
        raise HTTPException(404, "Project not found.") from None
    job = db.get(IngestionJob, job_id)
    if project.status != "ready" or not job or job.project_id != project_id or job.kind == "initial":
        raise HTTPException(404, "Update not found.")
    owner = current_user.id
    db.rollback()
    tasks.add_task(run_update, owner, project_id, job_id)
    return {"job_id": job_id}

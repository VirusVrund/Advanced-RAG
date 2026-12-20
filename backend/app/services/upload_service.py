import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from dotenv import load_dotenv
from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ingestion_job import IngestionJob
from app.models.project import Project
from app.services.project_lifecycle import ProjectBusyError
from app.services.project_service import ProjectNotFoundError, get_project
from app.services.storage_service import (
    StoredFileNotFoundError,
    delete_project_file,
    get_project_file_path,
    list_project_files,
    save_project_file,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")

_READ_CHUNK_SIZE = 64 * 1024
_BYTES_PER_MEGABYTE = 1024 * 1024
logger = logging.getLogger(__name__)


class ProjectUploadNotAllowedError(ValueError):
    """Raised when a project is not configured for documentation file uploads."""


class UploadedSourceAlreadyExistsError(ValueError):
    """Raised when a project already has stored source content."""


class InvalidDocumentUploadError(ValueError):
    """Raised when an uploaded document is empty or has invalid content."""


class UnsupportedDocumentTypeError(ValueError):
    """Raised when an uploaded document extension is unsupported."""


class UploadTooLargeError(ValueError):
    """Raised when an uploaded document exceeds the configured size limit."""


class UploadConfigurationError(RuntimeError):
    """Raised when the configured maximum upload size is invalid."""


class ProjectSourceReplacementNotAllowedError(ValueError):
    """Raised when a project is not eligible for documentation source replacement."""


class ExistingProjectSourceNotFoundError(ValueError):
    """Raised when the project's source reference does not identify a stored upload."""


def _get_max_upload_size() -> int:
    """Read the upload limit in megabytes, defaulting to 20 MB."""
    configured_size = os.getenv("MAX_UPLOAD_SIZE_MB", "20")
    try:
        size_in_megabytes = int(configured_size)
    except ValueError as exc:
        raise UploadConfigurationError(
            "MAX_UPLOAD_SIZE_MB must be a positive integer."
        ) from exc
    if size_in_megabytes <= 0:
        raise UploadConfigurationError(
            "MAX_UPLOAD_SIZE_MB must be a positive integer."
        )
    return size_in_megabytes * _BYTES_PER_MEGABYTE


async def _read_upload(upload: UploadFile, max_size: int) -> bytes:
    """Read an upload in bounded chunks and reject it once it exceeds the size limit."""
    if upload.size is not None and upload.size > max_size:
        raise UploadTooLargeError("The uploaded file exceeds the maximum size.")

    content = bytearray()
    while True:
        chunk = await upload.read(_READ_CHUNK_SIZE)
        if not chunk:
            break
        if len(content) + len(chunk) > max_size:
            raise UploadTooLargeError("The uploaded file exceeds the maximum size.")
        content.extend(chunk)
    return bytes(content)


def _validate_document(extension: str, content: bytes) -> None:
    """Validate the supported document's basic signature or text encoding."""
    if not content:
        raise InvalidDocumentUploadError("Uploaded files must not be empty.")
    if extension == ".pdf":
        if b"%PDF-" not in content[:1024]:
            raise InvalidDocumentUploadError("The uploaded file is not a valid PDF.")
        return
    if extension == ".txt":
        if b"\x00" in content:
            raise InvalidDocumentUploadError("Text files must not contain null bytes.")
        try:
            content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InvalidDocumentUploadError(
                "Text files must use UTF-8 encoding."
            ) from exc
        return
    raise UnsupportedDocumentTypeError("Only PDF and plain text files are supported.")


async def read_validated_document(upload: UploadFile) -> tuple[str, bytes]:
    """Read an upload within the configured limit and validate its PDF or text content."""
    extension = Path(upload.filename or "").suffix.lower()
    if extension not in {".pdf", ".txt"}:
        raise UnsupportedDocumentTypeError(
            "Only PDF and plain text files are supported."
        )
    content = await _read_upload(upload, _get_max_upload_size())
    _validate_document(extension, content)
    return extension, content


async def upload_project_document(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    upload: UploadFile,
) -> Project:
    """Validate and store a project's document, then persist its generated storage reference."""
    project = get_project(db, user_id, project_id)
    locked_project = db.scalar(
        select(Project)
        .where(
            Project.id == project.id,
            Project.user_id == user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_project is None:
        raise ProjectNotFoundError("Project not found.")
    project = locked_project
    if project.status == "deleting":
        raise ProjectBusyError("Project deletion is in progress.")

    if project.mode != "documentation" or project.source_type != "uploaded_file":
        raise ProjectUploadNotAllowedError(
            "Uploads are allowed only for documentation projects using uploaded_file."
        )
    if project.status == "ready":
        raise UploadedSourceAlreadyExistsError("Use indexed document replacement for a ready project.")
    if list_project_files(user_id, project_id):
        raise UploadedSourceAlreadyExistsError(
            "A source file has already been uploaded for this project."
        )

    extension, content = await read_validated_document(upload)

    stored_filename = f"{uuid4().hex}{extension}"
    stored_path = save_project_file(
        user_id, project_id, stored_filename, content
    )
    project.source_location = (
        f"storage://{user_id}/{project_id}/{stored_filename}"
    )
    project.updated_at = datetime.now(timezone.utc)
    project.status = "pending"

    try:
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            logger.exception("Failed to roll back document upload transaction.")
        try:
            stored_path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Failed to remove document after database update failure.")
        raise

    db.refresh(project)
    return project


async def replace_project_document(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    upload: UploadFile,
) -> Project:
    """Replace a pending documentation source while preserving the previous file on failure."""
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
    if project.mode != "documentation" or project.source_type != "uploaded_file":
        raise ProjectSourceReplacementNotAllowedError(
            "Only documentation projects using uploaded_file can replace a source."
        )
    if project.status != "pending":
        raise ProjectSourceReplacementNotAllowedError(
            "Only pending projects can replace their source."
        )

    has_ingestion_job = db.scalar(
        select(IngestionJob.id)
        .where(IngestionJob.project_id == project.id)
        .limit(1)
    )
    if has_ingestion_job is not None:
        raise ProjectSourceReplacementNotAllowedError(
            "Projects with ingestion jobs cannot replace their source."
        )

    reference_prefix = f"storage://{user_id}/{project_id}/"
    if not project.source_location.startswith(reference_prefix):
        raise ExistingProjectSourceNotFoundError(
            "The project does not have a valid stored source file."
        )
    old_filename = project.source_location[len(reference_prefix) :]
    if not re.fullmatch(r"[0-9a-f]{32}\.(?:pdf|txt)", old_filename):
        raise ExistingProjectSourceNotFoundError(
            "The project does not have a valid stored source file."
        )
    try:
        get_project_file_path(user_id, project_id, old_filename)
    except (StoredFileNotFoundError, OSError) as exc:
        raise ExistingProjectSourceNotFoundError(
            "The project's stored source file could not be found."
        ) from exc

    extension, content = await read_validated_document(upload)
    new_filename = f"{uuid4().hex}{extension}"
    new_path = save_project_file(user_id, project_id, new_filename, content)
    project.source_location = (
        f"storage://{user_id}/{project_id}/{new_filename}"
    )
    project.source_revision = None
    project.updated_at = datetime.now(timezone.utc)
    project.status = "pending"

    try:
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            logger.exception(
                "Failed to roll back document source replacement transaction."
            )
        try:
            delete_project_file(user_id, project_id, new_filename)
        except Exception:
            logger.exception(
                "Failed to remove replacement file after database update failure."
            )
        raise

    try:
        delete_project_file(user_id, project_id, old_filename)
    except Exception:
        logger.exception(
            "Document source replacement committed, but old source cleanup failed."
        )

    db.refresh(project)
    return project

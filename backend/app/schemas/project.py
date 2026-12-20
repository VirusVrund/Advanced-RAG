from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RevisionAvailabilityResponse(BaseModel):
    active_revision: str
    latest_revision: str
    update_available: bool


class IndexedFileResponse(BaseModel):
    file_path: str
    language: str | None = None
    file_category: str | None = None


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    mode: Literal["code", "documentation"]
    source_type: Literal["github_repo", "uploaded_file"]
    source_location: str


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None


class ProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    name: str
    description: str | None
    mode: str
    source_type: str
    source_location: str
    source_revision: str | None
    status: str
    created_at: datetime
    updated_at: datetime

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=255)


class BranchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_message_id: UUID
    title: str | None = Field(default=None, max_length=255)


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=255)


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    title: str | None
    parent_conversation_id: UUID | None
    parent_message_id: UUID | None
    created_at: datetime
    updated_at: datetime

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)

    @field_validator("question")
    @classmethod
    def validate_question(cls, question: str) -> str:
        if not question.strip():
            raise ValueError("Question must contain non-whitespace text.")
        return question


class MessageSourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1, max_length=255)
    file_path: str = Field(min_length=1)
    start_line: int | None = None
    end_line: int | None = None
    page_number: int | None = None
    relevance_score: float | None = None


class MessageSourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    message_id: UUID
    chunk_id: str
    file_path: str
    start_line: int | None
    end_line: int | None
    page_number: int | None
    relevance_score: float | None


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime
    sources: list[MessageSourceResponse]

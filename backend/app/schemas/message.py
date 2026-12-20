from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

CoverageStatus = Literal["sufficient", "partial", "missing"]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)
    file_path: str | None = Field(default=None, min_length=1, description="Exact indexed repository-relative file path for this turn.")

    @field_validator("question")
    @classmethod
    def validate_question(cls, question: str) -> str:
        if not question.strip():
            raise ValueError("Question must contain non-whitespace text.")
        return question


class MessageSourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1, max_length=255)
    source_revision: str | None = None
    reference: str | None = None
    file_path: str = Field(min_length=1)
    start_line: int | None = None
    end_line: int | None = None
    page_number: int | None = None
    relevance_score: float | None = None


class MessageSourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    message_id: UUID
    source_revision: str | None = None
    reference: str | None = None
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
    coverage_status: CoverageStatus | None = None
    created_at: datetime
    sources: list[MessageSourceResponse]

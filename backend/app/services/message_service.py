from datetime import datetime, timezone
from typing import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.conversation import Conversation
from app.models.message import Message
from app.models.message_source import MessageSource
from app.models.project import Project
from app.schemas.message import CoverageStatus, MessageSourceCreate
from app.services.conversation_service import ConversationNotFoundError
from app.services.project_service import ProjectNotFoundError


class MessageNotFoundError(LookupError):
    """Raised when a message does not exist in the requested conversation."""


class InvalidMessageError(ValueError):
    """Raised when a message role or content is invalid."""


class MessageSourcesNotAllowedError(ValueError):
    """Raised when citations are added to a non-assistant message."""


def _get_owned_conversation(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
    *,
    lock: bool = False,
) -> Conversation:
    project_statement = select(Project.id).where(
        Project.id == project_id,
        Project.user_id == user_id,
    )
    if lock:
        project_statement = project_statement.with_for_update()
    owned_project_id = db.scalar(project_statement)
    if owned_project_id is None:
        raise ProjectNotFoundError("Project not found.")

    conversation_statement = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.project_id == owned_project_id,
    )
    if lock:
        conversation_statement = (
            conversation_statement.with_for_update()
            .execution_options(populate_existing=True)
        )
    conversation = db.scalar(conversation_statement)
    if conversation is None:
        raise ConversationNotFoundError("Conversation not found.")
    return conversation


def create_message(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
    role: str,
    content: str,
    *,
    commit: bool = True,
    created_at: datetime | None = None,
    coverage_status: CoverageStatus | None = None,
) -> Message:
    """Store a message, or flush it into a transaction managed by the caller."""
    try:
        conversation = _get_owned_conversation(
            db, user_id, project_id, conversation_id, lock=True
        )
        if not isinstance(role, str) or role not in ("user", "assistant"):
            raise InvalidMessageError(
                "Message role must be 'user' or 'assistant'."
            )
        if not isinstance(content, str) or not content.strip():
            raise InvalidMessageError("Message content must not be empty.")

        message = Message(
            conversation_id=conversation.id,
            role=role,
            content=content,
            coverage_status=coverage_status,
        )
        if created_at is not None:
            message.created_at = created_at
        conversation.updated_at = datetime.now(timezone.utc)
        db.add(message)
        if commit:
            db.commit()
            db.refresh(message)
        else:
            db.flush()
        return message
    except Exception:
        if commit:
            db.rollback()
        raise


def get_conversation_messages(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
) -> list[Message]:
    """Retrieve only this conversation's messages in chronological order."""
    conversation = _get_owned_conversation(
        db, user_id, project_id, conversation_id
    )
    messages = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at.asc(), Message.id.asc())
    ).all()
    return list(messages)


def get_message(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
) -> Message:
    """Retrieve one message only when it belongs to the owned conversation."""
    conversation = _get_owned_conversation(
        db, user_id, project_id, conversation_id
    )
    message = db.scalar(
        select(Message).where(
            Message.id == message_id,
            Message.conversation_id == conversation.id,
        )
    )
    if message is None:
        raise MessageNotFoundError("Message not found.")
    return message


def add_message_sources(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    sources: Sequence[MessageSourceCreate],
    *,
    commit: bool = True,
) -> list[MessageSource]:
    """Associate citations with an assistant message, optionally deferring the commit."""
    try:
        conversation = _get_owned_conversation(
            db, user_id, project_id, conversation_id, lock=True
        )
        message = db.scalar(
            select(Message)
            .where(
                Message.id == message_id,
                Message.conversation_id == conversation.id,
            )
            .with_for_update()
        )
        if message is None:
            raise MessageNotFoundError("Message not found.")
        if message.role != "assistant":
            raise MessageSourcesNotAllowedError(
                "Citations can only be added to assistant messages."
            )

        message_sources = [
            MessageSource(message_id=message.id, **source.model_dump())
            for source in sources
        ]
        db.add_all(message_sources)
        if commit:
            db.commit()
            for source in message_sources:
                db.refresh(source)
        else:
            db.flush()
        return message_sources
    except Exception:
        if commit:
            db.rollback()
        raise

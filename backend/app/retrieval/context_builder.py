"""Build the visible conversation history for a main conversation or branch."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.message import Message
from app.schemas.conversation import ConversationResponse
from app.services.conversation_service import (
    ConversationBranchNotAllowedError,
    get_conversation,
)
from app.services.message_service import get_conversation_messages, get_message


@dataclass(frozen=True)
class ContextMessage:
    id: UUID
    conversation_id: UUID
    role: str
    content: str
    created_at: datetime

    @classmethod
    def from_message(cls, message: Message) -> "ContextMessage":
        return cls(
            id=message.id,
            conversation_id=message.conversation_id,
            role=message.role,
            content=message.content,
            created_at=message.created_at,
        )


@dataclass(frozen=True)
class ConversationContext:
    conversation: ConversationResponse
    main_conversation: ConversationResponse
    main_history: tuple[ContextMessage, ...]
    branch_history: tuple[ContextMessage, ...] = ()
    branching_message: ContextMessage | None = None


def build_conversation_context(
    db: Session, user_id: UUID, project_id: UUID, conversation_id: UUID,
) -> ConversationContext:
    """Read the histories visible to the requested conversation."""
    conversation = ConversationResponse.model_validate(
        get_conversation(db, user_id, project_id, conversation_id)
    )

    def history(target_id: UUID) -> tuple[ContextMessage, ...]:
        return tuple(
            ContextMessage.from_message(message)
            for message in get_conversation_messages(db, user_id, project_id, target_id)
        )

    parent_id = conversation.parent_conversation_id
    if parent_id is None:
        return ConversationContext(
            conversation=conversation, main_conversation=conversation,
            main_history=history(conversation.id),
        )

    parent = ConversationResponse.model_validate(
        get_conversation(db, user_id, project_id, parent_id)
    )
    if parent.parent_conversation_id is not None or conversation.parent_message_id is None:
        raise ConversationBranchNotAllowedError("Branch must point to a message in a main conversation.")

    anchor = get_message(db, user_id, project_id, parent.id, conversation.parent_message_id)
    return ConversationContext(
        conversation=conversation,
        main_conversation=parent,
        main_history=history(parent.id),
        branch_history=history(conversation.id),
        branching_message=ContextMessage.from_message(anchor),
    )

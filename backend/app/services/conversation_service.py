from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.conversation import Conversation
from app.models.message import Message
from app.models.project import Project
from app.schemas.conversation import (
    BranchCreate,
    ConversationCreate,
    ConversationUpdate,
)
from app.services.project_service import ProjectNotFoundError


class ConversationNotFoundError(LookupError):
    """Raised when a conversation does not exist in the owned project."""


class ConversationBranchNotAllowedError(ValueError):
    """Raised when a requested branch would violate conversation rules."""


class ParentMessageNotFoundError(LookupError):
    """Raised when the requested parent message is not in the parent conversation."""


def _get_owned_project(
    db: Session, user_id: UUID, project_id: UUID, *, lock: bool = False
) -> Project:
    statement = select(Project).where(
        Project.id == project_id,
        Project.user_id == user_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    project = db.scalar(statement)
    if project is None:
        raise ProjectNotFoundError("Project not found.")
    return project


def _get_project_conversation(
    db: Session,
    project_id: UUID,
    conversation_id: UUID,
    *,
    lock: bool = False,
) -> Conversation:
    statement = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.project_id == project_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    conversation = db.scalar(statement)
    if conversation is None:
        raise ConversationNotFoundError("Conversation not found.")
    return conversation


def create_conversation(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_data: ConversationCreate,
) -> Conversation:
    """Create a main conversation in a project owned by the user."""
    try:
        project = _get_owned_project(db, user_id, project_id, lock=True)
        conversation = Conversation(
            project_id=project.id,
            title=conversation_data.title,
        )
        db.add(conversation)
        db.commit()
        db.refresh(conversation)
        return conversation
    except Exception:
        db.rollback()
        raise


def create_branch(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    parent_conversation_id: UUID,
    branch_data: BranchCreate,
) -> Conversation:
    """Create a one-level branch at an assistant message in a main conversation."""
    try:
        project = _get_owned_project(db, user_id, project_id, lock=True)
        parent_conversation = _get_project_conversation(
            db,
            project.id,
            parent_conversation_id,
            lock=True,
        )
        if (
            parent_conversation.parent_conversation_id is not None
            or parent_conversation.parent_message_id is not None
        ):
            raise ConversationBranchNotAllowedError(
                "Branches can only be created from a main conversation."
            )

        parent_message = db.scalar(
            select(Message).where(
                Message.id == branch_data.parent_message_id,
                Message.conversation_id == parent_conversation.id,
            )
        )
        if parent_message is None:
            raise ParentMessageNotFoundError(
                "The parent message does not belong to the conversation."
            )
        if parent_message.role != "assistant":
            raise ConversationBranchNotAllowedError(
                "Branches can only start from assistant messages."
            )

        branch = Conversation(
            project_id=project.id,
            title=branch_data.title,
            parent_conversation_id=parent_conversation.id,
            parent_message_id=parent_message.id,
        )
        db.add(branch)
        db.commit()
        db.refresh(branch)
        return branch
    except Exception:
        db.rollback()
        raise


def get_project_conversations(
    db: Session, user_id: UUID, project_id: UUID
) -> list[Conversation]:
    """List main conversations in an owned project, newest updated first."""
    project = _get_owned_project(db, user_id, project_id)
    conversations = db.scalars(
        select(Conversation)
        .where(
            Conversation.project_id == project.id,
            Conversation.parent_conversation_id.is_(None),
            Conversation.parent_message_id.is_(None),
        )
        .order_by(Conversation.updated_at.desc())
    ).all()
    return list(conversations)


def get_conversation(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
) -> Conversation:
    """Retrieve a conversation only when its project belongs to the user."""
    project = _get_owned_project(db, user_id, project_id)
    return _get_project_conversation(db, project.id, conversation_id)


def get_conversation_branches(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    parent_conversation_id: UUID,
) -> list[Conversation]:
    """List branches of an owned main conversation, newest updated first."""
    project = _get_owned_project(db, user_id, project_id)
    parent_conversation = _get_project_conversation(
        db, project.id, parent_conversation_id
    )
    if (
        parent_conversation.parent_conversation_id is not None
        or parent_conversation.parent_message_id is not None
    ):
        raise ConversationBranchNotAllowedError(
            "Branches can only be listed for a main conversation."
        )

    branches = db.scalars(
        select(Conversation)
        .where(
            Conversation.project_id == project.id,
            Conversation.parent_conversation_id == parent_conversation.id,
            Conversation.parent_message_id.is_not(None),
        )
        .order_by(Conversation.updated_at.desc())
    ).all()
    return list(branches)


def update_conversation(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
    conversation_data: ConversationUpdate,
) -> Conversation:
    """Update only the title of a conversation in an owned project."""
    try:
        project = _get_owned_project(db, user_id, project_id, lock=True)
        conversation = _get_project_conversation(
            db, project.id, conversation_id, lock=True
        )
        updates = conversation_data.model_dump(exclude_unset=True)
        if "title" in updates:
            conversation.title = updates["title"]
        conversation.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(conversation)
        return conversation
    except Exception:
        db.rollback()
        raise


def delete_conversation(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
) -> None:
    """Delete an owned conversation, relying on model cascades for branches and messages."""
    try:
        project = _get_owned_project(db, user_id, project_id, lock=True)
        conversation = _get_project_conversation(
            db, project.id, conversation_id, lock=True
        )
        if (
            conversation.parent_conversation_id is None
            and conversation.parent_message_id is None
        ):
            _ = conversation.branches
        db.delete(conversation)
        db.commit()
    except Exception:
        db.rollback()
        raise

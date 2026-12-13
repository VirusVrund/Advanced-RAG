from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint(
            "(parent_conversation_id IS NULL AND parent_message_id IS NULL) OR "
            "(parent_conversation_id IS NOT NULL AND parent_message_id IS NOT NULL)",
            name="ck_conversations_parent_fields",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PostgreSQLUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    parent_conversation_id: Mapped[UUID | None] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        ForeignKey(
            "conversations.id",
            name="fk_conversations_parent_conversation_id_conversations",
            ondelete="CASCADE",
        ),
        nullable=True,
        index=True,
    )
    parent_message_id: Mapped[UUID | None] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        ForeignKey(
            "messages.id",
            name="fk_conversations_parent_message_id_messages",
            ondelete="CASCADE",
            use_alter=True,
        ),
        nullable=True,
        index=True,
    )
    project_id: Mapped[UUID] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    project: Mapped[Project] = relationship(back_populates="conversations")
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        foreign_keys="Message.conversation_id",
    )
    parent_conversation: Mapped[Conversation | None] = relationship(
        "Conversation",
        back_populates="branches",
        foreign_keys=[parent_conversation_id],
        remote_side=[id],
    )
    branches: Mapped[list[Conversation]] = relationship(
        "Conversation",
        back_populates="parent_conversation",
        cascade="all, delete-orphan",
        foreign_keys=[parent_conversation_id],
        passive_deletes=True,
    )
    parent_message: Mapped[Message | None] = relationship(
        "Message",
        back_populates="branch_conversations",
        foreign_keys=[parent_message_id],
    )

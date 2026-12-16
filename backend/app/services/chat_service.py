"""Process and persist a grounded conversation turn."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from time import perf_counter
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.retrieval.answer_generator import generate_answer
from app.retrieval.context_builder import build_conversation_context
from app.retrieval.coverage_checker import CoverageStatus
from app.retrieval.dense_retriever import get_ready_project_mode
from app.retrieval.query_planner import plan_query
from app.retrieval.retrieval_orchestrator import run_retrieval_orchestrator
from app.schemas.message import MessageResponse, MessageSourceResponse
from app.services.conversation_service import get_conversation
from app.services.message_service import (
    InvalidMessageError,
    add_message_sources,
    create_message,
)

logger = logging.getLogger(__name__)


class ChatCitation(MessageSourceResponse):
    reference: str


class ChatResponse(BaseModel):
    user_message: MessageResponse
    assistant_message: MessageResponse
    citations: list[ChatCitation]
    coverage_status: CoverageStatus


@contextmanager
def _timed_stage(stage: str) -> Iterator[dict[str, int | bool]]:
    start = perf_counter()
    details: dict[str, int | bool] = {}
    try:
        yield details
    except Exception:
        details = {"failed": True}
        raise
    finally:
        logger.info(
            "Chat stage=%s elapsed_ms=%.1f%s",
            stage, (perf_counter() - start) * 1000,
            "".join(f" {key}={value}" for key, value in details.items()),
        )


def process_chat_message(
    db: Session,
    user_id: UUID,
    project_id: UUID,
    conversation_id: UUID,
    question: str,
) -> ChatResponse:
    """Process a chat turn using an idle session whose transactions this service owns."""
    with _timed_stage("total"):
        if db.in_transaction():
            raise ValueError("Chat requires a database session without an active transaction.")

        with _timed_stage("context") as details, db.begin():
            project_mode = get_ready_project_mode(db, user_id, project_id)
            get_conversation(db, user_id, project_id, conversation_id)
            if not isinstance(question, str) or not question.strip():
                raise InvalidMessageError("Question must be a non-empty string.")
            context = build_conversation_context(db, user_id, project_id, conversation_id)
            details.update(
                main_messages=len(context.main_history),
                branch_messages=len(context.branch_history),
                has_branching_anchor=context.branching_message is not None,
            )

        with _timed_stage("query_planning") as details:
            plan = plan_query(question, project_mode, context)
            details.update(
                rewritten=plan.requires_rewriting,
                decomposed=plan.requires_decomposition,
                retrieval_queries=len(plan.retrieval_queries),
                fallback=plan.used_fallback,
            )
        with _timed_stage("retrieval"):
            retrieval = run_retrieval_orchestrator(
                db, user_id=user_id, project_id=project_id, plan=plan,
            )
        with _timed_stage("answer_generation"):
            answer = generate_answer(question, project_mode, context, retrieval)

        with _timed_stage("persistence") as details, db.begin():
            get_ready_project_mode(db, user_id, project_id, lock=True)
            created_at = datetime.now(timezone.utc)
            user_message = create_message(
                db, user_id, project_id, conversation_id, "user", question,
                commit=False, created_at=created_at,
            )
            # PostgreSQL's transaction timestamp would be equal for both inserts.
            assistant_message = create_message(
                db, user_id, project_id, conversation_id, "assistant", answer.answer_text,
                commit=False, created_at=created_at + timedelta(microseconds=1),
            )
            sources = []
            if answer.citations:
                sources = add_message_sources(
                    db, user_id, project_id, conversation_id, assistant_message.id,
                    [citation.source for citation in answer.citations], commit=False,
                )
            citations = [
                ChatCitation(
                    **MessageSourceResponse.model_validate(source).model_dump(),
                    reference=citation.reference,
                )
                for citation, source in zip(answer.citations, sources, strict=True)
            ]
            response = ChatResponse(
                user_message=MessageResponse.model_validate(user_message),
                assistant_message=MessageResponse.model_validate(assistant_message),
                citations=citations,
                coverage_status=answer.coverage_status,
            )
            details["citations"] = len(citations)
        return response

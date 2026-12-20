"""Process and persist a grounded conversation turn."""

import logging
import hashlib
from dataclasses import replace
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import PureWindowsPath
from time import perf_counter
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.embeddings.vector_store import VectorStore
from app.retrieval.answer_generator import generate_answer
from app.retrieval.context_builder import build_conversation_context
from app.retrieval.dense_retriever import get_ready_project_mode, get_ready_project_snapshot
from app.retrieval.query_planner import plan_query
from app.retrieval.retrieval_orchestrator import run_retrieval_orchestrator
from app.schemas.message import CoverageStatus, MessageResponse, MessageSourceResponse
from app.services.conversation_service import get_conversation
from app.services.project_service import get_project
from app.services.storage_service import get_project_file_path
from app.services.project_lifecycle import pinned_revision
from app.services.message_service import (
    InvalidMessageError,
    add_message_sources,
    create_message,
)

logger = logging.getLogger(__name__)


class InvalidFileScopeError(ValueError):
    """The requested file cannot be used as this turn's retrieval scope."""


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
    *, file_path: str | None = None,
) -> ChatResponse:
    """Process a chat turn using an idle session whose transactions this service owns."""
    with _timed_stage("total"), pinned_revision(user_id, project_id):
        if db.in_transaction():
            raise ValueError("Chat requires a database session without an active transaction.")

        with _timed_stage("context") as details, db.begin():
            project_mode, generation = get_ready_project_snapshot(db, user_id, project_id)
            legacy_filename = None
            if project_mode == "documentation" and generation is None:
                legacy_filename = get_project(db, user_id, project_id).source_location.rsplit("/", 1)[-1]
            get_conversation(db, user_id, project_id, conversation_id)
            if not isinstance(question, str) or not question.strip():
                raise InvalidMessageError("Question must be a non-empty string.")
            if file_path is not None and project_mode != "code":
                raise InvalidFileScopeError("File scope requires a code project.")
            context = build_conversation_context(db, user_id, project_id, conversation_id)
            details.update(
                main_messages=len(context.main_history),
                branch_messages=len(context.branch_history),
                has_branching_anchor=context.branching_message is not None,
            )

        if file_path is not None:
            if (not isinstance(file_path, str) or PureWindowsPath(file_path).anchor
                    or any(part in {"", ".", ".."} for part in file_path.split("/"))):
                raise InvalidFileScopeError("Select an exact repository-relative file path.")
            if not VectorStore().at_generation(user_id, project_id, generation).has_indexed_file(user_id=user_id, project_id=project_id, file_path=file_path):
                raise InvalidFileScopeError("The selected file is not indexed in this project.")
            logger.info("Chat file scope=%s", ascii(file_path)[:512])

        with _timed_stage("query_planning") as details:
            plan = plan_query(question, project_mode, context, file_path=file_path)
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
        if legacy_filename and any(not item.chunk.metadata.get("source_revision") for item in retrieval.final_evidence):
            # Legacy uploads were immutable once ready. The shared activity lock pins the
            # original managed source until this turn and its citations are committed.
            digest = hashlib.sha256(get_project_file_path(user_id, project_id, legacy_filename).read_bytes()).hexdigest()
            evidence = []
            for item in retrieval.final_evidence:
                metadata = item.chunk.metadata
                if metadata.get("file_path") == legacy_filename and not metadata.get("source_revision"):
                    item = replace(item, chunk=replace(item.chunk, metadata={**metadata, "source_revision": digest}))
                evidence.append(item)
            retrieval = replace(retrieval, final_evidence=tuple(evidence))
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
                coverage_status=answer.coverage_status,
            )
            sources = []
            if answer.citations:
                sources = add_message_sources(
                    db, user_id, project_id, conversation_id, assistant_message.id,
                    [citation.source.model_copy(update={"reference": citation.reference})
                     for citation in answer.citations],
                    commit=False,
                )
            citations = [ChatCitation.model_validate(source) for source in sources]
            response = ChatResponse(
                user_message=MessageResponse.model_validate(user_message),
                assistant_message=MessageResponse.model_validate(assistant_message),
                citations=citations,
                coverage_status=answer.coverage_status,
            )
            details["citations"] = len(citations)
        return response

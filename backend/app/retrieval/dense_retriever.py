"""Dense retrieval for an authenticated user's indexed project."""

from contextlib import nullcontext
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.services.project_lifecycle import revision_reader

from app.embeddings.embedding_service import embed_query
from app.embeddings.vector_store import (
    VectorStore,
    VectorStoreError,
    resolve_top_k,
)
from app.services.project_service import get_project


class ProjectNotReadyError(ValueError):
    """Raised when a project's index is not ready for retrieval."""


def get_ready_project_snapshot(
    db: Session, user_id: UUID, project_id: UUID, *, lock: bool = False,
) -> tuple[str, UUID | None]:
    """Return the mode of an owned, ready project without retaining a lookup transaction."""
    with nullcontext() if db.in_transaction() else db.begin():
        project = get_project(db, user_id, project_id, lock=lock)
        if project.status != "ready":
            raise ProjectNotReadyError("Project is not ready for retrieval.")
        return project.mode, project.active_generation


def get_ready_project_mode(db: Session, user_id: UUID, project_id: UUID, *, lock: bool = False) -> str:
    return get_ready_project_snapshot(db, user_id, project_id, lock=lock)[0]


@dataclass(frozen=True)
class RetrievalResult:
    vector_id: str
    chunk_id: str
    text: str
    metadata: dict[str, str | int | float | bool]
    cosine_distance: float
    cosine_similarity: float
    rank: int


@revision_reader
def retrieve(
    db: Session, *, user_id: UUID, project_id: UUID, query: str,
    top_k: int | None = None, vector_store: VectorStore | None = None,
    file_path: str | None = None,
) -> list[RetrievalResult]:
    """Return ranked chunks from an owned, ready project."""
    top_k = resolve_top_k(top_k)
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Query must be a non-empty string.")
    project_mode, generation = get_ready_project_snapshot(db, user_id, project_id)
    embedding = embed_query(query, project_mode)
    store = vector_store if vector_store is not None else VectorStore()
    store = store.at_generation(user_id, project_id, generation)
    matches = store.similarity_search(
        embedding, user_id=user_id, project_id=project_id, top_k=top_k, file_path=file_path,
    )
    results = []
    for rank, match in enumerate(matches, start=1):
        chunk_id = match.metadata.get("chunk_id")
        if not isinstance(chunk_id, str) or not chunk_id:
            raise VectorStoreError("Retrieved vector is missing its original chunk ID.")
        results.append(RetrievalResult(
            vector_id=match.vector_id,
            chunk_id=chunk_id,
            text=match.text,
            metadata=match.metadata,
            cosine_distance=match.cosine_distance,
            cosine_similarity=1.0 - match.cosine_distance,
            rank=rank,
        ))
    return results

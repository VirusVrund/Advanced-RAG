"""Fuse dense and BM25 rankings with weighted Reciprocal Rank Fusion."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeVar
from uuid import UUID

from sqlalchemy.orm import Session

from app.services.project_lifecycle import revision_reader

from app.embeddings.vector_store import VectorStore, validate_top_k
from app.retrieval import dense_retriever, sparse_retriever

_Match = TypeVar(
    "_Match",
    bound=dense_retriever.RetrievalResult | sparse_retriever.SparseRetrievalResult,
)


@dataclass(frozen=True)
class HybridRetrievalResult:
    vector_id: str
    chunk_id: str
    text: str
    metadata: dict[str, str | int | float | bool]
    dense_rank: int | None
    cosine_similarity: float | None
    sparse_rank: int | None
    bm25_score: float | None
    rrf_score: float
    rank: int


def _first_match_by_id(matches: Sequence[_Match]) -> dict[str, _Match]:
    by_id: dict[str, _Match] = {}
    for match in matches:
        by_id.setdefault(match.vector_id, match)
    return by_id


@revision_reader
def retrieve(
    db: Session,
    *,
    user_id: UUID,
    project_id: UUID,
    query: str,
    top_k: int = 10,
    dense_top_k: int = 20,
    sparse_top_k: int = 20,
    rrf_constant: int = 60,
    dense_weight: float = 1.0,
    sparse_weight: float = 1.0,
    vector_store: VectorStore | None = None,
    sparse: sparse_retriever.SparseRetriever | None = None,
    file_path: str | None = None,
) -> list[HybridRetrievalResult]:
    """Run both retrievers and fuse their results by vector ID.

    Pass an existing sparse retriever configured for the same store when using
    a custom store, so its cache can be reused across queries.
    """
    for limit in (top_k, dense_top_k, sparse_top_k):
        validate_top_k(limit)
    if type(rrf_constant) is not int or rrf_constant < 0:
        raise ValueError("rrf_constant must be a non-negative integer.")
    for weight in (dense_weight, sparse_weight):
        if type(weight) not in (int, float) or not math.isfinite(weight) or weight < 0:
            raise ValueError("Retrieval weights must be finite and non-negative.")

    dense_matches = dense_retriever.retrieve(
        db, user_id=user_id, project_id=project_id, query=query,
        top_k=dense_top_k, vector_store=vector_store, file_path=file_path,
    )
    if sparse is not None:
        search_sparse = sparse.retrieve
    elif vector_store is not None:
        search_sparse = sparse_retriever.SparseRetriever(vector_store=vector_store).retrieve
    else:
        search_sparse = sparse_retriever.retrieve
    sparse_matches = search_sparse(
        db, user_id=user_id, project_id=project_id, query=query, top_k=sparse_top_k,
        file_path=file_path,
    )

    dense_by_id = _first_match_by_id(dense_matches)
    sparse_by_id = _first_match_by_id(sparse_matches)
    scored = []
    for vector_id in dense_by_id.keys() | sparse_by_id.keys():
        dense = dense_by_id.get(vector_id)
        keyword = sparse_by_id.get(vector_id)
        dense_score = dense_weight / (rrf_constant + dense.rank) if dense else 0.0
        sparse_score = sparse_weight / (rrf_constant + keyword.rank) if keyword else 0.0
        scored.append((dense_score + sparse_score, vector_id, dense, keyword))
    scored.sort(key=lambda item: (-item[0], item[1]))

    results = []
    for rank, (score, vector_id, dense, keyword) in enumerate(scored[:top_k], start=1):
        chunk = dense if dense is not None else keyword
        assert chunk is not None
        results.append(HybridRetrievalResult(
            vector_id=vector_id,
            chunk_id=chunk.chunk_id,
            text=chunk.text,
            metadata=dict(chunk.metadata),
            dense_rank=dense.rank if dense else None,
            cosine_similarity=dense.cosine_similarity if dense else None,
            sparse_rank=keyword.rank if keyword else None,
            bm25_score=keyword.bm25_score if keyword else None,
            rrf_score=score,
            rank=rank,
        ))
    return results

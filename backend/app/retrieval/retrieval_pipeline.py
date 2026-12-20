"""Consolidate hybrid searches from a query plan and rerank the shared pool."""

import logging
from collections import Counter
from dataclasses import dataclass, replace
from uuid import UUID

from sqlalchemy.orm import Session

from app.services.project_lifecycle import revision_reader

from app.embeddings.vector_store import VectorStore, validate_top_k
from app.retrieval import hybrid_retriever, reranker, sparse_retriever
from app.retrieval.dense_retriever import get_ready_project_mode
from app.retrieval.query_planner import QueryPlan

logger = logging.getLogger(__name__)

_RRF_CONSTANT = 60
_MIN_CANDIDATES_PER_QUERY = 2
_SIMPLE_CANDIDATES = 8
_DECOMPOSED_CANDIDATES_PER_QUERY = 10
_CONSOLIDATED_LIMIT = 12


@dataclass(frozen=True)
class SubqueryAssociation:
    query: str
    hybrid_rank: int
    hybrid_rrf_score: float
    dense_rank: int | None
    cosine_similarity: float | None
    sparse_rank: int | None
    bm25_score: float | None


@dataclass(frozen=True)
class SelectedChunk:
    """The chunk's inherited rank is its position in the consolidated pool."""

    chunk: reranker.RerankedResult
    subquery_associations: tuple[SubqueryAssociation, ...]
    consolidation_rrf_score: float
    final_rank: int


@dataclass(frozen=True)
class SubqueryRepresentation:
    query: str
    reranked_pool_count: int
    final_count: int


@dataclass(frozen=True)
class RetrievalPipelineResult:
    """Candidate counts are aligned with executed_retrieval_queries."""

    original_query: str
    standalone_query: str
    executed_retrieval_queries: tuple[str, ...]
    final_chunks: tuple[SelectedChunk, ...]
    subqueries_without_candidates: tuple[str, ...]
    candidate_counts: tuple[int, ...]
    unique_candidate_count: int
    consolidated_candidate_count: int
    subquery_representation: tuple[SubqueryRepresentation, ...] = ()
    retrieved_vector_ids: tuple[str, ...] = ()


def _select_for_coverage(
    ranked: list[reranker.RerankedResult],
    associations: dict[str, dict[str, SubqueryAssociation]],
    limit: int,
) -> list[reranker.RerankedResult]:
    """Reserve a first and second match where possible, then fill by relevance."""
    represented: Counter[str] = Counter()
    selected = []
    remaining = list(ranked)
    for target in (1, 2):
        while remaining and len(selected) < limit:
            needed = {
                query
                for chunk in remaining
                for query in associations[chunk.vector_id]
                if represented[query] < target
            }
            if not needed:
                break
            eligible = [
                chunk for chunk in remaining
                if not needed.isdisjoint(associations[chunk.vector_id])
            ]
            if limit - len(selected) < len(needed):
                # When slots are scarce, prefer a match that covers more gaps.
                # Ties follow the original reranker order.
                best = max(
                    eligible,
                    key=lambda chunk: len(needed.intersection(associations[chunk.vector_id])),
                )
            else:
                best = eligible[0]
            selected.append(best)
            remaining.remove(best)
            represented.update(associations[best.vector_id].keys())
    selected.extend(remaining[:limit - len(selected)])
    return sorted(selected, key=lambda chunk: chunk.reranked_rank)


@revision_reader
def run_retrieval_pipeline(
    db: Session,
    *,
    user_id: UUID,
    project_id: UUID,
    plan: QueryPlan,
    candidates_per_query: int | None = None,
    consolidated_limit: int = _CONSOLIDATED_LIMIT,
    simple_top_k: int = 5,
    decomposed_top_k: int = 10,
    vector_store: VectorStore | None = None,
    sparse: sparse_retriever.SparseRetriever | None = None,
) -> RetrievalPipelineResult:
    """Search each distinct query and rerank once using the standalone query."""
    if candidates_per_query is None:
        candidates_per_query = (
            _DECOMPOSED_CANDIDATES_PER_QUERY
            if plan.requires_decomposition else _SIMPLE_CANDIDATES
        )
    for limit in (candidates_per_query, consolidated_limit, simple_top_k, decomposed_top_k):
        validate_top_k(limit)
    if candidates_per_query < _MIN_CANDIDATES_PER_QUERY:
        raise ValueError("candidates_per_query must be at least two.")

    project_mode = get_ready_project_mode(db, user_id, project_id)
    if sparse is None and vector_store is not None:
        sparse = sparse_retriever.SparseRetriever(vector_store=vector_store)

    queries = tuple(dict.fromkeys(query.strip() for query in plan.retrieval_queries))
    by_id: dict[str, hybrid_retriever.HybridRetrievalResult] = {}
    associations: dict[str, dict[str, SubqueryAssociation]] = {}
    reserved_ids: set[str] = set()
    empty_queries = []
    counts = []
    for query in queries:
        matches = hybrid_retriever.retrieve(
            db, user_id=user_id, project_id=project_id, query=query,
            top_k=candidates_per_query, vector_store=vector_store, sparse=sparse,
            file_path=plan.file_path,
        )
        counts.append(len(matches))
        if not matches:
            empty_queries.append(query)
        reserved_ids.update(match.vector_id for match in matches[:_MIN_CANDIDATES_PER_QUERY])
        for match in matches:
            by_id.setdefault(match.vector_id, match)
            associations.setdefault(match.vector_id, {}).setdefault(query, SubqueryAssociation(
                query=query,
                hybrid_rank=match.rank,
                hybrid_rrf_score=match.rrf_score,
                dense_rank=match.dense_rank,
                cosine_similarity=match.cosine_similarity,
                sparse_rank=match.sparse_rank,
                bm25_score=match.bm25_score,
            ))

    if len(reserved_ids) > consolidated_limit:
        raise ValueError("consolidated_limit is too small for reserved subquery candidates.")
    scores = {
        vector_id: sum(1 / (_RRF_CONSTANT + hit.hybrid_rank) for hit in hits.values())
        for vector_id, hits in associations.items()
    }
    ranked_ids = sorted(by_id, key=lambda vector_id: (-scores[vector_id], vector_id))
    # Fill remaining slots by fused rank and preserve fused ordering in the pool.
    extra_ids = [vector_id for vector_id in ranked_ids if vector_id not in reserved_ids]
    pool_ids = reserved_ids | set(extra_ids[:consolidated_limit - len(reserved_ids)])
    pool = [
        replace(by_id[vector_id], rank=rank)
        for rank, vector_id in enumerate(
            (candidate_id for candidate_id in ranked_ids if candidate_id in pool_ids), start=1,
        )
    ]
    final = ()
    before_counts: Counter[str] = Counter()
    final_counts: Counter[str] = Counter()
    if pool:
        ranked = reranker.rerank(plan.standalone_query, project_mode, pool, top_k=len(pool))
        limit = decomposed_top_k if plan.requires_decomposition else simple_top_k
        selected = _select_for_coverage(ranked, associations, limit)
        before_counts.update(query for chunk in ranked for query in associations[chunk.vector_id])
        final_counts.update(query for chunk in selected for query in associations[chunk.vector_id])
        final = tuple(
            SelectedChunk(
                chunk=chunk,
                subquery_associations=tuple(associations[chunk.vector_id].values()),
                consolidation_rrf_score=scores[chunk.vector_id],
                final_rank=rank,
            )
            for rank, chunk in enumerate(selected, start=1)
        )
    logger.info(
        "Initial retrieval candidates_per_query=%s unique_candidates=%d rerank_pool=%d selected_chunks=%d",
        counts, len(by_id), len(pool), len(final),
    )
    return RetrievalPipelineResult(
        original_query=plan.original_query,
        standalone_query=plan.standalone_query,
        executed_retrieval_queries=queries,
        final_chunks=final,
        subqueries_without_candidates=tuple(empty_queries),
        candidate_counts=tuple(counts),
        unique_candidate_count=len(by_id),
        consolidated_candidate_count=len(pool),
        subquery_representation=tuple(
            SubqueryRepresentation(query, before_counts[query], final_counts[query])
            for query in queries
        ),
        retrieved_vector_ids=tuple(by_id),
    )

"""Retrieve evidence and optionally follow up on a semantic coverage gap."""

import logging
from dataclasses import dataclass, replace
from uuid import UUID

from sqlalchemy.orm import Session

from app.services.project_lifecycle import revision_reader

from app.embeddings.vector_store import VectorStore, validate_top_k
from app.retrieval import hybrid_retriever, reranker, sparse_retriever
from app.retrieval.coverage_checker import CoverageResult, check_coverage
from app.retrieval.dense_retriever import get_ready_project_mode
from app.retrieval.query_planner import QueryPlan
from app.retrieval.retrieval_pipeline import (
    SelectedChunk,
    SubqueryAssociation,
    run_retrieval_pipeline,
)

_RRF_CONSTANT = 60
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FollowUpQuery:
    query: str
    target_subqueries: tuple[str, ...]


@dataclass(frozen=True)
class RetryInfo:
    rounds_executed: int
    follow_up_queries: tuple[FollowUpQuery, ...]
    new_candidates: int
    reranked_candidates: int
    stop_reason: str


@dataclass(frozen=True)
class RetrievalOrchestrationResult:
    query_plan: QueryPlan
    final_evidence: tuple[SelectedChunk, ...]
    coverage: CoverageResult
    executed_queries: tuple[str, ...]
    retry: RetryInfo


def _query_key(query: str) -> str:
    # Keep identifier casing significant for repository searches.
    return " ".join(query.split())


def _follow_ups(
    coverage: CoverageResult, executed: tuple[str, ...], limit: int,
) -> tuple[FollowUpQuery, ...]:
    seen = {_query_key(query) for query in executed}
    targets: dict[str, list[str]] = {}
    for row in coverage.subqueries:
        if row.status == "sufficient" or not row.suggested_retrieval_query:
            continue
        query = _query_key(row.suggested_retrieval_query)
        if not query or query in seen:
            continue
        targets.setdefault(query, []).append(row.query)
    return tuple(
        FollowUpQuery(query, tuple(subqueries))
        for query, subqueries in list(targets.items())[:limit]
    )


def _merge_evidence(
    initial: tuple[SelectedChunk, ...],
    new: list[SelectedChunk],
    coverage: CoverageResult,
    follow_ups: tuple[FollowUpQuery, ...],
    limit: int,
) -> tuple[SelectedChunk, ...]:
    supporting_ids = {
        chunk_id for row in coverage.subqueries for chunk_id in row.supporting_chunk_ids
    }
    chosen = {
        row.chunk.vector_id: row for row in initial if row.chunk.chunk_id in supporting_ids
    }
    targets = {item.query: set(item.target_subqueries) for item in follow_ups}
    uncovered = {query for item in follow_ups for query in item.target_subqueries}
    for row in new:
        if len(chosen) >= limit:
            break
        covered = set().union(*(targets[hit.query] for hit in row.subquery_associations))
        if uncovered.intersection(covered):
            chosen[row.chunk.vector_id] = row
            uncovered.difference_update(covered)

    def relevance(row: SelectedChunk) -> tuple[float, str]:
        return -row.chunk.relevance_score, row.chunk.vector_id

    for row in sorted([*initial, *new], key=relevance):
        if len(chosen) >= limit:
            break
        chosen.setdefault(row.chunk.vector_id, row)
    return tuple(
        replace(row, final_rank=rank)
        for rank, row in enumerate(sorted(chosen.values(), key=relevance), start=1)
    )


@revision_reader
def run_retrieval_orchestrator(
    db: Session,
    *,
    user_id: UUID,
    project_id: UUID,
    plan: QueryPlan,
    max_retry_rounds: int = 1,
    max_additional_queries: int = 3,
    candidates_per_additional_query: int = 5,
    additional_rerank_limit: int = 10,
    final_evidence_limit: int = 15,
    vector_store: VectorStore | None = None,
    sparse: sparse_retriever.SparseRetriever | None = None,
) -> RetrievalOrchestrationResult:
    """Use a validated plan and perform at most one targeted follow-up round."""
    for value, minimum, maximum, name in (
        (max_retry_rounds, 0, 1, "max_retry_rounds"),
        (max_additional_queries, 0, 3, "max_additional_queries"),
        (additional_rerank_limit, 1, 10, "additional_rerank_limit"),
        (final_evidence_limit, 1, 15, "final_evidence_limit"),
    ):
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be an integer between {minimum} and {maximum}.")
    validate_top_k(candidates_per_additional_query)
    if sparse is None and vector_store is not None:
        sparse = sparse_retriever.SparseRetriever(vector_store=vector_store)
    initial = run_retrieval_pipeline(
        db, user_id=user_id, project_id=project_id, plan=plan,
        simple_top_k=min(5, final_evidence_limit),
        decomposed_top_k=min(10, final_evidence_limit),
        vector_store=vector_store, sparse=sparse,
    )
    coverage = check_coverage(plan, initial)
    logger.info(
        "Coverage round=initial status=%s assessment_failed=%s",
        coverage.overall_status, coverage.assessment_failed,
    )
    evidence = initial.final_chunks
    executed = initial.executed_retrieval_queries

    def finish(
        reason: str, *, follow_ups: tuple[FollowUpQuery, ...] = (),
        new_count: int = 0, reranked_count: int = 0,
    ) -> RetrievalOrchestrationResult:
        retry = RetryInfo(int(bool(follow_ups)), follow_ups, new_count, reranked_count, reason)
        logger.info(
            "Targeted retrieval stop_reason=%s retry_rounds=%d follow_up_queries=%d "
            "new_candidates=%d reranked_candidates=%d final_evidence=%d",
            retry.stop_reason, retry.rounds_executed, len(retry.follow_up_queries),
            retry.new_candidates, retry.reranked_candidates, len(evidence),
        )
        return RetrievalOrchestrationResult(
            plan, evidence, coverage, executed,
            retry,
        )

    if coverage.assessment_failed:
        return finish("assessment_failed")
    if coverage.overall_status == "sufficient":
        return finish("sufficient")
    if not max_retry_rounds or not max_additional_queries:
        return finish("retry_disabled")
    follow_ups = _follow_ups(coverage, executed, max_additional_queries)
    if not follow_ups:
        return finish("no_new_queries")

    project_mode = get_ready_project_mode(db, user_id, project_id)
    seen_ids = set(initial.retrieved_vector_ids)
    seen_ids.update(row.chunk.vector_id for row in evidence)
    candidates: dict[str, hybrid_retriever.HybridRetrievalResult] = {}
    hits: dict[str, dict[str, SubqueryAssociation]] = {}
    for follow_up in follow_ups:
        matches = hybrid_retriever.retrieve(
            db, user_id=user_id, project_id=project_id, query=follow_up.query,
            top_k=candidates_per_additional_query, vector_store=vector_store, sparse=sparse,
            file_path=plan.file_path,
        )
        for match in matches:
            if match.vector_id in seen_ids:
                continue
            candidates.setdefault(match.vector_id, match)
            hits.setdefault(match.vector_id, {}).setdefault(follow_up.query, SubqueryAssociation(
                query=follow_up.query, hybrid_rank=match.rank, hybrid_rrf_score=match.rrf_score,
                dense_rank=match.dense_rank, cosine_similarity=match.cosine_similarity,
                sparse_rank=match.sparse_rank, bm25_score=match.bm25_score,
            ))
    executed += tuple(item.query for item in follow_ups)
    if not candidates:
        return finish("no_new_evidence", follow_ups=follow_ups)

    scores = {
        vector_id: sum(1 / (_RRF_CONSTANT + hit.hybrid_rank) for hit in matches.values())
        for vector_id, matches in hits.items()
    }
    ordered_ids = sorted(candidates, key=lambda vector_id: (-scores[vector_id], vector_id))
    pool = [
        replace(candidates[vector_id], rank=rank)
        for rank, vector_id in enumerate(ordered_ids[:additional_rerank_limit], start=1)
    ]
    ranked = reranker.rerank(plan.standalone_query, project_mode, pool, top_k=len(pool))
    new = [
        SelectedChunk(
            chunk=chunk, subquery_associations=tuple(hits[chunk.vector_id].values()),
            consolidation_rrf_score=scores[chunk.vector_id], final_rank=chunk.reranked_rank,
        )
        for chunk in ranked
    ]
    merged = _merge_evidence(evidence, new, coverage, follow_ups, final_evidence_limit)
    if {row.chunk.vector_id for row in merged} == {row.chunk.vector_id for row in evidence}:
        return finish("no_new_evidence", follow_ups=follow_ups,
                      new_count=len(candidates), reranked_count=len(ranked))
    evidence = merged
    # Coverage still assesses the original plan, using evidence from both rounds.
    coverage = check_coverage(plan, replace(initial, final_chunks=evidence))
    logger.info(
        "Coverage round=follow_up status=%s assessment_failed=%s",
        coverage.overall_status, coverage.assessment_failed,
    )
    reason = "assessment_failed" if coverage.assessment_failed else (
        "sufficient" if coverage.overall_status == "sufficient" else "retry_budget_exhausted"
    )
    return finish(reason, follow_ups=follow_ups,
                  new_count=len(candidates), reranked_count=len(ranked))

"""CPU reranking of hybrid retrieval candidates with Qwen3."""

import logging
import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from time import perf_counter
from uuid import UUID

from sqlalchemy.orm import Session

from app.services.project_lifecycle import revision_reader

from app.embeddings.embedding_service import model_inference_lock
from app.embeddings.vector_store import VectorStore, validate_top_k
from app.retrieval import hybrid_retriever, sparse_retriever
from app.services.project_service import get_project

logger = logging.getLogger(__name__)

MODEL_NAME = "Qwen/Qwen3-Reranker-0.6B"
_INSTRUCTIONS = {
    "code": (
        "Given a natural language question about a software repository, determine whether "
        "the provided source code, documentation, or configuration contains information "
        "relevant to answering the question."
    ),
    "documentation": (
        "Given a user question, determine whether the provided document passage contains "
        "relevant information for answering the question."
    ),
}
_PREFIX = (
    '<|im_start|>system\nJudge whether the Document meets the requirements based on the '
    'Query and the Instruct provided. Note that the answer can only be "yes" or "no".'
    '<|im_end|>\n<|im_start|>user\n'
)
_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
_model_bundle = None


class RerankerError(RuntimeError):
    """Reranker setup or inference failed."""


class RerankerInputTooLongError(ValueError):
    """A query and candidate exceed the configured token budget."""


@dataclass(frozen=True)
class RerankedResult(hybrid_retriever.HybridRetrievalResult):
    """Inherited rank is the RRF rank. reranked_rank is the final position."""

    relevance_score: float
    reranked_rank: int


def _positive_setting(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer.") from exc
    if value < 1:
        raise ValueError(f"{name} must be a positive integer.")
    return value


def _load_model():
    """Called only while holding the shared inference lock."""
    global _model_bundle
    if _model_bundle is None:
        try:
            from transformers import AutoModelForCausalLM, AutoTokenizer

            tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME, padding_side="left")
            model = AutoModelForCausalLM.from_pretrained(
                MODEL_NAME, use_safetensors=True,
            ).to("cpu").eval()
            no_id, yes_id = (tokenizer.convert_tokens_to_ids(word) for word in ("no", "yes"))
            if no_id == yes_id or any(
                token_id is None or token_id == tokenizer.unk_token_id
                for token_id in (no_id, yes_id)
            ):
                raise ValueError("Tokenizer is missing distinct yes/no tokens.")
            _model_bundle = (tokenizer, model, no_id, yes_id)
        except Exception as exc:
            raise RerankerError("Could not load the Qwen reranker.") from exc
    return _model_bundle


def _document(candidate: hybrid_retriever.HybridRetrievalResult, project_mode: str) -> str:
    if project_mode == "documentation":
        return candidate.text
    context = []
    for label, key in (
        ("File", "file_path"), ("Symbol", "qualified_name"), ("Signature", "symbol_signature"),
    ):
        value = candidate.metadata.get(key)
        if value:
            context.append(f"{label}: {value}")
    return "\n".join(context + ["", candidate.text]) if context else candidate.text


def _score(
    query: str,
    project_mode: str,
    candidates: Sequence[hybrid_retriever.HybridRetrievalResult],
    batch_size: int,
    limit: int,
) -> list[float]:
    try:
        import torch
    except ImportError as exc:
        raise RerankerError("Could not load PyTorch for reranking.") from exc

    tokenizer, model, no_id, yes_id = _load_model()
    prefix = tokenizer.encode(_PREFIX, add_special_tokens=False)
    suffix = tokenizer.encode(_SUFFIX, add_special_tokens=False)
    instruction = _INSTRUCTIONS[project_mode]
    inputs = []
    for candidate in candidates:
        prompt = (
            f"<Instruct>: {instruction}\n<Query>: {query}\n"
            f"<Document>: {_document(candidate, project_mode)}"
        )
        body = tokenizer.encode(prompt, add_special_tokens=False, truncation=False)
        tokens = prefix + body + suffix
        if len(tokens) > limit:
            raise RerankerInputTooLongError(
                f"Chunk {candidate.chunk_id} requires {len(tokens)} reranker tokens "
                f"with the query and instruction. The limit is {limit}."
            )
        inputs.append(tokens)

    scores = []
    with torch.inference_mode():
        for start in range(0, len(inputs), batch_size):
            batch = tokenizer.pad(
                {"input_ids": inputs[start:start + batch_size]},
                padding=True, return_attention_mask=True, return_tensors="pt",
            )
            logits = model(**batch, use_cache=False, logits_to_keep=1).logits
            pair_logits = logits[:, -1, [no_id, yes_id]].float()
            scores.extend(torch.softmax(pair_logits, dim=-1)[:, 1].tolist())
    if len(scores) != len(candidates) or not all(math.isfinite(score) for score in scores):
        raise RerankerError("Reranker produced invalid scores.")
    return scores


def rerank(
    query: str,
    project_mode: str,
    candidates: Sequence[hybrid_retriever.HybridRetrievalResult],
    *,
    top_k: int = 5,
) -> list[RerankedResult]:
    """Score candidates and break equal-score ties by RRF rank, then vector ID."""
    validate_top_k(top_k)
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Query must be a non-empty string.")
    if project_mode not in _INSTRUCTIONS:
        raise ValueError("Invalid project mode for reranking.")
    if not candidates:
        return []
    limit = _positive_setting("RERANKER_MAX_INPUT_LENGTH", 2048)
    if limit > 32768:
        raise ValueError("RERANKER_MAX_INPUT_LENGTH cannot exceed the model limit of 32768.")
    batch_size = _positive_setting("RERANKER_BATCH_SIZE", 2)
    start = perf_counter()
    with model_inference_lock:
        try:
            scores = _score(query, project_mode, candidates, batch_size, limit)
        except (RerankerError, RerankerInputTooLongError):
            raise
        except Exception as exc:
            raise RerankerError("Qwen reranker inference failed.") from exc

    scored = sorted(
        zip(scores, candidates, strict=True),
        key=lambda item: (-item[0], item[1].rank, item[1].vector_id),
    )
    results = [
        RerankedResult(
            vector_id=candidate.vector_id, chunk_id=candidate.chunk_id,
            text=candidate.text, metadata=dict(candidate.metadata),
            dense_rank=candidate.dense_rank, cosine_similarity=candidate.cosine_similarity,
            sparse_rank=candidate.sparse_rank, bm25_score=candidate.bm25_score,
            rrf_score=candidate.rrf_score, rank=candidate.rank,
            relevance_score=score, reranked_rank=rank,
        )
        for rank, (score, candidate) in enumerate(scored[:top_k], start=1)
    ]
    logger.info(
        "Reranking candidates=%d returned=%d elapsed_ms=%.1f",
        len(candidates), len(results), (perf_counter() - start) * 1000,
    )
    return results


@revision_reader
def retrieve(
    db: Session,
    *,
    user_id: UUID,
    project_id: UUID,
    query: str,
    candidate_count: int = 10,
    top_k: int = 5,
    vector_store: VectorStore | None = None,
    sparse: sparse_retriever.SparseRetriever | None = None,
) -> list[RerankedResult]:
    """Run hybrid retrieval first, then rerank for the owned project's mode."""
    validate_top_k(candidate_count)
    validate_top_k(top_k)
    candidates = hybrid_retriever.retrieve(
        db, user_id=user_id, project_id=project_id, query=query,
        top_k=candidate_count, vector_store=vector_store, sparse=sparse,
    )
    if not candidates:
        return []
    project = get_project(db, user_id, project_id)
    return rerank(query, project.mode, candidates, top_k=top_k)

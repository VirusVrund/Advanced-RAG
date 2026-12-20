"""Project-scoped keyword retrieval over stored chunks."""

import re
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from uuid import UUID

from rank_bm25 import BM25Okapi
from sqlalchemy.orm import Session

from app.services.project_lifecycle import revision_reader

from app.embeddings.vector_store import (
    VectorStore,
    VectorStoreError,
    resolve_top_k,
)
from app.retrieval.dense_retriever import get_ready_project_snapshot

_COMPOUND = re.compile(r"\w+(?:[./\\]\w+)*")
_PATH_SEPARATOR = re.compile(r"[/\\]")
_IDENTIFIER_BOUNDARY = re.compile(r"_+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_REPOSITORY_FIELDS = ("file_path", "symbol_name", "qualified_name", "symbol_signature")

Metadata = dict[str, str | int | float | bool]


def tokenize(text: str) -> list[str]:
    """Keep whole terms, basename and identifier components, case-insensitively."""
    tokens = []
    for match in _COMPOUND.finditer(text):
        term = match.group()
        path_parts = _PATH_SEPARATOR.split(term)
        variants = [term.replace("\\", "/"), path_parts[-1]]
        for part in path_parts:
            variants.append(part)
            for identifier in part.split("."):
                variants.append(identifier)
                variants.extend(_IDENTIFIER_BOUNDARY.split(identifier))
        tokens.extend(dict.fromkeys(value.casefold() for value in variants if value))
    return tokens


@dataclass(frozen=True)
class SparseRetrievalResult:
    vector_id: str
    chunk_id: str
    text: str
    metadata: Metadata
    bm25_score: float
    rank: int


@dataclass(frozen=True)
class _Chunk:
    vector_id: str
    chunk_id: str
    text: str
    metadata: Metadata


@dataclass(frozen=True)
class _Index:
    chunks: list[_Chunk]
    model: BM25Okapi | None


class SparseRetriever:
    """Reuse a bounded in-memory index per owner and project for one vector store."""

    def __init__(self, *, vector_store: VectorStore | None = None, max_cached_projects: int = 16):
        if type(max_cached_projects) is not int or max_cached_projects < 1:
            raise ValueError("max_cached_projects must be a positive integer.")
        self._store = vector_store
        self._capacity = max_cached_projects
        self._cache: OrderedDict[tuple[UUID, UUID, UUID | None], _Index] = OrderedDict()
        self._lock = Lock()

    def invalidate_project(self, *, user_id: UUID, project_id: UUID) -> None:
        """Remove a project's cached index so the next retrieval rebuilds it."""
        with self._lock:
            for key in list(self._cache):
                if key[:2] == (user_id, project_id):
                    del self._cache[key]

    def _get_index(self, user_id: UUID, project_id: UUID, mode: str, generation: UUID | None = None) -> _Index:
        key = (user_id, project_id, generation)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            if self._store is None:
                self._store = VectorStore()
            store = self._store.at_generation(user_id, project_id, generation)
            rows = store.get_project_chunks(
                user_id=user_id, project_id=project_id, include_embeddings=False,
            )
            chunks = []
            corpus = []
            for vector_id, text, metadata in zip(
                rows["ids"], rows["documents"], rows["metadatas"], strict=True,
            ):
                if text is None or metadata is None:
                    raise VectorStoreError("Stored chunk is missing text or metadata.")
                if metadata.get("user_id") != str(user_id) or metadata.get("project_id") != str(project_id):
                    raise VectorStoreError("Stored chunk is outside the requested project scope.")
                chunk_id = metadata.get("chunk_id")
                if not isinstance(chunk_id, str) or not chunk_id:
                    raise VectorStoreError("Stored vector is missing its original chunk ID.")
                fields = [text]
                if mode == "code":
                    for field in _REPOSITORY_FIELDS:
                        value = metadata.get(field)
                        if isinstance(value, str) and value:
                            fields.append(value)
                terms = tokenize("\n".join(fields))
                if terms:
                    chunks.append(_Chunk(vector_id, chunk_id, text, metadata))
                    corpus.append(terms)
            index = _Index(chunks, BM25Okapi(corpus) if corpus else None)
            self._cache[key] = index
            if len(self._cache) > self._capacity:
                self._cache.popitem(last=False)
            return index

    @revision_reader
    def retrieve(
        self, db: Session, *, user_id: UUID, project_id: UUID, query: str,
        top_k: int | None = None, file_path: str | None = None,
    ) -> list[SparseRetrievalResult]:
        top_k = resolve_top_k(top_k)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Query must be a non-empty string.")
        project_mode, generation = get_ready_project_snapshot(db, user_id, project_id)

        query_terms = set(tokenize(query))
        if not query_terms:
            return []
        index = self._get_index(user_id, project_id, project_mode, generation)
        if index.model is None:
            return []
        if file_path is None:
            eligible = range(len(index.chunks))
            scores = index.model.get_scores(sorted(query_terms))
        else:
            eligible = [
                i for i, chunk in enumerate(index.chunks)
                if chunk.metadata.get("file_path") == file_path
            ]
            if not eligible:
                return []
            scores = index.model.get_batch_scores(sorted(query_terms), eligible)
        # Real term matches can have zero or negative BM25 scores in small corpora.
        matches = [
            (float(score), index.chunks[i])
            for i, score in zip(eligible, scores, strict=True)
            if not query_terms.isdisjoint(index.model.doc_freqs[i])
        ]
        matches.sort(key=lambda match: (-match[0], match[1].vector_id))
        return [
            SparseRetrievalResult(
                chunk.vector_id, chunk.chunk_id, chunk.text, dict(chunk.metadata), score, rank,
            )
            for rank, (score, chunk) in enumerate(matches[:top_k], start=1)
        ]


_default_retriever = SparseRetriever()
retrieve = _default_retriever.retrieve
invalidate_project = _default_retriever.invalidate_project

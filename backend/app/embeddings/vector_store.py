"""Persistent project-scoped storage for externally generated embeddings."""

import hashlib
import json
import math
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID

import chromadb

from app.embeddings.embedding_service import DIMENSIONS, EmbeddedChunk
from app.ingestion.code.chunker import CodeChunk
from app.ingestion.code.text_chunker import RepositoryTextChunk
from app.ingestion.documents.chunker import DocumentChunk

_BACKEND = Path(__file__).resolve().parents[2]
COLLECTION_NAME = "devcontext_chunks"
DEFAULT_TOP_K = 10


@dataclass(frozen=True)
class SimilarityMatch:
    vector_id: str
    text: str
    metadata: dict[str, str | int | float | bool]
    cosine_distance: float


class VectorStoreError(RuntimeError):
    """A vector storage operation failed."""


def _scope(user_id: UUID, project_id: UUID) -> tuple[str, str]:
    if not isinstance(user_id, UUID) or not isinstance(project_id, UUID):
        raise ValueError("user_id and project_id must be UUID objects.")
    return str(user_id), str(project_id)


def _filter(user: str, project: str) -> dict:
    return {"$and": [{"user_id": user}, {"project_id": project}]}


def validate_top_k(top_k: int) -> None:
    if type(top_k) is not int or not 1 <= top_k <= 50:
        raise ValueError("top_k must be an integer between 1 and 50.")


def resolve_top_k(top_k: int | None) -> int:
    if top_k is not None:
        validate_top_k(top_k)
        return top_k
    try:
        default = int(os.getenv("DEFAULT_TOP_K", str(DEFAULT_TOP_K)))
        validate_top_k(default)
    except ValueError as exc:
        raise ValueError("DEFAULT_TOP_K must be an integer between 1 and 50.") from exc
    return default


def _batch_size(value: int | None) -> int:
    if value is None:
        configured = os.getenv("CHROMA_UPSERT_BATCH_SIZE", "100")
        try:
            value = int(configured)
        except ValueError as exc:
            raise ValueError("CHROMA_UPSERT_BATCH_SIZE must be a positive integer.") from exc
    if type(value) is not int or value <= 0:
        raise ValueError("Batch size must be a positive integer.")
    return value


class VectorStore:
    """One persistent collection shared by projects, scoped on every operation."""

    def __init__(self, persistence_directory: str | Path | None = None):
        configured = persistence_directory or os.getenv(
            "CHROMA_PERSIST_DIR", "../storage/chroma"
        )
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = _BACKEND / path
        try:
            self.client = chromadb.PersistentClient(path=str(path.resolve()))
            self.collection = self.client.get_or_create_collection(
                name=COLLECTION_NAME,
                configuration={"hnsw": {"space": "cosine"}},
                embedding_function=None,
            )
            if self.collection.configuration.get("hnsw", {}).get("space") != "cosine":
                raise VectorStoreError("Existing collection is not configured for cosine distance.")
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError("Could not open persistent vector storage.") from exc

    def upsert_chunks(
        self, embedded_chunks: Sequence[EmbeddedChunk], *, user_id: UUID,
        project_id: UUID, mode: str, source_type: str,
        source_revision: str | None = None, batch_size: int | None = None,
    ) -> None:
        user, project = _scope(user_id, project_id)
        size = _batch_size(batch_size)
        if mode not in {"code", "documentation"}:
            raise ValueError("Invalid project mode.")
        if source_type != {"code": "github_repo", "documentation": "uploaded_file"}[mode]:
            raise ValueError("Source type does not match project mode.")
        if source_revision is not None and not isinstance(source_revision, str):
            raise ValueError("source_revision must be a string or None.")

        records = []
        seen = set()
        for item in embedded_chunks:
            if not isinstance(item, EmbeddedChunk) or not isinstance(
                item.chunk, (DocumentChunk, CodeChunk, RepositoryTextChunk)
            ):
                raise ValueError("Each embedding must be associated with a supported chunk.")
            chunk = item.chunk
            if (mode == "documentation") != isinstance(chunk, DocumentChunk):
                raise ValueError("Chunk type does not match project mode.")
            if not isinstance(chunk.chunk_id, str) or not chunk.chunk_id or not isinstance(chunk.text, str) or not chunk.text:
                raise ValueError("Chunk ID and text must be non-empty strings.")
            try:
                vector = [float(value) for value in item.embedding]
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Embedding must contain numeric values.") from exc
            if len(vector) != DIMENSIONS or not all(math.isfinite(v) for v in vector):
                raise ValueError(f"Embedding must contain {DIMENSIONS} finite values.")
            if not math.isclose(sum(v * v for v in vector), 1.0, rel_tol=1e-4, abs_tol=1e-4):
                raise ValueError("Embedding must be normalized.")
            vector_id = hashlib.sha256(json.dumps(
                [user, project, chunk.chunk_id], ensure_ascii=True,
                separators=(",", ":"),
            ).encode()).hexdigest()
            if vector_id in seen:
                raise ValueError("Duplicate chunk ID in upsert request.")
            seen.add(vector_id)
            metadata = {k: v for k, v in asdict(chunk).items() if k != "text"}
            if not all(v is None or isinstance(v, (str, int, float, bool)) for v in metadata.values()):
                raise ValueError("Chunk metadata must contain scalar values.")
            metadata.update(user_id=user, project_id=project, mode=mode, source_type=source_type)
            metadata["source_revision"] = source_revision
            records.append((vector_id, chunk.text, vector, metadata))

        try:
            size = min(size, self.client.get_max_batch_size())
            for offset in range(0, len(records), size):
                rows = records[offset:offset + size]
                self.collection.upsert(
                    ids=[row[0] for row in rows], documents=[row[1] for row in rows],
                    embeddings=[row[2] for row in rows], metadatas=[row[3] for row in rows],
                )
        except Exception as exc:
            raise VectorStoreError("Vector upsert failed; earlier batches may have succeeded.") from exc

    def similarity_search(
        self, query_embedding: Sequence[float], *, user_id: UUID,
        project_id: UUID, top_k: int | None = None,
    ) -> list[SimilarityMatch]:
        """Return up to top_k project matches, closest first."""
        user, project = _scope(user_id, project_id)
        top_k = resolve_top_k(top_k)
        vector = [float(value) for value in query_embedding]
        if len(vector) != DIMENSIONS or not all(math.isfinite(v) for v in vector):
            raise ValueError(f"Query embedding must contain {DIMENSIONS} finite values.")
        if not any(vector):
            raise ValueError("Query embedding must have a nonzero norm.")
        try:
            rows = self.collection.query(
                query_embeddings=[vector],
                n_results=top_k,
                where=_filter(user, project),
                include=["documents", "metadatas", "distances"],
            )
            matches = []
            for vector_id, document, metadata, distance in zip(
                rows["ids"][0], rows["documents"][0], rows["metadatas"][0],
                rows["distances"][0], strict=True,
            ):
                if document is None or metadata is None or not math.isfinite(distance):
                    raise VectorStoreError("Similarity search returned an incomplete record.")
                if metadata.get("user_id") != user or metadata.get("project_id") != project:
                    raise VectorStoreError("Similarity search returned an out-of-scope record.")
                matches.append(SimilarityMatch(vector_id, document, metadata, float(distance)))
            return sorted(matches, key=lambda match: match.cosine_distance)
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError("Could not search project vectors.") from exc

    def get_project_chunks(
        self, *, user_id: UUID, project_id: UUID, include_embeddings: bool = True,
    ) -> dict:
        user, project = _scope(user_id, project_id)
        include = ["documents", "metadatas"]
        if include_embeddings:
            include.append("embeddings")
        try:
            return self.collection.get(
                where=_filter(user, project), include=include
            )
        except Exception as exc:
            raise VectorStoreError("Could not retrieve project vectors.") from exc

    def count_project_chunks(self, *, user_id: UUID, project_id: UUID) -> int:
        user, project = _scope(user_id, project_id)
        try:
            return len(self.collection.get(where=_filter(user, project), include=[])["ids"])
        except Exception as exc:
            raise VectorStoreError("Could not count project vectors.") from exc

    def delete_project_chunks(self, *, user_id: UUID, project_id: UUID) -> None:
        user, project = _scope(user_id, project_id)
        try:
            self.collection.delete(where=_filter(user, project))
        except Exception as exc:
            raise VectorStoreError("Could not delete project vectors.") from exc

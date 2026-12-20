"""Persistent project-scoped storage for externally generated embeddings."""

import hashlib
import json
import math
import os
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, fields
from pathlib import Path, PureWindowsPath
from uuid import UUID

import chromadb

from app.embeddings.embedding_service import DIMENSIONS, MODEL_NAME, EmbeddedChunk, _chunk_input, _settings
from app.ingestion.index_profile import repository_profile
from app.ingestion.code.chunker import CodeChunk
from app.ingestion.code.text_chunker import RepositoryTextChunk
from app.ingestion.documents.chunker import DocumentChunk
from app.schemas.project import IndexedFileResponse

_BACKEND = Path(__file__).resolve().parents[2]
COLLECTION_NAME = "devcontext_chunks"
DEFAULT_TOP_K = 10


@dataclass(frozen=True)
class SimilarityMatch:
    vector_id: str
    text: str
    metadata: dict[str, str | int | float | bool]
    cosine_distance: float


def _embedding_contract() -> str:
    # Increment the format version when pooling, normalization or input templates change.
    return f"{MODEL_NAME}:normalized:{DIMENSIONS}:v1:{_settings()[1]}"


class VectorStoreError(RuntimeError):
    """A vector storage operation failed."""


def _scope(user_id: UUID, project_id: UUID) -> tuple[str, str]:
    if not isinstance(user_id, UUID) or not isinstance(project_id, UUID):
        raise ValueError("user_id and project_id must be UUID objects.")
    return str(user_id), str(project_id)


def _filter(user: str, project: str, file_path: str | None = None) -> dict:
    conditions = [{"user_id": user}, {"project_id": project}]
    if file_path is not None:
        if not isinstance(file_path, str):
            raise ValueError("file_path must be a string.")
        conditions.append({"file_path": file_path})
    return {"$and": conditions}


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

    def __init__(self, persistence_directory: str | Path | None = None, *, generation_scope: tuple[UUID, UUID, UUID] | None = None, create: bool = False):
        configured = persistence_directory or os.getenv(
            "CHROMA_PERSIST_DIR", "../storage/chroma"
        )
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = _BACKEND / path
        self.directory = path
        self.generation_scope = generation_scope
        name = self.generation_name(*generation_scope) if generation_scope else COLLECTION_NAME
        try:
            self.client = chromadb.PersistentClient(path=str(path.resolve()))
            if generation_scope and not create:
                self.collection = self.client.get_collection(name=name, embedding_function=None)
            else:
                self.collection = self.client.get_or_create_collection(
                    name=name, configuration={"hnsw": {"space": "cosine"}}, embedding_function=None,
                )
            if self.collection.configuration.get("hnsw", {}).get("space") != "cosine":
                raise VectorStoreError("Existing collection is not configured for cosine distance.")
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError("Could not open persistent vector storage.") from exc

    @staticmethod
    def generation_name(user_id: UUID, project_id: UUID, generation: UUID) -> str:
        return f"devcontext-{user_id.hex}-{project_id.hex}-{generation.hex}"

    def at_generation(self, user_id: UUID, project_id: UUID, generation: UUID | None, *, create=False):
        scope = (user_id, project_id, generation) if generation else None
        return self if scope == self.generation_scope else VectorStore(self.directory, generation_scope=scope, create=create)

    def drop_generation(self, user_id: UUID, project_id: UUID, generation: UUID | None):
        if generation is None:
            self.delete_project_chunks(user_id=user_id, project_id=project_id)
        else:
            name = self.generation_name(user_id, project_id, generation)
            if any(c.name == name for c in self.client.list_collections()):
                self.client.delete_collection(name)

    def upsert_chunks(
        self, embedded_chunks: Sequence[EmbeddedChunk], *, user_id: UUID,
        project_id: UUID, mode: str, source_type: str,
        source_revision: str | None = None, batch_size: int | None = None,
        file_digest: str | None = None, file_chunk_count: int | None = None,
    ) -> None:
        user, project = _scope(user_id, project_id)
        if self.generation_scope and self.generation_scope[:2] != (user_id, project_id):
            raise VectorStoreError("Chunk scope does not match the target generation.")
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
                [user, project, *([str(self.generation_scope[2])] if self.generation_scope else []), chunk.chunk_id], ensure_ascii=True,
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
            metadata["embedding_contract"] = _embedding_contract()
            if file_digest is not None:
                metadata.update(file_digest=file_digest, file_chunk_count=file_chunk_count,
                                index_profile=repository_profile())
            metadata["input_hash"] = hashlib.sha256(_chunk_input(chunk).encode()).hexdigest()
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

    def verify_generation(self, expected, revision, *, user_id, project_id):
        if self.generation_scope is None or self.generation_scope[:2] != (user_id, project_id):
            raise VectorStoreError("Invalid generation verification scope.")
        counts = Counter()
        user, project = _scope(user_id, project_id)
        offset = 0
        while True:
            rows = self.collection.get(where=_filter(user, project), include=["metadatas"], limit=500, offset=offset)
            for row in rows["metadatas"]:
                if row.get("source_revision") != revision or row.get("file_path") not in expected:
                    raise VectorStoreError("Unexpected staged revision or file.")
                counts[row["file_path"]] += 1
            if len(rows["ids"]) < 500:
                break
            offset += len(rows["ids"])
        if not counts or counts != expected:
            raise VectorStoreError("Staged file counts differ from the indexed manifest.")

    def copy_unchanged_file(self, staged, file, *, file_digest, previous, target, user_id, project_id):
        """Validate the stored file manifest before copying chunk records in bounded pages."""
        where = _filter(*_scope(user_id, project_id), file.file_path)
        profile, contract = repository_profile(), _embedding_contract()
        offset = 0
        total = None
        while True:
            rows = self.collection.get(where=where, include=["metadatas"], limit=128, offset=offset)
            for row in rows["metadatas"]:
                category = row.get("file_category", "source_code")
                if (category != file.file_category or row.get("language") != file.language
                        or row.get("file_digest") != file_digest or row.get("index_profile") != profile
                        or row.get("source_revision") != previous or row.get("embedding_contract") != contract):
                    return None
                if total is None:
                    total = row.get("file_chunk_count")
                if total != row.get("file_chunk_count"):
                    return None
            offset += len(rows["ids"])
            if len(rows["ids"]) < 128:
                break
        if total != offset or not offset:
            return None
        chunk_type = CodeChunk if file.file_category == "source_code" else RepositoryTextChunk
        for offset in range(0, total, 128):
            rows = self.collection.get(where=where, limit=128, offset=offset,
                                       include=["documents", "embeddings", "metadatas"])
            batch = []
            for row, text, vector in zip(rows["metadatas"], rows["documents"], rows["embeddings"], strict=True):
                chunk = chunk_type(**{f.name: text if f.name == "text" else row.get(f.name) for f in fields(chunk_type)})
                if row.get("input_hash") != hashlib.sha256(_chunk_input(chunk).encode()).hexdigest():
                    raise VectorStoreError("Cached embedding input does not match its recorded digest.")
                batch.append(EmbeddedChunk(chunk, vector))
            staged.upsert_chunks(batch, user_id=user_id, project_id=project_id, mode="code", source_type="github_repo",
                                 source_revision=target, file_digest=file_digest, file_chunk_count=total)
        return total

    def reusable_embeddings(self, chunks, *, user_id: UUID, project_id: UUID, revision: str):
        """Read one bounded chunk batch from the previous generation."""
        if not chunks:
            return {}
        where = _filter(*_scope(user_id, project_id), chunks[0].file_path)
        where["$and"].append({"chunk_id": {"$in": [c.chunk_id for c in chunks]}})
        rows = self.collection.get(where=where, include=["documents", "metadatas", "embeddings"])
        wanted = {c.chunk_id: c for c in chunks}
        result = {}
        contract = _embedding_contract()
        legacy = "Qwen/Qwen3-Embedding-0.6B:normalized:1024:v1:2048"
        for metadata, text, vector in zip(rows["metadatas"], rows["documents"], rows["embeddings"], strict=True):
            chunk = wanted[metadata["chunk_id"]]
            if metadata.get("source_revision") != revision or metadata.get("embedding_contract", legacy) != contract:
                continue
            if metadata.get("index_profile") not in (None, repository_profile()):
                continue
            if text != chunk.text or any(metadata.get(f.name) != getattr(chunk, f.name)
                                         for f in fields(chunk) if f.name != "text"):
                continue
            digest = hashlib.sha256(_chunk_input(chunk).encode()).hexdigest()
            if metadata.get("input_hash", digest) == digest:
                result[chunk.chunk_id] = EmbeddedChunk(chunk, vector)
        return result

    def similarity_search(
        self, query_embedding: Sequence[float], *, user_id: UUID,
        project_id: UUID, top_k: int | None = None, file_path: str | None = None,
    ) -> list[SimilarityMatch]:
        """Return up to top_k project matches, closest first."""
        user, project = _scope(user_id, project_id)
        where = _filter(user, project, file_path)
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
                where=where,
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
                if file_path is not None and metadata.get("file_path") != file_path:
                    raise VectorStoreError("Similarity search returned an out-of-scope file.")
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

    def has_indexed_file(self, *, user_id: UUID, project_id: UUID, file_path: str) -> bool:
        user, project = _scope(user_id, project_id)
        try:
            rows = self.collection.get(where=_filter(user, project, file_path), limit=1, include=[])
            return bool(rows["ids"])
        except Exception as exc:
            raise VectorStoreError("Could not verify indexed project file.") from exc

    def list_project_files(
        self, *, user_id: UUID, project_id: UUID,
    ) -> list[IndexedFileResponse]:
        """Aggregate indexed paths without fetching documents or embedding vectors."""
        user, project = _scope(user_id, project_id)
        files: dict[str, IndexedFileResponse] = {}
        page_size = 500
        offset = 0
        try:
            while True:
                rows = self.collection.get(
                    where=_filter(user, project), include=["metadatas"],
                    limit=page_size, offset=offset,
                )
                for metadata in rows["metadatas"]:
                    if not metadata or metadata.get("user_id") != user or metadata.get("project_id") != project:
                        raise VectorStoreError("Unexpected project file metadata.")
                    path = metadata.get("file_path")
                    if not isinstance(path, str) or not path:
                        raise VectorStoreError("Missing indexed file path.")
                    relative = PureWindowsPath(path)
                    if relative.anchor or not relative.parts or ".." in relative.parts:
                        raise VectorStoreError("Invalid indexed repository-relative path.")
                    if path not in files:
                        files[path] = IndexedFileResponse(file_path=path)
                    file = files[path]
                    language = metadata.get("language")
                    category = metadata.get("file_category")
                    if isinstance(language, str) and language:
                        file.language = language
                    if isinstance(category, str) and category:
                        file.file_category = category
                    elif file.file_category is None and str(metadata.get("chunk_id", "")).startswith("code-"):
                        # CodeChunk encodes its type in the ID; repository text stores file_category.
                        file.file_category = "source_code"
                count = len(rows["ids"])
                if count < page_size:
                    break
                offset += count
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError("Could not list indexed project files.") from exc
        return [files[path] for path in sorted(files, key=lambda path: (path.casefold(), path))]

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

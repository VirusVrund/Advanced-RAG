"""CPU embeddings for document and repository chunks."""

import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from dotenv import load_dotenv

from app.ingestion.code.chunker import CodeChunk
from app.ingestion.code.text_chunker import RepositoryTextChunk
from app.ingestion.documents.chunker import DocumentChunk

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

MODEL_NAME = "Qwen/Qwen3-Embedding-0.6B"
DIMENSIONS = 1024
MAX_MODEL_TOKENS = 32768
_INSTRUCTIONS = {
    "code": "Given a natural language question about a codebase, retrieve relevant source code, documentation, and configuration that answer the question.",
    "documentation": "Given a user question, retrieve relevant document passages that answer the question.",
}
Chunk = DocumentChunk | CodeChunk | RepositoryTextChunk
_model = None
_model_lock = Lock()
# Share the CPU inference slot with the reranker in this process.
model_inference_lock = Lock()


class EmbeddingError(RuntimeError):
    """An embedding operation could not be completed."""


class EmbeddingConfigurationError(EmbeddingError):
    """An embedding environment setting is invalid."""


class EmbeddingInputTooLongError(EmbeddingError):
    """Input exceeds the configured token limit and must be rechunked."""


@dataclass(frozen=True)
class EmbeddedChunk:
    chunk: Chunk
    embedding: list[float]


def _positive_setting(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise EmbeddingConfigurationError(f"{name} must be a positive integer.") from exc
    if value <= 0:
        raise EmbeddingConfigurationError(f"{name} must be a positive integer.")
    return value


def _settings() -> tuple[int, int]:
    batch = _positive_setting("EMBEDDING_BATCH_SIZE", 4)
    maximum = _positive_setting("EMBEDDING_MAX_SEQUENCE_LENGTH", 2048)
    if maximum > MAX_MODEL_TOKENS:
        raise EmbeddingConfigurationError("EMBEDDING_MAX_SEQUENCE_LENGTH exceeds the model limit of 32768.")
    return batch, maximum


def _get_model():
    global _model
    with _model_lock:
        if _model is None:
            try:
                from sentence_transformers import SentenceTransformer

                model = SentenceTransformer(MODEL_NAME, device="cpu")
                if model.get_sentence_embedding_dimension() != DIMENSIONS:
                    raise ValueError("Unexpected embedding dimension.")
                model.eval()
                _model = model
            except Exception as exc:
                raise EmbeddingError("Could not load the embedding model.") from exc
        return _model


def _chunk_input(chunk: Chunk) -> str:
    if isinstance(chunk, DocumentChunk):
        return chunk.text
    if isinstance(chunk, RepositoryTextChunk):
        return f"File: {chunk.file_path}\nCategory: {chunk.file_category}\n\n{chunk.text}"
    if isinstance(chunk, CodeChunk):
        fields = [("File", chunk.file_path), ("Language", chunk.language),
                  ("Symbol", chunk.qualified_name), ("Parent", chunk.parent_symbol),
                  ("Signature", chunk.symbol_signature)]
        context = "\n".join(f"{name}: {value}" for name, value in fields if value)
        return f"{context}\n\n{chunk.text}"
    raise TypeError("Unsupported chunk type.")


def _encode(inputs: list[str], labels: list[str], batch: int, maximum: int) -> list[list[float]]:
    if not inputs:
        return []
    with model_inference_lock:
        model = _get_model()
        try:
            for text, label in zip(inputs, labels):
                tokens = model.tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"]
                if len(tokens) > maximum:
                    raise EmbeddingInputTooLongError(
                        f"{label} has {len(tokens)} tokens, exceeding the limit of {maximum}."
                    )
            model.max_seq_length = maximum
            vectors = model.encode(
                inputs, batch_size=batch, normalize_embeddings=True,
                convert_to_numpy=True, show_progress_bar=False, prompt="",
            ).tolist()
            if len(vectors) != len(inputs):
                raise ValueError("Unexpected embedding count.")
            for vector in vectors:
                if len(vector) != DIMENSIONS or not all(math.isfinite(v) for v in vector):
                    raise ValueError("Invalid embedding output.")
                if not math.isclose(sum(v * v for v in vector), 1.0, rel_tol=1e-4, abs_tol=1e-4):
                    raise ValueError("Embedding is not normalized.")
            return vectors
        except EmbeddingInputTooLongError:
            raise
        except Exception as exc:
            raise EmbeddingError("Embedding inference failed.") from exc


def embed_chunks(chunks: Sequence[Chunk]) -> list[EmbeddedChunk]:
    """Return ordered source chunks paired with normalized embeddings."""
    batch, maximum = _settings()
    items = list(chunks)
    inputs = [_chunk_input(chunk) for chunk in items]
    vectors = _encode(inputs, [f"Chunk {chunk.chunk_id}" for chunk in items], batch, maximum)
    return [EmbeddedChunk(chunk, vector) for chunk, vector in zip(items, vectors)]


def embed_query(query: str, project_mode: str) -> list[float]:
    """Embed a query with Qwen's mode-specific instruction format."""
    if project_mode not in _INSTRUCTIONS:
        raise ValueError("project_mode must be 'code' or 'documentation'.")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Query must be a non-empty string.")
    batch, maximum = _settings()
    formatted = f"Instruct: {_INSTRUCTIONS[project_mode]}\nQuery:{query}"
    return _encode([formatted], ["Query"], batch, maximum)[0]

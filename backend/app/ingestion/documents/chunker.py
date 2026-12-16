"""Deterministic, page-aware chunking for extracted documentation content."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.ingestion.documents.extractor import ExtractedContent

DEFAULT_CHUNK_SIZE = 1000
DEFAULT_CHUNK_OVERLAP = 150
_SEPARATORS = ["\n\n", "\n", " ", ""]


@dataclass(frozen=True)
class DocumentChunk:
    """A source-grounded text chunk ready for a future embedding stage."""

    chunk_id: str
    text: str
    file_path: str
    page_number: int | None
    chunk_index: int


class ChunkingParameterError(ValueError):
    """Raised when configured chunking values cannot produce valid chunks."""


def _validate_parameters(chunk_size: int, chunk_overlap: int) -> None:
    """Require positive character size and a smaller non-negative overlap."""
    if (
        not isinstance(chunk_size, int)
        or isinstance(chunk_size, bool)
        or chunk_size <= 0
    ):
        raise ChunkingParameterError("chunk_size must be a positive integer.")
    if (
        not isinstance(chunk_overlap, int)
        or isinstance(chunk_overlap, bool)
        or chunk_overlap < 0
        or chunk_overlap >= chunk_size
    ):
        raise ChunkingParameterError(
            "chunk_overlap must be a non-negative integer smaller than chunk_size."
        )


def _create_chunk_id(
    *,
    file_path: str,
    page_number: int | None,
    chunk_index: int,
    text: str,
) -> str:
    """Create a stable identifier from source metadata, position, and content."""
    identifier_input = "\x1f".join(
        (
            file_path,
            "" if page_number is None else str(page_number),
            str(chunk_index),
            text,
        )
    )
    digest = hashlib.sha256(identifier_input.encode("utf-8")).hexdigest()
    return f"document-{digest}"


def chunk_content_units(
    content_units: Sequence[ExtractedContent],
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[DocumentChunk]:
    """Split each content unit independently while preserving its source metadata.

    The source-wide ``chunk_index`` follows input order. In particular, chunks
    never cross PDF page boundaries, even when adjacent pages are short.
    """
    _validate_parameters(chunk_size, chunk_overlap)
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=_SEPARATORS,
        strip_whitespace=False,
    )

    chunks: list[DocumentChunk] = []
    source_chunk_indices: dict[str, int] = {}
    for content_unit in content_units:
        source_chunk_index = source_chunk_indices.get(content_unit.file_path, 0)
        for chunk_text in splitter.split_text(content_unit.text):
            if not chunk_text.strip():
                continue
            chunk_id = _create_chunk_id(
                file_path=content_unit.file_path,
                page_number=content_unit.page_number,
                chunk_index=source_chunk_index,
                text=chunk_text,
            )
            chunks.append(
                DocumentChunk(
                    chunk_id=chunk_id,
                    text=chunk_text,
                    file_path=content_unit.file_path,
                    page_number=content_unit.page_number,
                    chunk_index=source_chunk_index,
                )
            )
            source_chunk_index += 1
        source_chunk_indices[content_unit.file_path] = source_chunk_index
    return chunks

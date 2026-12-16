"""Chunk discovered repository documentation and configuration as UTF-8 text."""

import hashlib
import re
from bisect import bisect_right
from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.ingestion.code.file_discovery import RepositoryFile
from app.ingestion.documents.chunker import _validate_parameters


@dataclass(frozen=True)
class RepositoryTextChunk:
    chunk_id: str
    text: str
    file_path: str
    file_category: str
    language: str | None
    start_line: int
    end_line: int
    chunk_index: int
    chunking_strategy: str
    start_byte: int
    end_byte: int


class RepositoryTextDecodingError(ValueError):
    """A repository text file is not valid UTF-8."""


def chunk_repository_text(
    file: RepositoryFile,
    source: bytes,
    *,
    chunk_size: int = 1000,
    chunk_overlap: int = 150,
) -> list[RepositoryTextChunk]:
    """Split one discovered file, preserving exact bytes and inclusive line numbers."""
    _validate_parameters(chunk_size, chunk_overlap)
    if file.file_category not in {"documentation", "configuration"}:
        raise ValueError("Expected a documentation or configuration file.")
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RepositoryTextDecodingError(
            f"Repository file is not valid UTF-8: {file.file_path}"
        ) from exc
    if not text.strip():
        return []

    # Non-overlapping pieces have unambiguous source positions, including when
    # text repeats. Add the requested overlap as exact preceding characters.
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size - chunk_overlap,
        chunk_overlap=0,
        separators=["\n\n", "\n", " ", ""],
        strip_whitespace=False,
    )
    lines = [0] + [match.end() for match in re.finditer(rb"\r\n?|\n", source)]
    chunks: list[RepositoryTextChunk] = []
    cursor = 0
    byte_cursor = 0
    for piece in splitter.split_text(text):
        prefix = text[max(0, cursor - chunk_overlap):cursor]
        start = byte_cursor - len(prefix.encode("utf-8"))
        end = byte_cursor + len(piece.encode("utf-8"))
        cursor += len(piece)
        byte_cursor = end
        raw = source[start:end]
        if not raw.strip():
            continue
        identity = f"{file.file_path}\0{file.file_category}\0{start}\0{end}\0".encode() + raw
        chunks.append(RepositoryTextChunk(
            chunk_id="repo-text-" + hashlib.sha256(identity).hexdigest(),
            text=raw.decode("utf-8"),
            file_path=file.file_path,
            file_category=file.file_category,
            language=file.language,
            start_line=bisect_right(lines, start),
            end_line=bisect_right(lines, end - 1),
            chunk_index=len(chunks),
            chunking_strategy="recursive_text",
            start_byte=start,
            end_byte=end,
        ))
    return chunks

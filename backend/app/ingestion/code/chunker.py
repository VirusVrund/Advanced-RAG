"""Partition a parsed file into source slices with separate symbol context."""

import hashlib
import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter
from tree_sitter import Node

from app.ingestion.code.parser import ParseResult, StructuralUnit


@dataclass(frozen=True)
class CodeChunk:
    chunk_id: str
    text: str
    file_path: str
    language: str | None
    symbol_name: str | None
    qualified_name: str | None
    symbol_type: str | None
    parent_symbol: str | None
    symbol_signature: str | None
    start_line: int
    end_line: int
    chunk_index: int
    chunking_strategy: str
    start_byte: int
    end_byte: int


def _regions(
    parsed: ParseResult, maximum: int
) -> Iterator[tuple[int, int, StructuralUnit | None]]:
    """Give each byte one owner. Only open a nested scope for oversized units."""
    source = parsed.source_bytes
    parents: list[StructuralUnit] = []
    cursor = 0
    for unit in parsed.units:
        if unit.start_byte < cursor:
            continue  # Already contained in a complete symbol.
        while parents and parents[-1].end_byte <= unit.start_byte:
            outer = parents.pop()
            yield cursor, outer.end_byte, outer
            cursor = outer.end_byte
        start = unit.start_byte
        # Include the declaration's leading indentation when it fits.
        line = source.rfind(b"\n", cursor, start) + 1
        if line >= cursor and not source[line:start].strip():
            if len(unit.text) + start - line <= maximum or len(unit.text) > maximum:
                start = line
        yield cursor, start, parents[-1] if parents else None
        if len(unit.text) <= maximum:
            yield start, unit.end_byte, unit
            cursor = unit.end_byte
        else:
            parents.append(unit)
            cursor = start
    while parents:
        outer = parents.pop()
        yield cursor, outer.end_byte, outer
        cursor = outer.end_byte
    yield cursor, len(source), None


_CONTAINERS = {
    "module", "program", "block", "statement_block", "class_body",
    "interface_body", "enum_body", "object_type", "switch_body",
}


def _statement_ends(
    root: Node, source: bytes, start: int, end: int, maximum: int
) -> list[int]:
    """Descend into compound statements only when they cannot fit intact."""
    ends = {end}
    stack = [root.named_descendant_for_byte_range(start, end) or root]
    while stack:
        node = stack.pop()
        for child in node.named_children:
            if child.end_byte <= start or child.start_byte >= end:
                continue
            if node.type in _CONTAINERS and child.type != "decorator":
                if start < child.start_byte and (
                    child.end_byte - child.start_byte > maximum
                    or child == node.named_child(0)
                ):
                    line = source.rfind(b"\n", start, child.start_byte) + 1
                    boundary = child.start_byte
                    if line > start and not source[line:boundary].strip():
                        boundary = line
                    ends.add(boundary)
                if child.end_byte < end:
                    ends.add(child.end_byte)
                if child.end_byte - child.start_byte <= maximum:
                    continue
            if child.type in _CONTAINERS or child.end_byte - child.start_byte > maximum:
                stack.append(child)
    return sorted(ends)


def _pack(
    source: bytes, start: int, ends: list[int], target: int, maximum: int
) -> Iterator[tuple[int, int]]:
    """Pack consecutive statements, preferring a boundary near the target."""
    previous = start
    remaining = len(source[start:ends[-1]].decode("utf-8"))
    size = 0
    for end in ends:
        length = len(source[previous:end].decode("utf-8"))
        if remaining <= maximum:
            break
        if size and (
            size + length > maximum
            or abs(target - size) <= abs(target - size - length)
        ):
            yield start, previous
            start = previous
            remaining -= size
            size = 0
        size += length
        previous = end
    yield start, ends[-1]


def _fallback(
    text: str, start: int, splitter: RecursiveCharacterTextSplitter, overlap: int
) -> Iterator[tuple[int, int]]:
    # Split without overlap first so repeated text never requires an ambiguous find().
    cursor = 0
    for piece in splitter.split_text(text):
        prefix = text[max(0, cursor - overlap):cursor]
        end = start + len(piece.encode("utf-8", "surrogateescape"))
        yield start - len(prefix.encode("utf-8", "surrogateescape")), end
        cursor += len(piece)
        start = end


def chunk_code(
    parsed: ParseResult,
    *,
    target_size: int = 1500,
    max_size: int = 2000,
    fallback_overlap: int = 150,
) -> list[CodeChunk]:
    """Return source-ordered chunks with inclusive lines and exclusive end bytes."""
    if any(type(value) is not int for value in (target_size, max_size, fallback_overlap)):
        raise ValueError("Chunk sizes and overlap must be integers.")
    if not 0 <= fallback_overlap < target_size <= max_size:
        raise ValueError("Require 0 <= fallback_overlap < target_size <= max_size.")

    source = parsed.source_bytes
    path = parsed.file.file_path
    lines = [0] + [match.end() for match in re.finditer(rb"\r\n?|\n", source)]
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=target_size - fallback_overlap,
        chunk_overlap=0,
        separators=["\n\n", "\n", " ", ""],
        strip_whitespace=False,
    )
    chunks: list[CodeChunk] = []

    def emit(start: int, end: int, unit: StructuralUnit | None, strategy: str) -> None:
        raw = source[start:end]
        text = raw.decode("utf-8", "surrogateescape")
        if not text.strip():
            return
        identity = f"{path}\0{start}\0{end}\0".encode() + raw
        chunks.append(CodeChunk(
            chunk_id="code-" + hashlib.sha256(identity).hexdigest(),
            text=text,
            file_path=path,
            language=unit.language if unit else parsed.file.language,
            symbol_name=unit.symbol_name if unit else None,
            qualified_name=unit.qualified_name if unit else None,
            symbol_type=unit.symbol_type if unit else None,
            parent_symbol=unit.parent_symbol if unit else None,
            symbol_signature=unit.symbol_signature if unit else None,
            start_line=bisect_right(lines, start),
            end_line=bisect_right(lines, end - 1),
            chunk_index=len(chunks),
            chunking_strategy=strategy,
            start_byte=start,
            end_byte=end,
        ))

    for start, end, unit in _regions(parsed, max_size):
        if start >= end:
            continue
        if parsed.tree is None or (parsed.status == "syntax_errors" and not parsed.units):
            text = source[start:end].decode("utf-8", "surrogateescape")
            for left, right in _fallback(text, start, splitter, fallback_overlap):
                emit(left, right, None, "fallback")
            continue
        strategy = "module" if unit is None else "structural"
        if unit and len(unit.text) > max_size:
            strategy = "statement"
        if len(source[start:end].decode("utf-8")) <= max_size:
            emit(start, end, unit, strategy)
            continue
        ends = _statement_ends(parsed.tree.root_node, source, start, end, max_size)
        for left, right in _pack(source, start, ends, target_size, max_size):
            text = source[left:right].decode("utf-8")
            if len(text) <= max_size:
                emit(left, right, unit, strategy)
            else:
                for a, b in _fallback(text, left, splitter, fallback_overlap):
                    emit(a, b, unit, "fallback")
    return chunks

"""Parse discovered files from their original bytes without executing repository code."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal, NamedTuple

import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Tree

from app.ingestion.code.file_discovery import RepositoryFile


@dataclass(frozen=True)
class StructuralUnit:
    """Lines are one-based and inclusive. Byte ranges are zero-based, end-exclusive."""

    file_path: str
    language: str
    symbol_name: str
    qualified_name: str
    symbol_type: str
    parent_symbol: str | None
    start_line: int
    end_line: int
    start_byte: int
    end_byte: int
    text: str
    symbol_signature: str | None = None


@dataclass(frozen=True)
class ParseResult:
    file: RepositoryFile
    source_bytes: bytes = field(repr=False)
    status: Literal["parsed", "syntax_errors", "unsupported", "failed"]
    units: tuple[StructuralUnit, ...] = ()
    error: str | None = None
    tree: Tree | None = field(default=None, repr=False, compare=False)

    def uncovered_ranges(self) -> Iterator[tuple[int, int]]:
        """Yield byte ranges outside symbols, accounting for nested declarations."""
        cursor = 0
        for unit in self.units:
            if cursor < unit.start_byte:
                yield cursor, unit.start_byte
            cursor = max(cursor, unit.end_byte)
        if cursor < len(self.source_bytes):
            yield cursor, len(self.source_bytes)


class _Declaration(NamedTuple):
    kind: str
    name: Node | None
    span: Node


def _python(node: Node, parent_kind: str | None) -> _Declaration | None:
    if node.type == "class_definition":
        kind = "class"
    elif node.type == "function_definition":
        kind = "method" if parent_kind == "class" else "function"
    else:
        return None
    parent = node.parent
    span = parent if parent and parent.type == "decorated_definition" else node
    return _Declaration(kind, node.child_by_field_name("name"), span)


_JS_DECLARATIONS = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "class_declaration": "class",
    "method_definition": "method",
}
_TS_DECLARATIONS = {
    "interface_declaration": "interface",
    "type_alias_declaration": "type_alias",
    "enum_declaration": "enum",
    "abstract_class_declaration": "class",
    "function_signature": "function",
    "method_signature": "method",
    "abstract_method_signature": "method",
}
_EXPRESSIONS = {
    "arrow_function": "arrow_function",
    "function_expression": "function",
    "generator_function": "function",
    "class": "class",
}
_BINDINGS = {
    "variable_declarator": "name",
    "field_definition": "property",
    "public_field_definition": "name",
    "pair": "key",
    "assignment_expression": "left",
}


def _javascript(node: Node, parent_kind: str | None) -> _Declaration | None:
    if node.type in _JS_DECLARATIONS:
        return _Declaration(
            _JS_DECLARATIONS[node.type], node.child_by_field_name("name"), node
        )
    kind = _EXPRESSIONS.get(node.type)
    if not kind:
        return None

    # The binding supplies the name for arrows and anonymous expressions.
    span = node
    while span.parent and span.parent.type in {
        "parenthesized_expression", "as_expression", "satisfies_expression"
    }:
        span = span.parent
    binding = span.parent
    if not binding or binding.type not in _BINDINGS:
        return _Declaration(kind, node.child_by_field_name("name"), node)
    name = binding.child_by_field_name(_BINDINGS[binding.type])
    if name and name.type in {"object_pattern", "array_pattern"}:
        return None
    span = binding
    if binding.type == "variable_declarator" and binding.parent:
        # Avoid including unrelated bindings in a multi-variable declaration.
        if binding.parent.named_child_count == 1:
            span = binding.parent
    return _Declaration(kind, name, span)


def _typescript(node: Node, parent_kind: str | None) -> _Declaration | None:
    kind = _TS_DECLARATIONS.get(node.type)
    if kind:
        return _Declaration(kind, node.child_by_field_name("name"), node)
    return _javascript(node, parent_kind)


class _Grammar(NamedTuple):
    language: str
    grammar: Language
    extract: Callable[[Node, str | None], _Declaration | None]


_JS = _Grammar("javascript", Language(tree_sitter_javascript.language()), _javascript)
_REGISTRY = {
    ".py": _Grammar("python", Language(tree_sitter_python.language()), _python),
    ".js": _JS,
    ".jsx": _JS,
    ".ts": _Grammar(
        "typescript", Language(tree_sitter_typescript.language_typescript()), _typescript
    ),
    ".tsx": _Grammar(
        "tsx", Language(tree_sitter_typescript.language_tsx()), _typescript
    ),
}


def _bounds(span: Node) -> tuple[Node, Node]:
    """Include export/declare wrappers and decorators preceding TS methods."""
    while span.parent and span.parent.type in {"export_statement", "ambient_declaration"}:
        span = span.parent
    first = span
    previous = span.prev_named_sibling
    while previous and previous.type in {"decorator", "comment"}:
        if previous.type == "decorator":
            first = previous
        previous = previous.prev_named_sibling
    return first, span


def _symbols(
    root: Node, spec: _Grammar, file_path: str, source: bytes
) -> Iterator[StructuralUnit]:
    # Preorder keeps enclosing declarations before their children.
    stack: list[tuple[Node, StructuralUnit | None]] = [(root, None)]
    while stack:
        node, parent = stack.pop()
        declaration = spec.extract(node, parent.symbol_type if parent else None)
        if declaration and declaration.name and not declaration.name.has_error:
            name_node = declaration.name
            name = source[name_node.start_byte:name_node.end_byte].decode("utf-8")
            first, last = _bounds(declaration.span)
            parent_name = parent.qualified_name if parent else None
            body = node.child_by_field_name("body")
            if node.type == "type_alias_declaration":
                body = node.child_by_field_name("value")
            signature_end = body.start_byte if body else last.end_byte
            signature = source[first.start_byte:signature_end].decode("utf-8").rstrip()
            parent = StructuralUnit(
                file_path=file_path,
                language=spec.language,
                symbol_name=name,
                qualified_name=f"{parent_name}.{name}" if parent_name else name,
                symbol_type=declaration.kind,
                parent_symbol=parent_name,
                start_line=first.start_point.row + 1,
                end_line=last.end_point.row + int(last.end_point.column > 0),
                start_byte=first.start_byte,
                end_byte=last.end_byte,
                text=source[first.start_byte:last.end_byte].decode("utf-8"),
                symbol_signature=signature,
            )
            yield parent
        stack.extend((child, parent) for child in reversed(node.named_children))


def parse_source(file: RepositoryFile, source: bytes) -> ParseResult:
    """Parse UTF-8 bytes. Retain the file and original bytes for every outcome."""
    spec = _REGISTRY.get(PurePosixPath(file.file_path).suffix.lower())
    if spec is None:
        return ParseResult(file, source, "unsupported")
    try:
        source.decode("utf-8")
        tree = Parser(spec.grammar).parse(source)
        root = tree.root_node
        units = tuple(_symbols(root, spec, file.file_path, source))
    except UnicodeDecodeError:
        return ParseResult(file, source, "failed", error="Source is not valid UTF-8.")
    except (ValueError, RuntimeError, OverflowError) as exc:
        return ParseResult(file, source, "failed", error=str(exc))
    if root.has_error:
        return ParseResult(file, source, "syntax_errors", units, "Partial syntax tree.", tree)
    return ParseResult(file, source, "parsed", units, tree=tree)

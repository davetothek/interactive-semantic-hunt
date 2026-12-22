"""Parse source with a Tree-sitter grammar.

One configurable parser serves every Tree-sitter language. A language
module, such as ``cpp.py``, names the grammar, the suffixes it claims,
which node types become chunks, and which of those types nest their
children.

Tree-sitter is error tolerant: a file it cannot fully parse still yields
a tree with ERROR nodes. Return whatever was recognized, and raise only
when nothing was, so a partly broken file stays searchable.

A language may name a fallback grammar for a suffix. A file with that
suffix whose tree holds an error is parsed again with the fallback, and
the second reading wins when it holds fewer errors and loses no chunk.
A file the main grammar reads cleanly is never parsed twice.

A language may rewrite the source before the grammar reads it, to
expand a macro the grammar would misread. A rewrite keeps every line
break, so the lines of the tree are the lines of the file, and the text
of a chunk is always the text of the file.

A language may also name a kind for a file that holds code but no
definition, such as a Verilog header of parameters. Such a file is one
chunk of that kind, named after the file.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ish.adapters.parser._limits import Names
from ish.application.ports.parser import ParseError
from ish.domain.chunk import Chunk
from ish.domain.text import split_lines

log = logging.getLogger(__name__)

# Node types that carry the name of the definition they belong to.
_NAME_TYPES = frozenset(
    {
        "identifier",
        "type_identifier",
        "field_identifier",
        "qualified_identifier",
        "namespace_identifier",
        "destructor_name",
        "operator_name",
        "primitive_type",
    }
)

# Fields to follow when hunting for the name of a declaration.
_NAME_FIELDS = ("name", "declarator")

# Node type that marks a declaration as declaring a function rather than
# a variable. `void draw();` has one, `int width_;` does not.
_FUNCTION_DECLARATOR = "function_declarator"


class TreeSitterParser:
    """Extract chunks from source using a Tree-sitter grammar."""

    def __init__(
        self,
        *,
        language: str,
        suffixes: frozenset[str],
        grammar: Any,
        kinds: Mapping[str, str],
        containers: frozenset[str],
        needs_body: frozenset[str] = frozenset(),
        needs_function: frozenset[str] = frozenset(),
        member_kinds: Mapping[str, str] | None = None,
        separator: str = "::",
        fallbacks: Mapping[str, Any] | None = None,
        namer: Callable[[Any, bytes], str] | None = None,
        comments: frozenset[str] = frozenset({"comment"}),
        wrappers: frozenset[str] = frozenset(),
        whole_file: str = "",
        rewrite: Callable[[str], str] | None = None,
    ) -> None:
        self.language = language
        self.suffixes = suffixes
        self._kinds = dict(kinds)
        self._containers = containers
        self._needs_body = needs_body
        self._needs_function = needs_function
        self._member_kinds = dict(member_kinds or {})
        self._separator = separator
        self._grammar = grammar
        self._parser: Any = None
        # Suffix -> a grammar to read a file again with, when the main
        # grammar leaves an error in its tree.
        self._fallbacks = dict(fallbacks or {})
        self._fallback_parsers: dict[str, Any] = {}
        # A grammar that keeps the name of a definition somewhere other
        # than the name and declarator fields gives a function that
        # finds it. It returns an empty string for a node with no name.
        self._namer = namer
        # The node types of the comments a definition keeps above it.
        self._comments = comments
        # Node types that hold a definition with its qualifiers. The
        # comments above a definition are siblings of its outermost
        # wrapper, so the search for them starts there.
        self._wrappers = wrappers
        # The kind of the one chunk of a file that holds code and no
        # definition. Empty when such a file gives no chunk.
        self._whole_file = whole_file
        # The source as the grammar reads it, with the same line breaks.
        self._rewrite = rewrite

    def _ensure_parser(self) -> Any:
        """Build the underlying parser on first use."""
        if self._parser is None:
            self._parser = _build_parser(self._grammar)
        return self._parser

    def _fallback_parser(self, suffix: str) -> Any:
        """Build the parser of the fallback grammar for *suffix* on first use."""
        if suffix not in self._fallback_parsers:
            self._fallback_parsers[suffix] = _build_parser(self._fallbacks[suffix])
        return self._fallback_parsers[suffix]

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Return a chunk for every recognized definition."""
        read = self._rewrite(source) if self._rewrite is not None else source
        data = read.encode("utf-8")
        lines = split_lines(source)
        tree, chunks = self._read(self._ensure_parser(), path, lines, data)

        suffix = path.suffix.lower()
        if tree.root_node.has_error and suffix in self._fallbacks:
            other = self._read(self._fallback_parser(suffix), path, lines, data)
            if _errors(other[0].root_node) < _errors(tree.root_node) and len(
                other[1]
            ) >= len(chunks):
                tree, chunks = other

        if not chunks and self._whole_file and self._holds_code(tree.root_node):
            return [
                Chunk(
                    path=path,
                    text=source,
                    kind=self._whole_file,
                    language=self.language,
                    symbol=path.stem,
                    start_line=1,
                    end_line=max(1, len(lines)),
                )
            ]
        if not chunks and tree.root_node.has_error:
            raise ParseError(f"No definition could be read from {path}")
        return chunks

    def _holds_code(self, root: Any) -> bool:
        """Return True when the grammar read a node of *root* that is not a comment."""
        return any(
            child.is_named and not child.is_error and child.type not in self._comments
            for child in root.children
        )

    def _read(
        self, parser: Any, path: Path, lines: list[str], data: bytes
    ) -> tuple[Any, list[Chunk]]:
        """Parse *data* with *parser* and return the tree and its chunks."""
        tree = parser.parse(data)
        chunks: list[Chunk] = []
        self._visit(tree.root_node, path, lines, data, Names(), [], chunks)
        return tree, _drop_redundant_declarations(chunks)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _visit(
        self,
        node: Any,
        path: Path,
        lines: list[str],
        data: bytes,
        names: Names,
        trail: list[str],
        chunks: list[Chunk],
    ) -> None:
        """Walk the tree, emitting a chunk for each recognized node."""
        for child in node.children:
            kind = self._kinds.get(child.type)
            if kind is None:
                self._visit(child, path, lines, data, names, trail, chunks)
                continue

            # A type named without a body is a reference, not a definition.
            # `struct Node *next;` must not become a second Node chunk.
            if (
                child.type in self._needs_body
                and child.child_by_field_name("body") is None
            ):
                continue

            # A declaration is worth a chunk only when it declares a
            # function. A data member carries nothing to search for.
            if child.type in self._needs_function and not _declares_function(child):
                continue

            # Inside a class, a definition is a method rather than a function.
            if trail and child.type in self._member_kinds:
                kind = self._member_kinds[child.type]

            name = self._name_of(child, data)
            symbol = names.join([*trail, name], self._separator) if name else None

            start = self._start_line(child)
            end = child.end_point[0] + 1
            chunks.append(
                Chunk(
                    path=path,
                    text="".join(lines[start - 1 : end]),
                    kind=kind,
                    language=self.language,
                    symbol=symbol,
                    start_line=start,
                    end_line=end,
                )
            )

            # Recurse into a container so its members get a qualified name.
            if child.type in self._containers:
                deeper = [*trail, name] if name else list(trail)
                self._visit(child, path, lines, data, names, deeper, chunks)

    def _start_line(self, node: Any) -> int:
        """Return the first line of *node*, an attached comment included.

        A doc comment names what the code does, which is exactly the
        context a search needs, so keep it with the definition.
        """
        while node.parent is not None and node.parent.type in self._wrappers:
            node = node.parent
        start = node.start_point[0] + 1
        sibling = node.prev_sibling
        while sibling is not None and sibling.type in self._comments:
            if sibling.end_point[0] + 1 != start - 1:
                break
            start = sibling.start_point[0] + 1
            sibling = sibling.prev_sibling
        return start

    def _name_of(self, node: Any, data: bytes) -> str:
        """Find the identifier that names *node*."""
        if self._namer is not None:
            return self._namer(node, data)
        found = self._descend(node)
        if found is None:
            return ""
        return data[found.start_byte : found.end_byte].decode("utf-8", "replace")

    def _descend(self, node: Any) -> Any:
        """Follow the naming fields down to an identifier."""
        for field in _NAME_FIELDS:
            child = node.child_by_field_name(field)
            if child is None:
                continue
            if child.type in _NAME_TYPES:
                return child
            found = self._descend(child)
            if found is not None:
                return found
        return None


def _build_parser(grammar: Any) -> Any:
    """Return a parser for *grammar*. The library loads on first use."""
    from tree_sitter import Language, Parser

    return Parser(Language(grammar))


def _errors(node: Any) -> int:
    """Count the nodes of a tree that a grammar could not read."""
    if not node.has_error:
        return 0
    own = 1 if node.is_error or node.is_missing else 0
    return own + sum(_errors(child) for child in node.children)


def _declares_function(node: Any) -> bool:
    """Return True when *node* declares a function rather than a variable."""
    if node.type == _FUNCTION_DECLARATOR:
        return True
    return any(_declares_function(child) for child in node.children)


def _drop_redundant_declarations(chunks: list[Chunk]) -> list[Chunk]:
    """Remove a declaration that the same file also defines.

    A source file often repeats its prototype above the definition. Keep
    the definition, which carries the body a search should find.
    """
    defined = {
        chunk.symbol for chunk in chunks if chunk.kind != "declaration" and chunk.symbol
    }
    return [
        chunk
        for chunk in chunks
        if chunk.kind != "declaration" or chunk.symbol not in defined
    ]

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
definition, such as a Verilog header of parameters. Such a file gives
chunks of that kind, named after the file. A short file is one chunk. A
longer one divides at its blank lines, because one vector cannot stand
for each of a hundred values. A language may name the nodes that such a
file is read for, such as each value of a C header. A file of includes
then gives no chunk.

A tree can be as deep as the file is long, because each term of a sum
nests one level. So each walk here is a loop, and not a function that
calls itself. A walk only looks down: Tree-sitter finds the parent of a
node, and the sibling before it, from the root of the tree. A run of
comments would then cost the square of its length.

A grammar that can read a text in several ways follows each of them, and
a few kilobytes can then take gigabytes. So one file may take a number
of steps that its size sets, and a processor time. A file past either is
one chunk.

Tree-sitter calls Python while it reads, so another thread can run inside
a parse. Two parses in one parser of the library can end the process. So
each parse gets a parser of its own.
"""

import logging
import signal
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import thread_time
from typing import Any

from ish.adapters.parser._limits import Names
from ish.adapters.parser._lines import Lines
from ish.application.ports.parser import ParseError, PastBound
from ish.domain.chunk import Chunk

log = logging.getLogger(__name__)

# Divide a file of values with no definition at its blank lines. A block goes
# on until it holds this many characters, and a file of no more stays whole.
BLOCK_CHARS = 400
# Give a longer file longer blocks, so it has about this many at most. A file
# past ``max_chunks`` keeps its head alone.
MOST_BLOCKS = 250
# Keep a file of more characters than this whole. ``SizeLimited`` divides it by
# length alone, because the blocks on top of its pieces could pass the limit.
MOST_DIVIDED = 1024 * 1024

# The calls that Tree-sitter may make to its progress callback while it
# reads one file. It makes one call for each 100 steps. So the bound is a
# count of work, and one file gives one answer on every machine. The most
# calls of a file of the public trees is 2,317, for 114,060 bytes. The
# most for one byte is 0.024.
BASE_CALLS = 10_000
CALLS_PER_BYTE = 0.05
# Where the calls that the bytes of a file add end. A call can hold 40 KB
# of the readings that a grammar still follows, so this is 4 GB at worst.
# A file of 4.4 MB of ordinary C++ makes 70,017 calls.
MAX_CALLS = 100_000

# The processor time that all grammars together may take for one file, in
# seconds. A count of calls does not bound the search for a way out of an
# error: for text that is no code, a call can take 80 times as long as one
# for code. The slowest file of the public trees takes 0.124 seconds, and
# generated code that makes `MAX_CALLS` about 2.
# This is the one bound whose answer can depend on the machine. The time is
# that of the thread, so other programs do not change it.
MAX_SECONDS = 20

# The bytes that Tree-sitter gets at a time.
_SLICE = 16 * 1024

# Every signal of this machine. The set takes 30 us to make.
_SIGNALS = tuple(signal.valid_signals())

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


@dataclass(slots=True)
class _Open:
    """A node whose children the walk reads."""

    type: str
    children: list[Any]
    above: str | None
    """The joined names of the definitions around the children, if any."""

    at: int = -1
    """The place of the child that the walk is at."""


class _Allowance:
    """The calls and the time that all grammars together may take for one file."""

    def __init__(self) -> None:
        self._calls = 0
        # The bytes, and the seconds, that the grammars before this one took.
        self._read = 0
        self._spent = 0.0
        self._start = 0.0
        self._cause = "Its grammar takes too many steps to read it"

    def parse(self, grammar: Any, data: bytes) -> Any:
        """Return the tree of *data* under *grammar*, or raise `PastBound`."""
        parser = _build_parser(grammar)

        def read(offset: int, _point: Any) -> bytes:
            return data[offset : offset + _SLICE]

        self._start = thread_time()
        try:
            with _signals_held():
                tree = parser.parse(read, progress_callback=self._stop)
        except ValueError:
            raise PastBound(self._cause) from None
        self._read += len(data)
        self._spent += thread_time() - self._start
        return tree

    def _stop(self, offset: int, _has_error: bool) -> bool:
        """Count one call, and return True when the parse must stop."""
        self._calls += 1
        most = BASE_CALLS + CALLS_PER_BYTE * (self._read + offset)
        if self._calls > min(most, MAX_CALLS):
            return True
        if self._spent + thread_time() - self._start > MAX_SECONDS:
            self._cause = (
                f"Its grammar takes more than {MAX_SECONDS} seconds to read it"
            )
            return True
        return False


@contextmanager
def _signals_held() -> Iterator[None]:
    """Hold each signal back while the block runs, and send it at the end.

    The handler of a signal, such as ctrl+c, can raise in any Python code of
    the main thread, a callback of Tree-sitter too. The library turns an
    exception of the callback that reads into a ``SystemError``. The file
    then counts as one that does not parse, and the run does not stop.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    came: list[int] = []
    handlers = {number: signal.getsignal(number) for number in _SIGNALS}
    handlers = {number: does for number, does in handlers.items() if callable(does)}
    try:
        for number in handlers:
            signal.signal(number, lambda number, _frame: came.append(number))
        yield
    finally:
        for number, handler in handlers.items():
            signal.signal(number, handler)
        for number in came:
            signal.raise_signal(number)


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
        values: Callable[[Any, bytes], Iterable[Any]] | None = None,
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
        # Suffix -> a grammar to read a file again with, when the main
        # grammar leaves an error in its tree.
        self._fallbacks = dict(fallbacks or {})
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
        # The kind of the chunks of a file that holds code and no
        # definition. Empty when such a file gives no chunk.
        self._whole_file = whole_file
        # The nodes that such a file is read for, from its tree and the text
        # the tree is made of. A file with none gives no chunk. They are all
        # the code when a language gives no function.
        self._values = values or self._code
        # The source as the grammar reads it, with the same line breaks.
        self._rewrite = rewrite

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Return a chunk for every recognized definition."""
        read = self._rewrite(source) if self._rewrite is not None else source
        data = read.encode("utf-8")
        lines = Lines(source)
        allowance = _Allowance()
        tree, chunks = self._read(self._grammar, path, lines, data, allowance)

        suffix = path.suffix.lower()
        if tree.root_node.has_error and suffix in self._fallbacks:
            fallback = self._fallbacks[suffix]
            try:
                other = self._read(fallback, path, lines, data, allowance)
            except PastBound as exc:
                log.debug("%s keeps its first reading. %s", path, exc)
            else:
                if _errors(other[0].root_node) < _errors(tree.root_node) and len(
                    other[1]
                ) >= len(chunks):
                    tree, chunks = other

        if not chunks and self._whole_file:
            chunks = [
                Chunk(
                    path=path,
                    text=lines.text(first, last),
                    kind=self._whole_file,
                    language=self.language,
                    symbol=path.stem,
                    start_line=first,
                    end_line=last,
                )
                for first, last in _blocks(lines, self._values(tree.root_node, data))
            ]
        if not chunks and tree.root_node.has_error:
            raise ParseError(f"No definition could be read from {path}")
        return chunks

    def _code(self, root: Any, _data: bytes) -> list[Any]:
        """Return each node of *root* that is not a comment.

        Return none when the grammar read none of them.
        """
        code = [
            child
            for child in root.children
            if child.is_named and child.type not in self._comments
        ]
        return code if any(not child.is_error for child in code) else []

    def _read(
        self,
        grammar: Any,
        path: Path,
        lines: Lines,
        data: bytes,
        allowance: _Allowance,
    ) -> tuple[Any, list[Chunk]]:
        """Parse *data* with *grammar* and return the tree and its chunks."""
        tree = allowance.parse(grammar, data)
        chunks = self._visit(tree.root_node, path, lines, data)
        return tree, _drop_redundant_declarations(chunks)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _visit(self, root: Any, path: Path, lines: Lines, data: bytes) -> list[Chunk]:
        """Return a chunk for each recognized node below *root*, in file order."""
        names = Names()
        chunks: list[Chunk] = []
        # The nodes around the child that the walk is at, the root first.
        around = [_Open(root.type, root.children, None)]
        while around:
            node = around[-1]
            node.at += 1
            if node.at == len(node.children):
                around.pop()
                continue
            child = node.children[node.at]
            kind = self._kinds.get(child.type)
            if kind is None:
                around.append(_Open(child.type, child.children, node.above))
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
            if node.above and child.type in self._member_kinds:
                kind = self._member_kinds[child.type]

            name = self._name_of(child, data)
            symbol = names.under(node.above, name, self._separator) if name else None

            start = self._start_line(around)
            end = child.end_point[0] + 1
            chunks.append(
                Chunk(
                    path=path,
                    text=lines.text(start, end),
                    kind=kind,
                    language=self.language,
                    symbol=symbol,
                    start_line=start,
                    end_line=end,
                )
            )

            # Read a container too, so its members get a qualified name.
            if child.type in self._containers:
                above = symbol or node.above
                around.append(_Open(child.type, child.children, above))
        return chunks

    def _start_line(self, around: Sequence[_Open]) -> int:
        """Return the first line of the node the walk is at, its comment included.

        *around* holds the nodes around it. A doc comment names what the
        code does, which is exactly the context a search needs, so keep
        it with the definition.
        """
        depth = len(around) - 1
        while depth and around[depth].type in self._wrappers:
            depth -= 1
        siblings, at = around[depth].children, around[depth].at
        start = siblings[at].start_point[0] + 1
        while at and siblings[at - 1].type in self._comments:
            at -= 1
            if siblings[at].end_point[0] + 1 != start - 1:
                break
            start = siblings[at].start_point[0] + 1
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
        """Follow the naming fields down to an identifier.

        Follow the first field to its end before the next one.
        """
        waiting = [node]
        while waiting:
            node = waiting.pop()
            for field in reversed(_NAME_FIELDS):
                child = node.child_by_field_name(field)
                if child is not None:
                    waiting.append(child)
            if waiting and waiting[-1].type in _NAME_TYPES:
                return waiting[-1]
        return None


def _build_parser(grammar: Any) -> Any:
    """Return a new parser for *grammar*, for one parse.

    It takes less than a microsecond. The library loads on first use.
    """
    from tree_sitter import Language, Parser

    return Parser(Language(grammar))


def _blocks(lines: Lines, values: Iterable[Any]) -> list[tuple[int, int]]:
    """Return the first and the last line of each block of a file with *values*.

    A block is a run of lines with a value and no blank line, so it holds the
    comment lines right above the value. A blank line inside a value, such as a
    table of numbers, ends no block. A short block goes on to the end of the
    next one, with the lines between, while it stays short up to there. Any
    other run with no value, such as the text of a license, is in no block,
    because it hides the values beside it. A short file is one block, and so is
    a very long one. A file with no value has none.
    """
    size = lines.size(1, len(lines))
    enough = max(BLOCK_CHARS, size // MOST_BLOCKS)
    blocks: list[tuple[int, int]] = []
    for value in values:
        if size <= enough or size > MOST_DIVIDED:
            return [(1, len(lines))]
        first = value.start_point[0] + 1
        # A macro ends at the start of the line below it.
        row, column = value.end_point
        last = row + bool(column)
        start, end = blocks[-1] if blocks else (0, 0)
        if last <= end:
            continue
        while first > end + 1 and not lines.is_blank(first - 1):
            first -= 1
        while last < len(lines) and not lines.is_blank(last + 1):
            last += 1
        if blocks and (first <= end or lines.size(start, first - 1) < enough):
            blocks[-1] = start, last
        else:
            blocks.append((first, last))
    return blocks


def _errors(root: Any) -> int:
    """Count the nodes of a tree that a grammar could not read."""
    count = 0
    waiting = [root]
    while waiting:
        node = waiting.pop()
        if node.has_error:
            count += bool(node.is_error or node.is_missing)
            waiting.extend(node.children)
    return count


def _declares_function(declaration: Any) -> bool:
    """Return True when *declaration* declares a function, not a variable."""
    waiting = [declaration]
    while waiting:
        node = waiting.pop()
        if node.type == _FUNCTION_DECLARATOR:
            return True
        waiting.extend(reversed(node.children))
    return False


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

"""Parse YAML and JSON documents. ``yaml.py`` and ``json.py`` build it.

Split a document at the entries it is made of. One vector cannot stand
for several unrelated things, however few bytes they occupy: measured on
a real specification corpus, indexing each test case separately rather
than each file moved top-one retrieval from 30 percent to 90 percent.
Size was never the problem; a single embedding of ten unrelated purposes
was.

Index a document whole when it holds no such entries, and split further
when a piece is still too large for the embedding model to read, since
it drops what it cannot reach without saying so.

Parse rather than merely read, so a malformed document is reported
instead of being embedded as if it were prose.

An alias names a value again, and nested aliases multiply it, so a
kilobyte can stand for more values than a machine holds. Count what the
aliases repeat before anything follows them.
"""

import bisect
import functools
import logging
import re
from collections.abc import Sequence
from itertools import accumulate
from pathlib import Path
from typing import Any

from ish.adapters.parser._limits import MAX_CHUNK_CHARS, Names
from ish.application.ports.parser import ParseError
from ish.domain.chunk import Chunk
from ish.domain.text import split_lines

log = logging.getLogger(__name__)


# Keys whose value names the document, in the order they are preferred.
_TITLE_KEYS = ("title", "name", "description", "purpose")

# How many values the aliases of one document may repeat. The bound keeps
# the time and the memory of a split in proportion to the file. Of 1,979
# YAML and JSON files of eight public trees, none repeats more than 5.
MAX_REPEATED = 100_000


class StructuredParser:
    """Emit one chunk per YAML or JSON document, or per part of a large one."""

    def __init__(self, language: str, suffixes: frozenset[str]) -> None:
        self.language = language
        self.suffixes = suffixes
        # How much text the embedding model reads. The composition root
        # sets it from the window the settings name.
        self.limit = MAX_CHUNK_CHARS

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Return a chunk for the document, or one for each entry it holds."""
        import yaml

        if not source.strip():
            return []

        try:
            root = yaml.compose(source)
            repeated = _repeated(root)
            if repeated > MAX_REPEATED:
                raise ParseError(
                    f"The aliases repeat {repeated} values, more than {MAX_REPEATED}"
                )
            # A merge key follows its aliases, so load after the count.
            title = _name_of(_load(source), path)
            return self._parts(path, source, root, title)
        except yaml.YAMLError as exc:
            raise ParseError(str(exc).replace("\n", " ")) from exc
        except RecursionError as exc:
            raise ParseError("The values nest too deep to read") from exc

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parts(self, path: Path, source: str, root: Any, title: str) -> Sequence[Chunk]:
        """Return the document whole, or one chunk for each entry it holds."""
        lines = _Lines(source)
        numbers = _Numbers(source)
        entries = _Entries()
        whole = self._chunk(path, lines, 1, len(lines), title, "document")
        if not entries.within(root) and len(source) <= self.limit:
            return [whole]

        chunks: list[Chunk] = []
        oversized: list[tuple[str, int]] = []
        names = Names()
        self._split(
            root, path, lines, numbers, entries, names, [title], chunks, oversized
        )
        _report_oversized(path, oversized)
        log.debug("Split %s into %d chunks", path, len(chunks))
        return chunks or [whole]

    def _chunk(
        self,
        path: Path,
        lines: "_Lines",
        start: int,
        end: int,
        symbol: str,
        kind: str,
    ) -> Chunk:
        """Build one chunk from a line range."""
        return Chunk(
            path=path,
            text=lines.text(start, end),
            kind=kind,
            language=self.language,
            symbol=symbol,
            start_line=start,
            end_line=end,
        )

    def _split(
        self,
        node: Any,
        path: Path,
        lines: "_Lines",
        numbers: "_Numbers",
        entries: "_Entries",
        names: Names,
        trail: list[str],
        chunks: list[Chunk],
        oversized: list[tuple[str, int]],
        *,
        may_split_list: bool = True,
    ) -> None:
        """Emit *node* as one chunk, or its parts when it holds several.

        Stop at the first list of things. Its items are the things this
        document describes; going deeper would scatter each of them
        across its own fields. Go deeper only for a piece too large for
        the embedding model to read.
        """
        start, end = _span(node, numbers)
        size = lines.size(start, end)
        symbol = names.join(trail)

        children = list(_children(node, numbers))
        divisible = (may_split_list and entries.within(node)) or size > self.limit
        if not children or not divisible:
            if size > self.limit:
                oversized.append((symbol, size))
            kind = "document" if len(trail) == 1 else "section"
            chunks.append(self._chunk(path, lines, start, end, symbol, kind))
            return

        # Items of a list are the things themselves, so do not divide
        # them again by the same rule.
        inner = node.node if isinstance(node, _Ranged) else node
        deeper = may_split_list and inner.id != "sequence"

        for index, (name, child, child_start) in enumerate(children):
            # Give the first part the line that opened the container, so
            # the key naming it is not lost between the pieces.
            begin = start if index == 0 else child_start
            self._split(
                _Ranged(child, begin, _span(child, numbers)[1]),
                path,
                lines,
                numbers,
                entries,
                names,
                [*trail, name],
                chunks,
                oversized,
                may_split_list=deeper,
            )


def _report_oversized(path: Path, values: list[tuple[str, int]]) -> None:
    """Report the values of one file that no rule can divide.

    One line a file rather than one a value. A generated document holds
    thousands of them, and a warning for each buries every other line of
    an index run.
    """
    if not values:
        return

    symbol, size = max(values, key=lambda value: value[1])
    if len(values) == 1:
        log.warning(
            "%s: %s holds %d characters and cannot be divided. "
            "Only its opening is searchable.",
            path,
            symbol,
            size,
        )
        return

    log.warning(
        "%s: %d values cannot be divided, the largest %s at %d characters. "
        "Only their openings are searchable.",
        path,
        len(values),
        symbol,
        size,
    )


class _Ranged:
    """A node carried with the line range its key opens."""

    def __init__(self, node: Any, start: int, end: int) -> None:
        self.node = node
        self.start = start
        self.end = end


class _Lines:
    """Give the text and the size of a run of lines.

    Keep the count of the characters before each line, because each value
    asks for the size of its lines and nested values share them. Keep each
    text, because each alias of a value names the same lines.
    """

    def __init__(self, source: str) -> None:
        self._lines = split_lines(source)
        self._before = [0, *accumulate(len(line) for line in self._lines)]
        self._texts: dict[tuple[int, int], str] = {}

    def __len__(self) -> int:
        """Return the count of lines."""
        return len(self._lines)

    def size(self, first: int, last: int) -> int:
        """Return the count of characters from line *first* to line *last*."""
        # An empty value at the end of a file starts past its last line.
        end = len(self._lines)
        return self._before[min(last, end)] - self._before[min(first - 1, end)]

    def text(self, first: int, last: int) -> str:
        """Return the text from line *first* to line *last*."""
        text = self._texts.get((first, last))
        if text is None:
            text = "".join(self._lines[first - 1 : last])
            self._texts[first, last] = text
        return text


class _Numbers:
    """Number the marks of PyYAML by LF, as every parser numbers a line.

    ``mark.line`` of PyYAML also counts NEL, U+2028, and U+2029 as a line
    end, so it differs from a count by LF in a file that holds one of
    them. Count the LF before the character offset of a mark instead.
    Keep the offset of each LF, because a generated document holds
    thousands of nodes and a count from the start for each costs too much.
    """

    def __init__(self, source: str) -> None:
        self._source = source
        self._breaks = [found.start() for found in re.finditer("\n", source)]

    def line(self, mark: Any) -> int:
        """Return the 0-based line of *mark*: the count of LF before it."""
        return bisect.bisect_left(self._breaks, mark.index)

    def last(self, mark: Any) -> int:
        """Return the 1-based line of the last character a node holds.

        Step back over the indent before the end *mark*. A block node then
        ends on the LF that closes it. A flow node, or the last node of a
        file with no final LF, ends on a character inside its line, and
        that line is the last one of the node.
        """
        end = mark.index
        while end > 0 and self._source[end - 1] in " \t":
            end -= 1
        return bisect.bisect_left(self._breaks, end - 1) + 1


def _span(node: Any, numbers: _Numbers) -> tuple[int, int]:
    """Return the 1-based inclusive line range a node covers."""
    if isinstance(node, _Ranged):
        return node.start, node.end
    start = numbers.line(node.start_mark) + 1
    return start, max(start, numbers.last(node.end_mark))


class _Entries:
    """Tell which nodes hold, or lead to, a list of things.

    A sequence of mappings is a list of distinct things, and each
    deserves its own vector. A mapping is the attributes of one thing,
    and splitting it would scatter that thing across several vectors.
    Descend a mapping only to reach a list beneath it.

    Keep the answer for each node, because the split asks at each level
    and an alias names one node many times.
    """

    def __init__(self) -> None:
        self._known: dict[int, bool] = {}

    def within(self, node: Any) -> bool:
        """Return True when *node* holds, or leads to, a list of things."""
        inner = getattr(node, "node", node)
        if inner is None:
            return False
        known = self._known.get(id(inner))
        if known is None:
            known = self._known[id(inner)] = self._leads(inner)
        return known

    def _leads(self, node: Any) -> bool:
        if node.id == "sequence":
            return any(item.id == "mapping" for item in node.value)
        if node.id == "mapping":
            return any(self.within(value) for _key, value in node.value)
        return False


def _repeated(root: Any) -> int:
    """Return how many values the aliases of a document repeat.

    Compare the values of the document as it reads with the nodes that
    PyYAML composed, one node for a value and all its aliases. Raise
    ``ParseError`` for an alias inside the value that it names.
    """
    if root is None:
        return 0
    # None marks a node whose parts are not counted yet.
    sizes: dict[int, int | None] = {}

    def size(node: Any) -> int:
        if id(node) in sizes:
            known = sizes[id(node)]
            if known is None:
                raise ParseError("An alias names a value that holds the alias")
            return known
        sizes[id(node)] = None
        parts = node.value if node.id == "sequence" else ()
        if node.id == "mapping":
            parts = [part for pair in node.value for part in pair]
        total = 1 + sum(size(part) for part in parts)
        sizes[id(node)] = total
        return total

    return size(root) - len(sizes)


def _load(source: str) -> object:
    """Return the values of a document, with None for each that is no text."""
    loader = _loader()(source)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


@functools.cache
def _loader() -> Any:
    """Return the safe loader of PyYAML that reads a text and nothing else.

    Only a text names a document. So convert no number, date, or flag. A
    value that its type does not accept, such as the date ``2024-13-45``
    or an integer of 5,000 digits, then costs its document no chunk.
    """
    import yaml

    class Loader(yaml.SafeLoader):
        """Read each number, date, and flag as None."""

    def nothing(loader: Any, node: Any) -> None:
        # Refuse a list or a mapping that carries the tag of a scalar.
        loader.construct_scalar(node)

    for kind in ("bool", "int", "float", "timestamp"):
        Loader.add_constructor(f"tag:yaml.org,2002:{kind}", nothing)
    return Loader


def _children(node: Any, numbers: _Numbers) -> Sequence[tuple[str, Any, int]]:
    """Return the named parts of a node, with the line each one starts on."""
    inner = node.node if isinstance(node, _Ranged) else node
    if inner.id == "mapping":
        return [
            (str(key.value), value, numbers.line(key.start_mark) + 1)
            for key, value in inner.value
        ]
    if inner.id == "sequence":
        return [
            (_item_name(item, index), item, numbers.line(item.start_mark) + 1)
            for index, item in enumerate(inner.value)
        ]
    return []


def _item_name(item: Any, index: int) -> str:
    """Name a sequence entry from its own contents when it says so."""
    if item.id == "mapping":
        for key, value in item.value:
            if str(key.value) in _TITLE_KEYS and value.id == "scalar":
                text = str(value.value).strip()
                if text:
                    return text[:80]
    return f"[{index}]"


def _name_of(document: object, path: Path) -> str:
    """Name the document from its own contents when it says so.

    Fall back to the file stem, which is what a reader would call it.
    """
    if isinstance(document, dict):
        for key in _TITLE_KEYS:
            value = document.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        metadata = document.get("metadata")
        if isinstance(metadata, dict):
            for key in _TITLE_KEYS:
                value = metadata.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return path.stem

"""Resolve the includes of an AsciiDoc file, as the text a reader would see.

A specification assembles its tables from other files. A section lists
its registers as ``include::{_REG_TIMER_LOAD}[{REG_TIMER_LOAD}]``,
where one attribute names the file and another the tagged region of it,
and both are defined in attribute files that the document includes first.
Left as written, the section holds the directives and none of the values.

Expand each line of a file into the text it stands for: an include
becomes the lines it selects, expanded in turn, and every other line
stays as it is. Keep one result per line of the file, so a section still
runs from its heading to the next and its line numbers stay true.

Asciidoctor does more than this. Here an attribute is set when it is
defined and read when an include names it, a tag selects the lines
between ``tag::name[]`` and ``end::name[]``, a range such as
``lines=2..7`` selects those lines of the file, and a path is read
relative to the file that holds the include. An included file shows its text but
not its attribute definitions or comments, so a file of 64,000
definitions adds attributes and no lines. Conditional directives stay as
text. A file that cannot be read leaves its include as written. So does a
file that the reader refuses, because it lies outside the tree and the
sources. The reader decides that, and an expander with no reader reads
no file at all.

A tree on a server can take a second for each request. Before the
expander first reads a file that it does not keep from the includes of
a file, it asks the reader for every file that the includes of the
rest of that file name, as far as the attributes known then resolve
them. It scans each file once in an expansion, so an expansion stays
linear in its lines. ``prefetch()`` gets the files
that the includes of several files read, one level of includes a
request. A wrong guess costs a file that nothing reads, never a wrong
text.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ish.application.ports.parser import FileReader
from ish.domain.text import decode, split_lines

log = logging.getLogger(__name__)

# Includes nest: a document includes an attribute file that includes
# another. Stop at this depth, which also ends a file that includes itself.
MAX_DEPTH = 8

# A line may hold a megabyte. So each pattern reads a line in one pass:
# no part of it can start again at each character of a long run.
_ATTRIBUTE = re.compile(r":(!?)(\w[\w-]*)(!?):(?:\s(.*))?\Z", re.DOTALL)
_INCLUDE = re.compile(r"^include::([^\[]+)\[([^\]]*)\]\s*$")
_REFERENCE = re.compile(r"\{([\w][\w-]*)\}")
_TAG = re.compile(r"(tag|end)::(.+)", re.DOTALL)
# One option of an include: a name, =, and a value, quoted or bare. A
# quoted value may hold a comma, as in lines="1,3..5". A name starts where
# no character of a name stands before it.
_OPTION = re.compile(r'(?<![\w-])([\w-]+)\s*=\s*("[^"]*"|[^,]*)')

# The digits of a line number that count. A number this long is past the
# end of any file, and int() refuses a text of more than 4,300 digits.
_MAX_DIGITS = 18


class NoFiles:
    """Refuse each file, for an expander that is given no reader.

    An include can name any file of the machine. So whoever wants the
    text of one says from where, and no expander reads the disk because
    a caller left the reader out.
    """

    def read_bytes(self, path: Path) -> bytes:
        """Raise ``PermissionError``."""
        raise PermissionError("No reader was given for the includes")

    def version(self, path: Path) -> object:
        """Raise ``PermissionError``."""
        raise PermissionError("No reader was given for the includes")

    def prefetch(self, paths: Sequence[Path]) -> None:
        """Do nothing."""


def _resolved(path: Path) -> Path | None:
    """Return *path* resolved, or None when it cannot be resolved.

    The target of an include is any text, such as one with a NUL, or the
    name of a link that leads to itself.
    """
    try:
        return path.resolve()
    except (OSError, ValueError, RuntimeError):
        return None


@dataclass(frozen=True)
class _Selection:
    """Hold what an include selects of a file: line ranges, tags, or the whole file.

    A range runs from its first line to its last, counted from 1, and a
    last line of None runs to the end of the file.
    """

    lines: tuple[tuple[int, int | None], ...] = ()
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Definitions:
    """Hold what a file of definitions reads from outside, and what it defines."""

    reads: tuple[str, ...]
    names: tuple[str, ...]


@dataclass(frozen=True)
class _File:
    """Hold what the expander keeps of one version of an included file.

    A file that shows text has no *definitions*.
    """

    stamp: object
    lines: list[str]
    definitions: _Definitions | None


@dataclass
class _Context:
    """Hold what one expansion has learned so far.

    An expansion for ``prefetch()`` gives *noted*: it adds each file the
    expander does not keep to it, and reads only the files of *fetched*.
    """

    attributes: dict[str, str] = field(default_factory=dict)
    reading: list[Path] = field(default_factory=list)
    missing: set[Path] = field(default_factory=set)
    # The files that a prefetch of this expansion asked for, and the
    # files whose includes it scanned for them.
    hinted: set[Path] = field(default_factory=set)
    scanned: set[Path] = field(default_factory=set)
    noted: dict[Path, None] | None = None
    fetched: set[Path] = field(default_factory=set)


class Expander:
    """Expand the includes of AsciiDoc files, and remember the files it read.

    One expander serves a whole index run. An attribute file of 64,000
    lines is included by every specification of a tree, so read each file
    once and keep its lines while its version stands.
    """

    def __init__(self) -> None:
        # The encodings to try for an included file that is not UTF-8.
        # The parser sets them, so an include reads as the scan reads.
        self.encodings: tuple[str, ...] = ()
        # Where an included file is read from. The parser sets it, so a
        # tree from a source reads its includes from the source. Each use
        # of a file asks it for the version first, so a file it refuses
        # never comes from the lines kept here.
        self.reader: FileReader = NoFiles()
        self._files: dict[Path, _File] = {}
        # What including a file of definitions sets, for the values it reads.
        self._effects: dict[tuple, dict[str, str | None]] = {}

    def expand(self, path: Path, lines: list[str]) -> list[str]:
        """Return the text each line of *path* stands for, one entry a line."""
        context = _Context(reading=[path.resolve()])
        expanded = self._each(path, lines, context, depth=0)
        if context.missing:
            log.debug(
                "%s: %d included files could not be read",
                path,
                len(context.missing),
            )
        return expanded

    def prefetch(self, paths: Sequence[Path]) -> None:
        """Get the files that the includes of *paths* read, one level a request.

        Expand each file, and note each file that an include names and
        the expander does not keep, in place of a read. Ask the reader
        for the noted files of all *paths* at once, then expand again,
        because a file got in one round can set the attribute that names
        the file of the next. Stop when a round notes no new file. Skip
        a file of *paths* that cannot be read.
        """
        tops: list[tuple[Path, list[str]]] = []
        for path in paths:
            try:
                raw = self.reader.read_bytes(path)
                tops.append((path, split_lines(decode(raw, self.encodings))))
            except (OSError, UnicodeDecodeError):
                continue
        fetched: set[Path] = set()
        # Each round reads one level of includes deeper, and MAX_DEPTH
        # ends the expansion in any case.
        for _ in range(MAX_DEPTH + 1):
            noted: dict[Path, None] = {}
            for path, lines in tops:
                context = _Context(
                    reading=[path.resolve()], noted=noted, fetched=fetched
                )
                self._each(path, lines, context, depth=0)
            fresh = [file for file in noted if file not in fetched]
            if not fresh:
                return
            fetched.update(fresh)
            self.reader.prefetch(fresh)

    def _each(
        self, path: Path, lines: list[str], context: _Context, depth: int
    ) -> list[str]:
        """Return the text each line of *lines*, a part of *path*, stands for."""
        return [self._line(path, lines, n, context, depth) for n in range(len(lines))]

    def _line(
        self, path: Path, lines: list[str], n: int, context: _Context, depth: int
    ) -> str:
        """Return the text of line *n*: its include expanded, or the line itself."""
        line = lines[n]
        definition = _definition(line)
        if definition:
            self._define(*definition, context)
            # An included file of definitions sets attributes and shows
            # nothing. The file being expanded keeps its own lines.
            return line if depth == 0 else ""
        if depth > 0 and line.lstrip().startswith("//"):
            return ""
        include = _INCLUDE.match(line.rstrip("\n"))
        if include is None:
            return line
        target = self._substitute(include.group(1).strip(), context)
        options = self._substitute(include.group(2), context)
        if "{" in target:
            return line
        file = _resolved(path.parent / target)
        if file is None or depth >= MAX_DEPTH or file in context.reading:
            return line
        # Scan each file once. A target whose attribute an included file
        # sets stays unresolved in that scan. A scan for each such target
        # would cost a file of N chapters N scans of N lines.
        if (
            context.noted is None
            and path not in context.scanned
            and file not in self._files
            and file not in context.hinted
        ):
            context.scanned.add(path)
            self._hint(path, lines[n:], context)
        found = self._read(file, context)
        if found is None:
            return line
        selection = _selection(options)
        whole = not (selection.lines or selection.tags)
        if whole and found.definitions is not None:
            self._apply(file, found, found.definitions, context)
            return ""
        context.reading.append(file)
        try:
            chosen = _select(found.lines, selection)
            text = "".join(self._each(file, chosen, context, depth + 1))
        finally:
            context.reading.pop()
        if text and not text.endswith("\n"):
            text += "\n"
        return text

    def _apply(
        self, file: Path, kept: _File, definitions: _Definitions, context: _Context
    ) -> None:
        """Set what a file of definitions sets, from the cache when it can.

        A specification includes an attribute file of 64,000 lines, and
        every specification of a tree includes the same one. Its effect
        depends only on the attributes its values read, so key it by them.
        Keep the value of each name that the file defines, also of one
        that the document had set to that value, because the next document
        may not have it.
        """
        read = tuple(context.attributes.get(name) for name in definitions.reads)
        key = (file, kept.stamp, read)
        effect = self._effects.get(key)
        if effect is None:
            for raw in kept.lines:
                definition = _definition(raw)
                if definition:
                    self._define(*definition, context)
            self._effects[key] = {
                name: context.attributes.get(name) for name in definitions.names
            }
            return
        for name, value in effect.items():
            if value is None:
                context.attributes.pop(name, None)
            else:
                context.attributes[name] = value

    def _hint(self, path: Path, rest: list[str], context: _Context) -> None:
        """Ask the reader for each file that the includes of *rest* name.

        *rest* holds the lines of *path* from an include of a file that
        the expander does not keep. Resolve each target with the
        attributes known now and the definitions of *rest* above it. A
        target that needs a definition of an included file is read on
        its own. Leave out a file the expander keeps or asked for.
        """
        local: dict[str, str | None] = {}

        def value(match: re.Match[str]) -> str:
            name = match.group(1)
            found = local[name] if name in local else context.attributes.get(name)
            return match.group(0) if found is None else found

        wanted: list[Path] = []
        for raw in rest:
            definition = _definition(raw)
            if definition:
                name, given = definition
                local[name] = None if given is None else _REFERENCE.sub(value, given)
                continue
            include = _INCLUDE.match(raw.rstrip("\n"))
            if include is None:
                continue
            target = _REFERENCE.sub(value, include.group(1).strip())
            if "{" in target:
                continue
            file = _resolved(path.parent / target)
            if file is None or file in self._files:
                continue
            if file not in context.hinted:
                context.hinted.add(file)
                wanted.append(file)
        self.reader.prefetch(wanted)

    def _define(self, name: str, value: str | None, context: _Context) -> None:
        """Set the attribute *name*, or unset it when *value* is None."""
        if value is None:
            context.attributes.pop(name, None)
            return
        context.attributes[name] = self._substitute(value, context)

    @staticmethod
    def _substitute(text: str, context: _Context) -> str:
        """Replace each ``{name}`` the attributes define, and keep the rest."""
        return _REFERENCE.sub(
            lambda m: context.attributes.get(m.group(1), m.group(0)), text
        )

    def _read(self, file: Path, context: _Context) -> _File | None:
        """Return *file* with its lines, from the cache while it has not changed.

        A file whose version is unknown keeps the lines read first. For
        an expansion that notes files, note a file that is not kept and
        not fetched, and return None.
        """
        try:
            stamp = self.reader.version(file)
        except OSError:
            context.missing.add(file)
            return None
        cached = self._files.get(file)
        if cached and (stamp is None or cached.stamp == stamp):
            return cached
        if context.noted is not None and file not in context.fetched:
            context.noted[file] = None
            return None
        try:
            raw = self.reader.read_bytes(file)
            lines = split_lines(decode(raw, self.encodings))
        except (OSError, UnicodeDecodeError):
            context.missing.add(file)
            return None
        kept = _File(stamp, lines, _definitions(lines))
        self._files[file] = kept
        return kept


def _definitions(lines: list[str]) -> _Definitions | None:
    """Return what a file of definitions reads from outside, and what it defines.

    Return None for a file with any line that is not a definition, a
    comment, or blank, because such a file shows text where it is
    included.
    """
    defined: dict[str, None] = {}
    reads: dict[str, None] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        definition = _definition(line)
        if definition is None:
            return None
        name, value = definition
        found = _REFERENCE.findall(value or "")
        reads.update((r, None) for r in found if r not in defined)
        defined[name] = None
    return _Definitions(tuple(reads), tuple(defined))


def _definition(line: str) -> tuple[str, str | None] | None:
    """Return the name and the value that *line* defines, or None for other text.

    A line that unsets the name, ``:name!:`` or ``:!name:``, gives it no
    value.
    """
    match = _ATTRIBUTE.match(line)
    if match is None:
        return None
    unset, name, unset_after, value = match.groups()
    return name, None if unset or unset_after else (value or "").strip()


def _marker(line: str) -> tuple[bool, str] | None:
    """Return whether *line* opens a tag, and which tag, or None for other text.

    A marker is ``tag::name[]`` or ``end::name[]``, and a comment around
    it is text of the line. A name holds no bracket, so search each text
    between two brackets once.
    """
    if "[]" not in line:
        return None
    parts = line.split("[")
    for text, after in zip(parts, parts[1:], strict=False):
        match = _TAG.search(text) if after.startswith("]") else None
        if match:
            return match.group(1) == "tag", match.group(2)
    return None


def _selection(options: str) -> _Selection:
    """Return what an include selects: ``lines=2..7``, ``tag=a``, or ``tags=a;b``.

    Read ``lines`` first, as Asciidoctor does when an include names both.
    A ``lines`` value with no valid range selects nothing by number.
    """
    found = {
        name.strip(): value.strip().strip('"')
        for name, value in _OPTION.findall(options)
    }
    ranges = _ranges(found.get("lines", ""))
    if ranges:
        return _Selection(lines=ranges)
    for key in ("tag", "tags"):
        if key in found:
            names = (n.strip() for n in re.split(r"[;,]", found[key]))
            return _Selection(
                tags=tuple(n for n in names if n and not n.startswith("!"))
            )
    return _Selection()


def _ranges(value: str) -> tuple[tuple[int, int | None], ...]:
    """Return the line ranges of a ``lines`` value, without one that is not valid.

    A range is ``a..b``, or ``a`` for one line. ``a..-1`` and ``a..`` run
    to the end of the file. Ranges part on ``;`` or ``,``.
    """
    ranges: list[tuple[int, int | None]] = []
    for part in re.split(r"[;,]", value):
        start, dots, end = part.strip().partition("..")
        first = _number(start)
        if first < 1:
            continue
        if not dots:
            ranges.append((first, first))
        elif end in ("", "-1"):
            ranges.append((first, None))
        elif _number(end) >= first:
            ranges.append((first, _number(end)))
    return tuple(ranges)


def _number(text: str) -> int:
    """Return the line number that *text* writes, or 0 when it writes none."""
    if not text.isdecimal():
        return 0
    return int(text.lstrip("0")[:_MAX_DIGITS] or "0")


def _select(lines: list[str], selection: _Selection) -> list[str]:
    """Keep the lines the selection names, or every line, and never a tag marker."""
    if selection.lines:
        chosen: list[str] = []
        taken = 0
        # The ranges can overlap, and the file shows each line once.
        for first, last in sorted(selection.lines, key=lambda r: r[0]):
            end = len(lines) if last is None else last
            chosen += lines[max(first - 1, taken) : end]
            taken = max(taken, end)
        return [line for line in chosen if _marker(line) is None]
    tags = set(selection.tags)
    if not tags:
        return [line for line in lines if _marker(line) is None]
    chosen = []
    inside: set[str] = set()
    for line in lines:
        marker = _marker(line)
        if marker is None:
            if inside:
                chosen.append(line)
            continue
        opens, name = marker
        if not opens:
            inside.discard(name)
        elif name in tags:
            inside.add(name)
    return chosen

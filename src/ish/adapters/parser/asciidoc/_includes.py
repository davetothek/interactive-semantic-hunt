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

A few short lines can name more text than a machine holds: attributes
that each repeat the one before it, or files that each include the next
one twice. So each expansion has a budget of steps and of characters. An
expansion that spends it keeps the text it has, and leaves the rest of
the file as written.
"""

import logging
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from ish.adapters.parser._limits import MAX_SOURCE_CHARS
from ish.application.ports.parser import MAX_TEXT_BYTES, FileReader
from ish.domain.text import decode, split_lines

log = logging.getLogger(__name__)

# Includes nest: a document includes an attribute file that includes
# another. Stop at this depth, which also ends a file that includes itself.
MAX_DEPTH = 8

# What one expansion may cost. A step is a line that an include brings in,
# about a microsecond. An include costs INCLUDE_STEPS more, because the
# system resolves its path. The characters are those of the lines that the
# includes bring in, and of the values that the attributes repeat.
#
# The bounds protect the time and the memory of an index run. A real
# document must fit, because one that does not loses text. The largest one
# known spends 472,357 steps. The most characters are 3,129,120, in a
# public manual. Each document has a budget of its own, and many documents
# can include one file that fans out, so a larger budget costs time.
#
# A file of definitions has steps of its own. A specification can set large
# files of attributes again in each chapter: the largest one known spends
# 3,222,732 of these steps. They pay for no path and no line of text, so
# this bound can be larger.
MAX_STEPS = 2 * 1024 * 1024
MAX_DEFINING_STEPS = 16 * 1024 * 1024
INCLUDE_STEPS = 100
MAX_TEXT_CHARS = 32 * 1024 * 1024

# What the expander keeps of the effects of definition files, in bytes, and
# what one expansion keeps of the effects it paid for. A name costs
# NAME_BYTES, for its place in memory. The first bound protects the memory
# of a run over documents that each give a file other values. The second
# protects it from one document that does so in each include. The largest
# real document keeps 38,971,711 bytes.
MAX_KEPT_BYTES = 256 * 1024 * 1024
MAX_APPLIED_BYTES = 64 * 1024 * 1024
NAME_BYTES = 128

# No system opens a longer path.
_MAX_PATH_CHARS = 4096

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


class _PastBudget(Exception):
    """Say that an expansion spent its budget."""


class _Budget:
    """Hold the steps and the characters that one expansion may still spend.

    The steps of the files of definitions count apart from the others.
    What a text costs depends on the text alone, never on what the
    expander keeps. An answer expands a file again and finds a chunk by
    its lines, so both expansions stop at the same line.
    """

    def __init__(self) -> None:
        self.steps = MAX_STEPS
        self.defining = MAX_DEFINING_STEPS
        self.chars = MAX_TEXT_CHARS

    def spend(self, steps: int = 0, defining: int = 0, chars: int = 0) -> None:
        """Take each cost, or raise ``_PastBudget`` when too little is left.

        *defining* is the steps of an included file of definitions. Call
        it before the work, so a text past the budget is never made.
        """
        self.steps -= steps
        self.defining -= defining
        self.chars -= chars
        if self.steps < 0 or self.defining < 0 or self.chars < 0:
            raise _PastBudget


def _resolved(folder: Path, target: str, budget: _Budget) -> Path | None:
    """Return *target* in *folder* resolved, or None when it cannot be resolved.

    The target of an include is any text, such as one with a NUL, or the
    name of a link that leads to itself. The system looks up each step of
    a path from the root, so a deep path costs the square of its depth.
    """
    budget.spend(steps=INCLUDE_STEPS + len(target))
    if len(target) > _MAX_PATH_CHARS:
        return None
    wanted = folder / target
    budget.spend(steps=len(wanted.parts) ** 2 // 16)
    try:
        return wanted.resolve()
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
    """Hold what a file of definitions reads from outside, and what it defines.

    *steps* is what it costs to read each definition once.
    """

    reads: tuple[str, ...]
    names: tuple[str, ...]
    steps: int


@dataclass(frozen=True)
class _Effect:
    """Hold the names that a file of definitions sets, and those it unsets.

    *chars* is what the values repeat of others. *size* is about what the
    effect and its key take in memory, in bytes.
    """

    values: dict[str, str]
    unset: tuple[str, ...]
    chars: int
    size: int


@dataclass(frozen=True)
class _File:
    """Hold what the expander keeps of one version of an included file.

    A file that shows text has no *definitions*. *markers* holds the
    number of each line that opens or closes a tag, and *tags* the ranges
    of lines of each tag. Hundreds of includes can each take one tag of a
    large file, so find the tags once.
    """

    stamp: object
    lines: list[str]
    definitions: _Definitions | None
    markers: set[int]
    tags: dict[str, list[tuple[int, int]]]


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
    # The effects this expansion has paid for, and their size together.
    applied: dict[tuple, _Effect] = field(default_factory=dict)
    applied_bytes: int = 0
    budget: _Budget = field(default_factory=_Budget)
    # A hint spends a budget of its own, because it changes no text.
    ahead: _Budget = field(default_factory=_Budget)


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
        self._effects: dict[tuple, _Effect] = {}
        # Two threads can expand at once. Each gets or sets a whole entry in
        # one step. The count can miss what one of them adds while the other
        # clears, until the next clear.
        self._kept_bytes = 0

    def expand(self, path: Path, lines: list[str]) -> list[str]:
        """Return the text each line of *path* stands for, one entry a line.

        Leave the lines past the budget as written. The document itself
        may be good, and one file that it includes is not, so a reader
        still finds the prose of the document.
        """
        context = _Context(reading=[path.resolve()])
        expanded: list[str] = []
        try:
            for n in range(len(lines)):
                expanded.append(self._line(path, lines, n, context, depth=0))
        except _PastBudget:
            rest = lines[len(expanded) :]
            expanded += rest
            log.warning(
                "%s: the includes cost more than one document may spend. "
                "%d of its includes stay as written",
                path,
                sum(line.startswith("include::") for line in rest),
            )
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
        a file of *paths* that cannot be read, or that is too large for a
        parse, because that parse reads no include. All rounds of a file
        share one budget, and a file that spends it notes no more.
        """
        tops: list[tuple[Path, list[str], _Budget]] = []
        for path in paths:
            try:
                raw = self.reader.read_bytes(path)
                if len(raw) > MAX_TEXT_BYTES:
                    continue
                text = decode(raw, self.encodings)
            except (OSError, UnicodeDecodeError):
                continue
            if len(text) <= MAX_SOURCE_CHARS:
                tops.append((path, split_lines(text), _Budget()))
        fetched: set[Path] = set()
        # Each round reads one level of includes deeper, and MAX_DEPTH
        # ends the expansion in any case.
        for _ in range(MAX_DEPTH + 1):
            noted: dict[Path, None] = {}
            for path, lines, budget in tops:
                context = _Context(
                    reading=[path.resolve()],
                    noted=noted,
                    fetched=fetched,
                    budget=budget,
                )
                with suppress(_PastBudget):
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
        known, budget = context.attributes.get, context.budget
        target = _substitute(include.group(1).strip(), known, budget)
        options = _substitute(include.group(2), known, budget)
        if "{" in target:
            return line
        budget.spend(steps=len(options))
        file = _resolved(path.parent, target, budget)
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
            chosen = _select(found, selection, budget)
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

        To set the names again costs an eighth of reading the file. The
        first use in an expansion costs four times the reading, for the
        time and for the memory of the effect, also when another document
        has paid for it. An expansion that holds too many effects drops
        them all, and pays for the next use of each one again. That count
        depends on the text alone, as each cost does.
        """
        budget = context.budget
        budget.spend(defining=definitions.steps // 8)
        read = tuple(context.attributes.get(name) for name in definitions.reads)
        key = (file, kept.stamp, read)
        effect = context.applied.get(key)
        if effect is None:
            budget.spend(defining=4 * definitions.steps)
            effect = self._effects.get(key)
            if effect is None:
                effect = self._effect(kept, definitions, read, context)
                self._keep(key, effect)
            else:
                budget.spend(chars=effect.chars)
            if context.applied_bytes + effect.size > MAX_APPLIED_BYTES:
                context.applied.clear()
                context.applied_bytes = 0
            context.applied[key] = effect
            context.applied_bytes += effect.size
        context.attributes.update(effect.values)
        for name in effect.unset:
            context.attributes.pop(name, None)

    def _effect(
        self,
        kept: _File,
        definitions: _Definitions,
        read: tuple[str | None, ...],
        context: _Context,
    ) -> _Effect:
        """Read each definition of *kept*, and return what they set.

        *read* holds the values that they read. The key of the effect keeps
        these in memory, so they count in its size.
        """
        before = context.budget.chars
        for raw in kept.lines:
            definition = _definition(raw)
            if definition:
                self._define(*definition, context)
        known = context.attributes
        values = {name: known[name] for name in definitions.names if name in known}
        unset = tuple(name for name in definitions.names if name not in known)
        # Python takes up to four bytes for each character of a text that
        # is not ASCII.
        texts = [*values.values(), *(value for value in read if value)]
        size = sum(len(v) if v.isascii() else 4 * len(v) for v in texts)
        size += NAME_BYTES * (len(definitions.names) + len(read))
        return _Effect(values, unset, before - context.budget.chars, size)

    def _keep(self, key: tuple, effect: _Effect) -> None:
        """Keep *effect* for the next document, and drop the others when full."""
        if self._kept_bytes + effect.size > MAX_KEPT_BYTES:
            self._effects.clear()
            self._kept_bytes = 0
        self._effects[key] = effect
        self._kept_bytes += effect.size

    def _hint(self, path: Path, rest: list[str], context: _Context) -> None:
        """Ask the reader for each file that the includes of *rest* name.

        *rest* holds the lines of *path* from an include of a file that
        the expander does not keep. Resolve each target with the
        attributes known now and the definitions of *rest* above it. A
        target that needs a definition of an included file is read on
        its own. Leave out a file the expander keeps or asked for, and
        each file past the budget of the hints.
        """
        wanted: list[Path] = []
        with suppress(_PastBudget):
            for file in self._named(path, rest, context):
                if file not in self._files and file not in context.hinted:
                    context.hinted.add(file)
                    wanted.append(file)
        self.reader.prefetch(wanted)

    @staticmethod
    def _named(path: Path, rest: list[str], context: _Context) -> Iterator[Path]:
        """Yield each file that an include of *rest* names, as far as it is known."""
        local: dict[str, str | None] = {}

        def known(name: str) -> str | None:
            return local[name] if name in local else context.attributes.get(name)

        for raw in rest:
            definition = _definition(raw)
            if definition:
                name, given = definition
                local[name] = given and _substitute(given, known, context.ahead)
                continue
            include = _INCLUDE.match(raw.rstrip("\n"))
            if include is None:
                continue
            target = _substitute(include.group(1).strip(), known, context.ahead)
            if "{" in target:
                continue
            file = _resolved(path.parent, target, context.ahead)
            if file is not None:
                yield file

    def _define(self, name: str, value: str | None, context: _Context) -> None:
        """Set the attribute *name*, or unset it when *value* is None."""
        if value is None:
            context.attributes.pop(name, None)
            return
        known = context.attributes.get
        context.attributes[name] = _substitute(value, known, context.budget)

    def _read(self, file: Path, context: _Context) -> _File | None:
        """Return *file* with its lines, from the cache while it has not changed.

        A file whose version is unknown keeps the lines read first. For
        an expansion that notes files, note a file that is not kept and
        not fetched, and return None. Raise ``_PastBudget`` for a file
        that holds more text than one expansion may bring in.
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
            # UTF-8 takes at most four bytes a character, so a larger file holds
            # too many characters. Refuse it before the decoder makes them.
            if len(raw) > 4 * MAX_TEXT_CHARS:
                raise _PastBudget
            text = decode(raw, self.encodings)
        except (OSError, UnicodeDecodeError):
            context.missing.add(file)
            return None
        # A list of short lines takes many times the memory of their text,
        # so judge the text before it is split.
        if len(text) > MAX_TEXT_CHARS or text.count("\n") > MAX_STEPS:
            raise _PastBudget
        lines = split_lines(text)
        kept = _File(stamp, lines, _definitions(lines), *_tags(lines))
        self._files[file] = kept
        return kept


def _substitute(text: str, known: Callable[[str], str | None], budget: _Budget) -> str:
    """Replace each ``{name}`` that *known* gives a value, and keep the rest."""

    def value(match: re.Match[str]) -> str:
        found = known(match.group(1))
        if found is None:
            return match.group(0)
        budget.spend(chars=len(found))
        return found

    return _REFERENCE.sub(value, text)


def _definitions(lines: list[str]) -> _Definitions | None:
    """Return what a file of definitions reads from outside, and what it defines.

    Return None for a file with any line that is not a definition, a
    comment, or blank, because such a file shows text where it is
    included.
    """
    defined: dict[str, None] = {}
    reads: dict[str, None] = {}
    # A long line costs more than a step. Count one for 256 characters.
    steps = len(lines) + sum(map(len, lines)) // 256
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        definition = _definition(line)
        if definition is None:
            return None
        name, value = definition
        found = _REFERENCE.findall(value or "")
        # The pattern starts at each brace, also at one that closes nothing.
        steps += (value or "").count("{")
        reads.update((r, None) for r in found if r not in defined)
        defined[name] = None
    return _Definitions(tuple(reads), tuple(defined), steps)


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


def _tags(lines: list[str]) -> tuple[set[int], dict[str, list[tuple[int, int]]]]:
    """Return the numbers of the marker lines, and the ranges of each tag.

    A tag runs from its first open marker to its next end marker, or to
    the end of the file. Lines count from 1.
    """
    markers: set[int] = set()
    ranges: dict[str, list[tuple[int, int]]] = {}
    opened: dict[str, int] = {}
    for number, line in enumerate(lines, 1):
        marker = _marker(line)
        if marker is None:
            continue
        markers.add(number)
        opens, name = marker
        if opens:
            opened.setdefault(name, number)
        elif name in opened:
            ranges.setdefault(name, []).append((opened.pop(name), number))
    for name, number in opened.items():
        ranges.setdefault(name, []).append((number, len(lines)))
    return markers, ranges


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


def _select(kept: _File, selection: _Selection, budget: _Budget) -> list[str]:
    """Keep the lines the selection names, or every line, and never a tag marker."""
    ranges: list[tuple[int, int | None]] = list(selection.lines)
    for name in dict.fromkeys(selection.tags):
        ranges += kept.tags.get(name, ())
    if not selection.lines and not selection.tags:
        ranges = [(1, None)]
    budget.spend(steps=len(ranges))
    chosen: list[str] = []
    taken = 0
    # The ranges can overlap, and the file shows each line once.
    for first, last in sorted(ranges, key=lambda r: r[0]):
        start = max(first, taken + 1)
        end = len(kept.lines) if last is None else min(last, len(kept.lines))
        if start > end:
            continue
        budget.spend(steps=end - start + 1)
        run = range(start, end + 1)
        chosen += [kept.lines[n - 1] for n in run if n not in kept.markers]
        taken = end
    budget.spend(chars=sum(map(len, chosen)))
    return chosen

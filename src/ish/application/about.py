"""Read what the owners of a tree wrote about it, and choose what a call shows.

``.ish/about.md`` beside the config file says what a tree holds. A file below
``.ish/about/`` says it of one source, one folder, or one group of sources, so
``.ish/about/board/SYS.md`` is the doc of ``board/SYS``. Each file is optional.

``Docs`` finds and reads the doc of a part. ``describe()`` is the one rule of
which docs a call shows and how much of each. The answer about a whole tree,
the ``/about`` of every chat, and the ``about`` tool all ask it.

A doc is a text that a stranger can have written. ``Docs`` reads it within a
bound and follows no link out of its tree. A front end shows what ``shown()``
gives, and a model reads a doc as data alone.
"""

import logging
import os
import posixpath
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain, count
from pathlib import Path, PurePosixPath

from ish.application.files import Files, Within
from ish.application.overview import Contents, Part, code_of, largest, unmarked
from ish.domain.text import decode

log = logging.getLogger(__name__)

# The folder of ish in a tree, the doc of the tree in it, and the folder of the
# docs of the parts.
FOLDER = ".ish"
DOC = "about.md"
PARTS = "about"

# The most characters of one doc, and the bytes that can hold them.
MAX_DOC_CHARS = 16_000
MAX_DOC_BYTES = 4 * MAX_DOC_CHARS
# The most characters of a summary, which is one cell of a table.
MAX_SUMMARY_CHARS = 400
# The most names that the message about an unknown part gives.
MAX_NAMES = 40
# The steps and the characters of the longest name of a part. A name comes from a
# call, and the work to find its doc grows fast with its steps.
MAX_STEPS = 32
MAX_NAME_CHARS = 1_000
# The quotes and the items of lists around a block of code that ``shown()`` finds.
MAX_NESTED = 16

# A blank other than a space, a tab, and a newline, such as a no-break space.
_BLANK = re.compile(r"[^\S \t\n]")
# What a view hides or obeys: the control characters, and the marks that change
# the direction of a text or take no width.
_HIDDEN = re.compile(
    r"[\x00-\x08\x0e-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff]"
)


@dataclass(frozen=True, slots=True)
class Doc:
    """The text that an owner wrote, as Markdown. *cut* says that it holds more."""

    text: str = ""
    cut: bool = False

    def __bool__(self) -> bool:
        return bool(self.text)


NO_DOC = Doc()


def doc_from(text: str, *, cut: bool = False) -> Doc:
    """Return *text* as a doc: no control character, and at most ``MAX_DOC_CHARS``.

    Cut a longer text at the end of a line. *cut* says that *text* is a part.
    """
    kept = text[: MAX_DOC_CHARS + 1]
    kept = kept.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_DOC_CHARS:
        cut = True
        kept = kept[: kept.rfind("\n") if "\n" in kept else MAX_DOC_CHARS]
    kept = _HIDDEN.sub("", _BLANK.sub(" ", kept)).strip()
    return Doc(kept, cut) if kept else NO_DOC


def part_name(typed: str) -> str:
    """Return the name of a part for *typed*, a path as a person writes it.

    Leave out each empty step and each ``.``, so ``./src`` is ``src``, and ``.`` is
    the whole tree, whose name is empty. Keep one slash at the end: ``docs/`` is the
    folder, where ``docs`` can also be a source.
    """
    typed = typed.strip()
    name = "/".join(step for step in typed.split("/") if step not in ("", "."))
    return f"{name}/" if name and typed.endswith("/") else name


def can_name(name: str) -> bool:
    """Return True when *name* is short enough for a part."""
    return len(name) <= MAX_NAME_CHARS and name.count("/") <= MAX_STEPS


# A heading of its own line, and the line below the words of the other form.
_HEADING = re.compile(r" {0,3}#{1,6}(?:\s|$)")
_BELOW = re.compile(r" {0,3}(?:=+|-+)\s*$")
# The data that a page tool reads at the start of a page.
_FRONT = re.compile(r"\A---\n.*?\n---(?:\n|\Z)", re.DOTALL)
# The start of a line that is no sentence: a list, a quote, a table, a tag, a
# picture, a rule, or a line of code.
_NO_WORDS = re.compile(
    r" {0,3}(?:[-*+](?:\s|$)|\d{1,9}[.)]\s|[>|<]|\[?!\[|(?:[*_-] *){3,}$)|(?: {4}|\t)"
)


def summary_of(text: str) -> str:
    """Return the first paragraph of *text* below its title, on one line.

    Return nothing when a second heading comes first, because the words below it
    describe one section. Cut a long paragraph at a word.
    """
    words: list[str] = []
    headings = 0
    pieces = (piece for piece in _pieces(_FRONT.sub("", text)) if not piece.code)
    # A piece ends in an empty line.
    for line in chain.from_iterable((*piece.lines, "") for piece in pieces):
        if words and _BELOW.match(line):
            # The words above are a title.
            words = []
            headings += 1
        elif not line or _HEADING.match(line) or _NO_WORDS.match(line):
            if words:
                break
            headings += _HEADING.match(line) is not None
        else:
            words.append(line)
        if headings > 1:
            return ""
    summary = " ".join(" ".join(words).split())
    if len(summary) <= MAX_SUMMARY_CHARS:
        return summary
    start = summary[: MAX_SUMMARY_CHARS - 3]
    return f"{start.rpartition(' ')[0] or start}..."


# A fence, after what holds its block: its indent, its run, and the rest.
_FENCE = re.compile(r"( {0,3})(`{3,}|~{3,})(.*)")
# What ends the name of a language, such as "c++", in the words of a fence.
_AFTER_LANGUAGE = re.compile(r"[^\w+#.-]")
# The mark of a quote, and that of an item of a list with the space after it. Five
# spaces or more are one space, and an indent of the text.
_QUOTE = re.compile(r" {0,3}> ?")
_ITEM = re.compile(r" {0,3}(?:[-*+]|\d{1,9}[.)])(?: {1,4}(?=\S)| (?= )|$)")


@dataclass(frozen=True, slots=True)
class _Piece:
    """A block of code of a doc, or the lines between two empty lines or blocks."""

    lines: list[str]
    code: bool = False
    language: str = ""


def _pieces(text: str) -> Iterator[_Piece]:
    """Give each block of code and each run of other lines of *text*, in order.

    Find a block as CommonMark does. At most three spaces come before its opening
    fence and its closing one, and before what holds it: a quote or an item of a
    list, also on the line that opens the item. The block ends with what holds it.
    Give its lines without the marks and the indent of that. Give the lines below
    it without that indent too, because the item does not go on past the block.
    """
    holders: list[int] = []
    lines: list[str] = []
    block: _Piece | None = None
    mark, indent, margin = "", 0, 0
    for line in text.split("\n"):
        if block is not None:
            # A tab in the code of a block that nothing holds stays a tab.
            inside, held = _within(line.expandtabs(4) if holders else line, holders)
            if held == len(holders):
                fence = _FENCE.fullmatch(inside)
                if fence and fence[2].startswith(mark) and not fence[3].strip():
                    yield block
                    block = None
                else:
                    spaces = len(inside) - len(inside.lstrip(" "))
                    block.lines.append(inside[min(spaces, indent) :])
                continue
            yield block
            block = None
        flat = line.expandtabs(4)
        bare = flat.rstrip()
        if bare[:margin].strip():
            margin = 0
        inside, held = _within(bare, holders)
        inside = _opened(inside, holders, held)
        fence = _FENCE.fullmatch(inside)
        if fence and not (fence[2][0] == "`" and "`" in fence[3]):
            if lines:
                yield _Piece(lines)
            lines = []
            language = _AFTER_LANGUAGE.split(fence[3].strip(), maxsplit=1)[0]
            block = _Piece([], True, language)
            mark, indent = fence[2], len(fence[1])
            above = bare[: len(bare) - len(inside)]
            margin = 0 if ">" in above else len(above) + indent
        elif bare:
            lines.append(flat[margin:] if margin else line)
        elif lines:
            yield _Piece(lines)
            lines = []
    if block is not None or lines:
        yield block or _Piece(lines)


def _within(line: str, holders: Sequence[int]) -> tuple[str, int]:
    """Return *line* inside of each of *holders* that goes on in it, and their count.

    A holder is the width of an item of a list, or 0 for a quote. An empty line ends
    a quote and no item.
    """
    for number, width in enumerate(holders):
        if width == 0:
            quote = _QUOTE.match(line)
            if quote is None:
                return line, number
            line = line[quote.end() :]
        elif line[:width].strip():
            return line, number
        else:
            line = line[width:]
    return line, len(holders)


def _opened(line: str, holders: list[int], held: int) -> str:
    """Return *line* inside of each quote and item that it opens.

    It is in the first *held* of *holders*. Make *holders* those of the line. Past
    ``MAX_NESTED`` of them, a mark is text.
    """
    del holders[held:]
    while len(holders) < MAX_NESTED:
        quote = _QUOTE.match(line)
        opens = quote or _ITEM.match(line)
        if opens is None:
            break
        # The text of an item with nothing on its line starts one space on.
        width = opens.end() + (opens.end() == len(line))
        holders.append(0 if quote else width)
        line = line[opens.end() :]
    return line


# A link or a picture, with the words of it and its address.
_LINK = re.compile(
    r"!?\[([^\[\]\n]*)\]\( {0,3}<?([^()\s<>]*)>?(?: {1,3}\"[^\"\n]*\")? {0,3}\)"
)
_ADDRESS = re.compile(r"<(https?://[^<>\s]*)>")
_BACKTICKS = re.compile(r"`+")
# A bar that ends a cell of a table. A backslash before it keeps it in the cell.
_BAR = re.compile(r"(?<!\\)\|")
# What the line below the head of a table holds, with the marks of what holds it.
_RULE = " \t0123456789.)>*+|:-"


def shown(text: str) -> str:
    """Return *text*, the Markdown of a doc, as a front end shows it.

    Keep each heading, list, table, and block of code. Outside of code, write a link
    with its address, a tag as text, and a bracket as a round one. So no words of an
    owner read as a citation or a footnote of ish, load a picture, or hide where a
    link leads.

    Two views can disagree about what is code. So write each block and each span of
    code again, in a form that every view reads alike, and no other backtick or
    fence. Then no text of a doc is code in one view and a mark in another, and no
    block goes on past the doc.
    """
    return "\n\n".join(
        _block(piece) if piece.code else _words("\n".join(piece.lines))
        for piece in _pieces(text)
    )


def _block(piece: _Piece) -> str:
    """Return *piece*, a block of code, behind a fence that no line of it closes."""
    longest = max(map(len, _BACKTICKS.findall("\n".join(piece.lines))), default=0)
    fence = "`" * max(longest + 1, 3)
    return "\n".join([f"{fence}{piece.language}", *piece.lines, fence])


def _words(text: str) -> str:
    """Return *text*, lines with no block of code, with no mark that misleads.

    Keep a span of code that is on one line. In a table, a bar in it ends a cell in
    one view and not in another, so write it with a backslash.
    """
    table = any("-" in line and not line.strip(_RULE) for line in text.split("\n"))
    found: list[str] = []
    at = 0
    for start, end, run in _spans(text):
        code = text[start + run : end - run]
        if "\n" in code:
            continue
        words = _unmarked(text[at:start])
        found += [words, " " if _takes_a_backtick(words) else ""]
        runs = {len(ticks) for ticks in _BACKTICKS.findall(code)}
        mark = "`" * next(n for n in count(1) if n not in runs)
        found.append(f"{mark}{_BAR.sub(r'\|', code) if table else code}{mark}")
        at = end
    return "".join([*found, _unmarked(text[at:])])


def _takes_a_backtick(words: str) -> bool:
    """Return True when a backtick right after *words* opens no code in some view.

    A backslash makes it a letter, and an address goes on to the next space.
    """
    if not words[-1:].strip():
        return False
    return words.endswith("\\") or "://" in words.split()[-1]


def _spans(text: str) -> Iterator[tuple[int, int, int]]:
    """Give the start, the end, and the length of the run of each span of code.

    As CommonMark reads it, a run of backticks opens a span that the next run of
    that length closes, on any line of *text*. A run after a backslash opens none.
    """
    runs = [ticks.span() for ticks in _BACKTICKS.finditer(text)]
    closing: list[int | None] = [None] * len(runs)
    later: dict[int, int] = {}
    for number in range(len(runs) - 1, -1, -1):
        length = runs[number][1] - runs[number][0]
        closing[number] = later.get(length)
        later[length] = number
    number = 0
    while number < len(runs):
        start, end = runs[number]
        closes = closing[number]
        if closes is not None and text[start - 1 : start] != "\\":
            yield start, runs[closes][1], end - start
            number = closes
        number += 1


def _unmarked(text: str) -> str:
    """Return *text*, which holds no code, as ``shown()`` writes it."""
    return unmarked(_ADDRESS.sub(r"\1", _LINK.sub(_with_address, text)))


def _with_address(link: re.Match[str]) -> str:
    """Return the words of *link*, and its address when the words are others."""
    words, address = link.groups()
    if not words or words == address:
        return address
    return f"{words} ({address})"


# Read the doc of a part by its name, from the top of the names. The empty name is
# the whole tree. A slash at the end names a folder, though a source has its name.
# Return ``NO_DOC`` for a part with none.
ReadDoc = Callable[[str], Doc]


class Docs:
    """Read the doc of each part of a tree from the disk, each file once.

    A part takes the first of these files:

    1. The file of the tree at *path*, which a person opened.
    2. The file of a tree above *path*, the nearest first.
    3. The file of a source or a folder that holds the part, the outermost first.
    4. ``.ish/about.md`` of the part itself.

    The place at *path* reads its own ``.ish/about.md`` first. A source on a server
    has no doc of its own, because ``Docs`` reads the disk alone.

    A folder and a source can have one name, such as ``docs``. The name is then that
    of the source, and ``docs/`` is the folder. The file with that name describes the
    source, so the folder has its own file alone.
    """

    def __init__(
        self,
        path: Path,
        files: Files,
        *,
        sources: Sequence[str] = (),
        place: str = "",
        encodings: Sequence[str] = (),
        within: Within | None = None,
    ) -> None:
        """Read for the tree at *path*, whose name is *place*.

        *sources* names each source of *files*. *encodings* are those of a file
        that is not UTF-8. With *within*, the rule of a server over HTTP, read no
        file outside of what the server serves.
        """
        self._path = path
        self._files = files
        self._sources = tuple(sources)
        self.place = place
        self._encodings = tuple(encodings)
        self._within = within
        self._kept: dict[str, Doc] = {}
        # The source of each file, because the name of a path takes time to make.
        self._holders: dict[Path, str] = {}

    def __call__(self, name: str) -> Doc:
        """Return the doc of *name*, or ``NO_DOC``."""
        if name not in self._kept:
            self._kept[name] = self._find(name)
        return self._kept[name]

    def source_of(self, name: str) -> str:
        """Return the source that is *name* or holds it, or "" for none.

        A folder is in the source that holds this tree, or in none.
        """
        if name.endswith("/"):
            name = self.place
        # No name of a source is inside the name of another source.
        return next((s for s in self._sources if f"{name}/".startswith(f"{s}/")), "")

    def holder_of(self, path: Path) -> str:
        """Return the source that holds *path*, or "" for none."""
        if path not in self._holders:
            self._holders[path] = self.source_of(self._files.name_of(path) or "")
        return self._holders[path]

    def names_sources(self, name: str) -> bool:
        """Return True when *name* is a source, or a group of sources."""
        return any(f"{source}/".startswith(f"{name}/") for source in self._sources)

    def shares(self, folder: str) -> bool:
        """Return True when a source in another directory has the name of *folder*."""
        source = self.source_of(folder.rstrip("/"))
        if source in ("", self.source_of(self.place)):
            return False
        spot = self.where(folder)
        return self._files.root_of(source) not in (spot, *spot.parents)

    def where(self, name: str) -> Path:
        """Return the directory of the part *name*, which can be missing."""
        return self._spot(name)[0]

    def _find(self, name: str) -> Doc:
        steps = name.rstrip("/").split("/") if name else []
        if any(step in ("", ".", "..") or "\0" in step for step in steps):
            return NO_DOC
        if not can_name(name):
            return NO_DOC
        for top, file in dict.fromkeys(self._candidates(name)):
            if os.path.isfile(file):
                doc = self._read(top, file)
                if doc:
                    return doc
        return NO_DOC

    def _candidates(self, name: str) -> Iterator[tuple[Path, Path]]:
        """Give each file that can hold the doc of *name*, in order.

        Give it with the top of the tree that holds it. A folder below the top can be
        a link, so the folder of the file does not say what the tree is.
        """
        spot, base = self._spot(name)
        own = (base, spot / FOLDER / DOC)
        if name == self.place:
            yield own
        above = [(home, home) for home in (self._path, *self._path.parents)]
        inside = [(base, p) for p in reversed(spot.parents) if p.is_relative_to(base)]
        # The name of a source that a folder has too.
        taken = name.rstrip("/") if name.endswith("/") and self.shares(name) else None
        for top, home in (*above, *inside):
            parts = home / FOLDER / PARTS
            if home != spot and spot.is_relative_to(home):
                called = spot.relative_to(home).as_posix()
                if called != taken:
                    yield top, _named(parts, called)
            if name and (self.source_of(name) or self.names_sources(name)):
                yield top, _named(parts, name)
        yield own

    def _spot(self, name: str) -> tuple[Path, Path]:
        """Return the directory of *name*, and the top of the tree that holds it."""
        if name == self.place:
            return self._path, self._path
        source = self.source_of(name)
        name = name.rstrip("/")
        root = self._files.root_of(source) if source else None
        if root is not None:
            return root / name[len(source) + 1 :], root
        inside = name.removeprefix(f"{self.place}/") if self.place else name
        return self._path / inside, self._path

    def _read(self, top: Path, file: Path) -> Doc:
        """Return the doc in *file* of the tree at *top*, or ``NO_DOC``.

        A file that a link puts outside of the tree, and one that does not read,
        gives none. The log says why.
        """
        try:
            handle, real = Within([top], Files()).open(file)
            with handle:
                if self._within is not None and not self._within.holds(real):
                    return NO_DOC
                raw = handle.read(MAX_DOC_BYTES + 1)
            cut = len(raw) > MAX_DOC_BYTES
            text = decode(raw, self._encodings, cut=cut)
            if cut:
                # The bound can divide the last line.
                text = text[: text.rfind("\n") + 1] or text
            return doc_from(text, cut=cut)
        except (OSError, UnicodeDecodeError) as exc:
            log.warning("Cannot read what %s says of the tree: %s", file, exc)
            return NO_DOC


def _named(parts: Path, name: str) -> Path:
    """Return the file below *parts* that describes *name*."""
    return parts / f"{name}.md"


@dataclass(frozen=True, slots=True)
class About:
    """What a call says of a tree, or of one part of it.

    Attributes:
        held: What the index counts, with the summary of each doc in place of
            the sentence of its owner.
        doc: The doc to show in full, or ``NO_DOC``.
        of: The name of the part that *doc* describes, empty for the whole tree.
        name: The part that the call named, empty for the whole tree.
        groups: Each group of sources with a doc, with the chunks of its sources.
        note: What a server says that its counts leave out, or None. A tree of this
            machine says it through ``reach()``.
    """

    held: Contents = field(default_factory=Contents)
    doc: Doc = NO_DOC
    of: str = ""
    name: str = ""
    groups: tuple[Part, ...] = ()
    note: str | None = None

    def for_answer(self) -> Contents:
        """Return what an answer about the whole tree says above its front pages.

        When a filter leaves one group, the summary of the group takes the place
        of the summary of the tree. The table says what one part is in its row.
        """
        for group in self.groups:
            if group.under.strip("/") == self.of:
                return replace(self.held, about=group.about or self.held.about)
        return self.held


def describe(held: Contents, read: ReadDoc, *, name: str = "") -> About:
    """Return what a call shows of *held*, with the docs that *read* gives.

    With no filter, or with the *name* of a part, show the doc of that place in
    full, and the summary of each part below it. A filter leaves out the parts
    with no chunk that passes, so the doc of the tree then gives its summary alone.
    When one part passes, show its doc in full. When each part that passes is in
    one group, show the doc of the group.
    """
    top = read(name or held.root.strip("/"))
    # Read no doc of a folder that a table does not name.
    listed = largest(held)
    # A folder of the tree can have the name of a source. One of a part has not.
    end = "" if name and not name.endswith("/") else "/"
    found = replace(
        listed,
        about=summary_of(top.text) or held.about,
        sources=tuple(_told(part, read) for part in held.sources),
        folders=tuple(_told(part, read, end) for part in listed.folders),
    )
    about = About(found, name=name, groups=_groups(found, read))
    if name or not held.narrowed:
        return replace(about, doc=top, of=name)
    of, doc = _chosen(held, read)
    return replace(about, doc=doc, of=of)


class NoSuchPart(ValueError):
    """The call names a part that the tree does not hold. The text names the parts."""


def no_part(name: str, whole: About) -> NoSuchPart:
    """Return the error for *name*, which is no part of *whole*, the tree."""
    parts = [*whole.groups, *whole.held.sources, *whole.held.folders]
    names = [code_of(part.name) for part in parts]
    missing = f"There is no part {code_of(name)} here."
    if not names:
        return NoSuchPart(f"{missing} This tree names no part.")
    more = max(len(names) - MAX_NAMES, 0) + whole.held.more[0]
    rest = f", and {more} more" if more else ""
    shown_names = ", ".join(names[:MAX_NAMES])
    return NoSuchPart(f"{missing} The parts are: {shown_names}{rest}.")


def _told(part: Part, read: ReadDoc, end: str = "") -> Part:
    """Return *part* with the summary of its doc, or as it is with none.

    *end* is the slash that names a folder.
    """
    summary = summary_of(read(f"{part.under.strip('/')}{end}").text)
    return replace(part, about=summary) if summary else part


def _groups(held: Contents, read: ReadDoc) -> tuple[Part, ...]:
    """Return each group of the sources of *held* that has a doc, by its name."""
    chunks: dict[str, int] = {}
    for source in held.sources:
        for above in PurePosixPath(source.under).parents:
            group = above.as_posix()
            if group in ("/", held.root):
                break
            chunks[group] = chunks.get(group, 0) + source.chunks
    return tuple(
        Part(f"{group[1:]}/", chunks[group], summary_of(doc.text), under=group)
        for group in sorted(chunks)
        if (doc := read(group[1:]))
    )


def _chosen(held: Contents, read: ReadDoc) -> tuple[str, Doc]:
    """Return the doc of what holds each part that passes, and the name of it.

    That is the part itself when one passes, or else the innermost group. Without
    a doc there, take the next group outward. The whole tree is no group.
    """
    passing = [part.under for part in (*held.sources, *held.folders) if part.chunks]
    if held.other or not passing:
        return "", NO_DOC
    shared = posixpath.commonpath(passing)
    # One folder that passes is a folder, though a source has its name.
    end = "/" if len(passing) == 1 and not any(p.chunks for p in held.sources) else ""
    while shared not in ("/", held.root):
        doc = read(f"{shared[1:]}{end}")
        if doc:
            return shared[1:], doc
        shared, end = posixpath.dirname(shared), ""
    return "", NO_DOC

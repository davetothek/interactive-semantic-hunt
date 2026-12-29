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
from pathlib import Path, PurePosixPath

from ish.application.files import Files, Within
from ish.application.overview import Contents, Part, code_of, largest
from ish.domain.text import CODE_SPAN, decode, fenced_lines, fences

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
    text = _FRONT.sub("", text)
    lines = text.split("\n")
    for line, code in zip([*lines, ""], [*fenced_lines(text), False], strict=True):
        if words and not code and _BELOW.match(line):
            # The words above are a title.
            words = []
            headings += 1
        elif code or not line.strip() or _HEADING.match(line) or _NO_WORDS.match(line):
            if words:
                break
            headings += not code and _HEADING.match(line) is not None
        else:
            words.append(line)
        if headings > 1:
            return ""
    summary = " ".join(" ".join(words).split())
    if len(summary) <= MAX_SUMMARY_CHARS:
        return summary
    start = summary[: MAX_SUMMARY_CHARS - 3]
    return f"{start.rpartition(' ')[0] or start}..."


_SPAN = re.compile(CODE_SPAN)
# A link or a picture, with the words of it and its address.
_LINK = re.compile(
    r"!?\[([^\[\]\n]*)\]\( {0,3}<?([^()\s<>]*)>?(?: {1,3}\"[^\"\n]*\")? {0,3}\)"
)
_ADDRESS = re.compile(r"<(https?://[^<>\s]*)>")
_TAG = re.compile(r"<(?=[A-Za-z/!?])([^<>]*)(>?)")
_ROUND = str.maketrans("[]", "()")


def shown(text: str) -> str:
    """Return *text*, the Markdown of a doc, as a front end shows it.

    Keep each heading, list, table, and block of code. Close a block of code that
    is open at the end. Outside of code, write a link with its address, a tag as
    text, and a bracket as a round one. So no words of an owner read as a citation
    or a footnote of ish, load a picture, or hide where a link leads.
    """
    found: list[str] = []
    at = 0
    blocks = fences(text)
    for block in blocks:
        found += [_words(text[at : block.start]), text[block.start : block.end]]
        at = block.end
    found.append(_words(text[at:]))
    if blocks and not blocks[-1].closed:
        opening = text[blocks[-1].start :].split("\n", 1)[0]
        margin = opening[: len(opening) - len(opening.lstrip(" "))]
        # A quote ends its own block of code.
        if not opening.startswith(f"{margin}>"):
            found.append(f"\n{margin}{blocks[-1].mark}")
    return "".join(found)


def _words(text: str) -> str:
    """Return *text*, which holds no block of code, with no mark that misleads."""
    found: list[str] = []
    at = 0
    for span in _SPAN.finditer(text):
        found += [_unmarked(text[at : span.start()]), span[0]]
        at = span.end()
    return "".join([*found, _unmarked(text[at:])])


def _unmarked(text: str) -> str:
    """Return *text*, which holds no code, as ``shown()`` writes it."""
    text = _LINK.sub(_with_address, text)
    text = _TAG.sub(
        lambda tag: f"‹{tag[1]}{'›' if tag[2] else ''}", _ADDRESS.sub(r"\1", text)
    )
    return text.translate(_ROUND)


def _with_address(link: re.Match[str]) -> str:
    """Return the words of *link*, and its address when the words are others."""
    words, address = link.groups()
    if not words or words == address:
        return address
    return f"{words} ({address})"


# Read the doc of a part by its name, from the top of the names. The empty name is
# the whole tree. Return ``NO_DOC`` for a part with none.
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
        """Return the source that is *name* or holds it, or "" for none."""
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

    def where(self, name: str) -> Path:
        """Return the directory of the part *name*, which can be missing."""
        return self._spot(name)[0]

    def _find(self, name: str) -> Doc:
        steps = name.split("/") if name else []
        if any(step in ("", ".", "..") or "\0" in step for step in steps):
            return NO_DOC
        for home, file in dict.fromkeys(self._candidates(name)):
            if os.path.isfile(file):
                doc = self._read(home, file)
                if doc:
                    return doc
        return NO_DOC

    def _candidates(self, name: str) -> Iterator[tuple[Path, Path]]:
        """Give each file that can hold the doc of *name*, with its tree, in order."""
        spot, base = self._spot(name)
        own = (spot, spot / FOLDER / DOC)
        if name == self.place:
            yield own
        above = [self._path, *self._path.parents]
        inside = [p for p in reversed(spot.parents) if p.is_relative_to(base)]
        for home in (*above, *inside):
            parts = home / FOLDER / PARTS
            if home != spot and spot.is_relative_to(home):
                yield home, _named(parts, spot.relative_to(home).as_posix())
            if name and (self.source_of(name) or self.names_sources(name)):
                yield home, _named(parts, name)
        yield own

    def _spot(self, name: str) -> tuple[Path, Path]:
        """Return the directory of *name*, and the top of the tree that holds it."""
        if name == self.place:
            return self._path, self._path
        source = self.source_of(name)
        root = self._files.root_of(source) if source else None
        if root is not None:
            return root / name[len(source) + 1 :], root
        inside = name.removeprefix(f"{self.place}/") if self.place else name
        return self._path / inside, self._path

    def _read(self, home: Path, file: Path) -> Doc:
        """Return the doc in *file* of the tree *home*, or ``NO_DOC``.

        A file that a link puts outside of *home*, and one that does not read,
        gives none. The log says why.
        """
        try:
            handle, real = Within([home], Files()).open(file)
            with handle:
                if self._within is not None and not self._within.holds(real):
                    return NO_DOC
                raw = handle.read(MAX_DOC_BYTES + 1)
            cut = len(raw) > MAX_DOC_BYTES
            if cut:
                # A character can go on past the bound, and a line end is whole.
                raw = (
                    raw[: raw.rfind(b"\n") + 1] or raw.decode(errors="ignore").encode()
                )
            return doc_from(decode(raw, self._encodings), cut=cut)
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
    """

    held: Contents = field(default_factory=Contents)
    doc: Doc = NO_DOC
    of: str = ""
    name: str = ""
    groups: tuple[Part, ...] = ()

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
    place = held.root.strip("/")
    top = read(place)
    # Read no doc of a folder that a table does not name.
    listed = largest(held)
    found = replace(
        listed,
        about=summary_of(top.text) or held.about,
        sources=tuple(_told(part, read) for part in held.sources),
        folders=tuple(_told(part, read) for part in listed.folders),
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


def _told(part: Part, read: ReadDoc) -> Part:
    """Return *part* with the summary of its doc, or as it is with none."""
    summary = summary_of(read(part.under.strip("/")).text)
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
    while shared not in ("/", held.root):
        doc = read(shared[1:])
        if doc:
            return shared[1:], doc
        shared = posixpath.dirname(shared)
    return "", NO_DOC

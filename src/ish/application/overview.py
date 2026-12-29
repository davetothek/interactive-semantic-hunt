"""Say what a whole tree holds, for a question about the tree itself.

A search finds passages, so its best chunks describe one part of a tree
and never all of it. The index knows every part: each source with the
sentence of its owner, and each folder with its chunks.

``asks_for_overview()`` finds such a question. ``table()`` writes what
the index counts as the first block of the answer, with no model, so it
is complete and exact. ``front_pages()`` gets the README of each part,
from which a model says what the part is for, and ``told()`` tells the
model what the reader sees already. ``asking.ask()`` joins them to the
answer, for the tree of this machine and for the tree of a server.
"""

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path

from ish.application.answer import AnswerBlock, AnswerPart, AnswerRow
from ish.application.filters import parse_query, parse_under, under_path
from ish.domain.address import words_of
from ish.domain.match import Match

# The folders that the table names. One row more counts the others.
MAX_FOLDERS = 12

# The parts whose front page the model reads, and the requests for them.
# A part with no page at its top takes a second request.
MAX_PARTS = 12
MAX_REQUESTS = 16

# The chunks that one request asks for: those of a page at a known path,
# and those of a whole part, among which a page can be.
AT_ITS_TOP = 20
ANYWHERE = 50

# The chunks of the start of one page, and of all the pages together. The
# title and the first sections of a page say what a part is for.
PAGE_CHUNKS = 3
READ_CHUNKS = 24

# The names of a front page, the best first. Home is the page of a wiki.
PAGE_NAMES = ("README", "Readme", "readme", "index", "Home")
PAGE_ENDINGS = (".md", ".adoc", ".markdown", ".asciidoc")
_STEMS = ("readme", "index", "home")

# A question about the whole tree, in lower case and with no mark at its
# end. Each form is a whole question, so a word after the tree, as in "this
# tree walker", makes it a question about something in the tree. "The tree",
# "the server", and "the index" can each be a thing that the code names.
_TREE = (
    r"(?:this (?:source )?(?:tree|repo|repository|project|code ?base|workspace"
    r"|server|index)|the (?:repo|repository|project|code ?base))"
)
_IS = r"(?:what is|what's|whats)"
_OVERVIEW = r"(?:an? |the )?(?:(?:short|brief|quick) )?(?:overview|summary|description)"
_QUESTION = re.compile(
    r"(?:(?:can|could) you )?(?:please )?(?:"
    rf"what does {_TREE} (?:do|hold|contain|have|cover)"
    rf"|{_IS} (?:in|inside) {_TREE}"
    rf"|{_IS} {_TREE}(?: about| for)?"
    rf"|{_IS} the purpose of {_TREE}"
    rf"|(?:(?:give|show) me )?{_OVERVIEW} of {_TREE}"
    rf"|(?:describe|summari[sz]e|explain) {_TREE}"
    rf"|tell me about {_TREE}"
    rf"|tell me what {_TREE} (?:does|holds|contains|is(?: about| for)?)"
    rf"|tell me what is (?:in|inside) {_TREE}"
    r")(?:,? please)?"
)


def asks_for_overview(question: str) -> bool:
    """Return True when *question* asks what a whole tree is or holds.

    *question* is what a person typed, with no history of a chat above
    it. A filter word in it narrows the answer and is no part of the
    question.
    """
    words, _filters = parse_query(question)
    plain = words.casefold().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    return _QUESTION.fullmatch(plain.rstrip(" ?!.")) is not None


@dataclass(frozen=True, slots=True)
class Part:
    """One part of a tree: a source with a name, or a folder at its top.

    *under* is the path of the part as the filter ``under`` takes it.
    """

    name: str
    chunks: int
    about: str = ""
    labels: tuple[str, ...] = ()
    under: str = ""


@dataclass(frozen=True, slots=True)
class Contents:
    """What the index of a tree holds, as a session counts it.

    Attributes:
        about: The sentence of the owner of the tree.
        sources: Each source with a name, in the order of the owner.
        folders: Each folder at the top of the tree, the largest first.
        other: The chunks of the files in no source and in no folder.
        types: Each type with its chunks, for a tree that names no part.
        root: The path of the tree as ``under`` takes it: empty, or the
            directory of a source for a tree inside the source.
        under: The filter ``under`` of the question.
        narrowed: True when a filter leaves chunks out of each count.
    """

    about: str = ""
    sources: tuple[Part, ...] = ()
    folders: tuple[Part, ...] = ()
    other: int = 0
    types: tuple[tuple[str, int], ...] = ()
    root: str = ""
    under: str = ""
    narrowed: bool = False


def folders_of(
    counts: Mapping[Path, int], top: Path, root: str
) -> tuple[tuple[Part, ...], int]:
    """Return each folder at *top* with its chunks, the largest first, and the rest.

    *counts* gives the chunks of each file, and *root* the path of *top* as
    ``under`` takes it. The rest is the chunks of the files in no folder.
    """
    folders: Counter[str] = Counter()
    other = 0
    for path, count in counts.items():
        steps = path.relative_to(top).parts if path.is_relative_to(top) else ()
        if len(steps) > 1:
            folders[steps[0]] += count
        else:
            other += count
    largest = sorted(folders.items(), key=lambda folder: (-folder[1], folder[0]))
    parts = tuple(Part(f"{n}/", count, under=f"{root}/{n}") for n, count in largest)
    return parts, other


def table(held: Contents) -> AnswerBlock | None:
    """Return *held* as the first block of an answer, or None when it holds nothing.

    Give each source and each folder one row, with what it holds and how
    many chunks. Past ``MAX_FOLDERS`` folders, count the others in the
    last row. A server that names no part shows the types of its chunks.
    """
    rows = _rows(held)
    first = "Part"
    if not rows:
        first = "Type"
        largest = sorted(held.types, key=lambda kind: -kind[1])
        rows = [(words_of(name), "", count) for name, count in largest if count]
    if not rows:
        return None
    described = any(what for _name, what, _count in rows)
    count = "Chunks that match" if held.narrowed else "Chunks"
    about = words_of(held.about)
    return AnswerBlock(
        "table",
        parts=(AnswerPart(about),) if about else (),
        columns=(first, "What it holds", count) if described else (first, count),
        rows=tuple(
            AnswerRow((name, what, f"{n:,}") if described else (name, f"{n:,}"))
            for name, what, n in rows
        ),
        own=True,
    )


def _rows(held: Contents) -> list[tuple[str, str, int]]:
    """Return the name of each part, what it holds, and its chunks."""
    shown = held.folders
    # A row for one more folder takes the place that the folder itself needs.
    if len(shown) > MAX_FOLDERS + 1:
        shown = shown[:MAX_FOLDERS]
    rest = held.folders[len(shown) :]
    rows = [(_code(p.name), _what(p), p.chunks) for p in (*held.sources, *shown)]
    if held.other:
        rows.append(("other files", "", held.other))
    if rest:
        rows.append((f"{len(rest)} more folders", "", sum(p.chunks for p in rest)))
    return rows


def _code(name: str) -> str:
    """Return *name* as code, so no character of it marks up the text around it."""
    shown = words_of(name).replace("`", "'")
    return f"`{shown}`"


def _what(part: Part) -> str:
    """Return what *part* holds: the sentence of its owner, or else its labels."""
    if part.about or not part.labels:
        return words_of(part.about)
    return words_of(f"Labels: {', '.join(part.labels)}")


def told(block: AnswerBlock) -> str:
    """Return what a model reads of *block*, the table that the reader sees.

    The model reads it beside the question. The table is no source, so a
    claim of the model still needs a source of its own.
    """
    held = [part.text for part in block.parts]
    held.append(" | ".join(block.columns))
    held += [" | ".join(cell or "-" for cell in row.cells) for row in block.rows]
    listed = "\n".join(f"- {line}" for line in held)
    return (
        "The question is about the whole tree, and this is all that it holds. "
        f"ish counted it:\n\n{listed}\n\n"
        "The reader already sees this list above your answer. Do not repeat it, "
        "and do not cite it, because it is no source. Do not say that it is not "
        "clear which tree the question means. Say in one or two short sentences "
        "what each part is for, only from the sources, and cite them. Leave out "
        "a part that no source describes, and do not say that you left it out."
    )


def front_pages(
    held: Contents, search: Callable[[str, int], Sequence[Match]]
) -> list[Match]:
    """Return the start of the front page of each part of *held*, in turn.

    *search* returns the best chunks at or under a value of ``under``, at
    most the count given. Ask it for each part by itself, so a part whose
    page ranks low is read too. Give the first piece of each page before
    the second of any, so a bound on what a model reads leaves out no
    part. Send at most ``MAX_REQUESTS`` requests.

    Look at the top of each part first. A source with no page there can
    keep one in a folder, so ask once more for the shallowest one.
    """
    places = _places(held)
    pages = [
        _start(search(",".join(_names(place)), AT_ITS_TOP)) for place, _deep in places
    ]
    left = MAX_REQUESTS - len(places)
    for index, (place, deep) in enumerate(places):
        if deep and left and not pages[index]:
            left -= 1
            pages[index] = _start(search(place, ANYWHERE))
    turns = zip_longest(*pages)
    return [match for turn in turns for match in turn if match][:READ_CHUNKS]


def _places(held: Contents) -> list[tuple[str, bool]]:
    """Return where a front page can be, and whether to look below its top.

    A filter ``under`` of the person names the places, because a page
    outside of it is no part of the answer.
    """
    asked = parse_under(held.under)
    if asked and "" not in asked:
        found = [(f"/{directory}", True) for directory in asked]
    else:
        found = [(part.under, True) for part in held.sources]
        found += [(part.under, False) for part in held.folders]
        if held.other or not found:
            found.insert(0, (held.root, False))
    # A name with a comma, for one, is no value of the filter.
    taken = [(place, deep) for place, deep in found if under_path(place) == place]
    return taken[:MAX_PARTS]


def _names(place: str) -> list[str]:
    """Return the path of each front page that *place* can hold at its top."""
    return [f"{place}/{name}{end}" for name in PAGE_NAMES for end in PAGE_ENDINGS]


def _start(found: Sequence[Match]) -> list[Match]:
    """Return the first chunks of the best front page among *found*.

    The best is the shallowest, and a README before an index.
    """
    pages = [match for match in found if match.chunk.path.stem.casefold() in _STEMS]
    if not pages:
        return []

    def place(match: Match) -> tuple[int, int, str]:
        path = match.chunk.path
        return len(path.parts), _STEMS.index(path.stem.casefold()), path.as_posix()

    best = min(pages, key=place).chunk.path
    page = [match for match in pages if match.chunk.path == best]
    return sorted(page, key=lambda match: match.chunk.start_line)[:PAGE_CHUNKS]

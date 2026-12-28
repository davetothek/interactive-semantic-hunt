"""The results of a search, as every front end that lists them lays them out.

The picker of the terminal, the chat of the terminal, and the window of
``ish gui`` show the same results. Each draws its own rows, and all take
from here how results group by file, which tag or label a kind gets,
where a chunk starts, which lines of a chunk hold a word of the query,
which lines of a preview carry the mark of a result, and whether a long line
of a source wraps.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ish.application.categories import DOC
from ish.application.filters import FILTER_KEYS, parse_query
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.text import split_lines
from ish.domain.words import marks_in, nfc, words_in

if TYPE_CHECKING:
    from ish.interfaces.python.session import Session
    from ish.settings import Settings

# The short tag of each kind in the `text` style. Another kind shows
# its first three letters.
TEXT_TAGS = {
    "function": "fn",
    "async_function": "fn",
    "method": "mth",
    "async_method": "mth",
    "class": "cls",
    "struct": "cls",
    "union": "cls",
    "interface": "cls",
    "enum": "enm",
    "module": "mod",
    "namespace": "mod",
    "package": "mod",
    "section": "sec",
    "page": "sec",
    "paragraph": "sec",
    "table": "tbl",
    "sheet": "tbl",
    "slide": "sld",
    "document": "doc",
    "file": "doc",
    "program": "prg",
    "property": "prp",
    "declaration": "dcl",
}

# The letters of a tag of the `text` style, for a kind that has no tag.
TAG_LETTERS = 3

# The codicons of Nerd Fonts for the `nerd` style: the symbol icons that
# VS Code and lspkind show. Each sits at its codicon code point. A
# section and a document take the book, as the outline of VS Code shows
# a Markdown heading.
_METHOD = ""  # symbol-method
_CLASS = ""  # symbol-class
_STRUCT = ""  # symbol-structure
_INTERFACE = ""  # symbol-interface
_ENUM = ""  # symbol-enum
_NAMESPACE = ""  # symbol-namespace
_BOOK = ""  # book
_ARRAY = ""  # symbol-array
_FILE = ""  # symbol-file
_PROPERTY = ""  # symbol-property
MISC_ICON = ""  # symbol-misc

NERD_ICONS = {
    "function": _METHOD,
    "async_function": _METHOD,
    "method": _METHOD,
    "async_method": _METHOD,
    "class": _CLASS,
    "struct": _STRUCT,
    "union": _STRUCT,
    "interface": _INTERFACE,
    "enum": _ENUM,
    "module": _NAMESPACE,
    "namespace": _NAMESPACE,
    "package": _NAMESPACE,
    "program": _NAMESPACE,
    "property": _PROPERTY,
    "section": _BOOK,
    "page": _BOOK,
    "paragraph": _BOOK,
    "table": _ARRAY,
    "sheet": _ARRAY,
    "slide": _FILE,
    "document": _BOOK,
    "file": _FILE,
}

# The word a label names a kind with, where the name of the kind is not
# the word: an async function is a function to a reader.
KIND_WORDS = {"async_function": "function", "async_method": "method"}

# The words of a query that hold no meaning of their own. A line that
# holds one of them is no hit, because nearly every line holds one. A
# short word that names a thing, such as ``id`` or ``db``, stays.
_FILLER = frozenset(
    "a an as at be by do if in is it me my no of on or so to up we "
    "the and for with that this from into are was how what which where "
    "does not its has have can".split()
)

# The fewest letters of a word that marks a hit.
HIT_LETTERS = 2

# The most cells of text in a row of a document that wraps. A person loses the
# place in a wider row.
WRAP_COLUMNS = 100

# Where a word starts: after a character that is no letter and no digit.
# An underscore starts a word too, so ``rank`` marks ``fuse_rankings``.
_WORD_START = r"(?<![^\W_])"


def kind_overrides(entries: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """Return the tag of each kind that *entries* set, and each entry that is wrong.

    An entry is ``kind=tag``. An entry with no ``=``, no kind, or no tag
    is wrong.
    """
    tags: dict[str, str] = {}
    wrong: list[str] = []
    for entry in entries:
        kind, equals, tag = entry.partition("=")
        if not equals or not kind.strip() or not tag.strip():
            wrong.append(entry)
            continue
        tags[kind.strip()] = tag.strip()
    return tags, wrong


def tag_of(kind: str, style: str, overrides: Mapping[str, str]) -> str:
    """Return the tag of *kind* in *style*: a short word, an icon, or nothing.

    An override wins in every style but `none`, which gives no tag.
    """
    if style == "none":
        return ""
    if kind in overrides:
        return overrides[kind]
    if style == "nerd":
        return NERD_ICONS.get(kind, MISC_ICON)
    return TEXT_TAGS.get(kind, kind[:TAG_LETTERS])


def kind_label(kind: str) -> str:
    """Return the word a label names *kind* with, such as ``function``."""
    return KIND_WORDS.get(kind, kind.replace("_", " "))


def first_line(chunk: Chunk) -> str:
    """Return where *chunk* starts, as it follows the path: ``:69``."""
    if chunk.place is not None:
        return chunk.location.render()
    return f":{chunk.start_line}"


def lines_of(chunk: Chunk) -> str:
    """Return the lines of *chunk* without the path: ``69-84``."""
    if chunk.place is not None:
        return chunk.location.render()
    return f"{chunk.start_line}-{chunk.end_line}"


@dataclass(frozen=True, slots=True)
class Group:
    """The results of one file: its path, and the index of each result in rank order."""

    path: Path
    members: tuple[int, ...]


def group_by_file(results: Sequence[Match]) -> list[Group]:
    """Return the results grouped by file, each file where its best result ranks.

    A file shows once, at the rank of its first result, with each of its
    results below it in rank order.
    """
    files: dict[Path, list[int]] = {}
    for index, (chunk, _score) in enumerate(results):
        files.setdefault(chunk.path, []).append(index)
    return [Group(path, tuple(members)) for path, members in files.items()]


def query_words(query: str) -> list[str]:
    """Return the words of *query* that mark a hit, in lower case and form NFC.

    Leave out the filter words, a word of fewer than ``HIT_LETTERS``
    letters, and a filler word such as ``the``.
    """
    text, _filters = parse_query(query)
    words = (word.lower() for word in words_in(text, underscores=True))
    return list(
        dict.fromkeys(w for w in words if len(w) >= HIT_LETTERS and w not in _FILLER)
    )


def hit_lines(text: str, query: str) -> list[int]:
    """Return the number of each line of *text* that holds a word of *query*.

    The first line is 1. A word matches at the start of a word, so
    ``rank`` marks ``rankings`` and ``fuse_rankings``, and not ``frank``.
    Case does not count. Lines end at ``\n`` alone, as the preview
    counts them.
    """
    words = query_words(query)
    if not words:
        return []
    folded = nfc(text).casefold()
    # A word goes on after a combining mark, which ``re`` counts as no letter.
    marks = marks_in(folded)
    start = _WORD_START + (f"(?<![{marks}])" if marks else "")
    hit = re.compile(
        start + "(?:" + "|".join(re.escape(w.casefold()) for w in words) + ")"
    )
    return [
        number for number, line in enumerate(folded.split("\n"), 1) if hit.search(line)
    ]


def asks_about(query: str) -> bool:
    """Return True when *query* holds a word to ask about.

    A query of filters alone, such as ``type:code``, or with a filter key
    still to finish, such as ``type:``, has no word. Neither has an empty
    query.
    """
    text, _filters = parse_query(query)
    return any(
        not (word.endswith(":") and word[:-1] in FILTER_KEYS) for word in text.split()
    )


def whole_marks(
    text: str, first: int, query: str = ""
) -> tuple[list[int], frozenset[int]]:
    """Return the marks of a *text* that is the whole result, from line *first*.

    A slide, a page, the text of a source of an answer, and the text of a
    result that a view shows apart from its file are the whole result.
    Each of their lines is a line of the result.
    """
    return marks_of(text, first, range(first, first + len(split_lines(text))), query)


def marks_of(
    text: str, first: int, marked: Sequence[int], query: str = ""
) -> tuple[list[int], frozenset[int]]:
    """Return the lines of a preview that carry a mark, and the lines of a hit.

    *text* starts at line number *first*. *marked* holds the numbers of
    the lines of the result. The two marks have one meaning each. A bold
    number is a line of the result. A number in the accent color is a line
    of the result that holds a word of *query*. A query with no word, or
    with no word on any line of the result, gives no hit. A text that
    shows no result, such as a message, has no marked line and no mark.
    """
    hits = {first - 1 + number for number in hit_lines(text, query)}
    return list(marked), frozenset(hits.intersection(marked))


class LongLines:
    """Decide whether a long line of a source wraps in a front end.

    A line of a document is a paragraph, which a person reads whole. A line of
    code keeps its shape, because the shape says something. The type decides,
    or the language: a document in a directory of tests has the type of a test,
    and a source of a kept chat of a server has no type.
    """

    def __init__(self) -> None:
        self._documents: tuple[Settings, frozenset[str]] | None = None

    def wrap(self, session: "Session", chunk: Chunk) -> bool:
        """Return True when a long line of *chunk*, a source of *session*, wraps."""
        if session.kind_of(chunk) == DOC:
            return True
        return chunk.language in self._languages(session.settings)

    def _languages(self, settings: "Settings") -> frozenset[str]:
        """Return the languages of documents under *settings*.

        Keep them while the settings stay, because each question loads the
        parsers of the user again.
        """
        # Each front end imports this module, and most of what it holds needs no
        # adapter. So load the adapters when a source needs the answer.
        from ish import bootstrap

        if self._documents is None or self._documents[0] is not settings:
            self._documents = settings, bootstrap.document_languages(settings)
        return self._documents[1]

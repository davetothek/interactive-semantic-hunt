"""Chunk source protocol definition.

Satisfied by adapters that get ranked chunks from an index this machine
does not hold. A session that answers from such a source reads the text
of each chunk from the source as well, because it has no file of the tree.

The source searches, and nothing more. It runs no language model, so the
machine that asks decides which model reads the text.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ish.domain.address import credit_text, web_address
from ish.domain.chunk import Chunk
from ish.domain.definition import Definition

# The tools of a source that read and change nothing. A call that
# changes the source, such as a refresh, does not travel.
READ_TOOLS = (
    "list_chunks",
    "list",
    "index_status",
    "complete_filter",
    "about",
    "read_file",
    "grep",
)

# The longest query that a source takes, in characters. A person pastes a
# log into a question, so it holds one of a few hundred lines. The source
# serves every user from one index, and the time of the lexical half of a
# search grows with the length of the query.
MAX_QUERY_CHARS = 32_000

# The longest filter ``under`` that a source takes, in characters. The
# source compares the path of each file with each directory of the filter.
MAX_UNDER_CHARS = 4_000

# The most chunks that one request for texts gives. Each chunk travels
# with its text, up to the cap a parser sets, so the bound keeps one reply
# to a few megabytes.
MAX_SOURCES = 200

# What a message says after the name of a source whose reply is valid JSON
# in the wrong shape.
NOT_UNDERSTOOD = "sent a reply that ish does not understand."


class ChunkSourceError(Exception):
    """Report a source that cannot be reached, refuses a call, or answers badly."""


class SourceTooOld(ChunkSourceError):
    """Report a source of a release that lacks a tool, or an argument of a call.

    A session that can get the same in an older way catches it.
    """


def credit_in(sent: Mapping[str, Any]) -> str:
    """Return the ``credit`` that a server *sent*, cleaned, or "" for none.

    A server wrote the text, so clean it as ``Files.credit_of()`` cleans the
    credit of a source here.
    """
    credit = sent.get("credit")
    return credit_text(credit) if isinstance(credit, str) else ""


def page_in(sent: Mapping[str, Any]) -> str:
    """Return the ``page`` that a server *sent*, or "" for none.

    It is the web page that is the original of a file. A front end opens it in
    a browser, so keep only what ``web_address()`` lets through.
    """
    page = sent.get("page")
    return web_address(page) if isinstance(page, str) else ""


@dataclass(frozen=True, slots=True)
class ChunkText:
    """Hold one ranked chunk and the text it covers.

    The text is empty when the chunk cannot be read, so the rank of
    every other chunk stays as the search gave it.
    """

    chunk: Chunk
    score: float
    text: str


@dataclass(frozen=True, slots=True)
class Sources:
    """Hold the ranked chunks with their text, and the terms they use.

    *note* says what the chunks leave out, such as the tree of a source with no
    index, and how old the index is. A source that sends no such text gives None.
    *complete* says that the chunks leave nothing out, so the note is about the age
    alone. *excerpts* holds the lines around each name of the query, from files that
    a search can miss. Its chunks have no score, and the name as the symbol. *also*
    names the words of a wordbook that the source looked for too.
    """

    chunks: tuple[ChunkText, ...]
    terms: tuple[Definition, ...]
    note: str | None = None
    complete: bool = False
    excerpts: tuple[ChunkText, ...] = ()
    also: str | None = None


@dataclass(frozen=True, slots=True)
class Found:
    """Hold what a search of a source answers: its text, and the same as data.

    *text* is the lines as the source writes them, empty when nothing
    matches. *results* holds the text of each result, and *entries* the
    place, the name, and the score of each one, in the same order.
    *note* is the text of a partial answer. A source that sends only its
    text gives None for each of the three.

    *nothing* says why nothing matches, as ``text``, and what helps, as
    ``step``. *typing* says that the last word of the query is a filter word
    half typed. Both are for the person who types, and no part of what the
    search found, so they do not make two answers different.
    """

    text: str
    results: tuple[str, ...] | None = None
    entries: tuple[Mapping[str, Any], ...] | None = None
    note: str | None = None
    nothing: Mapping[str, str] | None = field(default=None, compare=False)
    typing: bool = field(default=False, compare=False)


@runtime_checkable
class ChunkSource(Protocol):
    """Contract for searching an index that another machine holds."""

    @property
    def host(self) -> str:
        """Name of the machine that answers, for a line that says who did."""
        ...

    @property
    def version(self) -> str:
        """Version the source reports. Empty before the first call."""
        ...

    def search(
        self,
        query: str,
        limit: int,
        shape: str,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        wordbook: Sequence[str] = (),
    ) -> Found:
        """Return the ranked results of *query* as lines in *shape*, and as data.

        The source writes each line, because it knows the tree. Give an
        empty text when nothing matches. *wordbook* gives groups of words
        that mean the same. A source of an older release does not take them.
        """
        ...

    def sources(
        self,
        query: str,
        limit: int,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        excerpts: int = 0,
        wordbook: Sequence[str] = (),
    ) -> Sources:
        """Return the ranked chunks of *query* with the text of each.

        Return also the meaning of each acronym the texts use that the
        tree spells out, with the chunk that writes it. Return at most
        *excerpts* excerpts that hold a name of *query*. A source of an
        older release gives none. *wordbook* is that of ``search()``.
        """
        ...

    def read(self, tool: str, arguments: Mapping[str, Any]) -> str:
        """Return the text that the read-only *tool* answers with.

        *tool* is one of ``READ_TOOLS``. Raise ``ChunkSourceError`` for
        another.
        """
        ...

    def link(self, chunk: Chunk) -> str:
        """Return the URL the source gave for *chunk*."""
        ...

    def credit_of(self, path: Path) -> str:
        """Return the credit the source gave for the texts of *path*, or ""."""
        ...

    def page_of(self, chunk: Chunk) -> str:
        """Return the web page the source gave as the original of *chunk*, or ""."""
        ...

    def kind_of(self, chunk: Chunk) -> str:
        """Return the type the source gave for *chunk*: code, doc, test, config."""
        ...

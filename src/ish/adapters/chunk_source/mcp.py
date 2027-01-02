"""Read the chunks of an ish MCP server over HTTP.

The server searches its own tree. ``search_code`` gives the result lines
as the server writes them, and ``sources`` gives the ranked chunks with
their text and the acronyms the tree spells out. The server runs no
language model for either call.

A chunk from a server holds the path as the server writes it, from the
directory the server searches. No file of this machine is read through
it: the text, the link, and the type of each chunk come from the server.
"""

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ish.adapters.chunk_source._client import TIMEOUT_SECONDS, RemoteClient
from ish.application.ports.chunk_source import (
    READ_TOOLS,
    ChunkSourceError,
    ChunkText,
    Found,
    Sources,
    SourceTooOld,
    credit_in,
    page_in,
)
from ish.domain.chunk import Chunk
from ish.domain.definition import Definition
from ish.domain.labels import EXCEPT, label_groups, leaves_out
from ish.domain.location import location_from_dict

# How `search_code` starts its answer when nothing matches.
NO_RESULTS = "No results for"

# The links of a server that a client may follow. A server gives a link
# that it chose, so a client keeps a web address and drops any other
# scheme, such as one that a program of this machine opens in its own way.
WEB_LINKS = ("http://", "https://")

# What a server answers when it has no tool of the name asked for.
UNKNOWN_TOOL = "Unknown tool:"

log = logging.getLogger(__name__)

# The tools that a server of an older release lacks, each with the
# argument that it needs. A call checks the tool list of the server
# first, so its refusal names the release of the server.
NEWER_TOOLS = {"read_file": "file", "grep": "text"}

# The arguments that a tool of an older release ignores, by the tool. A call
# checks the tool list of the server for each one that it gives.
NEWER_ARGUMENTS = {"about": ("lang", "under", "type", "query")}

# The parts of ``nothing`` of ``search_code``: why it is empty, and what helps.
NOTHING = ("text", "step")

# The fields of a result in the ``entries`` of ``search_code``, each with
# the type a client reads.
ENTRY_FIELDS: dict[str, type | tuple[type, ...]] = {
    "path": str,
    "type": str,
    "location": dict,
    "kind": str,
    "symbol": str,
    "url": str,
    "score": (int, float),
    "summary": str,
}


class McpChunkSource:
    """Search one MCP server, and read the chunks it finds."""

    def __init__(
        self,
        url: str,
        token: str,
        token_variable: str,
        timeout: float = TIMEOUT_SECONDS,
        *,
        login: bool = False,
        sign_in: str = "ish remote login",
    ) -> None:
        """Read from the server at *url*, behind *token*.

        *token_variable* is the environment variable a token comes from,
        which an error about the token names. With *login*, the token is
        the login token of ``ish remote login``. *sign_in* is the command
        that signs in to this server. Raise ``ChunkSourceError``
        for a URL that is not http or https, and for an empty token.
        """
        self._client = RemoteClient(
            url, token, token_variable, timeout, login=login, sign_in=sign_in
        )
        self.host = self._client.host
        self._links: dict[Chunk, str] = {}
        self._types: dict[Chunk, str] = {}
        self._credits: dict[Path, str] = {}
        # The web page of each place, a path with its first and last line. And
        # the one that came last for each path.
        self._pages: dict[tuple[Path, int, int], str] = {}
        self._file_pages: dict[Path, str] = {}
        # Whether a person knows that the server reads no wordbook.
        self._said_old = False

    @property
    def version(self) -> str:
        """Return the version the server reported when the session opened."""
        return self._client.server_version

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
        """Return the lines ``search_code`` answers with, and its ``_meta``.

        A server of an older release sends no ``_meta``, or less of it.
        """
        arguments = {"query": query, "limit": limit, "format": shape}
        arguments |= _narrowing(lang, under, type, label)
        arguments |= self._taken("search_code", wordbook)
        text, meta = self._client.answer(
            "search_code", self._checked("search_code", arguments)
        )
        typing = meta.get("typing") is True
        if text.startswith(f"{NO_RESULTS} {query.strip()!r} under "):
            return Found("", nothing=_nothing(meta.get("nothing")), typing=typing)
        results = meta.get("results")
        if not isinstance(results, list) or not all(
            isinstance(result, str) for result in results
        ):
            return Found(text)
        note = meta.get("note")
        return Found(
            text,
            tuple(results),
            _entries(meta.get("entries"), len(results)),
            note if isinstance(note, str) and note else None,
            typing=typing,
        )

    def read(self, tool: str, arguments: Mapping[str, Any]) -> str:
        """Return the text that the read-only *tool* of the server answers with."""
        if tool not in READ_TOOLS:
            raise ChunkSourceError(f"{tool!r} is not a tool that reads the server.")
        try:
            return self._call(tool, dict(arguments))
        except ChunkSourceError as exc:
            if str(exc).startswith(UNKNOWN_TOOL):
                raise ChunkSourceError(
                    f"{self.host} has no {tool} tool. Update ish on the server."
                ) from exc
            raise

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
        """Return what the ``sources`` tool answers with, as chunks and terms.

        A server of an older release ignores *excerpts*, and sends none.

        Raise ``ChunkSourceError`` for a server that has no such tool, and
        for an answer this client cannot read.
        """
        arguments = {"query": query, "limit": limit}
        if excerpts:
            arguments["excerpts"] = excerpts
        arguments |= self._taken("sources", wordbook)
        try:
            text = self._call(
                "sources", arguments | _narrowing(lang, under, type, label)
            )
        except ChunkSourceError as exc:
            if str(exc).startswith(UNKNOWN_TOOL):
                raise ChunkSourceError(
                    f"{self.host} has no sources tool. Update ish on the server."
                ) from exc
            raise
        try:
            reply = json.loads(text)
            chunks, parts = (
                tuple(
                    ChunkText(
                        self._chunk(entry), float(entry["score"]), str(entry["text"])
                    )
                    for entry in entries
                )
                for entries in (reply["sources"], reply.get("excerpts") or ())
            )
            terms = tuple(
                Definition(
                    str(term["term"]), str(term["meaning"]), self._chunk(term["source"])
                )
                for term in reply["terms"]
            )
            # A server of an older release sends no note.
            note = reply.get("note")
            note = None if note is None else str(note)
            complete = reply.get("complete") is True
            also = reply.get("also")
        except (
            # An entry that is no object, and a line number of Infinity.
            AttributeError,
            OverflowError,
            ValueError,
            KeyError,
            TypeError,
            RecursionError,
        ) as exc:
            raise ChunkSourceError(
                f"{self.host} answered the sources tool in a shape this ish "
                "cannot read. Install the same ish release on both machines."
            ) from exc
        also = also if isinstance(also, str) and also else None
        return Sources(chunks, terms, note, complete, parts[:excerpts], also)

    def _taken(self, tool: str, wordbook: Sequence[str]) -> dict[str, Any]:
        """Return *wordbook* as the argument of *tool*, or nothing.

        A server of an older release does not read it. The search still finds what it
        found before, so say so once and go on.
        """
        if not wordbook:
            return {}
        try:
            self._client.require(tool, "wordbook")
        except SourceTooOld as exc:
            if not self._said_old:
                self._said_old = True
                log.warning("The server does not read your wordbook: %s", exc)
            return {}
        return {"wordbook": list(wordbook)}

    def _call(self, tool: str, arguments: Mapping[str, Any]) -> str:
        """Return the text of *tool* for the ``_checked()`` *arguments*."""
        return self._client.call(tool, self._checked(tool, arguments))

    def _checked(self, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Return *arguments* as they travel, with no label word that names no label.

        Raise ``SourceTooOld`` when the server does not read them. A server
        ignores an argument it does not know, and a server of an older release
        lacks a newer tool. Check a label, each argument of
        ``NEWER_ARGUMENTS``, and each tool of ``NEWER_TOOLS``, against the tools
        that the server lists. A server of an older release also takes the
        ``-`` before a label for a part of its name, and finds nothing.
        """
        sent = dict(arguments)
        given = sent.pop("label", None) or ()
        # A call of an agent can hold an item of another type. The server judges it.
        named = label_groups(item for item in given if isinstance(item, str))
        label = [*named, *(item for item in given if not isinstance(item, str))]
        if label:
            sent["label"] = label
        for argument in ("label", *NEWER_ARGUMENTS.get(tool, ())):
            if sent.get(argument):
                self._client.require(tool, argument)
        if leaves_out(named):
            self._client.require(tool, "label", sign=EXCEPT)
        if tool in NEWER_TOOLS:
            self._client.require(tool, NEWER_TOOLS[tool])
        return sent

    def link(self, chunk: Chunk) -> str:
        """Return the web address the server gave for *chunk*, or an empty text.

        A link of any other scheme is dropped when the chunk is read.
        """
        return self._links.get(chunk, "")

    def credit_of(self, path: Path) -> str:
        """Return the credit the server gave for *path*, or an empty text.

        A server of an older release gives none.
        """
        return self._credits.get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        """Return the web page the server gave as the original of *chunk*, or "".

        The address can name the lines, so take the one of the same path and
        lines first. A client that names a place knows no symbol of it. A place
        that no reply held, as in a kept chat, gets another address of its file.
        A server of an older release gives none.
        """
        page = self._pages.get(_place_of(chunk), "")
        return page or self._file_pages.get(chunk.path, "")

    def kind_of(self, chunk: Chunk) -> str:
        """Return the type the server gave for *chunk*, or an empty text."""
        return self._types.get(chunk, "")

    def _chunk(self, entry: Mapping[str, Any]) -> Chunk:
        """Return the chunk *entry* describes, and keep what the entry says of it.

        Keep its link, its type, its credit, and its web page. The text stays
        empty. A chunk is the place of a text, and the text travels beside it.
        Keep a place that is not lines, such as a slide. Its lines then come
        from the lines of the entry.
        """
        location = entry["location"]
        symbol = entry["symbol"]
        place = None
        if location.get("kind", "lines") != "lines":
            place = location_from_dict(location)
            start, end = entry["lines"]
            location = {"start": start, "end": end}
        chunk = Chunk(
            path=Path(str(entry["path"])),
            text="",
            kind=str(entry["kind"]),
            language=str(entry["language"]),
            symbol=None if symbol is None else str(symbol),
            start_line=int(location["start"]),
            end_line=int(location["end"]),
            place=place,
        )
        link = str(entry["url"])
        self._links[chunk] = link if link.lower().startswith(WEB_LINKS) else ""
        self._types[chunk] = str(entry["type"])
        self._credits[chunk.path] = credit_in(entry)
        page = page_in(entry)
        self._pages[_place_of(chunk)] = self._file_pages[chunk.path] = page
        return chunk


def _place_of(chunk: Chunk) -> tuple[Path, int, int]:
    """Return the path of *chunk* with its first and last line."""
    return chunk.path, chunk.start_line, chunk.end_line


def _nothing(sent: Any) -> Mapping[str, str] | None:
    """Return why a search found nothing, as a server *sent* it, or None.

    Keep the two texts that a front end shows. A reason with no text is none.
    """
    if not isinstance(sent, dict):
        return None
    text, step = (
        part if isinstance(part, str) else "" for part in map(sent.get, NOTHING)
    )
    return {"text": text, "step": step} if text else None


def _entries(sent: Any, count: int) -> tuple[Mapping[str, Any], ...] | None:
    """Return the entries of a search that a server *sent*, or None.

    A client reads an entry beside the result line at the same place, so
    take them only when there are *count* of them and each one has the
    fields of a result. Keep those fields alone. A client opens the file
    that a field such as ``copy`` names, and a server names no file of
    this machine. Keep a link as ``_chunk()`` does.
    """
    if not isinstance(sent, list) or len(sent) != count:
        return None
    entries = []
    for entry in sent:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(field), kind) for field, kind in ENTRY_FIELDS.items()
        ):
            return None
        kept = {field: entry[field] for field in ENTRY_FIELDS}
        kept["name"] = entry["name"] if isinstance(entry.get("name"), str) else None
        if not entry["url"].lower().startswith(WEB_LINKS):
            kept["url"] = ""
        credit = credit_in(entry)
        if credit:
            kept["credit"] = credit
        page = page_in(entry)
        if page:
            kept["page"] = page
        lines = entry.get("lines")
        if isinstance(lines, list) and [type(n) for n in lines] == [int, int]:
            kept["lines"] = lines
        entries.append(kept)
    return tuple(entries)


def _narrowing(
    lang: Sequence[str], under: str, type: Sequence[str], label: Sequence[str]
) -> dict[str, Any]:
    """Return the filters that are set, as tool arguments."""
    filters: dict[str, Any] = {}
    if lang:
        filters["lang"] = list(lang)
    if under:
        filters["under"] = under
    if type:
        filters["type"] = list(type)
    if label:
        filters["label"] = list(label)
    return filters

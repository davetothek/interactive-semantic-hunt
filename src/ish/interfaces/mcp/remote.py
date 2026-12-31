"""Serve the tools that read a server, on stdio, for the tree of a server.

``ish remote mcp`` starts this. ``search_code`` and ``ask`` behave as
``ish remote search`` and ``ish remote ask`` do: the server searches its
own tree and returns chunks, and the language model of this machine
writes the answer. ``chat`` is turns of ``ish remote chat``, with the
history in this process. ``list_chunks``, ``list``, ``index_status``, and
``complete_filter`` pass the call to the server. ``open_source`` writes a
private copy of the file of one result, which an editor opens. An agent
or an editor gets the tools of a server with the model login of the user.
A server on stdio with ``remote`` set imports this module on the first
call that reads the server.

A path of this machine names nothing on the server. A tool that answers from
the tree of the server ignores it, and its reply says so. A tool that names one
file or changes a kept chat refuses it.
"""

import json
from collections.abc import Callable, Mapping
from functools import wraps
from pathlib import Path
from typing import Any

from ish.application.ports.chunk_source import ChunkSourceError
from ish.domain.chunk import Chunk
from ish.interfaces.mcp.chats import Chats
from ish.interfaces.mcp.server import (
    NO_PATH,
    NO_RESULTS,
    about_of,
    about_tool,
    answer_data,
    ask_tool,
    chat_narrowing,
    chat_result,
    chat_tool,
    chats_tool,
    complete_tool,
    credited,
    found_reply,
    grep_tool,
    list_tool,
    listing_tool,
    narrowing_of,
    noted,
    open_tool,
    required,
    search_tool,
    status_tool,
    turns_of,
)
from ish.interfaces.protocol import Reply, Tool
from ish.interfaces.python.api import LISTINGS
from ish.interfaces.python.remote import RemoteIsh
from ish.interfaces.python.session import joined
from ish.interfaces.results import query_words
from ish.settings import Settings

# What a reply says of a path that the call gave. The text names no path and says
# nothing of whether it exists, because nothing looks it up. No part of it has the
# form of a result or of a field of ``index_status``, which a client reads by line.
PATH_IGNORED = "ish ignored the path. This reply covers the whole tree of the server."
UNDER_NARROWS = (
    "ish ignored the path. This reply covers the whole tree of the server, or the "
    "part that 'under' names."
)


type _Answer[T] = Callable[[T, Mapping[str, Any]], str]


def _ignoring_path[T](note: str) -> Callable[[_Answer[T]], _Answer[T]]:
    """Return a decorator for a tool that answers a call as if it had no path.

    The tool gets no path, so none reaches the server. The reply to a call that
    gave one carries *note*.
    """

    def ignoring(tool: _Answer[T]) -> _Answer[T]:
        @wraps(tool)
        def answer(self: T, arguments: Mapping[str, Any]) -> str:
            if not arguments.get("path"):
                return tool(self, arguments)
            given = {name: arguments[name] for name in arguments if name != "path"}
            return _with_note(tool(self, given), note)

        return answer

    return ignoring


class RemoteTools:
    """Answer the tool calls of one host from the server ``remote`` names."""

    def __init__(self, settings: Settings) -> None:
        """Read the server at ``settings.remote``. Send no request yet.

        Raise ``ChunkSourceError`` for a URL that is not http or https,
        and for a token that is not set.
        """
        self._settings = settings
        self._remote = RemoteIsh(settings)
        # The chats of the host, each by the id its first reply gave.
        self._chats = Chats()

    @property
    def host(self) -> str:
        """Return the name of the server."""
        return self._remote.host

    @_ignoring_path(UNDER_NARROWS)
    def search(self, arguments: Mapping[str, Any]) -> str:
        """Return the results of the server for a query, as lines.

        The text is the one the server sent. ``_meta`` holds what the
        server sent beside it: ``results``, ``entries``, and ``note``, as
        a local search gives them, and the ``words`` of the query that mark
        a hit, which this machine finds. An older server sends its text
        alone, and a client then reads its lines. A reply with no result
        gives an empty ``results``, so no client reads its prose as a
        result, and the ``nothing`` of the server. ``typing`` travels too, so
        the server gets the query with the space that ends its last word.
        """
        query = required(arguments, "query")
        found = self._remote.results(
            str(arguments["query"]),
            int(arguments.get("limit") or self._settings.limit),
            shape=str(arguments.get("format") or ""),
            **narrowing_of(arguments),
        )
        if not found.text:
            nothing = f"{NO_RESULTS} {query!r} on {self.host}."
            reply = found_reply([], None, nothing=nothing)
            if found.nothing is not None:
                reply.meta["nothing"] = dict(found.nothing)
            if found.typing:
                reply.meta["typing"] = True
            return reply
        beside = {
            "results": found.results,
            "entries": found.entries,
            "note": found.note,
            "typing": found.typing or None,
        }
        sent = {name: part for name, part in beside.items() if part is not None}
        if not sent:
            return found.text
        return Reply(found.text, {**sent, "words": query_words(query)})

    @_ignoring_path(UNDER_NARROWS)
    def ask(self, arguments: Mapping[str, Any]) -> str:
        """Answer a question from the chunks of the server, as JSON.

        The reply is the one a local ``ask`` gives, with ``server`` added:
        the host and the version of the server that searched.
        """
        question = required(arguments, "question")
        brief = bool(arguments.get("brief"))
        answer = self._remote.ask(
            question,
            brief=brief,
            turns=turns_of(arguments.get("ask_turns")),
            **narrowing_of(arguments),
        )
        reply = answer_data(
            answer,
            question,
            brief,
            self._remote.link,
            self._remote.kind_of,
            copy=self._copy,
            credit_of=self._remote.credit_of,
            page_of=self._remote.page_of,
        )
        reply["server"] = {"host": self.host, "version": self._remote.version}
        return json.dumps(noted(reply, answer.note), ensure_ascii=False)

    def chats(self, arguments: Mapping[str, Any]) -> str:
        """List the chats kept of the server, give one in full, or change one.

        Refuse a path in a call that changes a chat. The path names another place
        than the chat, and nothing brings back a chat that a call deleted.
        """
        if arguments.get("action"):
            _no_path(arguments)
        return self._kept_chats(arguments)

    @_ignoring_path(PATH_IGNORED)
    def _kept_chats(self, arguments: Mapping[str, Any]) -> str:
        """Answer ``chats`` from the chats that this machine kept of the server."""
        return self._chats.kept(self._remote, arguments)

    @_ignoring_path(UNDER_NARROWS)
    def chat(self, arguments: Mapping[str, Any]) -> str:
        """Answer one turn of a chat about the tree of the server, as JSON.

        The reply is the one a local ``chat`` gives, with ``server`` added.
        """
        outcome = self._chats.turn(self._remote, arguments, chat_narrowing(arguments))
        return chat_result(
            outcome,
            self._remote.link,
            self._remote.kind_of,
            self._remote.text_of,
            copy=self._copy,
            credit_of=self._remote.credit_of,
            page_of=self._remote.page_of,
            extra={"server": {"host": self.host, "version": self._remote.version}},
        )

    def about(self, query: str = "", **narrowing: Any) -> dict[str, Any]:
        """Return what the server holds: its name, its version, and its about.

        *narrowing* holds the filters that narrow each count, and *query* names
        one part. A server from
        before the about tool gives no sentence, so count what it holds from
        its listings. Name the version after the first call, which is the one
        that learns it.
        """
        try:
            told = self._remote.about(query, **narrowing)
        except ChunkSourceError as exc:
            if query or "has no about tool" not in str(exc):
                raise
            told = {"about": "", **self._remote.listed(LISTINGS, **narrowing)}
        return {"host": self.host, "version": self._remote.version, **told}

    @_ignoring_path(UNDER_NARROWS)
    def about_tool(self, arguments: Mapping[str, Any]) -> str:
        """Say what the server holds, as JSON."""
        return json.dumps(self.about(**about_of(arguments)), ensure_ascii=False)

    def _copy(self, chunk: Chunk) -> str:
        """Write the text the server sent of *chunk* to a private copy. Return its path.

        This server runs on the machine of the person, so a client can read
        the copy as a file. Return nothing when the server sent no text.
        The copy holds the chunk alone, not its whole file, because a reply
        writes a copy of each source before a person opens one. A client
        that opens a source calls ``open_source`` for the whole file.
        """
        found = self._remote.part(chunk)
        return "" if found.file is None else str(found.file)

    def open_source(self, arguments: Mapping[str, Any]) -> str:
        """Write a private copy of the file of one result. Return where it opens.

        ``copies.opening()`` decides what the copy holds, as it does for
        the picker and the window. ``document`` says that the copy holds
        the text of a document, which is plain text under any name. ``credit``
        is the credit that the text asks for, when it asks for one. ``page`` is
        the address of the web page that is the original, when it is one. A
        client opens that page, and still previews the copy, so the reply holds
        both. Raise ``ValueError`` with the reason when nothing opens, and for a
        path: ``file`` starts at the top of the tree of the server, so a file
        below another path would open as the wrong one.
        """
        _no_path(arguments)
        required(arguments, "file")
        # A file name can start or end with a space, so keep each one.
        path = str(arguments["file"])
        line = arguments.get("line")
        if isinstance(line, bool) or not isinstance(line, int) or line < 1:
            raise ValueError("The 'line' argument must be a whole number from 1.")
        last = arguments.get("last", line)
        if isinstance(last, bool) or not isinstance(last, int) or last < line:
            raise ValueError(
                "The 'last' argument must be a whole number, not less than 'line'."
            )
        found = self._remote.open_at(
            Path(path),
            line,
            str(arguments.get("symbol") or ""),
            last=last,
            query=str(arguments.get("query") or ""),
        )
        if found.file is None or found.lines is None:
            raise ValueError(found.missing)
        page = self._remote.page_of(Chunk(Path(path), "", "", "", None, line, last))
        first, last = found.lines
        opened = {
            "file": str(found.file),
            "line": found.line,
            "first": first,
            "last": last,
            "note": found.note,
            "document": found.document,
        }
        if page:
            opened["page"] = page
        credit = self._remote.credit_of(Path(path))
        return json.dumps(credited(opened, credit), ensure_ascii=False)

    @_ignoring_path(UNDER_NARROWS)
    def list_chunks(self, arguments: Mapping[str, Any]) -> str:
        """Return the definitions the server lists, as lines."""
        names = ("lang", "under", "type", "label", "format")
        return self._remote.read(
            "list_chunks",
            {name: arguments[name] for name in names if arguments.get(name)},
        )

    @_ignoring_path(UNDER_NARROWS)
    def listing(self, arguments: Mapping[str, Any]) -> str:
        """Return the sources, labels, or types the server lists, as JSON."""
        return self._remote.listing(
            str(arguments.get("kind") or ""), **narrowing_of(arguments)
        )

    @_ignoring_path(UNDER_NARROWS)
    def grep(self, arguments: Mapping[str, Any]) -> str:
        """Return the lines of the server that hold an exact text, as it wrote them."""
        return self._remote.grep(arguments)

    @_ignoring_path(PATH_IGNORED)
    def index_status(self, arguments: Mapping[str, Any]) -> str:
        """Return what the index of the server holds, as JSON."""
        return self._remote.read("index_status", {})

    @_ignoring_path(PATH_IGNORED)
    def complete_filter(self, arguments: Mapping[str, Any]) -> str:
        """Return the filter word the server finishes, as JSON."""
        return self._remote.read(
            "complete_filter", {"query": str(arguments.get("query") or "")}
        )

    def tools(self) -> list[Tool]:
        """Describe the tools that travel to a server.

        Each one reads the server, and none changes it, so a refresh
        stays with the operator of the server.
        """
        return [
            search_tool(self.search),
            ask_tool(self.ask),
            chat_tool(self.chat),
            chats_tool(self.chats),
            list_tool(self.list_chunks),
            listing_tool(self.listing),
            status_tool(self.index_status),
            complete_tool(self.complete_filter),
            about_tool(self.about_tool, both=False),
            grep_tool(self.grep),
            open_tool(self.open_source),
        ]


def _no_path(arguments: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a call that names a path."""
    if arguments.get("path"):
        raise ValueError(NO_PATH)


def _with_note(reply: str, note: str) -> Reply:
    """Return *reply* with *note* after the note that it already has.

    A JSON object holds the note as ``note``, and any other text on its last
    line. ``_meta`` holds it as ``note`` too, where an editor client reads it.
    """
    meta = getattr(reply, "meta", {})
    try:
        told = json.loads(reply)
    except (ValueError, RecursionError):
        told = None
    if isinstance(told, dict):
        both = joined(_note_of(told), note)
        text = json.dumps(noted(told, both), ensure_ascii=False)
    else:
        old = _note_of(meta)
        both = joined(old, note)
        above = reply.removesuffix("\n")
        # The text of a search ends with its note, and both stay on that line.
        text = above + (" " if old and above.endswith(old) else "\n") + note
    return Reply(text, noted(meta, both))


def _note_of(told: Mapping[str, Any]) -> str | None:
    """Return the ``note`` of *told*, or None for an empty one and another shape."""
    note = told.get("note")
    return note if isinstance(note, str) and note else None

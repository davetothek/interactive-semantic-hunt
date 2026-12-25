"""Search the tree of a server, and answer from it with a model of this machine.

``RemoteIsh`` is the session for a tree that another machine indexes.
The server searches and returns chunks. It runs no language model. This
machine runs the rerank, the answer, and each follow-up search, with the
same use case and the same model rules as an answer from a local tree.

    from ish.interfaces.python.remote import RemoteIsh

    remote = RemoteIsh(load_settings({"remote": "https://docs.example.com/mcp"}))
    print(remote.search("parse the config"))
"""

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ish import bootstrap
from ish.application import asking
from ish.application.answer import Answer, AnswerBlock, AnswerCallback
from ish.application.files import Files
from ish.application.filters import Filters, parse_query, under_path
from ish.application.glossary import Glossary
from ish.application.ports.chunk_source import ChunkSourceError, ChunkText
from ish.application.ports.language_model import LanguageModel
from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces.python.api import (
    Titles,
    answer_parts,
    chosen_model,
    model_names,
)
from ish.interfaces.python.session import Reach, Reread
from ish.settings import Settings

if TYPE_CHECKING:
    from ish.application.chat import Reading, Turn
    from ish.interfaces.copies import Opening


log = logging.getLogger(__name__)

# The chats whose texts a session keeps, the one that answered last
# kept longest. The chat tool of a server on stdio holds as many.
KEPT_CHATS = 16

# What a preview shows of a chunk whose text the server did not send.
NO_TEXT_SENT = "The server sent no text of this chunk."

# The most chunks of one file that a read of a kept source asks for.
REREAD_CHUNKS = 50

# The tool of a server that gives the whole text of a file its index holds.
FILE_TOOL = "read_file"


class RemoteIsh:
    """Search the tree of the server that ``remote`` names.

    The server searches its own tree under its own configuration. A
    filter travels only when a call gives it, because a filter this
    machine configures is for a tree of this machine.
    """

    def __init__(self, settings: Settings) -> None:
        """Read the server at ``settings.remote``. Send no request yet.

        Raise ``ChunkSourceError`` for a URL that is not http or https,
        and for a token that is not set.
        """
        self.settings = settings
        self._source = bootstrap.build_chunk_source(settings)
        self._models: dict[bool, LanguageModel] = {}
        # The models a chat chose in place of the one of the settings.
        self._others: dict[tuple[bool, str], LanguageModel] = {}
        self._built = False
        self._reranker: LanguageModel | None = None
        self._titles = Titles()
        # What the acronyms of the tree stand for, as the server sent them.
        self._glossary = Glossary()
        # The text of each chunk the last answer read, which a front end
        # shows beside the answer.
        self._texts: dict[Chunk, str] = {}
        # The texts of the last answer of each chat, by the id of the chat,
        # so the next answer of that chat reads a cited or a pinned chunk
        # again without asking the server for it. One session can hold
        # several chats, as the chat tool of ``ish remote mcp`` does.
        self._chats: dict[str, dict[Chunk, str]] = {}
        # The text of each chunk the last ``find`` returned, for a preview.
        self._shown: dict[Chunk, str] = {}

    @property
    def host(self) -> str:
        """Return the name of the server, for a line that says who answered."""
        return self._source.host

    @property
    def version(self) -> str:
        """Return the version of the server. Empty before the first call."""
        return self._source.version

    def search(
        self,
        query: str,
        limit: int | None = None,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        shape: str = "",
    ) -> str:
        """Return the results of the server as lines, best first.

        The server reads ``lang:``, ``under:``, ``type:``, and ``label:``
        out of *query*, and writes each path from the top of its tree. Write
        each line in *shape*, or in ``format`` when no shape is given.
        Return an empty text when nothing matches.
        """
        return self._source.search(
            query,
            limit if limit is not None else self.settings.limit,
            shape or self.settings.format,
            lang=lang,
            under=under,
            type=type,
            label=_labels(query, label),
        )

    def find(self, query: str, limit: int | None = None) -> list[Match]:
        """Return the chunks of the server for *query*, best first.

        The server reads the filters out of *query*, as for ``search``.
        Keep the text of each chunk until the next call, so ``text_of``
        shows a result with no second request.
        """
        found = self._source.sources(
            query,
            limit if limit is not None else self.settings.limit,
            label=_labels(query, ()),
        )
        self._shown = {entry.chunk: entry.text for entry in found.chunks}
        return [Match(entry.chunk, entry.score) for entry in found.chunks]

    def ask(
        self,
        question: str,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        on_step: AnswerCallback | None = None,
        brief: bool = False,
        turns: int | None = None,
        reading: "Reading | None" = None,
        on_block: Callable[[AnswerBlock], None] | None = None,
    ) -> Answer:
        """Answer *question* from the chunks the server finds.

        Build the language model before any search, so a machine that
        allows no model reads no text of the server. Raise
        ``LanguageModelError`` when no model is set or allowed. Run the
        rerank and the answer here, and send each follow-up search to
        the server. The model reads the text the server sent, and no
        file of this machine. A chat gives a *reading*, and a terminal an
        *on_block*, as for ``Ish.ask``.
        """
        self.prepare(brief)
        model = chosen_model(
            self._models,
            self._others,
            self._reranker,
            self.settings,
            brief,
            reading.model if reading is not None else "",
        )
        label = _labels(question, label)
        chat = reading.chat if reading is not None else ""
        texts = dict(self._chats.get(chat, {}))

        def fetch(text: str, kinds: Sequence[str], count: int) -> asking.Fetched:
            found = self._source.sources(
                text, count, lang=lang, under=under, type=kinds, label=label
            )
            for entry in found.chunks:
                texts[entry.chunk] = entry.text
            for term in found.terms:
                self._glossary.keep(term)
            matches = [Match(entry.chunk, entry.score) for entry in found.chunks]
            return asking.Fetched(matches, found.note)

        answer = asking.ask(
            question,
            fetch=fetch,
            type=type,
            read=texts.get,
            **answer_parts(
                self.settings,
                model,
                self._reranker,
                brief,
                glossary=self._glossary,
                kind_of=self.kind_of,
                turns=turns,
                reading=reading,
                on_step=on_step,
                on_block=on_block,
            ),
        )
        # Keep the texts of what this answer read, which a next turn of the
        # chat reads again, and no more: a server over MCP runs for days.
        read = set(answer.sources)
        self._texts = {c: t for c, t in texts.items() if c in read}
        # The chat answered last goes to the end, so the bound drops the oldest.
        self._chats.pop(chat, None)
        self._chats[chat] = self._texts
        while len(self._chats) > KEPT_CHATS:
            del self._chats[next(iter(self._chats))]
        return answer

    @property
    def place(self) -> str:
        """Return the place a chat of this session reads: the URL of the server."""
        return self.settings.remote

    def chat_store(self) -> Any:
        """Return the store of the chats of the user, or None when none are kept."""
        return bootstrap.build_chat_store(self.settings)

    def query_for(self, question: str, history: str) -> str:
        """Return one search query for *question* of a chat, given its *history*.

        The rerank model writes it, the cheap one, or the model of the
        answer when no rerank model is set. Raise ``LanguageModelError``
        when no model is set or allowed, or when it does not reply.
        """
        self.prepare()
        model = self._reranker or self._models[False]
        query = model.query(question, history)
        log.info(
            "%s wrote the search query %r for %d tokens",
            model.model_name,
            query.text,
            query.input_tokens,
        )
        return query.text

    def reach(self) -> Reach:
        """Return a full reach. A server sends the note of a partial answer.

        The note comes with the chunks of each search, and an answer
        carries it as its ``note``.
        """
        return Reach()

    def title(self, turn: "Turn") -> str:
        """Return a short title of a chat whose first turn is *turn*, or empty.

        A rerank model of its own writes it, as ``Titles`` says. With no
        rerank model, return empty, and ask no model.
        """
        return self._titles.write(self.settings, self._reranker, turn)

    def prepare(self, brief: bool = False) -> None:
        """Build the language model of an answer, and the rerank model, now.

        Raise ``LanguageModelError`` when no model is set or allowed, so
        a machine that allows no model reads no text of the server.
        """
        if brief not in self._models:
            self._models[brief] = bootstrap.build_language_model(
                self.settings, brief=brief
            )
        if self._reranker is None and not self._built:
            self._reranker = bootstrap.build_reranker(self.settings)
            self._built = True

    def models(self) -> tuple[str, ...]:
        """Return the models a chat may answer with, as ``Ish.models`` does."""
        self.prepare()
        return model_names(self._models[False], self._reranker)

    def read(self, tool: str, arguments: Mapping[str, Any]) -> str:
        """Return what the read-only *tool* of the server answers with.

        *tool* is ``list_chunks``, ``list``, ``index_status``, or
        ``complete_filter``.
        Only *arguments* travel, so no filter of this machine reaches the
        server.
        """
        return self._source.read(tool, arguments)

    def text_of(self, chunk: Chunk) -> str | None:
        """Return the text of *chunk* the server sent, or None.

        The server sent it for the last answer or for the last ``find``.
        """
        return self._texts.get(chunk) or self._shown.get(chunk)

    def entries(self, kind: str) -> list[dict[str, object]]:
        """Return each source, label, or type the server lists, with no filter."""
        return json.loads(self.listing(kind))["entries"]

    def preview(self, chunk: Chunk, sent: str | None = None) -> str:
        """Return the text a front end shows of *chunk*: the text the server sent.

        *sent* is a text of the chunk that a front end kept, such as the
        chunks of an earlier answer of a chat, which this session lets go.
        """
        return self._sent(chunk, sent) or NO_TEXT_SENT

    def reread(self, chunk: Chunk) -> Reread:
        """Ask the server for the lines of *chunk* again, as its index holds them.

        Take the chunk with the same path and lines. The server says no
        time of a change, so none is given.
        """
        try:
            found = self._in_file(chunk.path, chunk.symbol or "")
        except (ChunkSourceError, OSError) as exc:
            return Reread(None, f"The server did not answer: {exc}", down=True)
        for entry in found:
            held = entry.chunk
            if (held.start_line, held.end_line) == (chunk.start_line, chunk.end_line):
                return Reread(entry.text, language=held.language, path=held.path)
        lines = f"{chunk.start_line}-{chunk.end_line}"
        return Reread(None, f"The server holds no lines {lines} of {chunk.path} now.")

    def open_at(self, path: Path, line: int, symbol: str = "") -> "Opening":
        """Return where the result of a search at *line* of *path* opens.

        A result line of the server gives a path, a first line, and a
        name, and no text. Take the chunk that starts there, and the one
        of the name *symbol* when several do. A result that the server
        does not hold opens nothing and says so. Raise
        ``ChunkSourceError`` when the server does not answer.
        """
        from ish.interfaces.copies import Opening

        held = [
            entry
            for entry in self._in_file(path, symbol)
            if entry.chunk.start_line == line
        ]
        if not held:
            return Opening(missing=f"The server holds no result at {path}:{line} now.")
        named = (entry for entry in held if entry.chunk.symbol == symbol)
        entry = next(named, held[0])
        return self.opening(entry.chunk, entry.text)

    def _in_file(self, path: Path, symbol: str) -> list[ChunkText]:
        """Return the chunks of the file *path* that a search for *symbol* finds.

        Ask through the ``sources`` tool that an answer reads. The filter
        names the whole path, so another file of the same name takes no
        place in the result. A path with a character that ``under``
        refuses names its deepest directory that it takes.
        """
        found = self._source.sources(
            symbol or path.name, REREAD_CHUNKS, under=under_path(path.as_posix())
        )
        return [entry for entry in found.chunks if entry.chunk.path == path]

    def opening(self, chunk: Chunk, sent: str | None = None) -> "Opening":
        """Return where *chunk* opens: a private copy of its file, from the server.

        Ask the server for the whole file. When the server cannot give
        it, the copy holds the text of the chunk that the server sent.
        """
        from ish.interfaces.copies import opening

        documents = bootstrap.build_documents(self.settings)
        return opening(
            chunk,
            remote=True,
            documents=documents,
            text=self._sent(chunk, sent),
            whole=lambda: self._whole(chunk),
        )

    def whole(self, chunk: Chunk) -> Whole:
        """Return the whole text of the file of *chunk*, from the server.

        A document that is not text gives no text.
        """
        if chunk.is_document(bootstrap.build_documents(self.settings)):
            name = chunk.path.as_posix()
            return Whole(None, f"{name} is a document that is not text.", document=True)
        return self._whole(chunk)

    def _whole(self, chunk: Chunk) -> Whole:
        """Ask the server for the whole text of the file of *chunk*.

        Send the path the server gave, through the ``read_file`` tool.
        The server gives only a file that its index holds, up to its
        limit. A server of an older release has no such tool. Each
        refusal gives the reason the server or the client gave.
        """
        try:
            reply = self._source.read(FILE_TOOL, {"file": chunk.path.as_posix()})
        except (ChunkSourceError, OSError) as exc:
            return Whole(None, str(exc))
        try:
            text = json.loads(reply)["text"]
        except (ValueError, KeyError, TypeError, RecursionError):
            text = None
        if not isinstance(text, str):
            return Whole(
                None,
                f"{self.host} answered {FILE_TOOL} in a shape this ish cannot read.",
            )
        return Whole(text)

    def _sent(self, chunk: Chunk, sent: str | None) -> str:
        """Return the text the server sent of *chunk*, or an empty text."""
        return self.text_of(chunk) or sent or chunk.text

    def listing(
        self,
        kind: str,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
    ) -> str:
        """Return the sources, labels, or types the server lists, as its JSON.

        Send a filter only when the call gives it.
        """
        given = {"lang": list(lang), "under": under, "type": list(type)}
        given["label"] = list(label)
        arguments = {name: value for name, value in given.items() if value}
        return self._source.read("list", {"kind": kind} | arguments)

    @property
    def files(self) -> Files:
        """Return what names the files of this session: the disk alone.

        A chunk of a server holds the path the server gave, already
        named for a person to read.
        """
        return Files()

    def link(self, chunk: Chunk) -> str:
        """Return the URL the server gave for *chunk*."""
        return self._source.link(chunk)

    def kind_of(self, chunk: Chunk) -> str:
        """Return the type the server gave for *chunk*."""
        return self._source.kind_of(chunk)


def _labels(query: str, label: Sequence[str]) -> tuple[str, ...]:
    """Return the labels a call asks for: those of *label* and of *query*.

    A server reads ``label:`` out of the query, and each group must
    match, as in a local search. Send the labels of the query as the
    argument too, so the chunk source can check that the server reads
    them. A server of an older release ignores both.
    """
    return Filters(label=(*label, *parse_query(query)[1].label)).label

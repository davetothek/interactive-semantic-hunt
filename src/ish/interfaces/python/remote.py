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
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ish import bootstrap
from ish.application import asking, named_servers
from ish.application.about import About, NoSuchPart, doc_from, no_part, part_name
from ish.application.answer import Answer, AnswerBlock, AnswerCallback
from ish.application.excerpts import (
    MAX_EXCERPTS,
    TO_JUDGE,
    TO_READ,
    names_of,
)
from ish.application.files import Files
from ish.application.filters import (
    Filters,
    parse_query,
    under_path,
    with_named_labels,
)
from ish.application.glossary import Glossary
from ish.application.overview import Contents, Part
from ish.application.ports.chunk_source import (
    NOT_UNDERSTOOD,
    ChunkSourceError,
    ChunkText,
    Found,
    SourceTooOld,
    credit_in,
    page_in,
)
from ish.application.ports.language_model import LanguageModel
from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.stop import Stop
from ish.interfaces.nothing import typing_filter
from ish.interfaces.python.api import (
    LISTINGS,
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

# What a reply of ``about`` says that no listing does: what it is about, the page
# that an owner wrote, each group of sources with a page, and what it leaves out.
PAGE = ("part", "doc", "doc_of", "doc_cut", "groups", "note", "checked")

# How many chunks of one file a search for one of them asks for: a page,
# and then the most that a server gives in one reply.
FILE_CHUNKS = (50, 200)

# What a person reads when the server gave each chunk of a file and none
# is the one asked for, and when it gave only a part of them.
GONE = "The server holds no {what} now."
NOT_AMONG = (
    "ish found no {what} among the {count} results of this file that the "
    "server sent. The file can hold more."
)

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
        # The wordbook of the user, and what the server said that it added to the
        # query of the last ``find()``.
        self._books = bootstrap.build_wordbook(None)
        self._also: tuple[str, str | None] = ("", None)
        # The text of each chunk the last answer read, which a front end
        # shows beside the answer.
        self._texts: dict[Chunk, str] = {}
        # The texts of the last answer of each chat, by the id of the chat,
        # so the next answer of that chat reads a cited or a pinned chunk
        # again without asking the server for it. One session can hold
        # several chats, as the chat tool of ``ish remote mcp`` does.
        self._chats: dict[str, dict[Chunk, str]] = {}
        # The credit and the web page of each file whose whole text the
        # server sent.
        self._credits: dict[Path, str] = {}
        self._pages: dict[Path, str] = {}
        # The text of each chunk the last ``find`` returned, for a preview.
        self._shown: dict[Chunk, str] = {}

    @property
    def called(self) -> str:
        """Return the name that ``remotes`` gives the server, or "" for none."""
        return named_servers.name_of(self.settings.remote, self.settings.remotes)

    @property
    def host(self) -> str:
        """Return the name of the server, for a line that says who answered.

        It is the name that ``remotes`` gives, or else the host of the URL.
        """
        return self.called or self._source.host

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
        return self.results(
            query, limit, lang=lang, under=under, type=type, label=label, shape=shape
        ).text

    def results(
        self,
        query: str,
        limit: int | None = None,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        shape: str = "",
    ) -> Found:
        """Return the text of ``search()``, with each result as data beside it.

        A server of an older release sends the text alone. A label word half
        typed does not travel, so say here that the query ends in one.
        """
        found = self._source.search(
            with_named_labels(query),
            limit if limit is not None else self.settings.limit,
            shape or self.settings.format,
            lang=lang,
            under=under,
            type=type,
            label=_labels(query, label),
            **self._wordbook(query),
        )
        typing = found.typing or typing_filter(query, lambda _key: ())
        return replace(found, typing=typing)

    def find(self, query: str, limit: int | None = None) -> list[Match]:
        """Return the chunks of the server for *query*, best first.

        The server reads the filters out of *query*, as for ``search``.
        Keep the text of each chunk until the next call, so ``text_of``
        shows a result with no second request.
        """
        found = self._source.sources(
            with_named_labels(query),
            limit if limit is not None else self.settings.limit,
            label=_labels(query, ()),
            **self._wordbook(query),
        )
        self._also = (query, found.also)
        self._shown = {entry.chunk: entry.text for entry in found.chunks}
        return [Match(entry.chunk, entry.score) for entry in found.chunks]

    def also_searched(self, query: str) -> str | None:
        """Return the line that names the words the server added to *query*, or None.

        Ask it after ``find()``, because the server has a wordbook of its own.
        """
        found, said = self._also
        return said if found == query else None

    def _wordbook(self, query: str) -> dict[str, Any]:
        """Return the groups of the user that *query* names, as an argument."""
        lines = self._books.book().part_for(parse_query(query)[0]).lines
        return {"wordbook": lines} if lines else {}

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
        *on_block*, as for ``Ish.ask``. A question about the tree itself
        opens with a table of what the server says that it holds.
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
        given = Filters(tuple(lang), under, tuple(type), tuple(label))
        chat = reading.chat if reading is not None else ""
        before = self._chats.get(chat, {})
        texts = dict(before)
        looked_for: set[str] = set()

        def fetch(
            text: str, kinds: Sequence[str], count: int, *, under: str = ""
        ) -> asking.Fetched:
            # The paths of the front pages come from the count, which knows only
            # the labels that a person typed now. *question* holds the history.
            # One search of an answer is a call for each type. The one for no type of
            # its own brings the excerpts, and each name needs them once an answer.
            named = [] if under or tuple(kinds) != tuple(type) else names_of(text)
            fresh = not looked_for.issuperset(named)
            looked_for.update(named)
            excerpts = (TO_JUDGE if self._reranker else TO_READ) if fresh else 0
            found = self._source.sources(
                with_named_labels(text),
                count,
                lang=lang,
                under=under or given.under,
                type=kinds,
                label=_labels(text if under else question, given.label),
                **({"excerpts": excerpts} if excerpts else {}),
                **self._wordbook(text),
            )
            for entry in (*found.chunks, *found.excerpts):
                texts[entry.chunk] = entry.text
            for term in found.terms:
                self._glossary.keep(term)
            matches = [Match(entry.chunk, entry.score) for entry in found.chunks]
            near = [Match(entry.chunk, entry.score) for entry in found.excerpts]
            return asking.Fetched(matches, found.note, found.complete, near)

        answer = asking.ask(
            question,
            fetch=fetch,
            type=type,
            read=texts.get,
            brief=brief,
            contents=lambda typed: self._contents(typed, given),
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
        # chat reads again, and no more: a server over MCP runs for days. An
        # answer that read nothing, such as the table of a tree with no front
        # page, takes the place of no text. A pin reads in each next answer.
        read = {*(answer.sources or before), *(reading.pinned if reading else ())}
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

    def query_for(self, question: str, history: str, stop: Stop | None = None) -> str:
        """Return one search query for *question* of a chat, given its *history*.

        The rerank model writes it, the cheap one, or the model of the
        answer when no rerank model is set. Raise ``LanguageModelError``
        when no model is set or allowed, or when it does not reply. A person
        ends the call through *stop*.
        """
        self.prepare()
        model = self._reranker or self._models[False]
        more = {} if stop is None else {"stop": stop}
        query = model.query(question, history, **more)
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

    def grep(self, arguments: Mapping[str, Any]) -> str:
        """Return each line that holds an exact text, as the ``grep`` tool writes them.

        *arguments* are those of the tool. Send each one that the call gives, so the
        server applies its own defaults and bounds. A server of an older release has
        no such tool, and ``ChunkSourceError`` then says so.
        """
        names = ("text", "case", "word", "under", "label", "limit", "context")
        given = {n: arguments[n] for n in names if arguments.get(n) is not None}
        return self._source.read("grep", given)

    def text_of(self, chunk: Chunk) -> str | None:
        """Return the text of *chunk* the server sent, or None.

        The server sent it for the last answer or for the last ``find``.
        """
        return self._texts.get(chunk) or self._shown.get(chunk)

    def entries(self, kind: str) -> list[dict[str, Any]]:
        """Return each source, label, or type the server lists, with no filter."""
        return self.narrowed_entries(kind)

    def narrowed_entries(self, kind: str, **narrowing: Any) -> list[dict[str, Any]]:
        """Return each source, label, or type that passes, with its count.

        *narrowing* holds the filters of ``listing()``. Raise
        ``ChunkSourceError`` for a reply that lists something else.
        """
        return self._entries(self._object(self.listing(kind, **narrowing)), "entries")

    def _entries(self, told: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
        """Return the list *name* of *told*, each entry with a name and a count.

        Raise ``ChunkSourceError`` for another shape.
        """
        listed = told.get(name)
        if not isinstance(listed, list) or not all(
            isinstance(entry, dict)
            and isinstance(entry.get("name"), str)
            and isinstance(entry.get("chunks"), int)
            for entry in listed
        ):
            raise ChunkSourceError(f"{self.host} {NOT_UNDERSTOOD}")
        return listed

    def described(self, line: str = "", **narrowing: Any) -> About:
        """Return what the owners say of the tree of the server, as ``Ish`` does.

        *line* is what a person types after ``/about``. No filter of this machine
        reaches the server. Raise ``NoSuchPart`` for a name that the server does not
        hold, and ``ChunkSourceError`` when a server does not say.
        """
        return self._described(*_asked(line, **narrowing))

    def _contents(self, typed: str, given: Filters) -> Contents:
        """Return what the server says it holds, for a question about all of it."""
        filters = parse_query(typed)[1].or_else(given)
        return self._described("", filters).for_answer()

    def _described(self, name: str, filters: Filters) -> About:
        """Return what the server says of the part *name*, or of all with none.

        Ask ``about`` once, with *filters*. Count through ``listing()`` for a server
        whose ``about`` takes no filter. Count so too for a tree with no index of
        its own, of which ``about`` counts nothing, because its sources can hold
        chunks. Take the name, the words, the labels, and the count of each part,
        and never where it is. Raise ``ChunkSourceError`` for a reply in another
        shape, and for a server with no such tool.
        """
        try:
            told = self._told(filters, name)
        except SourceTooOld:
            told = self._of_older(name, filters) if name else None
        if told and name and told.get("error"):
            raise NoSuchPart(_text(told["error"]))
        if not name and (told is None or not told.get("chunks")):
            page = {key: told[key] for key in PAGE if key in told} if told else {}
            told = page | self._counted(told, filters, ("sources", "types"))
        return self._about_in(told or {}, name, filters)

    def _about_in(self, told: Mapping[str, Any], name: str, filters: Filters) -> About:
        """Return what *told*, a reply of ``about``, says of the part *name*.

        The reply names the part as the server calls it. With no *name*, that is the
        place in a source where the server runs.
        """
        part = _text(told.get("part")) or name
        root = f"/{part.strip('/')}" if part else ""
        # A server leaves out each list that is empty.
        sources = self._parts(told, "sources")
        types = told.get("types", {})
        if isinstance(types, dict):
            types = [{"name": name, "chunks": n} for name, n in types.items()]
        types = self._entries({"types": types}, "types")
        sources = tuple(part for part in sources if part.chunks or not filters)
        if not name:
            # The folders count what the source around the server holds.
            sources = tuple(
                p for p in sources if not f"{root}/".startswith(f"{p.under}/")
            )
        folders = self._parts(told, "folders", root)
        more = _more(told.get("more_folders"))
        # Each chunk has one type, so the types count each chunk once.
        total = sum(entry["chunks"] for entry in types)
        named = sum(part.chunks for part in (*sources, *folders)) + more[1]
        held = Contents(
            about=_text(told.get("about")),
            sources=sources,
            folders=folders,
            more=more,
            other=max(total - named, 0) if sources or folders else 0,
            types=tuple((entry["name"], entry["chunks"]) for entry in types),
            root=root,
            under=filters.under,
            narrowed=bool(filters),
        )
        return About(
            held,
            doc_from(_text(told.get("doc")), cut=told.get("doc_cut") is True),
            _text(told.get("doc_of")),
            part if name else "",
            self._parts(told, "groups"),
            _text(told.get("note")) or None,
            _text(told.get("checked")),
        )

    def _parts(
        self, told: Mapping[str, Any], key: str, root: str = ""
    ) -> tuple[Part, ...]:
        """Return each part in the list *key* of *told*, or none without the list.

        *root* is the path of what the names start in, as ``under`` takes it.
        """
        return tuple(
            Part(
                entry["name"],
                entry["chunks"],
                _text(entry.get("about")),
                _texts(entry.get("labels")),
                f"{root}/{entry['name'].strip('/')}",
            )
            for entry in self._entries({key: [], **told}, key)
        )

    def _of_older(self, name: str, filters: Filters) -> dict[str, Any]:
        """Return a reply for *name* of a server whose ``about`` takes no name.

        Such a server gives no doc and names no folder, so count the sources of
        *name* alone. For a name that is no source and no group of sources, give the
        counts of the whole tree with an ``error``, as a newer server does.
        """
        plain = name.rstrip("/")

        def named(told: Mapping[str, Any]) -> list[dict[str, Any]]:
            entries = self._entries({"sources": [], **told}, "sources")
            return [e for e in entries if f"{e['name']}/".startswith(f"{plain}/")]

        told = self._whole_of_older(filters)
        # A filter can leave out each chunk of a source that is there.
        whole = told if named(told) or not filters else self._whole_of_older(Filters())
        if not named(whole):
            missing = no_part(name, self._about_in(whole, "", Filters()))
            return told | {"error": str(missing)}
        sources = [entry for entry in named(told) if entry["chunks"] or not filters]
        chunks = sum(entry["chunks"] for entry in sources)
        own = [e.get("about") for e in named(whole) if e["name"] == plain]
        about = _text(own[0]) if own else ""
        reply = {"about": about, "part": plain, "chunks": chunks}
        return reply | ({"sources": sources} if sources else {})

    def _whole_of_older(self, filters: Filters) -> dict[str, Any]:
        """Return what a server whose ``about`` takes no name says of its whole tree.

        Its ``about`` counts nothing for a tree with no index, though a source of
        the tree can have one, so count then in the listings too.
        """
        try:
            told = self._told(filters)
        except SourceTooOld:
            told = None
        if told and told.get("chunks"):
            return told
        return self._counted(told, filters, LISTINGS)

    def about(self, query: str = "", **narrowing: Any) -> dict[str, Any]:
        """Return what the ``about`` tool of the server says it holds.

        *query* is the *line* of ``described()``, and *narrowing* its filters. Count
        in the listings of a server whose ``about`` takes no filter, and name only
        the sources of one whose ``about`` takes no name. Clean the credit of each
        source. Raise ``ChunkSourceError`` for a reply that is no JSON object.
        """
        name, filters = _asked(query, **narrowing)
        try:
            return self._told(filters, name)
        except SourceTooOld:
            if name:
                return self._of_older(name, filters)
            return self._counted(None, filters, LISTINGS)

    def _told(self, filters: Filters, name: str = "") -> dict[str, Any]:
        """Return the reply of ``about``, asked with *filters* and for *name*.

        Raise ``SourceTooOld`` when the tool of the server takes no such argument.
        """
        given = _given(**asdict(filters)) | ({"query": name} if name else {})
        told = self._object(self.read("about", given))
        _clean_credits(told.get("sources"))
        return told

    def _counted(
        self, told: dict[str, Any] | None, filters: Filters, kinds: Sequence[str]
    ) -> dict[str, Any]:
        """Return what the listings count under *filters*, with the owner's sentence.

        Take the sentence alone from *told*, a reply of ``about``, and ask for that
        reply when it is None. Its own counts can hold what a filter leaves out.
        """
        if told is None:
            told = self._told(Filters())
        about = {"about": _text(told.get("about"))}
        return about | self.listed(kinds, **asdict(filters))

    def listed(self, kinds: Sequence[str], **narrowing: Any) -> dict[str, Any]:
        """Return what the listings of the server count, in the shape of ``about``.

        *kinds* names types among them, which count each chunk once.
        *narrowing* holds the filters of ``listing()``. A server with no source
        leaves the key out.
        """
        counted: dict[str, Any] = {}
        for kind in kinds:
            entries = self.narrowed_entries(kind, **narrowing)
            if kind != "sources":
                counted[kind] = {e["name"]: e["chunks"] for e in entries if e["chunks"]}
            elif entries:
                counted[kind] = entries
        counted["chunks"] = sum(counted["types"].values())
        return counted

    def _object(self, reply: str) -> dict[str, Any]:
        """Return the JSON object that *reply*, the text of a tool, holds."""
        try:
            told = json.loads(reply)
        except (ValueError, RecursionError):
            told = None
        if not isinstance(told, dict):
            raise ChunkSourceError(f"{self.host} {NOT_UNDERSTOOD}")
        return told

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
        symbol = chunk.symbol or ""
        lines = (chunk.start_line, chunk.end_line)
        asked = (symbol or chunk.path.name, Filters())
        try:
            entry, missing = self._held(chunk.path, lines, symbol, asked)
            # A kept chat does not say that a source is an excerpt.
            if entry is None and names_of(symbol):
                entry = self._excerpt(chunk, symbol)
        except (ChunkSourceError, OSError) as exc:
            return Reread(None, f"The server did not answer: {exc}", down=True)
        if entry is None:
            return Reread(None, missing)
        held = entry.chunk
        return Reread(entry.text, language=held.language, path=held.path)

    def open_at(
        self,
        path: Path,
        line: int,
        symbol: str = "",
        *,
        last: int | None = None,
        query: str = "",
    ) -> "Opening":
        """Return where the result of a search at *line* of *path* opens.

        The path and the lines are enough for a file that the server gives
        whole, so ask for the file and run no search. *last* is the last
        line of the result. With None, the first line alone stands for the
        result.

        The server gives no whole text of a document, and an older server
        gives none of any file. Then find the chunk that starts at *line*,
        and open its text. *query* is the search that gave the result, and
        the name *symbol* takes its place when there is none. A chunk that
        no search finds opens nothing, and the opening says what ish knows
        of it. Raise ``ChunkSourceError`` when the server does not answer.
        """
        from ish.interfaces.copies import Opening

        end = max(line, last or line)
        chunk = Chunk(path, "", "", "", symbol or None, line, end)
        whole = self._whole(chunk)
        if whole.text is not None:
            return _opening(self.settings, chunk, "", lambda: whole)
        words, filters = parse_query(query)
        asked = (words, filters) if words else (symbol or path.name, Filters())
        entry, missing = self._held(path, (line, None), symbol, asked)
        if entry is None:
            return Opening(missing=f"{missing} {whole.reason}")
        return _opening(self.settings, entry.chunk, entry.text, lambda: whole)

    def _excerpt(self, chunk: Chunk, name: str) -> ChunkText | None:
        """Return the excerpt at the lines of *chunk* that holds *name*, or None."""
        found = self._source.sources(
            name, 1, under=under_path(chunk.path.as_posix()), excerpts=MAX_EXCERPTS
        )
        place = (chunk.path, chunk.start_line, chunk.end_line)
        for entry in found.excerpts:
            held = entry.chunk
            if (held.path, held.start_line, held.end_line) == place:
                return entry
        return None

    def _held(
        self,
        path: Path,
        lines: tuple[int, int | None],
        symbol: str,
        asked: tuple[str, Filters],
    ) -> tuple[ChunkText | None, str]:
        """Return the chunk at *lines* of *path*, or None and what to say of it.

        Ask through the ``sources`` tool that an answer reads, with the
        words and the filters of *asked*. The filter ``under`` names the
        whole path, so another file of the same name takes no place in
        the reply. A path with a character that ``under`` refuses names
        its deepest directory that it takes.

        A server bounds a reply, so a file of many chunks can hide the
        one asked for. Ask for a page, then for the most that a server
        gives. Only a reply with fewer chunks than the call asked for
        holds each chunk, so only then say that the server holds no such
        result. Take a chunk named *symbol* before another one that
        starts at the same line.
        """
        words, filters = asked
        first, last = lines
        what = f"result at {path}:{first}"
        if last is not None:
            what = f"lines {first}-{last} of {path}"
        held: ChunkText | None = None
        count = 0
        for limit in FILE_CHUNKS:
            found = self._source.sources(
                words,
                limit,
                lang=filters.lang,
                under=under_path(path.as_posix()),
                type=filters.type,
                label=filters.label,
            ).chunks
            mine = [entry for entry in found if entry.chunk.path == path]
            count = len(mine)
            for entry in mine:
                chunk = entry.chunk
                if chunk.start_line != first or last not in (None, chunk.end_line):
                    continue
                if (chunk.symbol or "") == symbol:
                    return entry, ""
                held = held or entry
            if len(found) < limit:
                return held, GONE.format(what=what)
        return held, NOT_AMONG.format(what=what, count=count)

    def opening(self, chunk: Chunk, sent: str | None = None) -> "Opening":
        """Return where *chunk* opens: a private copy of its file, from the server.

        Ask the server for the whole file. When the server cannot give
        it, the copy holds the text of the chunk that the server sent. A file
        whose original is a web page opens that page, and asks for nothing.
        """
        text = self._sent(chunk, sent)
        return _opening(
            self.settings,
            chunk,
            text,
            lambda: self._whole(chunk),
            page=self.page_of(chunk),
        )

    def part(self, chunk: Chunk) -> "Opening":
        """Return where the text of *chunk* alone opens: a private copy of it.

        The copy holds the text that the server sent with the chunk. Ask
        the server for nothing.
        """
        return _opening(self.settings, chunk, self._sent(chunk, None), None)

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
            sent = json.loads(reply)
            text, credit, page = sent["text"], credit_in(sent), page_in(sent)
        except (ValueError, KeyError, TypeError, RecursionError):
            text, credit, page = None, "", ""
        if not isinstance(text, str):
            return Whole(
                None,
                f"{self.host} answered {FILE_TOOL} in a shape this ish cannot read.",
            )
        self._credits[chunk.path] = credit
        self._pages[chunk.path] = page
        return Whole(text, credit=credit, page=page)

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

        Send a filter only when the call gives it. Clean each credit in the
        reply. A reply with no credit stays as the server wrote it.
        """
        given = _given(lang=lang, under=under, type=type, label=label)
        reply = self._source.read("list", {"kind": kind} | given)
        try:
            told = self._object(reply)
        except ChunkSourceError:
            return reply
        if not _clean_credits(told.get("entries")):
            return reply
        return json.dumps(told, ensure_ascii=False)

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

    def credit_of(self, path: Path) -> str:
        """Return the credit the server gave for the texts of *path*, or "".

        A server sends it with a text. One of an older release sends none.
        """
        return self._credits.get(path) or self._source.credit_of(path)

    def page_of(self, chunk: Chunk) -> str:
        """Return the web page the server gave as the original of *chunk*, or "".

        The address can name the lines, so ask for the one that came with the
        chunk first. The page that came with a whole file opens at its start. A
        server of an older release sends none.
        """
        return self._source.page_of(chunk) or self._pages.get(chunk.path, "")

    def encodings_of(self, path: Path, chunk: Chunk | None = None) -> tuple[str, ...]:
        """Return the encodings of this machine. A server sends decoded text."""
        return self.settings.encodings

    def kind_of(self, chunk: Chunk) -> str:
        """Return the type the server gave for *chunk*."""
        return self._source.kind_of(chunk)


def _opening(
    settings: Settings,
    chunk: Chunk,
    text: str,
    whole: Callable[[], Whole] | None,
    page: str = "",
) -> "Opening":
    """Ask ``copies.opening()`` where *chunk* of the server of *settings* opens.

    Give the *page* only for an open. A private copy that a client reads for a
    preview takes none.
    """
    from ish.interfaces.copies import opening

    return opening(
        chunk,
        remote=True,
        documents=bootstrap.build_documents(settings),
        text=text,
        whole=whole,
        origin=settings.remote,
        page=page,
    )


def _given(
    *, lang: Sequence[str], under: str, type: Sequence[str], label: Sequence[str]
) -> dict[str, Any]:
    """Return the filters that a call gives, as the arguments of a tool."""
    given = {"lang": list(lang), "under": under, "type": list(type)}
    given["label"] = list(label)
    return {name: value for name, value in given.items() if value}


def _asked(
    line: str,
    *,
    lang: Sequence[str] = (),
    under: str = "",
    type: Sequence[str] = (),
    label: Sequence[str] = (),
) -> tuple[str, Filters]:
    """Return the part that *line* names, and its filters over those of the call."""
    name, typed = parse_query(line)
    given = Filters(tuple(lang), under, tuple(type), tuple(label))
    return part_name(name), typed.or_else(given)


def _labels(query: str, label: Sequence[str]) -> tuple[str, ...]:
    """Return the labels a call asks for: those of *label* and of *query*.

    A server reads ``label:`` out of the query, and each group must
    match, as in a local search. Send the labels of the query as the
    argument too, so the chunk source can check that the server reads
    them. A server of an older release ignores both.
    """
    return Filters(label=(*label, *parse_query(query)[1].label)).label


def _more(sent: object) -> tuple[int, int]:
    """Return the count and the chunks of *sent*, or zeros for another shape."""
    if isinstance(sent, dict):
        count, chunks = sent.get("count"), sent.get("chunks")
        if isinstance(count, int) and isinstance(chunks, int):
            return count, chunks
    return 0, 0


def _text(sent: object) -> str:
    """Return *sent*, a text of a server, or empty for another shape."""
    return sent if isinstance(sent, str) else ""


def _texts(sent: object) -> tuple[str, ...]:
    """Return each text of *sent*, a list of a server, or none for another shape."""
    listed = sent if isinstance(sent, list) else []
    return tuple(text for text in listed if isinstance(text, str))


def _clean_credits(entries: object) -> bool:
    """Clean the credit of each of *entries*, the sources that a server listed.

    A server can send any shape, so leave alone what is no entry. Return
    True when an entry has a credit.
    """
    listed = entries if isinstance(entries, list) else []
    credited = [e for e in listed if isinstance(e, dict) and "credit" in e]
    for entry in credited:
        entry["credit"] = credit_in(entry)
    return bool(credited)

"""Test the stdio tools that read the tree of a server."""

import json
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.chunk_source import (
    ChunkSourceError,
    Sources,
    SourceTooOld,
)
from ish.domain.chunk import Chunk
from ish.interfaces.conversation import CHAT_COMMANDS
from ish.interfaces.mcp.remote import NO_PATH, RemoteTools
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python import api as session_api
from ish.settings import Settings
from tests.unit.interfaces.python.test_remote import (
    EXPOSURE,
    QUESTION,
    URL,
    Model,
    Server,
    Silent,
    _found,
    _settings,
)


@pytest.fixture(autouse=True)
def unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer with no check of the claims and no challenge.

    The tests of this module pin how an answer searches, reads, and
    reports. The check and the challenge add turns of their own, and
    ``tests/unit/interfaces/python/test_checks.py`` covers them.
    """
    monkeypatch.setattr(session_api, "checks", lambda *args, **named: {})


@pytest.fixture()
def server(monkeypatch) -> Server:
    made = Server({QUESTION: _found(EXPOSURE)})
    monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: made)
    return made


@pytest.fixture()
def model(monkeypatch) -> Model:
    made = Model()
    monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: made)
    monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
    return made


def _tools(**changes) -> RemoteTools:
    return RemoteTools(_settings(**changes))


class TestTools:
    def test_each_tool_that_reads_the_server_travels(self, server: Server) -> None:
        # A refresh changes the server, so it stays with the operator.
        assert [tool.name for tool in _tools().tools()] == [
            "search_code",
            "ask",
            "chat",
            "chats",
            "list_chunks",
            "list",
            "index_status",
            "complete_filter",
            "about",
            "open_source",
        ]

    def test_each_tool_takes_what_the_local_tool_takes(
        self, server: Server, tmp_path
    ) -> None:
        local = {
            tool.name: tool
            for tool in IshTools(Settings(no_cache=True, git=False), tmp_path).tools()
        }
        # A server with no remote set has no result of a server to open.
        assert "open_source" not in local
        both = IshTools(Settings(remote=URL, no_cache=True, git=False), tmp_path)
        local["open_source"] = both.tools()[-1]
        for tool in _tools().tools():
            assert tool.schema == local[tool.name].schema
            assert tool.description == local[tool.name].description


class TestSearch:
    def test_it_returns_the_lines_of_the_server(self, server: Server) -> None:
        assert _tools().search({"query": "exposure"}) == server.lines

    def test_the_options_of_a_call_travel(self, server: Server) -> None:
        call = {"query": "exposure", "limit": 3, "format": "grep"}
        call |= {"lang": ["markdown"], "under": "docs", "type": ["doc"]}
        _tools().search(call)
        assert server.searches == [
            ("exposure", 3, "grep", ("markdown",), "docs", ("doc",))
        ]

    def test_the_settings_give_the_limit_and_the_shape(self, server: Server) -> None:
        _tools(limit=7, format="grep").search({"query": "exposure"})
        assert server.searches == [("exposure", 7, "grep", (), "", ())]

    def test_a_filter_of_this_machine_stays_here(self, server: Server) -> None:
        _tools(under="src", lang=("python",)).search({"query": "exposure"})
        ((*_, lang, under, kinds),) = server.searches
        assert (lang, under, kinds) == ((), "", ())

    def test_nothing_found_names_the_server(self, server: Server) -> None:
        server.lines = ""
        assert _tools().search({"query": "nothing"}) == (
            "No results for 'nothing' on docs.example.invalid."
        )

    def test_nothing_found_gives_no_entry_in_meta(self, server: Server) -> None:
        """The prose of no result is no result, though it looks like a place."""
        server.lines = ""
        reply = _tools().search({"query": "foo:1:2:"})
        assert reply.meta == {"results": []}

    def test_the_reason_of_the_server_travels(self, server: Server) -> None:
        server.lines = ""
        nothing = {"text": "No results for walrus.", "step": ""}
        server.beside = {"nothing": nothing, "typing": True}
        reply = _tools().search({"query": "walrus type:"})
        assert reply == "No results for 'walrus type:' on docs.example.invalid."
        assert reply.meta == {"results": [], "nothing": nothing, "typing": True}

    def test_a_half_typed_word_travels_beside_the_results(self, server: Server) -> None:
        server.beside = {"results": (server.lines,), "typing": True}
        reply = _tools().search({"query": "exposure type:"})
        assert reply.meta["typing"] is True

    def test_the_server_gets_the_space_that_ends_a_filter_word(
        self, server: Server
    ) -> None:
        """The server cannot tell ``type:c`` from a word that ended without it."""
        _tools().search({"query": "exposure type:c "})
        assert server.searches[-1][0] == "exposure type:c "

    def test_the_meta_of_the_server_travels(self, server: Server) -> None:
        """An editor read the lines of a result, which name no last line."""
        entry = {"path": "exposure.md", "location": {"start": 1, "end": 3}}
        server.beside = {
            "results": (server.lines,),
            "entries": (entry,),
            "note": "one source",
        }
        reply = _tools().search({"query": "exposure"})
        assert reply == server.lines
        assert reply.meta == {
            "results": (server.lines,),
            "entries": (entry,),
            "note": "one source",
            "words": ["exposure"],
        }

    def test_an_older_server_gives_no_meta(self, server: Server) -> None:
        """Such a server sends text alone, so a client reads the lines of it."""
        assert not hasattr(_tools().search({"query": "exposure"}), "meta")

    @pytest.mark.parametrize("name", ["search", "ask"])
    def test_a_path_is_refused(self, name: str, server: Server) -> None:
        text = {"search": "query", "ask": "question"}[name]
        with pytest.raises(ValueError, match=NO_PATH):
            getattr(_tools(), name)({text: "exposure", "path": "/srv/docs"})
        assert server.searches == server.calls == []

    @pytest.mark.parametrize(
        ("name", "text"), [("search", "query"), ("ask", "question")]
    )
    def test_an_empty_text_is_refused(self, name: str, text: str, server) -> None:
        with pytest.raises(ValueError, match=f"The '{text}' argument is required."):
            getattr(_tools(), name)({text: "  "})


class TestChat:
    """A chat about the tree of a server: the server searches, this machine answers."""

    def test_a_turn_is_answered_by_the_model_of_this_machine(
        self, server: Server, model: Model
    ) -> None:
        tools = _tools()
        reply = json.loads(tools.chat({"question": QUESTION}))
        assert reply["answer"] == "The exposure block runs first.[1]"
        assert reply["server"] == {"host": "docs.example.invalid", "version": "1.2.3"}
        assert len(reply["chat"]) == 12
        again = json.loads(tools.chat({"more": True, "chat": reply["chat"]}))
        assert again["chat"] == reply["chat"]

    def test_a_chat_of_the_server_is_kept_and_listed(
        self, server: Server, model: Model
    ) -> None:
        tools = _tools()
        reply = json.loads(tools.chat({"question": QUESTION}))
        listed = json.loads(tools.chats({}))
        assert [c["chat"] for c in listed["chats"]] == [reply["chat"]]
        assert [c["name"] for c in listed["commands"]] == [
            c.name for c in CHAT_COMMANDS
        ]
        full = json.loads(tools.chats({"chat": reply["chat"]}))
        assert full["turns"][0]["question"] == QUESTION

    def test_a_path_is_refused(self, server: Server, model: Model) -> None:
        with pytest.raises(ValueError, match="takes no path"):
            _tools().chat({"question": QUESTION, "path": "/srv/tree"})
        assert server.calls == []

    def test_each_source_names_a_copy_of_the_text_the_server_sent(
        self, server: Server, model: Model, tmp_path, monkeypatch
    ) -> None:
        """The page of the server asked a browser for a token, and gave 401."""
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        reply = json.loads(_tools().chat({"question": QUESTION}))
        (cited,) = reply["cited"]
        assert Path(cited["copy"]).read_text() == "Text of exposure.md."
        assert reply["citations"][0]["copy"] == cited["copy"]
        asked = json.loads(_tools().ask({"question": QUESTION}))
        assert asked["citations"][0]["copy"] == cited["copy"]

    def test_a_reply_gives_an_editor_the_same_meta_as_a_tree_here(
        self, server: Server, model: Model
    ) -> None:
        tools = _tools()
        reply = tools.chat({"question": QUESTION})
        (cited,) = [entry for entry in reply.meta["sources"] if entry["cited"]]
        # The card shows the text the server sent.
        assert cited["text"] == "Text of exposure.md."
        assert reply.meta["standing"] == "new"
        steered = tools.chat({"command": "/label spec", "chat": reply.meta["chat"]})
        assert json.loads(steered)["server"]["host"] == "docs.example.invalid"
        assert steered.meta["filters"]["label"] == ["spec"]

    def test_a_source_the_server_sent_no_text_for_names_no_copy(
        self, server: Server, model: Model, monkeypatch
    ) -> None:
        tools = _tools()
        monkeypatch.setattr(tools._remote, "text_of", lambda _chunk: None)
        reply = json.loads(tools.chat({"question": QUESTION}))
        assert "copy" not in reply["cited"][0]


class TestOpenSource:
    """An editor had only the path of a result, which is no file here."""

    GAIN = Chunk(Path("docs/gain.md"), "", "section", "markdown", "Gain", 5, 7)
    WHOLE = "# Gain\n\nIntro.\n\n## Stage\n\nThe gain runs first.\n"

    @pytest.fixture(autouse=True)
    def runtime(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    def _open(self, **call) -> dict:
        call = {"file": "docs/gain.md", "line": 5, "symbol": "Gain"} | call
        call.setdefault("last", call["line"])
        return json.loads(_tools().open_source(call))

    def test_the_whole_file_opens_with_the_lines_of_the_result(
        self, server: Server, monkeypatch
    ) -> None:
        whole = json.dumps({"path": "docs/gain.md", "text": self.WHOLE})
        monkeypatch.setattr(server, "read", lambda tool, arguments: whole)
        reply = self._open(last=7)
        copy = Path(reply.pop("file"))
        assert copy.read_text() == self.WHOLE
        assert reply == {
            "line": 5,
            "first": 5,
            "last": 7,
            "note": "",
            "document": False,
        }
        assert server.calls == []

    def test_an_older_server_gives_the_lines_of_the_result_and_says_why(
        self, server: Server, monkeypatch
    ) -> None:
        def older(tool, arguments):
            raise ChunkSourceError("The server has no read_file tool.")

        server.found["Gain"] = _found(self.GAIN)
        monkeypatch.setattr(server, "read", older)
        reply = self._open()
        assert Path(reply["file"]).read_text() == "Text of Gain."
        assert (reply["line"], reply["first"], reply["last"]) == (1, 1, 1)
        assert reply["note"] == (
            "Only lines 5-7 of gain.md open. The server has no read_file tool."
        )

    def test_a_document_opens_as_the_text_of_its_result(self, server: Server) -> None:
        page = Chunk(Path("a.pdf"), "", "page", "pdf", "Gain", 40, 60)
        server.found["how to set the gain"] = _found(page)
        query = "how to set the gain"
        reply = self._open(file="a.pdf", line=40, query=query)
        assert Path(reply["file"]).suffix == ".txt"
        assert (reply["first"], reply["last"], reply["note"]) == (1, 1, "")
        assert reply["document"] is True

    @pytest.mark.parametrize("path", ["/etc/passwd", "../x", "a|b", "`x`", "term://sh"])
    def test_a_path_the_server_does_not_give_opens_nothing(
        self, path: str, server: Server
    ) -> None:
        server.found["Gain"] = _found(self.GAIN)
        with pytest.raises(ValueError, match="The server holds no result at "):
            self._open(file=path)
        # The server decides what it serves, by the path as it gave it.
        assert server.reads == [("read_file", {"file": Path(path).as_posix()})]

    @pytest.mark.parametrize("line", [None, "5", True, 0, 1.5])
    def test_a_line_that_is_no_line_is_refused(self, line, server: Server) -> None:
        with pytest.raises(ValueError, match="'line' argument"):
            self._open(line=line)
        assert server.calls == server.reads == []

    @pytest.mark.parametrize("last", [None, "7", True, 4, 7.5])
    def test_a_last_line_that_is_no_line_is_refused(self, last, server: Server) -> None:
        with pytest.raises(ValueError, match="'last' argument"):
            self._open(last=last)
        assert server.calls == server.reads == []

    def test_a_call_needs_a_file_and_takes_no_path(self, server: Server) -> None:
        with pytest.raises(ValueError, match="'file' argument is required"):
            self._open(file=" ")
        with pytest.raises(ValueError, match=NO_PATH):
            self._open(path="/srv/docs")

    def test_a_server_that_does_not_answer_fails_the_call(
        self, server: Server, monkeypatch
    ) -> None:
        def down(*args, **named):
            raise ChunkSourceError("Cannot reach docs.example.invalid")

        monkeypatch.setattr(server, "sources", down)
        with pytest.raises(ChunkSourceError, match="Cannot reach"):
            self._open()


class TestAsk:
    def test_the_model_of_this_machine_answers(
        self, server: Server, model: Model
    ) -> None:
        reply = json.loads(_tools().ask({"question": QUESTION}))
        assert reply["covered"] is True
        assert reply["answer"] == "The exposure block runs first.[1]"
        (citation,) = reply["citations"]
        assert citation["path"] == "exposure.md"
        assert citation["url"] == "https://docs.example.invalid/tree/exposure.md"
        assert citation["type"] == "doc"
        assert reply["model"] == "writer"
        assert reply["markdown"].startswith(f"# {QUESTION}\n")
        # The model reads the text the server sent, and no file of this machine.
        assert [text for _title, text in model.read[0]] == ["Text of exposure.md."]

    def test_the_reply_names_the_server(self, server: Server, model: Model) -> None:
        reply = json.loads(_tools().ask({"question": QUESTION}))
        assert reply["server"] == {"host": "docs.example.invalid", "version": "1.2.3"}

    def test_brief_gives_the_short_answer(self, server: Server, model: Model) -> None:
        reply = json.loads(_tools().ask({"question": QUESTION, "brief": True}))
        assert reply["answer"] == "The exposure block runs first."
        assert "citations" not in reply

    def test_the_filters_and_the_turns_of_a_call_travel(
        self, server: Server, model: Model
    ) -> None:
        call = {"question": QUESTION, "ask_turns": 2, "under": "docs"}
        _tools().ask(call | {"lang": ["markdown"], "type": ["doc"]})
        assert server.calls[0] == (QUESTION, 10, ("markdown",), "docs", ("doc",))
        assert model.steps == [2]

    def test_too_many_turns_are_refused(self, server: Server, model: Model) -> None:
        with pytest.raises(ValueError, match="'ask_turns' must be from 0 to 5."):
            _tools().ask({"question": QUESTION, "ask_turns": 6})
        assert server.calls == []

    def test_no_language_model_reads_no_text_of_the_server(
        self, server: Server
    ) -> None:
        from ish.application.ports.language_model import LanguageModelError

        with pytest.raises(LanguageModelError, match="language_model"):
            _tools().ask({"question": QUESTION})
        assert server.calls == []

    def test_a_question_the_documents_do_not_cover(
        self, server: Server, monkeypatch
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Silent())
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        reply = json.loads(_tools().ask({"question": "nothing matches this"}))
        assert reply["covered"] is False
        assert reply["sources"] == []


class TestTheToolsThatRead:
    def test_list_chunks_sends_only_the_options_of_the_call(
        self, server: Server
    ) -> None:
        tools = _tools(under="src", lang=("python",))
        assert tools.list_chunks({"lang": ["markdown"], "format": "grep"}) == "read"
        assert tools.list_chunks({}) == "read"
        assert server.reads == [
            ("list_chunks", {"lang": ["markdown"], "format": "grep"}),
            ("list_chunks", {}),
        ]

    def test_list_sends_the_kind_and_the_filters_of_the_call(
        self, server: Server
    ) -> None:
        tools = _tools(under="src")
        assert tools.listing({"kind": "labels", "type": ["doc"]}) == "read"
        assert tools.listing({}) == "read"
        assert server.reads == [
            ("list", {"kind": "labels", "type": ["doc"]}),
            ("list", {"kind": ""}),
        ]

    def test_index_status_sends_nothing(self, server: Server) -> None:
        assert _tools().index_status({}) == "read"
        assert server.reads == [("index_status", {})]

    def test_complete_filter_sends_the_query(self, server: Server) -> None:
        assert _tools().complete_filter({"query": "ty"}) == "read"
        assert _tools().complete_filter({}) == "read"
        assert server.reads == [
            ("complete_filter", {"query": "ty"}),
            ("complete_filter", {"query": ""}),
        ]

    @pytest.mark.parametrize(
        "name", ["list_chunks", "listing", "index_status", "complete_filter"]
    )
    def test_a_path_is_refused(self, name: str, server: Server) -> None:
        with pytest.raises(ValueError, match=NO_PATH):
            getattr(_tools(), name)({"path": "/srv/docs", "query": "x"})
        assert server.reads == []


class TestAbout:
    """The server says what it holds, so an agent knows where to search."""

    def test_a_server_with_the_tool_gives_its_own_about(
        self, server: Server, model: Model
    ) -> None:
        told = {"about": "Board specifications", "chunks": 9, "types": {"doc": 9}}

        def read(tool, arguments):
            server.reads.append((tool, dict(arguments)))
            return json.dumps(told)

        server.read = read  # type: ignore[method-assign]
        reply = json.loads(_tools().about_tool({}))
        assert reply == {"host": "docs.example.invalid", "version": "1.2.3", **told}
        assert server.reads == [("about", {})]

    def test_an_older_server_is_counted_from_its_listings(
        self, server: Server, model: Model, monkeypatch
    ) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        listed = {
            "types": [{"name": "doc", "chunks": 40}, {"name": "code", "chunks": 0}],
            "labels": [{"name": "board", "chunks": 12}],
            "sources": [{"name": "board/FW", "labels": ["fw"], "chunks": 12}],
        }

        def read(tool, arguments):
            if tool == "about":
                raise ChunkSourceError("docs.example.invalid has no about tool. Update")
            return json.dumps({"entries": listed[arguments["kind"]]})

        server.read = read  # type: ignore[method-assign]
        tools = _tools()
        # The version is known once the first call has reached the server.
        monkeypatch.setattr(
            type(tools._remote), "version", property(lambda _s: "0.17.0")
        )
        reply = tools.about()
        assert reply["version"] == "0.17.0"
        assert reply["about"] == ""
        assert reply["types"] == {"doc": 40}
        assert reply["labels"] == {"board": 12}
        assert reply["sources"] == listed["sources"]
        assert reply["chunks"] == 40

    def test_an_older_server_with_no_sources_names_none(
        self, server: Server, model: Model
    ) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        def read(tool, arguments):
            if tool == "about":
                raise ChunkSourceError("docs.example.invalid has no about tool. Update")
            return json.dumps({"entries": []})

        server.read = read  # type: ignore[method-assign]
        assert "sources" not in _tools().about()

    def test_a_filter_travels_with_the_count(
        self, server: Server, model: Model
    ) -> None:
        def read(tool, arguments):
            server.reads.append((tool, dict(arguments)))
            return json.dumps({"about": "x", "chunks": 9})

        server.read = read  # type: ignore[method-assign]
        reply = json.loads(_tools().about_tool({"label": ["board"], "under": "docs"}))
        assert reply["chunks"] == 9
        assert server.reads == [("about", {"under": "docs", "label": ["board"]})]

    def test_an_about_with_no_filter_is_counted_from_the_listings(
        self, server: Server, model: Model
    ) -> None:
        listed = {
            "types": [{"name": "doc", "chunks": 12}],
            "labels": [{"name": "board", "chunks": 12}],
            "sources": [{"name": "firmware", "chunks": 12}],
        }

        def read(tool, arguments):
            if tool == "about":
                if arguments:
                    raise SourceTooOld("This ish cannot filter about by label.")
                return json.dumps({"about": "x", "chunks": 90, "types": {"code": 90}})
            assert arguments["label"] == ["board"]
            return json.dumps({"entries": listed[arguments["kind"]]})

        server.read = read  # type: ignore[method-assign]
        reply = _tools().about(label=("board",))
        assert (reply["about"], reply["chunks"]) == ("x", 12)
        assert reply["types"] == {"doc": 12}
        assert reply["labels"] == {"board": 12}
        assert reply["sources"] == listed["sources"]

    def test_a_server_that_fails_otherwise_says_so(
        self, server: Server, model: Model
    ) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        def read(tool, arguments):
            raise ChunkSourceError("Cannot reach docs.example.invalid")

        server.read = read  # type: ignore[method-assign]
        with pytest.raises(ChunkSourceError, match="Cannot reach"):
            _tools().about()

    def test_a_path_is_refused(self, server: Server, model: Model) -> None:
        with pytest.raises(ValueError, match="takes no path"):
            _tools().about_tool({"path": "/srv/tree"})


class TestTheNoteOfAPartialAnswer:
    """A server whose tree has no index sends a note, as a local tool gives it."""

    NOTE = "/srv/tree has no index. This answer reads the sources beside it."

    @pytest.fixture()
    def partial(self, server: Server) -> Server:
        found = _found(EXPOSURE)
        server.found[QUESTION] = Sources(found.chunks, (), self.NOTE)
        return server

    @pytest.mark.parametrize("tool", ["ask", "chat"])
    def test_the_note_of_the_server_reaches_the_reply(
        self, tool: str, partial: Server, model: Model
    ) -> None:
        reply = json.loads(getattr(_tools(), tool)({"question": QUESTION}))
        assert reply["note"] == self.NOTE

    @pytest.mark.parametrize("tool", ["ask", "chat"])
    def test_a_server_that_sends_no_note_gives_none(
        self, tool: str, server: Server, model: Model
    ) -> None:
        reply = json.loads(getattr(_tools(), tool)({"question": QUESTION}))
        assert "note" not in reply

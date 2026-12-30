"""Test the session that answers from the chunks of a server."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.answer import AnswerStep, AnswerTerm
from ish.application.ports.chunk_source import (
    ChunkSourceError,
    ChunkText,
    Found,
    Sources,
)
from ish.application.ports.language_model import (
    LanguageModelError,
    Passage,
    Reply,
    Selection,
)
from ish.domain.chunk import Chunk
from ish.domain.definition import Definition
from ish.interfaces.copies import Opening
from ish.interfaces.python import api as session_api
from ish.interfaces.python.remote import RemoteIsh
from ish.interfaces.python.session import Reach
from ish.settings import Settings


@pytest.fixture(autouse=True)
def unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer with no check of the claims and no challenge.

    The tests of this module pin how an answer searches, reads, and
    reports. The check and the challenge add turns of their own, and
    ``tests/unit/interfaces/python/test_checks.py`` covers them.
    """
    monkeypatch.setattr(session_api, "checks", lambda *args, **named: {})


URL = "https://docs.example.invalid/mcp"
QUESTION = "what runs before the gain"


def _chunk(name: str, start: int = 1) -> Chunk:
    return Chunk(Path(name), "", "section", "markdown", name, start, start + 2)


EXPOSURE = _chunk("exposure.md")
GAIN = _chunk("gain.md")
TERMS = _chunk("terms.md")


class Server:
    """A chunk source that records each call and returns what the test set."""

    host = "docs.example.invalid"
    version = "1.2.3"

    def __init__(self, found: dict[str, Sources] | None = None) -> None:
        self.found = found or {}
        self.lines = "exposure.md:1-3  section  Exposure"
        # What a newer server sends beside the lines of a search.
        self.beside: dict = {}
        self.searches: list[tuple] = []
        self.calls: list[tuple] = []
        self.reads: list[tuple] = []
        # The labels of each search and each sources call, in order.
        self.labels: list[tuple[str, ...]] = []

    def search(self, query, limit, shape, *, lang=(), under="", type=(), label=()):
        self.searches.append((query, limit, shape, tuple(lang), under, tuple(type)))
        self.labels.append(tuple(label))
        return Found(self.lines, **self.beside)

    def sources(self, query, limit, *, lang=(), under="", type=(), label=()):
        self.calls.append((query, limit, tuple(lang), under, tuple(type)))
        self.labels.append(tuple(label))
        return self.found.get(query, Sources((), ()))

    def read(self, tool, arguments):
        self.reads.append((tool, dict(arguments)))
        return "read"

    def link(self, chunk):
        return f"https://docs.example.invalid/tree/{chunk.path}"

    def credit_of(self, path):
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk):
        return getattr(self, "pages", {}).get((chunk.path, chunk.start_line), "")

    def kind_of(self, chunk):
        return "doc"


class Model:
    """A language model that records what it read and cites the first source."""

    model_name = "writer"

    def __init__(self, text: str = "The exposure block runs first.") -> None:
        self.text = text
        self.read: list[list[tuple[str, str]]] = []
        self.steps: list[int] = []
        self.follow: list[tuple[str, ...]] = []

    def _reply(self, sources, searches=()):
        self.read.append([(source.title, source.text) for source in sources])
        return Reply(
            passages=(Passage(self.text, ("1",)),), covered=True, searches=searches
        )

    def answer(self, question, sources, conversation=""):
        return self._reply(sources)

    def step(self, question, sources, searched, turns_left, conversation=""):
        self.steps.append(turns_left)
        return self._reply(sources, self.follow.pop(0) if self.follow else ())


class Silent:
    """A language model that no test may ask."""

    model_name = "silent"

    def answer(self, question, sources, conversation=""):
        raise AssertionError("the model was asked")

    step = select = answer


def _found(*chunks: Chunk, terms: tuple[Definition, ...] = ()) -> Sources:
    texts = tuple(
        ChunkText(chunk, 0.9 - n / 10, f"Text of {chunk.symbol}.")
        for n, chunk in enumerate(chunks)
    )
    return Sources(texts, terms)


@pytest.fixture()
def server(monkeypatch) -> Server:
    made = Server({QUESTION: _found(EXPOSURE, GAIN)})
    monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: made)
    return made


@pytest.fixture()
def model(monkeypatch) -> Model:
    made = Model()
    monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: made)
    monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
    return made


def _settings(**changes) -> Settings:
    return Settings(remote=URL, **changes)


class TestServer:
    def test_the_session_names_the_host_and_the_version(self, server: Server) -> None:
        remote = RemoteIsh(_settings())
        assert (remote.host, remote.version) == ("docs.example.invalid", "1.2.3")

    def test_the_source_is_built_from_the_settings(self, monkeypatch) -> None:
        seen: list[Settings] = []

        def build(settings: Settings) -> Server:
            seen.append(settings)
            return Server()

        monkeypatch.setattr(bootstrap, "build_chunk_source", build)
        settings = _settings()
        RemoteIsh(settings)
        assert seen == [settings]

    def test_a_link_and_a_type_come_from_the_server(self, server: Server) -> None:
        remote = RemoteIsh(_settings())
        assert remote.link(GAIN) == "https://docs.example.invalid/tree/gain.md"
        assert remote.kind_of(GAIN) == "doc"

    def test_a_chunk_of_the_server_keeps_the_path_it_gave(self, server) -> None:
        remote = RemoteIsh(_settings())
        assert remote.files.roots == ()
        assert remote.files.name_of(GAIN.path) is None


class TestSearch:
    def test_the_lines_of_the_server_come_back(self, server: Server) -> None:
        assert RemoteIsh(_settings()).search("exposure") == server.lines

    def test_the_limit_and_the_shape_are_those_of_the_settings(
        self, server: Server
    ) -> None:
        RemoteIsh(_settings(limit=7, format="grep")).search("exposure")
        assert server.searches == [("exposure", 7, "grep", (), "", ())]

    def test_a_limit_of_the_call_wins(self, server: Server) -> None:
        RemoteIsh(_settings(limit=7)).search("exposure", 3)
        assert server.searches[0][1] == 3

    def test_a_filter_of_the_call_travels(self, server: Server) -> None:
        remote = RemoteIsh(_settings())
        remote.search("exposure", lang=["markdown"], under="docs", type=["doc"])
        assert server.searches[0][3:] == (("markdown",), "docs", ("doc",))

    def test_a_filter_of_the_settings_stays_on_this_machine(
        self, server: Server
    ) -> None:
        # A filter in a config file is for a tree of this machine.
        settings = _settings(lang=("python",), under="src", type=("code",))
        RemoteIsh(settings).search("exposure")
        assert server.searches[0][3:] == ((), "", ())

    def test_a_label_of_the_call_travels(self, server: Server) -> None:
        RemoteIsh(_settings()).search("exposure", label=["hwe,sys", "specs"])
        assert server.labels == [("hwe,sys", "specs")]

    def test_a_label_in_the_query_travels_as_the_argument(self, server: Server) -> None:
        """The check that the server reads a label sees one typed in the query."""
        RemoteIsh(_settings()).search("label:hwe exposure", label=["sys"])
        assert server.searches[0][0] == "label:hwe exposure"
        assert server.labels == [("sys", "hwe")]

    def test_a_label_of_the_settings_stays_on_this_machine(
        self, server: Server
    ) -> None:
        RemoteIsh(_settings(label=("hwe",))).search("exposure")
        assert server.labels == [()]


class TestFind:
    def test_the_chunks_of_the_server_come_back_ranked(self, server: Server) -> None:
        server.found["exposure"] = _found(EXPOSURE, GAIN)
        found = RemoteIsh(_settings(limit=7)).find("exposure")
        assert [m.chunk for m in found] == [EXPOSURE, GAIN]
        assert server.calls == [("exposure", 7, (), "", ())]

    def test_a_limit_of_the_call_wins(self, server: Server) -> None:
        RemoteIsh(_settings(limit=7)).find("exposure", 3)
        assert server.calls[0][1] == 3

    def test_a_label_in_the_query_travels_as_the_argument(self, server: Server) -> None:
        RemoteIsh(_settings()).find("label:hwe exposure")
        assert server.labels == [("hwe",)]

    def test_the_text_of_a_result_shows_with_no_second_request(
        self, server: Server
    ) -> None:
        server.found["exposure"] = _found(EXPOSURE)
        remote = RemoteIsh(_settings())
        remote.find("exposure")
        assert remote.text_of(EXPOSURE) == "Text of exposure.md."
        assert len(server.calls) == 1

    def test_the_next_find_forgets_the_texts_before_it(self, server: Server) -> None:
        server.found["exposure"] = _found(EXPOSURE)
        remote = RemoteIsh(_settings())
        remote.find("exposure")
        remote.find("gain")
        assert remote.text_of(EXPOSURE) is None


class TestAsk:
    def test_the_model_reads_the_text_the_server_sent(
        self, server: Server, model: Model
    ) -> None:
        answer = RemoteIsh(_settings()).ask(QUESTION)
        assert answer.covered
        assert answer.sources == (EXPOSURE, GAIN)
        assert [text for _, text in model.read[0]] == [
            "Text of exposure.md.",
            "Text of gain.md.",
        ]

    def test_the_model_reads_no_file_of_this_machine(
        self, server: Server, model: Model, tmp_path, monkeypatch
    ) -> None:
        # A file of this machine at the path the server names is not the source.
        (tmp_path / "exposure.md").write_text("one\ntwo\nthree\n")
        monkeypatch.chdir(tmp_path)
        RemoteIsh(_settings()).ask(QUESTION)
        assert model.read[0][0][1] == "Text of exposure.md."

    def test_the_first_search_asks_for_the_answer_limit(
        self, server: Server, model: Model
    ) -> None:
        RemoteIsh(_settings()).ask(QUESTION)
        assert server.calls == [(QUESTION, Settings().ask_chunks, (), "", ())]

    def test_a_filter_of_the_call_travels(self, server: Server, model: Model) -> None:
        remote = RemoteIsh(_settings(lang=("python",)))
        remote.ask(QUESTION, lang=["markdown"], under="docs", type=["doc"])
        assert server.calls[0][2:] == (("markdown",), "docs", ("doc",))

    def test_a_label_in_the_question_travels_as_the_argument(
        self, server: Server, model: Model
    ) -> None:
        RemoteIsh(_settings()).ask(f"label:hwe {QUESTION}")
        assert server.labels[0] == ("hwe",)

    def test_a_search_that_finds_nothing_asks_no_model(
        self, server: Server, monkeypatch
    ) -> None:
        silent = Silent()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: silent)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: silent)
        answer = RemoteIsh(_settings(ask_turns=3)).ask("nothing matches this")
        assert not answer.covered
        assert answer.sources == ()

    def test_each_step_reaches_the_caller(self, server: Server, model: Model) -> None:
        steps: list[AnswerStep] = []
        RemoteIsh(_settings()).ask(QUESTION, on_step=steps.append)
        assert [step.stage for step in steps] == ["searching", "reading", "writing"]

    def test_brief_builds_the_brief_model(self, server: Server, monkeypatch) -> None:
        built: list[bool] = []

        def build(settings: Settings, *, brief: bool = False) -> Model:
            built.append(brief)
            return Model()

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        remote = RemoteIsh(_settings())
        remote.ask(QUESTION, brief=True)
        remote.ask(QUESTION, brief=True)
        remote.ask(QUESTION)
        # One model for each kind of answer, however many questions.
        assert built == [True, False]


class TestModelPolicy:
    """The settings of this machine decide which model reads the text."""

    def test_no_model_set_refuses_before_any_request(self, server: Server) -> None:
        with pytest.raises(LanguageModelError, match="language_model"):
            RemoteIsh(_settings()).ask(QUESTION)
        assert server.calls == []

    def test_a_model_that_is_not_allowed_refuses_before_any_request(
        self, server: Server
    ) -> None:
        settings = _settings(language_model="claude-cli")
        with pytest.raises(LanguageModelError, match="allowed_language_models"):
            RemoteIsh(settings).ask(QUESTION)
        assert server.calls == []

    def test_a_rerank_model_that_is_not_allowed_refuses_before_any_request(
        self, server: Server, monkeypatch
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Model())
        settings = _settings(language_model="claude-cli", rerank_model="small")
        with pytest.raises(LanguageModelError, match="allowed_language_models"):
            RemoteIsh(settings).ask(QUESTION)
        assert server.calls == []


class TestRerank:
    class Chooser:
        model_name = "chooser"

        def __init__(self) -> None:
            self.seen: list[tuple[int, int]] = []

        def select(self, question, candidates, limit):
            self.seen.append((len(candidates), limit))
            return Selection(ids=("2",))

    @pytest.fixture()
    def chooser(self, monkeypatch, model: Model) -> "TestRerank.Chooser":
        made = self.Chooser()
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: made)
        return made

    def test_the_rerank_runs_on_this_machine(
        self, server: Server, model: Model, chooser
    ) -> None:
        answer = RemoteIsh(_settings(rerank_candidates=40)).ask(QUESTION)
        assert chooser.seen == [(2, Settings().ask_chunks)]
        assert answer.sources == (GAIN,)
        assert answer.rerank_model == "chooser"

    def test_the_search_asks_for_the_rerank_candidates(
        self, server: Server, model: Model, chooser
    ) -> None:
        RemoteIsh(_settings(rerank_candidates=40)).ask(QUESTION)
        assert server.calls[0][1] == 40

    def test_the_reranker_is_built_once(
        self, server: Server, model: Model, monkeypatch
    ) -> None:
        built: list[int] = []
        # A session with no rerank model does not look for one again.
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: built.append(1))
        remote = RemoteIsh(_settings())
        remote.ask(QUESTION)
        remote.ask(QUESTION)
        assert built == [1]


class TestFollowUp:
    def test_a_follow_up_search_goes_to_the_server(
        self, server: Server, model: Model
    ) -> None:
        server.found["analog gain"] = _found(TERMS)
        model.follow = [("analog gain",)]
        answer = RemoteIsh(_settings(ask_turns=2)).ask(QUESTION, under="docs")
        assert [call[0] for call in server.calls] == [QUESTION, "analog gain"]
        # The filter of the call narrows the follow-up search as well.
        assert [call[3] for call in server.calls] == ["docs", "docs"]
        assert answer.searches == ("analog gain",)
        assert answer.sources == (EXPOSURE, GAIN, TERMS)
        assert model.read[1][2] == ("doc: terms.md:1-3 terms.md", "Text of terms.md.")

    def test_the_turns_of_the_settings_reach_the_model(
        self, server: Server, model: Model
    ) -> None:
        RemoteIsh(_settings(ask_turns=2)).ask(QUESTION)
        assert model.steps == [2]

    def test_the_turns_of_a_question_win(self, server: Server, model: Model) -> None:
        remote = RemoteIsh(_settings(ask_turns=2))
        remote.ask(QUESTION, turns=4)
        remote.ask(QUESTION, turns=0)
        assert model.steps == [4]
        assert len(model.read) == 2


class TestTerms:
    def test_a_term_of_the_server_names_an_acronym_of_the_answer(
        self, server: Server, monkeypatch
    ) -> None:
        # No text the client read spells out AE. The server found it in its tree.
        term = Definition("AE", "Auto Exposure", TERMS)
        server.found[QUESTION] = _found(EXPOSURE, terms=(term,))
        model = Model("The AE block runs first.")
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        answer = RemoteIsh(_settings()).ask(QUESTION)
        assert answer.terms == (AnswerTerm("AE", "Auto Exposure", (TERMS,)),)

    def test_an_acronym_no_text_spells_out_gets_no_meaning(
        self, server: Server, monkeypatch
    ) -> None:
        model = Model("The AGC block runs first.")
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        assert RemoteIsh(_settings()).ask(QUESTION).terms == ()


class TestRead:
    def test_a_read_goes_to_the_server_as_given(self, server: Server) -> None:
        assert RemoteIsh(_settings()).read("index_status", {}) == "read"
        assert server.reads == [("index_status", {})]

    def test_a_listing_sends_the_kind_and_only_the_given_filters(
        self, server: Server
    ) -> None:
        remote = RemoteIsh(_settings(under="src"))
        assert remote.listing("labels", type=("doc",), label=("hw",)) == "read"
        assert remote.listing("types") == "read"
        assert server.reads == [
            ("list", {"kind": "labels", "type": ["doc"], "label": ["hw"]}),
            ("list", {"kind": "types"}),
        ]

    def test_the_entries_of_a_listing_come_from_its_json(
        self, server: Server, monkeypatch
    ) -> None:
        entries = [{"name": "doc", "chunks": 3}]
        reply = '{"kind": "types", "entries": [{"name": "doc", "chunks": 3}]}'
        monkeypatch.setattr(server, "read", lambda tool, arguments: reply)
        assert RemoteIsh(_settings(under="src")).entries("types") == entries

    @pytest.mark.parametrize(
        "reply",
        [
            "junk",
            "[" * 200_000,
            "[]",
            "{}",
            '{"entries": "junk"}',
            '{"entries": ["junk"]}',
            '{"entries": [{"chunks": 3}]}',
            '{"entries": [{"name": "doc", "chunks": "3"}]}',
        ],
    )
    def test_a_listing_in_the_wrong_shape_says_so(
        self, server: Server, monkeypatch, reply: str
    ) -> None:
        """Such a listing gave the words of an error of Python."""
        monkeypatch.setattr(server, "read", lambda tool, arguments: reply)
        remote = RemoteIsh(_settings())
        with pytest.raises(ChunkSourceError) as failure:
            remote.entries("types")
        assert str(failure.value) == (
            f"{remote.host} sent a reply that ish does not understand."
        )

    def test_what_a_server_holds_is_a_json_object(
        self, server: Server, monkeypatch
    ) -> None:
        monkeypatch.setattr(server, "read", lambda tool, arguments: '{"about": "x"}')
        assert RemoteIsh(_settings()).about() == {"about": "x"}
        monkeypatch.setattr(server, "read", lambda tool, arguments: '"junk"')
        with pytest.raises(ChunkSourceError, match="ish does not understand"):
            RemoteIsh(_settings()).about()


class TestAChatReading:
    """A chat reads the server through the same reading as a local chat."""

    def test_the_queries_go_to_the_server_and_a_carried_chunk_keeps_its_text(
        self, server: Server, model: Model
    ) -> None:
        from ish.application.chat import Reading

        server.found["first"] = _found(EXPOSURE)
        server.found["second"] = _found(GAIN)
        remote = RemoteIsh(_settings())
        remote.ask("first")
        model.read.clear()
        remote.ask(
            "the history", reading=Reading(("second", "first second"), (EXPOSURE,))
        )
        assert [call[0] for call in server.calls] == ["first", "second", "first second"]
        # The carried chunk reads the text the server sent for it before.
        assert "Text of exposure.md." in [text for _title, text in model.read[0]]

    def test_each_chat_keeps_the_texts_of_its_own_answer(
        self, server: Server, model: Model
    ) -> None:
        """An answer of one chat dropped the text that a pin of another reads."""
        from ish.application.chat import Reading

        server.found["first"] = _found(EXPOSURE)
        server.found["second"] = _found(GAIN)
        remote = RemoteIsh(_settings())
        remote.ask("first", reading=Reading(("first",), chat="a"))
        remote.ask("second", reading=Reading(("second",), chat="b"))
        model.read.clear()
        remote.ask("second", reading=Reading(("second",), pinned=(EXPOSURE,), chat="a"))
        assert "Text of exposure.md." in [text for _title, text in model.read[0]]

    def test_an_answer_that_fails_keeps_the_texts_of_its_chat(
        self, server: Server, model: Model, monkeypatch
    ) -> None:
        """A failed answer lost the texts that the pins of its chat read."""
        from ish.application import asking
        from ish.application.chat import Reading

        server.found["first"] = _found(EXPOSURE)
        remote = RemoteIsh(_settings())
        remote.ask("first", reading=Reading(("first",), chat="a"))

        def broken(*args, **kwargs):
            raise RuntimeError("the model is gone")

        real = asking.ask
        monkeypatch.setattr(asking, "ask", broken)
        with pytest.raises(RuntimeError):
            remote.ask("first", reading=Reading(("first",), chat="a"))
        monkeypatch.setattr(asking, "ask", real)
        assert set(remote._chats["a"]) == {EXPOSURE}

    def test_the_texts_of_the_chats_answered_longest_ago_go(
        self, server: Server, model: Model, monkeypatch
    ) -> None:
        from ish.application.chat import Reading
        from ish.interfaces.python import remote as module

        monkeypatch.setattr(module, "KEPT_CHATS", 2)
        server.found["first"] = _found(EXPOSURE)
        remote = RemoteIsh(_settings())
        for chat in ("a", "b", "c"):
            remote.ask("first", reading=Reading(("first",), chat=chat))
        assert list(remote._chats) == ["b", "c"]

    def test_only_reads_the_chunks_the_server_sent_before(
        self, server: Server, model: Model
    ) -> None:
        from ish.application.chat import Reading

        remote = RemoteIsh(_settings())
        first = remote.ask(QUESTION)
        calls = len(server.calls)
        remote.ask("why", reading=Reading(only=first.sources))
        assert len(server.calls) == calls
        assert [text for _title, text in model.read[-1]] == [
            "Text of exposure.md.",
            "Text of gain.md.",
        ]

    def test_prepare_builds_the_model_and_reads_no_text(self, server: Server) -> None:
        from ish.application.ports.language_model import LanguageModelError

        with pytest.raises(LanguageModelError):
            RemoteIsh(_settings()).prepare()
        assert server.calls == []


class TestAChatChoosesAModel:
    """/model of a chat of a server picks a model of this machine, as here."""

    def test_the_rerank_model_is_a_choice_and_writes_the_answer(
        self, server: Server, monkeypatch
    ) -> None:
        from ish.application.chat import Reading

        built: list[str] = []

        def build(settings, **_):
            made = Model()
            made.model_name = settings.answer_model or "writer"
            built.append(made.model_name)
            return made

        rerank = TestRerank.Chooser()
        rerank.model_name = "cheap"
        monkeypatch.setattr(bootstrap, "build_language_model", build)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: rerank)
        remote = RemoteIsh(_settings())
        assert remote.models() == ("writer", "cheap")
        answer = remote.ask(QUESTION, reading=Reading((QUESTION,), model="cheap"))
        remote.ask(QUESTION, reading=Reading((QUESTION,), model="cheap"))
        assert answer.model == "cheap"
        # Each model is built once, and only a model the settings name.
        assert built == ["writer", "cheap"]
        with pytest.raises(LanguageModelError, match="Choose one of: writer, cheap"):
            remote.ask(QUESTION, reading=Reading((QUESTION,), model="other"))


class TestTheTextsKeptAreThoseOfTheLastAnswer:
    """A server over MCP runs for days, so the texts kept do not grow."""

    def test_the_texts_of_an_earlier_answer_are_let_go(
        self, server: Server, model: Model
    ) -> None:
        server.found["first"] = _found(EXPOSURE)
        server.found["second"] = _found(GAIN)
        remote = RemoteIsh(_settings())
        remote.ask("first")
        assert set(remote._texts) == {EXPOSURE}
        remote.ask("second")
        assert set(remote._texts) == {GAIN}
        assert remote.text_of(GAIN) == remote._texts[GAIN]
        assert remote.text_of(EXPOSURE) is None


class TestQueryFor:
    def test_the_model_of_this_machine_writes_it(
        self, server: Server, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import Query

        class Writer:
            model_name = "writer"

            def query(self, question, history):
                return Query(f"written: {question}")

        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Writer())
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        assert RemoteIsh(_settings()).query_for("and it?", "Q: a") == "written: and it?"
        # Writing a query asks the server nothing.
        assert server.calls == []

    def test_the_rerank_model_of_this_machine_writes_a_title(
        self, server: Server, monkeypatch
    ) -> None:
        from ish.application.answer import Answer
        from ish.application.chat import Turn
        from ish.application.ports.language_model import Title

        class Writer:
            model_name = "writer"

            def title(self, turn):
                return Title("Exposure control")

        turn = Turn("why?", Answer(parts=(), covered=False, sources=()), "why?", True)
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Writer())
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: Writer())
        remote = RemoteIsh(_settings())
        remote.prepare(brief=True)
        assert remote.title(turn) == "Exposure control"
        assert list(remote._models) == [True]
        assert server.calls == []


class TestTheNoteOfAServer:
    """The note of a partial answer travels with the answer, not the session."""

    NOTE = "/srv/tree has no index. This answer reads the sources beside it."
    OTHER = "the other question"

    @pytest.fixture()
    def two(self, server: Server) -> Server:
        found = _found(EXPOSURE)
        server.found[QUESTION] = Sources(found.chunks, (), self.NOTE)
        server.found[self.OTHER] = _found(EXPOSURE)
        return server

    @pytest.mark.parametrize("first", [QUESTION, "the other question"])
    def test_each_answer_carries_its_own_note(
        self, first: str, two: Server, model: Model
    ) -> None:
        remote = RemoteIsh(_settings())
        order = [first, *({QUESTION, self.OTHER} - {first})]
        notes = {question: remote.ask(question).note for question in order}
        assert notes == {QUESTION: self.NOTE, self.OTHER: None}

    def test_the_reach_of_a_server_stays_full(self, two: Server, model: Model) -> None:
        remote = RemoteIsh(_settings())
        remote.ask(QUESTION)
        assert remote.reach() == Reach()


class TestASourceOfAServerOpensItsWholeFile:
    """A source of a server opened as a copy of the text of its chunk alone.

    A person who opens a source wants the whole file around it, at the
    line. The server gives a file its index holds through ``read_file``.
    """

    WHOLE = "# Gain\n\nIntro.\n\n## Stage\n\nThe gain runs after the exposure.\n"
    STAGE = _chunk("docs/gain.md", 5)

    @pytest.fixture(autouse=True)
    def runtime(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    def _reading(self, server: Server, reply: str | Exception) -> list[tuple]:
        asked: list[tuple] = []

        def read(tool, arguments):
            asked.append((tool, dict(arguments)))
            if isinstance(reply, Exception):
                raise reply
            return reply

        server.read = read  # type: ignore[method-assign]
        return asked

    def test_the_whole_file_opens_at_the_line_of_the_chunk(
        self, server: Server
    ) -> None:
        reply = json.dumps({"path": "docs/gain.md", "text": self.WHOLE})
        asked = self._reading(server, reply)
        found = RemoteIsh(_settings()).opening(self.STAGE, "## Stage\n")
        assert asked == [("read_file", {"file": "docs/gain.md"})]
        assert found.file is not None
        assert found.file.read_text() == self.WHOLE
        assert (found.line, found.note) == (5, "")
        assert found.file.suffix == ".md"

    def test_an_older_server_opens_the_chunk_and_says_why(self, server: Server) -> None:
        older = (
            "docs.example.invalid runs ish 0.22.1, which has no read_file tool. "
            "Update ish on the server."
        )
        self._reading(server, ChunkSourceError(older))
        found = RemoteIsh(_settings()).opening(self.STAGE, "## Stage\n")
        assert found.file is not None
        assert found.file.read_text() == "## Stage\n"
        assert found.line == 1
        assert found.note == f"Only lines 5-7 of gain.md open. {older}"

    def test_a_refusal_of_the_server_opens_the_chunk_and_says_why(
        self, server: Server
    ) -> None:
        """A file over the limit, or one the index does not hold."""
        refusal = "docs/gain.md holds 9,000,000 bytes, more than the 4,194,304"
        self._reading(server, ChunkSourceError(refusal))
        found = RemoteIsh(_settings()).opening(self.STAGE, "## Stage\n")
        assert found.note.endswith(refusal)
        assert found.file is not None and found.file.read_text() == "## Stage\n"

    @pytest.mark.parametrize(
        "reply",
        ["no json", "{}", "[]", '{"text": null}', "[" * 200_000],
        ids=["text", "object", "list", "null", "deep"],
    )
    def test_a_reply_in_another_shape_opens_the_chunk(
        self, server: Server, reply: str
    ) -> None:
        self._reading(server, reply)
        found = RemoteIsh(_settings()).opening(self.STAGE, "## Stage\n")
        assert found.note.endswith(
            "docs.example.invalid answered read_file in a shape this ish cannot read."
        )

    def test_a_kept_source_opens_its_whole_file(self, server: Server) -> None:
        from ish.interfaces.conversation import kept_opening, read_kept

        server.found["Stage"] = _found(self.STAGE)
        self._reading(server, json.dumps({"path": "x", "text": self.WHOLE}))
        remote = RemoteIsh(_settings())
        kept = Chunk(self.STAGE.path, "", "", "", "Stage", 5, 7)
        found = kept_opening(remote, read_kept(remote, kept, since=0.0))
        assert found.file is not None
        assert found.file.read_text() == self.WHOLE
        assert found.line == 5

    def test_a_result_opens_from_its_path_and_its_first_line(
        self, server: Server
    ) -> None:
        """A search found the file again, and lost a result past its page.

        22 of 291 results of one repository then gave a message that the
        server held no such result. The path is enough for a whole file.
        """
        asked = self._reading(server, json.dumps({"path": "x", "text": self.WHOLE}))
        path = Path("docs/gain.md")
        remote = RemoteIsh(_settings())
        found = remote.open_at(path, 5, "Stage", last=7, query="the gain")
        assert asked == [("read_file", {"file": "docs/gain.md"})]
        assert found.file is not None
        assert found.file.read_text() == self.WHOLE
        assert (found.line, found.lines) == (5, (5, 7))
        assert server.calls == []
        # With no last line, the first line alone stands for the result.
        assert remote.open_at(path, 5).lines == (5, 5)

    @pytest.mark.parametrize(
        ("symbol", "text"), [("two", "Text of two."), ("", "Text of one.")]
    )
    def test_a_name_tells_two_results_of_one_line_apart(
        self, server: Server, symbol: str, text: str
    ) -> None:
        both = [
            Chunk(Path("a.c"), "", "function", "cpp", name, 3, 3)
            for name in ("one", "two")
        ]
        server.found[symbol or "a.c"] = _found(*both)
        self._reading(server, ChunkSourceError("no file"))
        found = RemoteIsh(_settings()).open_at(Path("a.c"), 3, symbol)
        assert found.file is not None
        assert found.file.read_text() == text
        assert found.note == "Only lines 3-3 of a.c open. no file"

    def test_a_result_the_server_does_not_hold_opens_nothing(
        self, server: Server
    ) -> None:
        server.found["Stage"] = _found(self.STAGE, _chunk("other.md", 9))
        asked = self._reading(server, "")
        found = RemoteIsh(_settings()).open_at(Path("docs/gain.md"), 9, "Stage")
        assert found.file is None
        assert found.missing == (
            "The server holds no result at docs/gain.md:9 now. docs.example.invalid "
            "answered read_file in a shape this ish cannot read."
        )
        assert asked == [("read_file", {"file": "docs/gain.md"})]

    def _pages(self, server: Server, count: int) -> list[int]:
        """Let *server* give the first chunks of a book of *count* pages."""
        limits: list[int] = []
        pages = [
            Chunk(Path("a.pdf"), "", "page", "pdf", f"p{n}", n, n)
            for n in range(1, count + 1)
        ]

        def sources(query, limit, **filters):
            limits.append(limit)
            server.calls.append((query, filters))
            return _found(*pages[:limit])

        server.sources = sources  # type: ignore[method-assign]
        self._reading(server, ChunkSourceError("a.pdf is a document."))
        return limits

    def test_a_result_of_a_document_past_the_first_page_opens(
        self, server: Server
    ) -> None:
        """The server gives no whole document, so the text of its chunk opens."""
        limits = self._pages(server, 120)
        found = RemoteIsh(_settings()).open_at(
            Path("a.pdf"), 90, "p90", query="the watchdog type:doc lang:pdf"
        )
        assert found.document
        assert found.file is not None
        assert found.file.read_text() == "Text of p90."
        assert limits == [50, 200]
        # The search that gave the result finds it again in its file.
        words, filters = server.calls[-1]
        assert words == "the watchdog"
        assert (tuple(filters["type"]), tuple(filters["lang"])) == (("doc",), ("pdf",))
        assert filters["under"] == "a.pdf"

    def test_a_result_past_the_bound_of_the_server_is_not_called_gone(
        self, server: Server
    ) -> None:
        """A message said that the server held no result, and it did."""
        limits = self._pages(server, 300)
        remote = RemoteIsh(_settings())
        found = remote.open_at(Path("a.pdf"), 290, "p290")
        assert found.file is None
        assert found.missing == (
            "ish found no result at a.pdf:290 among the 200 results of this file "
            "that the server sent. The file can hold more. a.pdf is a document."
        )
        assert limits == [50, 200]
        # A kept source of the same file gets the same care.
        kept = Chunk(Path("a.pdf"), "", "", "", "p290", 290, 290)
        assert remote.reread(kept).reason == (
            "ish found no lines 290-290 of a.pdf among the 200 results of this "
            "file that the server sent. The file can hold more."
        )

    def test_one_path_on_two_servers_opens_two_copies(self, server: Server) -> None:
        """A list of one server showed the text of the other one."""
        copies = []
        for host in ("one", "two"):
            reply = json.dumps({"path": "x", "text": f"text of {host}\n"})
            self._reading(server, reply)
            url = f"https://{host}.example.invalid/mcp"
            remote = RemoteIsh(replace(_settings(), remote=url))
            copies.append(remote.open_at(Path("docs/gain.md"), 5).file)
        assert copies[0] != copies[1]
        assert [copy.read_text() for copy in copies] == [
            "text of one\n",
            "text of two\n",
        ]
        assert "example" not in copies[0].name


class TestTheWholeFileOfAChunkOfAServer:
    """The window shows the whole text that the server gives, as Open reads it."""

    def test_the_server_gives_the_whole_text(self, server: Server) -> None:
        asked: list[tuple] = []

        def read(tool, arguments):
            asked.append((tool, dict(arguments)))
            return json.dumps({"path": "docs/gain.md", "text": "# Gain\n"})

        server.read = read  # type: ignore[method-assign]
        found = RemoteIsh(_settings()).whole(_chunk("docs/gain.md", 1))
        assert found.text == "# Gain\n"
        assert asked == [("read_file", {"file": "docs/gain.md"})]

    def test_a_document_is_not_asked_for(self, server: Server) -> None:
        deck = Chunk(Path("docs/deck.pdf"), "", "page", "pdf", "p1", 1, 1)
        found = RemoteIsh(_settings()).whole(deck)
        assert found.text is None
        assert found.document
        assert found.reason == "docs/deck.pdf is a document that is not text."


class TestTheCreditOfAServer:
    def test_a_whole_file_and_a_chunk_each_give_it(self, server: Server) -> None:
        remote = RemoteIsh(_settings())
        page = Path("docs/gain.md")
        assert remote.credit_of(page) == ""
        server.credits = {page: "Example Wiki"}
        assert remote.credit_of(page) == "Example Wiki"
        server.credits = {}
        server.read = lambda tool, given: json.dumps({"text": "x", "credit": "A\nB"})
        assert remote.whole(replace(GAIN, path=page)).credit == "A B"
        assert remote.credit_of(page) == "A B"

    def test_each_listing_cleans_it_and_keeps_the_rest(self, server: Server) -> None:
        entry = {"name": "wiki", "chunks": 1}
        listed = [entry | {"credit": "A\x1b"}, entry]
        clean = [entry | {"credit": "A\ufffd"}, entry]
        told = {"entries": listed, "sources": listed, "note": "x"}
        server.read = lambda tool, given: json.dumps(told)
        remote = RemoteIsh(_settings())
        assert remote.entries("sources") == clean
        assert json.loads(remote.listing("sources")) == told | {"entries": clean}
        assert remote.about() == told | {"sources": clean}

    def test_a_listing_with_no_credit_stays_as_the_server_wrote_it(
        self, server: Server
    ) -> None:
        for reply in ('{"entries":  [{"name": "a"}]}', "no JSON", '"credit"', "[]"):
            server.read = lambda tool, given, reply=reply: reply
            assert RemoteIsh(_settings()).listing("sources") == reply

    @pytest.mark.parametrize("sources", [7, ["credit"], None])
    def test_an_about_of_another_shape_stays(self, server: Server, sources) -> None:
        told = {"about": "x", "sources": sources}
        server.read = lambda tool, given: json.dumps(told)
        assert RemoteIsh(_settings()).about() == told


class TestAWebPageOfAServer:
    """A server says that the original of a file is a web page."""

    PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345"
    TEXT = "# Boot\n\nHold the button.\n"

    @pytest.fixture()
    def pages(self, server: Server, tmp_path: Path, monkeypatch) -> Server:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        server.pages = {(GAIN.path, 1): self.PAGE}
        return server

    def test_the_page_opens_and_the_server_sends_no_file(self, pages: Server) -> None:
        remote = RemoteIsh(_settings())
        assert remote.page_of(GAIN) == self.PAGE
        assert remote.opening(GAIN, "sent") == Opening(address=self.PAGE)
        assert pages.reads == []
        # An editor client previews the text, so a copy of the chunk still comes.
        part = remote.part(replace(GAIN, text="Hold the button."))
        assert part.file is not None
        assert (part.address, part.file.read_text()) == ("", "Hold the button.")

    def test_a_page_of_an_older_server_opens_a_copy(self, pages: Server) -> None:
        """The link of a result names a page that asks for the token of the user."""
        pages.pages = {}
        pages.read = lambda tool, given: json.dumps({"text": self.TEXT})
        remote = RemoteIsh(_settings())
        found = remote.opening(GAIN)
        assert remote.link(GAIN).startswith("https://")
        assert found.address == ""
        assert found.file is not None
        assert found.file.read_text() == self.TEXT

    def test_a_result_opens_a_copy_with_the_page_beside_it(self, pages: Server) -> None:
        """``open_source`` serves the preview of an editor too, which needs the text."""
        pages.pages = {}
        sent = {"text": self.TEXT, "page": self.PAGE}
        pages.read = lambda tool, given: json.dumps(sent)
        remote = RemoteIsh(_settings())
        found = remote.open_at(GAIN.path, 1)
        assert found.file is not None
        assert found.file.read_text() == self.TEXT
        assert remote.page_of(GAIN) == self.PAGE
        assert remote.whole(GAIN).page == self.PAGE

    def test_the_page_of_a_result_comes_before_the_page_of_its_file(
        self, pages: Server
    ) -> None:
        """The address can name the lines, so each result opens at its own place."""
        pages.pages = {(GAIN.path, 5): f"{self.PAGE}#L5"}
        sent = {"text": self.TEXT, "page": f"{self.PAGE}#L1"}
        pages.read = lambda tool, given: json.dumps(sent)
        remote = RemoteIsh(_settings())
        later = replace(GAIN, start_line=9)
        assert remote.page_of(later) == ""
        assert remote.whole(GAIN).page == f"{self.PAGE}#L1"
        assert remote.page_of(replace(GAIN, start_line=5)) == f"{self.PAGE}#L5"
        assert remote.page_of(later) == f"{self.PAGE}#L1"

    @pytest.mark.parametrize("page", ["calc:///x", 7, None])
    def test_a_page_that_no_browser_opens_is_none(self, pages: Server, page) -> None:
        pages.pages = {}
        pages.read = lambda tool, given: json.dumps({"text": "x", "page": page})
        remote = RemoteIsh(_settings())
        assert remote.whole(GAIN).page == ""
        assert remote.page_of(GAIN) == ""

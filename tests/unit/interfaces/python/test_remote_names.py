"""Test that an answer from a server reads the lines around a name of its question."""

from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.chat import Reading
from ish.application.ports.chunk_source import ChunkText, Sources
from ish.application.ports.language_model import Selection
from ish.domain.chunk import Chunk
from ish.interfaces.python import api as session_api
from ish.interfaces.python.remote import RemoteIsh
from tests.unit.interfaces.python.test_remote import (
    Model,
    Server,
    _settings,
)


class Chooser:
    """A rerank model that chooses the second source, and keeps each title."""

    model_name = "chooser"

    def __init__(self) -> None:
        self.titles: list[list[str]] = []

    def select(self, question, candidates, limit):
        self.titles.append([source.title for source in candidates])
        return Selection(ids=("2",))


QUESTION = "what is the reset value of PUMP_MAX?"
GUIDE = Chunk(Path("guide.md"), "", "section", "markdown", "Guide", 1, 9)
USE = Chunk(Path("use.c"), "", "function", "c", "start", 1, 9)
TABLE = Chunk(Path("gen/map.inc"), "", "lines", "", "PUMP_MAX", 30, 54)


class Naming(Server):
    """A server that gives an excerpt to each call that asks for some."""

    def __init__(self) -> None:
        super().__init__()
        self.wanted: list[tuple[str, tuple[str, ...], str, int]] = []
        self.results = (
            ChunkText(GUIDE, 0.9, "How to start."),
            ChunkText(USE, 0.8, "speed = pump_max;"),
        )

    def sources(self, query, limit, *, excerpts=0, **narrowing):
        super().sources(query, limit, **narrowing)
        kinds = tuple(narrowing.get("type", ()))
        self.wanted.append((query, kinds, narrowing.get("under", ""), excerpts))
        near = (ChunkText(TABLE, 0.0, "PUMP_MAX 0x28"),) if excerpts else ()
        return Sources(self.results[:limit], (), excerpts=near)


@pytest.fixture()
def server(monkeypatch: pytest.MonkeyPatch) -> Naming:
    monkeypatch.setattr(session_api, "checks", lambda *args, **named: {})
    made = Naming()
    monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: made)
    return made


@pytest.fixture()
def model(monkeypatch: pytest.MonkeyPatch) -> Model:
    made = Model()
    monkeypatch.setattr(bootstrap, "build_language_model", lambda *a, **k: made)
    monkeypatch.setattr(bootstrap, "build_reranker", lambda *a, **k: None)
    return made


class TestAnAnswerAboutAName:
    def test_the_model_reads_the_excerpt_and_cites_it(
        self, server: Naming, model: Model
    ) -> None:
        answer = RemoteIsh(_settings()).ask(QUESTION)
        assert answer.sources == (GUIDE, TABLE, USE)
        assert [text for _title, text in model.read[0]] == [
            "How to start.",
            "PUMP_MAX 0x28",
            "speed = pump_max;",
        ]

    def test_a_title_for_the_answer_does_not_change_with_the_question(
        self, server: Naming, model: Model
    ) -> None:
        """A model that resumes a session starts again when a title differs."""
        model.follow = [("PUMP_MAX table",)]
        RemoteIsh(_settings(ask_turns=1)).ask("how fast is it")
        first, second = ([title for title, _text in read] for read in model.read)
        assert set(first) < set(second)
        assert not [title for title in second if "holds" in title]

    def test_a_name_is_looked_for_once_in_one_answer(
        self, server: Naming, model: Model
    ) -> None:
        """Each grep takes seconds, and the model read its lines before."""
        model.follow = [("PUMP_MAX table", "PUMP_LOW and PUMP_MAX")]
        RemoteIsh(_settings(ask_turns=1)).ask(QUESTION)
        assert [(query, count) for query, _k, _u, count in server.wanted] == [
            (QUESTION, 4),
            ("PUMP_MAX table", 0),
            ("PUMP_LOW and PUMP_MAX", 4),
        ]

    def test_the_reason_is_the_name_and_no_score(
        self, server: Naming, model: Model
    ) -> None:
        answer = RemoteIsh(_settings()).ask(QUESTION)
        assert [(r.chunk, r.score, r.slot) for r in answer.reasons] == [
            (GUIDE, 0.9, "overall"),
            (TABLE, None, "exact name"),
            (USE, 0.8, "overall"),
        ]

    def test_a_follow_up_search_for_a_name_brings_one_too(
        self, server: Naming, model: Model
    ) -> None:
        model.follow = [("PUMP_MAX table",)]
        answer = RemoteIsh(_settings(ask_turns=1)).ask("how fast is it")
        (reason,) = [r for r in answer.reasons if r.chunk == TABLE]
        assert (reason.score, reason.slot) == (None, "exact name")
        assert [(query, count) for query, _k, _u, count in server.wanted] == [
            ("how fast is it", 0),
            ("PUMP_MAX table", 4),
        ]

    def test_the_type_of_a_person_narrows_the_excerpts(
        self, server: Naming, model: Model
    ) -> None:
        RemoteIsh(_settings()).ask(QUESTION, type=("code",))
        assert server.wanted == [(QUESTION, ("code",), "", 4)]


class TestAChat:
    def test_the_excerpts_take_no_place_of_a_result(
        self, server: Naming, model: Model
    ) -> None:
        """A chat cuts its merged searches to one limit."""
        reading = Reading((QUESTION, "how does it start"), chat="a")
        answer = RemoteIsh(_settings(ask_chunks=2)).ask(QUESTION, reading=reading)
        assert answer.sources == (GUIDE, TABLE, USE)

    def test_a_pinned_excerpt_has_no_score(self, server: Naming, model: Model) -> None:
        model.follow = [("PUMP_MAX table",)]
        reading = Reading(("how fast is it",), pinned=(TABLE,), chat="a")
        remote = RemoteIsh(_settings(ask_turns=1))
        remote._chats["a"] = {TABLE: "PUMP_MAX 0x28"}
        answer = remote.ask("how fast is it", reading=reading)
        (reason,) = [r for r in answer.reasons if r.chunk == TABLE]
        assert (reason.score, reason.slot) == (None, "pinned")


class TestAWideSearch:
    def test_one_call_of_a_search_asks_for_them(
        self, server: Naming, model: Model, monkeypatch
    ) -> None:
        """The search runs once more for each type, and each grep takes seconds."""
        chooser = Chooser()
        monkeypatch.setattr(bootstrap, "build_reranker", lambda *a, **k: chooser)
        answer = RemoteIsh(_settings()).ask(QUESTION)
        assert [(kinds, count) for _q, kinds, _u, count in server.wanted] == [
            ((), 8),
            (("doc",), 0),
            (("test",), 0),
            (("code",), 0),
        ]
        assert answer.sources[0] == TABLE
        assert (answer.reasons[0].slot, answer.reasons[0].score) == ("exact name", None)
        # It reads the start of a source, which can stand above the name.
        (titles,) = chooser.titles
        assert [title.split(":")[0] for title in titles] == [
            "doc",
            "doc, holds PUMP_MAX",
            "doc, holds PUMP_MAX",
        ]


class TestAKeptChat:
    """A kept chat holds a path, lines, and a title, and no kind of a source."""

    def test_an_excerpt_is_read_again_by_its_name(self, server: Naming) -> None:
        """No search finds the lines, because the file is in no index."""
        again = RemoteIsh(_settings()).reread(replace(TABLE, kind=""))
        assert (again.text, again.path) == ("PUMP_MAX 0x28", TABLE.path)
        assert server.wanted[-1] == ("PUMP_MAX", (), "gen/map.inc", 20)

    def test_lines_that_no_longer_hold_the_name_are_not_read(
        self, server: Naming
    ) -> None:
        moved = replace(TABLE, kind="", start_line=90, end_line=99)
        assert RemoteIsh(_settings()).reread(moved).text is None

    def test_a_chunk_of_the_index_asks_for_no_excerpt(self, server: Naming) -> None:
        assert RemoteIsh(_settings()).reread(USE).text == "speed = pump_max;"
        assert [count for _q, _k, _u, count in server.wanted] == [0]

"""Test the chats of an MCP host: one turn in a call, continued by an id."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ish.application.about import About, doc_from
from ish.application.answer import (
    READING,
    SEARCHING,
    Answer,
    AnswerPart,
    AnswerStep,
    Reason,
)
from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.overview import Contents
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.interfaces import conversation
from ish.interfaces.conversation import (
    AGAIN,
    CHAT_COMMANDS,
    NEW,
    NO_PIN,
    REPLACE,
    SAME,
    ChatCommand,
)
from ish.interfaces.mcp.chats import (
    MAX_CHATS,
    MORE_OF_A_KEPT_CHAT,
    Chats,
    Outcome,
)
from ish.interfaces.mcp.server import chat_result
from ish.interfaces.python.api import Reach
from ish.settings import Settings

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """Answer each question from one chunk, and record what was asked."""

    def __init__(self) -> None:
        self.settings = Settings()
        self.prepared: list[bool] = []
        self.asked: list[tuple[str, bool, dict[str, Any]]] = []
        self.readings: list[Any] = []
        self.failure: BaseException | None = None

    def prepare(self, brief: bool = False) -> None:
        self.prepared.append(brief)

    # No test keeps a chat unless it gives a store.
    place = "/tree"
    files = Files()

    def chat_store(self):
        return None

    def credit_of(self, path: Path) -> str:
        return ""

    def page_of(self, chunk: Chunk) -> str:
        return ""

    def reach(self) -> Reach:
        return getattr(self, "reached", Reach())

    def title(self, turn: object) -> str:
        return getattr(self, "titled", "")

    def query_for(self, question: str, history: str, stop=None) -> str:
        return f"the watchdog: {question}"

    def models(self) -> tuple[str, ...]:
        return ("sonnet", "haiku")

    def ask(
        self, asked: str, *, brief: bool = False, reading=None, on_step=None, **given
    ) -> Answer:
        if on_step is not None:
            on_step(AnswerStep(SEARCHING))
            on_step(AnswerStep(READING, count=1))
        if self.failure is not None:
            raise self.failure
        self.asked.append((asked, brief, given))
        self.readings.append(reading)
        part = AnswerPart("The watchdog resets the board.", (WATCHDOG,))
        return Answer(parts=(part,), covered=True, sources=(WATCHDOG,))


def call(chats: Chats, session: Session, **arguments: Any) -> Outcome:
    narrowing = arguments.pop("narrowing", {})
    return chats.turn(session, arguments, narrowing)


def ask(chats: Chats, session: Session, **arguments: Any) -> tuple[str, Any]:
    outcome = call(chats, session, **arguments)
    return outcome.chat, outcome.turn


class TestATurn:
    def test_a_question_with_no_chat_starts_one(self) -> None:
        chats, session = Chats(), Session()
        named, turn = ask(chats, session, question="why does it reset?")
        assert len(named) == 12
        assert turn.question == "why does it reset?"
        assert turn.brief is False
        assert session.prepared == [False]
        assert len(chats) == 1

    def test_a_follow_up_is_read_in_the_light_of_the_chat(self) -> None:
        chats, session = Chats(), Session()
        named, _first = ask(chats, session, question="why does it reset?")
        again, turn = ask(chats, session, question="and after how long?", chat=named)
        assert again == named
        asked = session.asked[-1][0]
        assert "why does it reset?" in asked
        assert asked.endswith("Question: and after how long?")
        assert turn.searched == ("the watchdog: and after how long?",)
        # The models are built once for a chat, not at each turn.
        assert session.prepared == [False]

    def test_a_brief_chat_answers_in_short_until_more_asks(self) -> None:
        chats, session = Chats(), Session()
        named, short = ask(chats, session, question="why?", brief=True)
        assert short.brief is True
        assert session.prepared == [True]
        _same, full = ask(chats, session, more=True, chat=named)
        assert full.brief is False
        assert full.question == "why?"

    def test_the_filters_of_a_call_reach_the_search_of_that_turn(self) -> None:
        chats, session = Chats(), Session()
        narrowing = {"type": ("doc",), "turns": 2}
        named, _turn = ask(chats, session, question="why?", narrowing=narrowing)
        assert session.asked[-1][2] == {"type": ("doc",), "turns": 2}
        ask(chats, session, question="and then?", chat=named)
        assert session.asked[-1][2] == {}


class TestWhatIsRefused:
    def test_a_call_needs_a_question(self) -> None:
        with pytest.raises(ValueError, match="'question' argument is required"):
            ask(Chats(), Session(), question="  ")

    def test_more_needs_the_chat_it_is_about(self) -> None:
        with pytest.raises(ValueError, match="'more' needs the 'chat'"):
            ask(Chats(), Session(), more=True)

    def test_a_chat_that_is_not_open_is_named(self) -> None:
        with pytest.raises(ValueError, match="No chat 'gone' is open"):
            ask(Chats(), Session(), question="why?", chat="gone")

    def test_a_chat_stays_with_its_tree(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        with pytest.raises(ValueError, match="is about another tree"):
            ask(chats, Session(), question="and here?", chat=named)
        # The refusal leaves the chat open for its own tree.
        ask(chats, session, question="and then?", chat=named)

    def test_a_first_question_that_fails_opens_no_chat(self) -> None:
        chats, session = Chats(), Session()
        session.failure = LanguageModelError("No language model is set.")
        with pytest.raises(LanguageModelError):
            ask(chats, session, question="why?")
        assert len(chats) == 0


class TestTheBound:
    """A host that never ends a chat cannot grow the process without a bound."""

    def test_the_chat_used_longest_ago_goes(self) -> None:
        chats, session = Chats(), Session()
        names = [ask(chats, session, question="why?")[0] for _ in range(MAX_CHATS)]
        # A turn makes the first chat the one used last.
        ask(chats, session, question="and then?", chat=names[0])
        ask(chats, session, question="one more chat")
        assert len(chats) == MAX_CHATS
        ask(chats, session, question="still here?", chat=names[0])
        with pytest.raises(ValueError, match="is open"):
            ask(chats, session, question="gone?", chat=names[1])

    def test_closing_forgets_every_chat(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        chats.close()
        assert len(chats) == 0
        with pytest.raises(ValueError, match="is open"):
            ask(chats, session, question="and then?", chat=named)


class TestAKeptChat:
    def test_a_kept_chat_opened_past_the_bound_lets_the_oldest_go(
        self, tmp_path
    ) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        chats = Chats()
        first, _turn = ask(chats, session, question="why does it reset?")
        for _ in range(MAX_CHATS - 1):
            ask(chats, session, question="and again?")
        chats.close()
        for _ in range(MAX_CHATS):
            ask(chats, session, question="another?")
        named, turn = ask(chats, session, question="and then?", chat=first)
        assert named == first
        assert len(chats) == MAX_CHATS
        assert "Q: why does it reset?" in session.asked[-1][0]

    def test_more_of_a_kept_chat_before_it_answers_names_no_slash_command(
        self, tmp_path
    ) -> None:
        """A host passes 'more' and knows no /more of a chat."""
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        chats = Chats()
        first, _turn = ask(chats, session, question="why does it reset?")
        chats.close()
        with pytest.raises(ValueError) as raised:
            ask(chats, session, more=True, chat=first)
        assert str(raised.value) == MORE_OF_A_KEPT_CHAT
        assert "/more" not in str(raised.value)
        assert len(session.asked) == 1


class TestTheCommandsOfAChat:
    """A call runs a command of a chat, through the functions every chat calls."""

    def test_a_turn_gives_the_steps_of_its_answer(self) -> None:
        chats, session = Chats(), Session()
        outcome = call(chats, session, question="why?")
        assert [step.done for step in outcome.steps] == ["searched", "read 1 chunk"]
        assert outcome.standing == NEW
        follow = call(chats, session, question="and then?", chat=outcome.chat)
        # Each call gives the steps of its own answer alone.
        assert len(follow.steps) == 2

    def test_retry_answers_the_last_question_in_place_of_its_turn(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        outcome = call(chats, session, command="/retry", chat=named)
        assert outcome.turn is not None
        assert outcome.turn.question == "why?"
        assert outcome.standing == REPLACE
        assert len(outcome.held.turns) == 1

    def test_retry_after_a_failed_answer_asks_it_as_a_new_turn(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        session.failure = LanguageModelError("The model is down.")
        with pytest.raises(LanguageModelError):
            ask(chats, session, question="and then?", chat=named)
        session.failure = None
        outcome = call(chats, session, command="/retry", chat=named)
        assert outcome.standing == AGAIN
        assert [turn.question for turn in outcome.held.turns] == ["why?", "and then?"]

    def test_edit_answers_the_changed_question_in_place_of_the_last(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        outcome = call(chats, session, command="/edit why does it reset?", chat=named)
        assert outcome.turn is not None
        assert outcome.turn.question == "why does it reset?"
        assert outcome.standing == REPLACE
        # The question argument serves as the changed question too.
        again = call(chats, session, command="/edit", question="how?", chat=named)
        assert again.turn is not None and again.turn.question == "how?"

    def test_edit_alone_gives_the_question_to_change(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        outcome = call(chats, session, command="/edit", chat=named)
        assert (outcome.turn, outcome.question) == (None, "why?")
        assert len(session.asked) == 1

    def test_more_as_a_command_is_more(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?", brief=True)
        outcome = call(chats, session, command="/more", chat=named)
        assert outcome.turn is not None and outcome.turn.brief is False
        assert outcome.standing == SAME

    def test_a_filter_steers_the_next_searches(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        outcome = call(chats, session, command="/type code test", chat=named)
        assert outcome.turn is None
        assert outcome.said == "Filters: type:code,test"
        assert outcome.held.filters == Filters(type=("code", "test"))
        ask(chats, session, question="and then?", chat=named)
        assert session.asked[-1][2] == {"type": ("code", "test")}
        call(chats, session, command="/type", chat=named)
        ask(chats, session, question="and now?", chat=named)
        assert session.asked[-1][2] == {}

    def test_a_command_that_steers_with_no_chat_keeps_no_chat(self) -> None:
        """A chat with no answer took a place among the chats kept."""
        chats, session = Chats(), Session()
        outcome = call(chats, session, command="/model haiku")
        assert outcome.said == "Model: haiku. Choices: sonnet, haiku."
        assert (outcome.chat, len(chats)) == ("", 0)
        assert outcome.models is not None

    def test_a_command_that_steers_with_a_question_runs_first(self) -> None:
        chats, session = Chats(), Session()
        outcome = call(chats, session, command="/model haiku", question="why?")
        assert outcome.said == "Model: haiku. Choices: sonnet, haiku."
        assert outcome.turn is not None and outcome.standing == NEW
        assert session.readings[-1].model == "haiku"
        assert len(chats) == 1
        follow = call(
            chats, session, command="/type doc", question="and?", chat=outcome.chat
        )
        assert follow.said == "Filters: type:doc"
        assert session.asked[-1][2] == {"type": ("doc",)}

    def test_a_first_question_that_fails_after_a_command_opens_no_chat(self) -> None:
        chats, session = Chats(), Session()
        session.failure = LanguageModelError("No language model is set.")
        with pytest.raises(LanguageModelError):
            call(chats, session, command="/type doc", question="why?")
        assert len(chats) == 0

    @pytest.mark.parametrize("command", ["/retry", "/more"])
    def test_a_command_with_a_question_is_refused(self, command) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        with pytest.raises(ValueError, match=f"'{command}' takes no 'question'"):
            call(chats, session, command=command, question="how?", chat=named)

    def test_a_command_with_more_is_refused(self) -> None:
        with pytest.raises(ValueError, match="Give 'more' or a 'command', not both"):
            call(Chats(), Session(), command="/type doc", more=True, chat="c1")

    def test_a_value_the_chat_refuses_opens_no_chat(self) -> None:
        chats, session = Chats(), Session()
        with pytest.raises(ValueError, match="is no model of this chat"):
            call(chats, session, command="/model opus")
        assert len(chats) == 0

    def test_an_unknown_command_is_refused(self) -> None:
        with pytest.raises(ValueError, match="/new is no command of a chat"):
            call(Chats(), Session(), command="/new")

    @pytest.mark.parametrize("command", ["/retry", "/edit why?", "/more"])
    def test_a_command_about_the_last_answer_needs_the_chat(self, command) -> None:
        word = command.split()[0]
        asked = "more" if word == "/more" else word
        with pytest.raises(ValueError, match=f"'{asked}' needs the 'chat'"):
            call(Chats(), Session(), command=command)

    @pytest.mark.parametrize(
        ("command", "asked"), [("/retry", "why?"), ("/edit how?", "how?")]
    )
    def test_a_chat_opened_again_retries_and_edits_its_last_kept_question(
        self, tmp_path, command, asked
    ) -> None:
        """After a Stop, the server started again, and /retry said to ask first."""
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        chats = Chats()
        first, _turn = ask(chats, session, question="why?")
        chats.close()
        assert call(chats, session, command="/edit", chat=first).question == "why?"
        outcome = call(chats, session, command=command, chat=first)
        assert outcome.turn is not None and outcome.turn.question == asked
        # The kept turns are history, so the answer comes as a new turn.
        assert outcome.standing == AGAIN
        assert [t.question for t in store.load(first).turns] == ["why?", asked]

    def test_more_of_a_kept_chat_as_a_command_is_refused_the_same(
        self, tmp_path
    ) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        chats = Chats()
        first, _turn = ask(chats, session, question="why?")
        chats.close()
        with pytest.raises(ValueError) as raised:
            call(chats, session, command="/more", chat=first)
        assert str(raised.value) == MORE_OF_A_KEPT_CHAT


class Reasoned(Session):
    """A session that numbers its sources, and says why an answer read each."""

    def link(self, chunk: Chunk) -> str:
        return ""

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def ask(self, asked: str, **kw: Any) -> Answer:
        answer = super().ask(asked, **kw)
        return replace(answer, reasons=(Reason(WATCHDOG, 0.75, "doc", "haiku"),))


class TestTheCommandsThatKeepAChat:
    """/pin, /unpin, /why, and /fork through 'command'. /export is refused."""

    def test_pin_alone_and_with_a_question(self) -> None:
        chats, session = Chats(), Reasoned()
        named, _turn = ask(chats, session, question="why?")
        outcome = call(chats, session, chat=named, command="/pin 1")
        assert outcome.said == "Pinned: docs/boot.md:1-3"
        assert outcome.turn is None
        assert outcome.held.pins == (WATCHDOG,)
        outcome = call(chats, session, chat=named, command="/unpin", question="then?")
        assert outcome.said == NO_PIN
        assert outcome.turn is not None
        assert session.readings[-1].pinned == ()
        call(chats, session, chat=named, command="/pin 1", question="and now?")
        assert session.readings[-1].pinned == (WATCHDOG,)

    def test_why_gives_the_lines_and_the_reasons(self) -> None:
        chats, session = Chats(), Reasoned()
        named, _turn = ask(chats, session, question="why?")
        outcome = call(chats, session, chat=named, command="/why")
        assert outcome.said.startswith("Why the last answer read each source")
        assert outcome.reasons == (Reason(WATCHDOG, 0.75, "doc", "haiku"),)
        assert outcome.numbers == (WATCHDOG,)

    def test_why_before_an_answer_says_to_ask(self, tmp_path: Path) -> None:
        from ish.adapters.chat_store import ChatFolder
        from ish.application.ports.chat_store import StoredChat, StoredTurn

        store = ChatFolder(tmp_path, clock=lambda: 2.0)
        store.save(
            StoredChat("abc", "/tree", 1.0, 2.0, (StoredTurn("why?", "A", "A"),))
        )
        session = Reasoned()
        session.chat_store = lambda: store
        with pytest.raises(LookupError, match="/why needs an answer of this chat"):
            call(Chats(), session, chat="abc", command="/why")

    def test_fork_opens_a_chat_with_the_turns_up_to_n(self) -> None:
        chats, session = Chats(), Reasoned()
        named, _turn = ask(chats, session, question="why?")
        call(chats, session, chat=named, command="/type doc")
        outcome = call(chats, session, chat=named, command="/fork 1")
        assert outcome.chat != named
        assert outcome.said == "A new chat goes on from turn 1: why? (fork)"
        assert outcome.held.filters == Filters(type=("doc",))
        assert len(chats) == 2
        _again, turn = ask(chats, session, chat=outcome.chat, question="and then?")
        assert "Q: why?" in session.asked[-1][0]
        assert turn.question == "and then?"

    def test_export_is_refused_with_the_way_to_read_a_chat(self) -> None:
        with pytest.raises(ValueError, match="'chats' tool"):
            call(Chats(), Reasoned(), chat="abc", command="/export md")

    @pytest.mark.parametrize("command", ["/why", "/fork 1"])
    def test_a_command_about_the_chat_takes_no_question(self, command) -> None:
        with pytest.raises(ValueError, match="takes no 'question'"):
            call(Chats(), Reasoned(), chat="abc", command=command, question="x")

    @pytest.mark.parametrize("command", ["/pin 1", "/unpin", "/why", "/fork"])
    def test_a_command_that_keeps_needs_the_chat(self, command) -> None:
        with pytest.raises(ValueError, match="needs the 'chat'"):
            call(Chats(), Reasoned(), command=command)


class Described(Reasoned):
    """A session that says what its tree holds, and records what was asked."""

    def __init__(self) -> None:
        super().__init__()
        self.described_with: list[tuple[str, dict[str, Any]]] = []

    def described(self, line: str = "", **narrowing: Any) -> About:
        self.described_with.append((line, narrowing))
        if line == "dcos":
            raise ValueError("There is no part `dcos` here.")
        return About(Contents(other=3), doc_from("# Docs\n\nThe specifications."))


class TestAbout:
    """``/about`` through 'command': no model, no turn, and the filters set now."""

    SAID = "# Docs\n\nThe specifications.\n\n| Part "

    def test_it_needs_no_chat_and_keeps_none(self) -> None:
        chats, session = Chats(), Described()
        outcome = call(chats, session, command="/about docs")
        assert outcome.said.startswith(self.SAID)
        assert outcome.markdown is True
        assert (outcome.chat, outcome.turn, len(chats)) == ("", None, 0)
        assert session.described_with == [("docs", {})]
        assert (session.asked, session.prepared) == ([], [])

    def test_the_note_comes_beside_the_line(self) -> None:
        session = Described()
        session.reached = Reach(missing="The tree has no index yet.", beside=True)
        outcome = call(Chats(), session, command="/about docs")
        assert outcome.note == "The tree has no index yet."
        assert "no index" not in outcome.said
        reply = chat_result(outcome, str, str, lambda _: "")
        for told in (json.loads(reply), reply.meta):
            assert (told["markdown"], told["note"]) == (True, outcome.note)

    def test_it_counts_under_the_filters_of_the_chat_and_of_the_call(self) -> None:
        chats, session = Chats(), Described()
        named, _turn = ask(chats, session, question="why?")
        call(chats, session, chat=named, command="/label board")
        narrowing = {"type": ("code",), "label": ("docs",), "turns": 2}
        call(chats, session, chat=named, command="/about", narrowing=narrowing)
        assert session.described_with == [
            ("", {"type": ("code",), "label": ("board",)})
        ]

    def test_the_last_answer_stays_the_last_one(self) -> None:
        chats, session = Chats(), Described()
        named, _turn = ask(chats, session, question="why?", brief=True)
        outcome = call(chats, session, chat=named, command="/about")
        assert [turn.question for turn in outcome.held.turns] == ["why?"]
        assert call(chats, session, chat=named, command="/why").numbers == (WATCHDOG,)
        pinned = call(chats, session, chat=named, command="/pin 1")
        assert pinned.said == "Pinned: docs/boot.md:1-3"
        more = call(chats, session, chat=named, command="/more").turn
        assert more is not None and more.question == "why?"

    def test_what_it_refuses(self) -> None:
        with pytest.raises(ValueError, match="There is no part `dcos` here"):
            call(Chats(), Described(), command="/about dcos")
        with pytest.raises(ValueError, match="takes no 'question'"):
            call(Chats(), Described(), command="/about", question="x")


class TestTheCommandsOfTheToolFollowTheOneList:
    """The tool kept its own names, which could leave the one list."""

    def test_each_command_is_one_of_the_list(self) -> None:
        from ish.interfaces.conversation import CHAT_COMMANDS
        from ish.interfaces.mcp import chats

        names = [command.name for command in CHAT_COMMANDS]
        assert set(chats.COMMANDS) <= set(names)
        assert list(chats.COMMANDS) == [n for n in names if n in chats.COMMANDS]

    def test_the_description_of_the_tool_names_each_command(self) -> None:
        from ish.interfaces.mcp import chats, server

        for name in (*chats.COMMANDS, "/export"):
            assert f"'{name}" in server.COMMAND_DESCRIPTION, name


class TestTheChatsTool:
    """The chats tool lists, reads, pins, unpins, and deletes a kept chat."""

    def kept(self, tmp_path) -> tuple[Session, Any]:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        return session, store

    def test_a_chat_is_pinned_unpinned_and_listed(self, tmp_path) -> None:
        session, _store = self.kept(tmp_path)
        chats = Chats()
        named, _turn = ask(chats, session, question="why does it reset?")
        listed = json.loads(chats.kept(session, {}))["chats"]
        assert [(c["chat"], c["pinned"]) for c in listed] == [(named, False)]
        pinned = json.loads(chats.kept(session, {"chat": named, "action": "pin"}))
        assert pinned == {"chat": named, "pinned": True}
        full = json.loads(chats.kept(session, {"chat": named}))
        assert full["pinned"] is True
        unpinned = json.loads(chats.kept(session, {"chat": named, "action": "unpin"}))
        assert unpinned == {"chat": named, "pinned": False}

    def test_a_deleted_chat_is_open_no_more_and_writes_no_file(self, tmp_path) -> None:
        session, store = self.kept(tmp_path)
        chats = Chats()
        named, _turn = ask(chats, session, question="why does it reset?")
        deleted = json.loads(chats.kept(session, {"chat": named, "action": "delete"}))
        assert deleted == {"chat": named, "deleted": True}
        assert len(chats) == 0
        assert store.load(named) is None
        with pytest.raises(ValueError, match="is open"):
            ask(chats, session, question="and then?", chat=named)
        assert store.chats() == []

    def test_the_list_gives_every_command_of_a_chat_in_order(self, tmp_path) -> None:
        session, _store = self.kept(tmp_path)
        listed = json.loads(Chats().kept(session, {}))
        assert listed["chats"] == []
        assert [
            (c["name"], c["argument"], c["description"]) for c in listed["commands"]
        ] == [(c.name, c.argument, c.description) for c in CHAT_COMMANDS]

    def test_a_command_added_to_the_list_is_listed(self, tmp_path, monkeypatch) -> None:
        added = ChatCommand("/zoom", "N", "show source N in full")
        monkeypatch.setattr(
            conversation,
            "CHAT_COMMANDS",
            (*CHAT_COMMANDS[:2], added, *CHAT_COMMANDS[2:]),
        )
        session, _store = self.kept(tmp_path)
        listed = json.loads(Chats().kept(session, {}))["commands"]
        assert listed[2] == {
            "name": "/zoom",
            "argument": "N",
            "description": "show source N in full",
        }
        assert len(listed) == len(CHAT_COMMANDS) + 1

    def test_a_chat_in_full_gives_no_commands(self, tmp_path) -> None:
        session, _store = self.kept(tmp_path)
        chats = Chats()
        named, _turn = ask(chats, session, question="why does it reset?")
        assert "commands" not in json.loads(chats.kept(session, {"chat": named}))

    def test_an_action_the_tool_does_not_know_or_with_no_chat_is_refused(
        self, tmp_path
    ) -> None:
        session, _store = self.kept(tmp_path)
        chats = Chats()
        with pytest.raises(ValueError, match="no action of 'chats'"):
            chats.kept(session, {"chat": "abc", "action": "rename"})
        with pytest.raises(ValueError, match="'pin' needs the 'chat'"):
            chats.kept(session, {"action": "pin"})
        with pytest.raises(ValueError, match="No chat 'abc'"):
            chats.kept(session, {"chat": "abc", "action": "delete"})

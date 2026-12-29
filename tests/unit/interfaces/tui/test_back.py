"""Test the way from the chat to the search.

``test_back_picker.py`` tests the picker that comes back, and
``tests/integration/cli/test_cli_back.py`` runs both windows in one
program.
"""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Static

from ish.application.filters import Filters
from ish.interfaces import chat_log, refresher
from ish.interfaces.places import ONE_PLACE, Kept, ToSearch
from ish.interfaces.tui.chat import (
    LEAVE_ANSWER,
    LEAVE_SECONDS,
    READ_SECONDS,
    WAIT,
    ChatApp,
)
from ish.interfaces.tui.screens import ConfirmScreen
from ish.interfaces.vocabulary import SEARCH_HELP, SEARCH_KEY
from tests.unit.interfaces.tui.fakes import _until, ask, replies
from tests.unit.interfaces.tui.test_hints import click
from tests.unit.interfaces.tui.test_keys import keys_text
from tests.unit.interfaces.tui.test_switch import (
    Machine,
    driven,
    field,
    line,
    over,
    told,
)

ANSWER = "An answer runs. Press ctrl+p again to stop it and go back to the search."


@pytest.fixture(autouse=True)
def uncapped(monkeypatch) -> None:
    """Load no numpy for a refresh."""
    monkeypatch.setattr(refresher, "cap_blas_threads", lambda: None)


def ended(app: Any, act: Any, size: tuple[int, int]) -> Any:
    """Run *app* while *act* drives it, and fail when the window stays open."""

    async def whole(app: Any, pilot: Any) -> None:
        await act(app, pilot)
        await over(app)

    return driven(app, whole, size)


def chat_of(machine: Machine, act: Any, *, size=(100, 30), **given: Any) -> Any:
    """Run one chat on the place that shows, and return its value."""
    shown = machine.places.shown
    app = ChatApp(
        shown.session, places=machine.places, refresher=shown.refresh, **given
    )
    return ended(app, act, size)


class TestTheKeyOfTheChat:
    """``ctrl+p`` and ``/search`` end the chat for the picker."""

    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    @pytest.mark.parametrize("before", [[], ["escape"], ["shift+tab"]])
    def test_the_key_goes_back_from_each_mode_and_box(
        self, tmp_path, keymap: str, before: list[str]
    ) -> None:
        machine = Machine(tmp_path)
        tree = machine.trees["app"]
        tree.settings = replace(tree.settings, tui_keymap=keymap)

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press(*before, SEARCH_KEY)
            await pilot.pause()

        assert isinstance(chat_of(machine, act), ToSearch)

    def test_the_command_does_the_same_and_does_not_go_along(self, tmp_path) -> None:
        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, " /search ")

        value = chat_of(Machine(tmp_path), act)
        assert isinstance(value, ToSearch)
        assert value.carried.text == ""

    def test_a_draft_and_the_layout_go_to_the_next_chat(self, tmp_path) -> None:
        async def act(app: Any, pilot: Any) -> None:
            app.theme = "nord"
            app.large = True
            app.take_option("tui_keymap", "vim")
            field(app).value = "half a que"
            await pilot.press(SEARCH_KEY)

        value = chat_of(Machine(tmp_path), act)
        carried = value.carried
        assert (carried.text, carried.theme, carried.large) == (
            "half a que",
            "nord",
            True,
        )
        assert carried.options == (("tui_keymap", "vim"),)
        assert len(value.workers) == 2

    def test_a_question_under_edit_is_no_draft(self, tmp_path) -> None:
        async def act(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "why", 1)
            await line(app, pilot, "/edit")
            assert field(app).value == "why"
            await pilot.press(SEARCH_KEY)

        assert chat_of(Machine(tmp_path), act).carried.text == ""

    @pytest.mark.parametrize("text", ["/", "/n", " /model op", "/new"])
    def test_a_command_is_no_draft(self, tmp_path, text: str) -> None:
        async def act(app: Any, pilot: Any) -> None:
            field(app).value = text
            await pilot.press(SEARCH_KEY)

        assert chat_of(Machine(tmp_path), act).carried.text == ""

    def test_a_window_with_one_place_says_so(self) -> None:
        from tests.unit.interfaces.tui.fakes import Session

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press(SEARCH_KEY)
            assert told(app) == [ONE_PLACE]
            app.exit()

        app = ChatApp(Session())
        assert driven(app, act, (100, 30)) is None

    @pytest.mark.parametrize("width", [80, 140])
    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    def test_the_bar_and_f1_name_it(self, tmp_path, width: int, keymap: str) -> None:
        machine = Machine(tmp_path)
        tree = machine.trees["app"]
        tree.settings = replace(tree.settings, tui_keymap=keymap)
        bars: list[list[str]] = []

        async def act(app: Any, pilot: Any) -> None:
            bars.append(keys_text(app).split("  "))
            await pilot.press("escape")
            await pilot.pause()
            bars.append(keys_text(app).split("  "))
            await click(app, pilot, "#keys", "search")

        value = chat_of(machine, act, size=(width, 30))
        assert isinstance(value, ToSearch)
        for bar in bars:
            at = bar.index("^p search")
            assert bar[at - 1] == "^r tree"
        app = ChatApp(tree)
        shown = {key: what for part in app.key_help().values() for key, what in part}
        assert shown[SEARCH_KEY] == SEARCH_HELP


class TestAnAnswerThatRuns:
    """The first press says that it runs. A second one stops it and goes back."""

    def held(self, tmp_path: Path) -> Machine:
        machine = Machine(tmp_path)
        machine.trees["app"].answer.clear()
        return machine

    @pytest.mark.parametrize("command", [False, True])
    def test_a_second_press_stops_it(self, tmp_path, command: bool) -> None:
        machine = self.held(tmp_path)
        stopped: list[str] = []
        now = [0.0]

        async def act(app: Any, pilot: Any) -> None:
            stop = app.conversation.stop
            app.conversation.stop = lambda: stopped.append("stopped") or stop()
            await line(app, pilot, "why")
            await _until(lambda: app.answering)
            for wanted in ([ANSWER], None):
                if command:
                    await line(app, pilot, "/search")
                else:
                    await pilot.press(SEARCH_KEY)
                if wanted:
                    assert told(app) == wanted
                    assert app.answering
                    assert stopped == []
                now[0] += READ_SECONDS

        assert LEAVE_ANSWER == ANSWER
        value = chat_of(machine, act, clock=lambda: now[0])
        assert isinstance(value, ToSearch)
        assert stopped == ["stopped"]
        machine.trees["app"].answer.set()

    def test_a_press_after_the_notice_names_it_again(self, tmp_path) -> None:
        machine = self.held(tmp_path)
        now = [0.0]

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "why")
            await _until(lambda: app.answering)
            await pilot.press(SEARCH_KEY)
            now[0] += LEAVE_SECONDS
            await pilot.press(SEARCH_KEY)
            assert told(app) == [ANSWER, ANSWER]
            now[0] += LEAVE_SECONDS - 0.1
            await pilot.press(SEARCH_KEY)

        value = chat_of(machine, act, clock=lambda: now[0])
        assert isinstance(value, ToSearch)
        machine.trees["app"].answer.set()

    def test_a_held_key_stops_nothing(self, tmp_path) -> None:
        """A key repeats 0.66 s after the press on many desktops, then fast.

        Nobody read the notice yet. A press after a pause leaves.
        """
        machine = self.held(tmp_path)
        now = [0.0]

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "why")
            await _until(lambda: app.answering)
            await pilot.press(SEARCH_KEY)
            now[0] += 0.66
            for _ in range(60):
                await pilot.press(SEARCH_KEY)
                now[0] += 0.033
            assert app.answering
            assert told(app) == [ANSWER]
            assert not app._exit
            now[0] += 1.0
            await pilot.press(SEARCH_KEY)

        value = chat_of(machine, act, clock=lambda: now[0])
        assert isinstance(value, ToSearch)
        machine.trees["app"].answer.set()

    def test_a_double_click_stops_nothing(self, tmp_path) -> None:
        machine = self.held(tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "why")
            await _until(lambda: app.answering)
            await click(app, pilot, "#keys", "search")
            await click(app, pilot, "#keys", "search")
            await pilot.pause()
            assert app.answering
            assert not app._exit
            assert told(app) == [ANSWER]
            app.exit()

        assert chat_of(machine, act) is None
        machine.trees["app"].answer.set()

    def test_the_press_for_one_answer_does_not_stop_the_next(self, tmp_path) -> None:
        machine = self.held(tmp_path)
        tree = machine.trees["app"]

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "why")
            await _until(lambda: app.answering)
            await pilot.press(SEARCH_KEY)
            tree.answer.set()
            await _until(lambda: not app.answering)
            tree.answer.clear()
            await line(app, pilot, "and then?")
            await _until(lambda: app.answering)
            await pilot.press(SEARCH_KEY)
            assert told(app) == [ANSWER, ANSWER]
            app.exit()

        assert chat_of(machine, act, clock=lambda: 0.0) is None
        tree.answer.set()


class TestTheWayBackToTheChat:
    """The place keeps the chat, so the search can go back to it."""

    def test_it_shows_its_turns_and_its_draft_and_asks_no_model(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        tree = machine.trees["app"]

        async def leaves(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "why", 1)
            app.conversation.steer("/model", "haiku")
            app.conversation.steer("/type", "doc")
            field(app).value = "my draft"
            await pilot.press(SEARCH_KEY)

        value = chat_of(machine, leaves)
        kept = machine.places.kept
        assert kept.left
        assert kept.chat is not None
        assert [turn.question for turn in kept.chat.turns] == ["why"]
        assert (kept.filters, kept.model) == (Filters(type=("doc",)), "haiku")
        asked = len(tree.asked)

        async def back(app: Any, pilot: Any) -> None:
            await _until(lambda: len(replies(app)) == 1)
            assert field(app).value == "my draft"
            assert app.conversation.chat.filters == Filters(type=("doc",))
            assert app.conversation.chat.model == "haiku"
            app.exit()

        chat_of(machine, back, carried=value.carried)
        assert len(tree.asked) == asked


class TestAChatThatNobodyKeeps:
    """With ``keep_chats`` off, the way back asks once before the chat goes."""

    @pytest.mark.parametrize(("answer", "leaves"), [("y", True), ("n", False)])
    def test_it_asks_before_it_leaves(self, tmp_path, answer: str, leaves) -> None:
        machine = Machine(tmp_path, keep=False)

        async def act(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "why", 1)
            await pilot.press(SEARCH_KEY)
            await _until(lambda: isinstance(app.screen, ConfirmScreen))
            text = app.screen.query_one("#question-text", Static)
            assert str(text.content) == chat_log.LEAVE_UNKEPT
            await pilot.press(answer)
            await pilot.pause()
            if not leaves:
                assert len(replies(app)) == 1
                app.exit()

        assert isinstance(chat_of(machine, act), ToSearch) is leaves

    def test_two_quick_presses_ask_once(self, tmp_path) -> None:
        async def act(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "why", 1)
            app.action_search()
            app.action_search()
            await _until(lambda: isinstance(app.screen, ConfirmScreen))
            await pilot.pause()
            assert [type(s) for s in app.screen_stack[1:]] == [ConfirmScreen]
            await pilot.press("n")
            await pilot.pause()
            assert len(app.screen_stack) == 1
            # The next press asks again.
            await pilot.press(SEARCH_KEY)
            await _until(lambda: isinstance(app.screen, ConfirmScreen))
            await pilot.press("y")

        assert isinstance(chat_of(Machine(tmp_path, keep=False), act), ToSearch)

    def test_a_chat_with_no_turn_goes_at_once(self, tmp_path) -> None:
        async def act(app: Any, pilot: Any) -> None:
            await pilot.press(SEARCH_KEY)

        assert isinstance(chat_of(Machine(tmp_path, keep=False), act), ToSearch)


def test_the_refusal_of_a_question_during_an_answer_stays(tmp_path) -> None:
    """``/search`` alone passes while an answer runs."""
    machine = Machine(tmp_path)
    machine.trees["app"].answer.clear()

    async def act(app: Any, pilot: Any) -> None:
        await line(app, pilot, "why")
        await _until(lambda: app.answering)
        await line(app, pilot, "and then?")
        assert told(app) == [WAIT]
        app.exit()

    assert chat_of(machine, act) is None
    machine.trees["app"].answer.set()
    assert machine.places.kept == Kept()

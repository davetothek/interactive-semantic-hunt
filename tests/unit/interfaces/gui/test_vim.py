"""Test the keymap vim of the question of the Chat view.

The browser decides each key of the normal mode, with ``editing.js``,
which ``test_editing`` runs. These tests cover what the view does: the
classes and the scripts of the page, and each action the browser sends.
"""

import json
import subprocess
from pathlib import Path

from nicegui.testing.user import User

from ish.interfaces.gui import app, chat
from ish.settings import Settings
from tests.unit.interfaces.gui.test_app import (
    FakeSession,
    answered,
    chunk,
    sent,
    simulate,
)
from tests.unit.interfaces.test_editing import FAKE_PAGE, NODE, RULES, needs_node

VIM = Settings(keymap="vim")


def vim_session(settings: Settings = VIM) -> FakeSession:
    session = FakeSession()
    session.settings = settings
    session.answer = answered([chunk("alpha"), chunk("beta")])
    return session


def composer(window: app.Window) -> list[str]:
    return window.chat_view.composer_box.classes


def press(window: app.Window, **args: object) -> None:
    """Send what the script of the question sends to the view."""
    element = window.chat_view.question
    listener = next(
        each
        for each in element._event_listeners.values()
        if each.type == "keydown" and each.js_handler
    )
    with element:
        window.chat_view._composer_key(type("Event", (), {"args": args})())
    assert "ishField.key(event, open, act)" in listener.js_handler


class TestTheClassOfTheQuestion:
    def test_standard_is_the_default(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            assert "ish-vim" not in composer(window)

        simulate(vim_session(Settings()), test, tmp_path)

    def test_each_override_decides_for_the_window(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            assert "ish-vim" not in composer(window)

        settings = Settings(keymap="vim", gui_keymap="standard")
        simulate(vim_session(settings), test, tmp_path)

    def test_a_change_in_settings_takes_effect_at_once(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            widgets = window.settings_view._widgets
            with user:
                widgets["keymap"].set_value("vim")
            assert "ish-vim" in composer(window)
            with user:
                widgets["gui_keymap"].set_value("standard")
            assert "ish-vim" not in composer(window)
            user.find(marker="reset-gui_keymap").click()
            assert "ish-vim" in composer(window)
            text = (tmp_path / "config.toml").read_text()
            assert text == 'keymap = "vim"\n'

        simulate(vim_session(Settings()), test, tmp_path)

    def test_the_override_offers_to_follow_keymap(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            widgets = window.settings_view._widgets
            assert widgets["gui_keymap"].options[""] == "as keymap says"
            assert widgets["tui_keymap"].options[""] == "as keymap says"

        simulate(vim_session(), test, tmp_path)


class TestTheActionsOfTheNormalMode:
    def test_j_and_k_of_shift_select_the_sources(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            press(window, vim="aside(1)")
            assert view.selected is None
            await sent(window, "what resets?")
            chosen = []
            for action in ("aside(-1)", "aside(1)", "aside(1)", "aside(-1)"):
                press(window, vim=action)
                chosen.append(view.selected)
            assert chosen == [0, 1, 1, 0]

        simulate(vim_session(), test, tmp_path)

    def test_the_file_chords_go_between_answers(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            press(window, vim="file(1)")
            await sent(window, "what resets?")
            await sent(window, "why?")
            first, last = (turn.number for turn in view.turns)
            seen = []
            for action in ("file(-1)", "file(-1)", "file(1)", "file(1)"):
                press(window, vim=action)
                seen.append((view.panel_turn, view.selected))
            assert seen == [(first, 0), (first, 0), (last, 0), (last, 0)]

        simulate(vim_session(), test, tmp_path)

    def test_o_opens_the_selected_source(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            opened: list[object] = []
            window.open_in_editor = opened.append  # ty: ignore[invalid-assignment]
            await sent(window, "what resets?")
            press(window, vim="open")
            assert opened == []
            press(window, vim="aside(1)")
            press(window, vim="open")
            assert opened == [view.turns[-1].sources[0].chunk]

        simulate(vim_session(), test, tmp_path)

    def test_yy_copies_the_last_answer(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            copied: list[str] = []
            window.copy = lambda text, done: copied.append(text)  # ty: ignore[invalid-assignment]
            press(window, vim="copy")
            await user.should_see(chat.NO_ANSWER)
            await sent(window, "what resets?")
            press(window, vim="copy")
            assert copied == [chat.copy_text(window.chat_view.turns[-1].answer)]
            assert copied[0]

        simulate(vim_session(), test, tmp_path)

    def test_a_question_mark_shows_the_keys_of_vim(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            press(window, vim="quit")
            press(window, vim="keys")
            await user.should_see("undo")
            await user.should_see("the next or the previous source")

        simulate(vim_session(), test, tmp_path)

    def test_esc_with_no_list_on_screen_cancels_the_edit(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            with user:
                view.begin_edit()
            assert view.editing
            # The normal mode hides a list that the text of the field opens.
            with user:
                view.question.set_value("/re")
            press(window, escape=True, list=False)
            assert not view.editing

        simulate(vim_session(), test, tmp_path)


class TestAWriteOfTheViewStartsTheUndoAgain:
    def test_each_write_tells_the_script(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            told: list[str] = []
            view._on_field = told.append  # ty: ignore[invalid-assignment]

            def said(write) -> list[str]:
                told.clear()
                with user:
                    write()
                return list(told)

            await sent(window, "what resets?")
            assert told == ["sent"]
            assert said(view.begin_edit) == ["refresh"]
            assert said(view.cancel_edit) == ["refresh"]
            assert said(lambda: view.quote("the timer")) == ["refresh"]
            assert said(view.new_chat) == ["refresh"]
            with user:
                view.question.set_value("/re")
            assert said(lambda: view.pick_slash("/re", enter=False)) == ["refresh"]
            assert said(lambda: view.take_keymap("keymap", "standard")) == ["refresh"]

        simulate(vim_session(), test, tmp_path)


# The script of the question, as the page runs it on each keydown. Each
# event that reaches the server is a line of ``out``, in order.
TYPED = """
const composer = eval("(" + process.argv[3] + ")");
const out = [];
field.value = "";
field.setSelectionRange(0, 0);
field.dispatchEvent = () => out.push({input: field.value});
globalThis.emit = (args) => out.push({emit: args});
const type = (key, more = {}) => {
  const event = keydown(key, more);
  composer(event);
  // The browser does the rest of a key that no script takes.
  if (!event.defaultPrevented && !field.readOnly && key.length === 1) {
    const at = field.selectionStart;
    field.value = field.value.slice(0, at) + key + field.value.slice(at);
    field.setSelectionRange(at + 1, at + 1);
    out.push({input: field.value});
  }
};
for (const key of "wat resets the timer") type(key);
type("Escape");
for (const key of ["0", "l", "i", "h", "Escape", "$", "d", "b", "Enter"]) {
  type(key);
}
process.stdout.write(JSON.stringify(out));
"""


@needs_node
def test_the_script_and_the_view_agree_on_the_question(tmp_path: Path) -> None:
    """The value of the server is the value that the script leaves."""
    script = chat.COMPOSER_KEYS_SCRIPT.replace("LIST", "list").replace("CHAT", "chat")
    done = subprocess.run(
        [
            str(NODE),
            "-e",
            FAKE_PAGE + TYPED,
            str(RULES),
            str(RULES.parent / "editing_field.js"),
            script,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    events = json.loads(done.stdout)
    session = vim_session()

    async def test(user: User, window: app.Window) -> None:
        view = window.chat_view
        for event in events:
            with user:
                if "input" in event:
                    view.question.set_value(event["input"])
                    continue
                args = type("Event", (), {"args": event["emit"]})()
                waiting = view._composer_key(args)
                if waiting is not None:
                    await waiting

    simulate(session, test, tmp_path)
    assert session.asked == ["what resets the r"]


SCROLLED = """
const composer = eval("(" + process.argv[3] + ")");
const chat = {
  clientHeight: 300, scrollTop: 7, scrollHeight: 900, moved: [],
  scrollBy(x, y) { this.moved.push(y); },
};
globalThis.document.getElementById = (id) => (id === "chat" ? chat : null);
globalThis.emit = (args) => chat.moved.push(args);
composer(keydown("Escape"));
chat.moved = [];
for (const key of ["j", "1", "2", "j", "3", "k", "2", "J"]) composer(keydown(key));
composer(keydown("d", {ctrlKey: true}));
composer(keydown("u", {ctrlKey: true}));
process.stdout.write(JSON.stringify(chat.moved));
"""


@needs_node
def test_a_count_scrolls_the_chat_that_many_lines() -> None:
    script = chat.COMPOSER_KEYS_SCRIPT.replace("LIST", "list").replace("CHAT", "chat")
    done = subprocess.run(
        [
            str(NODE),
            "-e",
            FAKE_PAGE + SCROLLED,
            str(RULES),
            str(RULES.parent / "editing_field.js"),
            script,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    moved = json.loads(done.stdout)
    assert moved == [40, 480, -120, {"vim": "aside(1)"}, 150, -150]

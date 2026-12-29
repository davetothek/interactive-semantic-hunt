"""Test the keys that every view of ``ish gui`` shares.

One listener of the page shows the card of the keys, and one copies the
place of the source that shows. The status line of Search and of Chat holds
a bar of keys, and each entry of a bar is a button. A button with no text
has a name, and says on hover what it does.
"""

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from nicegui import ui
from nicegui.testing.user import User
from nicegui.testing.user_interaction import UserInteraction

from ish.domain.chunk import Chunk
from ish.interfaces import clipboard
from ish.interfaces.gui import app, chat, home, keys, palette, search, source_view
from ish.interfaces.vocabulary import (
    CHAT_HELP,
    HELP_LABELS,
    LARGE_KEY,
    ChatAction,
    HelpGroup,
    Shared,
)
from ish.settings import Settings
from tests.unit.interfaces.gui.test_app import (
    FakeSession,
    Opened,
    chunk,
    every_chunk,
    help_key,
    opened_all,
    ready,
    sent,
    simulate,
    view_read,
)
from tests.unit.interfaces.gui.test_chat import citing, kept_chats
from tests.unit.interfaces.gui.test_search import calls_of
from tests.unit.interfaces.gui.test_stop import Slow, composer_key, session_of, working

NODE = shutil.which("node")
# A run of CI fails without node, so no run of CI skips the JavaScript.
needs_node = pytest.mark.skipif(
    NODE is None and not os.environ.get("CI"),
    reason="node is not on PATH to run the scripts of the page",
)


def page_sends(window: app.Window, user: User, event: str) -> None:
    """Send *event*, as the listener of the page sends it."""
    UserInteraction(user, {window.anchor.client.layout}, None).trigger(event)


def copy_key(window: app.Window, user: User) -> None:
    """Press ctrl+y, as the page reports it while a source shows."""
    page_sends(window, user, keys.COPY_EVENT)


def texts(element: Any) -> list[str]:
    """Return the text of each label inside *element*, in order."""
    return [each.text for each in element.descendants() if isinstance(each, ui.label)]


def card(window: app.Window) -> dict[str, list[tuple[str, str]]]:
    """Return what the card of the keys shows: each heading, with its rows."""
    assert window.key_card.shown
    found: dict[str, list[tuple[str, str]]] = {}
    for group in window.key_card.dialog.descendants():
        if "key-group" not in group._markers:
            continue
        heading, rows = group.default_slot.children
        caps, does = rows.default_slot.children[::2], rows.default_slot.children[1::2]
        found[heading.text] = [
            (" ".join(texts(cap)), what.text)
            for cap, what in zip(caps, does, strict=True)
        ]
    return found


def bar(window: app.Window, view: str) -> list[str]:
    """Return each entry that the bar of *view* shows, as a person reads it."""
    box = window.key_bars[view].box
    return [
        " ".join(texts(b))
        for b in box.default_slot.children
        if b.visible and "ish-key-held" not in b.classes
    ]


def press_entry(
    window: app.Window, user: User, view: str, label: str, *, detail: int = 1
) -> None:
    """Click the entry *label* of the bar of *view*.

    *detail* is 2 for the second click of a double click, as the page counts.
    """
    button = window.key_bars[view].buttons[label]
    UserInteraction(user, {button}, None).trigger("click", {"detail": detail})


def tip_of(element: Any) -> str:
    """Return what *element* says on hover."""
    [tip] = [e for e in element.default_slot.children if isinstance(e, ui.tooltip)]
    # Esc closes a dialog at once, also while the tip of its button shows.
    assert tip.props["persistent"]
    return tip.text


@pytest.fixture
def clip(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Return what a desktop window copied, in order."""
    system: list[str] = []
    monkeypatch.setattr(clipboard, "copy", system.append)
    return system


EVERYWHERE = [
    (palette.OPEN_KEY, "find a command, a tree, or a recent search"),
    ("F1 ?", "show these keys"),
]


class TestTheCardOfTheKeys:
    """F1 and ``?`` did nothing in Trees and in Settings."""

    @pytest.mark.parametrize("view", ["search", "chat", "trees", "settings"])
    def test_it_shows_and_closes_in_every_view(self, tmp_path: Path, view: str) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value(view)
            help_key(user, window)
            # The keys that work everywhere come last.
            assert card(window)["View"][-2:] == EVERYWHERE
            help_key(user, window)
            assert not window.key_card.shown

        simulate(FakeSession(), test, tmp_path)

    @pytest.mark.parametrize(
        ("view", "headings"),
        [
            ("search", ["Query", "Results", "Preview", "View"]),
            ("chat", ["Question", "Sources", "Chats", "View"]),
            ("trees", ["View"]),
            ("settings", ["View"]),
        ],
    )
    def test_it_has_the_headings_of_the_vocabulary_in_their_order(
        self, tmp_path: Path, view: str, headings: list[str]
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value(view)
            help_key(user, window)
            assert list(card(window)) == headings
            assert headings == [str(g) for g in HelpGroup if str(g) in headings]

        simulate(FakeSession(), test, tmp_path)

    def test_the_keys_of_search(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            help_key(user, window)
            shown = card(window)
            assert shown["Query"] == [
                ("/", "go to the query"),
                ("alt+Enter", HELP_LABELS[Shared.ASK]),
                ("Tab", HELP_LABELS[Shared.COMPLETE]),
                ("Esc", "leave the query"),
            ]
            assert shown["Results"] == [
                ("Enter o", HELP_LABELS[Shared.OPEN]),
                ("ctrl+y y", HELP_LABELS[Shared.COPY]),
                ("↓ ↑", "move the mark, also from the query"),
                ("ctrl+n ctrl+p", "move the mark, also from the query"),
                ("j k", "move the mark"),
                ("click", "mark a result, and show it in the preview"),
                ("double click", "open it, as Enter does"),
            ]
            assert shown["Preview"] == [
                ("v", "read the whole file in the window"),
                ("alt+p", "show or hide the preview"),
            ]

        simulate(FakeSession(), test, tmp_path)

    def test_the_keys_of_chat(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            help_key(user, window)
            shown = card(window)
            assert shown["Question"] == [
                ("Enter", HELP_LABELS[Shared.ASK]),
                ("Shift+Enter", "a new line in the question"),
                ("Esc", CHAT_HELP[ChatAction.STOP]),
                ("/", f"{CHAT_HELP[ChatAction.COMMANDS]}, from an empty question"),
                ("↓ ↑", "move in the list of the commands"),
                ("Tab Enter", "take the marked command, or its value"),
                ("Esc", "close the list of the commands, or cancel /edit"),
                (LARGE_KEY, CHAT_HELP[ChatAction.LARGE]),
            ]
            assert shown["Sources"] == [
                ("ctrl+y", "copy the place of the open source, as path:line"),
                (chat.SOURCES_KEY, "hide or show the sources"),
            ]
            assert shown["Chats"] == [
                ("ctrl+n", CHAT_HELP[ChatAction.NEW]),
                (chat.CHATS_KEY, "hide or show the chats"),
                ("Shift+F10 Menu", "pin, unpin, or delete the focused chat"),
            ]
            assert shown["View"] == EVERYWHERE

        simulate(FakeSession(), test, tmp_path)

    def test_the_keymap_vim_adds_its_keys_to_their_groups(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            # The question of the normal mode takes "?" itself.
            composer_key(user, vim="keys")
            shown = card(window)
            assert ("dd cc S Y", "delete, change, or yank the line") in shown[
                "Question"
            ]
            assert ("o", HELP_LABELS[Shared.OPEN]) in shown["Sources"]
            assert ("yy", CHAT_HELP[ChatAction.COPY_ANSWER]) in shown["View"]
            # A long group goes on in the next column. A short one stays whole.
            groups = window.key_card.dialog.descendants()
            assert [
                "ish-key-long" in each.classes
                for each in groups
                if "key-group" in each._markers
            ] == [True, False, False, False]
            assert shown["View"][-2:] == EVERYWHERE
            composer_key(user, vim="keys")
            assert not window.key_card.shown

        simulate(FakeSession(settings=Settings(keymap="vim")), test, tmp_path)

    def test_it_never_shows_over_another_dialog_or_the_setup(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            help_key(user, window)
            assert not window.key_card.shown
            window.source_view.dialog.close()
            window.tabs.set_value(home.SETUP)
            help_key(user, window)
            assert not window.key_card.shown

        simulate(FakeSession(), test, tmp_path)

    def test_a_button_closes_it_and_esc_and_a_click_outside_may(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            help_key(user, window)
            # Quasar closes a dialog on Esc and on a click outside, unless
            # it is persistent.
            assert "persistent" not in window.key_card.dialog.props
            user.find(marker="key-close").click()
            assert not window.key_card.shown

        simulate(FakeSession(), test, tmp_path)

    def test_one_press_shows_it_after_a_reload_of_the_page(
        self, tmp_path: Path
    ) -> None:
        """The first press closed the card of the page before."""

        async def test(user: User, window: app.Window) -> None:
            help_key(user, window)
            assert window.key_card.shown
            await user.open("/")
            assert not window.key_card.shown
            help_key(user, window)
            assert card(window)["View"][-2:] == EVERYWHERE

        simulate(FakeSession(), test, tmp_path)

    def test_the_page_asks_for_it_in_one_place(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            body = window.anchor.client.body_html
            assert body.count(f'emitEvent("{keys.KEYS_EVENT}")') == 1
            assert body.count(f'emitEvent("{keys.COPY_EVENT}")') == 1

        simulate(FakeSession(), test, tmp_path)


# A page of one focused element, that runs a script and presses each key.
PRESSES = """
const {script, focus, dialogs, places, presses} =
  JSON.parse(require("fs").readFileSync(0, "utf8"));
let listener = null;
const sent = [];
const field = focus && {
  tagName: "BODY", readOnly: false, selectionStart: null, selectionEnd: null,
  ...focus, closest: (_name) => focus.normal ? {} : null,
};
const shown = (list) => list.map((there) => ({offsetParent: there ? {} : null}));
const dialog = (of) => ({querySelectorAll: () => shown(of)});
globalThis.document = {
  activeElement: field,
  addEventListener: (_name, run) => { listener = run; },
  querySelectorAll: (name) => name === ".q-dialog"
    ? dialogs.map(dialog) : shown(places),
};
globalThis.emitEvent = (name) => sent.push(name);
new Function(script)();
const out = presses.map((press) => {
  sent.length = 0;
  let kept = false;
  listener({ctrlKey: false, altKey: false, metaKey: false, shiftKey: false,
    getModifierState: () => false, preventDefault: () => { kept = true; }, ...press});
  return [sent.length > 0, kept];
});
process.stdout.write(JSON.stringify(out));
"""


def pressed(
    script: str,
    *presses: dict[str, Any],
    focus: dict[str, Any] | None = None,
    dialogs: tuple[list[bool], ...] = (),
    places: tuple[bool, ...] = (),
) -> list[list[bool]]:
    """Return whether each key acts, and whether the browser loses it.

    *focus* is the element with the focus. *dialogs* are the open dialogs,
    each with the sources it shows, and *places* the sources of the view.
    """
    page = {
        "script": script,
        "focus": focus,
        "dialogs": dialogs,
        "places": places,
        "presses": presses,
    }
    done = subprocess.run(
        [str(NODE), "-e", PRESSES],
        input=json.dumps(page),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(done.stdout)


ACTS, LEFT = [True, True], [False, False]
TYPED = {
    "tagName": "TEXTAREA",
    "value": "ab cd 🚀",
    "selectionStart": 2,
    "selectionEnd": 2,
}
CTRL_Y = {"key": "y", "ctrlKey": True}


@needs_node
class TestThePageDecidesOnF1AndTheQuestionMark:
    @pytest.mark.parametrize(
        "focus",
        [None, TYPED, {"tagName": "INPUT", "type": "text"}, {"tagName": "BUTTON"}],
    )
    def test_f1_acts_everywhere_and_the_browser_shows_no_help(self, focus: Any) -> None:
        assert pressed(keys.HELP_SCRIPT, {"key": "F1"}, focus=focus) == [ACTS]

    @pytest.mark.parametrize(
        ("focus", "acts"),
        [
            (None, True),
            ({"tagName": "BUTTON"}, True),
            ({"tagName": "INPUT", "type": "checkbox"}, True),
            # The box of a choice takes no text.
            ({"tagName": "INPUT", "type": "text", "readOnly": True}, True),
            ({"tagName": "INPUT", "type": "text"}, False),
            ({"tagName": "INPUT", "type": "search"}, False),
            (TYPED, False),
            # The normal mode of Vim sends the key itself.
            ({"tagName": "TEXTAREA", "readOnly": True}, False),
            ({"tagName": "DIV", "isContentEditable": True}, False),
        ],
    )
    def test_a_question_mark_in_a_field_is_text(self, focus: Any, acts: bool) -> None:
        [found] = pressed(keys.HELP_SCRIPT, {"key": "?", "shiftKey": True}, focus=focus)
        assert found == (ACTS if acts else LEFT)

    def test_a_modifier_or_an_input_method_keeps_the_key(self) -> None:
        assert (
            pressed(
                keys.HELP_SCRIPT,
                {"key": "F1", "ctrlKey": True},
                {"key": "F1", "altKey": True},
                {"key": "?", "metaKey": True},
                {"key": "?", "isComposing": True},
                {"key": "?", "keyCode": 229},
                {"key": "a"},
            )
            == [LEFT] * 6
        )


@needs_node
class TestThePageDecidesOnCtrlY:
    """ctrl+y is redo in a field of a browser on Linux and on Windows."""

    def test_it_copies_while_a_source_shows(self) -> None:
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=(True,)) == [ACTS]
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=(True,), focus=TYPED) == [ACTS]

    def test_the_browser_keeps_it_with_no_source_open(self) -> None:
        for places in ((), (False,)):
            assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=places, focus=TYPED) == [
                LEFT
            ]

    def test_the_browser_keeps_it_for_a_selection_in_a_field(self) -> None:
        chosen = {**TYPED, "selectionEnd": 5}
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=(True,), focus=chosen) == [LEFT]

    def test_the_block_cursor_of_vim_is_no_selection(self) -> None:
        block = {**TYPED, "selectionEnd": 3, "normal": True}
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=(True,), focus=block) == [ACTS]
        emoji = {**block, "selectionStart": 6, "selectionEnd": 8}
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=(True,), focus=emoji) == [ACTS]
        chosen = {**block, "selectionEnd": 4}
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=(True,), focus=chosen) == [LEFT]

    def test_an_open_dialog_copies_its_own_source_alone(self) -> None:
        behind = (True,)
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, places=behind, dialogs=([],)) == [LEFT]
        assert pressed(keys.COPY_SCRIPT, CTRL_Y, dialogs=([True],)) == [ACTS]

    def test_another_key_or_modifier_stays_with_the_browser(self) -> None:
        assert (
            pressed(
                keys.COPY_SCRIPT,
                {"key": "y"},
                {**CTRL_Y, "shiftKey": True},
                {**CTRL_Y, "altKey": True},
                {"key": "y", "metaKey": True},
                {**CTRL_Y, "key": "x"},
                {**CTRL_Y, "isComposing": True},
                places=(True,),
            )
            == [LEFT] * 6
        )


class TestCtrlYCopiesThePlace:
    """The window copied with ``y`` alone, and only outside the query."""

    def test_in_search_and_y_does_the_same(
        self, tmp_path: Path, clip: list[str]
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            copy_key(window, user)
            await user.should_see("Copied alpha.py:1")
            assert clip == ["/tree/src/alpha.py:1"]
            user.find(marker="keys").trigger("key", letter("y"))
            await until(lambda: len(clip) == 2)
            assert clip[1] == clip[0]

        simulate(FakeSession(), test, tmp_path, native=True)

    def test_in_read_file(self, tmp_path: Path, clip: list[str]) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.search_view.move(1)
                window.search_view.read_selected()
            await view_read()
            # The mark behind the view can move, and the view keeps its file.
            window.search_view.move(-1)
            copy_key(window, user)
            await user.should_see("Copied beta.py:")
            assert clip[0].startswith("/tree/src/beta.py:")

        simulate(FakeSession(), test, tmp_path, native=True)

    def test_on_an_open_source_of_chat(self, tmp_path: Path, clip: list[str]) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha", 7))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await sent(window, "what resets?")
            copy_key(window, user)
            assert clip == []
            window.chat_view.select_source(1, 0)
            copy_key(window, user)
            await user.should_see("Copied alpha.py:7")
            assert clip == ["/tree/src/alpha.py:7"]

        simulate(session, test, tmp_path, native=True)

    def test_nowhere_else(self, tmp_path: Path, clip: list[str]) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            help_key(user, window)
            copy_key(window, user)
            help_key(user, window)
            window.tabs.set_value("trees")
            copy_key(window, user)
            await asyncio.sleep(0.05)
            assert clip == []

        simulate(FakeSession(), test, tmp_path, native=True)

    def test_a_file_name_keeps_no_control_character(
        self, tmp_path: Path, clip: list[str]
    ) -> None:
        """A paste can end in a terminal."""

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.copy_place(
                    Chunk(
                        Path("/tree/a\x1b[2J.py"), "", "function", "python", "a", 3, 3
                    )
                )
            await until(lambda: bool(clip))
            assert clip == ["/tree/a[2J.py:3"]

        simulate(FakeSession(), test, tmp_path, native=True)


def letter(key: str) -> dict[str, Any]:
    """Return the event of *key* that the keyboard element reports."""
    held = dict.fromkeys(("altKey", "ctrlKey", "metaKey", "shiftKey"), False)
    return {
        **held,
        "action": "keydown",
        "repeat": False,
        "key": key,
        "code": "",
        "location": 0,
    }


async def until(test: Any) -> None:
    """Wait until *test* holds."""
    for _ in range(100):
        if test():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("It never came.")


class TestACopySaysTheSameEverywhere:
    def test_for_two_seconds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        said: list[tuple[str, dict[str, Any]]] = []
        page: list[str] = []
        monkeypatch.setattr(ui.clipboard, "write", page.append)
        monkeypatch.setattr(ui, "notify", lambda text, **how: said.append((text, how)))

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            window.search_view.copy_path()
            window.chat_view.copy("Reply.")
            window.copy("lines", "the lines.")
            assert said == [
                ("Copied alpha.py:1", {"timeout": 2000}),
                ("Copied the answer.", {"timeout": 2000}),
                ("Copied the lines.", {"timeout": 2000}),
            ]

        simulate(FakeSession(), test, tmp_path)

    def test_the_source_view_names_what_it_copied(self) -> None:
        assert source_view.COPIED == "Copied the lines."
        assert source_view.COPIED_SELECTION == "Copied the selection."


class TestTheBarOfTheKeys:
    """Chat had no key bar, and no entry of the bar of Search took a click."""

    def test_search(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            assert bar(window, "search") == [
                "↵ open",
                "ctrl+y copy",
                "alt+↵ ask",
                "tab complete",
                "f1 keys",
                f"{palette.OPEN_KEY} commands",
            ]

        simulate(FakeSession(), test, tmp_path)

    def test_search_names_open_and_copy_while_a_result_is_marked(
        self, tmp_path: Path
    ) -> None:
        """A click on either did nothing, and said nothing."""

        async def test(user: User, window: app.Window) -> None:
            view = window.search_view
            rest = [
                "alt+↵ ask",
                "tab complete",
                "f1 keys",
                f"{palette.OPEN_KEY} commands",
            ]
            marked = ["↵ open", "ctrl+y copy"]
            assert bar(window, "search") == rest
            await every_chunk(window)
            assert bar(window, "search") == [*marked, *rest]
            with user:
                view.show_results([], [], scored=False)
            assert bar(window, "search") == rest
            await every_chunk(window)
            assert bar(window, "search") == [*marked, *rest]
            with user:
                view.show_empty()
            assert bar(window, "search") == rest

        simulate(FakeSession(), test, tmp_path)

    def test_chat(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            assert bar(window, "chat") == [
                "↵ ask",
                "f1 keys",
                "/ commands",
                f"{chat.CHATS_KEY} chats",
                "ctrl+n new",
                "ctrl+g large",
            ]

        simulate(FakeSession(), test, tmp_path)

    def test_chat_names_copy_while_a_source_is_open(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await sent(window, "what resets?")
            assert "ctrl+y copy" not in bar(window, "chat")
            window.chat_view.select_source(1, 0)
            assert bar(window, "chat")[:2] == ["ctrl+y copy", "↵ ask"]
            # The page finds no card in a panel that the person hid.
            window.chat_view.show_panel(chat.SOURCES, False)
            assert "ctrl+y copy" not in bar(window, "chat")
            window.chat_view.show_panel(chat.SOURCES, True)
            assert "ctrl+y copy" in bar(window, "chat")
            window.chat_view.start_chat()
            assert "ctrl+y copy" not in bar(window, "chat")

        simulate(session, test, tmp_path)

    def test_chat_names_stop_while_an_answer_runs(self, tmp_path: Path) -> None:
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            assert "esc stop" not in bar(window, "chat")
            await working(user, window, answer, "what resets?")
            shown = bar(window, "chat")
            assert shown[:3] == ["esc stop", "↵ ask", "f1 keys"]
            press_entry(window, user, "chat", "stop")
            assert "esc stop" not in bar(window, "chat")
            await until(lambda: bool(answer.late))

        simulate(session_of(answer), test, tmp_path)

    def test_stop_comes_and_goes_and_moves_no_other_entry(self, tmp_path: Path) -> None:
        """It pushed ``ask`` away, and ``keys`` came under the mouse."""
        answer = Slow()

        def places(window: app.Window) -> list[str]:
            """Return each entry that takes room, in order."""
            box = window.key_bars["chat"].box
            return [" ".join(texts(b)) for b in box.default_slot.children if b.visible]

        async def test(user: User, window: app.Window) -> None:
            stop = window.key_bars["chat"].buttons["stop"]
            before = places(window)
            # The room of the entry is at the start, where it leaves no gap.
            assert before[0] == "esc stop"
            assert "ish-key-held" in stop.classes
            await working(user, window, answer, "what resets?")
            assert places(window) == before
            assert "ish-key-held" not in stop.classes
            window.chat_view.stop_answer()
            assert places(window) == before
            assert "ish-key-held" in stop.classes
            await until(lambda: bool(answer.late))

        simulate(session_of(answer), test, tmp_path)

    def test_a_double_click_on_ask_asks_and_does_no_more(self, tmp_path: Path) -> None:
        """Its second click showed the card of the keys over the answer."""
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("what resets?")
            press_entry(window, user, "chat", "ask")
            await until(answer.works.is_set)
            # Whatever entry lies under the mouse then, it does not act.
            for label in window.key_bars["chat"].buttons:
                press_entry(window, user, "chat", label, detail=2)
            assert not window.key_card.shown
            assert view._running is not None
            assert view.question.value == ""
            assert view.panel_shown(chat.CHATS)
            assert not view.large
            view.stop_answer()
            await until(lambda: bool(answer.late))

        simulate(session_of(answer), test, tmp_path)

    def test_a_double_click_on_stop_stops_and_does_no_more(
        self, tmp_path: Path
    ) -> None:
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "what resets?")
            press_entry(window, user, "chat", "stop")
            press_entry(window, user, "chat", "keys", detail=2)
            assert not window.key_card.shown
            press_entry(window, user, "chat", "commands", detail=2)
            assert window.chat_view.question.value == ""
            await until(lambda: bool(answer.late))

        simulate(session_of(answer), test, tmp_path)

    def test_a_double_click_in_search_runs_nothing_in_chat(
        self, tmp_path: Path
    ) -> None:
        """Chat shows after the first click, with its bar under the mouse."""

        async def test(user: User, window: app.Window) -> None:
            asked: list[str] = []

            async def ask_in_chat(question: str) -> None:
                asked.append(question)

            window.ask_in_chat = ask_in_chat  # type: ignore[method-assign]
            window.search_view.query.set_value("what resets?")
            press_entry(window, user, "search", "ask")
            press_entry(window, user, "search", "ask", detail=2)
            press_entry(window, user, "chat", "keys", detail=2)
            await until(lambda: bool(asked))
            await asyncio.sleep(0.05)
            assert asked == ["what resets?"]
            assert not window.key_card.shown

        simulate(FakeSession(), test, tmp_path)

    def test_vim_adds_the_keys_of_the_normal_mode_at_once(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await sent(window, "what resets?")
            window.chat_view.select_source(1, 0)
            assert "yy copy answer" not in bar(window, "chat")
            window.show_keymap("keymap", "vim")
            shown = bar(window, "chat")
            assert shown[:2] == ["o open", "ctrl+y copy"]
            assert shown.index("yy copy answer") == shown.index("ctrl+g large") - 1

        simulate(session, test, tmp_path)

    def test_each_entry_is_a_button_with_a_name_and_a_tip(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            for shown in window.key_bars.values():
                for button in shown.buttons.values():
                    assert isinstance(button, ui.button)
                    assert tip_of(button)
            copy = window.key_bars["search"].buttons["copy"]
            assert copy.props["aria-label"] == "Copy, ctrl+y"
            assert tip_of(copy) == "Copy the place of the result, as path:line"
            new = window.key_bars["chat"].buttons["new"]
            assert new.props["aria-label"] == "New, ctrl+n"
            assert tip_of(new) == "Start a new chat"

        simulate(FakeSession(), test, tmp_path)

    def test_a_click_leaves_the_focus_where_it_was(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            for shown in window.key_bars.values():
                for button in shown.buttons.values():
                    scripts = {
                        each.type: each.js_handler
                        for each in button._event_listeners.values()
                    }
                    assert "preventDefault()" in scripts["mousedown"]

        simulate(FakeSession(), test, tmp_path)

    def test_the_page_fits_the_bar_and_each_bar_keeps_keys(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            for shown in window.key_bars.values():
                kept = [n for n, b in shown.buttons.items() if keys.KEEP in b.props]
                assert kept == ["keys"]
            assert f"<script>{keys.FIT_SCRIPT}</script>" in (
                window.anchor.client.body_html
            )

        simulate(FakeSession(), test, tmp_path)

    def test_a_click_in_search_runs_the_action(
        self, tmp_path: Path, clip: list[str]
    ) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            press_entry(window, user, "search", "open")
            await opened_all()
            assert [file for _words, file in opened.commands] == [
                Path("/tree/src/alpha.py")
            ]
            press_entry(window, user, "search", "copy")
            await until(lambda: clip == ["/tree/src/alpha.py:1"])
            press_entry(window, user, "search", "keys")
            assert window.key_card.shown
            press_entry(window, user, "search", "keys")
            assert not window.key_card.shown
            press_entry(window, user, "search", "commands")
            assert window.palette.dialog.value
            window.palette.dialog.close()
            window.search_view.query.set_value("ty")
            press_entry(window, user, "search", "complete")
            assert window.search_view.query.value == "type:"
            await user.should_see("code  doc")
            window.search_view.query.set_value("reset")
            press_entry(window, user, "search", "complete")
            await user.should_see(search.NO_FILTER)

        simulate(FakeSession(), test, tmp_path, start=opened, native=True)

    def test_ask_in_search_takes_the_query_to_chat(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            asked: list[str] = []

            async def ask_in_chat(question: str) -> None:
                asked.append(question)

            window.ask_in_chat = ask_in_chat  # type: ignore[method-assign]
            window.search_view.query.set_value("what resets?")
            press_entry(window, user, "search", "ask")
            await until(lambda: asked == ["what resets?"])

        simulate(FakeSession(), test, tmp_path)

    def test_a_click_in_chat_runs_the_action(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("what resets?")
            press_entry(window, user, "chat", "ask")
            await until(lambda: bool(view.turns) and view._running is None)
            view.select_source(1, 0)
            press_entry(window, user, "chat", "open")
            await opened_all()
            assert len(opened.commands) == 1
            press_entry(window, user, "chat", "copy")
            await user.should_see("Copied alpha.py:1")
            press_entry(window, user, "chat", "copy answer")
            await user.should_see("Copied the answer.")
            press_entry(window, user, "chat", "large")
            assert view.large
            press_entry(window, user, "chat", "chats")
            assert not view.panel_shown(chat.CHATS)
            press_entry(window, user, "chat", "keys")
            assert window.key_card.shown
            window.key_card.close()
            press_entry(window, user, "chat", "new")
            assert view.turns == []

        simulate(session, test, tmp_path, start=opened)

    def test_open_and_copy_with_no_open_source_do_nothing(self, tmp_path: Path) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            press_entry(window, user, "chat", "open")
            press_entry(window, user, "chat", "copy")
            await opened_all()
            assert opened.commands == []

        simulate(FakeSession(), test, tmp_path, start=opened)

    def test_commands_lists_the_commands_and_keeps_a_draft(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            called = calls_of(view.question)
            press_entry(window, user, "chat", "commands")
            assert view.question.value == "/"
            assert view.slash_list.visible
            assert called.count("focus") == 1
            # Esc closed the list, and the entry shows it again.
            view.close_slash()
            assert not view.slash_list.visible
            press_entry(window, user, "chat", "commands")
            assert view.slash_list.visible
            view.question.set_value("a draft")
            press_entry(window, user, "chat", "commands")
            assert view.question.value == "a draft"
            await user.should_see(chat.DRAFT_FIRST)

        simulate(FakeSession(), test, tmp_path)

    def test_ask_takes_the_marked_command_as_enter_does(self, tmp_path: Path) -> None:
        """The click sent ``/ne``, which is no command, and the text was lost."""

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            press_entry(window, user, "chat", "commands")
            view.question.set_value("/ne")
            view.show_slash("/ne")
            press_entry(window, user, "chat", "ask")
            await asyncio.sleep(0.05)
            assert view.question.value == "/new"
            await user.should_not_see("is no command")
            # The whole name runs, as it does on Enter.
            view.show_slash("/new")
            press_entry(window, user, "chat", "ask")
            await until(lambda: view.question.value == "")
            assert not view.slash_list.visible

        simulate(FakeSession(), test, tmp_path)

    def test_commands_leaves_the_normal_mode_of_vim(self, tmp_path: Path) -> None:
        """The normal mode shows no list of the commands."""

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            ran: list[str] = []
            window.chat_view._on_field = ran.append  # type: ignore[method-assign]
            press_entry(window, user, "chat", "commands")
            assert ran == ["insert"]

        simulate(FakeSession(settings=Settings(keymap="vim")), test, tmp_path)


# A footer of one status text and one bar, as wide as the case says.
FITS = """
const {script, keep, width, text, entries} =
  JSON.parse(require("fs").readFileSync(0, "utf8"));
const element = ([name, wide, state]) => {
  const has = new Set(name === "keys" ? [keep] : []);
  return {name, wide, has, offsetParent: state === "hidden" ? null : {},
    setAttribute: (each) => has.add(each), removeAttribute: (each) => has.delete(each),
    hasAttribute: (each) => has.has(each)};
};
const all = entries.map(element);
const dropped = (each) => each.has.has("data-ish-dropped");
const bar = {children: all, offsetParent: {}};
const other = {children: [], offsetParent: null};
const used = () => all.filter((each) => each.offsetParent && !dropped(each))
  .reduce((sum, each) => sum + each.wide, 0);
const status = {scrollWidth: text,
  get clientWidth() { return Math.max(0, footer.clientWidth - used()); }};
const footer = {children: [], clientWidth: width,
  get scrollWidth() { return Math.max(this.clientWidth, used()); },
  querySelectorAll: () => [other, bar], querySelector: () => status};
let waiting = [];
let changed = null;
globalThis.document = {querySelector: () => footer};
globalThis.requestAnimationFrame = (run) => waiting.push(run);
globalThis.ResizeObserver = class { constructor(run) { changed = run; } observe() {} };
globalThis.MutationObserver = class { observe() {} };
const frame = () => { const ran = waiting; waiting = []; ran.forEach((run) => run()); };
const left = () => all.filter((each) => each.offsetParent && !dropped(each))
  .map((each) => each.name);
new Function(script)();
frame();
const out = [left()];
// A wider window has room for each entry again.
footer.clientWidth = 5000;
changed();
changed();
out.push(waiting.length);
frame();
out.push(left());
process.stdout.write(JSON.stringify(out));
"""


# The entries of the bar of ``TestThePageFitsTheBar`` that can show, 445 px wide.
ROOMY = ["stop", "ask", "keys", "commands", "chats", "large"]


@needs_node
class TestThePageFitsTheBar:
    """No test ran the script, so the bar could run out of a narrow window."""

    ENTRIES = (
        ("stop", 65, ""),
        ("open", 55, "hidden"),
        ("ask", 50, ""),
        ("keys", 60, ""),
        ("commands", 90, ""),
        ("chats", 90, ""),
        ("large", 90, ""),
    )

    def fitted(self, width: int, text: int = 0) -> list[str]:
        """Return the entries that a footer of *width* keeps beside a *text*."""
        page = {
            "script": keys.FIT_SCRIPT,
            "keep": keys.KEEP,
            "width": width,
            "text": text,
            "entries": self.ENTRIES,
        }
        done = subprocess.run(
            [str(NODE), "-e", FITS],
            input=json.dumps(page),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        first, asked, wide = json.loads(done.stdout)
        # Two changes of one frame fit the bar once.
        assert asked == 1
        assert wide == ROOMY
        return first

    @pytest.mark.parametrize(
        ("width", "left"),
        [
            (445, ROOMY),
            (444, ROOMY[:5]),
            (300, ROOMY[:4]),
            (200, ["stop", "ask", "keys"]),
            (130, ["stop", "keys"]),
            (60, ["keys"]),
            (10, ["keys"]),
        ],
    )
    def test_it_drops_the_last_entries_first_and_never_keys(
        self, width: int, left: list[str]
    ) -> None:
        assert self.fitted(width) == left

    def test_the_status_text_keeps_its_room(self) -> None:
        # The whole text fits, or it has the room that the script leaves it.
        assert self.fitted(445 + 100, text=100) == ROOMY
        assert self.fitted(445 + 100, text=101) == ROOMY[:5]
        assert self.fitted(445 + keys.STATUS_ROOM, text=900) == ROOMY
        assert self.fitted(444 + keys.STATUS_ROOM, text=900) == ROOMY[:5]


class TestEachIconButtonSaysWhatItDoes:
    def test_it_has_a_name_and_a_tip(self, tmp_path: Path) -> None:
        session, _store = kept_chats(tmp_path, "boot")

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            await user.should_see(marker="chat-more")
            with user:
                window.search_view.add_chip("type:code")
                window.search_view.read_selected()
            await view_read()
            found = 0
            for element in window.anchor.client.elements.values():
                if not isinstance(element, ui.button) or not element.props.get("icon"):
                    continue
                if element.text or texts(element) or not element.visible:
                    continue
                found += 1
                assert element.props.get("aria-label"), element
                assert element.props.get("title") or tip_of(element), element
            assert found > 10

        simulate(session, test, tmp_path)

    def test_the_name_says_which_option_or_tree_it_acts_on(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("settings")
            [reset] = user.find(marker="reset-gui_theme").elements
            assert reset.props["aria-label"] == "Use the default of gui_theme"
            assert tip_of(reset) == "Use the default"
            window.tabs.set_value("trees")
            await user.should_see(marker="tree-menu")
            for more in user.find(marker="tree-menu").elements:
                assert more.props["aria-label"].startswith("More for ")
                assert tip_of(more) == "More"

        simulate(FakeSession(), test, tmp_path)

    def test_the_tip_names_the_key(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.chat_view
            assert tip_of(view.large_button) == (
                "Make the question field large, or small again · ctrl+g"
            )
            assert tip_of(view._toggles[chat.CHATS]) == (
                f"Hide the chats · {chat.CHATS_KEY}"
            )
            assert tip_of(window.gear) == "Settings"
            [copy] = user.find(marker="copy-path").elements
            assert copy.props["aria-label"] == "Copy path"
            # The button shows the key of the bar, one key on every surface.
            assert texts(copy) == [keys.COPY_KEY]
            assert tip_of(copy) == (
                "Copy the place of the result, as path:line · ctrl+y, y"
            )
            [new] = user.find(marker="new-chat").elements
            assert "ctrl+n" in texts(new)

        simulate(FakeSession(), test, tmp_path)

    def test_each_place_of_the_rail_says_what_it_holds(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            tips = [
                tip_of(user.find(marker=f"view-{name}").elements.pop())
                for name in app.NAMES
            ]
            assert tips == [
                "Search the tree",
                "Ask about the tree, or go on with a kept chat",
                "Open, refresh, and watch a tree",
            ]

        simulate(FakeSession(), test, tmp_path)


class TestOneClickAndTwo:
    """One click marks a result, and two do what Enter does."""

    def test_a_double_click_opens_the_result(self, tmp_path: Path) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            row = user.find(marker="result-1")
            row.trigger("click", {"mark": True})
            assert window.search_view.selected == 1
            row.trigger("click", {"open": True})
            await opened_all()
            assert [file for _words, file in opened.commands] == [
                Path("/tree/src/beta.py")
            ]
            assert window.source_view.dialog is None

        simulate(FakeSession(), test, tmp_path, start=opened)

    def test_a_double_click_opens_the_row_under_the_mouse(self, tmp_path: Path) -> None:
        """A key can move the mark between the two clicks."""
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="result-1").trigger("click", {"open": True})
            await opened_all()
            assert window.search_view.selected == 1
            assert [file for _words, file in opened.commands] == [
                Path("/tree/src/beta.py")
            ]

        simulate(FakeSession(), test, tmp_path, start=opened)

    @needs_node
    def test_the_page_waits_for_a_second_click_on_the_marked_result(self) -> None:
        script = """
const {script, clicks} = JSON.parse(require("fs").readFileSync(0, "utf8"));
const sent = [];
let waiting = null;
globalThis.window = {};
globalThis.setTimeout = (run) => { waiting = run; return 1; };
globalThis.clearTimeout = () => { waiting = null; };
const run = new Function("emit", `return ${script}`)((what) => sent.push(what));
for (const [marked, detail] of clicks) {
  run({detail, currentTarget: {classList: {contains: () => marked}}});
}
if (waiting) waiting();
process.stdout.write(JSON.stringify(sent));
"""

        def clicked(*clicks: tuple[bool, int]) -> list[dict[str, bool]]:
            done = subprocess.run(
                [str(NODE), "-e", script],
                input=json.dumps({"script": search.ROW_SCRIPT, "clicks": clicks}),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            return json.loads(done.stdout)

        assert clicked((False, 1)) == [{"mark": True}]
        assert clicked((True, 1)) == [{"read": True}]
        assert clicked((False, 1), (True, 2)) == [{"mark": True}, {"open": True}]
        # Two clicks on a marked result open the editor, and no source view.
        assert clicked((True, 1), (True, 2)) == [{"open": True}]
        assert clicked((True, 1), (True, 2), (True, 3)) == [{"open": True}]

    @needs_node
    def test_an_arrow_in_the_list_moves_the_mark_and_scrolls_nothing(self) -> None:
        """The browser scrolled the list too, so its first row went away."""
        script = """
const {script, inside} = JSON.parse(require("fs").readFileSync(0, "utf8"));
const listeners = {};
globalThis.window = {};
globalThis.document = {
  activeElement: {tagName: "DIV", closest: () => inside ? {} : null},
  addEventListener: (name, run) => { listeners[name] = run; },
  querySelector: () => ({offsetParent: {}}),
};
new Function(script)();
const out = ["ArrowDown", "ArrowUp", "/", "j"].map((key) => {
  let kept = false;
  listeners.keydown({key, preventDefault: () => { kept = true; }});
  return kept;
});
process.stdout.write(JSON.stringify(out));
"""
        code = search.KEYS_SCRIPT.replace("<script>", "").replace("</script>", "")
        for inside, taken in ((True, [True, True, True, False]), (False, [False] * 2)):
            done = subprocess.run(
                [str(NODE), "-e", script],
                input=json.dumps({"script": code, "inside": inside}),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            assert json.loads(done.stdout)[: len(taken)] == taken


class TestTheFieldOfTheViewTakesTheFocus:
    def test_after_a_click_on_the_place_that_shows(self, tmp_path: Path) -> None:
        """No panel shows anew then, so the focus stayed on the tab."""

        async def test(user: User, window: app.Window) -> None:
            query = calls_of(window.search_view.query)
            question = calls_of(window.chat_view.question)
            user.find(marker="view-search").click()
            assert (query, question) == (["focus"], [])
            window.tabs.set_value("chat")
            user.find(marker="view-chat").click()
            assert (query, question) == (["focus"], ["focus"])
            window.tabs.set_value("trees")
            window.focus_field()
            assert (query, question) == (["focus"], ["focus"])

        simulate(FakeSession(), test, tmp_path)

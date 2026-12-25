"""Test the settings screen on F2, the keys on F1, and the frame both windows share.

A change on the settings screen writes one option to the config file of
the user, which the suite keeps in a temporary directory. A source above
that file wins over it, so the screen names the source and writes nothing.
"""

import asyncio
from pathlib import Path

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Input, OptionList, Static

from ish.interfaces.places import Place
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.frame import (
    Framed,
    ModalInput,
    fitting,
    key_bar,
    mode_part,
    side_part,
)
from ish.interfaces.tui.keymap import Modes
from ish.interfaces.tui.screens import Choice, SettingsScreen
from ish.settings import Settings, user_config_path
from tests.unit.interfaces.tui.fakes import (
    FakeSession,
    Session,
    _ready,
    ask,
    drawn_parts,
    row_text,
    unreadable,
)

# The rows of the screen, in order.
ROWS = [
    "tui_theme",
    "keymap",
    "tui_keymap",
    "tui_kind_style",
    "tui_preview",
    "tui_group",
]


def run(coro):
    """Run one async body. The suite has no asyncio plugin."""
    return asyncio.run(coro)


def written() -> str:
    path = user_config_path()
    return path.read_text() if path.exists() else ""


def rows(app: App) -> list[str]:
    listed = app.screen.query_one("#choices", OptionList)
    return [
        " ".join(listed.get_option_at_index(i).prompt.plain.split())
        for i in range(listed.option_count)
    ]


async def change(app: App, pilot, row: int, *keys: str) -> None:
    """Open the settings, mark *row*, and press *keys* on it."""
    await pilot.press("f2")
    await pilot.pause()
    assert isinstance(app.screen, SettingsScreen)
    await pilot.press(*(["down"] * row), *keys)
    await pilot.pause()


def notices(app: App) -> list[str]:
    return [n.message for n in app._notifications]


class TestChoice:
    def test_a_switch_shows_on_and_off(self) -> None:
        choice = Choice("tui_preview", "Preview", (True, False), True)
        assert choice.shown() == "on"
        choice.value = False
        assert choice.shown() == "off"

    def test_a_step_goes_round_the_end(self) -> None:
        choice = Choice("tui_group", "Group", ("auto", "grouped", "flat"), "flat")
        assert choice.stepped(1) == "auto"
        assert choice.stepped(-1) == "grouped"

    def test_a_value_no_choice_offers_steps_to_the_first(self) -> None:
        choice = Choice("tui_theme", "Theme", ("a", "b"), "gone")
        assert choice.stepped(1) == "a"

    def test_the_line_names_a_source_above_the_user_file(self) -> None:
        choice = Choice("tui_keymap", "Keymap", ("standard", "vim"), "vim", "ISH_X")
        assert choice.line().plain == " Keymap            vim  set by ISH_X"


class TestTheSettingsScreen:
    @pytest.mark.parametrize(
        "theme", ["ish-paper", "ish-ink", "ansi-dark", "ansi-light"]
    )
    def test_each_part_of_the_marked_option_reads(self, theme: str) -> None:
        """Issue #361: under ansi-dark the green value faded into the highlight.

        The value keeps the accent where the accent reads on the
        highlight, and takes the foreground of the highlight elsewhere.
        """
        app = IshApp(FakeSession(), Path("."), theme=theme)

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f2")
                await pilot.pause()
                listed = app.screen.query_one("#choices", OptionList)
                assert listed.highlighted == 0
                assert unreadable(listed, 0) == []
                value = dict(drawn_parts(listed, 0))[theme]
                cursor = listed.get_component_rich_style(
                    "option-list--option-highlighted"
                )
                return value.color, cursor.color, app.theme_variables["accent"]

        color, cursor, accent = run(body())
        if theme.startswith("ansi"):
            assert color == cursor
        else:
            assert color is not None
            assert color.get_truecolor().hex == accent.lower()

    def test_f2_lists_the_options_with_their_values(self) -> None:
        app = IshApp(FakeSession(), Path("."), theme="ish-ink")

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f2")
                await pilot.pause()
                return [c.name for c in app.screen.choices], rows(app)

        names, shown = run(body())
        assert names == ROWS
        assert shown == [
            "Theme ish-ink",
            "Keymap standard",
            "Terminal keymap as Keymap says",
            "Kind column text",
            "Preview at start on",
            "Group at start auto",
        ]
        assert written() == ""

    def test_the_screen_names_the_file_it_writes(self, monkeypatch) -> None:
        def where(app: IshApp) -> str:
            return str(app.screen.query_one("#where", Static).content)

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f2")
                await pilot.pause()
                outside = where(app)
                await pilot.press("escape")
                monkeypatch.setenv("HOME", str(user_config_path().parents[2]))
                await pilot.press("f2")
                await pilot.pause()
                return outside, where(app)

        app = IshApp(FakeSession(), Path("."))
        outside, inside = run(body())
        assert outside == f"A change is written to {user_config_path()}"
        tail = user_config_path().relative_to(user_config_path().parents[2])
        assert inside == f"A change is written to ~/{tail}"

    def test_the_keymap_is_written_and_taken_at_once(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await change(app, pilot, 1, "enter")
                shown = rows(app)[1]
                await pilot.press("escape")
                await pilot.pause()
                # With the screen closed, Esc of the query goes to the normal mode.
                await pilot.press("escape")
                await pilot.pause()
                return shown, app.modes.normal, app._exit

        shown, normal, ended = run(body())
        assert written() == 'keymap = "vim"\n'
        assert shown == "Keymap vim"
        assert (normal, ended) == (True, False)

    def test_the_theme_is_written_once(self) -> None:
        app = IshApp(FakeSession(), Path("."), theme="ish-ink")

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await change(app, pilot, 0, "enter")
                chosen = app.theme
                assert written() == f'tui_theme = "{chosen}"\n'
                # Write something else, so a second write of the end shows.
                user_config_path().write_text("# kept\n")
                await pilot.press("q")
                await pilot.pause()
                await pilot.press("ctrl+q")
                await pilot.pause()
                return chosen

        chosen = run(body())
        assert chosen != "ish-ink"
        assert written() == "# kept\n"
        assert app.theme_failure == ""

    def test_the_kind_style_draws_the_list_again(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                before = row_text(app, 0)
                await change(app, pilot, 3, "right", "right")
                return before, row_text(app, 0)

        before, after = run(body())
        assert written() == 'tui_kind_style = "none"\n'
        assert before.startswith(" fn  alpha")
        assert after.startswith(" alpha")

    def test_the_two_options_of_the_start_are_written(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await change(app, pilot, 4, "space")
                await pilot.press("down", "left")
                await pilot.pause()
                return app.start_preview, app.start_group, rows(app)[4:]

        preview, group, shown = run(body())
        assert (preview, group) == (False, "flat")
        assert shown == ["Preview at start off", "Group at start flat"]
        assert written() == 'tui_preview = false\ntui_group = "flat"\n'

    def test_a_source_above_the_user_file_is_named_and_nothing_written(
        self, monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_TUI_KEYMAP", "standard")
        # A real session reads the variable into its settings.
        given = Settings(tui_keymap="standard")
        app = IshApp(FakeSession(settings=given), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await change(app, pilot, 2, "enter")
                return rows(app)[2], app.modes.keymap, notices(app)

        shown, keymap, said = run(body())
        assert shown == "Terminal keymap standard set by ISH_TUI_KEYMAP"
        assert keymap == "standard"
        assert "ISH_TUI_KEYMAP sets tui_keymap, so nothing is written." in said
        assert written() == ""

    def test_a_file_that_cannot_be_written_keeps_the_value(self) -> None:
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text("this is = = not toml\n")
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await change(app, pilot, 1, "enter")
                return rows(app)[1], app.modes.keymap, notices(app)

        shown, keymap, said = run(body())
        assert shown == "Keymap standard"
        assert keymap == "standard"
        assert any(n.startswith("Cannot write keymap: ") for n in said)
        assert written() == "this is = = not toml\n"

    @pytest.mark.parametrize("key", ["escape", "f2", "q"])
    def test_a_key_closes_the_screen(self, key: str) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await change(app, pilot, 0)
                await pilot.press(key)
                await pilot.pause()
                return isinstance(app.screen, SettingsScreen), app._exit

        assert run(body()) == (False, False)

    def test_the_chat_takes_the_options_too(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await change(app, pilot, 0, "enter")
                await pilot.press("down", "enter", "down", "down", "enter")
                await pilot.press("escape")
                await pilot.pause()
                status = app.query_one("#status").render().plain
                return app.modes.vim, status

        vim, status = run(body())
        assert vim
        assert "-- INSERT --" in status
        assert 'keymap = "vim"' in written()
        assert 'tui_kind_style = "nerd"' in written()


class TestTheFrame:
    def test_the_side_of_a_place(self) -> None:
        here = ("this machine", "$primary")
        assert side_part(Place("/home/me/tree")) == here
        server = ("ish.example.com", "$secondary")
        assert side_part(Place("https://ish.example.com/mcp")) == server
        assert side_part(Place("file:///tree")) == ("file:///tree", "$secondary")

    def test_a_window_with_no_shared_key_gives_none(self) -> None:
        from pathlib import Path

        from ish.interfaces.tui.app import IshApp
        from tests.unit.interfaces.tui.fakes import FakeSession

        app = IshApp(FakeSession(), Path("."))
        assert Framed.shared_keys(app, normal=False) == {}

    def test_a_bar_drops_the_keys_of_the_screen_from_the_last_one_up(self) -> None:
        keys = [("a", "one"), ("b", "two"), ("c", "three"), ("d", "four"), ("e", "out")]
        assert fitting(keys, 0, front=1, back=1) == keys
        assert fitting(keys, 100, front=1, back=1) == keys
        # "a one  b two  c three  d four  e out" is 36 cells wide.
        assert fitting(keys, 35, front=1, back=1) == [*keys[:3], keys[4]]
        assert fitting(keys, 22, front=1, back=1) == [keys[0], keys[1], keys[4]]
        assert fitting(keys, 5, front=1, back=1) == [keys[4]]

    def test_the_key_bar_names_each_key(self) -> None:
        assert key_bar([("^s", "sources"), ("f1", "keys")]).plain == (
            "^s sources  f1 keys"
        )

    def test_the_mode_shows_only_under_vim(self) -> None:
        assert mode_part(Modes("standard")) == []
        assert mode_part(Modes("vim"))[0] == ("-- INSERT --", "$text-muted")

    def test_the_field_types_as_an_input_outside_a_window_of_ish(self) -> None:
        class Plain(App[None]):
            def compose(self) -> ComposeResult:
                yield ModalInput()

        app = Plain()

        async def body():
            async with app.run_test() as pilot:
                await pilot.press("j", "k")
                return app.query_one(Input).value

        assert run(body()) == "jk"

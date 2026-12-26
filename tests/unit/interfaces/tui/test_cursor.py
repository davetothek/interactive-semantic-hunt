"""Test the cursor that the terminal shows in the field of the picker and the chat.

Textual hides the cursor of the terminal and draws a block of its own. Under
the keymap ``vim`` the insert mode shows the cursor of the terminal as a
beam. Each test gives a window a driver that keeps what it writes, and
reads the cursor from it as a terminal does.
"""

import asyncio
import re
import signal
from collections.abc import Iterator
from pathlib import Path

import pytest
from rich.cells import cell_len
from textual import events
from textual.app import App
from textual.drivers.headless_driver import HeadlessDriver
from textual.widgets import Input

from ish.interfaces.places import Carried
from ish.interfaces.tui.app import IshApp, ResultList
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.cursor import BEAM, DEFAULT, HIDE, SHOW, with_beam
from ish.interfaces.tui.frame import ModalInput
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import FakeSession, Session, _ready

VIM = Settings(tui_keymap="vim")
SIZE = (80, 24)
# The driver of a platform shows the cursor again as it gives the terminal back.
GIVEN_BACK = "<the terminal is given back>"
PART = re.compile(
    rf"\x1b\][^\x07]*\x07|\x1b\[[?>]?[\d;]*[ $]?[@-~]|{GIVEN_BACK}|[^\x1b]+"
)


class Terminal:
    """The cursor of a terminal, read from what a window writes to it."""

    def __init__(self) -> None:
        self.written: list[str] = []
        self.reset()

    def reset(self) -> None:
        self.shown, self.shape, self.at = False, DEFAULT, (0, 0)

    def take(self, data: str) -> None:
        self.written.append(data)
        for part in PART.findall(data):
            if part in (HIDE, SHOW):
                self.shown = part == SHOW
            elif part in (BEAM, DEFAULT):
                self.shape = part
            elif part == GIVEN_BACK:
                assert self.shape == DEFAULT
                assert not self.shown
            elif not part.startswith("\x1b]"):
                # A cursor that shows while a frame draws runs over the screen.
                assert not self.shown, part
                if part.endswith("H") and part.startswith("\x1b["):
                    row, column = part[2:-1].split(";")
                    self.at = (int(column) - 1, int(row) - 1)

    @property
    def beam(self) -> tuple[int, int] | None:
        """Return the cell of the beam, or None when no beam shows."""
        return self.at if self.shown and self.shape == BEAM else None

    @property
    def asked(self) -> list[str]:
        """Return each sequence for the cursor, in order."""
        found = PART.findall("".join(self.written))
        return [p for p in found if p in (HIDE, SHOW, BEAM, DEFAULT, GIVEN_BACK)]


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> Terminal:
    """Give each window of the test a driver that writes to one terminal."""
    seen = Terminal()

    class Recorder(HeadlessDriver):
        is_headless = False
        can_suspend = True

        def write(self, data: str) -> None:
            seen.take(data)

        def stop_application_mode(self) -> None:
            seen.take(GIVEN_BACK)

    monkeypatch.setattr(App, "get_driver_class", lambda self: Recorder)
    return seen


def run(coro):
    """Run one async body. The suite has no asyncio plugin."""
    return asyncio.run(coro)


def vim_session() -> Session:
    session = Session()
    session.settings = VIM
    return session


def picker(settings: Settings = VIM, **options) -> IshApp:
    return IshApp(FakeSession(settings=settings), Path("."), **options)


def drive(app, body, size: tuple[int, int] = SIZE) -> None:
    """Run *body* on *app*, whose driver writes to the terminal of the test."""

    async def whole() -> None:
        async with app.run_test(size=size, headless=False, notifications=True) as pilot:
            if isinstance(app, IshApp):
                await _ready(app, pilot)
            await pilot.pause()
            await body(pilot)

    run(whole())


def after(app: App, text: str) -> tuple[int, int]:
    """Return the cell after *text*, from the start of the field."""
    left, top, _width, _height = app.query_one(ModalInput).content_region
    return left + cell_len(text), top


def block(app: App) -> bool:
    """Return True when the field draws the block of Textual, blink or not."""
    field = app.query_one(ModalInput)
    return bool(field.get_component_rich_style("input--cursor"))


class TestTheBeam:
    def test_the_insert_mode_shows_it_and_the_normal_mode_the_block(
        self, terminal
    ) -> None:
        app = picker()

        async def body(pilot) -> None:
            assert terminal.beam == after(app, "")
            assert not block(app)
            await pilot.press(*"abc")
            await pilot.pause()
            assert terminal.beam == after(app, "abc")
            await pilot.press("escape")
            await pilot.pause()
            assert terminal.beam is None
            assert terminal.shape == DEFAULT
            assert block(app)
            await pilot.press("i")
            await pilot.pause()
            assert terminal.beam == after(app, "ab")
            assert not block(app)

        drive(app, body)

    def test_the_field_draws_no_block_under_the_beam(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            await pilot.press(*"abc", "left")
            await pilot.pause()
            field = app.query_one(ModalInput)
            field.cursor_blink = False
            await pilot.pause()

            def backgrounds() -> set:
                cells = [s for s in field.render_line(0) if s.text.strip()]
                return {s.style.bgcolor for s in cells if s.style is not None}

            assert len(backgrounds()) == 1
            await pilot.press("escape")
            await pilot.pause()
            assert len(backgrounds()) == 2

        drive(app, body)

    def test_the_chat_shows_it_too(self, terminal) -> None:
        app = ChatApp(vim_session())

        async def body(pilot) -> None:
            await pilot.press(*"abc")
            await pilot.pause()
            assert terminal.beam == after(app, "abc")
            await pilot.press("escape")
            await pilot.pause()
            assert terminal.beam is None

        drive(app, body)

    def test_it_stands_after_wide_characters(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            app.write_field("日本🚀é")
            await pilot.pause()
            assert terminal.beam == after(app, "日本🚀é")
            await pilot.press("left", "left")
            await pilot.pause()
            assert terminal.beam == after(app, "日本")

        drive(app, body)

    def test_it_stands_after_a_tab_as_the_field_draws_it(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            app.write_field("a\tb")
            await pilot.pause()
            drawn = app.query_one(ModalInput).render_line(0).text.rstrip()
            assert drawn != "ab"
            assert terminal.beam == after(app, drawn)

        drive(app, body)

    def test_it_stands_at_the_end_of_a_scrolled_field(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            await pilot.press(*"0123456789" * 9)
            await pilot.pause()
            field = app.query_one(ModalInput)
            assert field.scroll_offset.x > 0
            x, y = after(app, "0" * 90)
            assert terminal.beam == (x - field.scroll_offset.x, y)
            assert field.region.contains(*terminal.beam)

        drive(app, body)

    def test_it_follows_the_field_that_a_resize_moves(self, terminal) -> None:
        app = ChatApp(vim_session())

        async def body(pilot) -> None:
            first = terminal.beam
            await pilot.resize_terminal(80, 30)
            await pilot.pause()
            assert terminal.beam == after(app, "")
            assert terminal.beam != first

        drive(app, body)

    def test_a_window_that_starts_in_the_normal_mode_shows_none(self, terminal) -> None:
        app = picker(carried=Carried(text="abc", normal=True))

        async def body(pilot) -> None:
            assert terminal.asked == []
            await pilot.press("a")
            await pilot.pause()
            assert terminal.beam is not None

        drive(app, body)


class TestWhatTakesTheBeamAway:
    """A mode or a focus that changes takes the beam, and gives it back."""

    @pytest.mark.parametrize("key", ["f1", "f2"])
    def test_a_screen_over_the_field(self, terminal, key) -> None:
        app = picker()

        async def body(pilot) -> None:
            await pilot.press(*"ab")
            await pilot.press(key)
            await pilot.pause()
            assert terminal.beam is None
            await pilot.press("escape")
            await pilot.pause()
            assert terminal.beam == after(app, "ab")

        drive(app, body)

    def test_a_list_that_takes_the_focus(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            app.query_one(ResultList).focus()
            await pilot.pause()
            await pilot.pause()
            assert terminal.beam is None
            await pilot.press("i")
            await pilot.pause()
            assert terminal.beam == after(app, "")

        drive(app, body)

    def test_a_terminal_that_loses_the_focus(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            app.post_message(events.AppBlur())
            await pilot.pause()
            await pilot.pause()
            assert terminal.beam is None

        drive(app, body)

    def test_a_notice_over_the_field(self, terminal) -> None:
        app = ChatApp(vim_session())

        async def body(pilot) -> None:
            app.write_field("x" * 25)
            await pilot.pause()
            assert terminal.beam == after(app, "x" * 25)
            app.notify("long " * 60)
            await pilot.pause()
            await pilot.pause()
            covering, _region = app.get_widget_at(*after(app, "x" * 25))
            assert not isinstance(covering, Input)
            assert terminal.beam is None

        drive(app, body, size=(40, 24))

    def test_a_terminal_too_narrow_for_the_field(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            assert terminal.asked == []

        drive(app, body, size=(3, 24))

    def test_the_keymap_that_f2_changes(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            app.take_option("tui_keymap", "standard")
            await pilot.pause()
            assert terminal.beam is None
            assert terminal.shape == DEFAULT
            assert block(app)
            app.take_option("tui_keymap", "vim")
            await pilot.pause()
            assert terminal.beam == after(app, "")

        drive(app, body)


class TestTheTerminalGetsItsCursorBack:
    def test_a_quit_from_the_insert_mode(self, terminal) -> None:
        async def body(pilot) -> None:
            await pilot.press("a", "ctrl+c")

        drive(picker(), body)
        assert terminal.asked[-3:] == [HIDE, DEFAULT, GIVEN_BACK]

    def test_a_quit_from_the_normal_mode(self, terminal) -> None:
        async def body(pilot) -> None:
            await pilot.press("a", "escape")
            await pilot.pause()
            await pilot.press("ctrl+c")

        drive(picker(), body)
        assert terminal.asked[-3:] == [HIDE, DEFAULT, GIVEN_BACK]

    def test_an_error(self, terminal) -> None:
        app = picker()

        def fail() -> None:
            raise ZeroDivisionError

        async def body(pilot) -> None:
            assert terminal.beam is not None
            app.call_later(fail)
            await pilot.pause()

        with pytest.raises(ZeroDivisionError):
            drive(app, body)
        assert terminal.asked[-3:] == [HIDE, DEFAULT, GIVEN_BACK]

    def test_a_program_that_gets_the_terminal_for_a_while(self, terminal) -> None:
        app = picker()

        async def body(pilot) -> None:
            await pilot.press("a")
            with app.suspend():
                assert terminal.asked[-3:] == [HIDE, DEFAULT, GIVEN_BACK]
            await pilot.pause()
            await pilot.pause()
            assert terminal.beam == after(app, "a")

        drive(app, body)


@pytest.fixture
def ignored() -> Iterator[list[int]]:
    """Keep each SIGTERM that no window takes, so it does not end the tests."""
    kept: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda signum, _frame: kept.append(signum))
    yield kept
    signal.signal(signal.SIGTERM, before)


class TestATermination:
    """SIGTERM quits the window, so the terminal keeps no beam and no full screen."""

    def run(self, app: App, body) -> None:
        """Run *app* as a program does, and quit it when *body* ends."""

        async def whole(pilot) -> None:
            await pilot.pause()
            await body(pilot)
            await pilot.pause()
            app.exit()

        app.run(headless=False, size=SIZE, auto_pilot=whole)

    @pytest.mark.parametrize("window", [picker, lambda: ChatApp(vim_session())])
    def test_the_terminal_gets_its_cursor_back(self, terminal, ignored, window) -> None:
        async def body(pilot) -> None:
            await pilot.press("a")
            await pilot.pause()
            assert terminal.beam is not None
            signal.raise_signal(signal.SIGTERM)
            # The handler raises nothing, so the loop of Textual ends in order.
            assert not ignored

        before = signal.getsignal(signal.SIGTERM)
        with pytest.raises(KeyboardInterrupt):
            self.run(window(), body)
        assert terminal.asked[-3:] == [HIDE, DEFAULT, GIVEN_BACK]
        assert signal.getsignal(signal.SIGTERM) is before

    def test_a_second_one_leaves_at_once(self, monkeypatch, ignored) -> None:
        """A window that hangs reaches no quit."""

        async def hang() -> None:
            loop = asyncio.get_running_loop()
            loop.call_soon(signal.raise_signal, signal.SIGTERM)
            loop.call_soon(signal.raise_signal, signal.SIGTERM)
            await loop.create_future()

        app = picker()
        monkeypatch.setattr(app, "exit", lambda: None)
        monkeypatch.setattr(App, "run", lambda self: asyncio.run(hang()))
        with pytest.raises(KeyboardInterrupt, match="signal"):
            app.run()
        assert not ignored

    def test_one_with_no_loop_leaves_at_once(self, monkeypatch, ignored) -> None:
        def starts(self) -> None:
            signal.raise_signal(signal.SIGTERM)
            raise AssertionError("the signal did not leave")

        monkeypatch.setattr(App, "run", starts)
        with pytest.raises(KeyboardInterrupt, match="signal"):
            picker().run()
        assert not ignored


class TestTheKeymapStandard:
    def test_it_writes_nothing_for_the_cursor(self, terminal) -> None:
        app = picker(Settings())

        async def body(pilot) -> None:
            await pilot.press(*"abc", "f1", "escape", "left")
            await pilot.pause()
            assert block(app)

        drive(app, body)
        assert any("abc" in data for data in terminal.written)
        assert terminal.asked == [GIVEN_BACK]


class TestAFrameInPieces:
    def test_the_beam_waits_for_the_end_of_the_frame(self) -> None:
        """Textual writes a long frame in pieces on Windows, cut anywhere.

        A sequence between two pieces would cut one of the frame in two.
        """
        written: list[str] = []

        class Pieces(HeadlessDriver):
            def write(self, data: str) -> None:
                written.append(data)

            def start_application_mode(self) -> None: ...

        async def body() -> None:
            driver = with_beam(Pieces, lambda: True)(App())
            driver.start_application_mode()
            driver.write("\x1b[1;1Hone\x1b[3;5H")
            driver.write("\x07")
            driver.write("\x1b[1;1Htwo\x1b[2;")
            driver.write("1Hthree\x1b[3;5H")

        run(body())
        assert written == [
            f"\x1b[1;1Hone\x1b[3;5H{BEAM}{SHOW}",
            "\x07",
            f"{HIDE}\x1b[1;1Htwo\x1b[2;",
            f"1Hthree\x1b[3;5H{SHOW}",
        ]

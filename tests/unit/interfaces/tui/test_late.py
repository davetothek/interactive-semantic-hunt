"""Test that a late reply of the terminal types nothing, and that no key is lost."""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from textual import constants, events
from textual._xterm_parser import XTermParser
from textual.app import App
from textual.drivers.headless_driver import HeadlessDriver

from ish.interfaces import terminal_replies
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.frame import Framed
from ish.interfaces.tui.late import hearing
from ish.interfaces.tui.reply_parser import ReplyParser
from tests.unit.interfaces.tui.fakes import FakeSession, Session, _until

ST = "\x1b]11;rgb:1d1d/2020/2121\x1b\\"
BEL = "\x1b]11;rgb:1d1d/2020/2121\x07"
RGBA = "\x1b]11;rgba:1d1d/2020/2121/ffff\x1b\\"
SHORT = "\x1b]11;#fff\x1b\\"


class Clock:
    """The clock of the parser, which a test moves."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        monkeypatch.setattr("textual._parser.get_time", lambda: self.now)


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


def read(parser: XTermParser, *parts: str | float, clock: Clock) -> list[str]:
    """Feed each text, wait for each number of seconds, and return the keys."""
    found: list[object] = []
    for part in parts:
        if isinstance(part, float):
            clock.now += part
            found += parser.tick()
        else:
            found += parser.feed(part)
            found += parser.tick()
    return [
        event.key if isinstance(event, events.Key) else type(event).__name__
        for event in found
    ]


class TestALateReplyTypesNothing:
    @pytest.mark.parametrize("reply", [ST, BEL, RGBA, SHORT])
    @pytest.mark.parametrize("cut", ["whole", "characters"])
    def test_the_reply_is_no_key(self, clock: Clock, reply: str, cut: str) -> None:
        parts = [reply] if cut == "whole" else list(reply)
        got = read(ReplyParser(), "a", *parts, "b", 0.2, clock=clock)
        assert got == ["a", "b"]

    def test_textual_alone_types_it(self, clock: Clock) -> None:
        """Textual with a reading of its own needs no ``ReplyParser``."""
        assert "1" in read(XTermParser(), ST, 0.2, clock=clock)

    def test_a_reply_that_stops_for_a_moment_is_one_reply(self, clock: Clock) -> None:
        start, rest = ST[:12], ST[12:]
        assert read(ReplyParser(), start, 0.9, rest, "a", clock=clock) == ["a"]
        assert read(ReplyParser(), ST[:-1], 0.9, "\\", "a", clock=clock) == ["a"]

    def test_two_replies_and_keys_between_them(self, clock: Clock) -> None:
        got = read(ReplyParser(), f"{ST}x\x1b[A{BEL}y", 0.2, clock=clock)
        assert got == ["x", "up", "y"]


class TestNoKeyIsLost:
    """The parser gives each key that Textual gives, at the same time."""

    @pytest.mark.parametrize(
        "typed",
        [
            "abc",
            "\x1b",
            "\x1b\x1b",
            "\x1b\r",
            "\x1b[A\x1b[B",
            "\x1b]",
            "\x1b]1",
            "\x1b]12",
            "\x1b]x",
            "\x1b]\x1b[A",
            "\x1b]11\x1b",
            "\x1bOP",
            "\x1bj\x1bk",
            "\x1b[<0;5;5M\x1b[<0;5;5m",
            "\x1b[200~two\nlines\x1b[201~q",
            "\x1b[I\x1b[O",
            "\x10\x0c\x12",
            "\x1b[112;5u",
            "æøå",
        ],
    )
    @pytest.mark.parametrize("wait", [0.0, 0.05, 0.2])
    def test_as_textual_reads_them(self, clock: Clock, typed: str, wait: float) -> None:
        for parts in ([typed, 0.2], [p for c in typed for p in (c, wait)] + [0.2]):
            ours = read(ReplyParser(), *parts, clock=clock)
            assert ours == read(XTermParser(), *parts, clock=clock)
            assert ours

    def test_escape_acts_after_the_wait_of_textual(self, clock: Clock) -> None:
        parser = ReplyParser()
        assert read(parser, "\x1b", constants.ESCAPE_DELAY / 2, clock=clock) == []
        got = read(parser, constants.ESCAPE_DELAY / 2 + 0.001, clock=clock)
        assert got == ["escape"]

    @pytest.mark.parametrize(
        ("after", "keys"),
        [
            ("?q", ["question_mark", "q"]),
            ("\x1b[Aq", ["up", "q"]),
            ("\x1b\x1b", ["escape", "escape"]),
        ],
    )
    def test_a_key_after_a_reply_that_breaks_off(
        self, clock: Clock, after: str, keys: list[str]
    ) -> None:
        assert read(ReplyParser(), ST[:12], after, 0.2, clock=clock) == keys

    def test_a_reply_that_never_ends_holds_no_key_for_long(self, clock: Clock) -> None:
        assert read(ReplyParser(), ST[:12], 1.1, "abc", clock=clock) == list("abc")

    @pytest.mark.parametrize("typed", ["a", "\x1b", "\x1b]", ST[:12], ""])
    def test_the_end_of_the_input_gives_what_textual_gives(self, typed: str) -> None:
        def ends(parser: XTermParser) -> list[object]:
            found = [*parser.feed(typed), *parser.feed("")] if typed else []
            return [getattr(event, "key", event) for event in found]

        wanted = (
            []
            if typed.startswith(terminal_replies.REPLY_START)
            else ends(XTermParser())
        )
        assert ends(ReplyParser()) == wanted


class TestTheDriverOfAWindow:
    def test_a_driver_of_a_terminal_takes_the_parser(self, monkeypatch) -> None:
        from textual.drivers import linux_driver

        monkeypatch.setattr(linux_driver, "XTermParser", XTermParser)
        driver = hearing(linux_driver.LinuxDriver)
        assert issubclass(driver, linux_driver.LinuxDriver)
        assert linux_driver.XTermParser is ReplyParser

    @pytest.mark.parametrize("kind", ["picker", "chat"])
    def test_the_keys_from_before_the_window_come_first(
        self, monkeypatch, tmp_path: Path, kind: str
    ) -> None:
        """Textual drops a key that comes before the window has its widgets."""

        class Reading(HeadlessDriver):
            """Read three things of a person while the window starts."""

            is_headless = False

            def start_application_mode(self) -> None:
                super().start_application_mode()
                self.process_message(events.Key("a", "a"))
                self.process_message(events.Paste("bc"))
                self.process_message(events.AppFocus())

        monkeypatch.setattr(App, "get_driver_class", lambda self: Reading)
        monkeypatch.setattr(terminal_replies, "_typed", ["wat", "ch!"])
        app: Framed = (
            IshApp(FakeSession([]), tmp_path)
            if kind == "picker"
            else ChatApp(Session(), tree=tmp_path)
        )

        async def run() -> None:
            async with app.run_test(headless=False) as pilot:
                await _until(lambda: app.field.value == "watch!abc")
                assert app._driver is not None
                app._driver.process_message(events.Key("d", "d"))
                await _until(lambda: app.field.value == "watch!abcd")
                await pilot.pause()

        asyncio.run(run())
        assert terminal_replies.take_typed() == ""


class TestATextualThatMovedItsParser:
    """The parser is a private part of Textual, so a release can move it."""

    def test_the_driver_stays_as_it_is(self, monkeypatch, caplog) -> None:
        monkeypatch.setitem(sys.modules, "ish.interfaces.tui.reply_parser", None)
        with caplog.at_level("INFO", logger="ish"):
            assert hearing(HeadlessDriver) is HeadlessDriver
        (said,) = caplog.messages
        assert said.startswith("Cannot keep a late reply of the terminal out of")

    @pytest.mark.parametrize("gone", ["textual._parser", "textual._xterm_parser"])
    def test_both_windows_open_without_the_filter(self, gone: str) -> None:
        """A fresh interpreter, because Textual loads its parser once."""
        program = f"""
import sys
from textual.drivers import headless_driver
import ish.interfaces.tui.app, ish.interfaces.tui.chat
from ish.interfaces.tui.late import hearing
kept = [name for name in sys.modules if name.startswith("textual._xterm")]
sys.modules[{gone!r}] = None
sys.modules.pop("ish.interfaces.tui.reply_parser", None)
plain = headless_driver.HeadlessDriver
print(kept, hearing(plain) is plain)
"""
        found = subprocess.run(
            [sys.executable, "-c", program], capture_output=True, text=True, check=False
        )
        assert (found.stdout, found.stderr) == ("[] True\n", "")

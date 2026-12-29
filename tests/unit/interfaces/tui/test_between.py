"""Test that text typed while one window follows another comes into the next field."""

import asyncio
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from textual import events
from textual.app import App
from textual.drivers.headless_driver import HeadlessDriver

from ish.interfaces import refresher, terminal_replies
from ish.interfaces.places import NOTHING, Carried, Switch, ToSearch
from ish.interfaces.tui import app as picker_module
from ish.interfaces.tui import late
from ish.interfaces.tui.app import AskThis, IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.late import EarlyKeys
from tests.unit.interfaces.tui.fakes import _until
from tests.unit.interfaces.tui.test_switch import Machine, driven, field, over
from tests.unit.interfaces.tui.test_switch_picker import Pickers


@pytest.fixture(autouse=True)
def alone(monkeypatch) -> None:
    """Load no numpy, take no text of another test, and drive each window for real.

    Textual builds its own headless driver for a headless run, with no ``EarlyKeys``.
    """

    class Terminal(HeadlessDriver):
        """A driver of a terminal, with no terminal."""

        is_headless = False

    def run(self: Any, **options: Any) -> Any:
        return whole(self, **{**options, "headless": False})

    whole = App.run
    monkeypatch.setattr(App, "run", run)
    monkeypatch.setattr(App, "get_driver_class", lambda self: Terminal)
    monkeypatch.setattr(refresher, "cap_blas_threads", lambda: None)
    monkeypatch.setattr(picker_module, "cap_blas_threads", lambda: None)
    monkeypatch.setattr(terminal_replies, "_typed", [])


def key(name: str) -> events.Key | events.Paste:
    """Return the event of a key, with the character that a terminal gives it.

    A name of several words is a paste.
    """
    if "\n" in name:
        return events.Paste(name)
    given = {"enter": "\r", "backspace": "\x7f", "ctrl+p": "\x10", "ctrl+l": "\x0c"}
    return events.Key(name, name if len(name) == 1 else given.get(name))


def window(kind: str, tmp_path: Path, carried: Carried = NOTHING) -> Any:
    """Return a picker or a chat on one tree."""
    machine = (Pickers if kind == "picker" else Machine)(tmp_path)
    shown = machine.places.shown
    given: dict[str, Any] = {
        "places": machine.places,
        "refresher": shown.refresh,
        "carried": carried,
    }
    if kind == "chat":
        return ChatApp(shown.session, **given)
    return IshApp(shown.session, tmp_path, asks=True, debounce_ms=0, **given)


def leave_typing(app: Any, *typed: str, first: str = "", end: str = "") -> Any:
    """Press each of *typed* at once, as the thread of a driver reads them.

    With *end*, end the window for the search with no key.
    """

    async def act(app: Any, pilot: Any) -> None:
        field(app).value = first
        await pilot.pause()
        for one in typed:
            app._driver.process_message(key(one))
        if end:
            app.exit(ToSearch())
        await over(app)

    return driven(app, act, (100, 30))


class TestTheTextGoesToTheNextWindow:
    @pytest.mark.parametrize(
        ("kind", "end", "value"),
        [("picker", "ctrl+l", AskThis), ("chat", "ctrl+p", ToSearch)],
    )
    def test_the_next_field_gets_it(self, tmp_path, kind, end, value) -> None:
        typed = [end, "a", "x", "backspace", "b", "two\nwords", "ctrl+a", "up", "!"]
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        ended = leave_typing(window(kind, tmp_path / "one"), *typed, first="reset")
        assert isinstance(ended, value)
        # The text before the key goes along as before, and only there.
        assert ended.carried.text == "reset"
        other = "chat" if kind == "picker" else "picker"

        async def reads(app: Any, pilot: Any) -> None:
            # The query is one line, so its field takes the first line of a paste.
            text = "abtwo!" if other == "picker" else "abtwo\nwords!"
            await _until(lambda: field(app).value == text)
            app.exit()

        driven(window(other, tmp_path / "two"), reads, (100, 30))
        assert terminal_replies.take_typed() == ""

    def test_a_window_that_ends_at_once_passes_the_text_on(
        self, tmp_path, monkeypatch
    ) -> None:
        """The text waits for the window, which ends before it takes any."""
        monkeypatch.setattr(EarlyKeys, "give_early_keys", lambda self: None)
        terminal_replies.keep_typed("ab\x1b[A")
        leave_typing(window("chat", tmp_path), end="search")
        assert terminal_replies.take_typed() == "ab"

    def test_enter_alone_was_for_the_window_that_ended(self, tmp_path) -> None:
        app = window("chat", tmp_path)
        assert isinstance(leave_typing(app, "ctrl+p", "enter", "backspace"), ToSearch)
        assert terminal_replies.take_typed() == ""

    def test_enter_after_text_goes_along(self, tmp_path) -> None:
        leave_typing(window("chat", tmp_path), "ctrl+p", "a", "enter")
        assert terminal_replies.take_typed() == "a\r"

    def test_the_end_of_the_program_keeps_nothing(self, tmp_path) -> None:
        app = window("chat", tmp_path)
        assert leave_typing(app, "ctrl+q", "a", "b") is None
        assert terminal_replies.take_typed() == ""

    def test_text_in_every_queue_keeps_its_order(self, tmp_path) -> None:
        """The field, the window, and the driver each hold a part as it ends."""
        app = window("chat", tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            driver = app._driver
            assert isinstance(driver, EarlyKeys)
            one, paste, two, three = (key(k) for k in ("a", "y\nz", "b", "c"))
            app.exit(ToSearch())
            driver.process_message(three)
            await app.on_event(two)
            await field(app)._dispatch_message(one)
            await field(app)._dispatch_message(paste)

        assert isinstance(driven(app, act, (100, 30)), ToSearch)
        assert terminal_replies.take_typed() == "a\x1b[200~y\nz\x1b[201~bc"

    def test_text_that_the_window_never_reads_goes_along(self, tmp_path) -> None:
        """The thread sends it while the loop is busy with the end of the window."""
        app = window("chat", tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            driver = app._driver
            driver.send_message = lambda _message: None
            driver.process_message(key("a"))
            app.exit(ToSearch())
            driver.process_message(key("b"))

        driven(app, act, (100, 30))
        assert terminal_replies.take_typed() == "ab"

    def test_a_move_to_another_tree_keeps_it_too(self, tmp_path) -> None:
        app = window("chat", tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            app.go(app.places.rows()[0].place)
            app.exit(Switch(app.places.shown))
            app._driver.process_message(key("a"))

        driven(app, act, (100, 30))
        assert terminal_replies.take_typed() == "a"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has another driver")
@pytest.mark.parametrize("follows", [True, False])
def test_the_terminal_keeps_its_keys_for_a_window_that_follows(
    monkeypatch, follows: bool
) -> None:
    """Textual flushes the terminal as a window ends, and does so two times."""
    import termios

    from textual.drivers import linux_driver

    monkeypatch.setattr(linux_driver, "XTermParser", linux_driver.XTermParser)
    flushed: list[int] = []
    monkeypatch.setattr(termios, "tcflush", lambda _file, what: flushed.append(what))

    async def built() -> Any:
        """Return the driver, which looks for the loop that runs."""
        return late.hearing(linux_driver.LinuxDriver)(App())

    driver = asyncio.run(built())
    written: list[str] = []
    driver.write = written.append
    driver._key_thread = threading.Thread(target=driver.exit_event.wait)
    driver._key_thread.start()
    if follows:
        driver.ends_for_another()
    for _ in range(2):
        driver.disable_input()
        assert not driver._key_thread.is_alive()
    assert flushed == ([] if follows else [termios.TCIFLUSH] * 2)
    # The terminal sends no more mouse, in case no window follows after all.
    assert "\x1b[?1000l" in written


CHILD = """
import sys
from pathlib import Path
from ish.interfaces import refresher
from ish.interfaces.tui import app as picker_module
from tests.unit.interfaces.tui.test_between import window
refresher.cap_blas_threads = picker_module.cap_blas_threads = lambda: None
root = Path(sys.argv[1])
(root / "one").mkdir(); (root / "two").mkdir()
kinds = sys.argv[2:]
window(kinds[0], root / "one").run()
last = window(kinds[1], root / "two")
def watch():
    if last.field.value.endswith("."):
        (root / "got").write_text(last.field.value)
        last.exit()
last.call_later(lambda: last.set_interval(0.02, watch))
last.run()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no pseudo-terminal")
@pytest.mark.parametrize(
    ("kinds", "end", "ready"),
    [
        (("chat", "picker"), b"\x10", b"Results"),
        (("picker", "chat"), b"\x0c", b"Sources"),
    ],
)
def test_a_person_types_on_a_terminal_from_one_window_to_the_next(
    tmp_path, kinds, end: bytes, ready: bytes
) -> None:
    """Type a letter each 10 ms from the key that ends a window to the next one."""
    import fcntl
    import pty
    import struct
    import termios

    main, side = pty.openpty()
    fcntl.ioctl(side, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    root = Path(__file__).parents[4]
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(tmp_path), *kinds],
        stdin=side,
        stdout=side,
        stderr=side,
        cwd=root,
        env={**os.environ, "PYTHONPATH": f"{root / 'src'}:{root}", "TERM": "xterm"},
    )
    os.close(side)
    seen = b""

    def read(seconds: float) -> None:
        nonlocal seen
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            if select.select([main], [], [], left)[0]:
                seen += os.read(main, 65536)

    def wait_for(text: bytes) -> None:
        until = time.monotonic() + 60
        while text not in seen:
            assert time.monotonic() < until, seen[-2000:]
            read(0.02)

    try:
        wait_for({"picker": b"Results", "chat": b"Sources"}[kinds[0]])
        read(0.5)
        if kinds[0] == "picker":
            os.write(main, b"reset")
            read(0.3)
        seen = b""
        os.write(main, end)
        sent = ""
        until = time.monotonic() + 60
        while ready not in seen:
            assert time.monotonic() < until, seen[-2000:]
            letter = "abcdefghijklmnopqrstuvwxyz"[len(sent) % 26]
            os.write(main, letter.encode())
            sent += letter
            read(0.01)
        os.write(main, b".")
        while child.poll() is None:
            assert time.monotonic() < until
            try:
                read(0.05)
            except OSError:
                # The child closed its side.
                child.wait(30)
    finally:
        child.kill()
        child.wait()
        os.close(main)
    assert (tmp_path / "got").read_text() == f"{sent}."

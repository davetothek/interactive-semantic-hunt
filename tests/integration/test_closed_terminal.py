"""Test that a terminal that closes during an answer leaves no model behind.

A model that a person can stop has a session of its own, so the SIGHUP of the
terminal does not reach it. It works on for up to a minute, and costs money,
with nobody to read its answer. Each test runs the real program on a
pseudo-terminal, with a script in the place of ``claude``.
"""

import contextlib
import os
import pty
import select
import signal
import socket
import subprocess
import sys
import termios
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.cli import run
from ish.settings import user_config_path
from tests.integration.cli.test_cli_ask import FakeEmbedder

PATIENCE = 60.0
ROOT = Path(__file__).parents[2]

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="reads a fifo and a tty as Linux does"
)

# The program, on the terminal of its standard input. With the word "shell" first,
# a shell leads the session, as in the terminal of a person.
PROGRAM = """
import fcntl, os, sys, termios, webbrowser

leader, words = sys.argv[1], sys.argv[2:]
if leader != "none":
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
if leader == "shell":
    line = '"$0" "$@"; exit 0'
    os.execv("/bin/sh", ["sh", "-c", line, sys.executable, __file__, "none", *words])

from ish import bootstrap
from tests.integration.cli.test_cli_ask import FakeEmbedder

bootstrap.build_embedder = lambda *_given, **_named: FakeEmbedder()
webbrowser.open = lambda *_given, **_named: True

if words[0] == "gui":
    # Ask as the page is built, because no browser is here to do it.
    from nicegui import background_tasks, context

    from ish.interfaces.gui import app

    build = app.Window.build

    def built(window):
        build(window)

        async def ask(client):
            with client:
                window.chat_view.question.set_value("why?")
                await window.chat_view.ask()

        background_tasks.create(ask(context.client))

    app.Window.build = built

from ish.interfaces.cli import run

sys.exit(run(words))
"""


class Terminal:
    """A pseudo-terminal, the program on it, and the model that the program starts.

    The command in the place of ``claude`` and its child hold the write end of a
    fifo open. The fifo ends only when the last of them is gone.
    """

    def __init__(self, directory: Path) -> None:
        self.script = directory / "program.py"
        self.script.write_text(PROGRAM)
        fifo = directory / "alive"
        os.mkfifo(fifo)
        self.claude = directory / "claude"
        self.claude.write_text(
            f"#!/bin/sh\nexec 9>'{fifo}'\nsleep 600 &\ncat >/dev/null\n"
            "echo $$ >&9\nwait\n"
        )
        self.claude.chmod(0o755)
        self._alive = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        self._main, self._side = pty.openpty()
        # A new one has no size, and a window then draws nothing.
        termios.tcsetwinsize(self._side, (30, 100))
        self._open = True
        self._model = 0
        self.process: subprocess.Popen | None = None
        self.shown = b""

    def start(self, leader: str, *words: str, piped: bool = False) -> None:
        """Run the program with *words*. With *piped*, its output is no terminal."""
        # NiceGUI and Textual act in another way when they see a test.
        kept = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
        self.process = subprocess.Popen(
            [sys.executable, str(self.script), leader, *words],
            stdin=self._side,
            stdout=subprocess.DEVNULL if piped else self._side,
            stderr=self._side,
            env=kept
            | {"PYTHONPATH": f"{ROOT / 'src'}:{ROOT}", "TERM": "xterm-256color"},
            start_new_session=True,
        )
        os.close(self._side)

    def _wait(self, true: Callable[[], bool]) -> None:
        """Read what the program shows until *true* holds."""
        until = time.monotonic() + PATIENCE
        while not true():
            left = max(until - time.monotonic(), 0)
            ready, _, _ = select.select([self._main, self._alive], [], [], left)
            assert left and ready, self.shown[-2000:].decode("utf-8", "replace")
            if self._main in ready:
                try:
                    self.shown += os.read(self._main, 65536)
                except OSError:
                    raise AssertionError(
                        self.shown.decode("utf-8", "replace")
                    ) from None
            if self._alive in ready:
                self._model = int(os.read(self._alive, 100))

    def wait_for(self, text: bytes) -> None:
        self._wait(lambda: text in self.shown)

    def type(self, keys: bytes) -> None:
        os.write(self._main, keys)

    def wait_until_the_model_works(self) -> None:
        self._wait(lambda: self._model > 0)

    def close(self) -> None:
        """Close the terminal, as a person closes its window."""
        if self._open:
            self._open = False
            os.close(self._main)

    def model_is_gone(self) -> bool:
        """Wait for the end of the command and of its child."""
        ready, _, _ = select.select([self._alive], [], [], PATIENCE)
        return bool(ready) and os.read(self._alive, 100) == b""

    def end(self) -> None:
        """End what a test that failed left behind."""
        self.close()
        for leader in (self._model, self.process.pid if self.process else 0):
            if leader:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(leader, signal.SIGKILL)
        if self.process is not None:
            self.process.wait(PATIENCE)
        os.close(self._alive)


@pytest.fixture()
def tree(tmp_path: Path, monkeypatch) -> Path:
    """Return a tree with an index."""
    monkeypatch.setattr(bootstrap, "build_embedder", lambda *_, **__: FakeEmbedder())
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    made = tmp_path / "tree"
    made.mkdir()
    (made / "boot.md").write_text("# Watchdog\n\nThe watchdog resets the board.\n")
    assert run(["index", "--here", str(made)]) == 0
    return made


@pytest.fixture()
def terminal(tree: Path, tmp_path: Path) -> Iterator[Terminal]:
    made = Terminal(tmp_path)
    config = user_config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        'language_model = "claude-cli"\n'
        'allowed_language_models = ["claude-cli"]\n'
        f'claude_command = "{made.claude}"\n'
        'rerank_model = "none"\n'
    )
    yield made
    made.end()


def _chat(terminal: Terminal, leader: str, tree: Path) -> None:
    terminal.start(leader, "chat", str(tree))
    # A key that comes before the field shows goes nowhere.
    terminal.wait_for(b"to start again.")
    terminal.type(b"why?\r")


def _picker(terminal: Terminal, leader: str, tree: Path) -> None:
    """Ask from the picker, which opens the chat with the question."""
    terminal.start(leader, "pick", str(tree))
    terminal.wait_for(b"or narrow with")
    terminal.type(b"watchdog")
    terminal.wait_for(b"boot.md")
    # ctrl+l asks about the query.
    terminal.type(b"\x0c")


def _line_chat(terminal: Terminal, leader: str, tree: Path) -> None:
    terminal.start(leader, "chat", str(tree), piped=True)
    terminal.type(b"why?\n")


def _ask(terminal: Terminal, leader: str, tree: Path) -> None:
    terminal.start(leader, "ask", "why?", str(tree))


def _window(terminal: Terminal, leader: str, tree: Path) -> None:
    # The system gives a free port, so two runs at once never take the same one.
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = str(free.getsockname()[1])
    terminal.start(leader, "gui", str(tree), "--browser", "--port", port)
    terminal.wait_for(b"Press ctrl+c to stop it.")
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=PATIENCE) as page:
        page.read()


@pytest.mark.parametrize("leader", ["program", "shell"])
@pytest.mark.parametrize(
    "asks",
    [_chat, _picker, _line_chat, _ask, _window],
    ids=["chat", "picker", "line-chat", "ask", "window"],
)
def test_the_model_ends_with_the_terminal(
    terminal: Terminal, tree: Path, asks: Callable[..., None], leader: str
) -> None:
    asks(terminal, leader, tree)
    terminal.wait_until_the_model_works()
    terminal.close()
    assert terminal.model_is_gone(), "the model works on"
    assert terminal.process is not None
    assert terminal.process.wait(PATIENCE) != 0

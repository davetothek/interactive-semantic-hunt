"""Test that a stop ends the request of each backend, not only its result.

A model works for up to a minute and costs money. So each test asks the
other side: the process is gone, or the connection is closed.
"""

import contextlib
import json
import os
import select
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from ish.adapters.language_model import anthropic, claude_cli
from ish.adapters.language_model._calls import CallOptions
from ish.adapters.language_model.anthropic import AnthropicLanguageModel
from ish.adapters.language_model.claude_cli import ClaudeCliLanguageModel
from ish.adapters.language_model.ollama import OllamaLanguageModel
from ish.application.ports.language_model import (
    Claim,
    LanguageModel,
    LanguageModelError,
    Source,
)
from ish.domain.stop import Stop, Stopped
from tests.unit.adapters.silent_server import PATIENCE, silent_server

SOURCES = [Source("1", "/d/a.adoc:1-9 A", "It starts at boot.")]

Call = Callable[[LanguageModel, Stop], object]

# Each call of a turn that takes the handle.
CALLS: dict[str, Call] = {
    "answer": lambda model, stop: model.answer("q", SOURCES, stop=stop),
    "step": lambda model, stop: model.step("q", SOURCES, [], 0, stop=stop),
    "check": lambda model, stop: model.check(
        [Claim("1", "It starts.", ("boot",))], stop=stop
    ),
    "select": lambda model, stop: model.select("q", SOURCES, 1, stop=stop),
    "query": lambda model, stop: model.query("q", "history", stop=stop),
}
every_call = pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)


class Asking:
    """Run one call on a thread, as the chat of a window does."""

    def __init__(self, call: Callable[[], object]) -> None:
        self._call = call
        self.raised: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self._call()
        except BaseException as exc:
            self.raised = exc

    def join(self) -> BaseException | None:
        """Wait for the end of the call, and return what it raised."""
        self._thread.join(PATIENCE)
        assert not self._thread.is_alive()
        return self.raised


@every_call
class TestAnthropic:
    def test_a_stop_closes_the_connection(self, monkeypatch, call: Call) -> None:
        monkeypatch.setenv(anthropic.KEY_VARIABLE, "example-key")
        stop = Stop()
        with silent_server() as server:
            monkeypatch.setattr(anthropic, "ENDPOINT", f"http://{server.place}/v1")
            asking = Asking(lambda: call(AnthropicLanguageModel("m"), stop))
            assert server.asked.wait(PATIENCE)
            assert not server.closed.is_set()
            assert stop.stop()
            assert isinstance(asking.join(), Stopped)
            assert server.closed.wait(PATIENCE)


@every_call
class TestOllama:
    def test_a_stop_closes_the_connection(self, call: Call) -> None:
        stop = Stop()
        with silent_server() as server:
            model = OllamaLanguageModel("m", host=server.place)
            asking = Asking(lambda: call(model, stop))
            assert server.asked.wait(PATIENCE)
            assert not server.closed.is_set()
            assert stop.stop()
            assert isinstance(asking.join(), Stopped)
            assert server.closed.wait(PATIENCE)


class Claude:
    """A command in the place of claude, with a child that would outlive it.

    Both hold the write end of a fifo open. The fifo gives its end only when
    the last of them is gone, so no test asks for a process by its number.
    """

    def __init__(self, directory: Path) -> None:
        self._fifo = directory / "alive"
        os.mkfifo(self._fifo)
        self.command = directory / "claude"
        self._read = -1

    def write(self, *said: str) -> None:
        """Write the command, which first writes the lines *said*."""
        lines = "\n".join(f"echo '{each}'" for each in said)
        self.command.write_text(
            f"#!/bin/sh\nexec 9>'{self._fifo}'\nsleep 600 &\ncat >/dev/null\n"
            f"{lines}\necho works >&9\nwait\n"
        )
        self.command.chmod(0o755)

    def open(self) -> None:
        """Wait until the command starts, or until ``release()``."""
        self._read = os.open(self._fifo, os.O_RDONLY)

    def wait_until_it_works(self) -> None:
        """Wait until the command read its prompt, and its child runs."""
        self.open()
        assert self._line() == b"works\n"

    def release(self) -> None:
        """End a wait for a command that never opened the fifo."""
        with contextlib.suppress(OSError):
            os.close(os.open(self._fifo, os.O_WRONLY | os.O_NONBLOCK))

    def is_gone(self) -> bool:
        """Wait for the end of the command and of its child."""
        while self._line():
            pass
        return True

    def _line(self) -> bytes:
        ready, _, _ = select.select([self._read], [], [], PATIENCE)
        assert ready, "a process still runs"
        return os.read(self._read, 100)

    def close(self) -> None:
        if self._read >= 0:
            os.close(self._read)


@pytest.fixture()
def claude(tmp_path: Path):
    made = Claude(tmp_path)
    made.write()
    yield made
    made.close()


def _started(claude: Claude, call: Callable[[], object]) -> Asking:
    def run() -> None:
        try:
            call()
        finally:
            claude.release()

    return Asking(run)


def _asking(claude: Claude, call: Callable[[], object]) -> Asking:
    asking = _started(claude, call)
    claude.wait_until_it_works()
    return asking


def _model(claude: Claude, **options) -> ClaudeCliLanguageModel:
    return ClaudeCliLanguageModel(
        "m", options=CallOptions(claude=str(claude.command), **options)
    )


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in")
class TestClaudeCli:
    @every_call
    def test_a_stop_leaves_no_process(self, claude: Claude, call: Call) -> None:
        stop = Stop()
        asking = _asking(claude, lambda: call(_model(claude), stop))
        assert stop.stop()
        assert isinstance(asking.join(), Stopped)
        assert claude.is_gone()

    def test_a_stop_of_a_stream_leaves_no_process(self, claude: Claude) -> None:
        stop = Stop()
        model = _model(claude)
        asking = _asking(
            claude,
            lambda: model.answer("q", SOURCES, lambda block: None, stop=stop),
        )
        assert stop.stop()
        assert isinstance(asking.join(), Stopped)
        assert claude.is_gone()

    def test_a_call_that_nobody_stops_gives_its_reply(self, tmp_path: Path) -> None:
        """Each call of a window has a handle, and most end by themselves."""
        said = {
            "is_error": False,
            "structured_output": {"query": "watchdog reset"},
            "usage": {"input_tokens": 90, "output_tokens": 5},
        }
        command = tmp_path / "claude"
        command.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{json.dumps(said)}'\n")
        command.chmod(0o755)
        stop = Stop()
        model = ClaudeCliLanguageModel("m", options=CallOptions(claude=str(command)))
        assert model.query("and it?", "history", stop=stop).text == "watchdog reset"
        assert not stop.stopped

    @pytest.mark.parametrize("on_block", [None, lambda block: None])
    def test_a_call_past_its_time_leaves_no_child(self, claude, on_block) -> None:
        """The child held the pipe open, so the call waited for its end."""
        model = _model(claude, timeout=1.0)
        asking = _started(
            claude, lambda: model.answer("q", SOURCES, on_block, stop=Stop())
        )
        claude.open()
        assert "did not answer within 1 s" in str(asking.join())
        assert isinstance(asking.raised, LanguageModelError)
        assert claude.is_gone()


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in")
class TestAStoppedSession:
    """A later question never resumes the session of a stopped one."""

    @pytest.fixture()
    def kept(self, tmp_path: Path, monkeypatch) -> Path:
        """Return the directory where claude keeps the files of its sessions."""
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
        place = tmp_path / "config" / "projects" / "tree"
        place.mkdir(parents=True)
        return place

    def test_the_session_of_a_stopped_call_is_deleted(
        self, claude: Claude, kept: Path, monkeypatch
    ) -> None:
        started = {"type": "system", "subtype": "init", "session_id": "s1"}
        claude.write(json.dumps(started))
        (kept / "s1.jsonl").write_text("the text of the tree")
        stop = Stop()
        model = _model(claude, resume=True)
        read = threading.Event()
        event = claude_cli._event

        def reading(line: str) -> dict:
            found = event(line)
            read.set()
            return found

        monkeypatch.setattr(claude_cli, "_event", reading)
        asking = _asking(
            claude,
            lambda: model.answer("q", SOURCES, lambda block: None, "chat", stop=stop),
        )
        # The backend uses the line before it asks for the next one.
        assert read.wait(PATIENCE)
        assert stop.stop()
        assert isinstance(asking.join(), Stopped)
        assert list(kept.iterdir()) == []

    def test_a_question_after_a_stop_starts_a_new_session(
        self, claude: Claude, kept: Path
    ) -> None:
        model = _model(claude, resume=True)
        model._conversations["chat"] = claude_cli.Conversation("s0", "answer", {})
        (kept / "s0.jsonl").write_text("the text of the tree")
        stop = Stop()
        asking = _asking(
            claude, lambda: model.answer("q", SOURCES, conversation="chat", stop=stop)
        )
        assert stop.stop()
        assert isinstance(asking.join(), Stopped)
        assert model._resumed("chat", "answer", SOURCES) == (SOURCES, None)
        assert list(kept.iterdir()) == []


class TestAfterTheStop:
    """A call that starts after the stop starts no request."""

    @every_call
    @pytest.mark.parametrize("on_block", [None, print])
    def test_claude_does_not_start(self, monkeypatch, call: Call, on_block) -> None:
        started: list[object] = []
        monkeypatch.setattr(claude_cli.subprocess, "Popen", started.append)
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")
        stop = Stop()
        stop.stop()
        with pytest.raises(Stopped):
            call(ClaudeCliLanguageModel("m"), stop)
        with pytest.raises(Stopped):
            ClaudeCliLanguageModel("m").answer("q", SOURCES, on_block, stop=stop)
        assert started == []

    @every_call
    def test_no_connection_opens(self, monkeypatch, call: Call) -> None:
        monkeypatch.setenv(anthropic.KEY_VARIABLE, "example-key")
        stop = Stop()
        stop.stop()
        with silent_server() as server:
            monkeypatch.setattr(anthropic, "ENDPOINT", f"http://{server.place}/v1")
            for model in (
                AnthropicLanguageModel("m"),
                OllamaLanguageModel("m", host=server.place),
            ):
                with pytest.raises(Stopped):
                    call(model, stop)
            assert not server.asked.is_set()

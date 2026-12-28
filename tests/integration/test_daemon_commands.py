"""Test ish daemon status and stop on a real daemon, also one that hangs."""

import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.daemon import mcp
from ish.application.ports.daemon import TreeState
from ish.interfaces import daemon_control as control
from ish.interfaces import processes
from ish.interfaces.cli import run
from ish.interfaces.python.api import Ish
from tests.stub_ollama import StubOllama

FILES = 3


@pytest.fixture()
def ollama(monkeypatch) -> Iterator[StubOllama]:
    """Let no process of a test ask an Ollama of the machine."""
    stub = StubOllama()
    monkeypatch.setenv("OLLAMA_HOST", stub.address)
    yield stub
    stub.close()


@pytest.fixture()
def daemon(
    short_runtime_dir, tmp_path: Path, build_daemon, monkeypatch, ollama
) -> Iterator[subprocess.Popen]:
    """Start a daemon that keeps an empty tree, and wait until it answers."""
    monkeypatch.setattr(bootstrap, "build_daemon", build_daemon)
    monkeypatch.setenv("ISH_WATCH_TREES", str(tmp_path))
    code = "from ish.interfaces.cli import run; raise SystemExit(run())"
    script = tmp_path / "ish"
    script.write_text(code)
    with subprocess.Popen(
        [sys.executable, "-P", str(script), "daemon", "-v"],
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stderr is not None
        # The daemon opens its doorway before it says this.
        assert any("Keeping 1 paths current" in line for line in process.stderr)
        yield process
        process.kill()


def _pid() -> int:
    """Return the process of the daemon. Windows starts it below another one."""
    record = bootstrap.read_daemon()
    assert record is not None
    return record.pid


def test_status_and_stop(daemon: subprocess.Popen, capsys) -> None:
    pid = _pid()
    if os.name == "posix":
        assert pid == daemon.pid
        assert processes.daemon_has(pid)
    assert run(["daemon", "status"]) == 0
    said = capsys.readouterr().out
    assert f"process {pid}, started " in said
    assert "started by: a person" in said
    assert run(["daemon", "stop"]) == 0
    assert f"Stopped the ish daemon (process {pid})" in capsys.readouterr().out
    assert daemon.wait(60) == 0
    assert run(["daemon", "status"]) == 1


@pytest.mark.usefixtures("daemon")
def test_a_call_refreshes_an_index(tmp_path: Path, ollama: StubOllama) -> None:
    """The child of the daemon works, and the program hears of it."""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "ish.toml").write_text('git = false\ninclude = [".*[.]py$"]\n')
    for number in range(FILES):
        (tree / f"m{number}.py").write_text(f"def name_{number}():\n    pass\n")
    steps: list[TreeState] = []
    client = bootstrap.build_daemon()
    (state,) = client.index([tree], on_state=steps.append)
    client.close()
    assert state.checked is not None and state.problem is None
    assert steps
    texts = [text for text in ollama.asked if text.startswith("search_document")]
    assert len(texts) == FILES
    with Ish(tree) as ish:
        assert ish.held() == FILES


@pytest.mark.skipif(os.name != "posix", reason="ish ends no process on Windows")
def test_a_daemon_that_hangs_is_killed(
    daemon: subprocess.Popen, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(mcp, "HANDSHAKE_SECONDS", 0.0)
    monkeypatch.setattr(control, "TERM_SECONDS", 0.0)
    # The system can need long to end a process on a slow machine.
    monkeypatch.setattr(control, "KILL_SECONDS", 60.0)
    daemon.send_signal(signal.SIGSTOP)
    assert run(["daemon", "status"]) == 1
    assert f"runs (process {daemon.pid}), and it gave no" in capsys.readouterr().err
    assert run(["daemon", "stop"]) == 0
    assert "so ish sent SIGKILL." in capsys.readouterr().out
    assert daemon.wait(60) == -signal.SIGKILL

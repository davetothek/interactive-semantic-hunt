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
from ish.interfaces import processes
from ish.interfaces.cli import daemon as program
from ish.interfaces.cli import run

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Windows has no channel")


@pytest.fixture()
def daemon(
    short_runtime_dir, tmp_path: Path, build_daemon, monkeypatch
) -> Iterator[subprocess.Popen]:
    """Start a daemon that keeps an empty tree, and wait until it answers."""
    monkeypatch.setattr(bootstrap, "build_daemon", build_daemon)
    monkeypatch.setenv("ISH_WATCH_TREES", str(tmp_path))
    # No test asks an Ollama of the machine.
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:9")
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


def test_status_and_stop(daemon: subprocess.Popen, capsys) -> None:
    assert processes.daemon_has(daemon.pid)
    assert run(["daemon", "status"]) == 0
    said = capsys.readouterr().out
    assert f"process {daemon.pid}, started " in said
    assert "started by: a person" in said
    assert run(["daemon", "stop"]) == 0
    assert f"Stopped the ish daemon (process {daemon.pid})" in capsys.readouterr().out
    assert daemon.wait(60) == 0
    assert run(["daemon", "status"]) == 1


def test_a_daemon_that_hangs_is_killed(
    daemon: subprocess.Popen, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(mcp, "HANDSHAKE_SECONDS", 0.0)
    monkeypatch.setattr(program, "TERM_SECONDS", 0.0)
    # The system can need long to end a process on a slow machine.
    monkeypatch.setattr(program, "KILL_SECONDS", 60.0)
    daemon.send_signal(signal.SIGSTOP)
    assert run(["daemon", "status"]) == 1
    assert f"runs (process {daemon.pid}), and it gave no" in capsys.readouterr().err
    assert run(["daemon", "stop"]) == 0
    assert "so ish sent SIGKILL." in capsys.readouterr().out
    assert daemon.wait(60) == -signal.SIGKILL

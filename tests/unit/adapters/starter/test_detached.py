"""Test the start of a process that outlives its program, also of the real daemon."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from pathlib import Path

import pytest

from ish import bootstrap, programs
from ish.adapters.daemon import mcp
from ish.adapters.starter.detached import DetachedStarter
from ish.application.ports.daemon import DaemonState
from ish.application.ports.service_manager import ServiceState
from ish.application.ports.starter import CannotStart, Starter
from ish.interfaces.cli import daemon as program
from ish.settings import Settings
from tests.unit.interfaces.daemon.talking import SOON

posix = pytest.mark.skipif(os.name != "posix", reason="Windows has no channel yet")

# Say what the process has. The program gives it no way to say that but a name.
WHAT_IT_HAS = """
import json, os, sys

def is_open(number):
    try:
        os.fstat(number)
    except OSError:
        return False
    return True

null = os.stat(os.devnull).st_rdev
print(json.dumps({
    "pid": os.getpid(),
    "session": os.getsid(0),
    "directory": os.getcwd(),
    "environ": dict(os.environ),
    "streams": [os.fstat(number).st_rdev == null for number in range(3)],
    "open": is_open(int(sys.argv[2])),
}), file=open(sys.argv[1], "w"))
"""


def _waits() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "ish-daemon-end"]


@posix
def test_the_process_has_nothing_of_the_program(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ISH_MCP_TOKEN", "hunter2")
    said = tmp_path / "said"
    os.mkfifo(said)
    read, write = os.pipe()
    os.set_inheritable(write, True)
    words = [sys.executable, "-c", WHAT_IT_HAS, str(said), str(write)]
    DetachedStarter(words).start()
    # The process is no zombie after its end, however long this program lives.
    (wait,) = _waits()
    found = json.loads(said.read_text())
    wait.join(SOON)
    with pytest.raises(ChildProcessError):
        os.waitpid(found["pid"], os.WNOHANG)
    os.close(read)
    os.close(write)
    assert found["session"] == found["pid"]
    assert found["directory"] == programs.outside_every_tree()
    assert found["streams"] == [True] * 3
    assert found["open"] is False
    assert found["environ"]["PATH"] == os.environ["PATH"]
    assert "hunter2" not in found["environ"].values()


def test_a_process_that_does_not_start_says_why(tmp_path: Path) -> None:
    starter = DetachedStarter([str(tmp_path / "gone")])
    assert isinstance(starter, Starter)
    with pytest.raises(CannotStart, match="the system starts no process"):
        starter.start()
    assert _waits() == []


class NoService:
    """A system with no service of ish."""

    def state(self) -> ServiceState:
        return ServiceState(False, False, False)


@pytest.fixture()
def real(
    short_runtime_dir, build_daemon, build_starter, monkeypatch
) -> Iterator[Callable[[], DaemonState]]:
    """Give a call that finds or starts a real daemon. End that daemon."""
    # No daemon asks an Ollama of the machine, and no test the service manager.
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:9")
    monkeypatch.setattr(bootstrap, "build_daemon", build_daemon)
    monkeypatch.setattr(
        bootstrap, "build_service_manager", lambda **_named: NoService()
    )
    for limit in ("START_SECONDS", "FIND_SECONDS", "HANDSHAKE_SECONDS", "CALL_SECONDS"):
        monkeypatch.setattr(mcp, limit, float(SOON))
    monkeypatch.setattr(program, "STOP_SECONDS", float(SOON))

    def status() -> DaemonState:
        # Each call is a program of its own.
        starter = build_starter(Settings())
        return build_daemon(starter=starter).status()

    yield status
    # A second daemon that still starts takes the lock when the first one ends.
    end = time.monotonic() + SOON
    while len(_waits()) > 1 and time.monotonic() < end:
        _waits()[0].join(0.05)
    program.end_daemon()
    for wait in _waits():
        wait.join(SOON)
    assert _waits() == []


@posix
class TestTheRealDaemon:
    def test_ten_starters_at_once_give_one_daemon(self, real) -> None:
        answers: list[Future[DaemonState]] = [Future() for _program in range(10)]
        together = threading.Barrier(len(answers))

        def ask(answer: Future[DaemonState]) -> None:
            together.wait(SOON)
            try:
                answer.set_result(real())
            except BaseException as exc:
                answer.set_exception(exc)

        for answer in answers:
            threading.Thread(target=ask, args=[answer], daemon=True).start()
        found = [answer.result(2 * SOON) for answer in answers]
        assert len({state.pid for state in found}) == 1
        assert {state.started_by for state in found} == {"host"}
        # Nobody reads its standard error, so it keeps a log.
        assert found[0].log == bootstrap.state_dir() / bootstrap.DAEMON_LOG

    def test_it_outlives_the_process_group_of_its_starter(self, real) -> None:
        code = (
            "import sys\n"
            "from ish import bootstrap\n"
            "from ish.adapters.daemon import mcp\n"
            "from ish.adapters.starter.detached import DetachedStarter\n"
            f"mcp.START_SECONDS = {SOON}\n"
            "words = [*bootstrap.daemon_command(), '--detached']\n"
            "starter = DetachedStarter(words)\n"
            "starter.allowed = True\n"
            "print(bootstrap.build_daemon(starter=starter).status().pid, flush=True)\n"
            "sys.stdin.read()\n"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as host:
            assert host.stdout is not None
            pid = int(host.stdout.readline())
            os.killpg(host.pid, signal.SIGKILL)
        assert host.returncode == -signal.SIGKILL
        assert real().pid == pid

    def test_a_restart_starts_one_with_no_daemon_and_replaces_one(
        self, real, build_starter, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_starter", build_starter)
        assert program.main(["restart"]) == 0
        first = real().pid
        said = f"An ish daemon runs now (process {first}). See: ish daemon status\n"
        assert capsys.readouterr().out == said
        assert program.main(["restart"]) == 0
        assert real().pid != first
        assert f"Stopped the ish daemon (process {first})" in capsys.readouterr().out

"""Test the start of a process that outlives its program, also of the real daemon."""

import errno
import json
import os
import runpy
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
from ish.adapters.starter import detached
from ish.adapters.starter.detached import DetachedStarter
from ish.application.ports.daemon import DaemonState
from ish.application.ports.service_manager import ServiceState
from ish.application.ports.starter import CannotStart, Starter
from ish.interfaces import daemon_control as control
from ish.interfaces.cli import daemon as program
from ish.settings import Settings
from tests.unit.interfaces.daemon.talking import SOON

posix = pytest.mark.skipif(os.name != "posix", reason="Windows has no sessions")
windows = pytest.mark.skipif(os.name != "nt", reason="Only Windows has such a console")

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
@pytest.mark.parametrize("in_two_steps", [False, True])
def test_the_process_has_nothing_of_the_program(
    tmp_path: Path, monkeypatch, in_two_steps: bool
) -> None:
    monkeypatch.setenv("ISH_MCP_TOKEN", "hunter2")
    said = tmp_path / "said"
    os.mkfifo(said)
    read, write = os.pipe()
    os.set_inheritable(write, True)
    words = [sys.executable, "-c", WHAT_IT_HAS, str(said), str(write)]
    DetachedStarter(words, in_two_steps=in_two_steps).start()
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
    starter = DetachedStarter([str(tmp_path / "gone")], in_two_steps=False)
    assert isinstance(starter, Starter)
    with pytest.raises(CannotStart, match="the system starts no process"):
        starter.start()
    assert _waits() == []


def _starts(said: Path) -> list[str]:
    """Return a command that writes to *said*."""
    code = "import sys; open(sys.argv[1], 'w').write('it runs')"
    return [sys.executable, "-c", code, str(said)]


def _ended() -> None:
    for wait in _waits():
        wait.join(SOON)
    assert _waits() == []


def test_a_job_that_lets_no_process_go_starts_it_all_the_same(
    tmp_path: Path, monkeypatch
) -> None:
    """Some hosts put each program in such a job, and Windows refuses the flag."""
    monkeypatch.setattr(detached, "QUIET", 1)
    monkeypatch.setattr(detached, "LEAVE_THE_JOB", 2)
    begin, flags = subprocess.Popen, []

    def popen(words, *, creationflags: int, **given) -> subprocess.Popen:
        flags.append(creationflags)
        if creationflags & 2:
            raise PermissionError(errno.EACCES, "Access is denied")
        return begin(words, **given)

    monkeypatch.setattr(subprocess, "Popen", popen)
    said = tmp_path / "said"
    DetachedStarter(_starts(said), in_two_steps=False).start()
    _ended()
    assert said.read_text() == "it runs"
    assert flags == [3, 1]


def test_the_first_process_starts_the_command_and_ends(
    tmp_path: Path, monkeypatch
) -> None:
    said = tmp_path / "said"
    monkeypatch.setattr(sys, "argv", ["_first", *_starts(said)])
    runpy.run_module(detached.FIRST, run_name="__main__")
    _ended()
    assert said.read_text() == "it runs"


# Say whether each of the two processes has a console, and a window that shows.
CONSOLES = """
import ctypes, subprocess, sys
kernel, user = ctypes.windll.kernel32, ctypes.windll.user32
kernel.GetConsoleWindow.restype = ctypes.c_void_p
user.IsWindowVisible.argtypes = [ctypes.c_void_p]
window = kernel.GetConsoleWindow()
found = [kernel.GetConsoleCP() != 0, bool(window and user.IsWindowVisible(window))]
if len(sys.argv) == 1:
    print(*found)
else:
    words = [sys.executable, "-c", open(sys.argv[2]).read()]
    child = subprocess.run(words, capture_output=True, text=True, check=True)
    open(sys.argv[1], "w").write(f"{found[0]} {found[1]} {child.stdout}")
"""


@windows
def test_no_window_shows_for_it_or_for_a_program_that_it_starts(tmp_path: Path) -> None:
    said, code = tmp_path / "said", tmp_path / "code"
    code.write_text(CONSOLES)
    words = [programs.python(console=True), "-c", CONSOLES, str(said), str(code)]
    DetachedStarter(words, in_two_steps=False).start()
    _ended()
    assert said.read_text().split() == ["True", "False"] * 2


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
    monkeypatch.setattr(control, "STOP_SECONDS", float(SOON))

    def status() -> DaemonState:
        # Each call is a program of its own.
        starter = build_starter(Settings())
        return build_daemon(starter=starter).status()

    yield status
    # A second daemon that still starts takes the lock when the first one ends.
    end = time.monotonic() + SOON
    while len(_waits()) > 1 and time.monotonic() < end:
        _waits()[0].join(0.05)
    control.end_daemon()
    for wait in _waits():
        wait.join(SOON)
    assert _waits() == []


# The starter as ``bootstrap`` makes it for this system.
AS_BUILT = "bootstrap.build_starter(Settings())"

# The one that Windows gets, on each system.
IN_TWO_STEPS = (
    "DetachedStarter([*bootstrap.daemon_command(console=True), '--detached'], "
    "in_two_steps=True)"
)


def _host(starter: str) -> str:
    """Return a program that starts the daemon, names its process, and stays.

    *starter* is the expression that makes the starter.
    """
    return (
        "import sys\n"
        "from ish import bootstrap\n"
        "from ish.adapters.daemon import mcp\n"
        "from ish.adapters.starter.detached import DetachedStarter\n"
        "from ish.settings import Settings\n"
        "from ish.application.ports.service_manager import ServiceState\n"
        "class NoService:\n"
        "    state = staticmethod(lambda: ServiceState(False, False, False))\n"
        "bootstrap.build_service_manager = lambda **_named: NoService()\n"
        f"mcp.START_SECONDS = {SOON}\n"
        f"starter = {starter}\n"
        "starter.allowed = True\n"
        "print(bootstrap.build_daemon(starter=starter).status().pid, flush=True)\n"
        "sys.stdin.read()\n"
    )


def _end_the_tree(pid: int) -> None:
    """End the process *pid*, each one that it started, and each one below those.

    ``taskkill /T`` does so. Do the same with the parent of each process elsewhere.
    """
    if os.name == "nt":
        words = ["taskkill", "/T", "/F", "/PID", str(pid)]
        subprocess.run(words, check=True, capture_output=True, timeout=SOON)
        return
    words = ["ps", "-A", "-o", "pid=,ppid="]
    listing = subprocess.run(words, check=True, capture_output=True, text=True).stdout
    parents = dict(tuple(map(int, line.split())) for line in listing.splitlines())
    tree = [pid]
    for each in tree:
        tree += [child for child, parent in parents.items() if parent == each]
    for each in tree:
        os.kill(each, signal.SIGKILL)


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

    @pytest.mark.parametrize(
        ("end", "starter"),
        [
            pytest.param(
                lambda pid: os.killpg(pid, signal.SIGKILL),
                AS_BUILT,
                marks=posix,
                id="group",
            ),
            pytest.param(
                _end_the_tree,
                AS_BUILT if os.name == "nt" else IN_TWO_STEPS,
                id="tree",
            ),
        ],
    )
    def test_it_outlives_a_host_that_ends_with_all_that_it_started(
        self, real, end: Callable[[int], None], starter: str
    ) -> None:
        with subprocess.Popen(
            [sys.executable, "-c", _host(starter)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as host:
            assert host.stdout is not None
            pid = int(host.stdout.readline())
            end(host.pid)
            assert host.wait(SOON) != 0
        assert real().pid == pid

    def test_a_restart_starts_one_with_no_daemon_and_replaces_one(
        self, real, build_starter, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_starter", build_starter)
        monkeypatch.delenv("ISH_DAEMON")
        assert program.main(["restart"]) == 0
        first = real().pid
        said = f"An ish daemon runs now (process {first}). See: ish daemon status\n"
        assert capsys.readouterr().out == said
        assert program.main(["restart"]) == 0
        assert real().pid != first
        assert f"Stopped the ish daemon (process {first})" in capsys.readouterr().out

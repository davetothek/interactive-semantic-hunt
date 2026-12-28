"""Test ish daemon status, stop, and restart, on a terminal."""

import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.freshness import HELD, old_service
from ish.application.ports.channel import DaemonRecord, StartedBy, Unreachable
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    StopReason,
    TreeState,
)
from ish.application.ports.service_manager import ServiceError, ServiceState
from ish.interfaces import daemon_control as control
from ish.interfaces import processes
from ish.interfaces.cli import daemon as program
from ish.interfaces.cli import run
from ish.settings import Settings, user_config_path
from tests.local_daemon import LocalDaemon, NoStarter

posix = pytest.mark.skipif(os.name != "posix", reason="Windows has no SIGKILL")

NOW = 1_800_000_000.0
STATE = DaemonState(
    version="1.2.3",
    pid=42,
    prefix=Path("/venv"),
    started=NOW - 7200,
    started_by="person",
    index=Path("/data/ish"),
    log=None,
)
ONE, TWO = Path("/p/one"), Path("/p/two")
MISSING = "  A path of watch_trees can be missing here. To see each one, run: ish watch"


@pytest.fixture()
def local() -> LocalDaemon:
    """The daemon that each command of the test finds."""
    daemon = bootstrap.build_daemon()
    assert isinstance(daemon, LocalDaemon)
    return daemon


class Service:
    """A service manager whose old process still runs, as just after its lock is free.

    A start of a service that runs does nothing, as in systemd and launchd.
    """

    def __init__(self) -> None:
        self.started = 0
        self.fail = ""
        self.installed = False

    def start(self) -> None:
        """Do nothing."""

    def restart(self) -> None:
        if self.fail:
            raise ServiceError(self.fail)
        self.started += 1

    def state(self) -> ServiceState:
        return ServiceState(self.installed, enabled=self.installed, running=False)


@pytest.fixture(autouse=True)
def service(monkeypatch) -> Service:
    """Keep each test off the service manager of the system."""
    made = Service()
    monkeypatch.setattr(bootstrap, "build_service_manager", lambda: made)
    return made


@pytest.fixture()
def held(local, monkeypatch) -> Iterator[Callable[..., None]]:
    """Let a daemon run: a record, and the lock until a ``stop`` call frees it."""
    lock = bootstrap.build_daemon_lock()
    for limit in ("STOP_SECONDS", "TERM_SECONDS", "KILL_SECONDS"):
        monkeypatch.setattr(control, limit, 0.0)

    def runs(
        started_by: StartedBy = "person", pid: int = 42, index: str = "/data/ish"
    ) -> None:
        assert lock.take()
        bootstrap.write_daemon(
            DaemonRecord("a", pid, "1.2.3", "/venv", Path(index), 5.5, started_by)
        )
        local.runs(STATE)
        local.ends = lock.free

    yield runs
    lock.free()


@pytest.fixture()
def signals(monkeypatch) -> list[tuple[int, str]]:
    """Keep each signal, and send none. Each process is an ish daemon."""
    sent: list[tuple[int, str]] = []

    def kill(pid: int, number: int) -> None:
        sent.append((pid, signal.Signals(number).name))

    monkeypatch.setattr(control.os, "kill", kill)
    monkeypatch.setattr(processes, "daemon_has", lambda pid: True)
    return sent


class TestStatus:
    def test_with_no_daemon_it_says_how_to_start_one(self, capsys) -> None:
        assert run(["daemon", "status"]) == 1
        said = capsys.readouterr().out
        assert said.startswith("No ish daemon runs. To start one now and at each")
        assert "ish install service" in said
        assert said.endswith("run: ish daemon\n")

    def test_the_daemon_and_each_index(self, local, capsys) -> None:
        local.runs(replace(STATE, trees=(TreeState(ONE, checked=5.0),)))
        assert run(["daemon", "status"]) == 0
        said = capsys.readouterr().out
        assert "ish daemon 1.2.3, process 42, started " in said
        assert "/p/one  up to date, last check " in said.replace("\\", "/")

    def test_a_service_that_starts_an_older_ish(
        self, local, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(program, "version", lambda: "1.3.0")
        local.runs(STATE)
        local.old_service = STATE.version
        assert run(["daemon", "status"]) == 0
        last = capsys.readouterr().out.splitlines()[-1]
        assert last == f"  {old_service('1.2.3', '1.3.0')}"

    def test_what_it_says_of_the_daemon(self) -> None:
        assert program.status_lines(STATE, NOW) == [
            "ish daemon 1.2.3, process 42, started 2 h ago",
            "  started by: a person",
            f"  install   : {Path('/venv')}",
            f"  indexes in: {Path('/data/ish')}",
            "  It has no index to show yet.",
            MISSING,
        ]

    def test_a_path_with_no_index_yet_is_not_hidden(self) -> None:
        """The daemon has no state for a path whose folder is gone."""
        state = replace(STATE, trees=(TreeState(ONE, checked=NOW),))
        lines = program.status_lines(state, NOW)
        assert lines[-2:] == [f"  {ONE}  up to date, last check 0 s ago", MISSING]

    def test_a_log_and_a_starter_of_a_newer_daemon(self) -> None:
        log = Path("/state/daemon.log")
        state = replace(STATE, log=log, started_by="cron", started=NOW + 9)
        lines = program.status_lines(state, NOW)
        assert lines[0].endswith("started 0 s ago")
        assert lines[1] == "  started by: cron"
        assert f"  log       : {log}" in lines

    @pytest.mark.parametrize(
        ("state", "said"),
        [
            (TreeState(ONE, checked=NOW - 40), "up to date, last check 40 s ago"),
            (TreeState(ONE), "waiting, last check not on record"),
            (
                TreeState(ONE, Phase.WAITING, checked=NOW - 40, behind=(TWO,)),
                f"waiting for {TWO}, last check 40 s ago",
            ),
            (
                TreeState(ONE, Phase.REFRESHING, "read", 1, 8),
                "refreshing (Reading 1 of 8 files), last check not on record",
            ),
            (
                TreeState(ONE, Phase.REFRESHING, "refresh"),
                "refreshing, last check not on record",
            ),
            (
                TreeState(
                    ONE,
                    checked=NOW - 7200,
                    problem=Problem(ProblemKind.DISK, {"said": "It is\nfull.\x1b[2J"}),
                ),
                "index failed, last check 2 h ago. The last refresh failed: "
                "It is full.[2J",
            ),
        ],
    )
    def test_what_it_says_of_an_index(self, state: TreeState, said: str) -> None:
        lines = program.status_lines(replace(STATE, trees=(state,)), NOW)
        assert lines[-2] == f"  {ONE}  {said}"

    @pytest.mark.skipif(os.name != "posix", reason="Windows names are no bytes")
    def test_a_name_that_is_not_utf8_reaches_a_terminal(self) -> None:
        tree = Path(os.fsdecode(b"/p/\xff\x1b"))
        state = TreeState(tree, Phase.WAITING, behind=(tree,))
        for line in program.status_lines(replace(STATE, trees=(state,)), NOW):
            assert "\x1b" not in line
            line.encode("utf-8")

    def test_a_daemon_that_does_not_answer_is_one_line(self, local, capsys) -> None:
        local.absent = NoDaemon(Absence.SILENT, {"pid": "42", "seconds": "2"})
        assert run(["daemon", "status"]) == 1
        assert capsys.readouterr() == (
            "",
            "ish daemon: An ish daemon runs (process 42), and it gave no answer in "
            "2 s. To start it again, run: ish daemon restart\n",
        )

    @pytest.mark.parametrize("action", program.ACTIONS)
    def test_a_disk_with_no_locks_is_no_free_lock(
        self, local, capsys, action: str
    ) -> None:
        """Nobody can tell whether a daemon runs, so a restart starts no second one."""
        fields = {"obstacle": "locks", "path": "/data/daemon.lock"}
        local.absent = NoDaemon(Absence.BLOCKED, fields)
        assert run(["daemon", action]) == 1
        said = capsys.readouterr()
        assert said.out == ""
        assert said.err.startswith(
            "ish daemon: This program cannot reach an ish daemon"
        )
        assert "/data/daemon.lock" in said.err


class TestStop:
    def test_no_daemon_is_what_a_stop_wants(self, capsys) -> None:
        assert run(["daemon", "stop"]) == 0
        assert capsys.readouterr().out == "No ish daemon runs.\n"

    def test_a_daemon_that_answers_ends(self, local, held, signals, capsys) -> None:
        held()
        assert run(["daemon", "stop"]) == 0
        assert local.stopped == [StopReason.ASKED]
        assert signals == []
        assert capsys.readouterr().out == (
            "Stopped the ish daemon (process 42), which wrote the indexes in "
            f"{Path('/data/ish')}.\n"
        )

    @posix
    def test_a_control_character_of_a_path_does_not_reach_the_terminal(
        self, held, capsys
    ) -> None:
        held(index="/data/\x1b[2Jish")
        assert run(["daemon", "stop"]) == 0
        assert "in /data/[2Jish." in capsys.readouterr().out

    def test_a_service_starts_again_at_the_login(self, held, capsys) -> None:
        held("service")
        assert run(["daemon", "stop"]) == 0
        said = capsys.readouterr().out
        assert "This is no switch: the service starts a new one at the next" in said
        assert "ish uninstall service" in said

    def test_a_daemon_with_no_record_ends_too(self, local, capsys) -> None:
        local.runs()
        assert run(["daemon", "stop"]) == 0
        assert capsys.readouterr().out == "Stopped the ish daemon.\n"

    def test_a_silent_daemon_gets_a_signal(
        self, local, held, signals, monkeypatch, capsys
    ) -> None:
        held()
        local.absent = NoDaemon(Absence.SILENT)

        def ends(pid: int, number: int) -> None:
            signals.append((pid, signal.Signals(number).name))
            local.ends()
            # It ended by itself just before the signal.
            raise ProcessLookupError

        monkeypatch.setattr(control.os, "kill", ends)
        assert run(["daemon", "stop"]) == 0
        assert signals == [(42, "SIGTERM")]
        assert "No call ended it, so ish sent SIGTERM." in (capsys.readouterr().out)

    @posix
    def test_a_daemon_that_took_the_call_and_stays_gets_a_signal(
        self, local, held, signals
    ) -> None:
        held()
        local.ends = lambda: None
        assert run(["daemon", "stop"]) == 1
        assert local.stopped == [StopReason.ASKED]
        assert signals[0] == (42, "SIGTERM")

    @posix
    @pytest.mark.parametrize(
        ("absent", "first"),
        [(None, control.STOP_SECONDS), (NoDaemon(Absence.SILENT), 0.0)],
    )
    def test_how_long_it_waits_for_the_lock(
        self, local, signals, monkeypatch, absent, first: float
    ) -> None:
        """A daemon that gave no answer gets no time to end by itself."""
        # The time before each signal, and after the last one.
        waits = [0.0] * 3

        class Lock:
            def take(self, seconds: float) -> bool:
                waits[len(signals)] += seconds
                return waits == limits

            def free(self) -> None:
                """Do nothing."""

        index = Path("/data/ish")
        record = DaemonRecord("a", 42, "1.2.3", "/venv", index, 5.5, "person")
        bootstrap.data_dir().mkdir(parents=True)
        bootstrap.write_daemon(record)
        local.runs()
        local.absent = absent
        monkeypatch.setattr(bootstrap, "build_daemon_lock", Lock)
        limits = [first, control.TERM_SECONDS, control.KILL_SECONDS]
        assert run(["daemon", "stop"]) == 0
        assert waits == limits

    @posix
    def test_a_service_that_was_killed_can_start_at_once(
        self, local, held, signals, monkeypatch, capsys
    ) -> None:
        held("service")
        local.absent = NoDaemon(Absence.SILENT)

        def kill(pid: int, number: int) -> None:
            signals.append((pid, signal.Signals(number).name))
            if number == signal.SIGKILL:
                local.ends()

        monkeypatch.setattr(control.os, "kill", kill)
        assert run(["daemon", "stop"]) == 0
        assert signals == [(42, "SIGTERM"), (42, "SIGKILL")]
        said = capsys.readouterr().out
        assert "The service can start a new one now" in said
        assert "no switch" not in said

    @pytest.fixture()
    def waiting(self, local, held) -> None:
        """Let a second daemon take the lock when the first one ends."""
        held()
        last = local.ends

        def next_one() -> None:
            index = Path("/data/ish")
            record = DaemonRecord("a", 43, "1.2.3", "/venv", index, 6.5, "host")
            bootstrap.write_daemon(record)
            local.runs(replace(STATE, pid=43))
            local.ends = last

        local.ends = next_one

    @pytest.mark.parametrize("action", ["stop", "restart"])
    def test_a_daemon_that_waited_for_the_lock_ends_too(
        self, local, waiting, signals, capsys, action: str
    ) -> None:
        """Two programs started a daemon at the same time, and one of them waited."""
        assert run(["daemon", action]) == 0
        assert (local.stopped, signals) == ([StopReason.ASKED] * 2, [])
        said = capsys.readouterr().out
        assert said.startswith("Stopped the ish daemon (process 42)")

    def test_each_of_them_hears_the_reason(self, local, waiting) -> None:
        assert control.end_daemon(StopReason.UPDATE) is not None
        assert local.stopped == [StopReason.UPDATE] * 2

    def test_a_process_that_is_no_daemon_gets_no_signal(self, local, held, capsys):
        """The system gave the pid of a dead daemon to another program."""
        with subprocess.Popen(
            [sys.executable, "-c", "print(input())"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as other:
            held(pid=other.pid)
            local.absent = NoDaemon(Absence.UNREACHABLE)
            assert run(["daemon", "stop"]) == 1
            assert other.communicate("alive\n") == ("alive\n", None)
        assert other.returncode == 0
        said = capsys.readouterr().err
        assert f"Its daemon.json names the process {other.pid}." in said
        assert "ish uninstall service" in said

    @pytest.mark.parametrize("windows", [False, True])
    def test_it_says_how_a_person_ends_what_ish_cannot(
        self, local, held, signals, monkeypatch, capsys, windows: bool
    ) -> None:
        """A signal of Windows ends any process at once, so ish sends none there."""
        monkeypatch.setattr(control, "on_windows", lambda: windows)
        # What ``daemon_has()`` gives for each process of Windows.
        monkeypatch.setattr(processes, "daemon_has", lambda _pid: False)
        held()
        local.absent = NoDaemon(Absence.SILENT)
        assert run(["daemon", "stop"]) == 1
        assert signals == []
        end = (
            "End it where you started it. When the service runs it, run: ish uninstall "
            "service"
        )
        if windows:
            end += (
                ". Or end the process in the Task Manager, when the column Command "
                "line shows ish.interfaces.daemon or ish daemon"
            )
        assert capsys.readouterr().err.endswith(f"daemon of yours. {end}\n")

    def test_a_daemon_that_nothing_names_stays(self, local, held, capsys) -> None:
        held()
        (bootstrap.data_dir() / bootstrap.DAEMON_FILE).unlink()
        local.absent = NoDaemon(Absence.UNREACHABLE)
        assert run(["daemon", "stop"]) == 1
        assert capsys.readouterr().err == f"ish daemon: {HELD}\n"

    def test_a_record_that_does_not_open_names_nothing(
        self, local, held, monkeypatch, capsys
    ) -> None:
        held()

        def refuses() -> None:
            raise Unreachable("denied", Path("/data/daemon.json"))

        monkeypatch.setattr(bootstrap, "read_daemon", refuses)
        fields = {"obstacle": "denied", "path": "/data/daemon.json"}
        local.absent = NoDaemon(Absence.UNREACHABLE, fields)
        assert run(["daemon", "stop"]) == 1
        said = capsys.readouterr().err
        assert "the system does not allow the use of /data/daemon.json" in said

    def test_a_lock_that_nobody_can_read_is_one_line(
        self, local, monkeypatch, capsys
    ) -> None:
        class Lock:
            def take(self, seconds: float) -> bool:
                raise Unreachable("locks", Path("/data"))

        local.runs()
        monkeypatch.setattr(bootstrap, "build_daemon_lock", Lock)
        assert run(["daemon", "stop"]) == 1
        said = capsys.readouterr().err
        assert "is on a disk that has no file locks" in said


class TestRestart:
    def test_the_service_starts_again(self, held, service, capsys) -> None:
        """The lock is free a moment before the process of the daemon ends."""
        held("service")
        assert run(["daemon", "restart"]) == 0
        assert service.started == 1
        # The manager took the request. It does not say that a daemon runs now.
        assert capsys.readouterr().out.endswith(
            "Asked the service to start again. In a few seconds, run: ish daemon "
            "status\n"
        )

    @pytest.mark.parametrize("runs", [False, True], ids=["stopped", "person"])
    def test_a_stopped_service_starts_also_when_no_program_may_start_one(
        self, held, service, monkeypatch, capsys, runs: bool
    ) -> None:
        """``ish doctor`` names this command for a service that is stopped."""
        monkeypatch.setattr(NoStarter, "allowed", False)
        service.installed = True
        if runs:
            held()
        assert run(["daemon", "restart"]) == 0
        assert service.started == 1
        assert "Asked the service to start again." in capsys.readouterr().out

    def test_with_no_service_and_no_start_allowed_it_says_why(
        self, local, service, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(NoStarter, "allowed", False)
        local.absent = NoDaemon(Absence.NEVER)
        assert run(["daemon", "restart"]) == 1
        assert service.started == 0
        assert 'the option daemon is "never"' in capsys.readouterr().err

    def test_a_service_that_does_not_start_is_an_error(
        self, held, service, capsys
    ) -> None:
        held("service")
        service.fail = "systemctl failed: no bus"
        assert run(["daemon", "restart"]) == 1
        assert capsys.readouterr().err == "ish daemon: systemctl failed: no bus\n"

    @pytest.fixture()
    def asked(self, local, monkeypatch) -> list[Settings]:
        """The settings of each call that may start a daemon. One comes at once."""
        seen: list[Settings] = []

        def build(settings=None, *, starter=None) -> LocalDaemon:
            if starter is not None:
                seen.append(starter.settings)
                local.runs(replace(STATE, pid=43))
            return local

        monkeypatch.setattr(bootstrap, "build_daemon", build)
        return seen

    def test_a_daemon_with_no_service_gives_way_to_another_one(
        self, held, service, asked, capsys
    ) -> None:
        held()
        assert run(["daemon", "restart"]) == 0
        assert (service.started, len(asked)) == (0, 1)
        stopped, runs = capsys.readouterr().out.splitlines()
        assert stopped.startswith("Stopped the ish daemon (process 42)")
        assert runs == "An ish daemon runs now (process 43). See: ish daemon status"

    def test_the_starter_decides_on_the_service_where_it_may_start_one(
        self, held, service, asked, capsys
    ) -> None:
        """It asks the service itself, and then this command names the new process."""
        service.installed = True
        held()
        assert run(["daemon", "restart"]) == 0
        assert (service.started, len(asked)) == (0, 1)
        assert "An ish daemon runs now (process 43)" in capsys.readouterr().out

    def test_with_no_daemon_it_starts_one(self, service, asked, capsys) -> None:
        assert run(["daemon", "restart"]) == 0
        assert (service.started, len(asked)) == (0, 1)
        assert capsys.readouterr().out.startswith("An ish daemon runs now (process 43)")

    def test_a_daemon_that_does_not_start_is_an_error(self, local, capsys) -> None:
        local.absent = NoDaemon(Absence.NEVER)
        lock = bootstrap.build_daemon_lock()
        assert run(["daemon", "restart"]) == 1
        assert 'the option daemon is "never"' in capsys.readouterr().err
        assert lock.take()
        lock.free()

    @pytest.mark.parametrize("text", ["daemon = [", "daemon = false"])
    def test_a_config_with_a_mistake_ends_no_daemon(
        self, held, local, build_starter, monkeypatch, capsys, text: str
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_starter", build_starter)
        monkeypatch.delenv("ISH_DAEMON")
        held()
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text(text)
        assert run(["daemon", "restart"]) == 1
        assert local.stopped == []
        assert capsys.readouterr().err.startswith("ish daemon: ")

    def test_a_config_of_the_tree_does_not_count(
        self, asked, tmp_path: Path, monkeypatch
    ) -> None:
        """The daemon belongs to the user, and not to the folder of the shell."""
        config = tmp_path / ".ish" / "config.toml"
        config.parent.mkdir()
        config.write_text("daemon = [")
        monkeypatch.chdir(tmp_path)
        assert run(["daemon", "restart"]) == 0
        assert len(asked) == 1


class TestAnotherDaemonRuns:
    """What an install of the service asks before it takes over."""

    @pytest.mark.parametrize(
        ("starter", "other"), [("host", True), ("person", True), ("service", False)]
    )
    def test_the_daemon_of_the_service_is_no_other_one(
        self, held, starter: StartedBy, other: bool
    ) -> None:
        assert not control.other_daemon_runs()
        held(starter)
        assert control.other_daemon_runs() is other

    def test_a_daemon_that_nothing_names_is_another_one(
        self, held, monkeypatch
    ) -> None:
        held("service")

        def refuses() -> None:
            raise Unreachable("EACCES", Path("/run/daemon.json"))

        monkeypatch.setattr(bootstrap, "read_daemon", refuses)
        assert control.other_daemon_runs()


class TestTheLine:
    def test_the_help_names_each_action(self, capsys) -> None:
        with pytest.raises(SystemExit):
            run(["daemon", "--help"])
        said = capsys.readouterr().out
        for action in program.ACTIONS:
            assert f"\n{action} " in said

    def test_the_list_of_commands_gives_no_action_to_ish_daemon(self, capsys) -> None:
        """The program ``ish-daemon`` runs the daemon, and takes no action."""
        with pytest.raises(SystemExit):
            run(["--help"])
        said = capsys.readouterr().out
        assert "  daemon ACTION " in said
        assert "ish-daemon" not in said.partition("  daemon ACTION ")[2]

    def test_another_word_is_an_error(self) -> None:
        with pytest.raises(SystemExit) as left:
            run(["daemon", "/src"])
        assert left.value.code == 2

    def test_with_no_word_the_daemon_runs_here(self, monkeypatch) -> None:
        from ish.interfaces import daemon

        seen: list[tuple[list[str], str]] = []
        monkeypatch.setattr(
            daemon, "main", lambda argv, prog: seen.append((argv, prog)) or 0
        )
        assert run(["daemon", "-vv"]) == 0
        assert run(["daemon", "--detached"]) == 0
        assert seen == [(["-v", "-v"], "ish daemon"), (["--detached"], "ish daemon")]

    def test_a_detached_action_is_an_error(self, capsys) -> None:
        with pytest.raises(SystemExit) as left:
            run(["daemon", "stop", "--detached"])
        assert left.value.code == 2
        assert "it takes no ACTION" in capsys.readouterr().err

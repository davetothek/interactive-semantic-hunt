"""Test the command line of ish-daemon, its start, and its end."""

import builtins
import errno
import io
import logging
import os
import runpy
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
from functools import partial
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.channel import _daemon_lock
from ish.application.keeping import LIST_SECONDS, Keeping
from ish.application.ports.channel import DaemonRecord, Doorway, StartedBy, Unreachable
from ish.application.ports.daemon import Absence, NoDaemon, StopReason
from ish.application.ports.indexer import Owner, Plan, StepCallback
from ish.interfaces import daemon, heartbeat, log_file, signals
from ish.interfaces.daemon._files import running_beside
from ish.paths import state_dir
from ish.settings import user_config_path
from tests.kept_paths import at_once
from tests.unit.application.test_keeping import FakeIndexer
from tests.unit.interfaces.daemon.talking import RECORD, SOON, Program


def fail_in_each_way(text: str) -> None:
    """Let ish, a library, and a thread each report an error with *text*."""
    try:
        raise KeyError(text) from ValueError(text)
    except KeyError as exc:
        logging.getLogger("ish.test").exception("It failed: %s", exc)
        logging.getLogger("library").exception(f"It failed: {exc}")  # noqa: G004
    thread = threading.Thread(target=int, args=[text])
    thread.start()
    thread.join()


def interrupted(*_given) -> None:
    raise KeyboardInterrupt


class Indexer(FakeIndexer):
    """Plan each path as itself, and end the daemon after the last of *paths*."""

    def __init__(self, *paths: Path) -> None:
        super().__init__()
        self.plans = {
            path: Plan(path, (Owner(path, None, 30.0),), interval=30.0)
            for path in paths
        }
        self.refreshes[paths[-1]] = self.last
        self.seen: list[heartbeat.Status] = []
        self.stopped: list[bool] = []

    def last(self, _on_step: StepCallback) -> None:
        # The thread of the status files wrote one for each path by now, or
        # it does so soon.
        deadline = time.monotonic() + 30
        while len(self.seen) < len(self.plans) and time.monotonic() < deadline:
            self.seen = list(heartbeat.statuses())
        raise KeyboardInterrupt

    def stop(self) -> None:
        self.stopped.append(bool(heartbeat.statuses()))


@pytest.fixture(autouse=True)
def log_again():
    """Put the handlers and the level of the log back."""
    logger = logging.getLogger("ish")
    before = logger.handlers[:], logger.level, logger.propagate
    yield
    logger.handlers[:], logger.level, logger.propagate = before


@pytest.fixture()
def serve(monkeypatch) -> Callable[..., Indexer]:
    """Let the daemon keep the given paths, over a fake indexer.

    The work runs on the thread of the daemon, so an interrupt in it ends it.
    """
    monkeypatch.setattr(daemon, "Keeping", partial(Keeping, start=at_once))

    def keep(*paths: Path) -> Indexer:
        made = Indexer(*paths)
        monkeypatch.setenv("ISH_WATCH_TREES", ",".join(map(str, paths)))
        monkeypatch.setattr(bootstrap, "build_indexer", lambda *_given, **_named: made)
        return made

    return keep


class TestTheRun:
    def test_it_keeps_each_path_and_leaves_no_file(self, serve, tmp_path: Path) -> None:
        one, two = tmp_path / "one", tmp_path / "two"
        indexer = serve(one, two)
        assert daemon.main([]) == 0
        assert indexer.visited == [one, two]
        assert {status.tree for status in indexer.seen} == {one, two}
        # One stop for each of the two children.
        assert indexer.stopped == [True, True]
        assert heartbeat.statuses() == []

    def test_a_second_interrupt_also_takes_the_files_away(
        self, serve, tmp_path: Path, monkeypatch
    ) -> None:
        """It can end the wait for the children."""
        indexer = serve(tmp_path)
        monkeypatch.setattr(indexer, "stop", interrupted)
        assert daemon.main([]) == 0
        assert heartbeat.statuses() == []

    def test_verbose_logs_more(self, serve, tmp_path: Path, capsys) -> None:
        serve(tmp_path)
        assert daemon.main(["-v"]) == 0
        assert "Keeping 1 paths current" in capsys.readouterr().err

    def test_the_module_runs_it(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(sys, "argv", ["ish-daemon"])
        monkeypatch.setattr(Keeping, "run", interrupted)
        with pytest.raises(SystemExit) as left:
            runpy.run_module("ish.interfaces.daemon", run_name="__main__")
        assert left.value.code == 0
        assert "watch_trees names no path" in capsys.readouterr().err


class TestTheEndBySignal:
    def test_a_termination_leaves_like_an_interrupt(self, monkeypatch) -> None:
        # The handler ignores each later SIGTERM. Keep the test process
        # as it was.
        monkeypatch.setattr(signals.signal, "signal", lambda *_args: None)
        with pytest.raises(KeyboardInterrupt):
            signals.exit_on_signal(15, None)

    def test_the_handler_is_installed_on_the_main_thread_only(
        self, serve, tmp_path: Path, monkeypatch
    ) -> None:
        installed: list[object] = []
        monkeypatch.setattr(
            signals.signal, "signal", lambda signum, handler: installed.append(handler)
        )
        serve(tmp_path)
        assert daemon.main([]) == 0
        assert installed == [signals.exit_on_signal]
        installed.clear()
        serve(tmp_path)
        thread = threading.Thread(target=lambda: daemon.main([]))
        thread.start()
        thread.join(30)
        assert installed == []


class TestWhatItKeeps:
    def test_a_file_of_the_directory_it_starts_in_names_nothing(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """A service with no tree kept the home directory, every file of the user."""
        (tmp_path / "ish.toml").write_text("limit = [")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(Keeping, "run", interrupted)
        assert daemon.main([]) == 0
        said = capsys.readouterr().err
        assert "watch_trees names no path. Add one: ish watch PATH" in said

    def test_a_config_nobody_can_read_is_one_line(self, capsys) -> None:
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text("limit = [")
        assert daemon.main([]) == 1
        said = capsys.readouterr().err
        assert said.startswith("ish-daemon: ") and said.count("\n") == 1

    def test_a_file_with_the_old_option_says_what_to_write(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """The trees of such a file get no refresh, so a person must hear of it."""
        monkeypatch.setattr(Keeping, "run", interrupted)
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text(f"serve_trees = ['{tmp_path}']\n")
        assert daemon.main([]) == 0
        said = capsys.readouterr().err
        assert "Ignore unknown option 'serve_trees' in" in said
        assert "Add one: ish watch PATH" in said

    def test_it_takes_a_change_of_the_file_with_no_restart(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """A file with a mistake, and a list that is empty, end nothing."""
        one, two = tmp_path / "one", tmp_path / "two"
        one.mkdir()
        two.mkdir()
        indexer = FakeIndexer()
        indexer.plans = {
            path: Plan(path, (Owner(path, None, 1000.0),), interval=1000.0)
            for path in (one, two)
        }
        watch_list = bootstrap.build_watch_list()
        watch_list.add(one)
        good = user_config_path().read_text()
        now = [0.0]
        seen: list[set[Path]] = []

        def change() -> None:
            seen.append(set(made[0].plans()))
            now[0] += LIST_SECONDS
            step = len(seen)
            if step == 1:
                watch_list.add(two)
            elif step == 2:
                user_config_path().write_text("watch_trees = [")
            elif step == 3:
                user_config_path().write_text(good)
            elif step == 4:
                watch_list.remove(one)
            elif step == 5:
                watch_list.add(two)
            else:
                raise KeyboardInterrupt

        made: list[Keeping] = []

        def keeping(*given, **named) -> Keeping:
            made.append(Keeping(*given, **named, clock=lambda: now[0]))
            # The loop waits only when nothing is due.
            monkeypatch.setattr(made[0]._wake, "wait", lambda _seconds: change())
            return made[0]

        monkeypatch.setattr(daemon, "Keeping", keeping)
        monkeypatch.setattr(
            bootstrap, "build_indexer", lambda *_given, **_named: indexer
        )
        assert daemon.main([]) == 0
        assert seen == [{one}, {one, two}, {one, two}, {one}, set(), {two}]

    @pytest.mark.parametrize("line", [["--once"], ["--service"], ["/p/tree"]])
    def test_an_argument_of_ish_serve_is_an_error(self, line, capsys) -> None:
        with pytest.raises(SystemExit) as left:
            daemon.main(line)
        assert left.value.code == 2
        assert "unrecognized arguments" in capsys.readouterr().err


class TestAnotherDaemon:
    @pytest.mark.parametrize("dead", [False, True])
    def test_a_second_one_steps_aside_for_a_live_one(
        self, serve, tmp_path: Path, monkeypatch, capsys, dead: bool
    ) -> None:
        monkeypatch.setattr(heartbeat, "alive", lambda pid: not dead)
        indexer = serve(tmp_path)
        other = tmp_path / "other"
        pid = os.getpid() + 1
        status = heartbeat.Status(tree=other, pid=pid, updated=time.time())
        heartbeat.write(heartbeat.status_for(other), status)
        assert daemon.main([]) == 0
        said = capsys.readouterr().err
        assert (f"The process {pid} keeps {other} current" in said) is not dead
        assert indexer.stopped == ([True, True] if dead else [])

    @pytest.mark.parametrize(
        ("windows", "held", "others", "starts"),
        [
            pytest.param(True, False, 0, True, id="ended"),
            pytest.param(True, True, 0, False, id="runs"),
            pytest.param(True, False, 1, False, id="another-program"),
            # A person can delete the lock file of a daemon that runs there.
            pytest.param(False, False, 0, False, id="posix"),
        ],
    )
    def test_a_daemon_that_somebody_ended_on_windows_holds_up_no_start(
        self,
        serve,
        tmp_path: Path,
        monkeypatch,
        capsys,
        windows: bool,
        held: bool,
        others: int,
        starts: bool,
    ) -> None:
        """Its status stays, and nobody can ask there whether a process runs."""
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        monkeypatch.setattr(daemon, "on_windows", lambda: windows)
        monkeypatch.setattr(daemon, "LOCK_SECONDS", 0.0)
        indexer = serve(tmp_path)
        pid = os.getpid() + 1
        first = bootstrap.build_daemon_lock()
        assert first.take()
        bootstrap.write_daemon(replace(RECORD, pid=pid))
        for number in range(1 + others):
            tree = tmp_path / str(number)
            status = heartbeat.Status(tree=tree, pid=pid + number, updated=time.time())
            heartbeat.write(heartbeat.status_for(tree), status)
        if not held:
            first.free()
        assert daemon.main([]) == 0
        assert indexer.visited == [tmp_path] * starts
        said = f"The process {pid + others} keeps"
        assert (said in capsys.readouterr().err) is not starts
        assert first.taken() is held
        # The record names the new daemon now, so only this keeps the next start free.
        gone = heartbeat.status_for(tmp_path / "0")
        assert gone.exists() is not (windows and not held)
        first.free()

    def test_a_status_that_another_program_reads_stops_no_start(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """Windows deletes no file that is open."""

        def refuses(path: Path) -> None:
            raise PermissionError(path)

        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        monkeypatch.setattr(heartbeat, "remove", refuses)
        pid = os.getpid() + 1
        status = heartbeat.Status(tree=tmp_path, pid=pid, updated=time.time())
        heartbeat.write(heartbeat.status_for(tmp_path), status)
        assert running_beside(tmp_path, lambda _pid: True) is None

    def test_a_record_that_nobody_can_read_ends_no_daemon(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        def fails() -> None:
            raise Unreachable("denied", tmp_path)

        monkeypatch.setattr(daemon, "on_windows", lambda: True)
        monkeypatch.setattr(bootstrap, "read_daemon", fails)
        assert daemon._ended(lambda seconds: True, 1) is False

    def test_the_second_of_two_that_start_at_once_ends(
        self, serve, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """Neither has a status file yet, so both stayed."""
        monkeypatch.setattr(daemon, "LOCK_SECONDS", 0.0)
        indexer = serve(tmp_path)
        first = bootstrap.build_daemon_lock()
        assert first.take()
        assert daemon.main([]) == 0
        assert "Another ish daemon runs" in capsys.readouterr().err
        assert indexer.asked == []
        first.free()
        assert daemon.main([]) == 0
        assert indexer.visited == [tmp_path]
        # The end of a daemon lets the next one start.
        assert not first.taken()

    def test_it_waits_for_a_daemon_that_ends_now(self, tmp_path: Path) -> None:
        """At a restart, the old one can hold the lock for a moment more."""
        waits: list[float] = []

        def take(seconds: float) -> bool:
            waits.append(seconds)
            return seconds > 0

        assert daemon._refused(tmp_path, take) is None
        assert waits == [daemon.LOCK_SECONDS]

    def test_it_starts_where_the_disk_has_no_locks(
        self, serve, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        def no_locks(descriptor: int) -> bool:
            raise OSError(errno.ENOLCK, "no locks")

        monkeypatch.setattr(_daemon_lock, "take", no_locks)
        indexer = serve(tmp_path)
        assert daemon.main([]) == 0
        assert indexer.visited == [tmp_path]
        assert "Start no second ish daemon." in capsys.readouterr().err


class TestThePrograms:
    """A program finds the daemon in ``daemon.json``, and calls it."""

    @pytest.fixture()
    def beside(
        self, short_runtime_dir, tmp_path: Path, monkeypatch
    ) -> Callable[..., Future]:
        """Run a function on a thread, once the daemon wrote its record."""
        indexer = FakeIndexer()
        indexer.plans[tmp_path] = Plan(tmp_path, (Owner(tmp_path, None, 30.0),))
        monkeypatch.setattr(
            bootstrap, "build_indexer", lambda *_given, **_named: indexer
        )
        monkeypatch.setenv("ISH_WATCH_TREES", str(tmp_path))
        written = threading.Event()
        write = bootstrap.write_daemon

        def wrote(record: DaemonRecord) -> None:
            write(record)
            written.set()

        monkeypatch.setattr(bootstrap, "write_daemon", wrote)

        def start(work: Callable[[], object]) -> Future:
            done: Future = Future()

            def run() -> None:
                assert written.wait(SOON)
                try:
                    done.set_result(work())
                except BaseException as exc:
                    done.set_exception(exc)
                    raise

            threading.Thread(target=run, daemon=True).start()
            return done

        return start

    def program(self) -> Program:
        record = bootstrap.read_daemon()
        assert record is not None
        made = Program(bootstrap.build_channel(record.address))
        made.hello = made.ask("initialize", {})["result"]
        return made

    @pytest.mark.parametrize("by", ["person", "service", "host"])
    def test_a_stop_ends_it_and_leaves_no_file(self, beside, by: StartedBy) -> None:
        def talk() -> list[dict]:
            program = self.program()
            status = program.call("status")["daemon"]
            assert program.call("stop", reason="replaced") == {}
            return [program.hello["_meta"], status, *program.rest()]

        done = beside(talk)
        if by == "host":
            assert daemon.main(["--detached"]) == 0
        else:
            assert daemon.main([], started_by=by) == 0
        hello, status, last = done.result(SOON)
        assert (hello["pid"], hello["started_by"]) == (os.getpid(), by)
        assert status["started_by"] == by
        log = str(state_dir() / "daemon.log") if by == "host" else None
        assert status["log"] == log
        assert last["params"] == {"reason": "replaced"}
        assert bootstrap.read_daemon() is None
        assert not bootstrap.daemon_socket().exists()
        assert not (bootstrap.data_dir() / "daemon.json").exists()

    def test_an_interrupt_says_that_it_ends(self, beside, monkeypatch) -> None:
        connected = threading.Event()

        def talk() -> list[dict]:
            program = self.program()
            connected.set()
            return program.rest()

        def turn(_keeping: Keeping) -> bool:
            assert connected.wait(SOON)
            raise KeyboardInterrupt

        monkeypatch.setattr(Keeping, "turn", turn)
        done = beside(talk)
        assert daemon.main([]) == 0
        (last,) = done.result(SOON)
        assert last["params"] == {"reason": "asked"}

    @pytest.mark.parametrize("by", ["person", "host"])
    def test_no_secret_leaves_it(
        self, beside, tmp_path: Path, monkeypatch, capfd, by: StartedBy
    ) -> None:
        """Each byte on the socket, in the record, in both log files, and on stderr."""
        monkeypatch.setattr(log_file, "MAX_BYTES", 600)
        secret = "hunter2"
        url = f"https://user:{secret}@host.example/x"
        monkeypatch.setenv("ISH_MCP_TOKEN", secret)
        monkeypatch.setenv("SOME_PASSWORD", secret)
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text(f'sources = ["lib = {url}"]\n')
        plans, rounds = tmp_path / "plans", tmp_path / "rounds"
        indexer = bootstrap.build_indexer()
        assert isinstance(indexer, FakeIndexer)
        indexer.plans |= {
            plans: ValueError(url),
            rounds: Plan(rounds, (Owner(rounds, None, 30.0),), interval=30.0),
        }

        def fails(_on_step: StepCallback) -> None:
            raise OSError(5, "Input/output error", url)

        indexer.refreshes[rounds] = fails
        states = Keeping.states

        def broken(keeping: Keeping, trees=None) -> list:
            if trees is None:
                raise ValueError(url)
            return states(keeping, trees)

        monkeypatch.setattr(Keeping, "states", broken)
        kept: list[str] = []

        def talk() -> None:
            program = self.program()
            receive = program.channel.receive

            def note(seconds: float | None) -> str | None:
                line = receive(seconds)
                kept.append(line or "")
                return line

            monkeypatch.setattr(program.channel, "receive", note)
            kept.append((bootstrap.data_dir() / "daemon.json").read_text())
            named = [str(plans), str(rounds)]
            program.call("watch", trees=named)
            (one, two) = program.call("index", trees=named)["trees"]
            assert one["problem"] and two["problem"]
            if by == "host":
                fail_in_each_way(url)
            for name, given in [("status", {}), ("stop", {"reason": secret})]:
                asked = {"name": name, "arguments": given}
                result = program.ask("tools/call", asked)["result"]
                assert result["isError"] and result["content"][0]["text"]
            program.channel.send(f'{{"id": 1, "{secret}": ' + "1" * 5000 + "}")
            # A reader that cannot read the message knows no number to answer.
            assert "error" in program.reply(None)
            program.call("stop")
            program.rest()

        done = beside(talk)
        assert daemon.main(["-vv", *["--detached"] * (by == "host")]) == 0
        done.result(SOON)
        said = capfd.readouterr()
        assert len(kept) > 8
        assert secret not in "".join(kept) + said.out + said.err
        if by == "host":
            assert said.err == ""
            files = [state_dir() / name for name in ("daemon.log", "daemon.log.1")]
            logs = "".join(file.read_text() for file in files)
            assert secret not in logs
        else:
            assert "Tool status failed: ValueError" in said.err

    def test_a_crash_gives_no_text_and_no_reason(
        self, beside, monkeypatch, capfd
    ) -> None:
        connected = threading.Event()

        def talk() -> list[dict]:
            program = self.program()
            connected.set()
            return program.rest()

        def turn(_keeping: Keeping) -> bool:
            assert connected.wait(SOON)
            raise ValueError("hunter2")

        monkeypatch.setattr(Keeping, "turn", turn)
        done = beside(talk)
        assert daemon.main([]) == 1
        assert done.result(SOON) == []
        said = capfd.readouterr().err
        assert "The ish daemon ends: ValueError" in said
        assert "hunter2" not in said


def written(text: str) -> None:
    user_config_path().parent.mkdir(parents=True, exist_ok=True)
    user_config_path().write_text(text)


class TestTheEndByItself:
    """The daemon ends with no call and no signal, and the exit code says enough."""

    @pytest.fixture()
    def later(self, monkeypatch) -> Callable[..., None]:
        """Run *then* and move the clock each time that the loop would wait."""

        def begin(seconds: float, then: Callable[[], None] = lambda: None) -> None:
            now = [0.0]

            def keeping(*given, **named) -> Keeping:
                made = Keeping(*given, **named, start=at_once, clock=lambda: now[0])

                def wait(_seconds: float) -> None:
                    # No end within a day of steps is an end that never comes.
                    assert now[0] < 86_400
                    now[0] += seconds
                    then()

                monkeypatch.setattr(made._wake, "wait", wait)
                return made

            monkeypatch.setattr(daemon, "Keeping", keeping)

        return begin

    def test_each_reason_has_an_end(self) -> None:
        assert set(daemon.ENDS) == set(StopReason)
        # A service manager starts the daemon again after any code but 0.
        again = {reason for reason, end in daemon.ENDS.items() if end.code}
        assert again == {StopReason.UPDATE, StopReason.MOVED, StopReason.FAILED}

    def test_an_empty_list_ends_it_after_an_hour(self, later, capsys) -> None:
        later(600.0)
        assert daemon.main([]) == 0
        # A long path of the temporary directory gives no socket, and one more line.
        first, *_, last = capsys.readouterr().err.splitlines()
        assert "watch_trees names no path. Add one: ish watch PATH" in first
        assert "ends 60 minutes after its last use" in first
        assert last.endswith(
            "The ish daemon ends. watch_trees names no path, and no program used "
            "the daemon for 60 minutes."
        )

    def test_another_version_on_the_disk_ends_it(
        self, serve, later, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        serve(tmp_path).refreshes.clear()
        disk = ["1.0"]
        monkeypatch.setattr(daemon, "version", lambda: "1.0")
        monkeypatch.setattr(daemon, "replaced", lambda loaded: loaded != disk[0])
        later(1.0, lambda: disk.__setitem__(0, "1.1"))
        assert daemon.main([]) == daemon.START_AGAIN == 75
        assert (
            "The ish daemon ends. The disk holds another version of ish, "
            in capsys.readouterr().err
        )
        assert heartbeat.statuses() == []

    def test_another_directory_of_the_indexes_ends_it(
        self, serve, later, tmp_path: Path, capsys
    ) -> None:
        serve(tmp_path).refreshes.clear()
        written(f'cache_dir = "{(tmp_path / "one").as_posix()}"\n')
        texts = [
            "cache_dir = [",
            # Python raises a ValueError for an integer of so many digits.
            "limit = " + "1" * 5000,
            f'cache_dir = "{(tmp_path / "two").as_posix()}"\n',
        ]
        later(LIST_SECONDS, lambda: written(texts.pop(0)))
        assert daemon.main([]) == daemon.START_AGAIN
        # Neither file with a mistake ended anything.
        assert texts == []
        said = capsys.readouterr().err
        assert "so the paths stay as they were: Cannot parse" in said
        assert "The config names another directory for the indexes." in said

    def test_a_look_at_the_install_that_fails_ends_nothing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The metadata can go between the two looks at it."""

        def gone(_loaded: str) -> bool:
            raise PackageNotFoundError

        monkeypatch.setattr(daemon, "replaced", gone)
        assert daemon._changed("1.0", tmp_path) is None

    def test_a_directory_of_the_environment_stays(
        self, later, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("ISH_CACHE_DIR", str(tmp_path / "mine"))
        later(LIST_SECONDS, lambda: written('cache_dir = "/p/other"\n'))
        assert daemon.main([]) == 0
        assert "for 60 minutes" in capsys.readouterr().err

    @pytest.mark.parametrize("line", [[], ["--detached"]])
    def test_failures_alone_end_the_daemon_of_a_host(
        self, serve, later, tmp_path: Path, line: list[str]
    ) -> None:
        def fails(_on_step: StepCallback) -> None:
            raise OSError(5, "Input/output error")

        steps = [0]

        def step() -> None:
            steps[0] += 1
            if steps[0] == 100:
                raise KeyboardInterrupt

        serve(tmp_path).refreshes[tmp_path] = fails
        later(60.0, step)
        assert daemon.main(line) == (1 if line else 0)
        assert steps[0] == (10 if line else 100)


class TestTheLogOfADaemonOfAHost:
    """Nobody holds the standard error of such a daemon."""

    @pytest.fixture()
    def path(self) -> Path:
        return state_dir() / "daemon.log"

    def test_it_writes_to_a_file_and_not_to_stderr(
        self, serve, tmp_path: Path, path: Path, capfd
    ) -> None:
        serve(tmp_path)
        assert daemon.main(["-v", "--detached"]) == 0
        assert "Keeping 1 paths current" in path.read_text()
        assert capfd.readouterr().err == ""
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
            assert path.parent.stat().st_mode & 0o777 == 0o700

    def test_an_error_of_the_start_is_in_the_file(
        self, serve, tmp_path: Path, path: Path, monkeypatch, capfd
    ) -> None:
        def fails(*_given) -> None:
            raise RuntimeError("hunter2")

        serve(tmp_path)
        monkeypatch.setattr(daemon, "StatusFiles", fails)
        assert daemon.main(["--detached"]) == 1
        said = path.read_text()
        assert "The ish daemon ends: RuntimeError at test_main.py:" in said
        assert "hunter2" not in said and capfd.readouterr().err == ""
        # The end lets the next daemon write the file.
        assert not bootstrap.daemon_log()[1].taken()

    def test_its_children_hide_the_text_of_an_error(
        self, serve, tmp_path: Path, monkeypatch
    ) -> None:
        indexer, given = serve(tmp_path), []

        def build(*_given, for_a_file: bool) -> Indexer:
            given.append(for_a_file)
            return indexer

        monkeypatch.setattr(bootstrap, "build_indexer", build)
        for line in (["--detached"], []):
            assert daemon.main(line) == 0
        assert given == [True, True, False, False]

    def test_another_writer_of_the_file_leaves_it_no_log(
        self, serve, tmp_path: Path, path: Path, capsys
    ) -> None:
        """Two data directories share one state directory."""
        serve(tmp_path)
        _path, lock = bootstrap.daemon_log()
        assert lock.take()
        assert daemon.main(["-v", "--detached"]) == 0
        lock.free()
        assert not path.exists()
        said = capsys.readouterr().err
        assert "This ish daemon keeps no log: another daemon writes it" in said
        assert "Keeping" not in said

    @pytest.mark.skipif(os.name != "posix", reason="Windows needs a right for a link")
    def test_a_link_gives_it_no_log(
        self, serve, tmp_path: Path, path: Path, capsys
    ) -> None:
        indexer = serve(tmp_path)
        path.parent.mkdir(parents=True)
        path.symlink_to(tmp_path / "other")
        assert daemon.main(["--detached"]) == 0
        assert "This ish daemon keeps no log: OSError" in capsys.readouterr().err
        path.unlink()
        path.parent.rename(tmp_path / "state")
        path.parent.symlink_to(tmp_path / "state")
        assert daemon.main(["--detached"]) == 0
        said = capsys.readouterr().err
        assert f"This ish daemon keeps no log: directory: {path.parent}" in said
        assert indexer.visited == [tmp_path, tmp_path]
        assert not (tmp_path / "other").exists()


posix = pytest.mark.skipif(
    os.name != "posix", reason="Windows has a pipe, with no file and no long path"
)


class TestNoDoorway:
    @posix
    def test_it_keeps_its_trees_and_says_so_once(
        self, serve, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / ("long" * 40)))
        indexer = serve(tmp_path)
        assert daemon.main([]) == 0
        assert indexer.visited == [tmp_path]
        assert capsys.readouterr().err.count("No program can call this") == 1
        assert bootstrap.read_daemon() is None

    @posix
    def test_a_program_finds_the_daemon_and_learns_why(
        self, serve, tmp_path: Path, monkeypatch, build_daemon
    ) -> None:
        """The socket does not open, so ``ish daemon stop`` needs the process ID."""
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / ("long" * 40)))
        seen: list[NoDaemon] = []
        write = bootstrap.write_daemon

        def look(record: DaemonRecord) -> None:
            write(record)
            try:
                build_daemon().status()
            except NoDaemon as exc:
                seen.append(exc)

        monkeypatch.setattr(bootstrap, "write_daemon", look)
        serve(tmp_path)
        assert daemon.main([]) == 0
        (absent,) = seen
        assert absent.kind is Absence.UNREACHABLE
        assert absent.fields["pid"] == str(os.getpid())
        assert absent.fields["obstacle"] == "long"

    def test_the_record_holds_the_reason_that_a_program_does_not_meet(
        self, serve, short_runtime_dir: Path, monkeypatch
    ) -> None:
        """The path fits, and the longer name that the daemon binds first does not.

        A program that connects learns only that nobody listens there.
        """
        seen: list[DaemonRecord] = []
        write = bootstrap.write_daemon

        def keep(record: DaemonRecord) -> None:
            write(record)
            seen.extend(filter(None, [bootstrap.read_daemon()]))

        def refuses(lock: object) -> Doorway:
            raise Unreachable("long", bootstrap.daemon_socket())

        monkeypatch.setattr(bootstrap, "write_daemon", keep)
        monkeypatch.setattr(bootstrap, "build_doorway", refuses)
        serve(short_runtime_dir)
        assert daemon.main([]) == 0
        (record,) = seen
        assert record.obstacle == "long"
        assert record.obstacle_path == record.address == str(bootstrap.daemon_socket())

    def test_a_daemon_that_lost_its_lock_writes_no_record(self, tmp_path: Path) -> None:
        """The record can be that of the daemon that has the lock now."""

        def closed() -> Doorway:
            raise Unreachable("shared", tmp_path)

        bootstrap.data_dir().mkdir(parents=True, exist_ok=True)
        with pytest.raises(Unreachable):
            daemon._enter(closed, lambda: True, RECORD)
        found = bootstrap.read_daemon()
        with pytest.raises(Unreachable):
            daemon._enter(closed, lambda: False, replace(RECORD, pid=43))
        said = replace(RECORD, obstacle="shared", obstacle_path=str(tmp_path))
        assert found == bootstrap.read_daemon() == said

    @posix
    def test_a_record_that_nobody_can_write_closes_the_doorway(
        self, serve, tmp_path: Path, short_runtime_dir, monkeypatch, capsys
    ) -> None:
        def full(record: DaemonRecord) -> None:
            assert bootstrap.daemon_socket().exists()
            raise Unreachable("full", record.index)

        monkeypatch.setattr(bootstrap, "write_daemon", full)
        indexer = serve(tmp_path)
        assert daemon.main([]) == 0
        assert indexer.visited == [tmp_path]
        assert "No program can call this ish daemon (full: " in capsys.readouterr().err
        assert not bootstrap.daemon_socket().exists()


FILE_CALLS = [
    *((os, name) for name in ("stat", "lstat", "scandir", "listdir", "readlink")),
    *((os, name) for name in ("open", "access", "mkdir", "unlink", "chdir")),
    (io, "open"),
    (builtins, "open"),
    (os.path, "realpath"),
    (os.path, "exists"),
    (os.path, "isdir"),
    (os.path, "isfile"),
]


class TestNoFileOfATree:
    """A network disk that does not answer stopped the program that keeps it."""

    def test_the_daemon_asks_the_disk_nothing_about_a_path(
        self, serve, tmp_path: Path, monkeypatch
    ) -> None:
        tree = tmp_path / "a-tree-on-a-dead-disk"
        asked: list[tuple[str, str]] = []

        def guard(module, name: str) -> None:
            real = getattr(module, name)

            def call(path=".", *given, **named):
                # The name of a status file starts with the name of the tree.
                if str(tree) in str(path):
                    asked.append((name, str(path)))
                    raise OSError("the disk does not answer")
                return real(path, *given, **named)

            monkeypatch.setattr(module, name, call)

        indexer = serve(tree, tree / "inner")
        indexer.refreshes[tree] = indexer.last
        indexer.plans.pop(tree / "inner")
        for module, name in FILE_CALLS:
            guard(module, name)
        with pytest.raises(OSError, match="does not answer"):
            tree.is_dir()
        asked.clear()
        code = daemon.main([])
        monkeypatch.undo()
        assert (code, asked) == (0, [])
        assert [status.tree for status in indexer.seen] == [tree]


def test_it_loads_no_numpy_and_no_library_of_a_parser() -> None:
    """The child does the work, so the daemon stays small for days."""
    code = (
        "import sys\n"
        "from ish.interfaces import daemon\n"
        "from ish import bootstrap\n"
        "bootstrap.build_indexer()\n"
        "print(*sorted(sys.modules))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    loaded = done.stdout.split()
    assert "ish.interfaces.daemon" in loaded
    apart = ("numpy", "tree_sitter", "yaml", "pypdfium2", "docling")
    assert not [name for name in loaded if name.startswith(apart)]

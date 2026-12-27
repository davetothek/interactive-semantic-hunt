"""Test ish update: ask PyPI now, and update with the tool that installed ish."""

import signal
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.daemon import mcp
from ish.adapters.daemon.mcp import McpDaemon
from ish.application.freshness import HELD
from ish.application.ports.channel import DaemonRecord, StartedBy, Unreachable
from ish.application.ports.daemon import Absence, NoDaemon, StopReason
from ish.application.ports.service_manager import ServiceError, ServiceState
from ish.application.starting import DaemonStarter
from ish.interfaces import installed
from ish.interfaces.cli import daemon as ending
from ish.interfaces.cli import run
from ish.interfaces.cli import update as program
from ish.interfaces.updates import PACKAGE
from ish.settings import user_config_path
from tests.local_daemon import LocalDaemon


@pytest.fixture(autouse=True)
def running(monkeypatch) -> None:
    monkeypatch.setattr(installed, "version", lambda: "0.17.0")
    monkeypatch.setattr(program, "version", lambda: "0.17.0")


class Service:
    """The service manager of the system, which runs nothing."""

    def __init__(self) -> None:
        self.installed = False
        self.silent = self.refuses = ""
        self.did: list[str] = []

    def state(self) -> ServiceState:
        if self.silent:
            raise ServiceError(self.silent)
        return ServiceState(self.installed, True, False)

    def restart(self) -> None:
        if self.refuses:
            raise ServiceError(self.refuses)
        self.did.append("service")


@pytest.fixture(autouse=True)
def service(monkeypatch) -> Service:
    """Keep each test off the service manager of the system."""
    made = Service()
    monkeypatch.setattr(bootstrap, "build_service_manager", lambda: made)
    return made


def pipx(tmp_path: Path) -> Path:
    (tmp_path / "pipx_metadata.json").write_text("{}")
    return tmp_path


class Recorder:
    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.ran: list[list[str]] = []

    def __call__(self, words, check, cwd):
        self.ran.append(words)
        return subprocess.CompletedProcess(words, self.code)


class TestUpdate:
    def test_it_asks_pypi_now_whatever_was_kept(self, tmp_path, capsys) -> None:
        from ish.interfaces import updates

        updates.latest(ask=lambda: "0.17.0")
        recorder = Recorder()
        code = program.main(
            [], ask=lambda: "0.18.0", prefix=pipx(tmp_path), run=recorder
        )
        assert code == 0
        assert recorder.ran == [["pipx", "upgrade", PACKAGE]]
        out = capsys.readouterr().out
        assert "ish 0.18.0 is out, and this is 0.17.0." in out
        assert f"Running: pipx upgrade {PACKAGE}" in out
        assert "Updated to 0.18.0." in out

    def test_check_installs_nothing(self, tmp_path, capsys) -> None:
        recorder = Recorder()
        code = program.main(
            ["--check"], ask=lambda: "0.18.0", prefix=pipx(tmp_path), run=recorder
        )
        assert (code, recorder.ran) == (0, [])
        assert capsys.readouterr().out.endswith("Run: ish update\n")

    def test_the_newest_says_so(self, tmp_path, capsys) -> None:
        assert program.main([], ask=lambda: "0.17.0", prefix=tmp_path) == 0
        assert capsys.readouterr().out == "ish 0.17.0 is the newest version.\n"

    def test_no_answer_from_pypi_fails(self, tmp_path, capsys) -> None:
        assert program.main([], ask=lambda: None, prefix=tmp_path) == 1
        assert "PyPI did not say" in capsys.readouterr().err

    def test_a_tool_it_cannot_name_runs_nothing(self, tmp_path, capsys) -> None:
        recorder = Recorder()
        code = program.main([], ask=lambda: "0.18.0", prefix=tmp_path, run=recorder)
        assert (code, recorder.ran) == (1, [])
        assert "pip install --upgrade" in capsys.readouterr().out

    def test_a_failed_update_names_the_command(self, tmp_path, capsys) -> None:
        code = program.main(
            [], ask=lambda: "0.18.0", prefix=pipx(tmp_path), run=Recorder(code=1)
        )
        assert code == 1
        assert f"Run it by hand: pipx upgrade {PACKAGE}" in capsys.readouterr().err

    def test_the_line_ish_update_runs_the_program(self, monkeypatch) -> None:
        given: list = []
        monkeypatch.setattr(program, "main", lambda words: given.append(words) or 0)
        assert run(["update", "--check"]) == 0
        assert given == [["--check"]]

    def test_the_defaults_read_this_environment_and_pypi(self, capsys) -> None:
        # The conftest leaves PyPI silent.
        assert program.main([]) == 1


class TestAPin:
    def test_a_pinned_tool_is_left_as_it_is(self, tmp_path, capsys) -> None:
        (tmp_path / "uv-receipt.toml").write_text(
            "[tool]\nrequirements = [{ name = "
            f'"{PACKAGE}", specifier = "==0.17.0" }}]\n'
        )
        recorder = Recorder()
        code = program.main([], ask=lambda: "0.18.0", prefix=tmp_path, run=recorder)
        assert (code, recorder.ran) == (0, [])
        assert "pinned to ==0.17.0, so ish update leaves it" in capsys.readouterr().out


def locked() -> bool:
    return bootstrap.build_daemon_lock().taken()


GOES_ON = "The update goes on with the ish daemon as it is."
ASKED = (
    "Asked for a start of the ish daemon. In a few seconds, run: ish daemon status\n"
)


class TestTheDaemon:
    """No daemon runs during the update, and one that ran before runs after it."""

    @pytest.fixture()
    def starts(self, monkeypatch) -> list[str]:
        """What the end of the update does: each start, with the lock free."""
        did: list[str] = []

        class Starter:
            fails: NoDaemon | None = None
            allowed = True

            def __init__(self, _settings) -> None:
                """Take the settings of the user."""

            def start(self) -> None:
                assert not locked()
                if self.fails is not None:
                    raise self.fails
                did.append("process")

        monkeypatch.setattr(bootstrap, "build_starter", Starter)
        return did

    @pytest.fixture()
    def daemon(self, monkeypatch) -> Iterator[Callable[..., LocalDaemon]]:
        """Let a daemon run: a record, and the lock until a ``stop`` call frees it."""
        for limit in ("STOP_SECONDS", "TERM_SECONDS", "KILL_SECONDS"):
            monkeypatch.setattr(ending, limit, 0.0)
        monkeypatch.setattr(program, "END_SECONDS", 0.0)
        monkeypatch.setattr(ending.processes, "daemon_has", lambda pid: False)
        lock = bootstrap.build_daemon_lock()

        def runs(by: StartedBy = "host") -> LocalDaemon:
            assert lock.take()
            record = DaemonRecord("a", 42, "0.17.0", "/venv", Path("/d"), 5.5, by)
            bootstrap.write_daemon(record)
            local = bootstrap.build_daemon()
            assert isinstance(local, LocalDaemon)
            local.runs()
            local.ends = lock.free
            return local

        yield runs
        lock.free()

    @pytest.fixture()
    def update(self, tmp_path: Path) -> Callable[..., int]:
        """Run the update. *tool* takes the place of the command of pipx."""

        def runs(tool: Callable[[], int]) -> int:
            def ran(words, check, cwd):
                return subprocess.CompletedProcess(words, tool())

            return program.main(
                [], ask=lambda: "0.18.0", prefix=pipx(tmp_path), run=ran
            )

        return runs

    def held(self) -> int:
        """Take the place of a tool that works, and see that no daemon can start."""
        assert locked()
        assert bootstrap.read_daemon() is None
        return 0

    def failed(self) -> int:
        return self.held() + 1

    def test_with_none_it_starts_none(self, update, starts, capsys) -> None:
        assert update(self.held) == 0
        assert (starts, locked()) == ([], False)
        said = capsys.readouterr()
        assert (said.err, "Asked for" in said.out) == ("", False)

    @pytest.mark.parametrize("ends", [0, 1])
    def test_one_that_ran_starts_again(
        self, update, daemon, starts, capsys, ends: int
    ) -> None:
        """An update that fails leaves a daemon too."""
        local = daemon()
        assert update([self.held, self.failed][ends]) == ends
        assert (local.stopped, starts) == ([StopReason.UPDATE], ["process"])
        assert ASKED in capsys.readouterr().out

    def test_an_interrupt_leaves_a_daemon_too(self, update, daemon, starts) -> None:
        def interrupted() -> int:
            raise KeyboardInterrupt

        daemon()
        with pytest.raises(KeyboardInterrupt):
            update(interrupted)
        assert starts == ["process"]

    def test_a_signal_waits_for_the_end_of_the_update(
        self, update, daemon, starts, monkeypatch
    ) -> None:
        """It can come while the tool runs, and before it, while the daemon ends."""

        names = ("SIGTERM", "SIGHUP")
        ends = [getattr(signal, name) for name in names if hasattr(signal, name)]
        ended: list[int] = []
        before = [
            signal.signal(signum, lambda signum, _frame: ended.append(signum))
            for signum in ends
        ]

        def terminated() -> None:
            for signum in ends:
                signal.raise_signal(signum)

        def ends_it(_reason: StopReason) -> None:
            terminated()
            local.ends()

        def tool() -> int:
            terminated()
            return self.held()

        local = daemon()
        monkeypatch.setattr(program, "end_daemon", ends_it)
        try:
            assert update(tool) == 0
        finally:
            for signum, handler in zip(ends, before, strict=True):
                signal.signal(signum, handler)
        assert (ended, starts) == ([], ["process"])

    def test_an_interrupt_while_the_daemon_ends_leaves_one_too(
        self, update, daemon, starts, monkeypatch
    ) -> None:
        local = daemon()

        def interrupted(_reason: StopReason) -> None:
            local.ends()
            raise KeyboardInterrupt

        monkeypatch.setattr(program, "end_daemon", interrupted)
        with pytest.raises(KeyboardInterrupt):
            update(self.held)
        assert starts == ["process"]

    @pytest.mark.parametrize("by", [None, "service", "host"])
    def test_an_installed_service_starts_again(
        self, update, daemon, service, starts, capsys, by: StartedBy | None
    ) -> None:
        """systemd can start it during the update, and it ends at the held lock."""
        service.installed = True
        if by is not None:
            daemon(by)
        assert update(self.held) == 0
        assert (service.did, starts) == (["service"], [])
        assert ASKED in capsys.readouterr().out

    @pytest.mark.parametrize("fault", ["silent", "refuses"])
    def test_a_manager_that_starts_nothing_leaves_it_to_ish(
        self, update, daemon, service, starts, fault: str
    ) -> None:
        """A cron job has no bus of the user."""
        service.installed = True
        setattr(service, fault, "systemctl failed: no bus")
        assert update(self.held) == 0
        assert starts == []
        daemon()
        assert update(self.held) == 0
        assert starts == ["process"]

    def test_a_start_that_fails_says_why(self, update, daemon, starts, capsys) -> None:
        bootstrap.build_starter.fails = NoDaemon(Absence.NEVER)  # type: ignore[attr-defined]
        daemon()
        assert update(self.held) == 0
        said = capsys.readouterr()
        assert 'ish update: No ish daemon runs, and the option daemon is "never"' in (
            said.err
        )
        assert "Asked for" not in said.out

    def test_a_daemon_that_does_not_end_stops_no_update(
        self, update, daemon, starts, capsys
    ) -> None:
        """It ends by itself when it finds the new version."""
        local = daemon()
        local.absent = NoDaemon(Absence.SILENT)
        ran: list[bool] = []
        assert update(lambda: ran.append(locked()) or 0) == 0
        assert (ran, starts) == ([True], [])
        said = capsys.readouterr().err
        assert said.startswith(f"ish update: {GOES_ON} An ish daemon still runs, and")

    def test_daemons_that_take_the_lock_in_turn_stop_no_update(
        self, update, daemon, starts, monkeypatch, capsys
    ) -> None:
        daemon()
        ended: list[StopReason] = []
        monkeypatch.setattr(program, "end_daemon", ended.append)
        assert update(lambda: 0) == 0
        assert ended == [StopReason.UPDATE] * program.TRIES
        # The text ends with a command, so nothing comes after it.
        assert capsys.readouterr().err == f"ish update: {GOES_ON} {HELD}\n"

    def test_a_second_daemon_that_was_faster_ends_too(
        self, update, daemon, starts, monkeypatch
    ) -> None:
        local = daemon()
        ended: list[StopReason] = []

        def ends(reason: StopReason) -> None:
            """Let another daemon take the lock just after the first end."""
            ended.append(reason)
            if len(ended) == 2:
                local.ends()

        monkeypatch.setattr(program, "end_daemon", ends)
        assert update(self.held) == 0
        assert (len(ended), starts) == (2, ["process"])

    def test_the_lock_of_another_update_counts_as_a_daemon(
        self, update, daemon, starts, monkeypatch
    ) -> None:
        """The daemon that the other one starts at its end can find the lock held."""
        local = daemon()
        (bootstrap.data_dir() / bootstrap.DAEMON_FILE).unlink()
        monkeypatch.setattr(program, "end_daemon", lambda _reason: local.ends())
        assert update(self.held) == 0
        assert starts == ["process"]

    def test_a_disk_with_no_locks_stops_no_update(
        self, update, starts, monkeypatch, capsys
    ) -> None:
        class Lock:
            def take(self, seconds: float = 0.0) -> bool:
                raise Unreachable("locks", Path("/data"))

            def free(self) -> None:
                """Do nothing."""

        monkeypatch.setattr(bootstrap, "build_daemon_lock", Lock)
        assert update(lambda: 0) == 0
        assert "is on a disk that has no file locks" in capsys.readouterr().err

    def test_a_config_with_a_mistake_leaves_the_daemon_alone(
        self, update, daemon, service, build_starter, monkeypatch, capsys
    ) -> None:
        """No next daemon can read it either."""
        monkeypatch.setattr(bootstrap, "build_starter", build_starter)
        service.installed = True
        local = daemon()
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text("daemon = [")
        assert update(lambda: 0) == 0
        assert (local.stopped, service.did) == ([], [])
        assert GOES_ON in capsys.readouterr().err

    @pytest.mark.parametrize("ends", [0, 1])
    @pytest.mark.parametrize("silent", ["", "systemctl failed: no bus"])
    def test_the_option_never_leaves_the_daemon_alone(
        self, update, daemon, service, starts, capsys, ends: int, silent: str
    ) -> None:
        """Nothing starts the next one, and no program starts one meanwhile."""
        bootstrap.build_starter.allowed = False  # type: ignore[attr-defined]
        service.silent = silent
        local = daemon()
        assert update(lambda: ends) == ends
        assert (local.stopped, starts, locked()) == ([], [], True)
        assert "daemon" not in capsys.readouterr().err

    def test_the_option_never_does_not_count_for_a_service(
        self, update, daemon, service, starts
    ) -> None:
        bootstrap.build_starter.allowed = False  # type: ignore[attr-defined]
        service.installed = True
        local = daemon("service")
        assert update(self.held) == 0
        assert (local.stopped, service.did) == ([StopReason.UPDATE], ["service"])

    def test_the_tool_changes_no_file_that_the_end_still_needs(
        self, update, daemon, starts, monkeypatch
    ) -> None:
        """Python can fail to import a module of an install that changed."""

        def tool() -> int:
            for name in ("build_service_manager", "build_starter"):
                monkeypatch.delattr(bootstrap, name)
            return 0

        daemon()
        assert update(tool) == 0
        assert starts == ["process"]

    def test_three_open_programs_start_none_meanwhile(
        self, update, daemon, starts, service, monkeypatch
    ) -> None:
        monkeypatch.setattr(mcp, "FIND_SECONDS", 0.0)
        began: list[str] = []

        class Detached:
            def start(self) -> None:
                began.append("detached")

        def ask() -> NoDaemon:
            lock = bootstrap.build_daemon_lock()
            starter = DaemonStarter(service, Detached(), lock.take)
            client = McpDaemon(
                bootstrap.read_daemon,
                bootstrap.build_channel,
                lock.taken,
                start=starter.start,
            )
            with pytest.raises(NoDaemon) as absent:
                client.status()
            # One that decided to start just before the update finds the lock held.
            starter.start()
            return absent.value

        def tool() -> int:
            assert {ask().kind for _program in range(3)} == {Absence.UNREACHABLE}
            return 0

        daemon()
        assert update(tool) == 0
        assert (began, starts) == ([], ["process"])

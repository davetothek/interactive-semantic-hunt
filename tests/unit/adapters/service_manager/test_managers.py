"""Test the service of the user on Linux, macOS, and Windows. Start nothing."""

import plistlib
import subprocess
import sys
from functools import partial
from pathlib import Path

import pytest

from ish.adapters.service_manager import SERVICE_MANAGERS, _manager
from ish.application.ports.service_manager import (
    ServiceError,
    ServiceManager,
    ServiceState,
)
from ish.application.ports.starter import CannotStart, Starter

COMMAND = ("/usr/bin/python", "-P", "-m", "ish.interfaces.daemon")

Manager = partial(_manager.Manager, COMMAND)
Systemd = partial(SERVICE_MANAGERS["linux"], COMMAND)
Launchd = partial(SERVICE_MANAGERS["darwin"], COMMAND)
TaskScheduler = partial(SERVICE_MANAGERS["win32"], COMMAND)


class System:
    """Record each command, and answer as the test says."""

    def __init__(self, answers: dict[str, tuple[int, str]] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[list[str]] = []

    def __call__(self, words, **_kwargs) -> subprocess.CompletedProcess:
        self.calls.append(words)
        key = " ".join(words)
        code, out = next((v for k, v in self.answers.items() if k in key), (0, ""))
        return subprocess.CompletedProcess(words, code, out, "said no")


@pytest.fixture()
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    return tmp_path


class TestCalls:
    def test_a_command_that_cannot_run_names_itself(self) -> None:
        def missing(words, **_kwargs):
            raise FileNotFoundError("no systemctl")

        with pytest.raises(ServiceError, match="Cannot run systemctl"):
            Systemd(missing).start()

    def test_a_command_that_fails_says_what_it_said(self) -> None:
        system = System({"start": (1, "")})
        with pytest.raises(ServiceError, match="said no"):
            Systemd(system).start()

    @pytest.mark.parametrize("code", [0, 1])
    def test_a_byte_that_does_not_decode_ends_no_step(self, code: int) -> None:
        """The bytes come from a real process, because subprocess decodes them."""
        script = (
            f"import os; os.write(1, b'\\xff'); os.write(2, b'\\xff'); exit({code})"
        )

        def answer(_words, **options) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, "-c", script], **options)

        manager = Launchd(answer)
        assert manager.state().running is False
        if code == 0:
            manager.start()
        else:
            with pytest.raises(ServiceError, match="failed: \N{REPLACEMENT CHARACTER}"):
                manager.start()

    def test_a_manager_of_no_system_does_nothing(self) -> None:
        base = Manager(System())
        for step in (base.uninstall, base.start, base.stop, base.state):
            with pytest.raises(NotImplementedError):
                step()
        with pytest.raises(NotImplementedError):
            base.install("")


class TestSystemd:
    def test_install_writes_the_unit_and_enables_it(self, home: Path) -> None:
        system = System()
        manager = Systemd(system, home)
        manager.install("/opt/mise/bin:/usr/bin")
        text = manager.unit.read_text()
        assert (
            manager.unit == home / "config" / "systemd" / "user" / "ish-daemon.service"
        )
        assert '"-P" "-m" "ish.interfaces.daemon"\n' in text
        assert 'Environment="PATH=/opt/mise/bin:/usr/bin"' in text
        assert "Restart=on-failure" in text
        assert system.calls[-1] == [
            "systemctl",
            "--user",
            "enable",
            "--now",
            "ish-daemon.service",
        ]

    def test_uninstall_disables_and_removes_the_unit(self, home: Path) -> None:
        manager = Systemd(System(), home)
        manager.install("")
        manager.uninstall()
        assert not manager.unit.exists()

    def test_the_state_comes_from_systemctl(self, home: Path) -> None:
        system = System({"is-enabled": (0, "enabled\n"), "is-active": (0, "active\n")})
        manager = Systemd(system, home)
        assert manager.state() == ServiceState(False, True, True)
        manager.install("")
        stopped = Systemd(System({"is-active": (3, "inactive\n")}), home)
        assert stopped.state() == ServiceState(True, False, False)

    def test_start_stop_and_restart(self, home: Path) -> None:
        system = System()
        manager = Systemd(system, home)
        manager.start()
        manager.stop()
        manager.restart()
        assert [c[2] for c in system.calls] == ["start", "stop", "restart"]

    def test_the_home_config_is_the_default(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        manager = Systemd(System(), tmp_path)
        assert manager.unit.is_relative_to(tmp_path / ".config")


class TestLaunchd:
    def test_install_writes_the_agent_and_bootstraps_it(self, home: Path) -> None:
        system = System()
        manager = Launchd(system, home)
        manager.install("/usr/bin")
        agent = plistlib.loads(manager.plist.read_bytes())
        assert agent["ProgramArguments"][1:] == [
            "-P",
            "-m",
            "ish.interfaces.daemon",
        ]
        assert agent["EnvironmentVariables"] == {"PATH": "/usr/bin"}
        assert system.calls[0][:2] == ["launchctl", "bootstrap"]

    def test_the_steps_and_the_state(self, home: Path) -> None:
        system = System({"print": (0, "state = running\n")})
        manager = Launchd(system, home)
        manager.start()
        manager.stop()
        manager.restart()
        assert manager.state() == ServiceState(False, True, True)
        manager.install("")
        manager.uninstall()
        assert not manager.plist.exists()
        assert [c[1] for c in system.calls[:3]] == ["kickstart", "kill", "kickstart"]


class TestTaskScheduler:
    def test_install_creates_a_task_at_logon_and_runs_it(self) -> None:
        system = System()
        TaskScheduler(system).install("ignored")
        create = system.calls[2]
        assert create[:4] == ["schtasks", "/Create", "/TN", "ish-daemon"]
        assert "ONLOGON" in create
        assert system.calls[3] == ["schtasks", "/Run", "/TN", "ish-daemon"]

    def test_the_steps_and_the_state(self) -> None:
        system = System({"/Query": (0, "Status: Running\n")})
        manager = TaskScheduler(system)
        manager.stop()
        manager.restart()
        manager.uninstall()
        assert manager.state() == ServiceState(True, True, True)
        assert TaskScheduler(System({"/Query": (1, "")})).state() == (
            ServiceState(False, False, False)
        )


class TestTheServiceOfAnEarlierRelease:
    """Both services started at login, and the old one ended with an error."""

    @pytest.mark.parametrize("step", ["install", "uninstall"])
    def test_systemd_removes_it_first(self, home: Path, step: str) -> None:
        system = System()
        manager = Systemd(system, home)
        old = manager.unit.with_name("ish-serve.service")
        old.parent.mkdir(parents=True)
        old.write_text("[Unit]\n")
        manager.install("") if step == "install" else manager.uninstall()
        assert not old.exists()
        assert manager.unit.exists() is (step == "install")
        assert system.calls[0][2:] == ["disable", "--now", "ish-serve.service"]

    @pytest.mark.parametrize("step", ["install", "uninstall"])
    def test_launchd_removes_it_first(self, home: Path, step: str) -> None:
        system = System()
        manager = Launchd(system, home)
        old = manager.plist.with_name("io.github.davetothek.ish.serve.plist")
        old.parent.mkdir(parents=True)
        old.write_text("")
        manager.install("") if step == "install" else manager.uninstall()
        assert not old.exists()
        assert manager.plist.name == "io.github.davetothek.ish.daemon.plist"
        assert manager.plist.exists() is (step == "install")
        assert system.calls[0][1] == "bootout"
        assert system.calls[0][2].endswith("/io.github.davetothek.ish.serve")

    @pytest.mark.parametrize("step", ["install", "uninstall"])
    def test_the_task_scheduler_removes_it_first(self, step: str) -> None:
        """No file says that the task is there, so a refusal ends nothing."""
        system = System({"ish-serve": (1, "")})
        manager = TaskScheduler(system)
        manager.install("") if step == "install" else manager.uninstall()
        assert system.calls[:2] == [
            ["schtasks", "/End", "/TN", "ish-serve"],
            ["schtasks", "/Delete", "/TN", "ish-serve", "/F"],
        ]


def _refuses(words, **_kwargs) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(words, 1, "", "no user bus")


def _hangs(words, **kwargs):
    raise subprocess.TimeoutExpired(words, kwargs["timeout"])


def _is_absent(words, **_kwargs):
    raise FileNotFoundError(words[0])


@pytest.mark.parametrize("platform", SERVICE_MANAGERS)
class TestThePort:
    """A program that knows only the ``Starter`` can start the service."""

    def test_each_manager_is_a_starter(self, platform: str) -> None:
        manager = SERVICE_MANAGERS[platform](COMMAND)
        assert isinstance(manager, ServiceManager)
        assert isinstance(manager, Starter)

    @pytest.mark.parametrize("run", [_refuses, _hangs, _is_absent])
    def test_a_manager_that_does_not_answer_cannot_start(
        self, platform: str, run
    ) -> None:
        starter: Starter = SERVICE_MANAGERS[platform](COMMAND, run)
        with pytest.raises(CannotStart):
            starter.start()

"""Test ish serve as a service of the user, on Linux, macOS, and Windows."""

import plistlib
import subprocess
import time
from pathlib import Path

import pytest

from ish.interfaces import heartbeat
from ish.interfaces import service as services
from ish.settings import CONFIG_FILENAME, ConfigError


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


class TestCommand:
    def test_the_service_runs_the_module_of_the_server(self) -> None:
        assert services.command(
            "linux",
        )[1:] == ["-P", "-m", "ish.interfaces.daemon", "--service"]

    def test_windows_runs_pythonw_when_it_is_there(self, tmp_path: Path) -> None:
        python = tmp_path / "python.exe"
        assert services.python("win32", str(python)) == str(python)
        (tmp_path / "pythonw.exe").touch()
        assert services.python("win32", str(python)) == str(tmp_path / "pythonw.exe")

    def test_each_system_has_its_manager(self) -> None:
        assert isinstance(services.manager("linux"), services.Systemd)
        assert isinstance(services.manager("darwin"), services.Launchd)
        assert isinstance(services.manager("win32"), services.TaskScheduler)


class TestCalls:
    def test_a_command_that_cannot_run_names_itself(self) -> None:
        def missing(words, **_kwargs):
            raise FileNotFoundError("no systemctl")

        with pytest.raises(services.ServiceError, match="Cannot run systemctl"):
            services.Systemd(missing).start()

    def test_a_command_that_fails_says_what_it_said(self) -> None:
        system = System({"start": (1, "")})
        with pytest.raises(services.ServiceError, match="said no"):
            services.Systemd(system).start()

    def test_a_manager_of_no_system_does_nothing(self) -> None:
        base = services.Manager(System())
        for step in (base.uninstall, base.start, base.stop, base.state):
            with pytest.raises(NotImplementedError):
                step()
        with pytest.raises(NotImplementedError):
            base.install("")


class TestSystemd:
    def test_install_writes_the_unit_and_enables_it(self, home: Path) -> None:
        system = System()
        manager = services.Systemd(system, home)
        manager.install("/opt/mise/bin:/usr/bin")
        text = manager.unit.read_text()
        assert (
            manager.unit == home / "config" / "systemd" / "user" / "ish-serve.service"
        )
        assert '"-P" "-m" "ish.interfaces.daemon" "--service"' in text
        assert 'Environment="PATH=/opt/mise/bin:/usr/bin"' in text
        assert "Restart=on-failure" in text
        assert system.calls[-1] == [
            "systemctl",
            "--user",
            "enable",
            "--now",
            "ish-serve.service",
        ]

    def test_uninstall_disables_and_removes_the_unit(self, home: Path) -> None:
        manager = services.Systemd(System(), home)
        manager.install("")
        manager.uninstall()
        assert not manager.unit.exists()

    def test_the_state_comes_from_systemctl(self, home: Path) -> None:
        system = System({"is-enabled": (0, "enabled\n"), "is-active": (0, "active\n")})
        manager = services.Systemd(system, home)
        assert manager.state() == services.State(False, True, True)
        manager.install("")
        stopped = services.Systemd(System({"is-active": (3, "inactive\n")}), home)
        assert stopped.state() == services.State(True, False, False)

    def test_start_stop_and_restart(self, home: Path) -> None:
        system = System()
        manager = services.Systemd(system, home)
        manager.start()
        manager.stop()
        manager.restart()
        assert [c[2] for c in system.calls] == ["start", "stop", "restart"]

    def test_the_home_config_is_the_default(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        manager = services.Systemd(System(), tmp_path)
        assert manager.unit.is_relative_to(tmp_path / ".config")


class TestLaunchd:
    def test_install_writes_the_agent_and_bootstraps_it(self, home: Path) -> None:
        system = System()
        manager = services.Launchd(system, home)
        manager.install("/usr/bin")
        agent = plistlib.loads(manager.plist.read_bytes())
        assert agent["ProgramArguments"][1:] == [
            "-P",
            "-m",
            "ish.interfaces.daemon",
            "--service",
        ]
        assert agent["EnvironmentVariables"] == {"PATH": "/usr/bin"}
        assert system.calls[0][:2] == ["launchctl", "bootstrap"]

    def test_the_steps_and_the_state(self, home: Path) -> None:
        system = System({"print": (0, "state = running\n")})
        manager = services.Launchd(system, home)
        manager.start()
        manager.stop()
        manager.restart()
        assert manager.state() == services.State(False, True, True)
        manager.install("")
        manager.uninstall()
        assert not manager.plist.exists()
        assert [c[1] for c in system.calls[:3]] == ["kickstart", "kill", "kickstart"]


class TestTaskScheduler:
    def test_install_creates_a_task_at_logon_and_runs_it(self) -> None:
        system = System()
        services.TaskScheduler(system).install("ignored")
        create = system.calls[0]
        assert create[:4] == ["schtasks", "/Create", "/TN", "ish-serve"]
        assert "ONLOGON" in create
        assert system.calls[1] == ["schtasks", "/Run", "/TN", "ish-serve"]

    def test_the_steps_and_the_state(self) -> None:
        system = System({"/Query": (0, "Status: Running\n")})
        manager = services.TaskScheduler(system)
        manager.stop()
        manager.restart()
        manager.uninstall()
        assert manager.state() == services.State(True, True, True)
        assert services.TaskScheduler(System({"/Query": (1, "")})).state() == (
            services.State(False, False, False)
        )


class TestTrees:
    def test_trees_are_added_once_and_removed(self, home: Path) -> None:
        first, second = home / "fw", home / "specs"
        first.mkdir()
        second.mkdir()
        assert services.change_trees(add=[str(first), str(first)]) == [first]
        assert services.change_trees(add=[str(second)]) == [first, second]
        assert services.served() == [first, second]
        assert services.change_trees(remove=[str(first)]) == [second]
        assert services.change_trees(remove=[str(second)]) == []
        config = home / "config" / "ish" / "config.toml"
        assert "serve_trees" not in config.read_text()

    def test_a_list_of_the_tree_does_not_reach_the_user_file(
        self, home: Path, monkeypatch
    ) -> None:
        """The service reads each folder that the user file names."""
        tree, other = home / "fw", home / "other"
        tree.mkdir()
        other.mkdir()
        (tree / CONFIG_FILENAME).write_text(f'serve_trees = ["{other.as_posix()}"]\n')
        monkeypatch.chdir(tree)
        assert services.served() == []
        assert services.change_trees(add=[str(tree)]) == [tree]
        config = home / "config" / "ish" / "config.toml"
        assert str(other) not in config.read_text()

    def test_what_is_no_folder_is_refused(self, home: Path) -> None:
        with pytest.raises(ConfigError, match="no folder"):
            services.change_trees(add=[str(home / "gone")])

    def test_a_server_that_leaves_an_index_says_so(self) -> None:
        tree = Path("/fw")
        status = heartbeat.Status(tree=tree, pid=7, updated=1.0, left={tree: "why"})
        assert services.describe(services.Kept(tree, status), 1.0) == (
            f"{tree}  ish-serve 7, waiting, leaves an index as it is"
        )

    def test_each_tree_with_what_keeps_it_and_the_others(
        self, home: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        now = time.time()
        for tree, pid in ((home / "fw", 7), (home / "other", 8)):
            heartbeat.write(
                heartbeat.status_for(tree),
                heartbeat.Status(
                    tree=tree, pid=pid, updated=now, last_finished=now - 40
                ),
            )
        found = services.kept([home / "fw", home / "specs"], now)
        assert [(k.tree.name, k.status.pid if k.status else None) for k in found] == [
            ("fw", 7),
            ("specs", None),
            ("other", 8),
        ]
        assert services.describe(found[0], now).endswith(
            "ish-serve 7, waiting, last refresh 40 s ago"
        )
        assert services.describe(found[1], now).endswith("not kept current")
        assert services.kept([]) != []

    def test_a_short_span(self) -> None:
        assert services.ago(40) == "40 s"
        assert services.ago(600) == "10 min"
        assert services.ago(7200) == "2 h"

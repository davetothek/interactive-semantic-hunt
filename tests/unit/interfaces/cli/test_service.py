"""Test ish service, on a terminal."""

from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.service_manager import ServiceError, ServiceState
from ish.interfaces import heartbeat
from ish.interfaces.cli import run
from ish.interfaces.cli import service as program


class Manager:
    def __init__(self, state: ServiceState, fail: str = "") -> None:
        self._state = state
        self.fail = fail
        self.calls: list[tuple] = []

    def state(self) -> ServiceState:
        return self._state

    def _record(self, *step) -> None:
        if self.fail:
            raise ServiceError(self.fail)
        self.calls.append(step)

    def install(self, path: str) -> None:
        self._record("install", path)

    def uninstall(self) -> None:
        self._record("uninstall")

    def start(self) -> None:
        self._record("start")

    def stop(self) -> None:
        self._record("stop")

    def restart(self) -> None:
        self._record("restart")


RUNNING = ServiceState(True, True, True)
STOPPED = ServiceState(True, True, False)
NONE = ServiceState(False, False, False)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("PATH", "/usr/bin")
    (tmp_path / "fw").mkdir()
    return tmp_path


class TestStatus:
    @pytest.mark.parametrize(
        ("state", "said"),
        [
            (RUNNING, "installed, running"),
            (STOPPED, "installed, stopped"),
            (NONE, "not installed"),
        ],
    )
    def test_the_state_of_the_service(self, home, capsys, state, said) -> None:
        assert program.main([], Manager(state)) == 0
        out = capsys.readouterr().out
        assert out.startswith(f"service: {said}\n")
        assert "Add one: ish service add PATH" in out

    def test_a_disabled_service_says_it_does_not_start_at_login(
        self, home, capsys
    ) -> None:
        """A disabled unit read as installed, and nothing said it stays off."""
        program.main([], Manager(ServiceState(True, False, True)))
        assert capsys.readouterr().out.startswith(
            "service: installed, running, does not start at login\n"
        )

    def test_a_terminal_colors_the_state(self, home) -> None:
        lines = program.status_lines(Manager(RUNNING), color=True)
        assert lines[0] == "service: \x1b[32minstalled, running\x1b[0m"

    def test_each_tree_says_what_keeps_it(self, home, capsys) -> None:
        program.main(["add", str(home / "fw")], Manager(NONE))
        capsys.readouterr()
        program.main(["status"], Manager(NONE))
        assert f"  {home / 'fw'}  not kept current" in capsys.readouterr().out


class TestSteps:
    def test_install_gives_the_path_of_the_shell(self, home, capsys) -> None:
        manager = Manager(NONE)
        program.main(["add", str(home / "fw")], manager)
        assert program.main(["install"], manager) == 0
        assert manager.calls == [("install", "/usr/bin")]
        said = capsys.readouterr()
        assert "starts now" in said.out
        assert said.err == "ish service install is also: ish install service\n"

    def test_install_with_no_tree_is_refused(self, home, capsys) -> None:
        """A service with no tree kept the home directory, every file of the user."""
        manager = Manager(NONE)
        assert program.main(["install"], manager) == 1
        assert manager.calls == []
        assert "ish service add PATH" in capsys.readouterr().err

    @pytest.mark.parametrize("step", ["uninstall", "start", "stop", "restart"])
    def test_each_step_reaches_the_manager(self, home, step) -> None:
        manager = Manager(RUNNING)
        assert program.main([step], manager) == 0
        assert manager.calls == [(step,)]

    def test_a_step_the_system_refuses_says_why(self, home, capsys) -> None:
        assert program.main(["start"], Manager(NONE, fail="no systemd")) == 1
        assert "ish service: no systemd" in capsys.readouterr().err


class TestTrees:
    def test_add_and_remove_start_a_running_service_again(self, home, capsys) -> None:
        manager = Manager(RUNNING)
        assert program.main(["add", str(home / "fw")], manager) == 0
        assert manager.calls == [("restart",)]
        assert program.main(["remove", str(home / "fw")], Manager(STOPPED)) == 0
        assert "serve_trees is empty." in capsys.readouterr().out

    def test_add_starts_a_service_that_stopped_for_want_of_a_tree(self, home) -> None:
        manager = Manager(STOPPED)
        assert program.main(["add", str(home / "fw")], manager) == 0
        assert manager.calls == [("restart",)]
        nothing = Manager(NONE)
        assert program.main(["add", str(home / "fw")], nothing) == 0
        assert nothing.calls == []

    def test_add_with_no_path_says_how(self, home, capsys) -> None:
        assert program.main(["add"], Manager(NONE)) == 2
        assert "ish service add PATH" in capsys.readouterr().err

    def test_add_of_no_folder_says_so(self, home, capsys) -> None:
        assert program.main(["add", str(home / "gone")], Manager(NONE)) == 1
        assert "is no folder" in capsys.readouterr().err

    def test_refresh_nudges_the_trees(self, home, capsys) -> None:
        program.main(["add", str(home / "fw")], Manager(NONE))
        assert program.main(["refresh"], Manager(NONE)) == 0
        assert heartbeat.nudge_for(home / "fw").exists()
        other = home / "other"
        assert program.main(["refresh", str(other)], Manager(NONE)) == 0
        assert f"Asked {other} to refresh." in capsys.readouterr().out


class TestEntry:
    def test_ish_service_runs_the_program(self, home, monkeypatch) -> None:
        seen: list = []
        monkeypatch.setattr(program, "main", lambda argv: seen.append(argv) or 0)
        assert run(["service", "status"]) == 0
        assert seen == [["status"]]

    def test_the_manager_of_this_system_is_the_default(self, home, monkeypatch) -> None:
        monkeypatch.setattr(bootstrap, "build_service_manager", lambda: Manager(NONE))
        assert program.main(["status"]) == 0


class TestControlCharacters:
    """A tree can have any name, and an error can quote one."""

    def test_the_name_of_a_tree(self, home, capsys) -> None:
        tree = home / "odd\x1b[2J"
        tree.mkdir()
        program.main(["add", str(tree)], Manager(NONE))
        capsys.readouterr()
        lines = program.status_lines(Manager(RUNNING), color=True)
        assert lines[0] == "service: \x1b[32minstalled, running\x1b[0m"
        assert lines[1].isprintable() and "odd[2J" in lines[1]

    @pytest.mark.parametrize("action", ["add", "refresh", "remove"])
    def test_a_line_that_names_a_tree(self, home, capsys, action: str) -> None:
        trees = [home / "odd\x1b[2J\nname", home / "other\x9b2J"]
        for tree in trees:
            tree.mkdir()
        if action == "remove":
            program.main(["add", *map(str, trees)], Manager(NONE))
            capsys.readouterr()
            trees = trees[:1]
        assert program.main([action, *map(str, trees)], Manager(NONE)) == 0
        out = capsys.readouterr().out
        assert "odd[2J name" in out or "other2J" in out
        assert out.replace("\n", "").isprintable()
        assert out.count("\n") == (1 if action == "remove" else 2)

    def test_the_text_of_an_error(self, home, capsys) -> None:
        assert program.main(["start"], Manager(STOPPED, fail="no\x1b[2J")) == 1
        assert capsys.readouterr().err == "ish service: no[2J\n"

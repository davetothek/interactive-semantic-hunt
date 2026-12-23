"""Test ish install and ish uninstall, on a terminal."""

from pathlib import Path

import pytest

from ish.interfaces import install as installs
from ish.interfaces.cli import install as program
from ish.interfaces.cli import run


class Fake(installs.Target):
    def __init__(self, name: str, state: installs.State, fail: str = "") -> None:
        self.name = name
        self.summary = f"what {name} is"
        self._state = state
        self.fail = fail
        self.calls: list[str] = []

    def state(self) -> installs.State:
        return self._state

    def _step(self, step: str) -> list[str]:
        if self.fail:
            raise installs.InstallError(self.fail)
        self.calls.append(step)
        return [f"{step} {self.name}"]

    def steps(self) -> list[str]:
        return self._step("would install")

    def install(self) -> list[str]:
        return self._step("installed")

    def uninstall(self) -> list[str]:
        return self._step("removed")


class World:
    """The targets of one run, and what the program asked them for."""

    def __init__(self, fail: str = "") -> None:
        self.asked: list[tuple[Path, str]] = []
        self.service = Fake("service", installs.State(True, "running"))
        self.nvim = Fake("nvim", installs.State(False), fail)

    def __call__(self, tree: Path, shell: str) -> dict[str, installs.Target]:
        self.asked.append((tree, shell))
        return {"service": self.service, "nvim": self.nvim}


class TestTheList:
    def test_no_target_lists_each_one_with_its_state(self, capsys) -> None:
        world = World()
        assert program.main([], targets=world) == 0
        assert capsys.readouterr().out == (
            "service  installed, running\n"
            "         what service is\n"
            "nvim     not installed\n"
            "         what nvim is\n"
        )
        assert world.service.calls == []


class TestInstall:
    def test_it_installs_each_target_named_once(self, capsys) -> None:
        world = World()
        assert program.main(["nvim", "service", "nvim"], targets=world) == 0
        assert capsys.readouterr().out == "installed nvim\ninstalled service\n"
        assert world.nvim.calls == ["installed"]

    def test_a_dry_run_says_the_steps_and_installs_nothing(self, capsys) -> None:
        world = World()
        assert program.main(["--dry-run", "service"], targets=world) == 0
        assert capsys.readouterr().out == "would install service\n"
        assert world.service.calls == ["would install"]

    def test_a_target_that_fails_does_not_stop_the_next(self, capsys) -> None:
        world = World(fail="no place for it")
        assert program.main(["nvim", "service"], targets=world) == 1
        said = capsys.readouterr()
        assert said.err == "ish install nvim: no place for it\n"
        assert said.out == "installed service\n"

    def test_a_name_that_is_no_target_is_refused(self, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            program.main(["emacs"], targets=World())
        assert stopped.value.code == 2
        assert "emacs is no target. Name one of: service, nvim." in (
            capsys.readouterr().err
        )

    def test_the_tree_and_the_shell_reach_the_targets(self, tmp_path: Path) -> None:
        world = World()
        line = ["--tree", str(tmp_path), "--shell", "bash", "service"]
        assert program.main(line, targets=world) == 0
        assert world.asked[-1] == (tmp_path.resolve(), "bash")


class TestControlCharacters:
    """A line names the path of a file, and a home can have any name."""

    def test_a_line_of_a_target(self, capsys) -> None:
        world = World()
        world.nvim.name = "/odd\x1b[2J\nname"
        assert program.main(["nvim"], targets=world) == 0
        assert capsys.readouterr().out == "installed /odd[2J name\n"

    def test_the_text_of_an_error(self, capsys) -> None:
        assert program.main(["nvim"], targets=World(fail="no\x1b[2J")) == 1
        assert capsys.readouterr().err == "ish install nvim: no[2J\n"


class TestUninstall:
    def test_it_removes_each_target_named(self, capsys) -> None:
        world = World()
        assert program.main(["service"], remove=True, targets=world) == 0
        assert capsys.readouterr().out == "removed service\n"

    def test_it_needs_a_target(self, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            program.main([], remove=True, targets=World())
        assert stopped.value.code == 2
        assert capsys.readouterr().err.startswith("usage: ish uninstall ")

    def test_a_failure_names_the_command(self, capsys) -> None:
        world = World(fail="held")
        assert program.main(["nvim"], remove=True, targets=world) == 1
        assert capsys.readouterr().err == "ish uninstall nvim: held\n"


class TestTheWordsOfIsh:
    def test_install_and_uninstall_are_programs_of_ish(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("SHELL", "/bin/zsh")

        def no_zsh(*_words, **_options):
            raise FileNotFoundError("no zsh in a test")

        # The install must not start the zsh of this machine.
        monkeypatch.setattr(installs.subprocess, "run", no_zsh)
        place = tmp_path / "data" / "zsh" / "site-functions" / "_ish"
        assert run(["install", "--dry-run", "completion"]) == 0
        assert capsys.readouterr().out == f"write {place}\n"
        assert run(["install", "completion"]) == 0
        assert place.is_file()
        capsys.readouterr()
        assert run(["uninstall", "completion"]) == 0
        assert capsys.readouterr().out == f"Removed {place}\n"
        assert not place.exists()

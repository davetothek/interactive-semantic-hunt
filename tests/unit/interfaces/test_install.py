"""Test the targets of ish install: what each writes, reads, and removes."""

from pathlib import Path

import pytest

from ish.interfaces import install as installs
from ish.interfaces import service as services
from ish.interfaces.gui import launcher
from ish.interfaces.install import (
    CLIENTS,
    Completion,
    InstallError,
    Launcher,
    Nvim,
    Service,
    State,
)


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


class TestState:
    @pytest.mark.parametrize(
        ("state", "said"),
        [
            (State(False), "not installed"),
            (State(False, "for /srv/fw"), "not installed, for /srv/fw"),
            (State(True), "installed"),
            (State(True, "running"), "installed, running"),
            (State(True, "/x", current=False), "installed, /x, not current"),
        ],
    )
    def test_it_reads_as_a_person_says_it(self, state: State, said: str) -> None:
        assert state.said() == said


class TestTheShapeOfATarget:
    def test_a_target_with_no_behavior_says_so(self) -> None:
        target = installs.Target()
        for step in (target.state, target.steps, target.install, target.uninstall):
            with pytest.raises(NotImplementedError):
                step()
        with pytest.raises(NotImplementedError):
            installs.Files().pairs()
        assert installs.Files().hints() == []

    def test_the_targets_come_in_the_order_a_person_reads_them(self) -> None:
        found = installs.targets(Path("/srv/fw"), "bash")
        assert list(found) == ["service", "launcher", "completion", "nvim"]
        assert all(target.summary for target in found.values())
        completion = found["completion"]
        assert isinstance(completion, Completion)
        assert completion.shell == "bash"


class TestThePackageShipsItsClients:
    def test_every_file_a_target_copies_is_in_the_package(self, home: Path) -> None:
        for target in (Completion("zsh", {}, home), Completion("bash", {}, home)):
            assert all(source.is_file() for source, _place in target.pairs())
        assert all(source.is_file() for source, _place in Nvim({}, home).pairs())
        assert {path.name for path in (CLIENTS / "nvim").glob("*.lua")} == set(
            installs.NVIM_MODULES
        )


class TestCompletion:
    def test_zsh_gets_its_function_in_the_data_directory(self, home: Path) -> None:
        target = Completion("zsh", {"XDG_DATA_HOME": str(home / "data")}, home)
        place = home / "data" / "zsh" / "site-functions" / "_ish"
        assert target.state() == State(False)
        assert target.steps() == [f"write {place}"]
        assert not place.exists()
        lines = target.install()
        assert lines[0] == f"Wrote {place}"
        assert f"  fpath=({place.parent} $fpath)" in lines
        assert place.read_bytes() == (CLIENTS / "shell" / "_ish").read_bytes()
        assert target.state() == State(True, str(place.parent))

    def test_a_second_install_changes_nothing(self, home: Path) -> None:
        target = Completion("zsh", {}, home)
        target.install()
        ((_source, place),) = target.pairs()
        before = place.read_bytes()
        target.install()
        assert place.read_bytes() == before
        assert [path.name for path in place.parent.iterdir()] == ["_ish"]

    def test_bash_gets_the_file_that_bash_completion_loads(self, home: Path) -> None:
        target = Completion("bash", {}, home)
        place = home / ".local/share/bash-completion/completions/ish"
        lines = target.install()
        assert lines[0] == f"Wrote {place}"
        assert f"  source {place}" in lines
        assert place.read_bytes() == (CLIENTS / "shell" / "ish.bash").read_bytes()

    def test_the_shell_of_the_user_is_the_default(self, home: Path) -> None:
        assert Completion("", {"SHELL": "/usr/bin/zsh"}, home).shell == "zsh"
        assert Completion("bash", {"SHELL": "/usr/bin/zsh"}, home).shell == "bash"

    @pytest.mark.parametrize(
        ("environ", "named"),
        [({"SHELL": "/usr/bin/fish"}, "the shell fish"), ({}, "this shell")],
    )
    def test_a_shell_with_no_completion_is_named(
        self, environ: dict, named: str, home: Path
    ) -> None:
        target = Completion("", environ, home)
        state = target.state()
        assert not state.installed
        assert named in state.detail
        with pytest.raises(InstallError, match=named):
            target.install()
        with pytest.raises(InstallError, match="--shell zsh"):
            target.steps()

    def test_a_file_that_differs_is_not_current(self, home: Path) -> None:
        target = Completion("zsh", {}, home)
        target.install()
        ((_source, place),) = target.pairs()
        place.write_text("# an older completion\n")
        state = target.state()
        assert state.installed
        assert not state.current
        target.install()
        assert target.state().current

    def test_uninstall_removes_the_file_and_nothing_else(self, home: Path) -> None:
        target = Completion("zsh", {}, home)
        target.install()
        ((_source, place),) = target.pairs()
        other = place.parent / "_other"
        other.write_text("mine")
        assert target.uninstall() == [f"Removed {place}"]
        assert not place.exists()
        assert other.read_text() == "mine"
        assert target.uninstall() == ["completion is not installed."]

    def test_a_place_that_cannot_be_written_says_why(self, home: Path) -> None:
        target = Completion("zsh", {}, home)
        # A file stands where the folder of zsh must be.
        (home / ".local" / "share").mkdir(parents=True)
        (home / ".local" / "share" / "zsh").write_text("")
        with pytest.raises(InstallError, match="Cannot write"):
            target.install()

    def test_a_file_that_cannot_be_removed_says_why(
        self, home: Path, monkeypatch
    ) -> None:
        target = Completion("zsh", {}, home)
        target.install()

        def refuse(self: Path, *args, **kw) -> None:
            raise PermissionError("held")

        monkeypatch.setattr(Path, "unlink", refuse)
        with pytest.raises(InstallError, match="Cannot remove .*held"):
            target.uninstall()


class TestNvim:
    def folder(self, data: Path) -> Path:
        return data / "site" / "pack" / "ish" / "start" / "ish" / "lua" / "utils"

    def test_the_modules_go_to_a_package_neovim_loads(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        folder = self.folder(home / ".local" / "share" / "nvim")
        lines = target.install()
        assert lines[:4] == [f"Wrote {folder / name}" for name in installs.NVIM_MODULES]
        assert any("require('utils.ish').search()" in line for line in lines)
        assert any("require('utils.ish_ask').ask()" in line for line in lines)
        for name in installs.NVIM_MODULES:
            assert (folder / name).read_bytes() == (
                CLIENTS / "nvim" / name
            ).read_bytes()
        assert target.state() == State(True, str(folder))

    def test_the_directories_follow_the_environment(self, home: Path) -> None:
        environ = {"XDG_DATA_HOME": str(home / "d"), "NVIM_APPNAME": "lazy"}
        ((_source, place), *_rest) = Nvim(environ, home, "linux").pairs()
        assert place == self.folder(home / "d" / "lazy") / "ish.lua"

    def test_windows_keeps_the_data_of_neovim_in_local_appdata(
        self, home: Path
    ) -> None:
        named = Nvim({"LOCALAPPDATA": str(home / "Local")}, home, "win32")
        assert named.pairs()[0][1] == self.folder(home / "Local" / "nvim-data") / (
            "ish.lua"
        )
        default = Nvim({}, home, "win32")
        local = home / "AppData" / "Local"
        assert default.pairs()[0][1] == self.folder(local / "nvim-data") / "ish.lua"

    def test_a_copy_in_the_config_of_the_user_is_named(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        assert not any("copy of your own" in line for line in target.install())
        own = home / ".config" / "nvim" / "lua" / "utils" / "ish.lua"
        own.parent.mkdir(parents=True)
        own.write_text("-- mine")
        said = [line for line in target.install() if "copy of your own" in line]
        assert said == [
            f"{own} is a copy of your own, which Neovim loads first. "
            "Remove it to use this one."
        ]
        assert own.read_text() == "-- mine"

    def test_a_module_that_is_missing_is_not_current(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        target.pairs()[3][1].unlink()
        state = target.state()
        assert state.installed
        assert not state.current

    def test_uninstall_removes_the_package(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        pack = home / ".local" / "share" / "nvim" / "site" / "pack"
        other = pack / "mine" / "start"
        other.mkdir(parents=True)
        lines = target.uninstall()
        assert len(lines) == 4
        assert not (pack / "ish").exists()
        assert other.is_dir()
        assert target.state() == State(False)

    def test_uninstall_keeps_a_file_that_is_not_its_own(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        folder = self.folder(home / ".local" / "share" / "nvim")
        (folder / "mine.lua").write_text("-- mine")
        target.uninstall()
        assert [path.name for path in folder.iterdir()] == ["mine.lua"]


class Manager:
    def __init__(self, state: services.State | None = None, fail: str = "") -> None:
        self._state = state
        self.fail = fail
        self.calls: list[tuple] = []

    def state(self) -> services.State:
        if self._state is None:
            raise OSError("no session bus")
        return self._state

    def install(self, path: str) -> None:
        if self.fail:
            raise services.ServiceError(self.fail)
        self.calls.append(("install", path))

    def uninstall(self) -> None:
        if self.fail:
            raise services.ServiceError(self.fail)
        self.calls.append(("uninstall",))


class TestService:
    @pytest.mark.parametrize(
        ("state", "said"),
        [
            (services.State(False, False, False), "not installed"),
            (services.State(True, True, True), "installed, running"),
            (services.State(True, True, False), "installed, stopped"),
            (
                services.State(True, False, False),
                "installed, does not start at login, not current",
            ),
            (None, "not installed, cannot read the service: no session bus"),
        ],
    )
    def test_the_state_comes_from_the_system(self, state, said: str) -> None:
        assert Service(Manager(state)).state().said() == said

    def test_install_starts_the_service_with_the_path_of_the_shell(self) -> None:
        manager = Manager()
        target = Service(manager, lambda: [Path("/srv/fw")], {"PATH": "/usr/bin"})
        assert target.install() == [
            "Installed. The service starts now, and at each login."
        ]
        assert manager.calls == [("install", "/usr/bin")]

    def test_install_refuses_with_no_tree_to_keep(self) -> None:
        """A service with no tree kept the home directory."""
        manager = Manager()
        with pytest.raises(InstallError, match="ish service add PATH"):
            Service(manager, lambda: [], {}).install()
        assert manager.calls == []

    def test_a_refusal_of_the_system_says_why(self) -> None:
        target = Service(Manager(fail="systemctl failed"), lambda: [Path("/x")], {})
        with pytest.raises(InstallError, match="systemctl failed"):
            target.install()
        with pytest.raises(InstallError, match="systemctl failed"):
            target.uninstall()

    def test_uninstall_removes_the_service(self) -> None:
        manager = Manager()
        assert Service(manager).uninstall() == ["Removed the service."]
        assert manager.calls == [("uninstall",)]

    def test_the_steps_name_the_command_of_the_service(self) -> None:
        (step,) = Service(Manager()).steps()
        assert step.endswith("--service")

    def test_the_manager_of_this_system_is_the_default(self, monkeypatch) -> None:
        manager = Manager(services.State(True, True, True))
        monkeypatch.setattr(services, "manager", lambda: manager)
        assert Service().state().said() == "installed, running"


class TestLauncher:
    def test_it_writes_the_launcher_of_the_tree(self, tmp_path: Path) -> None:
        tree = tmp_path / "fw"
        tree.mkdir()
        place = tmp_path / "menu" / "ish-fw.desktop"
        made: list[Path] = []

        def make(given: Path) -> Path:
            made.append(given)
            place.parent.mkdir()
            place.write_text("[Desktop Entry]")
            return place

        target = Launcher(tree, lambda _tree: place, make)
        assert target.state() == State(False, f"for {tree}")
        assert target.steps() == [f"write {place}"]
        assert target.install() == [f"Wrote {place}"]
        assert made == [tree]
        assert target.state() == State(True, str(place))
        assert target.uninstall() == [f"Removed {place}"]
        assert not place.exists()
        assert target.uninstall() == ["launcher is not installed."]

    def test_the_launcher_of_macos_is_a_folder(self, tmp_path: Path) -> None:
        bundle = tmp_path / "ish — fw.app"
        (bundle / "Contents").mkdir(parents=True)
        target = Launcher(tmp_path, lambda _tree: bundle)
        assert target.uninstall() == [f"Removed {bundle}"]
        assert not bundle.exists()

    def test_a_tree_that_is_no_directory_is_refused(self, tmp_path: Path) -> None:
        target = Launcher(tmp_path / "gone", lambda _tree: tmp_path / "x")
        with pytest.raises(InstallError, match="is no directory"):
            target.install()

    def test_a_refusal_of_the_system_says_why(self, tmp_path: Path) -> None:
        def refuse(_tree: Path) -> Path:
            raise launcher.LauncherError("PowerShell could not make the shortcut")

        target = Launcher(tmp_path, lambda _tree: tmp_path / "x", refuse)
        with pytest.raises(InstallError, match="PowerShell"):
            target.install()

    def test_a_launcher_that_cannot_be_removed_says_why(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        place = tmp_path / "ish-fw.desktop"
        place.write_text("")

        def refuse(self: Path, *args, **kw) -> None:
            raise PermissionError("held")

        monkeypatch.setattr(Path, "unlink", refuse)
        with pytest.raises(InstallError, match="Cannot remove .*held"):
            Launcher(tmp_path, lambda _tree: place).uninstall()

    def test_the_menu_of_this_system_is_the_default(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        tree = tmp_path / "fw"
        tree.mkdir()
        made: list[Path] = []

        def install_for(given: Path) -> Path:
            made.append(given)
            return launcher.placed(given)

        monkeypatch.setattr(launcher, "install_for", install_for)
        target = Launcher(tree)
        assert target.steps() == [f"write {launcher.placed(tree)}"]
        assert target.install() == [f"Wrote {launcher.placed(tree)}"]
        assert made == [tree]

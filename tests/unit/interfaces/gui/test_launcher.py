"""Test the launcher the GUI puts in the menu of a Linux desktop."""

import plistlib
import subprocess
from pathlib import Path

import pytest

from ish.interfaces.gui import launcher


class TestEntry:
    def test_the_entry_opens_the_window_of_its_tree(self) -> None:
        text = launcher.entry("/usr/bin/ish", Path("/src/fw"), Path("/i/ish.svg"))
        assert "Exec=/usr/bin/ish gui /src/fw\n" in text
        assert "Name=ish — fw\n" in text
        assert "Icon=/i/ish.svg\n" in text
        assert "Terminal=false\n" in text
        assert "Categories=Development;\n" in text

    def test_a_path_with_a_space_stays_one_word(self) -> None:
        text = launcher.entry("ish", Path("/my src"), Path("/i.svg"))
        assert "Exec=ish gui '/my src'\n" in text

    def test_the_path_of_the_shell_goes_with_the_launcher(self) -> None:
        """A menu gave no PATH with claude on it, which mise puts there."""
        text = launcher.entry("ish", Path("/fw"), Path("/i.svg"), "/a b:/usr/bin")
        assert "Exec=env 'PATH=/a b:/usr/bin' ish gui /fw\n" in text

    def test_the_root_is_named_by_its_path(self) -> None:
        assert "Name=ish — /\n" in launcher.entry("ish", Path("/"), Path("/i.svg"))


class TestInstall:
    def test_install_writes_the_entry_and_a_copy_of_the_icon(
        self, tmp_path: Path
    ) -> None:
        written = launcher.install(tmp_path, "ish", Path("/src/my fw"), "/usr/bin")
        assert written == tmp_path / "applications" / "ish-my-fw.desktop"
        icon = tmp_path / "icons" / "hicolor" / "scalable" / "apps" / "ish.svg"
        assert icon.read_bytes() == launcher.ICON.read_bytes()
        text = written.read_text(encoding="utf-8")
        assert f"Icon={icon}\n" in text
        assert "Exec=env PATH=/usr/bin ish gui '/src/my fw'\n" in text

    def test_the_root_has_a_file_name(self, tmp_path: Path) -> None:
        written = launcher.install(tmp_path, "ish", Path("/"))
        assert written.name == "ish-root.desktop"


class TestMacos:
    def test_the_bundle_runs_the_tree_with_the_path_of_the_shell(
        self, tmp_path: Path
    ) -> None:
        bundle = launcher.install_macos(
            tmp_path, "/usr/local/bin/ish", Path("/src/fw"), "/a b:/usr/bin"
        )
        assert bundle == tmp_path / "Applications" / "ish — fw.app"
        info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
        assert info["CFBundleExecutable"] == "ish"
        assert info["CFBundleIconFile"] == "ish"
        assert info["CFBundleIdentifier"] == "io.github.davetothek.ish.fw"
        script = bundle / "Contents" / "MacOS" / "ish"
        assert script.read_text() == (
            "#!/bin/sh\n"
            "export PATH='/a b:/usr/bin'\n"
            "exec /usr/local/bin/ish gui /src/fw\n"
        )
        assert script.stat().st_mode & 0o111
        icon = bundle / "Contents" / "Resources" / "ish.icns"
        assert icon.read_bytes() == launcher.ICNS.read_bytes()

    def test_no_path_sets_none(self, tmp_path: Path) -> None:
        bundle = launcher.install_macos(tmp_path, "ish", Path("/fw"))
        assert "PATH" not in (bundle / "Contents" / "MacOS" / "ish").read_text()


class PowerShell:
    def __init__(self, code: int = 0, error: Exception | None = None) -> None:
        self.code = code
        self.error = error
        self.calls: list[list[str]] = []

    def __call__(self, words, **_kwargs) -> subprocess.CompletedProcess:
        self.calls.append(words)
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(words, self.code, "", "access denied")


class TestWindows:
    def test_the_shortcut_runs_the_gui_with_pythonw(self, tmp_path: Path) -> None:
        shell = PowerShell()
        tree = Path("/src/it's fw")
        shortcut = launcher.install_windows(
            tmp_path / "Programs", tmp_path / "data", r"C:\py\pythonw.exe", tree, shell
        )
        assert shortcut == tmp_path / "Programs" / "ish — it's fw.lnk"
        assert (tmp_path / "data" / "ish.ico").read_bytes() == launcher.ICO.read_bytes()
        words = shell.calls[0]
        assert words[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
        script = words[4]
        assert r"$s.TargetPath = 'C:\py\pythonw.exe'" in script
        assert (
            f"$s.Arguments = '-m ish.interfaces.cli.gui \"{tree}\"'".replace(
                "it's", "it''s"
            )
            in script
        )
        assert "$s.Save()" in script

    def test_a_shortcut_powershell_refuses_says_why(self, tmp_path: Path) -> None:
        with pytest.raises(launcher.LauncherError, match="access denied"):
            launcher.install_windows(
                tmp_path, tmp_path, "pythonw", Path("/fw"), PowerShell(code=1)
            )

    @pytest.mark.parametrize(
        "error", [OSError("no powershell"), subprocess.TimeoutExpired("ps", 60)]
    )
    def test_no_powershell_says_so(self, tmp_path: Path, error) -> None:
        with pytest.raises(launcher.LauncherError, match="Cannot run PowerShell"):
            launcher.install_windows(
                tmp_path, tmp_path, "pythonw", Path("/fw"), PowerShell(error=error)
            )


class TestEverySystem:
    HOME = Path("/home/me")

    def test_where_each_launcher_goes(self) -> None:
        tree = Path("/src/fw")
        env = {"APPDATA": r"/c/Roaming", "XDG_DATA_HOME": "/x"}
        assert launcher.placed(tree, "linux", env, self.HOME) == Path(
            "/x/applications/ish-fw.desktop"
        )
        assert launcher.placed(tree, "darwin", {}, self.HOME) == Path(
            "/home/me/Applications/ish — fw.app"
        )
        assert launcher.placed(tree, "win32", env, self.HOME) == Path(
            "/c/Roaming/Microsoft/Windows/Start Menu/Programs/ish — fw.lnk"
        )

    def test_the_folders_of_the_home_are_the_default(self) -> None:
        tree = Path("/src/fw")
        assert launcher.placed(tree, "linux", {}, self.HOME).parent == Path(
            "/home/me/.local/share/applications"
        )
        assert launcher.placed(tree, "win32", {}, self.HOME).is_relative_to(
            Path("/home/me/AppData/Roaming")
        )
        assert launcher.placed(tree, "linux", home=self.HOME).name == "ish-fw.desktop"

    def test_each_system_gets_its_launcher(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(launcher.shutil, "which", lambda _name: "/bin/ish")
        tree = Path("/src/fw")
        env = {"PATH": "/usr/bin", "XDG_DATA_HOME": str(tmp_path / "x")}
        linux = launcher.install_for(tree, "linux", env, tmp_path)
        assert linux == tmp_path / "x" / "applications" / "ish-fw.desktop"
        mac = launcher.install_for(tree, "darwin", env, tmp_path)
        assert mac == tmp_path / "Applications" / "ish — fw.app"
        shell = PowerShell()
        windows = launcher.install_for(
            tree, "win32", {"LOCALAPPDATA": str(tmp_path / "l")}, tmp_path, shell
        )
        assert windows.name == "ish — fw.lnk"
        assert shell.calls

    def test_the_running_program_when_ish_is_not_on_the_path(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(launcher.shutil, "which", lambda _name: None)
        monkeypatch.setattr(launcher.sys, "argv", ["/opt/ish/bin/ish-gui"])
        written = launcher.install_for(Path("/fw"), "darwin", {}, tmp_path)
        assert (
            "/opt/ish/bin/ish-gui gui /fw"
            in (written / "Contents" / "MacOS" / "ish").read_text()
        )

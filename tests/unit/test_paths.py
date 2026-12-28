"""Test the directories of the user on Linux, macOS, and Windows."""

from pathlib import Path

import pytest

from ish.paths import config_dir, data_dir, folder_gone, on_windows, state_dir
from ish.runtime import runtime_dir

HOME = {"HOME": "/home/me"}


class TestLinuxAndMacos:
    @pytest.mark.parametrize("platform", ["linux", "darwin"])
    def test_the_xdg_defaults_under_home(self, platform: str) -> None:
        assert config_dir(HOME, platform) == Path("/home/me/.config/ish")
        assert data_dir(HOME, platform) == Path("/home/me/.local/share/ish")

    @pytest.mark.parametrize("platform", ["linux", "darwin"])
    def test_an_xdg_variable_wins(self, platform: str) -> None:
        env = {**HOME, "XDG_CONFIG_HOME": "/c", "XDG_DATA_HOME": "/d"}
        assert config_dir(env, platform) == Path("/c/ish")
        assert data_dir(env, platform) == Path("/d/ish")

    @pytest.mark.parametrize("platform", ["linux", "darwin"])
    def test_the_state_directory(self, platform: str) -> None:
        assert state_dir(HOME, platform) == Path("/home/me/.local/state/ish")
        env = {**HOME, "XDG_STATE_HOME": "/s"}
        assert state_dir(env, platform) == Path("/s/ish")

    def test_with_no_home_variable_the_home_of_the_user(self) -> None:
        assert config_dir({}, "linux") == Path.home() / ".config" / "ish"

    def test_the_runtime_directory_is_per_user_under_temp(self) -> None:
        assert runtime_dir({}, "linux").name.startswith("ish-")


class TestWindows:
    """Windows keeps the config in APPDATA and the data in LOCALAPPDATA."""

    def env(self, tmp_path: Path) -> dict[str, str]:
        return {
            "USERPROFILE": str(tmp_path),
            "APPDATA": str(tmp_path / "Roaming"),
            "LOCALAPPDATA": str(tmp_path / "Local"),
        }

    def test_the_native_directories(self, tmp_path: Path) -> None:
        env = self.env(tmp_path)
        assert config_dir(env, "win32") == tmp_path / "Roaming" / "ish"
        assert data_dir(env, "win32") == tmp_path / "Local" / "ish"

    def test_the_runtime_directory_is_in_the_data_directory(
        self, tmp_path: Path
    ) -> None:
        assert runtime_dir(self.env(tmp_path), "win32") == (
            tmp_path / "Local" / "ish" / "run"
        )

    def test_the_state_sits_beside_the_data(self, tmp_path: Path) -> None:
        env = self.env(tmp_path)
        assert state_dir(env, "win32") == tmp_path / "Local" / "ish" / "state"
        env["XDG_STATE_HOME"] = str(tmp_path / "s")
        assert state_dir(env, "win32") == tmp_path / "s" / "ish"

    def test_with_no_variable_the_appdata_of_the_profile(self, tmp_path: Path) -> None:
        env = {"USERPROFILE": str(tmp_path)}
        assert config_dir(env, "win32") == tmp_path / "AppData" / "Roaming" / "ish"
        assert data_dir(env, "win32") == tmp_path / "AppData" / "Local" / "ish"

    def test_an_xdg_variable_wins(self, tmp_path: Path) -> None:
        env = {**self.env(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "x")}
        assert config_dir(env, "win32") == tmp_path / "x" / "ish"


class TestAWindowsUserOfAnEarlierReleaseKeepsTheirFiles:
    """An earlier release kept its files in ~/.config and ~/.local/share on Windows."""

    def env(self, tmp_path: Path) -> dict[str, str]:
        return TestWindows().env(tmp_path)

    def test_the_old_directory_is_used_while_no_new_one_exists(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / ".config" / "ish").mkdir(parents=True)
        (tmp_path / ".local" / "share" / "ish").mkdir(parents=True)
        env = self.env(tmp_path)
        assert config_dir(env, "win32") == tmp_path / ".config" / "ish"
        assert data_dir(env, "win32") == tmp_path / ".local" / "share" / "ish"

    def test_a_new_directory_wins_over_the_old_one(self, tmp_path: Path) -> None:
        (tmp_path / ".config" / "ish").mkdir(parents=True)
        (tmp_path / "Roaming" / "ish").mkdir(parents=True)
        assert config_dir(self.env(tmp_path), "win32") == tmp_path / "Roaming" / "ish"


class TestOnWindows:
    def test_this_platform_by_default(self) -> None:
        import sys

        assert on_windows() == (sys.platform == "win32")


class TestAFolderThatIsGone:
    def test_only_an_absent_folder_is_gone(self, tmp_path: Path) -> None:
        (tmp_path / "file").touch()
        assert not folder_gone(tmp_path)
        for name in ("absent", "file", "file/below"):
            assert folder_gone(tmp_path / name)

    def test_one_that_does_not_open_is_not_gone(self, tmp_path: Path) -> None:
        inner = tmp_path / "closed" / "inner"
        inner.mkdir(parents=True)
        inner.parent.chmod(0o000)
        try:
            assert not folder_gone(inner)
        finally:
            inner.parent.chmod(0o700)

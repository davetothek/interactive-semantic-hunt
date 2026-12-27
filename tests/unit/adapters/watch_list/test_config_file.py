"""Test the watch list over the config file of the user, as bootstrap joins the two."""

import os
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.watch_list.config_file import ConfigFileList
from ish.application.ports.watch_list import WatchList
from ish.settings import ConfigError, user_config_path

WRITTEN = """\
# My settings.
limit = 9  # enough

watch_trees = [
  # The product.
  "~/fw",  # firmware
  "~/specs",  # what it must do
]
"""


@pytest.fixture()
def home(tmp_path: Path, monkeypatch) -> Path:
    """The home of the user, with the folders that the config file names."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in ("fw", "specs", "new"):
        (tmp_path / name).mkdir()
    return tmp_path.resolve()


def write(text: str) -> None:
    user_config_path().parent.mkdir(parents=True, exist_ok=True)
    user_config_path().write_text(text, encoding="utf-8")


def written() -> str:
    return user_config_path().read_text(encoding="utf-8")


class InMemory(ConfigFileList):
    """The list over a variable in place of a file."""

    def __init__(self, *names: str) -> None:
        self.names = list(names)
        super().__init__(lambda: self.names, self._take, lambda: None)

    def _take(self, names: list[str]) -> None:
        self.names = names


class TestTheFile:
    def test_it_is_a_watch_list(self) -> None:
        assert isinstance(bootstrap.build_watch_list(), WatchList)

    def test_a_change_keeps_the_comments_and_the_other_paths_as_written(
        self, home: Path
    ) -> None:
        write(WRITTEN)
        watch_list = bootstrap.build_watch_list()
        assert watch_list.trees() == [home / "fw", home / "specs"]
        assert watch_list.add(home / "new")
        assert watch_list.remove(home / "specs")
        assert watch_list.trees() == [home / "fw", home / "new"]
        kept = WRITTEN.partition('  "~/specs"')[0]
        assert written().startswith(kept)
        assert "what it must do" not in written()

    def test_the_first_path_makes_the_file(self, home: Path) -> None:
        assert bootstrap.build_watch_list().add(home / "fw")
        assert bootstrap.build_watch_list().trees() == [home / "fw"]

    def test_a_file_with_a_mistake_stays_as_it_is(self, home: Path) -> None:
        write("limit = [")
        with pytest.raises(ConfigError, match="Cannot parse"):
            bootstrap.build_watch_list().add(home / "fw")
        assert written() == "limit = ["

    @pytest.mark.parametrize("named", [False, True])
    def test_a_source_over_the_file_is_named_and_the_file_stays(
        self, home: Path, monkeypatch, named: bool
    ) -> None:
        """A write had no effect, and nothing said so."""
        write(WRITTEN)
        if named:
            above = home / "other.toml"
            above.write_text(f"watch_trees = ['{home / 'specs'}']\n")
            monkeypatch.setenv("ISH_CONFIG", str(above))
        else:
            monkeypatch.setenv("ISH_WATCH_TREES", str(home / "specs"))
        watch_list = bootstrap.build_watch_list()
        assert watch_list.trees() == [home / "specs"]
        source = str(home / "other.toml") if named else "ISH_WATCH_TREES"
        # One path is in the file alone, and the other one in the source alone.
        for change in (watch_list.add, watch_list.remove):
            for tree in ("fw", "specs"):
                with pytest.raises(ConfigError) as refused:
                    change(home / tree)
                assert str(refused.value).startswith(f"{source} sets watch_trees")
        assert written() == WRITTEN

    def test_a_file_of_a_tree_names_no_path(self, home: Path, monkeypatch) -> None:
        """The daemon reads each folder that the user file names."""
        (home / "fw" / "ish.toml").write_text('watch_trees = ["/other"]\n')
        monkeypatch.chdir(home / "fw")
        assert bootstrap.build_watch_list().trees() == []
        assert bootstrap.build_watch_list().add(Path("."))
        assert "/other" not in written()


class TestThePaths:
    def test_each_path_is_there_once(self, home: Path) -> None:
        found = InMemory("~/fw", str(home / "specs" / ".." / "fw"))
        assert found.trees() == [home / "fw"]
        assert not found.add(home / "fw")
        assert found.add(home / "new" / ".." / "specs")
        assert not found.add(home / "specs")
        assert found.names[2:] == [str(home / "specs")]

    def test_what_is_no_folder_is_refused(self, home: Path) -> None:
        file = home / "note.txt"
        file.write_text("no folder")
        found = InMemory()
        for path in (file, home / "gone"):
            with pytest.raises(NotADirectoryError) as refused:
                found.add(path)
            assert str(refused.value) == f"{path} is no folder."
        assert found.names == []

    def test_a_path_whose_folder_is_gone_can_go(self, home: Path) -> None:
        found = InMemory(str(home / "gone"), "~/fw")
        assert found.remove(home / "gone")
        assert not found.remove(home / "gone")
        assert found.names == ["~/fw"]

    @pytest.mark.skipif(os.name == "nt", reason="a link needs a right on Windows")
    def test_a_link_is_the_folder_that_it_leads_to(self, home: Path) -> None:
        (home / "link").symlink_to(home / "fw")
        found = InMemory("~/link")
        # The daemon asks the disk nothing, so a link stays a link for it.
        assert found.trees() == [home / "link"]
        assert not found.add(home / "fw")
        assert found.remove(home / "fw")
        assert found.names == []

    @pytest.mark.skipif(os.name == "nt", reason="a link needs a right on Windows")
    @pytest.mark.parametrize("asked", ["link", "fw"])
    def test_a_remove_takes_a_folder_and_each_link_to_it(
        self, home: Path, asked: str
    ) -> None:
        """One name stayed, so the daemon went on with the folder."""
        (home / "link").symlink_to(home / "fw")
        found = InMemory("~/link", "~/specs", "~/fw")
        assert found.remove(home / asked)
        assert found.names == ["~/specs"]

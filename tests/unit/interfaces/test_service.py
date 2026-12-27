"""Test the trees that ish daemon keeps as a service of the user."""

import time
from pathlib import Path

import pytest

from ish.interfaces import heartbeat
from ish.interfaces import service as services
from ish.settings import CONFIG_FILENAME, ConfigError


@pytest.fixture()
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    return tmp_path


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
            f"{tree}  ish-daemon 7, waiting, leaves an index as it is"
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
            "ish-daemon 7, waiting, last refresh 40 s ago"
        )
        assert services.describe(found[1], now).endswith("not kept current")
        assert services.kept([]) != []

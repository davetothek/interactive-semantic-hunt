"""Run the CLI on a project beside a tree on a server.

A file of the tree reads as the name of the tree and its path, in every
shape, and a path that names the tree searches it.
"""

from pathlib import Path

import pytest

from ish.interfaces.cli.main import main
from tests.unit.interfaces.tree_world import World, make_world


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    made = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(made.project)
    return made


def _run(world: World, *words: str) -> int:
    return main([*words, "--no-git", "--sources", world.entry])


def test_a_result_names_the_tree(world: World, capsys) -> None:
    assert _run(world, "watchdog", ".") == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(
        line.endswith("specs/docs/spec.py:1-2  function  watchdog") for line in lines
    )
    assert any("a/one.py:1-2" in line for line in lines)


def test_a_text_result_reads_the_server(world: World, capsys) -> None:
    assert _run(world, "watchdog", "specs", "--format", "text") == 0
    out = capsys.readouterr().out
    assert "    return 'reset'" in out
    assert "a/one.py" not in out


def test_a_path_in_the_tree_searches_that_place(world: World, capsys) -> None:
    assert _run(world, "watchdog", "specs/docs", "--format", "grep") == 0
    out = capsys.readouterr().out.splitlines()
    assert sorted(line.split(":")[0] for line in out) == [
        "specs/docs/guide.md",
        "specs/docs/spec.py",
    ]


def test_a_search_of_the_tree_asks_no_server(world: World, capsys) -> None:
    listed = world.source.listed
    assert _run(world, "watchdog", "specs") == 0
    assert world.source.listed == listed


def test_a_listing_of_the_tree_names_it(world: World, capsys) -> None:
    assert _run(world, "specs/docs") == 0
    out = capsys.readouterr().out
    assert "specs/docs/guide.md:1-3  document  Guide" in out


def test_a_place_in_no_tree_does_not_exist(world: World, caplog) -> None:
    assert _run(world, "watchdog", "other/docs") == 1
    assert "Path does not exist:" in caplog.text
    assert caplog.text.rstrip().endswith("other/docs")


class TestFolders:
    """Run the CLI on trees whose names put them in folders."""

    @pytest.fixture()
    def folders(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from tests.unit.interfaces.tree_world import make_folders

        made = make_folders(tmp_path, monkeypatch)
        monkeypatch.chdir(made.project)
        return made

    @staticmethod
    def _shown(folders, capsys, *words: str) -> list[str]:
        trees = ["--sources", *folders.settings.sources]
        assert main([*words, "--no-git", "--format", "grep", *trees]) == 0
        return sorted(
            line.split(":")[0] for line in capsys.readouterr().out.splitlines()
        )

    def test_a_folder_searches_every_tree_in_it(self, folders, capsys) -> None:
        assert self._shown(folders, capsys, "watchdog", "hwe/") == [
            "hwe/fw/fw.py",
            "hwe/specs/hwe_spec.md",
        ]

    def test_under_names_several_folders(self, folders, capsys) -> None:
        found = self._shown(
            folders, capsys, "watchdog", ".", "--under", "^/(hwe|sys)/specs/"
        )
        assert found == ["hwe/specs/hwe_spec.md", "sys/specs/sys_spec.md"]

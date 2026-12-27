"""Test ish watch and ish unwatch, on a terminal."""

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces import heartbeat
from ish.interfaces.cli import run
from ish.interfaces.cli.watch import FORGET, HOW_TO_START, NO_PATH
from ish.interfaces.service import TAKES_IT, watched
from ish.settings import user_config_path


@pytest.fixture()
def fw(tmp_path: Path) -> Path:
    tree = tmp_path.resolve() / "fw"
    tree.mkdir()
    return tree


@pytest.fixture()
def daemon_lock():
    """Hold the lock of the daemon, as one that runs does."""
    lock = bootstrap.build_daemon_lock()
    assert lock.take()
    yield lock
    lock.free()


@pytest.fixture()
def keeps(monkeypatch) -> Callable[[Path], None]:
    """Write the status file of a live daemon that keeps a path."""
    monkeypatch.setattr(heartbeat, "alive", lambda pid: True)

    def keep(tree: Path) -> None:
        status = heartbeat.Status(tree=tree, pid=7, updated=time.time())
        heartbeat.write(heartbeat.status_for(tree), status)

    return keep


class TestAChange:
    def test_with_no_daemon_it_says_how_to_start_one(self, fw: Path, capsys) -> None:
        assert run(["watch", str(fw)]) == 0
        said = capsys.readouterr().out
        assert said == f"Added to watch_trees: {fw}\n{HOW_TO_START}\n"
        assert watched() == [fw]
        assert run(["unwatch", str(fw)]) == 0
        assert capsys.readouterr().out == f"Removed from watch_trees: {fw}\n"
        assert watched() == []

    @pytest.mark.usefixtures("daemon_lock")
    def test_a_daemon_that_runs_takes_it(self, fw: Path, capsys) -> None:
        assert run(["watch", str(fw)]) == 0
        assert capsys.readouterr().out.splitlines()[1:] == [TAKES_IT]
        assert run(["watch", str(fw)]) == 0
        assert capsys.readouterr().out == f"watch_trees has it already: {fw}\n"
        # The daemon can build a deleted index again until it reads the list.
        assert run(["unwatch", str(fw)]) == 0
        assert capsys.readouterr().out.splitlines()[1:] == [TAKES_IT, FORGET]

    def test_a_path_that_is_no_folder_is_refused(self, fw: Path, capsys) -> None:
        gone = fw.parent / "gone"
        assert run(["watch", str(fw), str(gone)]) == 1
        said = capsys.readouterr()
        assert said.err == f"ish watch: {gone} is no folder.\n"
        # The path before it is a change of its own.
        assert said.out == f"Added to watch_trees: {fw}\n"
        assert watched() == [fw]

    def test_a_path_whose_folder_is_gone_can_still_go(self, fw: Path, capsys) -> None:
        run(["watch", str(fw)])
        fw.rmdir()
        capsys.readouterr()
        assert run(["watch"]) == 0
        said = capsys.readouterr().out
        assert said == f"{fw}  no folder is at this path now\n"
        assert run(["unwatch", str(fw)]) == 0
        assert watched() == []

    def test_a_path_that_is_not_in_the_list(self, fw: Path, capsys) -> None:
        assert run(["unwatch", str(fw)]) == 1
        assert capsys.readouterr().err == f"watch_trees does not have it: {fw}\n"

    def test_unwatch_needs_a_path(self) -> None:
        with pytest.raises(SystemExit) as stopped:
            run(["unwatch"])
        assert stopped.value.code == 2

    @pytest.mark.parametrize("words", [["watch"], ["unwatch"]])
    @pytest.mark.parametrize("has_it", [False, True])
    def test_a_variable_that_wins_is_named(
        self, fw: Path, capsys, monkeypatch, words: list[str], has_it: bool
    ) -> None:
        other = fw.parent / "other"
        other.mkdir()
        named = fw if has_it else other
        monkeypatch.setenv("ISH_WATCH_TREES", str(named))
        assert run([*words, str(fw)]) == 1
        said = capsys.readouterr().err
        assert said.startswith(f"ish {words[0]}: ISH_WATCH_TREES sets watch_trees")
        assert not user_config_path().exists()
        # The list is the one that the variable names.
        assert watched() == [named]

    def test_a_folder_inside_a_path_of_the_list_says_who_keeps_it(
        self, fw: Path, capsys
    ) -> None:
        inner = fw / "new"
        inner.mkdir()
        run(["watch", str(fw)])
        capsys.readouterr()
        assert run(["watch", str(inner)]) == 0
        said = capsys.readouterr().out.splitlines()
        assert said[0] == f"Added to watch_trees: {inner}"
        assert said[1].startswith(f"{fw} is in the list too")
        assert "builds no index of its own" in said[1]
        # The outer index holds no folder that git ignores.
        assert "unless git or an option leaves it out" in said[1]
        assert "A worktree of its repository gets its own index." in said[1]


class TestTheList:
    def test_an_empty_one_says_how_to_add_a_path(self, capsys) -> None:
        assert run(["watch"]) == 0
        assert capsys.readouterr() == (f"{NO_PATH}\n", "")

    def test_each_path_has_its_state(
        self, fw: Path, capsys, keeps: Callable[[Path], None]
    ) -> None:
        trees = [fw, fw / "inner", fw.parent / "specs"]
        for tree in trees[1:]:
            tree.mkdir()
        run(["watch", *map(str, trees)])
        capsys.readouterr()
        keeps(fw)
        assert run(["watch"]) == 0
        said = capsys.readouterr()
        assert said.out.splitlines() == [
            f"{fw}  ish-daemon 7, waiting",
            f"{fw / 'inner'}  inside {fw}, which ish-daemon keeps",
            f"{fw.parent / 'specs'}  not kept current",
        ]
        assert said.err == f"{HOW_TO_START}\n"

    @pytest.mark.usefixtures("daemon_lock")
    def test_with_a_daemon_it_says_no_way_to_start_one(self, fw: Path, capsys) -> None:
        run(["watch", str(fw)])
        capsys.readouterr()
        assert run(["watch"]) == 0
        assert capsys.readouterr().err == ""

    def test_the_old_option_says_what_to_write(self, fw: Path, capsys) -> None:
        """A file with serve_trees names no path, and the daemon keeps nothing."""
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text(f"serve_trees = ['{fw}']\n")
        assert run(["watch"]) == 0
        said = capsys.readouterr()
        assert "Ignore unknown option 'serve_trees' in" in said.err
        assert said.out == f"{NO_PATH}\n"

    def test_a_config_nobody_can_read_is_one_line(self, capsys) -> None:
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text("limit = [")
        assert run(["watch"]) == 1
        said = capsys.readouterr().err
        assert said.startswith("ish watch: Cannot parse") and said.count("\n") == 1


class TestControlCharacters:
    """A tree can have any name."""

    @pytest.mark.skipif("os.name == 'nt'", reason="Windows allows no such name")
    def test_each_line_that_names_a_tree(self, fw: Path, capsys) -> None:
        tree = fw / "odd\x1b[2J\nname"
        tree.mkdir()
        for words in (["watch", str(tree)], ["watch"], ["unwatch", str(tree)]):
            assert run(words) == 0
            first = capsys.readouterr().out.splitlines()[0]
            assert "odd[2J name" in first and first.isprintable()

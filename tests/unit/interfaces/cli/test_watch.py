"""Test ish watch and ish unwatch, on a terminal."""

from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.freshness import no_daemon
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.interfaces.cli import run
from ish.interfaces.cli.watch import FORGET, HOW_TO_START, NO_PATH
from ish.interfaces.daemon_control import NO_WORD, TAKES_IT, watched
from ish.settings import user_config_path
from tests.aged import daemon_of_the_test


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
        assert said == f"{fw}  Folder is gone\n"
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

    def test_each_path_has_the_state_that_the_daemon_gives(
        self, fw: Path, capsys, monkeypatch
    ) -> None:
        trees = [fw, fw / "inner", fw.parent / "specs", fw.parent / "new"]
        for tree in trees[1:]:
            tree.mkdir()
        run(["watch", *map(str, trees)])
        capsys.readouterr()
        daemon = daemon_of_the_test()
        daemon.runs()
        now = 1_800_000_000.0
        monkeypatch.setattr("ish.interfaces.cli.watch.time.time", lambda: now)
        broken = Problem(ProblemKind.LEFT, {"said": "A newer ish wrote it."})
        for state in (
            TreeState(fw, checked=now - 40),
            TreeState(trees[2], Phase.IDLE, problem=broken),
        ):
            daemon.says[state.tree] = state
        assert run(["watch"]) == 0
        said = capsys.readouterr()
        lines = dict(line.split("  ", 1) for line in said.out.splitlines())
        assert list(lines) == [str(tree) for tree in trees]
        assert "40 s ago" in lines[str(fw)]
        assert lines[str(fw / "inner")].endswith(f": {lines[str(fw)]}")
        assert "A newer ish wrote it." in lines[str(trees[2])]
        assert lines[str(trees[3])] == NO_WORD
        assert said.err == ""

    @pytest.mark.parametrize(
        ("absent", "said"),
        [
            (NoDaemon(Absence.NONE), HOW_TO_START),
            (NoDaemon(Absence.SILENT), no_daemon(NoDaemon(Absence.SILENT))),
        ],
        ids=["none", "silent"],
    )
    def test_with_no_answer_it_says_why_and_starts_no_daemon(
        self, fw: Path, capsys, absent: NoDaemon, said: str
    ) -> None:
        run(["watch", str(fw)])
        capsys.readouterr()
        daemon = daemon_of_the_test()
        daemon.absent = absent
        assert run(["watch"]) == 0
        assert capsys.readouterr() == (f"{fw}  {NO_WORD}\n", f"{said}\n")
        assert not daemon.starts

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

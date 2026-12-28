"""Verify that no program takes an index back from a newer one, over real stores.

A higher number in ``CHUNKING_VERSION`` or in the ``meta`` of an index stands
for the newer ish.
"""

import json
import logging
import os
import shlex
import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.adapters.vector_store._catalog import IndexCatalog
from ish.application import refresh as refresh_module
from ish.application.division import IndexLeft
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.ports.vector_store import (
    StoreTooNew,
    StoreTooOld,
    StoreUnreadable,
)
from ish.application.progress import LEFT, Progress
from ish.application.refresh import NotRefreshed
from ish.interfaces import doctor, heartbeat
from ish.interfaces.cli.main import main
from ish.interfaces.mcp.server import UNREAD_INDEX, IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.kept_paths import KeptPaths
from tests.local_daemon import another_process
from tests.paused_refresh import StubEmbedder
from tests.unit.application.fake_source import FakeSource
from tests.unit.packages import forget_packages

NEWER = str(int(bootstrap.CHUNKING_VERSION) + 1)


@pytest.fixture(autouse=True)
def stub(monkeypatch) -> None:
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: StubEmbedder())
    # Each reason shows once in a process, also over two tests.
    monkeypatch.setattr(refresh_module, "_LEFT_OUT", {})


def write(tree: Path, name: str) -> None:
    """Write a file with one function, which becomes one chunk."""
    tree.mkdir(exist_ok=True)
    (tree / f"{name}.py").write_text(f"def {name}():\n    return 1\n")


@pytest.fixture()
def tree(tmp_path) -> Path:
    """An indexed tree with the chunk ``first``."""
    root = tmp_path / "proj"
    write(root, "first")
    with Ish(root) as ish:
        assert ish.index() == 1
    return root


def index_of(tree: Path) -> Path:
    return bootstrap.catalog(Settings()).path_for(tree)


def held(tree: Path) -> list[tuple]:
    """Return every row of the index of *tree*, its meta included."""
    db = sqlite3.connect(index_of(tree))
    try:
        names = [
            str(name)
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        ]
        return [
            (name, *row)
            for name in sorted(names)
            for row in db.execute(f'SELECT * FROM "{name}"')
        ]
    finally:
        db.close()


def set_meta(tree: Path, key: str, value: str) -> None:
    """Write one row of the meta of the index of *tree*, as another ish does."""
    db = sqlite3.connect(index_of(tree))
    with db:
        db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
    db.close()


def newer_tables(tree: Path) -> None:
    """Change a table of the index of *tree*, as a newer ish does with its own."""
    db = sqlite3.connect(index_of(tree))
    db.execute("ALTER TABLE chunks RENAME COLUMN start_line TO first_line")
    db.close()
    set_meta(tree, "schema_version", "99")


def chunking_of(tree: Path) -> str:
    return next(row[2] for row in held(tree) if row[:2] == ("meta", "chunking"))


def names(results) -> set[str]:
    return {chunk.symbol for chunk, _score in results}


def too_new(*trees: Path) -> str:
    return str(StoreTooNew(", ".join(str(tree) for tree in trees)))


def too_old(tree: Path) -> str:
    return str(StoreTooOld(tree))


@pytest.fixture()
def divided(tree, monkeypatch) -> Path:
    """The tree as a newer ish divided it, and a file that the index misses."""
    with monkeypatch.context() as newer:
        newer.setattr(bootstrap, "CHUNKING_VERSION", NEWER)
        with Ish(tree) as ish:
            ish.index()
    assert chunking_of(tree).startswith(f"{NEWER}:")
    write(tree, "second")
    return tree


@pytest.fixture()
def written(tree) -> Path:
    """The tree with an index whose tables a newer ish wrote."""
    set_meta(tree, "schema_version", "99")
    return tree


def damage(tree: Path) -> str:
    """Damage the vectors of the index of *tree*, which an older ish wrote.

    Return the text that says so.
    """
    set_meta(tree, "schema_version", "3")
    path = index_of(tree)
    damage_vectors(path)
    return (
        f"The index {path} is damaged. Before you build it again, run: "
        f"ish --forget {shlex.quote(str(tree))} "
        "This also deletes each index of a folder below that tree."
    )


def older_tables(tree: Path) -> Path:
    """Give the index of *tree* the tables of an older ish, with its own vectors.

    Return the shared store that the vectors move to.
    """
    db = sqlite3.connect(index_of(tree))
    with db:
        (store,) = db.execute("SELECT value FROM meta WHERE key = 'shared'").fetchone()
        db.execute("DELETE FROM meta WHERE key = 'shared'")
        db.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
        db.execute(
            "CREATE TABLE vectors (content_hash TEXT, model_id TEXT, dim INTEGER, "
            "data BLOB, PRIMARY KEY (content_hash, model_id))"
        )
    db.execute("ATTACH DATABASE ? AS shared", (store,))
    with db:
        db.execute("INSERT INTO main.vectors SELECT * FROM shared.vectors")
    db.close()
    return Path(store)


def damage_vectors(path: Path) -> None:
    """Write over the first page of the table of vectors in the file *path*."""
    db = sqlite3.connect(path)
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    (size,) = db.execute("PRAGMA page_size").fetchone()
    (page,) = db.execute(
        "SELECT rootpage FROM sqlite_master WHERE name = 'vectors'"
    ).fetchone()
    db.close()
    data = bytearray(path.read_bytes())
    data[(page - 1) * size : (page - 1) * size + 100] = b"\xff" * 100
    path.write_bytes(data)


def told_of(tree: Path) -> str:
    return (
        f"A newer ish divided the files of {tree}. This ish leaves the index as it "
        f"is. Update ish, or run: ish index --reindex {tree}"
    )


class TestTheFilesThatANewerIshDivided:
    """An older ish read every file again, and the newer one then did the same."""

    def test_a_search_answers_from_the_index_and_changes_nothing(
        self, divided, caplog
    ) -> None:
        before = held(divided)
        with Ish(divided) as ish:
            assert names(ish.search("first")) == {"first"}
            assert ish.refresh() == 1
            assert names(ish.search("first")) == {"first"}
            reach = ish.reach()
        assert held(divided) == before
        # The front end shows the reach, so a session logs nothing beside it.
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        # The index answers, so the refresh did not fail.
        assert reach.note == reach.left == told_of(divided)
        assert (reach.failed, reach.gaps) == (None, None)

    def test_the_index_command_says_so_and_stops(self, divided, capsys) -> None:
        before = held(divided)
        assert main(["index", str(divided)]) == 1
        assert capsys.readouterr().err.count(told_of(divided)) == 1
        assert held(divided) == before

    def test_a_search_goes_on_after_a_refresh_that_must_not_run(
        self, divided, capsys
    ) -> None:
        assert main(["--refresh", "first", str(divided)]) == 0
        shown = capsys.readouterr()
        assert "first" in shown.out
        assert shown.err.count(told_of(divided)) == 1

    def test_a_marked_build_that_must_not_run_is_no_failed_refresh(
        self, divided
    ) -> None:
        """The Refresh of the window waits for another program, and then builds."""
        with Ish(divided) as ish:
            with pytest.raises(IndexLeft), ish.refresh_pending():
                ish.index()
            reach = ish.reach()
            assert (reach.left, reach.failed) == (told_of(divided), None)
            with pytest.raises(OSError, match="full"), ish.refresh_pending():
                raise OSError("disk full")
            reach = ish.reach()
            assert (reach.left, reach.failed) == (None, "disk full")

    def test_the_index_of_a_folder_names_the_whole_tree(self, divided) -> None:
        """The command of the text must reach the index that it is about."""
        (divided / "sub").mkdir()
        with Ish(divided / "sub") as ish, pytest.raises(IndexLeft) as left:
            ish.index()
        assert str(left.value) == told_of(divided)

    def test_many_rounds_of_a_server_warn_once(self, divided, caplog) -> None:
        before = held(divided)
        keeper = KeptPaths(divided)
        with caplog.at_level(logging.INFO, logger="ish"):
            assert [keeper.refresh() for _ in range(3)] == [False] * 3
        said = [r.levelno for r in caplog.records if r.message == told_of(divided)]
        assert said == [logging.WARNING, logging.INFO, logging.INFO]
        status = keeper.status()
        assert status.incomplete
        # The rounds of this server are no check of it.
        catalog = bootstrap.catalog(Settings())
        assert status.last_finished == catalog.checked(catalog.path_for(divided))
        assert held(divided) == before

    def test_a_person_who_asks_takes_it(self, divided, capsys) -> None:
        assert main(["index", "--reindex", str(divided)]) == 0
        assert chunking_of(divided).startswith(f"{bootstrap.CHUNKING_VERSION}:")
        assert "2 chunks" in capsys.readouterr().err

    def test_a_refresh_after_that_says_it_again_when_it_comes_back(
        self, divided, monkeypatch
    ) -> None:
        with Ish(divided) as ish:
            ish.refresh()
            assert ish.reach().note == told_of(divided)
        with monkeypatch.context() as newer:
            newer.setattr(bootstrap, "CHUNKING_VERSION", NEWER)
            with Ish(divided) as ish:
                assert ish.refresh() == 2
                assert ish.reach().note is None
        with Ish(divided) as ish:
            ish.refresh()
            assert ish.reach().note == told_of(divided)

    def test_a_refresh_of_a_folder_ends_the_reason_of_the_whole_index(
        self, divided, monkeypatch
    ) -> None:
        """The reason is about the index above, so its next return shows again."""
        (divided / "sub").mkdir()
        with Ish(divided / "sub") as ish:
            ish.refresh()
            assert ish.reach().left == told_of(divided)
        with monkeypatch.context() as newer:
            newer.setattr(bootstrap, "CHUNKING_VERSION", NEWER)
            with Ish(divided / "sub") as ish:
                ish.refresh()
                assert ish.reach().left is None
        with Ish(divided / "sub") as ish:
            ish.refresh()
            assert ish.reach().left == told_of(divided)

    def test_the_folders_of_one_index_say_so_and_log_nothing(
        self, divided, caplog
    ) -> None:
        """Each folder gave a warning again in a server of tools."""
        for name in ("x", "y"):
            (divided / name).mkdir()
            with Ish(divided / name) as ish:
                ish.refresh()
                assert ish.reach().left == told_of(divided)
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []

    def test_a_tree_on_a_server_names_the_command_that_asks_the_server(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        """Only a refresh reads such a tree, so ``ish index`` cannot take it."""
        source = FakeSource({"spec.md": b"# Watchdog\n\nIt resets the board.\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        settings = of_the_user(Settings(sources=(f"hwe/specs={source.url}",)))
        project = tmp_path / "proj"
        project.mkdir()
        bootstrap.refresh_indexes(settings, project, create=True)
        stored = {entry.tree for entry in bootstrap.catalog(settings).entries()}
        (tree,) = stored - {project}
        _version, options = chunking_of(tree).split(":", 1)
        set_meta(tree, "chunking", f"{NEWER}:{options}")
        caplog.clear()
        bootstrap.refresh_indexes(settings, project)
        (text,) = [r.message for r in caplog.records if "divided" in r.message]
        assert text.endswith(f"or run: ish --refresh --reindex {tree}")


class TestAServerThatLeavesTheIndex:
    """The client of a newer ish left each refresh to a server that made none."""

    @pytest.fixture()
    def older(self, divided, monkeypatch) -> KeptPaths:
        """A live server of this ish, which another program asks as a newer one."""
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        keeper = KeptPaths(divided)
        with another_process():
            assert keeper.refresh() is False
        monkeypatch.setattr(bootstrap, "CHUNKING_VERSION", NEWER)
        return keeper

    @pytest.mark.parametrize("folder", ["", "sub"])
    def test_a_newer_client_refreshes_the_index(self, divided, older, folder) -> None:
        (divided / "sub").mkdir()
        with Ish(divided / folder) as ish:
            assert ish.kept_by() is None
            assert ish.keepers().unkept
            # The refresh of a folder is one of its owner.
            assert ish.index() == 2
        with Ish(divided) as ish:
            assert names(ish.search("second")) == {"first", "second"}

    def test_a_client_of_the_same_release_says_why(
        self, divided, older, monkeypatch, capsys
    ) -> None:
        """It ended with exit 0, and named the server that keeps the tree."""
        monkeypatch.setattr(bootstrap, "CHUNKING_VERSION", str(int(NEWER) - 1))
        assert main(["index", str(divided)]) == 1
        assert told_of(divided) in capsys.readouterr().err

    def test_the_status_says_so_before_an_earlier_tree_embeds(
        self, tmp_path, divided, monkeypatch
    ) -> None:
        """A client left the index to the server until the round reached it."""
        write(tmp_path / "earlier", "one")
        seen = []

        class Embeds(StubEmbedder):
            def embed_documents(self, texts):
                seen.append(keeper.status())
                return super().embed_documents(texts)

        with Ish(tmp_path / "earlier") as ish:
            ish.index()
        write(tmp_path / "earlier", "two")
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Embeds())
        keeper = KeptPaths(tmp_path)
        assert keeper.refresh() is False
        assert seen[0] is not None and seen[0].left == {divided: told_of(divided)}

    def test_the_next_round_names_an_index_that_a_newer_ish_took_after_its_visit(
        self, tmp_path, tree, monkeypatch
    ) -> None:
        """The status is right after each round of the index."""
        later = tmp_path / "zzz"
        write(later, "one")
        with Ish(later) as ish:
            ish.index()
        write(later, "two")

        class Embeds(StubEmbedder):
            def embed_documents(self, texts):
                # The round visited the first tree, and works on the second.
                options = chunking_of(tree).partition(":")[2]
                set_meta(tree, "chunking", f"{NEWER}:{options}")
                return super().embed_documents(texts)

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Embeds())
        keeper = KeptPaths(tmp_path)
        assert keeper.refresh() is True
        assert keeper.refresh() is False
        assert keeper.status().left == {tree: told_of(tree)}

    @pytest.mark.parametrize("newer", ["divided", "written"])
    def test_a_server_says_so_as_it_starts(self, request, tmp_path, newer) -> None:
        """The first round of a second tree waits for the round of the first."""
        tree = request.getfixturevalue(newer)
        why = told_of(tree) if newer == "divided" else too_new(tree)
        keeper = KeptPaths(tmp_path)
        keeper.plan()
        try:
            status = keeper.status()
        finally:
            keeper.close()
        assert status is not None and status.left == {tree: why}

    def test_a_server_of_a_folder_names_the_index_above_it(
        self, divided, monkeypatch
    ) -> None:
        """The refresh of the folder visits that index, and must not write it."""
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        (divided / "sub").mkdir()
        keeper = KeptPaths(divided / "sub")
        keeper.plan()
        try:
            assert keeper.status().left == {divided: told_of(divided)}
            monkeypatch.setattr(bootstrap, "CHUNKING_VERSION", NEWER)
            with Ish(divided / "sub") as ish:
                assert ish.kept_by() is None
                assert ish.kept_by(leaving=True) is not None
                assert ish.keepers().unkept == [divided]
        finally:
            keeper.close()

    def test_a_config_that_nobody_can_read_hides_no_other_index(
        self, tmp_path, divided
    ) -> None:
        broken = tmp_path / "broken"
        write(broken, "one")
        with Ish(broken) as ish:
            ish.index()
        (broken / ".ish").mkdir()
        (broken / ".ish" / "config.toml").write_text("limit = [")
        keeper = KeptPaths(tmp_path)
        assert keeper.refresh() is False
        assert keeper.status().left == {divided: told_of(divided)}

    def test_a_look_that_fails_stops_no_server(
        self, divided, monkeypatch, caplog
    ) -> None:
        """The visit of the index still finds the reason."""

        def fail(*_given) -> None:
            raise OSError("no such disk")

        monkeypatch.setattr(bootstrap, "indexes_to_leave", fail)
        keeper = KeptPaths(divided)
        with caplog.at_level(logging.INFO, logger="ish"):
            assert keeper.refresh() is False
        assert keeper.status().left == {divided: told_of(divided)}
        assert "no such disk" in caplog.text

    def test_a_second_tree_of_the_repository_keeps_no_index_that_the_first_leaves(
        self, tmp_path, divided, monkeypatch
    ) -> None:
        """Each server of a repository reaches every index of it."""
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        write(tmp_path / "other", "alone")
        keepers = [
            KeptPaths(divided),
            KeptPaths(tmp_path / "other"),
        ]
        assert [keeper.refresh() for keeper in keepers] == [False, False]
        monkeypatch.setattr(bootstrap, "CHUNKING_VERSION", NEWER)
        with Ish(divided) as ish:
            assert ish.kept_by() is None
            assert ish.refresh() == 2
        # A server of the newer ish keeps the index again.
        for keeper in keepers:
            keeper.refresh()
        with Ish(divided) as ish:
            assert ish.kept_by() is not None

    def test_the_catalog_is_read_once_for_all_trees(
        self, tmp_path, divided, older, monkeypatch
    ) -> None:
        """A search of a parent read each index once more for each index."""
        for name in ("one", "two", "three"):
            write(tmp_path / name, name)
            with Ish(tmp_path / name) as ish:
                ish.index()
        status = replace(older.status(), tree=tmp_path)
        heartbeat.write(heartbeat.status_for(tmp_path), status)
        listed = []
        entries = IndexCatalog.entries

        def counted(catalog: IndexCatalog):
            listed.append(1)
            return entries(catalog)

        monkeypatch.setattr(IndexCatalog, "entries", counted)
        with Ish(tmp_path) as ish:
            found = ish.keepers()
            assert found.unkept == [divided]
            assert len(found.kept) == 3
            assert len(listed) == 1

    def test_a_server_that_takes_the_index_again_keeps_it(self, divided, older) -> None:
        """The server is of the newer ish after an update and a restart."""
        assert older.refresh() is True
        with Ish(divided) as ish:
            assert ish.kept_by() is not None

    def test_the_build_of_a_parent_names_what_the_daemon_leaves(
        self, tmp_path, divided, capsys
    ) -> None:
        assert main(["index", str(tmp_path)]) == 1
        assert capsys.readouterr().err.count(told_of(divided)) == 1
        write(tmp_path / "other", "alone")
        with Ish(tmp_path / "other") as ish:
            ish.index()
        assert main(["index", str(tmp_path)]) == 0
        assert capsys.readouterr().err.count(told_of(divided)) == 1
        assert main(["index", str(divided)]) == 1

    def test_the_doctor_names_the_reason_and_the_restart(
        self, divided, monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_WATCH_TREES", str(divided))
        problem = Problem(ProblemKind.LEFT, {"said": told_of(divided)})
        said = (TreeState(divided, problem=problem),)
        here = Path("/ish")
        state = DaemonState("1", 7, here, 0.0, "person", here, None, said)
        (check,) = doctor.check_trees(doctor.Asked(state), Settings())
        assert check.level == doctor.WARN
        assert told_of(divided) in check.detail
        assert check.fix is not None and "ish daemon restart" in check.fix


class TestAnIndexThatNeedsAPackage:
    """Two installs of one release added and removed the files of a package in turn."""

    @pytest.fixture()
    def both(self, tmp_path, packages, monkeypatch) -> Path:
        """An index with a file of a package, read by an ish without the package."""
        packages.install_wiki()
        of_the_user(Settings(extensions=("ish-wiki",)))
        root = tmp_path / "proj"
        write(root, "first")
        (root / "page.wiki").write_text("Watchdog\n")
        with Ish(root) as ish:
            assert ish.index() == 2
        for entry in packages.directory.glob("*.dist-info"):
            for part in entry.iterdir():
                part.unlink()
            entry.rmdir()
        forget_packages()
        write(root, "second")
        return root

    def test_the_index_keeps_the_files_of_the_package(self, both) -> None:
        before = held(both)
        with Ish(both) as ish:
            ish.refresh()
            assert names(ish.search("page")) == {"first", "page"}
            text = ish.reach().left
        assert held(both) == before
        assert text is not None and "Install" in text
        assert "no parser of the package ish-wiki" in text
        assert str(both) in text

    def test_reindex_does_not_take_it(self, both, capsys) -> None:
        before = held(both)
        assert main(["index", "--reindex", str(both)]) == 1
        assert "Install ish-wiki beside this ish" in capsys.readouterr().err
        assert held(both) == before

    def test_a_tree_that_never_used_the_package_refreshes(self, both, tmp_path) -> None:
        """One package that is not here must not stop every index of the user."""
        other = tmp_path / "other"
        write(other, "alone")
        with Ish(other) as ish:
            assert ish.index() == 1
        write(other, "more")
        with Ish(other) as ish:
            assert ish.refresh() == 2

    def test_a_package_that_the_person_removed_takes_its_files_along(
        self, both
    ) -> None:
        of_the_user(Settings())
        with Ish(both) as ish:
            assert ish.refresh() == 2
            assert names(ish.search("page")) == {"first", "second"}


class TestTheTablesThatANewerIshWrote:
    """An older ish dropped every table of such an index when it opened it."""

    @pytest.mark.parametrize("option", ["index", "reindex", "search", "refresh"])
    def test_each_command_says_one_line_and_changes_nothing(
        self, written, option, capsys
    ) -> None:
        before = held(written)
        line = {
            "index": ["index", str(written)],
            "reindex": ["index", "--reindex", str(written)],
            "search": ["first", str(written)],
            "refresh": ["--refresh", "first", str(written)],
        }[option]
        assert main(line) == 1
        shown = capsys.readouterr()
        assert shown.out == ""
        assert too_new(written) in shown.err
        assert held(written) == before

    def test_a_refresh_and_its_search_say_one_line(self, written, capsys) -> None:
        """The refresh warned, and the search gave the same text as an error."""
        assert main(["--refresh", "first", str(written)]) == 1
        assert capsys.readouterr().err.count(too_new(written)) == 1

    def test_the_other_indexes_of_a_search_still_answer(
        self, tmp_path, written, capsys, caplog
    ) -> None:
        other = tmp_path / "other"
        write(other, "alone")
        with Ish(other) as ish:
            ish.index()
        assert main(["alone", str(tmp_path)]) == 0
        shown = capsys.readouterr()
        assert "alone" in shown.out
        assert shown.err.count(too_new(written)) == 1
        with Ish(tmp_path) as ish:
            assert names(ish.search("alone")) == {"alone"}
            reach = ish.reach()
        assert reach.unread == reach.gaps == reach.note == too_new(written)

    def test_an_open_session_stops_before_it_writes(self, tree) -> None:
        """A newer ish makes its tables in the file that the session holds open."""
        with Ish(tree) as ish:
            assert ish.refresh() == 1
            set_meta(tree, "schema_version", "99")
            write(tree, "second")
            before = held(tree)
            with pytest.raises(StoreTooNew):
                ish.refresh()
            assert held(tree) == before
            with pytest.raises(StoreTooNew):
                ish.held()

    def test_an_open_session_of_the_tree_says_so_in_each_read(self, tree) -> None:
        """A search gave "no such column" from then on, also after a refresh."""
        with Ish(tree) as ish:
            assert names(ish.search("first")) == {"first"}
            newer_tables(tree)
            for read in (
                lambda: ish.search("first"),
                lambda: ish.chunks(),
                lambda: ish.held(),
                lambda: ish.status(),
                lambda: ish.entries("types"),
            ):
                with pytest.raises(StoreTooNew):
                    read()
            assert ish.reach().unread == too_new(tree)

    def test_an_open_session_of_a_parent_goes_on_with_the_others(
        self, tmp_path, tree, caplog
    ) -> None:
        other = tmp_path / "other"
        write(other, "alone")
        with Ish(other) as ish:
            ish.index()
        with Ish(tmp_path) as ish:
            assert names(ish.search("alone")) == {"alone", "first"}
            assert ish.reach().unread is None
            newer_tables(tree)
            # Ask before any search, which would open the indexes again.
            assert ish.reach().unread == too_new(tree)
            assert names(ish.search("alone")) == {"alone"}
            assert names(ish.search("alone")) == {"alone"}
            assert ish.held() == 1
            assert caplog.text.count(too_new(tree)) == 1
            # And the note goes with the index.
            assert main(["--forget", str(tree)]) == 0
            assert ish.reach().unread is None

    def test_a_newer_index_that_appears_is_named_before_a_search(
        self, tmp_path, tree
    ) -> None:
        other = tmp_path / "other"
        with Ish(tmp_path) as ish:
            assert names(ish.search("first")) == {"first"}
            write(other, "alone")
            with Ish(other) as beside:
                beside.index()
            set_meta(other, "schema_version", "99")
            assert ish.reach().unread == too_new(other)
            assert main(["--forget", str(other)]) == 0
            assert ish.reach().unread is None

    def test_a_build_beside_an_answer_still_fails(self, tmp_path, tree) -> None:
        """The session read the source beside the tree, and the build said nothing."""
        notes = tmp_path / "notes"
        write(notes, "noted")
        settings = of_the_user(Settings(sources=(f"notes={notes}",)))
        with Ish(notes, settings=settings) as ish:
            ish.index()
        set_meta(tree, "schema_version", "99")
        before = held(tree)
        with Ish(tree, settings=settings) as ish:
            assert names(ish.search("noted")) == {"noted"}
            with pytest.raises(StoreTooNew):
                ish.index()
            assert names(ish.search("noted")) == {"noted"}
        assert held(tree) == before

    def test_a_server_goes_on_with_its_other_trees(
        self, tmp_path, written, caplog
    ) -> None:
        other = tmp_path / "other"
        write(other, "alone")
        with Ish(other) as ish:
            ish.index()
        write(other, "more")
        caplog.clear()
        steps: list[Progress] = []
        for _round in range(2):
            bootstrap.refresh_indexes(Settings(), tmp_path, on_progress=steps.append)
        left = {(s.tree, s.stage) for s in steps if s.left_out}
        assert left == {(written, LEFT)}
        assert caplog.text.count(too_new(written)) == 1
        with Ish(other) as ish:
            assert ish.held() == 2

    def test_an_index_in_memory_asks_nothing(self, written) -> None:
        with Ish(written, settings=Settings(no_cache=True)) as ish:
            assert names(ish.search("first")) == {"first"}
            assert ish.reach().unread is None

    def test_the_person_can_forget_it(self, written, capsys) -> None:
        """This is the one way back, and the docs name it."""
        assert main(["--forget", str(written)]) == 0
        assert main(["index", str(written)]) == 0

    def test_a_sweep_stops(self, written, capsys) -> None:
        before = held(written)
        assert main(["--sweep", str(written)]) == 1
        assert too_new(written) in capsys.readouterr().err
        assert held(written) == before


class TestAnIndexThatIsDamaged:
    """One such index stopped each search of the folder above it, for good."""

    @pytest.fixture()
    def beside(self, tmp_path, tree) -> Path:
        """An indexed tree beside the one that a test damages."""
        other = tmp_path / "other"
        write(other, "alone")
        with Ish(other) as ish:
            ish.index()
        return other

    @pytest.mark.parametrize("options", [[], ["--refresh"]])
    def test_the_other_indexes_of_a_search_still_answer(
        self, tmp_path, tree, beside, capsys, options
    ) -> None:
        """A reader sees the older tables, and the refresh the damage."""
        text = damage(tree)
        before = index_of(tree).read_bytes()
        assert main([*options, "alone", str(tmp_path)]) == 0
        shown = capsys.readouterr()
        assert "alone" in shown.out
        assert shown.err.count(text) == (1 if options else 0)
        assert shown.err.count(too_old(tree)) == 1
        with Ish(tmp_path) as ish:
            assert names(ish.search("alone")) == {"alone"}
            assert ish.reach().unread == ish.reach().gaps == too_old(tree)
        assert index_of(tree).read_bytes() == before

    @pytest.mark.parametrize(
        "line", [["index"], ["index", "--reindex"], ["first"], ["--sweep"]]
    )
    def test_each_command_of_the_tree_says_one_line(self, tree, line, capsys) -> None:
        text = damage(tree)
        problem = Problem(ProblemKind.OTHER, {"said": text})
        bootstrap.build_daemon().says[tree] = TreeState(tree, problem=problem)
        assert main([*line, str(tree)]) == 1
        shown = capsys.readouterr()
        assert shown.out == ""
        assert shown.err.count(text) == 1
        assert "Traceback" not in shown.err

    def test_a_build_of_a_folder_below_it_says_so(self, tree, capsys) -> None:
        write(tree / "sub", "second")
        text = damage(tree)
        assert main(["index", str(tree / "sub")]) == 1
        assert text in capsys.readouterr().err

    def test_the_command_that_the_text_names_ends_it(self, tmp_path, capsys) -> None:
        """A shell read a path with a space as two."""
        tree = tmp_path / "my proj"
        write(tree, "first")
        with Ish(tree) as ish:
            ish.index()
        damage(tree)
        with Ish(tree) as own, pytest.raises(NotRefreshed) as raised:
            own.index()
        with Ish(tmp_path) as ish:
            with pytest.raises(StoreTooOld):
                ish.unread()
            command = str(raised.value).partition("run: ")[2].partition(" This")[0]
            assert main(shlex.split(command)[1:]) == 0
            assert main(["index", str(tree)]) == 0
            assert ish.unread() is None
            assert names(ish.search("first")) == {"first"}

    @pytest.mark.parametrize("why", ["newer", "damaged"])
    def test_the_sessions_of_the_tree_with_a_good_source_warn_once(
        self, tree, beside, caplog, why
    ) -> None:
        """Each refresh that wrote nothing cleared what the open had warned of."""
        settings = of_the_user(Settings(sources=(f"other={beside}",)))
        if why == "damaged":
            text = damage(tree)
        else:
            set_meta(tree, "schema_version", "99")
            text = too_new(tree)
        for _session in range(2):
            with Ish(tree, settings=settings) as ish:
                ish.refresh()
                assert names(ish.search("alone")) == {"alone"}
                assert text in str(ish.reach().notice)
        said = too_old(tree) if why == "damaged" else text
        assert caplog.text.count(said) == 1

    @pytest.mark.parametrize("why", ["newer", "damaged"])
    def test_the_stamp_moves_with_the_index_and_not_with_a_failed_open(
        self, tree, why
    ) -> None:
        """The window opens the index again only once the stamp moves."""
        if why == "damaged":
            damage(tree)
        else:
            set_meta(tree, "schema_version", "99")
        with Ish(tree) as ish:
            before = ish.index_stamp()
            for _read in range(2):
                with pytest.raises(StoreUnreadable):
                    ish.held()
            assert ish.index_stamp() == before
            # A newer ish that writes to its index makes it no other one.
            os.utime(index_of(tree), ns=(1, 1))
            assert (ish.index_stamp() == before) == (why == "newer")
            ish.forget()
            gone = ish.index_stamp()
            with Ish(tree) as other:
                other.index()
            assert len({before, gone, ish.index_stamp()}) == 3

    def test_the_doctor_names_no_refresh(self, tree) -> None:
        """A reader sees the older tables. The daemon says that they are damaged."""
        damage(tree)
        with Ish(tree) as ish:
            assert doctor.check_index(tree, ish) == [
                doctor.Check("Index", doctor.FAIL, too_old(tree))
            ]

    @pytest.mark.parametrize("why", ["newer", "older"])
    def test_the_doctor_names_it_beside_an_index_that_answers(
        self, tmp_path, tree, beside, why
    ) -> None:
        """The other index gave an OK, and no line named this one."""
        if why == "older":
            set_meta(tree, "schema_version", "4")
            text = too_old(tree)
        else:
            set_meta(tree, "schema_version", "99")
            text = too_new(tree)
        with Ish(tmp_path) as ish:
            checks = doctor.check_index(tmp_path, ish)
        assert checks == [
            doctor.Check("Index", doctor.FAIL, text),
            doctor.Check("Index", doctor.OK, f"{tmp_path}: 1 chunks in 1 files."),
        ]

    def test_a_reply_carries_the_note(self, tmp_path, tree, beside) -> None:
        damage(tree)
        text = too_old(tree)
        for over_http in (False, True):
            tools = IshTools(Settings(refresh_seconds=0), tmp_path, over_http=over_http)
            try:
                reply = tools.search({"query": "alone"})
            finally:
                tools.close()
            assert "alone" in str(reply)
            assert reply.meta["note"] == (UNREAD_INDEX if over_http else text)

    def test_the_tools_of_the_tree_itself_say_so(self, tree, caplog) -> None:
        text = damage(tree)
        tools = IshTools(Settings(refresh_seconds=0), tree)
        try:
            assert json.loads(tools.about({}))["here"]["error"] == text
            assert json.loads(tools.index_exists({})) == {"exists": True, "chunks": 0}
            tools._watched[tree] = None
            for _round in range(3):
                tools._refresh_once(tree)
        finally:
            tools._watched.clear()
            tools.close()
        assert caplog.text.count(text) == 1

    def test_over_http_no_reply_names_the_index_file(self, tree) -> None:
        damage(tree)
        tools = IshTools(Settings(refresh_seconds=0), tree, over_http=True)
        try:
            assert json.loads(tools.about({}))["here"]["error"] == UNREAD_INDEX
        finally:
            tools.close()


class TestAnOpenSessionDuringARepair:
    """A session that left an index out never read it again after the repair."""

    @pytest.fixture(autouse=True)
    def reused(self, monkeypatch) -> None:
        """Give each new file the inode of the old one, which a system can do."""
        stamp = IndexCatalog.stamp
        monkeypatch.setattr(
            IndexCatalog,
            "stamp",
            lambda self: frozenset(name.rpartition(":")[0] for name in stamp(self)),
        )

    @pytest.fixture()
    def parent(self, tmp_path) -> Path:
        """A folder with two indexed repositories, ``one`` and ``two``."""
        folder = tmp_path / "both"
        folder.mkdir()
        for name in ("one", "two"):
            write(folder / name, name)
            subprocess.run(["git", "init", "-q", str(folder / name)], check=True)
            with Ish(folder / name) as ish:
                assert ish.index() == 1
        return folder

    @staticmethod
    def unreadable(tree: Path, why: str) -> Path:
        """Make the index of *tree* one that this ish cannot read, for *why*.

        Return the shared store of the tree.
        """
        store = older_tables(tree)
        if why == "damaged":
            damage(tree)
        elif why == "newer":
            newer_tables(tree)
        else:
            damage_vectors(store)
        return store

    @pytest.mark.parametrize("held", [False, True], ids=["closed", "held"])
    @pytest.mark.parametrize("why", ["damaged", "newer", "shared"])
    def test_the_session_of_the_parent_reads_the_index_again(
        self, parent, why, held
    ) -> None:
        """With *held*, the program that repairs the index keeps it open.

        Its change then waits in the WAL file, and the index file stays.
        """
        tree = parent / "one"
        store = self.unreadable(tree, why)
        with Ish(parent) as ish:
            for _read in range(2):
                assert names(ish.search("one")) == {"two"}
                assert ish.reach().unread
            if why == "shared":
                for file in store.parent.glob(f"{store.name}*"):
                    file.unlink()
            else:
                assert main(["--forget", str(tree)]) == 0
            with Ish(tree) as child:
                assert child.index() == 1
                if held:
                    assert names(ish.search("one")) == {"one", "two"}
            assert names(ish.search("one")) == {"one", "two"}
            assert ish.reach().unread is None

    @pytest.mark.parametrize("why", ["damaged", "newer", "shared"])
    def test_an_index_that_stays_as_it_is_opens_nothing_again(
        self, parent, why, caplog
    ) -> None:
        """Each open of the indexes keeps the old ones open for other threads."""
        tree = parent / "one"
        self.unreadable(tree, why)
        with (
            caplog.at_level(logging.INFO, logger="ish"),
            Ish(parent) as ish,
        ):
            for turn in range(3):
                assert names(ish.search("one")) == {"two"}
                if why == "newer":
                    # The newer ish refreshes its index.
                    set_meta(tree, "generation", str(100 + turn))
                    os.utime(index_of(tree), ns=(turn, turn))
        assert "Opening them again" not in caplog.text

    @pytest.mark.parametrize("why", ["damaged", "newer"])
    def test_a_link_in_the_place_of_the_tree_opens_nothing_again(
        self, parent, why, caplog, tmp_path
    ) -> None:
        """The path of the tree then named another index file, which is not there.

        Each search opened every index again, until no descriptor was left.
        """
        tree = parent / "one"
        self.unreadable(tree, why)
        tree.rename(tmp_path / "moved")
        try:
            tree.symlink_to(tmp_path / "moved", target_is_directory=True)
        except OSError:
            pytest.skip("this system makes no link")
        with (
            caplog.at_level(logging.INFO, logger="ish"),
            Ish(parent) as ish,
        ):
            for _turn in range(3):
                assert names(ish.search("two")) == {"two"}
                assert ish.reach().unread
        assert "Opening them again" not in caplog.text

    def test_a_reach_says_when_no_index_of_the_tree_is_left(self, parent) -> None:
        """The chunks of a source then read as those of the tree."""
        notes = parent.parent / "notes"
        write(notes, "noted")
        settings = of_the_user(Settings(sources=(f"notes={notes}",)))
        with Ish(notes, settings=settings) as ish:
            ish.index()

        def own_unread(path: Path) -> bool:
            with Ish(path, settings=settings) as ish:
                ish.unread()
                return ish.reach().own_unread

        assert not own_unread(parent)
        newer_tables(parent / "one")
        assert own_unread(parent / "one")
        assert not own_unread(parent)
        self.unreadable(parent / "two", "damaged")
        assert own_unread(parent)
        with Ish(notes, settings=settings) as ish:
            ish.forget()
        write(parent.parent / "bare", "bare")
        with Ish(notes, settings=settings) as ish:
            ish.index()
        newer_tables(notes)
        with Ish(parent.parent / "bare", settings=settings) as ish:
            assert not ish.reach().own_unread


class TestTheServerOfTools:
    @pytest.fixture()
    def beside(self, tmp_path, written) -> Path:
        """A folder with the index of the newer ish and one of this ish."""
        write(tmp_path / "other", "alone")
        with Ish(tmp_path / "other") as ish:
            ish.index()
        return tmp_path

    def test_a_reply_of_the_other_indexes_carries_the_note(
        self, beside, written
    ) -> None:
        tools = IshTools(Settings(refresh_seconds=0), beside)
        try:
            reply = tools.search({"query": "alone"})
            assert reply.meta["note"] == too_new(written)
            assert "alone" in str(reply)
            assert f"left out : {too_new(written)}\n" in tools.index_status({})
            about = json.loads(tools.about({}))["here"]
            assert (about["chunks"], about["note"]) == (1, too_new(written))
        finally:
            tools.close()

    def test_over_http_no_reply_names_the_tree(self, beside, written) -> None:
        tools = IshTools(Settings(refresh_seconds=0), beside, over_http=True)
        try:
            reply = tools.search({"query": "alone"})
            assert reply.meta["note"] == UNREAD_INDEX
            assert UNREAD_INDEX in tools.index_status({})
        finally:
            tools.close()

    def test_about_still_answers_for_the_servers(self, written) -> None:
        tools = IshTools(Settings(refresh_seconds=0), written)
        try:
            here = json.loads(tools.about({}))["here"]
            assert here == {"path": str(written), "error": too_new(written)}
            with pytest.raises(StoreTooNew):
                tools.search({"query": "first"})
        finally:
            tools.close()

    def test_an_editor_builds_no_second_index(self, written) -> None:
        """An editor offers to build an index where none exists."""
        tools = IshTools(Settings(refresh_seconds=0), written)
        try:
            assert json.loads(tools.index_exists({})) == {"exists": True, "chunks": 0}
        finally:
            tools.close()

    def test_the_rounds_of_a_watch_warn_once(self, written, caplog) -> None:
        tools = IshTools(Settings(refresh_seconds=0), written)
        try:
            tools._session_for(written)
            tools._watched[written] = None
            for _round in range(3):
                tools._refresh_once(written)
        finally:
            tools._watched.clear()
            tools.close()
        assert caplog.text.count(too_new(written)) == 1


class TestTheDoctor:
    def test_the_index_check_names_the_update(self, written) -> None:
        with Ish(written) as ish:
            (check,) = doctor.check_index(written, ish)
        assert check == doctor.Check(
            "Index", doctor.FAIL, too_new(written), "Run: ish update"
        )

    def test_the_check_of_a_watched_tree_goes_on(self, written, monkeypatch) -> None:
        monkeypatch.setenv("ISH_WATCH_TREES", str(written))
        absent = NoDaemon(Absence.NONE)
        (check,) = doctor.check_trees(doctor.Asked(absent=absent), Settings())
        assert check == doctor.Check(
            "Tree", doctor.FAIL, too_new(written), "Run: ish update"
        )

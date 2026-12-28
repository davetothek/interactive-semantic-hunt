"""Verify a search that only reads: of a parent, and where nobody may write."""

import gc
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.vector_store.sqlite import (
    MATRIX_SUFFIX,
    MATRIX_SUFFIXES,
    SqliteVectorStore,
)
from ish.application import refresh as refresh_module
from ish.application.ports.vector_store import StoreTooOld, StoreUnwritable
from ish.interfaces.cli.main import main
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.paused_refresh import ROOT, StubEmbedder
from tests.read_only import contents, needs_modes, read_only


@pytest.fixture(autouse=True)
def stub(monkeypatch) -> None:
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: StubEmbedder())
    # Each reason shows once in a process, also over two tests.
    monkeypatch.setattr(refresh_module, "_LEFT_OUT", {})


def write(tree: Path, name: str) -> None:
    """Write a file with one function, which becomes one chunk."""
    (tree / f"{name}.py").write_text(f"def {name}():\n    return 1\n")


@pytest.fixture()
def parent(tmp_path) -> Path:
    """A folder with the indexed repositories ``one`` and ``two``."""
    folder = tmp_path / "both"
    for name in ("one", "two"):
        (folder / name).mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(folder / name)], check=True)
        write(folder / name, name)
        with Ish(folder / name) as ish:
            assert ish.index() == 1
    return folder


def index_of(tree: Path) -> Path:
    return bootstrap.catalog(Settings()).path_for(tree)


def shared_of(tree: Path) -> Path:
    with closing(sqlite3.connect(index_of(tree))) as db:
        row = db.execute("SELECT value FROM meta WHERE key = 'shared'").fetchone()
    return Path(row[0])


def open_files() -> int:
    return len(os.listdir("/proc/self/fd"))


def names(results) -> set[str]:
    return {chunk.symbol for chunk, _score in results}


class TestASearchOfAParent:
    def test_it_changes_no_file(self, parent) -> None:
        folder = index_of(parent / "one").parent
        for file in folder.iterdir():
            if file.name.endswith(MATRIX_SUFFIXES):
                file.unlink()
        before = contents(folder)
        with Ish(parent) as ish:
            assert names(ish.search("one")) == {"one", "two"}
            assert names(ish.search("two")) == {"one", "two"}
        assert contents(folder) == before

    def test_an_index_of_an_older_ish_is_named_and_a_refresh_converts_it(
        self, parent, caplog, capsys
    ) -> None:
        """A person who updates ish can search the parent before each tree."""
        old = parent / "one"
        with closing(sqlite3.connect(index_of(old))) as db, db:
            db.execute("ALTER TABLE chunks DROP COLUMN place")
        with Ish(parent) as ish:
            assert names(ish.search("one")) == {"two"}
            assert ish.reach().gaps == str(StoreTooOld(old))
            assert main(["one", str(parent), "--refresh"]) == 0
            assert "one.py" in capsys.readouterr().out
            # The open session reads it again.
            assert names(ish.search("one")) == {"one", "two"}
            assert ish.reach().gaps is None
        assert caplog.messages.count(str(StoreTooOld(old))) == 1

    def test_a_session_stays_right_while_another_process_works(self, parent) -> None:
        """The other process commits, vacuums, forgets, and builds again."""
        tree = parent / "one"

        def other(work: str) -> None:
            program = (
                "import sys\n"
                "from pathlib import Path\n"
                "from ish import bootstrap\n"
                "from ish.interfaces.python.api import Ish\n"
                "from tests.paused_refresh import StubEmbedder\n"
                "bootstrap.build_embedder = lambda settings: StubEmbedder()\n"
                "with Ish(Path(sys.argv[1])) as ish:\n"
                f"    {work}\n"
            )
            subprocess.run(
                [sys.executable, "-c", program, str(tree)], cwd=ROOT, check=True
            )

        with Ish(parent) as ish:
            assert names(ish.search("one")) == {"one", "two"}
            write(tree, "three")
            other("ish.index(here=True)")
            assert names(ish.search("one")) == {"one", "two", "three"}
            (tree / "one.py").unlink()
            other("ish.index(here=True); ish.sweep()")
            assert names(ish.search("one")) == {"two", "three"}
            with closing(sqlite3.connect(index_of(tree))) as db:
                db.execute("VACUUM")
            assert names(ish.search("one")) == {"two", "three"}
            other("ish.forget()")
            assert names(ish.search("one")) == {"two"}
            write(tree, "four")
            other("ish.index(here=True)")
            assert names(ish.search("one")) == {"two", "three", "four"}

    def test_an_index_that_names_no_tree_yet_is_read_once_it_does(self, parent) -> None:
        """A program makes the file of an index before it writes the tree in it.

        A session that looked between the two left the index out for good.
        """
        index = index_of(parent / "one")
        for file in index.parent.glob(f"{index.name}*"):
            file.unlink()
        index.touch()
        inode = index.stat().st_ino
        with Ish(parent) as ish:
            assert names(ish.search("one")) == {"two"}
            with Ish(parent / "one") as other:
                other.index()
            assert index.stat().st_ino == inode
            assert names(ish.search("one")) == {"one", "two"}

    def test_an_index_that_comes_while_the_session_opens_is_read(
        self, parent, monkeypatch
    ) -> None:
        build = bootstrap.build_search

        def late(*args, **options):
            search = build(*args, **options)
            monkeypatch.setattr(bootstrap, "build_search", build)
            (parent / "three").mkdir()
            write(parent / "three", "three")
            with Ish(parent / "three") as other:
                other.index()
            return search

        with Ish(parent) as ish:
            monkeypatch.setattr(bootstrap, "build_search", late)
            ish.search("one")
            assert names(ish.search("one")) == {"one", "two", "three"}

    def test_an_index_built_again_while_the_session_opens_is_read(
        self, parent, monkeypatch
    ) -> None:
        """The session holds the old file, which has its name no more."""
        build = bootstrap.build_search

        def late(*args, **options):
            search = build(*args, **options)
            monkeypatch.setattr(bootstrap, "build_search", build)
            with Ish(parent / "one") as other:
                other.forget()
            write(parent / "one", "three")
            with Ish(parent / "one") as other:
                other.index()
            return search

        with Ish(parent) as ish:
            monkeypatch.setattr(bootstrap, "build_search", late)
            ish.search("one")
            assert names(ish.search("one")) == {"one", "two", "three"}

    def test_an_index_with_no_tables_yet_is_read_once_it_has_them(
        self, parent, monkeypatch, caplog
    ) -> None:
        """Another program can build an index again between the listing and the open."""
        index = index_of(parent / "one")
        build = bootstrap.build_search

        def emptied(*args, **options):
            monkeypatch.setattr(bootstrap, "build_search", build)
            # The file keeps its inode, as a new file can get that of the old one.
            index.write_bytes(b"")
            return build(*args, **options)

        with Ish(parent) as ish:
            monkeypatch.setattr(bootstrap, "build_search", emptied)
            assert names(ish.search("one")) == {"two"}
            assert f"The index of {parent / 'one'} has no tables yet." in caplog.text
            assert "An older ish" not in caplog.text
            with Ish(parent / "one") as other:
                other.index()
            assert names(ish.search("one")) == {"one", "two"}

    def test_a_search_out_of_use_writes_its_matrix_file(self, parent) -> None:
        """A search that wrote holds the file back until it closes."""
        index = index_of(parent / "one")
        matrix = index.with_name(index.name + MATRIX_SUFFIX)
        with Ish(parent / "one") as ish:
            write(parent / "one", "three")
            assert ish.refresh() == 2
            matrix.unlink()
            # A new index takes the search of the session out of use.
            (parent / "other").mkdir()
            with Ish(parent / "other") as other:
                other.index()
            assert ish.held() == 2
            assert matrix.exists()

    @pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Needs /proc.")
    def test_a_session_keeps_no_index_that_it_opened_before(self, parent) -> None:
        """A session of days met each new index, and kept each old one open."""

        with Ish(parent) as ish:
            ish.search("one")
            before = open_files()
            for _turn in range(4):
                with Ish(parent / "one") as other:
                    other.forget()
                with Ish(parent / "one") as other:
                    other.index()
                assert names(ish.search("one")) == {"one", "two"}
            assert open_files() <= before


@needs_modes
class TestADirectoryThatNobodyMayWrite:
    """A search of an index on such a disk failed with an error of SQLite."""

    @pytest.fixture(params=["index at rest", "index in use"])
    def index_in_use(self, request) -> bool:
        return request.param == "index in use"

    @pytest.fixture(params=["shared at rest", "shared in use"])
    def shared_in_use(self, request) -> bool:
        return request.param == "shared in use"

    @pytest.fixture()
    def fixed(self, parent, index_in_use, shared_in_use) -> Iterator[Path]:
        """The parent, with a commit in the WAL file of each file in use.

        That commit names the chunk of ``one``, or gives it its vector.
        """
        tree = parent / "one"
        folder = index_of(tree).parent
        open_files = []
        index = sqlite3.connect(index_of(tree))
        shared = sqlite3.connect(shared_of(tree))
        with index:
            index.execute("UPDATE chunks SET symbol = 'before'")
        (row,) = shared.execute("SELECT * FROM vectors").fetchall()
        with shared:
            shared.execute("DELETE FROM vectors")
        for db, used in ((index, index_in_use), (shared, shared_in_use)):
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if used:
                open_files.append(db)
        with index:
            index.execute("UPDATE chunks SET symbol = 'one'")
        with shared:
            marks = ", ".join("?" for _value in row)
            shared.execute(f"INSERT INTO vectors VALUES ({marks})", row)
        for db in (index, shared):
            if db not in open_files:
                db.close()
        for file in folder.iterdir():
            if file.name.endswith(MATRIX_SUFFIXES):
                file.unlink()
        with read_only(folder):
            yield parent
        for db in open_files:
            db.close()

    @pytest.mark.parametrize("below", [".", "one"], ids=["parent", "tree"])
    def test_a_search_a_listing_and_a_status_answer(
        self, fixed, below, index_in_use, shared_in_use
    ) -> None:
        path = fixed / below
        folder = index_of(fixed / "one").parent
        wal = {file.name for file in folder.glob("*-wal")}
        assert (f"{index_of(fixed / 'one').name}-wal" in wal) == index_in_use
        checked = folder / f"{index_of(fixed / 'one').name}.checked"
        checked.write_text("1")
        before = contents(folder)
        expected = {"one", "two"} if below == "." else {"one"}
        with Ish(path) as ish:
            assert ish.status()["chunks"] == len(expected)
            assert names(ish.search("one")) == expected
            assert {chunk.symbol for chunk in ish.chunks()} == expected
        after = contents(folder)
        if below == "one" and index_in_use and shared_in_use:
            # The WAL files let the refresh go on, and it records when it ended.
            assert after.pop(checked.name) != before.pop(checked.name)
        assert after == before

    def test_the_command_line_and_the_tools_answer(self, fixed, capsys) -> None:
        tree = fixed / "one"
        assert main(["one", str(tree)]) == 0
        assert "one.py" in capsys.readouterr().out
        tools = IshTools(Settings(refresh_seconds=0), tree)
        try:
            assert "one.py" in str(tools.search({"query": "one"}))
            assert json.loads(tools.about({}))["here"]["chunks"] == 1
        finally:
            tools.close()


@needs_modes
class TestARefreshThatMayNotWrite:
    @pytest.fixture()
    def tree(self, parent) -> Path:
        """An indexed tree with a file that no index holds.

        A reader leaves empty WAL files behind, with which the user can write
        the index in a directory that takes no new file. So let the last writer
        delete them.
        """
        write(parent / "one", "later")
        for file in index_of(parent / "one").parent.glob("*.db"):
            with closing(sqlite3.connect(file)) as db:
                db.execute("PRAGMA user_version = 0")
        assert not list(index_of(parent / "one").parent.glob("*-wal"))
        return parent / "one"

    def test_a_reply_says_that_the_refresh_failed(self, tree, caplog) -> None:
        with read_only(index_of(tree).parent), Ish(tree) as ish:
            for _question in range(2):
                assert names(ish.search("one")) == {"one"}
            note = ish.reach().note
        said = [text for text in caplog.messages if "Cannot write the index" in text]
        assert len(said) == 1
        assert said[0].startswith(f"Cannot write the index of {tree} in ")
        assert note is not None and "Cannot write the index" in note

    def test_an_index_run_fails_and_says_why(self, tree, capsys) -> None:
        with read_only(index_of(tree).parent):
            assert main(["index", str(tree)]) == 1
        assert f"Cannot write the index of {tree}" in capsys.readouterr().err

    def test_a_session_writes_again_once_it_may(self, tree) -> None:
        with Ish(tree) as ish:
            with read_only(index_of(tree).parent):
                assert names(ish.search("one")) == {"one"}
                with pytest.raises(StoreUnwritable):
                    ish.index(here=True)
                assert names(ish.search("one")) == {"one"}
            assert ish.index() == 2
            assert names(ish.search("one")) == {"one", "later"}

    @pytest.mark.parametrize("below", [".", "sub"], ids=["tree", "folder"])
    def test_a_question_refreshes_again_once_it_may(self, tree, below) -> None:
        """A session kept the first refusal, and gave old results until it ended."""
        (tree / "sub").mkdir()
        with Ish(tree / below) as ish:
            with read_only(index_of(tree).parent):
                for _question in range(2):
                    assert "later" not in names(ish.search("one"))
                    assert ish.reach().failed is not None
            write(tree / "sub", "deep")
            assert "deep" in names(ish.search("one"))
            assert ish.reach().failed is None

    @pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Needs /proc.")
    @pytest.mark.parametrize(
        ("change", "left_out"),
        [
            ("PRAGMA user_version = 0", False),
            ("UPDATE meta SET value = '1' WHERE key = 'schema_version'", True),
            ("ALTER TABLE chunks DROP COLUMN place", True),
        ],
        ids=["this ish", "older version", "older table"],
    )
    def test_a_question_keeps_no_index_of_the_one_before(
        self, parent, tree, change, left_out
    ) -> None:
        """Each question tries the open again. No cycle may hold the old files.

        The error of an index that the search leaves out held them too.
        """
        beside = parent / "two"
        with closing(sqlite3.connect(index_of(beside))) as db, db:
            db.execute(change)
        settings = of_the_user(Settings(sources=(f"notes={beside}",)))
        gc.disable()
        try:
            with (
                read_only(index_of(tree).parent),
                Ish(tree, settings=settings) as ish,
            ):
                ish.search("one")
                assert (ish.reach().gaps is not None) == left_out
                before = open_files()
                for _question in range(5):
                    assert "one" in names(ish.search("one"))
                assert open_files() <= before
        finally:
            gc.enable()

    def test_the_questions_share_one_embedder(self, tree, monkeypatch) -> None:
        """A backend can load its model as ish builds it, so each question paid."""
        built: list[StubEmbedder] = []

        def build(settings) -> StubEmbedder:
            built.append(StubEmbedder())
            return built[-1]

        monkeypatch.setattr(bootstrap, "build_embedder", build)
        with Ish(tree) as ish:
            with read_only(index_of(tree).parent):
                for _question in range(3):
                    assert names(ish.search("one")) == {"one"}
            assert names(ish.search("one")) == {"one", "later"}
            assert len(built) == 1
            # A session that gives its memory back holds no model.
            ish.release()
            ish.search("one")
            assert len(built) == 2

    def test_new_settings_get_an_embedder_of_their_own(self, tree, monkeypatch) -> None:
        """The index names each vector after the settings, not the embedder."""
        windows: list[int] = []

        def build(settings) -> StubEmbedder:
            windows.append(settings.context_tokens)
            return StubEmbedder()

        monkeypatch.setattr(bootstrap, "build_embedder", build)
        with Ish(tree) as ish:
            with read_only(index_of(tree).parent):
                ish.search("one")
                ish.settings = of_the_user(Settings(context_tokens=8192))
                ish.search("one")
            assert windows[-1] == 8192
            assert len(windows) == 2

    def test_a_folder_of_the_tree_says_so_too(self, tree) -> None:
        (tree / "sub").mkdir()
        write(tree / "sub", "deep")
        with read_only(index_of(tree).parent), Ish(tree / "sub") as ish:
            with pytest.raises(StoreUnwritable):
                ish.index(here=True)

    def test_a_folder_reads_what_its_index_run_wrote(self, tree) -> None:
        """The run opens the index of the whole tree, beside the open search."""
        (tree / "sub").mkdir()
        write(tree / "sub", "deep")
        with Ish(tree / "sub") as ish:
            with read_only(index_of(tree).parent):
                assert names(ish.search("one")) == set()
            ish.index()
            assert names(ish.search("one")) == {"deep"}
            assert ish.reach().failed is None

    @pytest.mark.parametrize("create", [False, True])
    def test_a_refresh_of_the_parent_goes_on(
        self, parent, tree, create, caplog
    ) -> None:
        with read_only(index_of(tree).parent):
            assert bootstrap.refresh_indexes(Settings(), parent, create=create) == []
        assert f"Cannot write the index of {tree}" in caplog.text
        assert f"Cannot write the index of {parent / 'two'}" in caplog.text


def test_only_the_index_of_the_tree_opens_to_write(parent, monkeypatch) -> None:
    """A search of the parent opened each index below it to write."""
    opened: list[Path] = []
    make = SqliteVectorStore.__init__

    def record(self, path, **options) -> None:
        opened.append(options["root"])
        make(self, path, **options)

    monkeypatch.setattr(SqliteVectorStore, "__init__", record)
    with Ish(parent) as ish:
        ish.search("one")
        ish.status()
        ish.chunks()
    assert opened == []
    with Ish(parent / "one") as ish:
        ish.search("one")
    assert opened == [parent / "one"]

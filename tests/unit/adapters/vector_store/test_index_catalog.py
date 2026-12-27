"""Test the catalog of stored indexes."""

import os
from pathlib import Path

from ish.adapters.vector_store._catalog import IndexCatalog
from ish.adapters.vector_store.sqlite import MATRIX_SUFFIXES, SqliteVectorStore
from ish.application import stored
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from tests.index_files import below_of, covering_of


def _index(directory: Path, name: str, root: Path | None) -> None:
    """Store an index for *root*, which is made to exist: a gone tree is left out."""
    if root is not None:
        root.mkdir(parents=True, exist_ok=True)
    SqliteVectorStore(
        directory / f"{name}.db", model_id="m", root=root, ranker=rank
    ).close()


class TestNaming:
    def test_two_trees_never_share_a_file(self, tmp_path: Path) -> None:
        catalog = IndexCatalog(tmp_path)
        a = catalog.path_for(tmp_path / "one")
        b = catalog.path_for(tmp_path / "two")
        assert a != b
        assert a.name.startswith("one-")
        assert b.name.startswith("two-")

    def test_the_name_is_stable(self, tmp_path: Path) -> None:
        catalog = IndexCatalog(tmp_path)
        assert catalog.path_for(tmp_path) == catalog.path_for(tmp_path)

    def test_the_file_sits_in_the_directory(self, tmp_path: Path) -> None:
        assert (
            IndexCatalog(tmp_path / "idx").path_for(tmp_path).parent == tmp_path / "idx"
        )


class TestWhatAnIndexHolds:
    """A chunk does not name its index, so the catalog says which one holds it."""

    def _held(
        self, tmp_path: Path, *names: str, symbol: str | None = "X"
    ) -> tuple[IndexCatalog, Path]:
        """Return the catalog, and a tree whose index read a file of each name."""
        catalog, tree = IndexCatalog(tmp_path / "idx"), (tmp_path / "t").resolve()
        tree.mkdir()
        with SqliteVectorStore(
            catalog.path_for(tree), model_id="m", root=tree, ranker=rank
        ) as store:
            for name in names:
                path = tree / name
                chunk = Chunk(path, "x", "section", "markdown", symbol, 2, 4)
                held = [] if name.endswith("empty.md") else [(chunk, name)]
                store.set_file(path, FileStamp(1, 1), held)
        return catalog, tree

    def test_a_chunk_by_its_file_and_what_it_is(self, tmp_path: Path) -> None:
        catalog, tree = self._held(tmp_path, "a.md", "empty.md")
        for part in ((), (2, 4), (2, 4, "section", "X")):
            assert catalog.holds(tree, tree / "a.md", part), part
        for part in (
            (2, 5),
            (1, 4),
            (2, 4, "page", "X"),
            (2, 4, "section", "Y"),
            (2, 4, "section", None),
        ):
            assert not catalog.holds(tree, tree / "a.md", part), part
        assert not catalog.holds(tree, tree / "empty.md")

    def test_a_chunk_with_no_name(self, tmp_path: Path) -> None:
        """NULL equals nothing in SQL, so the chunk did not match its own row."""
        catalog, tree = self._held(tmp_path, "a.md", symbol=None)
        assert catalog.holds(tree, tree / "a.md", (2, 4, "section", None))
        assert not catalog.holds(tree, tree / "a.md", (2, 4, "section", "X"))

    def test_a_file_below_a_folder(self, tmp_path: Path) -> None:
        catalog, tree = self._held(tmp_path, "sub/a.md", "e/empty.md", "sub-b/c.md")
        for name, held in (
            ("sub", True),
            ("sub/a.md", True),
            ("e", True),
            ("su", False),
            ("sub-", False),
            ("sub/a.m", False),
            ("z", False),
        ):
            assert catalog.holds_below(tree, tree / name) is held, name
        assert catalog.holds_below(tree, Path(tree.anchor))

    def test_it_reads_the_first_file_of_the_folder_alone(self, tmp_path: Path) -> None:
        names = ("a/1.md", "b/1.md", "b/2.md", "c/1.md")
        catalog, tree = self._held(tmp_path, *names)
        asked: list[Path] = []

        def passes(path: Path) -> bool:
            asked.append(path)
            return not refused

        for refused, count in ((False, 1), (True, 2)):
            asked.clear()
            assert catalog.holds_below(tree, tree / "b", passes) is not refused
            assert len(asked) == count
            assert {path.parent for path in asked} == {tree / "b"}

    def test_an_index_that_cannot_be_read(self, tmp_path: Path) -> None:
        """Nobody can say that such an index holds nothing of a folder."""
        catalog = IndexCatalog(tmp_path)
        assert catalog.entry(tmp_path / "t") is None
        assert not catalog.holds(tmp_path / "t", tmp_path / "t" / "a.md")
        assert catalog.holds_below(tmp_path / "t", tmp_path / "t")


class TestBelow:
    def test_finds_an_index_below_the_path(self, tmp_path: Path) -> None:
        project = tmp_path / "proj"
        (project / "sub").mkdir(parents=True)
        _index(tmp_path, "sub", project / "sub")
        assert set(below_of(IndexCatalog(tmp_path), project)) == {project / "sub"}

    def test_finds_the_path_itself(self, tmp_path: Path) -> None:
        _index(tmp_path, "self", tmp_path / "proj")
        assert set(below_of(IndexCatalog(tmp_path), tmp_path / "proj")) == {
            tmp_path / "proj"
        }

    def test_ignores_an_unrelated_tree(self, tmp_path: Path) -> None:
        _index(tmp_path, "other", tmp_path / "b")
        assert below_of(IndexCatalog(tmp_path), tmp_path / "a") == {}

    def test_no_directory(self, tmp_path: Path) -> None:
        assert below_of(IndexCatalog(tmp_path / "absent"), tmp_path) == {}

    def test_a_file_without_a_root_is_skipped(self, tmp_path: Path) -> None:
        _index(tmp_path, "anon", None)
        assert below_of(IndexCatalog(tmp_path), tmp_path) == {}


class TestCovering:
    def test_the_nearest_ancestor_wins(self, tmp_path: Path) -> None:
        _index(tmp_path, "outer", tmp_path / "p")
        _index(tmp_path, "inner", tmp_path / "p" / "q")
        found = covering_of(IndexCatalog(tmp_path), tmp_path / "p" / "q" / "r")
        assert found is not None
        assert found[0] == tmp_path / "p" / "q"

    def test_the_tree_itself_does_not_cover_itself(self, tmp_path: Path) -> None:
        _index(tmp_path, "self", tmp_path / "p")
        assert covering_of(IndexCatalog(tmp_path), tmp_path / "p") is None

    def test_nothing_covers_an_unrelated_path(self, tmp_path: Path) -> None:
        _index(tmp_path, "other", tmp_path / "b")
        assert covering_of(IndexCatalog(tmp_path), tmp_path / "a") is None

    def test_another_checkout_does_not_cover(self, tmp_path: Path) -> None:
        """A worktree under the main checkout is inside its tree, and apart."""
        main = tmp_path / "main"
        worktree = main / ".claude" / "worktrees" / "wt"
        (worktree / "src").mkdir(parents=True)
        SqliteVectorStore(
            tmp_path / "main.db",
            model_id="m",
            root=main,
            repository=main / ".git",
            checkout=main,
            ranker=rank,
        ).close()
        catalog = IndexCatalog(tmp_path)
        assert covering_of(catalog, worktree / "src", worktree) is None
        covered = covering_of(catalog, worktree / "src", main)
        assert covered is not None and covered[0] == main
        covered = covering_of(catalog, worktree / "src")
        assert covered is not None and covered[0] == main


class TestEntries:
    """Verify an entry carries where its tree belongs."""

    def test_an_entry_names_repository_and_checkout(self, tmp_path: Path) -> None:
        SqliteVectorStore(
            tmp_path / "wt.db",
            model_id="m",
            root=tmp_path / "wt" / "src",
            repository=tmp_path / ".git",
            checkout=tmp_path / "wt",
            ranker=rank,
        ).close()
        (entry,) = IndexCatalog(tmp_path).entries()
        assert entry.tree == tmp_path / "wt" / "src"
        assert entry.path == tmp_path / "wt.db"
        assert entry.repository == tmp_path / ".git"
        assert entry.checkout == tmp_path / "wt"

    def test_an_older_entry_names_only_its_tree(self, tmp_path: Path) -> None:
        _index(tmp_path, "plain", tmp_path / "p")
        (entry,) = IndexCatalog(tmp_path).entries()
        assert entry.tree == tmp_path / "p"
        assert entry.repository is None
        assert entry.checkout is None

    def test_the_index_of_one_tree(self, tmp_path: Path) -> None:
        catalog, tree = IndexCatalog(tmp_path), (tmp_path / "p").resolve()
        _index(tmp_path, catalog.path_for(tree).stem, tree)
        _index(tmp_path, "other", tmp_path / "q")
        found = catalog.entry(tree)
        assert found in catalog.entries()
        assert found is not None and found.tree == tree

    def test_entries_below_a_path(self, tmp_path: Path) -> None:
        _index(tmp_path, "in", tmp_path / "p" / "q")
        _index(tmp_path, "out", tmp_path / "elsewhere")
        found = stored.below(IndexCatalog(tmp_path).entries(), tmp_path / "p")
        assert [entry.tree for entry in found] == [tmp_path / "p" / "q"]


class TestStamp:
    """Verify the stamp names the index files, so a new one changes it."""

    @staticmethod
    def names(stamp: frozenset[str]) -> set[str]:
        return {item.rpartition(":")[0] for item in stamp}

    def test_a_new_index_changes_the_stamp(self, tmp_path: Path) -> None:
        catalog = IndexCatalog(tmp_path)
        _index(tmp_path, "one", tmp_path / "a")
        before = catalog.stamp()
        assert self.names(before) == {"one.db"}
        _index(tmp_path, "two", tmp_path / "b")
        assert self.names(catalog.stamp()) == {"one.db", "two.db"}

    def test_an_index_built_again_under_its_name_changes_the_stamp(
        self, tmp_path: Path
    ) -> None:
        catalog = IndexCatalog(tmp_path)
        _index(tmp_path, "one", tmp_path / "a")
        before = catalog.stamp()
        # A reader of a session holds the old file open while it goes,
        # so its inode stays in use. A hard link holds it the same way,
        # and Windows lets the name go while a link holds the file.
        os.link(tmp_path / "one.db", tmp_path / "held")
        for path in tmp_path.glob("one.db*"):
            path.unlink()
        _index(tmp_path, "one", tmp_path / "a")
        assert self.names(catalog.stamp()) == {"one.db"}
        assert catalog.stamp() != before

    def test_a_write_keeps_the_stamp(self, tmp_path: Path) -> None:
        catalog = IndexCatalog(tmp_path)
        _index(tmp_path, "one", tmp_path / "a")
        before = catalog.stamp()
        with (tmp_path / "one.db").open("ab") as index:
            index.write(b"\0")
        assert catalog.stamp() == before

    def test_the_stamp_names_the_files_the_listing_reads(self, tmp_path: Path) -> None:
        """The stamp and the listing count an index of a tree named with a dot."""
        catalog = IndexCatalog(tmp_path)
        _index(tmp_path, "one", tmp_path / "a")
        _index(tmp_path, ".config-1", tmp_path / ".config")
        (tmp_path / "one.db-wal").write_bytes(b"")
        assert self.names(catalog.stamp()) == {"one.db", ".config-1.db"}
        assert {e.path.name for e in catalog.entries()} == {
            "one.db",
            ".config-1.db",
        }

    def test_no_directory_is_an_empty_stamp(self, tmp_path: Path) -> None:
        assert IndexCatalog(tmp_path / "missing").stamp() == frozenset()


class TestGoneTrees:
    """Verify an index whose tree is gone is left out, and said so once."""

    def test_a_gone_tree_is_marked_and_left_out(self, tmp_path: Path) -> None:
        gone = tmp_path / "proj" / "deleted"
        gone.mkdir(parents=True)
        _index(tmp_path / "idx", "deleted", gone)
        gone.rmdir()
        catalog = IndexCatalog(tmp_path / "idx")
        (entry,) = catalog.entries()
        assert entry.present is False
        assert below_of(catalog, tmp_path / "proj") == {}
        assert covering_of(catalog, gone / "src") is None

    def test_it_is_said_once(self, tmp_path: Path, caplog) -> None:
        import logging

        gone = tmp_path / "proj" / "deleted"
        gone.mkdir(parents=True)
        _index(tmp_path / "idx", "deleted", gone)
        gone.rmdir()
        catalog = IndexCatalog(tmp_path / "idx")
        with caplog.at_level(logging.INFO, logger="ish.adapters.vector_store._catalog"):
            catalog.entries()
            catalog.entries()
        said = [r for r in caplog.records if "is gone" in r.getMessage()]
        assert len(said) == 1
        assert "--forget" in said[0].getMessage()

    def test_a_tree_that_cannot_be_read_is_kept(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Absence has many causes. Only a missing tree is gone."""
        import os

        tree = tmp_path / "proj" / "locked"
        tree.mkdir(parents=True)
        _index(tmp_path / "idx", "locked", tree)
        real = os.stat

        def refusing(path, *args, **kwargs):
            if Path(path) == tree:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", refusing)
        (entry,) = IndexCatalog(tmp_path / "idx").entries()
        assert entry.present is True


class TestForget:
    """Verify an index and what sits beside it can be removed."""

    def test_the_file_and_its_companions_go(self, tmp_path: Path) -> None:
        indexes = tmp_path / "idx"
        _index(indexes, "proj", tmp_path / "proj")
        for suffix in ("-wal", "-shm", "-matrix"):
            (indexes / f"proj.db{suffix}").write_bytes(b"")
        catalog = IndexCatalog(indexes)
        (entry,) = catalog.entries()
        removed = catalog.forget(entry)
        assert len(removed) == 4
        assert list(indexes.iterdir()) == []

    def test_both_formats_of_the_matrix_go(self, tmp_path: Path) -> None:
        """An older release keeps a matrix file of its own beside the index."""
        indexes = tmp_path / "idx"
        _index(indexes, "proj", tmp_path / "proj")
        for suffix in MATRIX_SUFFIXES:
            (indexes / f"proj.db{suffix}").write_bytes(b"")
        catalog = IndexCatalog(indexes)
        (entry,) = catalog.entries()
        removed = {p.name for p in catalog.forget(entry)}
        assert {"proj.db", "proj.db-matrix", "proj.db-matrix-v2"} <= removed
        assert list(indexes.iterdir()) == []

    def test_the_time_of_the_last_check_goes_and_the_lock_stays(
        self, tmp_path: Path
    ) -> None:
        """The time would describe the next index of the tree. A lock never goes."""
        indexes = tmp_path / "idx"
        _index(indexes, "proj", tmp_path / "proj")
        for suffix in (".checked", ".lock"):
            (indexes / f"proj.db{suffix}").write_bytes(b"")
        catalog = IndexCatalog(indexes)
        (entry,) = catalog.entries()
        assert indexes / "proj.db.checked" in catalog.forget(entry)
        assert [p.name for p in indexes.iterdir()] == ["proj.db.lock"]

    def test_what_is_not_there_is_not_counted(self, tmp_path: Path) -> None:
        indexes = tmp_path / "idx"
        _index(indexes, "proj", tmp_path / "proj")
        catalog = IndexCatalog(indexes)
        (entry,) = catalog.entries()
        removed = [p.name for p in catalog.forget(entry)]
        assert "proj.db" in removed
        assert "proj.db-matrix" not in removed
        assert list(indexes.iterdir()) == []


class TestSharedStore:
    """Verify the vectors store of a repository is named and told apart."""

    def test_the_store_is_named_after_the_repository(self, tmp_path: Path) -> None:
        catalog = IndexCatalog(tmp_path)
        path = catalog.shared_store_for(tmp_path / ".git")
        assert path.parent == tmp_path
        assert path.name.startswith("vectors-")
        assert path.name.endswith(".db")
        assert catalog.shared_store_for(tmp_path / ".git") == path
        assert catalog.shared_store_for(tmp_path / "other" / ".git") != path

    def test_the_store_is_not_an_index(self, tmp_path: Path) -> None:
        catalog = IndexCatalog(tmp_path)
        shared = catalog.shared_store_for(tmp_path / ".git")
        SqliteVectorStore(
            tmp_path / "one.db",
            model_id="m",
            root=tmp_path / "one",
            repository=tmp_path / ".git",
            shared=shared,
            ranker=rank,
        ).close()
        assert shared.exists()
        assert [entry.tree for entry in catalog.entries()] == [tmp_path / "one"]


class TestTheNameOfASharedStore:
    """Verify vectors of a new version never share a store with the old ones."""

    def test_version_1_keeps_the_name_it_has(self) -> None:
        from ish.adapters.vector_store.sqlite import shared_name

        assert shared_name("abc") == "vectors-abc.db"
        assert shared_name("abc", "1") == "vectors-abc.db"

    def test_a_later_version_names_itself(self) -> None:
        from ish.adapters.vector_store.sqlite import shared_name

        assert shared_name("abc", "2") == "vectors-v2-abc.db"

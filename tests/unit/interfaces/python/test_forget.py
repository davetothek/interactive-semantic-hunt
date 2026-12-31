"""Verify the session forgets a stored index and sweeps the shared store, on disk."""

import subprocess
from dataclasses import replace

import pytest

from ish import bootstrap
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from ish.interfaces.python.api import Ish
from ish.settings import Settings


class _StubBackend:
    """Stand in the registry for a backend, so forgetting needs no daemon."""

    model_name = "stub"

    @classmethod
    def from_option(
        cls, model: str, context_tokens=None, pull=False, runtime=None
    ) -> "_StubBackend":
        return cls()

    def embed_documents(self, texts):
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0]


class TestForgetIndex:
    """Verify an index can be removed, and the shared store swept."""

    def _repo_with_two_trees(
        self,
        tmp_path,
        layout=(("one", ["common", "only-one"]), ("two", ["common"])),
        shared=None,
    ):
        """Two indexed trees of one repository, one chunk each, one vector shared.

        *shared* names the shared store, ``vectors-shared.db`` when not given.
        """
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        indexes = tmp_path / "idx"
        indexes.mkdir()
        shared = shared or indexes / "vectors-shared.db"
        stores = {}
        catalog = bootstrap.catalog(replace(Settings(), cache_dir=str(indexes)))
        (tmp_path / "repo").mkdir()
        subprocess.run(["git", "-C", str(tmp_path / "repo"), "init", "-q"], check=True)
        for name, hashes in layout:
            tree = tmp_path / "repo" / name
            tree.mkdir(parents=True, exist_ok=True)
            # The file that the catalog names for the tree, as a run writes it.
            where = catalog.path_for(tree)
            store = SqliteVectorStore(
                where,
                model_id="stub:",
                root=tree,
                repository=tmp_path / "repo" / ".git",
                checkout=tmp_path / "repo",
                shared=shared,
                ranker=rank,
            )
            store.add_vectors({digest: [1.0, 0.0] for digest in hashes})
            store.set_file(
                tree / "a.py",
                FileStamp(mtime_ns=1, size=1),
                [
                    (
                        Chunk(
                            path=tree / "a.py",
                            text="",
                            kind="function",
                            language="python",
                            symbol=digest,
                            start_line=1,
                            end_line=2,
                        ),
                        digest,
                    )
                    for digest in hashes
                ],
            )
            store.close()
            stores[name] = where
        settings = replace(Settings(), cache_dir=str(indexes))
        return settings, stores, shared

    def _hashes(self, shared) -> set[str]:
        import sqlite3

        db = sqlite3.connect(shared)
        try:
            return {r[0] for r in db.execute("SELECT content_hash FROM vectors")}
        finally:
            db.close()

    def test_the_index_goes_and_the_vectors_stay(self, tmp_path, caplog) -> None:
        """A checkout at an older commit still needs what no index names."""
        import logging

        settings, stores, shared = self._repo_with_two_trees(tmp_path)
        assert self._hashes(shared) == {"common", "only-one"}

        with caplog.at_level(logging.INFO, logger="ish.application.stored"):
            removed = Ish(tmp_path / "repo" / "one", settings=settings).forget()
        assert stores["one"] in removed[tmp_path / "repo" / "one"]
        assert not stores["one"].exists()
        assert stores["two"].exists()
        assert self._hashes(shared) == {"common", "only-one"}
        assert any("--sweep" in r.getMessage() for r in caplog.records)

    def test_a_sweep_takes_what_no_index_names(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", _StubBackend)
        settings, stores, shared = self._repo_with_two_trees(tmp_path)
        Ish(tmp_path / "repo" / "one", settings=settings).forget()

        assert Ish(tmp_path / "repo" / "two", settings=settings).sweep() == 1
        assert self._hashes(shared) == {"common"}

    def test_a_sweep_spares_what_only_a_sibling_names(
        self, tmp_path, monkeypatch
    ) -> None:
        """The index that opens the store names one vector, and its sibling the other.

        A sweep that asked no sibling would delete a vector the other
        index still needs.
        """
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", _StubBackend)
        settings, _stores, shared = self._repo_with_two_trees(
            tmp_path, (("one", ["common"]), ("two", ["common", "only-two"]))
        )
        assert Ish(tmp_path / "repo", settings=settings).sweep() == 0
        assert self._hashes(shared) == {"common", "only-two"}

    def test_the_store_a_search_opens_asks_its_sibling_before_a_sweep(
        self, tmp_path
    ) -> None:
        """Open the index of one tree as a search does, and sweep through it.

        select_stores() gives each index the sibling indexes of its
        repository. A store opened with none would delete the vector that
        only the sibling names.
        """
        # A search opens the files that the catalog names: the index of
        # each tree, and the shared store of the repository.
        catalog = bootstrap.catalog(
            replace(Settings(), cache_dir=str(tmp_path / "idx"))
        )
        settings, stores, shared = self._repo_with_two_trees(
            tmp_path,
            (("one", ["common"]), ("two", ["common", "only-two"])),
            catalog.shared_store_for(tmp_path / "repo" / ".git"),
        )
        for name, db in stores.items():
            db.rename(catalog.path_for(tmp_path / "repo" / name))
        writable, reader = bootstrap.build_stores(
            settings, tmp_path / "repo" / "one", _StubBackend()
        )
        try:
            assert writable is not None
            assert writable.prune_vectors() == 0
        finally:
            reader.close()
        assert self._hashes(shared) == {"common", "only-two"}

    def test_a_sweep_spares_what_any_index_names(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", _StubBackend)
        settings, _stores, shared = self._repo_with_two_trees(tmp_path)
        assert Ish(tmp_path / "repo", settings=settings).sweep() == 0
        assert self._hashes(shared) == {"common", "only-one"}

    def test_a_sweep_outside_a_repository_takes_the_trees_own(
        self, tmp_path, monkeypatch
    ) -> None:

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", _StubBackend)
        indexes = tmp_path / "idx"
        tree = tmp_path / "alone"
        tree.mkdir()
        store = SqliteVectorStore(
            indexes / "alone.db", model_id="m", root=tree, ranker=rank
        )
        store.add_vectors({"orphan": [1.0, 0.0]})
        store.close()
        settings = replace(Settings(), cache_dir=str(indexes))
        assert Ish(tree, settings=settings).sweep() == 1

    def test_a_sweep_with_nothing_to_ask_is_an_error(self, tmp_path) -> None:
        from dataclasses import replace

        settings = replace(Settings(), cache_dir=str(tmp_path / "idx"))
        alone = tmp_path / "alone"
        alone.mkdir()
        with pytest.raises(LookupError, match="in no repository"):
            Ish(alone, settings=settings).sweep()
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        with pytest.raises(LookupError, match="belongs to the repository"):
            Ish(repo, settings=settings).sweep()

    def test_a_gone_tree_can_be_forgotten(self, tmp_path) -> None:
        """The tree is usually gone. That is the reason to forget its index."""
        import shutil

        settings, stores, _shared = self._repo_with_two_trees(tmp_path)
        shutil.rmtree(tmp_path / "repo" / "one")
        removed = Ish(tmp_path / "repo" / "one", settings=settings).forget()
        assert stores["one"] in removed[tmp_path / "repo" / "one"]
        assert not stores["one"].exists()

    def test_a_worktree_reaches_the_indexes_below_it(self, tmp_path) -> None:
        """A worktree indexes its subtrees, so its own path names none of them."""
        settings, stores, _shared = self._repo_with_two_trees(tmp_path)
        removed = Ish(tmp_path / "repo", settings=settings).forget()
        assert list(removed) == [tmp_path / "repo" / "one", tmp_path / "repo" / "two"]
        assert not stores["one"].exists()
        assert not stores["two"].exists()

    def test_a_sibling_that_shares_a_prefix_stays(self, tmp_path) -> None:
        """``repo/o`` is not a parent of ``repo/one``. Paths compare by part."""
        settings, stores, _shared = self._repo_with_two_trees(tmp_path)
        with pytest.raises(LookupError, match="or a tree under it"):
            Ish(tmp_path / "repo" / "o", settings=settings).forget()
        assert stores["one"].exists()

    def test_the_index_of_one_tree_goes_and_the_index_of_a_child_stays(
        self, tmp_path
    ) -> None:
        """A home directory with an index of its own holds the trees below it."""
        settings, stores, _shared = self._repo_with_two_trees(
            tmp_path, layout=(("", ["top"]), ("one", ["common"]))
        )
        top = Ish(tmp_path / "repo", settings=settings)
        child = Ish(tmp_path / "repo" / "one", settings=settings)
        assert top.has_own_index()
        assert child.has_own_index()
        removed = top.forget_own()
        assert list(removed) == [tmp_path / "repo"]
        assert not stores[""].exists()
        assert stores["one"].exists()
        assert not top.has_own_index()
        assert child.has_own_index()

    def test_git_is_asked_of_a_watched_path_only_beside_an_index_around_it(
        self, tmp_path, monkeypatch
    ) -> None:
        """Each question of git is one more process for a path of the list."""
        settings, stores, _shared = self._repo_with_two_trees(
            tmp_path, layout=(("", ["top"]), ("one", ["common"]))
        )
        inside, away = tmp_path / "repo" / "docs", tmp_path / "away"
        for path in (inside, away):
            path.mkdir()
            bootstrap.build_watch_list().add(path)
        asked, real = [], bootstrap.repository_identity
        monkeypatch.setattr(
            bootstrap,
            "repository_identity",
            lambda root: asked.append(root) or real(root),
        )
        with Ish(tmp_path / "repo" / "one", settings=settings) as child:
            assert list(child.forget_own()) == [child.path]
        assert inside in asked and away not in asked

    def test_a_tree_with_an_index_only_below_it_has_none_of_its_own(
        self, tmp_path
    ) -> None:
        settings, stores, _shared = self._repo_with_two_trees(tmp_path)
        top = Ish(tmp_path / "repo", settings=settings)
        assert top.stored()
        assert not top.has_own_index()
        with pytest.raises(LookupError, match="itself"):
            top.forget_own()
        assert stores["one"].exists()
        assert stores["two"].exists()

    def test_a_run_with_no_cache_has_no_index_of_its_own(self, tmp_path) -> None:
        session = Ish(tmp_path, settings=replace(Settings(), no_cache=True))
        assert not session.has_own_index()

    LAYERS = (("", ["t1", "t2", "t3"]), ("mid", ["m1"]), ("mid/bottom", ["b1", "b2"]))

    def test_an_index_counts_its_own_chunks_and_no_other(self, tmp_path) -> None:
        settings, _stores, _shared = self._repo_with_two_trees(
            tmp_path, layout=self.LAYERS
        )
        repo = tmp_path / "repo"
        assert Ish(repo, settings=settings).own_chunks() == 3
        assert Ish(repo / "mid", settings=settings).own_chunks() == 1
        assert Ish(repo / "mid" / "bottom", settings=settings).own_chunks() == 2
        # A tree that only the indexes around it reach has none of its own.
        (repo / "mid" / "bottom" / "deep").mkdir()
        assert (
            Ish(repo / "mid" / "bottom" / "deep", settings=settings).own_chunks() == 0
        )

    def test_the_index_between_two_others_goes_and_nothing_builds_it_again(
        self, tmp_path, monkeypatch
    ) -> None:
        """The index above and the index below keep their files. A read adds none."""
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", _StubBackend)
        settings, stores, _shared = self._repo_with_two_trees(
            tmp_path, layout=self.LAYERS
        )
        repo = tmp_path / "repo"
        middle = Ish(repo / "mid", settings=settings)
        # A read opens the stores, and may leave a file of its own beside them.
        middle.status()
        middle.release()
        files = {p.name for p in stores[""].parent.glob("*.db")}
        kept = {name: stores[name].stat().st_mtime_ns for name in ("", "mid/bottom")}
        assert list(middle.forget_own()) == [repo / "mid"]
        assert not stores["mid"].exists()
        assert stores[""].exists()
        assert stores["mid/bottom"].exists()
        # The index above still covers the tree, so a read finds a stored index.
        assert middle.stored()
        assert not middle.has_own_index()
        assert middle.own_chunks() == 0
        middle.chunks()
        middle.status()
        assert not stores["mid"].exists()
        assert {p.name for p in stores[""].parent.glob("*.db")} == files - {
            stores["mid"].name
        }
        assert {name: stores[name].stat().st_mtime_ns for name in kept} == kept
        middle.refresh()
        middle.close()
        assert not stores["mid"].exists()

    def test_a_tree_named_with_uri_characters_counts_and_forgets(
        self, tmp_path
    ) -> None:
        """The file name of the index carries the name of the tree."""
        layers = (("odd#name?x%20y", ["c1", "c2"]),)
        settings, stores, _shared = self._repo_with_two_trees(tmp_path, layout=layers)
        odd = Ish(tmp_path / "repo" / "odd#name?x%20y", settings=settings)
        assert odd.index_exists(odd.path)
        assert odd.own_chunks() == 2
        assert list(odd.forget_own()) == [odd.path]
        assert not stores["odd#name?x%20y"].exists()

    def test_an_unknown_tree_is_an_error(self, tmp_path) -> None:

        settings = replace(Settings(), cache_dir=str(tmp_path / "idx"))
        with pytest.raises(LookupError, match="No stored index"):
            Ish(tmp_path / "nowhere", settings=settings).forget()

    def test_a_tree_outside_a_repository_just_goes(self, tmp_path) -> None:

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        indexes = tmp_path / "idx"
        tree = tmp_path / "alone"
        tree.mkdir()
        SqliteVectorStore(
            indexes / "alone.db", model_id="m", root=tree, ranker=rank
        ).close()
        settings = replace(Settings(), cache_dir=str(indexes))
        removed = Ish(tree, settings=settings).forget()
        assert indexes / "alone.db" in removed[tree]
        assert list(indexes.glob("*.db")) == []

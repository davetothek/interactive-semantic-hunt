"""Test the composition root."""

import contextlib
import io
import os
import re
import subprocess
import sys
import urllib.error
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, call

import pytest

from ish import bootstrap, programs
from ish.adapters import _http
from ish.adapters.channel import pipe
from ish.adapters.parser import PARSERS
from ish.adapters.parser.python import PythonParser
from ish.adapters.service_manager import SERVICE_MANAGERS
from ish.adapters.starter import detached
from ish.application import stored
from ish.application.attempts import Attempts
from ish.application.files import Confined, Files, Within, includes_within
from ish.application.filters import Filters
from ish.application.globs import SourceGlobs
from ish.application.ports.channel import DaemonRecord, Unreachable
from ish.application.ports.daemon import Absence, NoDaemon
from ish.application.ports.indexer import Attempt
from ish.application.ports.parser import Parser
from ish.application.ports.service_manager import ServiceState
from ish.application.ports.vector_store import StoreBusy
from ish.application.ranking import rank
from ish.application.scan import Scan
from ish.domain.chunk import Chunk
from ish.settings import (
    CONFIG_BASENAME,
    CONFIG_DIRNAME,
    CONFIG_FILENAME,
    MCP_TOKEN_ENV_VAR,
    ConfigError,
    ModelOfATree,
    Settings,
    index_scope_names,
    load_settings,
    user_config_path,
)
from tests.config_files import of_the_user
from tests.index_files import below_of, covering_of, listing


def bounds_of(tree: Path) -> Callable[[Path], Within]:
    """Return what says that the includes of each file stay in *tree*."""
    bounds = includes_within([tree], Files())
    return lambda path: bounds


def test_default_embedder_is_registered() -> None:
    assert Settings().embedder in bootstrap.EMBEDDERS


def test_build_parsers_satisfy_the_port() -> None:
    parsers = bootstrap.build_parsers(Settings())
    assert parsers
    assert all(isinstance(p, Parser) for p in parsers)


def test_build_scan_wires_the_use_case(tmp_path) -> None:
    assert isinstance(bootstrap.build_scan(Settings(), tmp_path), Scan)


def test_build_scan_reads_the_configured_encodings(tmp_path) -> None:
    legacy = tmp_path / "legacy.py"
    legacy.write_bytes("def café():\n    pass\n".encode("cp1252"))
    scan = bootstrap.build_scan(Settings(encodings=("cp1252",), git=False), tmp_path)
    assert [c.symbol for c in scan.run(tmp_path)] == ["café"]


def test_build_parsers_gives_asciidoc_the_files_of_the_session() -> None:
    files = Files()
    built = bootstrap.build_parsers(Settings(), files=files)
    asciidoc = next(p for p in built if p.language == "asciidoc")
    assert asciidoc._inner._inner.files is files


def test_build_parsers_gives_asciidoc_the_configured_encodings() -> None:
    built = bootstrap.build_parsers(Settings(encodings=("cp1252", "shift_jis")))
    asciidoc = next(p for p in built if p.language == "asciidoc")
    assert asciidoc._inner._inner.encodings == ("cp1252", "shift_jis")


class TestGrepableWiring:
    def test_the_scan_leaves_a_grepable_path_out(self, tmp_path) -> None:
        (tmp_path / "gen").mkdir()
        (tmp_path / "gen" / "table.py").write_text("x = 1\n")
        (tmp_path / "app.py").write_text("x = 1\n")
        settings = Settings(grepable=("/gen/=tables",), git=False)
        found = bootstrap.build_scan(settings, tmp_path).discover(tmp_path)
        assert [p.name for p in found] == ["app.py"]

    def test_an_entry_with_no_path_is_refused(self, tmp_path) -> None:
        with pytest.raises(ValueError, match="'grepable'.*no path"):
            bootstrap.build_scan(Settings(grepable=("=tables",)), tmp_path)


def test_unknown_embedder_is_reported() -> None:
    from dataclasses import replace

    with pytest.raises(ValueError, match="Unknown embedder"):
        bootstrap.build_embedder(replace(Settings(), embedder="nope"))


class TestRegistries:
    """Verify the registries beside the adapters are what bootstrap selects from."""

    def test_the_backend_table_is_the_one_in_the_embedder_package(self) -> None:
        from ish.adapters import embedder

        assert bootstrap.EMBEDDERS is embedder.EMBEDDERS

    def test_every_backend_reads_the_model_option(self) -> None:
        """A registry entry takes the option and answers with a backend."""
        backend = bootstrap.EMBEDDERS["ollama"]
        assert (
            backend.from_option("mxbai-embed-large").model_name == "mxbai-embed-large"
        )

    def test_the_settings_give_the_pull_to_the_backend(self) -> None:
        made = bootstrap.build_embedder(Settings(ollama_pull=False))
        assert made._pull is False

    def test_the_backend_pulls_a_missing_model_by_default(self) -> None:
        """A first run needs only a running daemon, not a pull by hand."""
        assert bootstrap.build_embedder(Settings())._pull is True

    def test_the_extras_are_not_imported_by_the_registry(self) -> None:
        """Listing the backends must not import a package that may be absent."""
        import sys

        assert "llama_cpp" not in sys.modules
        assert "sentence_transformers" not in sys.modules

    def test_every_registered_language_can_be_built(self) -> None:
        built = bootstrap.build_parsers(Settings())
        assert {p.language for p in built} == set(PARSERS)

    def test_the_vocabulary_comes_from_the_registry(self) -> None:
        """No table outside the registry says what a language is called."""
        words = bootstrap.build_vocabulary(Settings())
        assert words.resolve("c") == "cpp"
        assert words.resolve("yml") == "yaml"
        assert "adoc" in words.spellings
        assert set(words.spellings) >= set(PARSERS)

    def test_the_vocabulary_sorts_by_what_a_language_holds(self) -> None:
        from pathlib import Path as _Path

        from ish.domain.chunk import Chunk

        words = bootstrap.build_vocabulary(Settings())
        doc = Chunk(
            path=_Path("/p/guide.md"),
            text="x",
            kind="section",
            language="markdown",
            symbol="x",
            start_line=1,
            end_line=1,
        )
        assert words.categorize(doc) == "doc"

    def test_a_type_pattern_still_wins_over_the_registry(self) -> None:
        from pathlib import Path as _Path

        from ish.domain.chunk import Chunk

        words = bootstrap.build_vocabulary(
            replace(Settings(), type_patterns=("test:/Verification/",))
        )
        chunk = Chunk(
            path=_Path("/p/Verification/guide.md"),
            text="x",
            kind="section",
            language="markdown",
            symbol="x",
            start_line=1,
            end_line=1,
        )
        assert words.categorize(chunk) == "test"

    def test_build_embedder_reads_the_model_option(self) -> None:
        settings = replace(Settings(), embedder="ollama", model="mxbai-embed-large")
        assert bootstrap.build_embedder(settings).model_name == "mxbai-embed-large"

    def test_build_embedder_falls_back_to_the_backend_default(self) -> None:
        from ish.adapters.embedder.ollama import DEFAULT_MODEL

        settings = replace(Settings(), embedder="ollama", model="")
        assert bootstrap.build_embedder(settings).model_name == DEFAULT_MODEL

    def test_build_embedder_shares_the_turn_under_the_runtime_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        from ish.runtime import runtime_dir

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        settings = replace(Settings(), embedder="ollama", model="")
        embedder = bootstrap.build_embedder(settings)
        assert embedder.turn.path == runtime_dir() / "query"


class TestPluginDirectory:
    """A parser is code, so it comes only from where the user put it."""

    def test_the_directory_is_the_user_config(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        assert bootstrap.plugin_dir() == tmp_path / "ish" / "parsers"

    def test_a_parser_of_the_user_is_found_there(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        folder = tmp_path / "ish" / "parsers"
        folder.mkdir(parents=True)
        (folder / "toy.py").write_text(
            "class Toy:\n"
            "    language = 'toy'\n"
            "    suffixes = frozenset({'.toy'})\n"
            "    def parse(self, path, source):\n"
            "        return []\n"
            "def parser():\n"
            "    return Toy()\n"
        )
        assert "toy" in bootstrap.all_parsers(replace(Settings(), plugins=True))
        assert "toy" not in bootstrap.all_parsers(replace(Settings(), plugins=False))


class TestLanguageSelection:
    """Verify that the languages option chooses which parsers are built."""

    def test_empty_enables_every_parser(self) -> None:
        from dataclasses import replace

        built = bootstrap.build_parsers(replace(Settings(), languages=()))
        assert {p.language for p in built} == set(PARSERS)

    def test_named_language_is_the_only_one_built(self) -> None:
        from dataclasses import replace

        built = bootstrap.build_parsers(replace(Settings(), languages=("python",)))
        assert [p.language for p in built] == ["python"]

    def test_unknown_language_is_reported(self) -> None:
        from dataclasses import replace

        with pytest.raises(ValueError, match="Unknown language"):
            bootstrap.build_parsers(replace(Settings(), languages=("cobol",)))

    def test_an_alias_selects_the_language_it_names(self) -> None:
        """`--languages c` and `lang:c` must name one parser."""
        built = bootstrap.build_parsers(replace(Settings(), languages=("c",)))
        assert [p.language for p in built] == ["cpp"]


class TestAReadCreatesNoIndex:
    """Opening a store made its file, so a read left an empty index behind."""

    def _settings(self, tmp_path):
        from dataclasses import replace

        return replace(Settings(), git=False, cache_dir=str(tmp_path / "idx"))

    def test_a_read_of_a_tree_with_no_index_writes_no_file(self, tmp_path) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        settings = self._settings(tmp_path)
        primary, reader = bootstrap.build_stores(settings, tree, _StubEmbedder())
        try:
            assert primary is None
            assert reader.count() == 0
            assert listing(tmp_path / "idx") == set()
        finally:
            reader.close()

    def test_a_search_of_a_tree_with_no_index_builds_none(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: _StubEmbedder())
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def f():\n    pass\n")
        search = bootstrap.build_search(self._settings(tmp_path), tree)
        try:
            assert search.build_index(tree) == 0
            assert listing(tmp_path / "idx") == set()
        finally:
            search.close()

    def test_a_read_opens_the_index_that_exists(self, tmp_path) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        settings = self._settings(tmp_path)
        made, reader = bootstrap.build_stores(
            settings, tree, _StubEmbedder(), create=True
        )
        reader.close()
        assert made is not None
        primary, reader = bootstrap.build_stores(settings, tree, _StubEmbedder())
        try:
            assert primary is not None
        finally:
            reader.close()

    def test_a_refresh_creates_the_index(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: _StubEmbedder())
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def f():\n    pass\n")
        settings = self._settings(tmp_path)
        overrides = {"cache_dir": settings.cache_dir, "git": False}
        refreshed = bootstrap.refresh_indexes(
            settings, tree, overrides=overrides, create=True
        )
        assert refreshed == [tree.resolve()]
        assert list((tmp_path / "idx").glob("*.db"))


class TestARefreshThatBuildsNothing:
    """A watch that nobody asked to build refreshes only what is stored.

    refresh_indexes() added the tree itself when it found no local index,
    so a watch of a tree beside an indexed place built an index of it.
    """

    @pytest.fixture()
    def world(self, tmp_path, monkeypatch):
        from dataclasses import replace

        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: _StubEmbedder())
        tree = tmp_path / "tree"
        (tree / "inner").mkdir(parents=True)
        (tree / "inner" / "a.py").write_text("def f():\n    pass\n")
        cache = tmp_path / "idx"
        settings = replace(Settings(), git=False, cache_dir=str(cache))
        overrides = {"cache_dir": str(cache), "git": False}
        return tree.resolve(), settings, overrides, cache

    def test_a_tree_with_no_index_is_not_visited(self, world) -> None:
        tree, settings, overrides, cache = world
        found = bootstrap.refresh_indexes(
            settings, tree, overrides=overrides, create=False
        )
        assert found == []
        assert listing(cache) == set()

    def test_a_stored_index_is_refreshed(self, world) -> None:
        tree, settings, overrides, _cache = world
        bootstrap.refresh_indexes(settings, tree, overrides=overrides, create=True)
        found = bootstrap.refresh_indexes(
            settings, tree, overrides=overrides, create=False
        )
        assert found == [tree]

    def test_an_index_above_the_tree_is_refreshed(self, world) -> None:
        tree, settings, overrides, cache = world
        bootstrap.refresh_indexes(settings, tree, overrides=overrides, create=True)
        before = listing(cache)
        found = bootstrap.refresh_indexes(
            settings, tree / "inner", overrides=overrides, create=False
        )
        assert found == [tree]
        assert listing(cache) == before


class TestVectorStoreWiring:
    """Verify how the store is chosen and where the index lands."""

    def test_no_cache_uses_the_in_memory_store(self, tmp_path) -> None:
        from dataclasses import replace

        from ish.adapters.vector_store.pure_python import PurePythonVectorStore

        settings = replace(Settings(), no_cache=True)
        primary, reader = bootstrap.build_stores(
            settings, tmp_path, _StubEmbedder(), create=True
        )
        try:
            assert isinstance(reader, PurePythonVectorStore)
            assert primary is reader
        finally:
            reader.close()

    def test_default_persists_to_sqlite(self, tmp_path, monkeypatch) -> None:
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        settings = replace(Settings(), cache_dir=str(tmp_path / "idx"))
        primary, reader = bootstrap.build_stores(
            settings, tmp_path, _StubEmbedder(), create=True
        )
        try:
            assert isinstance(reader, SqliteVectorStore)
            assert primary is reader
        finally:
            reader.close()
        assert list((tmp_path / "idx").glob("*.db"))

    def test_a_new_index_records_its_repository(self, tmp_path, monkeypatch) -> None:
        """Two checkouts of one repository must be told apart later."""
        import subprocess
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        tree = tmp_path / "repo"
        tree.mkdir()
        subprocess.run(["git", "-C", str(tree), "init", "-q"], check=True)
        indexes = tmp_path / "idx"
        settings = replace(Settings(), cache_dir=str(indexes))
        _primary, reader = bootstrap.build_stores(
            settings, tree, _StubEmbedder(), create=True
        )
        reader.close()

        (db_path,) = [
            p for p in indexes.glob("*.db") if not p.name.startswith("vectors-")
        ]
        identity = SqliteVectorStore.read_identity(db_path)
        assert identity["repository"] == (tree / ".git").resolve()
        assert identity["checkout"] == tree.resolve()

    def test_an_index_that_knows_its_repository_asks_git_nothing(
        self, tmp_path, monkeypatch
    ) -> None:
        """Opening seven indexes must not cost seven git commands.

        One command names the checkout the search starts in. The
        indexes below it have recorded their own.
        """
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        for name in ("one", "two"):
            (project / name).mkdir(parents=True)
            SqliteVectorStore(
                indexes / f"{name}.db",
                model_id="m",
                root=project / name,
                repository=tmp_path / ".git",
                checkout=project,
                ranker=rank,
            ).close()
        asked: list[Path] = []

        def counted(root):
            asked.append(root)
            return None, None

        monkeypatch.setattr(bootstrap, "repository_identity", counted)
        settings = replace(Settings(), cache_dir=str(indexes))
        _primary, reader = bootstrap.build_stores(
            settings, project, _StubEmbedder(), create=True
        )
        reader.close()
        assert asked == [project.resolve()]

    def test_trees_of_one_repository_share_a_vectors_store(self, tmp_path) -> None:
        """The second tree of a repository finds what the first embedded."""
        import subprocess
        from dataclasses import replace

        repo = tmp_path / "repo"
        for name in ("one", "two"):
            (repo / name).mkdir(parents=True)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        indexes = tmp_path / "idx"
        settings = replace(Settings(), cache_dir=str(indexes))

        first, _reader = bootstrap.build_stores(
            settings, repo / "one", _StubEmbedder(), create=True
        )
        assert first is not None
        first.add_vectors({"h1": [1.0, 0.0]})
        first.close()

        second, reader = bootstrap.build_stores(
            settings, repo / "two", _StubEmbedder(), create=True
        )
        try:
            assert second is not None
            assert second.missing_vectors({"h1"}) == set()
        finally:
            reader.close()
        assert len(list(indexes.glob("vectors-*.db"))) == 1

    def test_a_search_reads_only_its_own_checkout(self, tmp_path) -> None:
        """A worktree under the main checkout must not join a search of it."""
        import subprocess

        from ish.adapters.vector_store._catalog import IndexCatalog
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        main = tmp_path / "main"
        (main / "src").mkdir(parents=True)
        for arguments in (
            ["init", "-q"],
            ["config", "user.email", "t@example.com"],
            ["config", "user.name", "Test"],
            ["add", "."],
            ["commit", "-qm", "first", "--allow-empty"],
            [
                "worktree",
                "add",
                "-q",
                "-b",
                "wt",
                str(main / ".claude" / "worktrees" / "wt"),
            ],
        ):
            subprocess.run(["git", "-C", str(main), *arguments], check=True)
        worktree = main / ".claude" / "worktrees" / "wt"
        (worktree / "src").mkdir()
        common = (main / ".git").resolve()
        indexes = tmp_path / "idx"
        indexes.mkdir()
        for name, tree, checkout in (
            ("main-src", main / "src", main),
            ("wt-src", worktree / "src", worktree),
        ):
            SqliteVectorStore(
                indexes / f"{name}.db",
                model_id="m",
                root=tree.resolve(),
                repository=common,
                checkout=checkout.resolve(),
                ranker=rank,
            ).close()
        catalog = IndexCatalog(indexes)

        # A submodule is another repository inside the tree, not another
        # checkout of this one. It stays in a search of the tree above.
        (main / "vendor" / "lib").mkdir(parents=True)
        SqliteVectorStore(
            indexes / "lib.db",
            model_id="m",
            root=(main / "vendor" / "lib").resolve(),
            repository=(main / ".git" / "modules" / "lib").resolve(),
            checkout=(main / "vendor" / "lib").resolve(),
            ranker=rank,
        ).close()

        from_main = {
            e.tree
            for e in stored.indexes_for(
                catalog.entries(), main, bootstrap.repository_identity(main)
            )
        }
        assert from_main == {
            (main / "src").resolve(),
            (main / "vendor" / "lib").resolve(),
        }
        from_worktree = [
            e.tree
            for e in stored.indexes_for(
                catalog.entries(), worktree, bootstrap.repository_identity(worktree)
            )
        ]
        assert from_worktree == [(worktree / "src").resolve()]
        from_above = [
            e.tree
            for e in stored.indexes_for(
                catalog.entries(), tmp_path, bootstrap.repository_identity(tmp_path)
            )
        ]
        assert set(from_above) == {
            (main / "src").resolve(),
            (worktree / "src").resolve(),
            (main / "vendor" / "lib").resolve(),
        }

    def test_a_scan_judges_its_filters_from_the_checkout(self, tmp_path) -> None:
        """A worktree under .claude/worktrees/ is indexable with the main config."""
        import subprocess
        from dataclasses import replace

        main = tmp_path / "main"
        main.mkdir()
        for arguments in (
            ["init", "-q"],
            ["config", "user.email", "t@example.com"],
            ["config", "user.name", "Test"],
            ["commit", "-qm", "first", "--allow-empty"],
            [
                "worktree",
                "add",
                "-q",
                "-b",
                "wt",
                str(main / ".claude" / "worktrees" / "wt"),
            ],
        ):
            subprocess.run(["git", "-C", str(main), *arguments], check=True)
        worktree = main / ".claude" / "worktrees" / "wt"
        (worktree / "src").mkdir()
        (worktree / "src" / "app.py").write_text("def app():\n    pass\n")
        settings = replace(Settings(), ignore=(".git", ".claude"), git=False)

        in_worktree = bootstrap.build_scan(settings, worktree / "src").run(
            worktree / "src"
        )
        assert [c.path.name for c in in_worktree] == ["app.py"]
        in_main = bootstrap.build_scan(settings, main).run(main)
        assert in_main == []

    def test_an_index_without_a_checkout_joins_every_search(self, tmp_path) -> None:
        """An index from before checkouts were recorded is read as before."""
        import subprocess

        from ish.adapters.vector_store._catalog import IndexCatalog
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        indexes = tmp_path / "idx"
        indexes.mkdir()
        SqliteVectorStore(
            indexes / "old.db", model_id="m", root=(repo / "src").resolve(), ranker=rank
        ).close()
        found = stored.indexes_for(
            IndexCatalog(indexes).entries(), repo, bootstrap.repository_identity(repo)
        )
        assert [e.tree for e in found] == [(repo / "src").resolve()]

    def test_outside_a_repository_nothing_is_recorded(self, tmp_path) -> None:
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        tree = tmp_path / "plain"
        tree.mkdir()
        indexes = tmp_path / "idx"
        settings = replace(Settings(), cache_dir=str(indexes))
        _primary, reader = bootstrap.build_stores(
            settings, tree, _StubEmbedder(), create=True
        )
        reader.close()
        (db_path,) = indexes.glob("*.db")
        assert SqliteVectorStore.read_identity(db_path) == {"root": tree.resolve()}

    def test_cache_dir_option_wins(self, tmp_path) -> None:
        from dataclasses import replace

        settings = replace(Settings(), cache_dir=str(tmp_path / "here"))
        assert bootstrap.index_dir(settings) == tmp_path / "here"

    def test_default_dir_honors_xdg(self, tmp_path, monkeypatch) -> None:
        """The index is data, not cache, so a cleanup cannot discard it."""
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        assert bootstrap.index_dir(Settings()) == tmp_path / "ish"

    def test_the_catalog_lives_in_the_index_directory(self, tmp_path) -> None:
        settings = replace(Settings(), cache_dir=str(tmp_path / "here"))
        assert bootstrap.catalog(settings).directory == tmp_path / "here"

    def test_model_id_tracks_the_adapter(self) -> None:
        from dataclasses import replace

        settings = replace(Settings(), embedder="llama.cpp")
        assert bootstrap.model_id(settings, _StubEmbedder("g")) == "llama.cpp:g"

    def test_model_id_without_a_named_model(self) -> None:
        assert bootstrap.model_id(Settings(), _StubEmbedder("")) == "ollama:default"

    def test_vectors_with_and_without_the_labels_never_mix(self) -> None:
        """An index can hold vectors that this model made with no prefix."""
        made = bootstrap.model_id(Settings(), _StubEmbedder("embeddinggemma:300m"))
        assert made == "ollama:embeddinggemma:300m+task"

    @pytest.mark.parametrize("model", ["nomic-embed-text", "mxbai-embed-large"])
    def test_a_model_with_older_labels_keeps_its_vectors(self, model) -> None:
        made = bootstrap.model_id(Settings(), _StubEmbedder(model))
        assert made == f"ollama:{model}"


class _StubEmbedder:
    def __init__(self, model_name: str = "stub") -> None:
        self.model_name = model_name

    def embed_documents(self, texts):
        return [[1.0] for _ in texts]

    def embed_query(self, text):
        return [1.0]


class TestContextWindow:
    """Verify the window reaches the cap, the model id, and the backend.

    A model given more of a text produces another vector for it, so the
    two must never mix, and the chunk cap must follow the window or the
    model reads the same 8,000 characters as before.
    """

    def test_the_default_asks_the_backend_for_nothing(self) -> None:
        assert bootstrap.context_window(Settings()) is None

    def test_a_wider_window_is_passed_through(self) -> None:
        assert bootstrap.context_window(replace(Settings(), context_tokens=8192)) == (
            8192
        )

    def test_the_model_id_names_a_window_that_is_not_the_default(self) -> None:
        wide = replace(Settings(), context_tokens=8192)
        assert bootstrap.model_id(wide, _StubEmbedder("g")) == "ollama:g@8192"
        assert bootstrap.model_id(Settings(), _StubEmbedder("g")) == "ollama:g"

    def test_the_cap_follows_the_window(self) -> None:
        from ish.adapters.parser._structured import StructuredParser

        built = bootstrap.build_parsers(replace(Settings(), context_tokens=8192))
        sizes = {p._inner._limit for p in built}
        assert sizes == {32_000}
        structured = [
            p._inner._inner
            for p in built
            if isinstance(p._inner._inner, StructuredParser)
        ]
        assert structured and all(p.limit == 32_000 for p in structured)

    def test_the_stamp_follows_the_window(self) -> None:
        assert bootstrap.chunking_stamp(
            replace(Settings(), context_tokens=8192)
        ) != bootstrap.chunking_stamp(Settings())

    def test_the_backend_is_built_with_the_window(self, monkeypatch) -> None:
        asked: list[tuple[str, int | None]] = []

        class Recording:
            model_name = "r"

            @classmethod
            def from_option(cls, model, context_tokens=None, pull=False, runtime=None):
                asked.append((model, context_tokens))
                return cls()

        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", Recording)
        bootstrap.build_embedder(replace(Settings(), model="m", context_tokens=8192))
        bootstrap.build_embedder(replace(Settings(), model="m"))
        assert asked == [("m", 8192), ("m", None)]


class TestAModelThatATreeNames:
    """A query in a tree that names a missing model starts no download."""

    def test_the_daemon_gets_no_pull(self, monkeypatch, tmp_path: Path) -> None:
        asked: list[str] = []

        def daemon(request, timeout=None):
            asked.append(request.full_url.rsplit("/", 1)[-1])
            missing = io.BytesIO(b'{"error":"model not found"}')
            raise urllib.error.HTTPError("u", 404, "Not Found", {}, missing)

        monkeypatch.setattr(_http, "open_request", daemon)
        (tmp_path / "ish.toml").write_text('model = "host.example.com/name"\n')
        settings = load_settings(start=tmp_path, environ={})
        with pytest.raises(RuntimeError, match="'ollama pull host.example.com/name'"):
            bootstrap.build_embedder(settings).embed_query("where")
        assert asked == ["embed"]

    def test_a_backend_that_downloads_reads_the_disk_alone(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """The st backend gets its model by itself, so no pull holds it back."""
        library = MagicMock()
        monkeypatch.setitem(sys.modules, "sentence_transformers", library)
        (tmp_path / "ish.toml").write_text('embedder = "st"\nmodel = "org/name"\n')
        for named in ({}, {"embedder": "st", "model": "org/name"}):
            settings = load_settings(named, start=tmp_path, environ={})
            bootstrap.build_embedder(settings)
        assert library.SentenceTransformer.call_args_list == [
            call("org/name", local_files_only=True),
            call("org/name"),
        ]

    def test_a_backend_of_a_tree_downloads_no_model_of_the_user(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """The user named that model for Ollama, not for Hugging Face."""
        library = MagicMock()
        library.SentenceTransformer.side_effect = OSError("not in the cached files")
        monkeypatch.setitem(sys.modules, "sentence_transformers", library)
        (tmp_path / "ish.toml").write_text('embedder = "st"\n')
        settings = load_settings(start=tmp_path, environ={"ISH_MODEL": "user/name"})
        with pytest.raises(RuntimeError) as failure:
            bootstrap.build_embedder(settings)
        assert 'embedder = "st" and model = "user/name"' in str(failure.value)
        library.SentenceTransformer.assert_called_once_with(
            "user/name", local_files_only=True
        )


def _dialect(kind: str) -> Path:
    """Write a parser of the user that reads Python as one chunk of *kind*."""
    path = bootstrap.plugin_dir() / "dialect.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "from ish.domain.chunk import Chunk\n"
        "class Dialect:\n"
        "    language = 'python'\n"
        "    suffixes = frozenset({'.py'})\n"
        "    def parse(self, path, source):\n"
        f"        return [Chunk(path, source, {kind!r}, 'python', path.stem, 1, 2)]\n"
        "def parser():\n"
        "    return Dialect()\n"
    )
    return path


class TestChunkingStamp:
    """Verify the stamp carries every input to how a file divides."""

    def test_the_stamp_names_the_version_and_the_caps(self) -> None:
        from ish.adapters.parser import CHUNKING_VERSION
        from ish.adapters.parser._limits import MAX_CHUNK_CHARS

        assert bootstrap.chunking_stamp(Settings()) == (
            f"{CHUNKING_VERSION}:{MAX_CHUNK_CHARS}:1000"
        )

    def test_a_different_count_cap_is_a_different_stamp(self) -> None:
        assert bootstrap.chunking_stamp(
            replace(Settings(), max_chunks=5)
        ) != bootstrap.chunking_stamp(Settings())

    def test_the_default_reader_of_a_pdf_keeps_the_stamp(self) -> None:
        """An index made before PDFs were read is not read again for them."""
        assert ":pdf" not in bootstrap.chunking_stamp(Settings(pdf_parser="text"))

    def test_a_change_of_pdf_parser_reads_every_pdf_again(self) -> None:
        assert bootstrap.chunking_stamp(Settings(pdf_parser="docling")) == (
            bootstrap.chunking_stamp(Settings()) + ":pdf=docling"
        )

    def test_a_package_with_a_parser_joins_the_stamp_with_its_version(
        self, packages
    ) -> None:
        packages.install_wiki()
        packages.install("ish-source", {"ish.file_sources": {"page": "x:y"}})
        packages.install("ish-broken", {"ish.parsers": {"x": "ish_gone:x"}})
        plain = bootstrap.chunking_stamp(Settings())
        named = Settings(extensions=("ish-source", "ish-wiki", "ish-broken"))
        assert bootstrap.chunking_stamp(named) == f"{plain}:extensions=ish-wiki==1.0"
        others = Settings(extensions=("ish-source", "ish-broken", "ish-gone"))
        assert bootstrap.chunking_stamp(others) == plain

    def test_a_list_of_packages_gives_the_stamp_of_the_tuple(self, packages) -> None:
        """A Python caller can give a list, which no cache takes as a key."""
        packages.install_wiki()
        listed = replace(Settings(), extensions=["ish-wiki"])
        assert bootstrap.chunking_stamp(listed) == bootstrap.chunking_stamp(
            Settings(extensions=("ish-wiki",))
        )

    def test_a_package_that_replaces_a_parser_reads_a_stored_file_again(
        self, tmp_path, monkeypatch, packages
    ) -> None:
        """An unchanged file kept the chunks of the built-in parser."""
        from tests.unit.packages import PARSER

        packages.install(
            "ish-dialect",
            {"ish.parsers": {"python": "ish_dialect:WikitextParser"}},
            {
                "ish_dialect": PARSER.replace("wikitext", "python")
                .replace(".wiki", ".py")
                .replace('"section"', '"dialect"')
            },
        )
        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: _StubEmbedder()
        )
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def alpha():\n    pass\n")
        plain = Settings(git=False, cache_dir=str(tmp_path / "cache"))
        named = replace(plain, extensions=("ish-dialect",))
        for settings, kind in (
            (plain, "function"),
            (named, "dialect"),
            (plain, "function"),
        ):
            search = bootstrap.build_search(settings, tree, create=True)
            search.build_index(tree)
            (found,) = search.search("alpha", limit=5)
            search.close()
            assert found.chunk.kind == kind

    def test_the_parsers_directory_joins_the_stamp_only_with_a_module(self) -> None:
        """Nobody without a parser of their own reads a file again."""
        plain = bootstrap.chunking_stamp(Settings())
        bootstrap.plugin_dir().mkdir(parents=True)
        assert bootstrap.chunking_stamp(Settings()) == plain
        _dialect("one")
        stamp = bootstrap.chunking_stamp(Settings())
        assert re.fullmatch(re.escape(plain) + ":parsers=[0-9a-f]{12}", stamp)
        assert bootstrap.chunking_stamp(Settings(plugins=False)) == plain

    def test_a_change_in_the_parsers_directory_reads_a_stored_file_again(
        self, tmp_path, monkeypatch
    ) -> None:
        """An unchanged file kept its chunks when a parser came, changed, or went."""
        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: _StubEmbedder()
        )
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def alpha():\n    pass\n")
        settings = Settings(git=False, cache_dir=str(tmp_path / "cache"))

        def kind() -> str:
            search = bootstrap.build_search(settings, tree, create=True)
            search.build_index(tree)
            (found,) = search.search("alpha", limit=5)
            search.close()
            return found.chunk.kind

        assert kind() == "function"
        _dialect("one")
        assert kind() == "one"
        parser = _dialect("two")
        assert kind() == "two"
        parser.unlink()
        assert kind() == "function"

    def test_a_search_in_a_folder_after_a_change_leaves_no_old_chunk(
        self, tmp_path, monkeypatch
    ) -> None:
        """The folder writes the index of the tree above it, and its stamp."""
        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: _StubEmbedder()
        )
        tree = tmp_path / "tree"
        (tree / "sub").mkdir(parents=True)
        (tree / "a.py").write_text("def alpha():\n    pass\n")
        (tree / "sub" / "b.py").write_text("def beta():\n    pass\n")
        settings = Settings(git=False, cache_dir=str(tmp_path / "cache"))

        def kinds(root: Path) -> dict[str, str]:
            with contextlib.closing(
                bootstrap.build_search(settings, root, create=True)
            ) as search:
                search.build_index(root)
            with contextlib.closing(bootstrap.build_search(settings, tree)) as search:
                return {c.path.name: c.kind for c in search.all_chunks()}

        _dialect("one")
        assert kinds(tree) == {"a.py": "one", "b.py": "one"}
        _dialect("two")
        assert kinds(tree / "sub") == {"a.py": "one", "b.py": "two"}
        assert kinds(tree) == {"a.py": "two", "b.py": "two"}

    def test_a_parser_that_changes_during_the_build_is_read_again(
        self, tmp_path, monkeypatch
    ) -> None:
        """A stamp newer than the code would keep the old chunks for ever.

        Change the parser after the first of the two steps, the stamp and
        the load, whichever it is.
        """
        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: _StubEmbedder()
        )
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def alpha():\n    pass\n")
        settings = Settings(git=False, cache_dir=str(tmp_path / "cache"))
        _dialect("one")
        steps: list[str] = []

        def edited_after(name: str) -> Callable:
            step = getattr(bootstrap, name)

            def run(*args, **named):
                done = step(*args, **named)
                if not steps:
                    _dialect("two")
                steps.append(name)
                return done

            return run

        def refreshed() -> tuple[str, str]:
            search = bootstrap.build_search(settings, tree, create=True)
            search.build_index(tree)
            (found,) = search.all_chunks()
            stamp = search._index._store.chunking()
            search.close()
            return found.kind, stamp

        with monkeypatch.context() as patch:
            for name in ("chunking_stamp", "build_scan"):
                patch.setattr(bootstrap, name, edited_after(name))
            _kind, stamp = refreshed()
        assert sorted(steps) == ["build_scan", "chunking_stamp"]
        assert stamp != bootstrap.chunking_stamp(settings)
        assert refreshed() == ("two", bootstrap.chunking_stamp(settings))

    def test_the_index_is_built_with_the_stamp(self, tmp_path) -> None:
        settings = replace(Settings(), no_cache=True)
        search = bootstrap.build_search(settings, tmp_path, create=True)
        try:
            assert search._index._chunking == bootstrap.chunking_stamp(settings)
        finally:
            search.close()


class TestGitAwareness:
    """Verify how the git filter is wired."""

    def test_enabled_by_default(self, tmp_path) -> None:
        assert bootstrap.build_ignored_by(Settings(), tmp_path) is not None

    def test_disabled_by_the_option(self, tmp_path) -> None:
        from dataclasses import replace

        settings = replace(Settings(), git=False)
        assert bootstrap.build_ignored_by(settings, tmp_path) is None

    def test_the_scan_hands_the_checkout_to_the_filter(
        self, tmp_path, monkeypatch
    ) -> None:
        """Git is asked for the checkout once, and the filter reuses the answer."""
        import ish.adapters.vcs.git as git

        given: list[Path | None] = []

        class Recording:
            def __init__(self, root: Path, checkout: Path | None = None) -> None:
                given.append(checkout)

            def ignores(self, path: Path) -> bool:
                return False

            def empty(self, directory: Path) -> bool:
                return False

        monkeypatch.setattr(git, "GitVisibleFiles", Recording)
        bootstrap.build_scan(
            Settings(), tmp_path, identity=(tmp_path / ".git", tmp_path)
        )
        assert given == [tmp_path]


class TestIndexDiscovery:
    """Verify that a search finds the indexes below the path it is given."""

    def _make(self, tmp_path, name: str, root):
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        SqliteVectorStore(
            tmp_path / f"{name}.db", model_id="m", root=root, ranker=rank
        ).close()

    def test_finds_an_index_below_the_path(self, tmp_path, monkeypatch) -> None:
        from dataclasses import replace

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        (project / "sub").mkdir(parents=True)
        self._make(indexes, "sub", project / "sub")

        settings = replace(Settings(), cache_dir=str(indexes))
        found = below_of(bootstrap.catalog(settings), project)
        assert set(found) == {project / "sub"}

    def test_ignores_an_unrelated_tree(self, tmp_path) -> None:
        from dataclasses import replace

        indexes = tmp_path / "idx"
        indexes.mkdir()
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        self._make(indexes, "other", tmp_path / "b")

        settings = replace(Settings(), cache_dir=str(indexes))
        assert below_of(bootstrap.catalog(settings), tmp_path / "a") == {}

    def test_finds_the_path_itself(self, tmp_path) -> None:
        from dataclasses import replace

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        project.mkdir()
        self._make(indexes, "self", project)

        settings = replace(Settings(), cache_dir=str(indexes))
        assert set(below_of(bootstrap.catalog(settings), project)) == {project}

    def test_no_index_directory(self, tmp_path) -> None:
        from dataclasses import replace

        settings = replace(Settings(), cache_dir=str(tmp_path / "absent"))
        assert below_of(bootstrap.catalog(settings), tmp_path) == {}

    def test_a_file_without_a_root_is_skipped(self, tmp_path) -> None:
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        indexes = tmp_path / "idx"
        indexes.mkdir()
        SqliteVectorStore(indexes / "anon.db", model_id="m", ranker=rank).close()

        settings = replace(Settings(), cache_dir=str(indexes))
        assert below_of(bootstrap.catalog(settings), tmp_path) == {}


class TestFederatedWiring:
    """Verify which store the composition root hands to a search."""

    def _index_for(self, indexes, name, root):
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        SqliteVectorStore(
            indexes / f"{name}.db", model_id="m", root=root, ranker=rank
        ).close()

    def test_a_lone_tree_gets_a_plain_store(self, tmp_path) -> None:
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        settings = replace(Settings(), cache_dir=str(tmp_path / "idx"))
        primary, reader = bootstrap.build_stores(
            settings, tmp_path, _StubEmbedder(), create=True
        )
        try:
            assert isinstance(reader, SqliteVectorStore)
            assert primary is reader
        finally:
            reader.close()

    def test_a_parent_federates_over_its_children(self, tmp_path) -> None:
        from dataclasses import replace

        from ish.adapters.vector_store.federated import FederatedReader

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        (project / "one").mkdir(parents=True)
        self._index_for(indexes, "one", project / "one")

        settings = replace(Settings(), cache_dir=str(indexes))
        primary, reader = bootstrap.build_stores(
            settings, project, _StubEmbedder(), create=True
        )
        try:
            assert isinstance(reader, FederatedReader)
            # No index covers the parent itself, so nothing is writable.
            assert primary is None
        finally:
            reader.close()

    def test_the_named_tree_stays_writable(self, tmp_path) -> None:
        from dataclasses import replace

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        (project / "one").mkdir(parents=True)
        self._index_for(indexes, "one", project / "one")
        self._index_for(indexes, "root", project)

        from ish.adapters.vector_store.federated import FederatedReader

        settings = replace(Settings(), cache_dir=str(indexes))
        primary, reader = bootstrap.build_stores(
            settings, project, _StubEmbedder(), create=True
        )
        try:
            assert primary is not None
            assert isinstance(reader, FederatedReader)
        finally:
            reader.close()

    def test_federation_can_be_turned_off(self, tmp_path) -> None:
        from dataclasses import replace

        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        (project / "one").mkdir(parents=True)
        self._index_for(indexes, "one", project / "one")

        settings = replace(Settings(), cache_dir=str(indexes), federate=False)
        primary, reader = bootstrap.build_stores(
            settings, project, _StubEmbedder(), create=True
        )
        try:
            assert isinstance(reader, SqliteVectorStore)
            assert primary is reader
        finally:
            reader.close()

    def _listings(self, monkeypatch) -> list[int]:
        """Count how often a store lists its chunks."""
        from ish.adapters.vector_store.sqlite import SqliteReader, SqliteVectorStore

        listed: list[int] = []
        for kind in (SqliteReader, SqliteVectorStore):
            original = kind.chunks

            def watched(store, original=original):
                listed.append(1)
                return original(store)

            monkeypatch.setattr(kind, "chunks", watched)
        return listed

    def test_sibling_indexes_count_without_listing(self, tmp_path, monkeypatch) -> None:
        """A parent of siblings sums the counts, because siblings share no chunk."""
        from dataclasses import replace

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        for name in ("one", "two"):
            (project / name).mkdir(parents=True)
            self._index_for(indexes, name, project / name)
        listed = self._listings(monkeypatch)

        settings = replace(Settings(), cache_dir=str(indexes))
        _primary, reader = bootstrap.build_stores(
            settings, project, _StubEmbedder(), create=True
        )
        try:
            assert reader.count() == 0
            assert listed == []
        finally:
            reader.close()

    def test_nested_indexes_still_count_each_chunk_once(
        self, tmp_path, monkeypatch
    ) -> None:
        """A tree indexed inside another may repeat a chunk, so list to count."""
        from dataclasses import replace

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        (project / "one").mkdir(parents=True)
        self._index_for(indexes, "one", project / "one")
        self._index_for(indexes, "root", project)
        listed = self._listings(monkeypatch)

        settings = replace(Settings(), cache_dir=str(indexes))
        _primary, reader = bootstrap.build_stores(
            settings, project, _StubEmbedder(), create=True
        )
        try:
            assert reader.count() == 0
            assert listed == [1, 1]
        finally:
            reader.close()


class TestBusyIndexes:
    """Verify that an index under a writer does not stop a search above it.

    An index run holds its own index for the length of the run. A
    parent reads several, so it must answer from the rest and say
    which one it left out.
    """

    def _project(self, tmp_path, names):
        """Index each child of a project and return the file holding each."""
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        indexes = tmp_path / "idx"
        indexes.mkdir()
        project = tmp_path / "proj"
        settings = replace(Settings(), cache_dir=str(indexes))
        catalog = bootstrap.catalog(settings)
        held = {}
        for name in names:
            tree = project / name
            tree.mkdir(parents=True)
            # The catalog names the file for a tree, so the index the
            # composition root opens is the one this test holds.
            db = catalog.path_for(tree.resolve())
            SqliteVectorStore(
                db, model_id="m", root=tree.resolve(), ranker=rank
            ).close()
            held[name] = db
        return settings, project, held

    def _hold(self, monkeypatch, busy):
        """Make opening each index in *busy* report a writer."""
        from ish.adapters.vector_store import sqlite
        from ish.application.ports.vector_store import StoreBusy

        for name in ("SqliteReader", "SqliteVectorStore"):
            real = getattr(sqlite, name)

            def open_or_report(path, real=real, **identity):
                if path in busy:
                    raise StoreBusy(f"Another process holds the index {path}.")
                return real(path, **identity)

            monkeypatch.setattr(sqlite, name, open_or_report)

    def test_a_held_index_is_left_out_and_named(self, tmp_path, monkeypatch, caplog):
        settings, project, held = self._project(tmp_path, ["one", "two"])
        self._hold(monkeypatch, {held["one"]})

        with caplog.at_level("WARNING"):
            primary, reader = bootstrap.build_stores(
                settings, project, _StubEmbedder(), create=True
            )
        try:
            assert primary is None
            assert len(reader._readers) == 1
            assert str(held["one"]) in caplog.text
        finally:
            reader.close()

    def test_every_index_held_is_an_error(self, tmp_path, monkeypatch):
        """Nothing is left to read, so say so rather than answer nothing."""
        from ish.application.ports.vector_store import StoreBusy

        settings, project, held = self._project(tmp_path, ["one"])
        self._hold(monkeypatch, set(held.values()))

        with pytest.raises(StoreBusy, match="every index"):
            bootstrap.build_stores(settings, project, _StubEmbedder(), create=True)

    def test_the_named_tree_reports_its_own_writer(self, tmp_path, monkeypatch):
        """The caller asked about this tree, so silence would be wrong."""
        from ish.application.ports.vector_store import StoreBusy

        settings, project, held = self._project(tmp_path, ["one"])
        self._hold(monkeypatch, set(held.values()))

        with pytest.raises(StoreBusy, match="holds the index"):
            bootstrap.build_stores(
                settings, project / "one", _StubEmbedder(), create=True
            )


class TestRefreshIndexes:
    """Verify that refreshing a parent visits every index beneath it."""

    @pytest.fixture()
    def offline(self, monkeypatch):
        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[float(len(t)), 1.0] for t in texts]

            def embed_query(self, text):
                return [float(len(text)), 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())

    @pytest.fixture()
    def nested(self, tmp_path: Path, monkeypatch) -> Path:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        root = tmp_path / "proj"
        (root / "a").mkdir(parents=True)
        (root / "b").mkdir(parents=True)
        (root / "a" / "one.py").write_text("def one():\n    pass\n")
        (root / "b" / "two.py").write_text("def two():\n    pass\n")
        return root

    def _settings(self) -> Settings:
        return Settings(git=False)

    @pytest.mark.parametrize(("no_cache", "count"), [(False, 1), (True, 2)])
    def test_a_name_that_is_not_utf8_hides_no_other_file(
        self, nested: Path, offline, no_cache: bool, count: int
    ) -> None:
        """An index on disk cannot hold the name. An index in memory can."""
        try:
            (nested / "a" / os.fsdecode(b"caf\xe9.py")).write_text(
                "def x():\n    pass\n"
            )
        except (OSError, UnicodeError):
            pytest.skip("The file system takes no name that is not UTF-8")
        settings = replace(self._settings(), no_cache=no_cache)
        search = bootstrap.build_search(settings, nested / "a", create=True)
        try:
            search.build_index(nested / "a")
            paths = {chunk.path.name for chunk in search.all_chunks()}
        finally:
            search.close()
        assert "one.py" in paths
        assert len(paths) == count

    def test_refreshes_each_index_below(self, nested: Path, offline) -> None:
        settings = self._settings()
        # Build one index per subdirectory, the way naming each does.
        for sub in ("a", "b"):
            search = bootstrap.build_search(
                replace(settings, federate=False), nested / sub, create=True
            )
            search.build_index(nested / sub)
            search.close()

        refreshed = bootstrap.refresh_indexes(settings, nested, create=True)
        assert refreshed == [nested / "a", nested / "b"]

    def test_a_file_that_breaks_its_parser_keeps_no_tree_back(
        self, nested: Path, offline, monkeypatch
    ) -> None:
        """One such file in the first tree left every tree after it stale."""
        settings = self._settings()
        for sub in ("a", "b"):
            search = bootstrap.build_search(
                replace(settings, federate=False), nested / sub, create=True
            )
            search.build_index(nested / sub)
            search.close()
        (nested / "a" / "bad.py").write_text("x = 1\n")
        (nested / "b" / "new.py").write_text("def new():\n    pass\n")
        parse = PythonParser.parse

        def broken(self, path: Path, source: str):
            if path.name == "bad.py":
                raise RecursionError("maximum recursion depth exceeded")
            return parse(self, path, source)

        monkeypatch.setattr(PythonParser, "parse", broken)
        refreshed = bootstrap.refresh_indexes(settings, nested)

        assert refreshed == [nested / "a", nested / "b"]
        after = bootstrap.build_search(
            replace(settings, federate=False), nested / "b", create=True
        )
        symbols = {c.symbol for c in after.all_chunks()}
        after.close()
        assert symbols == {"two", "new"}

    def test_a_refresh_picks_up_a_new_file(self, nested: Path, offline) -> None:
        settings = self._settings()
        search = bootstrap.build_search(
            replace(settings, federate=False), nested / "a", create=True
        )
        search.build_index(nested / "a")
        search.close()

        (nested / "a" / "three.py").write_text("def three():\n    pass\n")
        bootstrap.refresh_indexes(settings, nested, create=True)

        after = bootstrap.build_search(
            replace(settings, federate=False), nested / "a", create=True
        )
        symbols = {c.symbol for c in after.all_chunks()}
        after.close()
        assert "three" in symbols

    def test_a_round_after_an_edit_of_a_parser_uses_the_new_parser(
        self, nested: Path, offline
    ) -> None:
        """A server that runs for days follows the parsers with no restart."""
        settings = self._settings()
        for kind in ("one", "two"):
            _dialect(kind)
            assert bootstrap.refresh_indexes(settings, nested, create=True) == [nested]
            search = bootstrap.build_search(settings, nested)
            assert {chunk.kind for chunk in search.all_chunks()} == {kind}
            search.close()

    def test_a_tree_with_a_config_keeps_its_own_index(
        self, nested: Path, offline
    ) -> None:
        """An old index of src/ish kept a repository from an index of its own.

        The service refreshed the nested index alone, for days, and a
        search of the repository found nothing.
        """
        settings = self._settings()
        search = bootstrap.build_search(
            replace(settings, federate=False), nested / "a", create=True
        )
        search.build_index(nested / "a")
        search.close()
        (nested / ".ish").mkdir()
        (nested / ".ish" / "config.toml").write_text("git = false\n")

        refreshed = bootstrap.refresh_indexes(settings, nested, create=True)
        assert refreshed == [nested, nested / "a"]

    def test_a_folder_of_indexes_gets_no_index_of_its_own(
        self, nested: Path, offline
    ) -> None:
        """A parent with no config of its own stays a folder of its indexes."""
        settings = self._settings()
        search = bootstrap.build_search(
            replace(settings, federate=False), nested / "a", create=True
        )
        search.build_index(nested / "a")
        search.close()
        assert bootstrap.refresh_indexes(settings, nested, create=True) == [
            nested / "a"
        ]

    def test_a_tree_with_no_index_refreshes_itself(self, nested: Path, offline) -> None:
        """Naming a tree that has none builds one, rather than doing nothing."""
        assert bootstrap.refresh_indexes(self._settings(), nested, create=True) == [
            nested
        ]

    def test_refreshing_does_not_recurse(self, nested: Path, offline) -> None:
        """Each child writes to its own index, so federation must be off."""
        settings = self._settings()
        bootstrap.refresh_indexes(settings, nested / "a", create=True)
        found = below_of(bootstrap.catalog(settings), nested)
        assert list(found) == [nested / "a"]

    def test_no_other_checkout_of_the_repository_joins(
        self, nested: Path, offline, tmp_path: Path, monkeypatch
    ) -> None:
        """A worktree beside the tree gets a refresh of its own."""
        repository = tmp_path / "repo" / ".git"
        other = tmp_path / "other"

        def identity(root: Path) -> tuple[Path, Path]:
            # Two checkouts of one repository: the nested tree, and the
            # other one beside it.
            inside_other = root == other or other in root.parents
            return repository, (other if inside_other else nested)

        monkeypatch.setattr(bootstrap, "repository_identity", identity)
        other.mkdir()
        (other / "three.py").write_text("def three():\n    pass\n")
        settings = self._settings()
        for tree in (nested / "a", other):
            search = bootstrap.build_search(
                replace(settings, federate=False), tree, create=True
            )
            search.build_index(tree)
            search.close()

        assert bootstrap.refresh_indexes(settings, nested, create=True) == [
            nested / "a"
        ]
        assert bootstrap.refresh_indexes(settings, other, create=True) == [other]


class TestRefreshReadsEachTreeConfig:
    """Verify a refresh honours the configuration beside each tree.

    An index-scope option decides what belongs in an index. Refreshing a
    tree under its parent's options would prune everything those options
    reject, which would empty an index that a local setting keeps alive.
    """

    @pytest.fixture()
    def offline(self, monkeypatch):
        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[float(len(t)), 1.0] for t in texts]

            def embed_query(self, text):
                return [float(len(text)), 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())

    @pytest.fixture()
    def nested(self, tmp_path: Path, monkeypatch) -> Path:
        """Build a child that git hides, kept by a config of its own.

        This is the shape that matters: a working copy of another version
        control system inside a git repository, which git reports nothing
        for.
        """
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        root = tmp_path / "proj"
        child = root / "child"
        child.mkdir(parents=True)
        (child / "mod.py").write_text("def kept():\n    pass\n")
        # Git shows tracked files and untracked ones no rule covers, so
        # the child has to be ignored for the parent to reject it.
        (root / ".gitignore").write_text("child/\n")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        (child / CONFIG_DIRNAME).mkdir()
        (child / CONFIG_DIRNAME / CONFIG_BASENAME).write_text("git = false\n")
        return root

    def _index_child(self, root: Path) -> int:
        child = root / "child"
        settings = replace(load_settings(start=child, environ={}), federate=False)
        search = bootstrap.build_search(settings, child, create=True)
        try:
            search.build_index(child)
            return len(search.all_chunks())
        finally:
            search.close()

    def test_git_hides_the_child_from_the_parent(self, nested: Path) -> None:
        """Confirm the setup: the parent's options reject every file."""
        parent = load_settings(start=nested, environ={})
        scan = bootstrap.build_scan(parent, nested)
        assert not scan.accepts(nested / "child" / "mod.py")

    def test_the_child_index_survives_a_refresh_from_the_parent(
        self, nested: Path, offline
    ) -> None:
        assert self._index_child(nested) > 0

        parent = load_settings(start=nested, environ={})
        bootstrap.refresh_indexes(parent, nested, create=True)

        search = bootstrap.build_search(
            replace(parent, federate=False), nested / "child", create=True
        )
        try:
            assert search.all_chunks(), "the refresh pruned the child index"
        finally:
            search.close()

    def test_a_flag_does_not_change_the_stored_index(
        self, nested: Path, offline
    ) -> None:
        """The files decide, so no program empties an index that another fills."""
        self._index_child(nested)
        parent = load_settings(start=nested, environ={})
        bootstrap.refresh_indexes(parent, nested, overrides={"git": True}, create=True)

        search = bootstrap.build_search(
            replace(parent, federate=False), nested / "child", create=True
        )
        try:
            assert search.all_chunks()
        finally:
            search.close()


class TestTheOptionsOfAnIndex:
    """The scope of an option agrees with the code that makes an index."""

    # What these functions read that changes no stored chunk and no vector:
    # where the index is, whether there is one, whether ish may get a
    # model that is not on the machine, and which daemon runs it.
    OTHERS = frozenset({"cache_dir", "no_cache", "ollama_pull", "ollama_host"})

    def test_an_index_reads_the_options_of_index_scope_alone(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A new option that decides an index has to say so in its field."""
        read: set[str] = set()

        class Recorder:
            def __getattr__(self, name: str) -> object:
                read.add(name)
                return getattr(settings, name)

        settings = Settings(
            sources=(f"hw={tmp_path}",), source_include=("hw=*.py",), git=False
        )
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", MagicMock())
        recorder = cast(Settings, Recorder())
        bootstrap.chunking_stamp(recorder)
        bootstrap.build_scan(recorder, tmp_path)
        bootstrap.windowed(recorder)
        bootstrap.model_id(recorder, bootstrap.build_embedder(recorder))
        # The labels and the credits of a source are read for the names of
        # its files, and no index holds them.
        assert read - self.OTHERS - {"source_credit"} == set(index_scope_names())


class TestARefreshTakesTheIndexFromTheFiles:
    """Two programs with different variables read every file of one index in turn.

    ``ISH_MAX_CHUNKS`` in one shell gave the index another division, and the
    next refresh of ``ish daemon`` gave it back.
    """

    @pytest.fixture()
    def models(self, monkeypatch) -> list[str]:
        """Return the model of each embedder that a refresh builds."""
        built: list[str] = []

        def build(settings: Settings) -> _StubEmbedder:
            built.append(settings.model)
            return _StubEmbedder()

        monkeypatch.setattr(bootstrap, "build_embedder", build)
        return built

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        tree = tmp_path / "home" / "tree"
        (tree / CONFIG_DIRNAME).mkdir(parents=True)
        (tree / CONFIG_DIRNAME / CONFIG_BASENAME).write_text("max_chunks = 7\n")
        (tree / "one.py").write_text("def one():\n    pass\n")
        return tree.resolve()

    @staticmethod
    def _refresh(tree: Path, overrides=None) -> tuple[list[Path], str]:
        """Refresh *tree* as a program does, and return the trees and the stamp."""
        settings = load_settings(overrides, start=tree)
        done = bootstrap.refresh_indexes(settings, tree, None, overrides, create=True)
        search = bootstrap.build_search(settings, tree)
        try:
            return done, search._index._store.chunking()
        finally:
            search.close()

    @pytest.mark.parametrize("source", ["variable", "flag", "ISH_CONFIG"])
    def test_the_division_stays(
        self, tree, tmp_path, models, monkeypatch, caplog, source
    ) -> None:
        done, stamp = self._refresh(tree)
        assert stamp == bootstrap.chunking_stamp(Settings(max_chunks=7))
        overrides = None
        named = tmp_path / "mine.toml"
        if source == "variable":
            monkeypatch.setenv("ISH_MAX_CHUNKS", "5")
            says = "ISH_MAX_CHUNKS"
        elif source == "flag":
            overrides = {"max_chunks": 5}
            says = "--max-chunks"
        else:
            named.write_text("max_chunks = 5\n")
            monkeypatch.setenv("ISH_CONFIG", str(named))
            says = f"max_chunks in {named}"
        assert caplog.messages == []
        assert self._refresh(tree, overrides) == (done, stamp)
        assert self._refresh(tree, overrides) == (done, stamp)
        # The word comes once, however often a server refreshes.
        assert caplog.messages == [
            f"{says} does not change a stored index. "
            f"Set max_chunks in {tree / CONFIG_DIRNAME / CONFIG_BASENAME}."
        ]

    def test_an_edit_made_under_a_variable_is_found_once_the_file_has_the_model(
        self, tree, monkeypatch
    ) -> None:
        """To do what the message says lost the file from every search."""
        monkeypatch.setattr(
            bootstrap,
            "build_embedder",
            lambda settings: _StubEmbedder(settings.model or "default"),
        )
        monkeypatch.setenv("ISH_MODEL", "big")
        settings = load_settings(start=tree)
        with closing(bootstrap.build_search(settings, tree, create=True)) as search:
            search.build_index(tree)
        (tree / "one.py").write_text("def changed():\n    pass\n")
        self._refresh(tree)

        monkeypatch.delenv("ISH_MODEL")
        config = tree / CONFIG_DIRNAME / CONFIG_BASENAME
        config.write_text('model = "big"\nmax_chunks = 7\n')
        self._refresh(tree)
        with closing(bootstrap.build_search(load_settings(start=tree), tree)) as search:
            found = [match.chunk.symbol for match in search.search("anything")]
        assert found == ["changed"]

    def test_a_config_nobody_can_read_stops_no_other_tree(
        self, tree, models, caplog
    ) -> None:
        """The refresh ended at the first such file."""
        other = tree.parent / "other"
        other.mkdir()
        (other / "one.py").write_text("def one():\n    pass\n")
        for each in (tree, other):
            self._refresh(each)
        config = tree / CONFIG_DIRNAME / CONFIG_BASENAME
        settings = load_settings(start=tree.parent)

        def refresh() -> list[Path]:
            return bootstrap.refresh_indexes(settings, tree.parent)

        for text in ("max_chunks = = 7\n", "max_chunks = = 7\n", "", "x = = 7\n"):
            config.write_text(text)
            assert refresh() == ([other] if text else [other, tree])
        assert len(caplog.messages) == 2
        assert all(
            said.startswith(f"Cannot refresh {tree}: Cannot parse {config}: ")
            for said in caplog.messages
        )

    def test_the_config_of_the_root_stops_no_source(
        self, tree, models, monkeypatch, caplog
    ) -> None:
        """The user file alone names a source, so its tree is still current."""
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"def a():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        given = of_the_user(Settings(sources=("specs=svn://svn.example.invalid/hw",)))
        (tree / CONFIG_DIRNAME / CONFIG_BASENAME).write_text("max_chunks = = 7\n")
        done = bootstrap.refresh_indexes(given, tree, create=True)
        assert done == list(bootstrap.source_roots(given))
        assert len(caplog.messages) == 1

    def test_a_refresh_of_a_source_names_each_file_it_parses(
        self, tree, models, monkeypatch
    ) -> None:
        """A file of a server can end its parser too."""
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"def a():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        given = of_the_user(Settings(sources=("specs=svn://svn.example.invalid/hw",)))
        [root] = bootstrap.source_roots(given)
        told: list[Attempt | None] = []
        bootstrap.refresh_index(
            given,
            root,
            None,
            lambda _step: None,
            create=True,
            attempts=Attempts(tell=told.append),
        )
        assert [parse and parse.path for parse in told] == [root / "a.py", None]

    def test_a_refresh_can_read_every_file_again(self, tree, models) -> None:
        told: list[Attempt | None] = []

        def refresh(reindex: bool) -> int:
            told.clear()
            settings = of_the_user(Settings())
            attempts = Attempts(tell=told.append)
            bootstrap.refresh_index(
                settings,
                tree,
                None,
                lambda _step: None,
                create=True,
                reindex=reindex,
                attempts=attempts,
            )
            return len([parse for parse in told if parse])

        first = refresh(False)
        assert first and [refresh(False), refresh(True)] == [0, first]

    def test_an_option_of_the_session_still_counts(
        self, tree, tmp_path, models, monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_CACHE_DIR", str(tmp_path / "idx"))
        assert self._refresh(tree)[0] == [tree]
        assert list((tmp_path / "idx").glob("*.db"))

    def test_the_config_in_the_root_of_a_source_gives_it_a_model(
        self, tree, models, monkeypatch
    ) -> None:
        """A person keeps a specification tree on a model of its own that way."""
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"def a():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        given = of_the_user(Settings(sources=("specs=svn://svn.example.invalid/hw",)))
        [root] = bootstrap.source_roots(given)
        (root / CONFIG_DIRNAME).mkdir(parents=True)
        config = root / CONFIG_DIRNAME / CONFIG_BASENAME
        config.write_text('model = "of-the-specs"\n')
        monkeypatch.setenv("ISH_MODEL", "of-the-shell")
        assert self._refresh(tree)[0] == [tree, root]
        # The last one is the search that this test opens to read the stamp.
        assert models[:2] == ["", "of-the-specs"]
        assert isinstance(models[1], ModelOfATree)


class TestASourceThatTheUserFileDoesNotName:
    """A refresh leaves the index of such a source as it is.

    The root of a source is an empty directory of this machine. Read as a
    tree of the disk, it holds no file, and a refresh drops every chunk.
    """

    ENTRY = "hwe/specs=svn://svn.example.invalid/hw"

    @pytest.fixture()
    def home(self, tmp_path: Path, monkeypatch) -> Path:
        """Return a home with an indexed source, whose entry is then a variable."""
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: _StubEmbedder())
        source = FakeSource({"a.py": b"def a():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        (tmp_path / "tree").mkdir()
        (tmp_path / "tree" / "one.py").write_text("def one():\n    pass\n")
        settings = of_the_user(Settings(sources=(self.ENTRY,)))
        bootstrap.refresh_indexes(settings, tmp_path / "tree", create=True)
        of_the_user(Settings())
        monkeypatch.setenv("ISH_SOURCES", self.ENTRY)
        assert self._held() == 1
        return tmp_path.resolve()

    @staticmethod
    def _root() -> Path:
        return bootstrap.tree_base(Settings()) / "hwe" / "specs"

    def _held(self) -> int:
        return bootstrap.count_index(
            bootstrap.catalog(Settings()).path_for(self._root())
        )

    @pytest.mark.parametrize("asked", ["home", "folder", "source", "inside"])
    def test_its_index_stays_as_it_is(self, home, caplog, asked) -> None:
        root = self._root()
        path = {
            "home": home,
            "folder": root.parent,
            "source": root,
            "inside": root / "docs",
        }[asked]
        done = bootstrap.refresh_indexes(load_settings(start=home), path, create=True)
        assert done == ([home / "tree"] if asked == "home" else [])
        assert self._held() == 1
        assert [entry.tree for entry in bootstrap.catalog(Settings()).entries()] == [
            root,
            home / "tree",
        ]
        assert caplog.messages[0] == (
            "ISH_SOURCES does not change a stored index. "
            f"Set sources in {user_config_path()}."
        )

    def test_a_home_with_no_other_index_gets_one_of_its_own(
        self, home, monkeypatch
    ) -> None:
        """The source counted as an index below the home, so nothing was built."""
        monkeypatch.delenv("ISH_SOURCES")
        catalog = bootstrap.catalog(Settings())
        catalog.path_for(home / "tree").unlink()
        done = bootstrap.refresh_indexes(load_settings(start=home), home, create=True)
        assert done == [home]
        assert bootstrap.count_index(catalog.path_for(home)) == 1
        assert self._held() == 1

    def test_a_program_that_names_no_source_leaves_it_too(
        self, home, monkeypatch, caplog
    ) -> None:
        """``ish daemon`` of a home directory has no variable of a shell."""
        monkeypatch.delenv("ISH_SOURCES")
        done = bootstrap.refresh_indexes(load_settings(start=home), home, create=True)
        assert done == [home / "tree"]
        assert self._held() == 1
        assert caplog.messages == []

    def test_a_source_of_the_user_file_is_read_at_its_own_revision(
        self, home, monkeypatch
    ) -> None:
        """A variable that names it at another revision stops no refresh of it."""
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource

        read: list[tuple[str, str]] = []

        def build(url: str, revision: str) -> FakeSource:
            read.append((url, revision))
            return FakeSource(dict.fromkeys(("a.py", "b.py"), b"def a():\n    pass\n"))

        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", build)
        of_the_user(Settings(sources=(f"{self.ENTRY}=7",)))
        monkeypatch.setenv("ISH_SOURCES", f"{self.ENTRY}=1")
        done = bootstrap.refresh_indexes(load_settings(start=home), home, create=True)
        assert done == [home / "tree", self._root()]
        assert {revision for _url, revision in read} == {"7"}
        assert self._held() == 2

    def test_a_package_that_does_not_count_is_named_before_the_error(
        self, home, packages, monkeypatch, caplog
    ) -> None:
        """The entry of the user file needs a package that a variable names."""
        packages.install_wiki()
        of_the_user(Settings(sources=("specs=wiki+https://h/hw",)))
        monkeypatch.delenv("ISH_SOURCES")
        monkeypatch.setenv("ISH_EXTENSIONS", "ish-wiki")
        with pytest.raises(ValueError, match="'extensions' option"):
            bootstrap.refresh_indexes(load_settings(start=home), home)
        assert caplog.messages == [
            "ISH_EXTENSIONS does not change a stored index. "
            f"Set extensions in {user_config_path()}."
        ]


class TestConfigLocation:
    """Verify where a project configuration is read from."""

    def test_the_directory_form_is_preferred(self, tmp_path: Path) -> None:
        (tmp_path / CONFIG_DIRNAME).mkdir()
        (tmp_path / CONFIG_DIRNAME / CONFIG_BASENAME).write_text("limit = 5\n")
        (tmp_path / CONFIG_FILENAME).write_text("limit = 9\n")
        assert load_settings(start=tmp_path, environ={}).limit == 5

    def test_the_flat_form_still_works(self, tmp_path: Path) -> None:
        (tmp_path / CONFIG_FILENAME).write_text("limit = 9\n")
        assert load_settings(start=tmp_path, environ={}).limit == 9

    def test_found_by_walking_upward(self, tmp_path: Path) -> None:
        (tmp_path / CONFIG_DIRNAME).mkdir()
        (tmp_path / CONFIG_DIRNAME / CONFIG_BASENAME).write_text("limit = 7\n")
        deep = tmp_path / "a" / "b"
        deep.mkdir(parents=True)
        assert load_settings(start=deep, environ={}).limit == 7


class _Fake:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


class TestNamedTrees:
    def test_names_a_few_trees(self) -> None:
        assert stored.named_trees([Path("/tmp/a"), Path("/tmp/b")]) == (
            "/tmp/a, /tmp/b"
        )

    def test_counts_the_rest(self) -> None:
        trees = [Path(f"/tmp/{n}") for n in "abcde"]
        assert stored.named_trees(trees) == "/tmp/a, /tmp/b, /tmp/c, and 2 more"


class TestStoredTrees:
    """Verify which trees a caller asks a server about."""

    @pytest.fixture()
    def nested(self, tmp_path: Path, monkeypatch) -> Path:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        root = tmp_path / "proj"
        (root / "child").mkdir(parents=True)
        (root / "child" / "mod.py").write_text("def one():\n    pass\n")
        return root

    def test_a_tree_with_nothing_stored_is_itself(self, nested: Path) -> None:
        settings = Settings(git=False)
        found = stored.stored_trees(
            bootstrap.catalog(settings).entries(),
            nested,
            (Path("/tmp/repo"), None),
            Files(),
            federate=settings.federate,
            takes=bootstrap.OuterTrees(),
        )
        assert found == [nested.resolve()]

    def test_a_parent_gives_each_stored_tree_below(
        self, nested: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Fake())
        settings = Settings(git=False)
        search = bootstrap.build_search(
            replace(settings, federate=False), nested / "child", create=True
        )
        search.build_index(nested / "child")
        search.close()
        found = stored.stored_trees(
            bootstrap.catalog(settings).entries(),
            nested,
            bootstrap.repository_identity(nested),
            Files(),
            federate=settings.federate,
            takes=bootstrap.OuterTrees(),
        )
        assert found == [(nested / "child").resolve()]


class TestCoveringIndex:
    """Verify that asking inside an indexed tree reads what is there.

    Building a second index for a subdirectory would embed every file
    again, because a vector is shared only within one index file.
    """

    @pytest.fixture()
    def offline(self, monkeypatch):
        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[float(len(t)), 1.0] for t in texts]

            def embed_query(self, text):
                return [float(len(text)), 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())

    @pytest.fixture()
    def tree(self, tmp_path: Path, monkeypatch) -> Path:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        root = tmp_path / "proj"
        (root / "inner").mkdir(parents=True)
        (root / "outer.py").write_text("def outer():\n    pass\n")
        (root / "inner" / "deep.py").write_text("def deep():\n    pass\n")
        return root

    def _index(self, path: Path) -> None:
        settings = Settings(git=False)
        search = bootstrap.build_search(
            replace(settings, federate=False), path, create=True
        )
        search.build_index(path)
        search.close()

    def test_a_covering_index_is_found(self, tree: Path, offline) -> None:
        self._index(tree)
        found = covering_of(bootstrap.catalog(Settings()), tree / "inner")
        assert found is not None and found[0] == tree

    def test_nothing_covers_the_tree_itself(self, tree: Path, offline) -> None:
        self._index(tree)
        assert covering_of(bootstrap.catalog(Settings()), tree) is None

    def test_no_second_index_is_created(self, tree: Path, offline) -> None:
        self._index(tree)
        before = sorted(bootstrap.index_dir(Settings()).glob("*.db"))
        search = bootstrap.build_search(
            Settings(git=False), tree / "inner", create=True
        )
        search.build_index(tree / "inner")
        search.close()
        assert sorted(bootstrap.index_dir(Settings()).glob("*.db")) == before

    def test_nothing_is_embedded_again(self, tree: Path, offline) -> None:
        self._index(tree)
        counted = {"n": 0}

        class Counting:
            model_name = "fake"

            def embed_documents(self, texts):
                counted["n"] += len(texts)
                return [[float(len(t)), 1.0] for t in texts]

            def embed_query(self, text):
                return [float(len(text)), 1.0]

        original = bootstrap.build_embedder
        bootstrap.build_embedder = lambda settings: Counting()
        try:
            search = bootstrap.build_search(
                Settings(git=False), tree / "inner", create=True
            )
            search.build_index(tree / "inner")
            search.close()
        finally:
            bootstrap.build_embedder = original
        assert counted["n"] == 0

    def test_the_answers_stay_inside_the_path(self, tree: Path, offline) -> None:
        self._index(tree)
        search = bootstrap.build_search(
            Settings(git=False), tree / "inner", create=True
        )
        try:
            chunks = search.all_chunks()
        finally:
            search.close()
        assert chunks
        assert all((tree / "inner") in c.path.parents for c in chunks)

    def test_the_parent_still_sees_everything(self, tree: Path, offline) -> None:
        """Reading through a child must not narrow the parent."""
        self._index(tree)
        search = bootstrap.build_search(
            Settings(git=False), tree / "inner", create=True
        )
        search.build_index(tree / "inner")
        search.close()

        parent = bootstrap.build_search(Settings(git=False), tree, create=True)
        try:
            symbols = {c.symbol for c in parent.all_chunks()}
        finally:
            parent.close()
        assert symbols == {"outer", "deep"}


class _StubModel:
    def __init__(self, model: str = "") -> None:
        self.model_name = model or "stub-default"

    def answer(self, question, sources, conversation=""):
        raise AssertionError("not called here")


class TestBuildLanguageModel:
    """A language model receives the text of documents, so it is opt-in.

    There is no default and no fallback. Only a backend that
    ``allowed_language_models`` names is ever constructed.
    """

    @pytest.fixture(autouse=True)
    def registry(self, monkeypatch) -> list[str]:
        built: list[str] = []

        def stub(model: str, *, prompts, **_) -> _StubModel:
            built.append(model)
            return _StubModel(model)

        monkeypatch.setitem(bootstrap.LANGUAGE_MODELS, "stub", stub)
        return built

    def test_the_table_is_the_one_in_the_language_model_package(self) -> None:
        from ish.adapters import language_model

        assert bootstrap.LANGUAGE_MODELS is language_model.LANGUAGE_MODELS

    def test_an_allowed_backend_is_built_with_the_model_option(self) -> None:
        settings = Settings(
            language_model="stub",
            answer_model="big",
            allowed_language_models=("stub",),
        )
        assert bootstrap.build_language_model(settings).model_name == "big"

    def test_no_backend_set_names_the_setting(self, registry) -> None:
        from ish.application.ports.language_model import LanguageModelError

        settings = Settings(allowed_language_models=("stub",))
        with pytest.raises(LanguageModelError, match="language_model"):
            bootstrap.build_language_model(settings)
        assert registry == []

    def test_a_backend_not_allowed_is_never_built(self, registry) -> None:
        from ish.application.ports.language_model import LanguageModelError

        settings = Settings(language_model="stub")
        with pytest.raises(LanguageModelError, match=r"'stub' is not allowed.*none"):
            bootstrap.build_language_model(settings)
        assert registry == []

    def test_the_refusal_names_the_allowlist(self, registry) -> None:
        from ish.application.ports.language_model import LanguageModelError

        settings = Settings(language_model="stub", allowed_language_models=("other",))
        with pytest.raises(LanguageModelError, match="allowed_language_models: other"):
            bootstrap.build_language_model(settings)
        assert registry == []

    def test_an_unknown_backend_lists_the_valid_ones(self) -> None:
        from ish.application.ports.language_model import LanguageModelError

        settings = Settings(language_model="nope", allowed_language_models=("nope",))
        with pytest.raises(LanguageModelError, match="Valid backends: .*stub"):
            bootstrap.build_language_model(settings)

    def test_no_rerank_model_builds_no_reranker(self, registry) -> None:
        settings = Settings(language_model="stub", allowed_language_models=("stub",))
        assert bootstrap.build_reranker(settings) is None
        assert registry == []

    def test_the_reranker_runs_on_the_same_backend(self, registry) -> None:
        settings = Settings(
            language_model="stub",
            rerank_model="small",
            allowed_language_models=("stub",),
        )
        assert bootstrap.build_reranker(settings).model_name == "small"
        assert registry == ["small"]

    def test_a_backend_with_a_rerank_default_reranks_with_it(
        self, registry, monkeypatch
    ) -> None:
        """A rerank put the expected section in reach for 21 questions of 21."""

        def stub(model: str, *, prompts, **_) -> _StubModel:
            registry.append(model)
            return _StubModel(model)

        stub.default_rerank_model = "quick"  # type: ignore[attr-defined]
        monkeypatch.setitem(bootstrap.LANGUAGE_MODELS, "stub", stub)
        settings = Settings(language_model="stub", allowed_language_models=("stub",))
        assert bootstrap.build_reranker(settings).model_name == "quick"
        none = Settings(
            language_model="stub",
            rerank_model=bootstrap.NO_RERANK,
            allowed_language_models=("stub",),
        )
        assert bootstrap.build_reranker(none) is None
        assert registry == ["quick"]

    def test_claude_cli_reranks_with_haiku_by_default(self) -> None:
        from ish.adapters.language_model.claude_cli import ClaudeCliLanguageModel

        assert ClaudeCliLanguageModel.default_rerank_model == "haiku"

    def test_the_reranker_is_behind_the_same_allowlist(self, registry) -> None:
        from ish.application.ports.language_model import LanguageModelError

        settings = Settings(language_model="stub", rerank_model="small")
        with pytest.raises(LanguageModelError, match="not allowed"):
            bootstrap.build_reranker(settings)
        assert registry == []

    def test_an_empty_registry_says_none(self, monkeypatch) -> None:
        from ish.application.ports.language_model import LanguageModelError

        monkeypatch.setattr(bootstrap, "LANGUAGE_MODELS", {})
        settings = Settings(language_model="nope", allowed_language_models=("nope",))
        with pytest.raises(LanguageModelError, match="Valid backends: none"):
            bootstrap.build_language_model(settings)


class TestBuildChunkSource:
    """A chunk source reads a server, behind the token in the environment."""

    URL = "http://ish.example.invalid:8765/mcp"

    def test_the_source_reads_the_server_the_settings_name(self, monkeypatch) -> None:
        from ish.application.ports.chunk_source import ChunkSource

        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, "test-token-EXAMPLE")
        source = bootstrap.build_chunk_source(Settings(remote=self.URL))
        assert isinstance(source, ChunkSource)
        assert source.host == "ish.example.invalid:8765"

    def test_no_token_names_the_variable(self, monkeypatch) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        monkeypatch.delenv(MCP_TOKEN_ENV_VAR, raising=False)
        with pytest.raises(ChunkSourceError, match=MCP_TOKEN_ENV_VAR):
            bootstrap.build_chunk_source(Settings(remote=self.URL))

    def test_a_url_that_is_not_http_is_refused(self, monkeypatch) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, "test-token-EXAMPLE")
        with pytest.raises(ChunkSourceError, match="not an http or https URL"):
            bootstrap.build_chunk_source(Settings(remote="ish.example.invalid"))

    def test_a_named_server_never_gets_the_token_of_another(self, monkeypatch) -> None:
        """ISH_MCP_TOKEN belongs to the server that has no name."""
        from ish.application.ports.chunk_source import ChunkSourceError

        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, "test-token-EXAMPLE")
        monkeypatch.delenv(f"{MCP_TOKEN_ENV_VAR}_LAB", raising=False)
        settings = Settings(remote=self.URL, remotes=(f"lab={self.URL}",))
        with pytest.raises(ChunkSourceError) as refused:
            bootstrap.build_chunk_source(settings)
        assert f"Set {MCP_TOKEN_ENV_VAR}_LAB " in str(refused.value)
        assert "ish remote login --url lab" in str(refused.value)
        monkeypatch.setenv(f"{MCP_TOKEN_ENV_VAR}_LAB", "lab-token-EXAMPLE")
        assert bootstrap.build_chunk_source(settings).host == "ish.example.invalid:8765"

    def test_with_no_server_chosen_nothing_is_built(self) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError
        from ish.application.ports.login import LoginError

        several = Settings(remotes=(f"lab={self.URL}", "docs=https://docs.invalid"))
        with pytest.raises(ChunkSourceError, match="Several servers are set"):
            bootstrap.build_chunk_source(several)
        with pytest.raises(LoginError, match="Several servers are set"):
            bootstrap.build_login(several)


class TestReader:
    """A model reads the text the index embedded, includes resolved."""

    def _doc(self, tmp_path: Path) -> Path:
        (tmp_path / "part.adoc").write_text("|REG |0x1\n")
        doc = tmp_path / "spec.adoc"
        doc.write_text("= Spec\n\n== Regs\ninclude::part.adoc[]\n")
        return doc

    def _chunk(self, doc: Path, start: int, end: int, language: str = "asciidoc"):
        from ish.domain.chunk import Chunk

        return Chunk(doc, "", "section", language, "s", start, end)

    def test_an_asciidoc_chunk_reads_with_its_includes(self, tmp_path: Path) -> None:
        doc = self._doc(tmp_path)
        read = bootstrap.build_reader(Settings(), within=bounds_of(tmp_path))
        assert read(self._chunk(doc, 3, 4)) == "== Regs\n|REG |0x1\n"

    def test_with_no_bounds_an_include_reads_no_file_of_the_disk(
        self, tmp_path: Path
    ) -> None:
        doc = self._doc(tmp_path)
        read = bootstrap.build_reader(Settings())
        assert read(self._chunk(doc, 3, 4)) == "== Regs\ninclude::part.adoc[]\n"

    def test_lines_no_chunk_holds_read_from_the_file(self, tmp_path: Path) -> None:
        doc = self._doc(tmp_path)
        read = bootstrap.build_reader(Settings())
        assert read(self._chunk(doc, 2, 3)) == "\n== Regs\n"

    def test_a_language_with_no_parser_reads_the_file(self, tmp_path: Path) -> None:
        doc = tmp_path / "notes.txt"
        doc.write_text("one\ntwo\n")
        read = bootstrap.build_reader(Settings())
        assert read(self._chunk(doc, 2, 2, "text")) == "two\n"

    def test_the_reader_reads_the_configured_encodings(self, tmp_path: Path) -> None:
        (tmp_path / "part.adoc").write_bytes("|RÉG |0x1\n".encode("cp1252"))
        doc = tmp_path / "spec.adoc"
        doc.write_bytes("= Spéc\n\n== Regs\ninclude::part.adoc[]\n".encode("cp1252"))
        read = bootstrap.build_reader(
            Settings(encodings=("cp1252",)), within=bounds_of(tmp_path)
        )
        assert read(self._chunk(doc, 3, 4)) == "== Regs\n|RÉG |0x1\n"
        assert read(self._chunk(doc, 1, 1, "text")) == "= Spéc\n"

    def test_a_gone_file_reads_as_nothing(self, tmp_path: Path) -> None:
        read = bootstrap.build_reader(Settings())
        assert read(self._chunk(tmp_path / "gone.adoc", 1, 2)) is None

    def test_a_binary_parser_reads_the_bytes_again(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A slide has no lines in its file. Only its parser gives its text."""
        from ish.domain.chunk import Chunk
        from ish.domain.location import SlideRange

        class Deck:
            language = "pptx"
            suffixes = frozenset({".pptx"})
            binary = True

            def parse(self, path, source):
                raise AssertionError("a binary parser reads bytes")

            def parse_bytes(self, path, data):
                text = data.decode("latin-1")
                return [Chunk(path, text, "slide", "pptx", "s", 1, 1, SlideRange(1, 1))]

        deck = tmp_path / "deck.pptx"
        deck.write_bytes(b"\xffslide one")
        monkeypatch.setattr(
            bootstrap,
            "build_parsers",
            lambda settings, files=None, answering=False: [Deck()],
        )
        read = bootstrap.build_reader(Settings())
        assert read(self._chunk(deck, 1, 1, "pptx")) == "\xffslide one"
        # A chunk the parse no longer has, of a parser that reads no place.
        gone = Chunk(deck, "", "slide", "pptx", "s", 7, 7, SlideRange(7, 7))
        assert read(gone) is None

    def test_a_file_that_fails_to_parse_reads_its_lines(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.py"
        bad.write_text("def broken(:\n")
        read = bootstrap.build_reader(Settings())
        assert read(self._chunk(bad, 1, 1, "python")) == "def broken(:\n"

    def test_the_reader_keeps_a_bounded_number_of_files(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        read = bootstrap.build_reader(Settings(ask_files=2))
        for n in range(4):
            doc = tmp_path / f"d{n}.adoc"
            doc.write_text(f"= D{n}\ntext {n}\n")
            assert read(self._chunk(doc, 1, 2)) == f"= D{n}\ntext {n}\n"

    def test_a_warm_up_and_a_question_share_one_cache(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        parsed: list[str] = []
        real = bootstrap.build_parsers

        def counting(settings, files=None, answering=False):
            parsers = real(settings, files, answering=answering)
            for parser in parsers:
                parse = parser.parse

                def counted(path, source, parse=parse):
                    parsed.append(path.name)
                    return parse(path, source)

                parser.parse = counted
            return parsers

        monkeypatch.setattr(bootstrap, "build_parsers", counting)
        doc = self._doc(tmp_path)
        read = bootstrap.build_reader(Settings(), within=bounds_of(tmp_path))
        assert read.idle(self._chunk(doc, 3, 4)) == "== Regs\n|REG |0x1\n"
        assert read(self._chunk(doc, 3, 4)) == "== Regs\n|REG |0x1\n"
        assert parsed == ["spec.adoc"]

    def test_a_file_parsed_for_wide_bounds_is_not_read_for_narrow_ones(
        self, tmp_path: Path
    ) -> None:
        """One cache of files and one of parses serve every tree of a session."""
        (tmp_path / "wide" / "narrow").mkdir(parents=True)
        (tmp_path / "wide" / "part.adoc").write_text("|REG |0x1\n")
        doc = tmp_path / "wide" / "narrow" / "spec.adoc"
        doc.write_text("= Spec\n\n== Regs\ninclude::../part.adoc[]\n")
        wide, narrow = (
            includes_within([tree], Files())
            for tree in (tmp_path / "wide", tmp_path / "wide" / "narrow")
        )
        turn = [wide]
        read = bootstrap.build_reader(Settings(), within=lambda path: turn[0])
        chunk = self._chunk(doc, 3, 4)
        written = "== Regs\ninclude::../part.adoc[]\n"
        assert read(chunk) == "== Regs\n|REG |0x1\n"
        turn[0] = narrow
        assert read(chunk) == written
        turn[0] = wide
        assert read(chunk) == "== Regs\n|REG |0x1\n"


# Two specifications whose includes nest two levels deep. An attribute
# file names the register file of each, so its path is known only after
# the attribute file is read.
NESTED_TREE = {
    "a.adoc": (
        "= A\n\n== Regs\n"
        ":local: parts/p1.adoc\n"
        "include::common/attrs.adoc[]\n"
        "include::{regs}[]\n"
        "include::{local}[]\n"
    ),
    "b.adoc": (
        "= B\n\n== Regs\n"
        "include::common/attrs.adoc[]\n"
        "include::{regs2}[]\n"
        "include::parts/p2.adoc[]\n"
        "include::parts/none.adoc[]\n"
    ),
    "notes.txt": "one\ntwo\n",
    "common/attrs.adoc": ":regs: regs/r1.adoc\n:regs2: regs/r2.adoc\n",
    "regs/r1.adoc": "| R1 | 0x1\n",
    "regs/r2.adoc": "| R2 | 0x2\n",
    "parts/p1.adoc": "include::deep.adoc[]\n",
    "parts/p2.adoc": "include::deep2.adoc[]\n",
    "parts/deep.adoc": "deep one\n",
    "parts/deep2.adoc": "deep two\n",
}


class TestAQuestionFetchesOneLevelOfIncludesARequest:
    """A question reads the files of a tree on a git server a level at a time.

    The first question after a server started sent 44 fetches, one after
    another, 45 s of 60: one for each file of its chunks, and one for
    each include of each AsciiDoc file.
    """

    @pytest.fixture()
    def question(self, tmp_path: Path):
        from ish.adapters.file_source.git import GitSource
        from tests.unit.adapters.file_source.git.local_server import (
            LocalServer,
            Repository,
        )

        repository = Repository(tmp_path / "repo")
        for name, text in NESTED_TREE.items():
            repository.write(name, text)
        repository.commit("specs")
        server = LocalServer(repository)
        root = tmp_path / "sources" / "specs"
        files = Files(
            {root: GitSource("https://git.example.invalid/specs", request=server)}
        )
        files.listing(root)
        server.requests.clear()
        return repository.path, root, files, server

    def _sections(self, top: Path, names: tuple[str, ...]) -> list[Chunk]:
        includes = Confined(Files(), includes_within([top], Files()))
        (parser,) = bootstrap.build_parsers(
            Settings(languages=("asciidoc",)), files=includes
        )
        found = []
        for name in names:
            text = (top / name).read_text()
            for made in parser.parse(top / name, text):
                if made.symbol.endswith("Regs"):
                    found.append(replace(made, text=""))
        return found

    def test_two_levels_of_includes_cost_three_fetches(self, question) -> None:
        checkout, root, files, server = question
        names = ("a.adoc", "b.adoc")
        on_disk = self._sections(checkout, names)
        from_disk = bootstrap.build_reader(Settings(), within=bounds_of(checkout))
        expected = [from_disk(c) for c in on_disk]
        assert "deep one" in expected[0] and "| R2 | 0x2" in expected[1]

        chunks = [replace(c, path=root / c.path.relative_to(checkout)) for c in on_disk]
        read = bootstrap.build_reader(Settings(), files)
        read.prefetch(chunks)
        assert [read(chunk) for chunk in chunks] == expected
        # The files of the chunks, then each level of includes.
        assert server.requests == ["fetch", "fetch", "fetch"]

        read.prefetch(chunks)
        assert server.requests == ["fetch", "fetch", "fetch"]

    def test_without_the_names_each_file_waits_for_its_own_fetches(
        self, question
    ) -> None:
        checkout, root, files, server = question
        on_disk = self._sections(checkout, ("a.adoc", "b.adoc"))
        chunks = [replace(c, path=root / c.path.relative_to(checkout)) for c in on_disk]
        read = bootstrap.build_reader(Settings(), files)
        for chunk in chunks:
            read(chunk)
        assert server.requests == ["fetch"] * 7

    def test_an_include_with_no_valid_path_fails_no_question(self) -> None:
        from tests.unit.application.fake_source import FakeSource

        root = Path("/data/ish/sources/specs")
        source = FakeSource({"t.adoc": b"= T\n\n== S\ninclude::x\0y.adoc[]\n"})
        files = Files({root: source})
        files.listing(root)
        chunk = Chunk(root / "t.adoc", "", "section", "asciidoc", "S", 3, 4)
        read = bootstrap.build_reader(Settings(), files)
        read.prefetch([chunk])
        assert source.prefetched == [["t.adoc"]]
        assert read(chunk) == "== S\ninclude::x\0y.adoc[]\n"

    def test_a_parser_that_fails_in_a_prefetch_fails_no_question(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ish.adapters.parser.asciidoc import AsciiDocParser
        from tests.unit.application.fake_source import FakeSource

        asked: list[Path] = []

        def fail(parser: AsciiDocParser, paths: list[Path]) -> None:
            asked.extend(paths)
            raise RuntimeError("no hint")

        monkeypatch.setattr(AsciiDocParser, "prefetch", fail)
        root = Path("/data/ish/sources/specs")
        files = Files({root: FakeSource({"t.adoc": b"= T\n\n== S\ntext\n"})})
        files.listing(root)
        chunk = Chunk(root / "t.adoc", "", "section", "asciidoc", "S", 3, 4)
        read = bootstrap.build_reader(Settings(), files)
        read.prefetch([chunk])
        assert asked == [root / "t.adoc"]
        assert read(chunk) == "== S\ntext\n"

    def test_a_file_that_needs_no_parse_or_fetch_is_left_out(
        self, question, tmp_path: Path
    ) -> None:
        _checkout, root, files, server = question
        on_disk = tmp_path / "local.adoc"
        on_disk.write_text("= L\n")
        read = bootstrap.build_reader(Settings(), files)
        notes = Chunk(root / "notes.txt", "", "lines", "text", "n", 1, 2)
        read.prefetch(
            [
                Chunk(on_disk, "", "section", "asciidoc", "L", 1, 1),
                Chunk(root / "gone.adoc", "", "section", "asciidoc", "G", 1, 1),
                notes,
            ]
        )
        assert server.requests == ["fetch"]
        assert read(notes) == "one\ntwo\n"
        assert server.requests == ["fetch"]


class TestBuildAccess:
    """What admits each request of a server over HTTP."""

    TOKEN = "test-token-EXAMPLE"

    @pytest.fixture(autouse=True)
    def token(self, monkeypatch) -> None:
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, self.TOKEN)

    def test_the_default_admits_the_static_token(self) -> None:
        from ish.application.ports.authenticator import Identity

        access = bootstrap.build_access(Settings())
        assert access.admit(self.TOKEN) == Identity("token", "token")
        assert access.admit("wrong-token-EXAMPLE") is None

    def test_the_default_offers_no_sign_in(self) -> None:
        assert bootstrap.build_access(Settings()).methods() == []

    def test_no_method_names_the_setting(self) -> None:
        with pytest.raises(ValueError, match="Set auth to the ways the server admits"):
            bootstrap.build_access(replace(Settings(), auth=()))

    def test_an_unknown_method_names_the_valid_ones(self) -> None:
        with pytest.raises(ValueError) as refused:
            bootstrap.build_access(replace(Settings(), auth=("token", "magic")))
        assert str(refused.value) == (
            "Unknown auth method 'magic'. Valid methods: ldap, token"
        )

    def test_no_token_names_the_variable(self, monkeypatch) -> None:
        monkeypatch.delenv(MCP_TOKEN_ENV_VAR)
        with pytest.raises(ValueError, match=MCP_TOKEN_ENV_VAR):
            bootstrap.build_access(Settings())

    def test_each_method_is_asked_in_turn(self, monkeypatch) -> None:
        from ish.adapters import authenticator
        from ish.application.ports.authenticator import Identity

        built: list[str] = []

        class Other:
            @classmethod
            def configured(cls, options):
                built.append("other")
                return cls()

            def admit(self, bearer):
                return (
                    Identity("reader", "other") if bearer == "other-EXAMPLE" else None
                )

        monkeypatch.setitem(authenticator.AUTHENTICATORS, "other", Other.configured)
        settings = replace(Settings(), auth=("token", "other", "other"))
        access = bootstrap.build_access(settings)
        assert access.admit(self.TOKEN) == Identity("token", "token")
        assert access.admit("other-EXAMPLE") == Identity("reader", "other")
        assert access.admit("wrong-token-EXAMPLE") is None
        # A method named twice is built once.
        assert built == ["other"]

    def test_a_method_that_checks_a_password_signs_users_in(
        self, monkeypatch, tmp_path
    ) -> None:
        from ish.adapters import authenticator
        from ish.application.ports.authenticator import Identity

        class Directory:
            @classmethod
            def configured(cls, options):
                return cls()

            def sign_in(self, user, password):
                return Identity(user, "directory")

        monkeypatch.setitem(
            authenticator.AUTHENTICATORS, "directory", Directory.configured
        )
        settings = replace(
            Settings(), auth=("token", "directory"), cache_dir=str(tmp_path)
        )
        access = bootstrap.build_access(settings)
        assert access.methods() == ["directory"]
        granted = access.sign_in("directory", "reader", "hunter2-EXAMPLE")
        assert access.admit(granted.token) == Identity("reader", "directory")
        # The server keeps the logins in the data directory, not in cache_dir.
        assert not (tmp_path / bootstrap.LOGIN_FILE).exists()
        assert bootstrap.login_file().is_file()
        assert granted.token not in bootstrap.login_file().read_text()


class TestTheTokenOfAServer:
    """A run that reads a server sends `ISH_MCP_TOKEN`, or the login token."""

    URL = "https://docs.example.invalid/mcp"

    def _keep(self, token: str, expires: float) -> None:
        from ish.adapters._logins import Saved, TokenFile

        TokenFile(bootstrap.token_file()).put(self.URL, Saved(token, "reader", expires))

    def _token_of(self, source) -> str:
        return source._client._token

    def test_the_token_file_is_beside_the_user_config(self) -> None:
        from ish.settings import user_config_path

        assert bootstrap.token_file() == user_config_path().parent / "logins.json"

    def test_the_variable_wins_over_a_login(self, monkeypatch) -> None:
        import time

        self._keep("login-token-EXAMPLE", time.time() + 60)
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, "test-token-EXAMPLE")
        source = bootstrap.build_chunk_source(replace(Settings(), remote=self.URL))
        assert self._token_of(source) == "test-token-EXAMPLE"

    def test_with_no_variable_the_login_token_is_sent(self, monkeypatch) -> None:
        import time

        monkeypatch.delenv(MCP_TOKEN_ENV_VAR, raising=False)
        self._keep("login-token-EXAMPLE", time.time() + 60)
        source = bootstrap.build_chunk_source(replace(Settings(), remote=self.URL))
        assert self._token_of(source) == "login-token-EXAMPLE"
        assert source._client._login is True

    def test_a_login_that_has_expired_says_to_sign_in_again(self, monkeypatch) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        monkeypatch.delenv(MCP_TOKEN_ENV_VAR, raising=False)
        self._keep("login-token-EXAMPLE", 1_700_000_000.0)
        with pytest.raises(ChunkSourceError) as refused:
            bootstrap.build_chunk_source(replace(Settings(), remote=self.URL))
        assert str(refused.value) == (
            f"Your login to {self.URL} ended on 2023-11-14 22:13 UTC. "
            "Run: ish remote login"
        )

    def test_no_token_at_all_names_both_ways(self, monkeypatch) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        monkeypatch.delenv(MCP_TOKEN_ENV_VAR, raising=False)
        with pytest.raises(ChunkSourceError) as refused:
            bootstrap.build_chunk_source(replace(Settings(), remote=self.URL))
        assert str(refused.value) == (
            f"Set {MCP_TOKEN_ENV_VAR} to the token of {self.URL}, "
            "or run: ish remote login"
        )

    def test_a_token_file_others_can_read_is_refused(self, monkeypatch) -> None:
        import os
        import time

        from ish.application.ports.chunk_source import ChunkSourceError

        monkeypatch.delenv(MCP_TOKEN_ENV_VAR, raising=False)
        self._keep("login-token-EXAMPLE", time.time() + 60)
        os.chmod(bootstrap.token_file(), 0o644)
        with pytest.raises(
            ChunkSourceError, match="Other users can read the token file"
        ):
            bootstrap.build_chunk_source(replace(Settings(), remote=self.URL))

    def test_build_login_signs_in_to_the_server(self) -> None:
        from ish.application.ports.login import Login

        login = bootstrap.build_login(replace(Settings(), remote=self.URL))
        assert isinstance(login, Login)
        assert login.host == "docs.example.invalid"


class TestThePasswordOfTheServiceAccount:
    """The password comes from the environment, or from a file it names."""

    def test_the_variable_gives_it(self, monkeypatch) -> None:
        monkeypatch.setenv("ISH_LDAP_BIND_PASSWORD", "service-EXAMPLE")
        assert bootstrap._ldap_password() == "service-EXAMPLE"

    @pytest.mark.parametrize(
        "text", ["service-EXAMPLE\n", "service-EXAMPLE\r\n", "service-EXAMPLE"]
    )
    def test_a_file_gives_it_as_docker_mounts_a_secret(
        self, text: str, tmp_path, monkeypatch
    ) -> None:
        secret = tmp_path / "password"
        secret.write_bytes(text.encode())
        monkeypatch.delenv("ISH_LDAP_BIND_PASSWORD", raising=False)
        monkeypatch.setenv("ISH_LDAP_BIND_PASSWORD_FILE", str(secret))
        assert bootstrap._ldap_password() == "service-EXAMPLE"

    def test_a_file_that_cannot_be_read_names_the_variable(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_LDAP_BIND_PASSWORD_FILE", str(tmp_path / "absent"))
        with pytest.raises(ValueError) as refused:
            bootstrap._ldap_password()
        assert str(refused.value) == (
            "Cannot read the file ISH_LDAP_BIND_PASSWORD_FILE names: FileNotFoundError"
        )

    def test_no_variable_gives_none(self) -> None:
        assert bootstrap._ldap_password() == ""

    def test_a_server_with_no_service_account_reads_no_file(
        self, tmp_path, monkeypatch
    ) -> None:
        from tests.unit.adapters.authenticator import fake_ldap

        fake_ldap.install(monkeypatch, fake_ldap.Directory())
        monkeypatch.setenv("ISH_MCP_TOKEN", "test-token-EXAMPLE")
        monkeypatch.setenv("ISH_LDAP_BIND_PASSWORD_FILE", str(tmp_path / "absent"))
        assert bootstrap.build_access(Settings()).methods() == []
        settings = replace(
            Settings(),
            auth=("ldap",),
            ldap_url="ldaps://ldap.example.invalid",
            ldap_user_dn="uid={user},dc=example,dc=invalid",
        )
        # A direct bind needs no account, so a bad path stops nothing.
        assert bootstrap.build_access(settings).methods() == ["ldap"]


class TestWindowed:
    """Documents get windows, and code keeps one vector a chunk."""

    def _chunk(self, language: str):
        from ish.domain.chunk import Chunk

        return Chunk(Path("x"), "t", "section", language, "s", 1, 2)

    def test_no_chunk_is_windowed_by_default(self) -> None:
        """Windows cost a code tree 8 points of conceptual top-1."""
        from ish.bootstrap import windowed
        from ish.settings import Settings

        assert not windowed(Settings())(self._chunk("markdown"))

    def test_turning_windows_on_reads_every_file_again(self) -> None:
        from ish.bootstrap import chunking_stamp
        from ish.settings import Settings

        assert chunking_stamp(Settings(doc_windows=True)) == (
            chunking_stamp(Settings()) + ":windows"
        )

    def test_the_language_alone_names_a_document(self) -> None:
        from ish.bootstrap import document_languages

        found = document_languages(Settings())
        assert {"markdown", "asciidoc", "pdf"} <= found
        assert not {"python", "yaml", ""} & found

    def test_a_document_is_windowed_and_code_is_not(self) -> None:
        from ish.bootstrap import windowed
        from ish.settings import Settings

        is_windowed = windowed(Settings(doc_windows=True))
        assert is_windowed(self._chunk("markdown"))
        assert is_windowed(self._chunk("asciidoc"))
        assert not is_windowed(self._chunk("python"))
        assert not is_windowed(self._chunk("yaml"))


class TestAnAnswerReadsTheTree:
    """The model of an answer gets the tree, unless it is brief or the option is off."""

    def _built(self, monkeypatch, **settings) -> list:
        from ish.settings import Settings

        seen: list = []

        def stub(model: str, *, prompts, tree=None, options=None):
            seen.append(tree)
            return _StubModel(model)

        monkeypatch.setitem(bootstrap.LANGUAGE_MODELS, "stub", stub)
        chosen = Settings(
            language_model="stub",
            allowed_language_models=("stub",),
            answer_model="m",
            **settings,
        )
        bootstrap.build_language_model(chosen, tree=Path("/t"))
        bootstrap.build_language_model(chosen, brief=True, tree=Path("/t"))
        return seen

    def test_a_full_answer_reads_the_tree_and_a_brief_one_reads_none(
        self, monkeypatch
    ) -> None:
        assert self._built(monkeypatch) == [Path("/t"), None]

    def test_the_option_turns_reading_off(self, monkeypatch) -> None:
        assert self._built(monkeypatch, answer_tools=False) == [None, None]


class TestCallOptions:
    """What each call may do comes from the settings, into every backend."""

    def test_the_settings_reach_the_backend(self, monkeypatch) -> None:
        from ish.adapters.language_model._calls import CallOptions
        from ish.settings import Settings

        given: list = []

        def stub(model: str, *, prompts, tree=None, options=None):
            given.append(options)
            return _StubModel(model)

        monkeypatch.setitem(bootstrap.LANGUAGE_MODELS, "stub", stub)
        monkeypatch.setenv("HOME", "/home/u")
        chosen = Settings(
            language_model="stub",
            allowed_language_models=("stub",),
            answer_model="m",
            rerank_model="r",
            prompt_cache="off",
            ask_read_usd=0.5,
            ask_trace="~/trace",
        )
        bootstrap.build_language_model(chosen)
        bootstrap.build_reranker(chosen)
        wanted = CallOptions(
            prompt_cache="off", read_usd=0.5, trace=Path("/home/u/trace"), resume=True
        )
        assert given == [wanted, wanted]

    def test_every_knob_of_a_call_reaches_the_options(self) -> None:
        from ish.settings import Settings

        options = bootstrap.call_options(
            Settings(
                answer_effort="high",
                rerank_effort="low",
                check_effort="medium",
                claude_fallback_model="haiku",
                claude_command="claude-beta",
                answer_timeout=30.0,
                ask_chars=90_000,
                resume_turns=True,
                autocompact=300_000,
            )
        )
        assert (options.resume, options.autocompact) == (True, 300_000)
        assert (options.answer_effort, options.rerank_effort) == ("high", "low")
        assert (options.check_effort, options.fallback_model) == ("medium", "haiku")
        assert (options.claude, options.timeout, options.budget_chars) == (
            "claude-beta",
            30.0,
            90_000,
        )

    def test_the_searches_of_a_turn_reach_the_instructions(self) -> None:
        from ish.settings import Settings

        assert "up to three new search" in bootstrap.build_prompts(Settings()).step
        prompts = bootstrap.build_prompts(Settings(ask_searches=1))
        assert "up to one new search" in prompts.step

    def test_no_trace_by_default(self) -> None:
        from ish.settings import Settings

        options = bootstrap.call_options(Settings())
        assert (options.prompt_cache, options.read_usd, options.trace) == (
            "5m",
            1.0,
            None,
        )


class TestTreesOnAServer:
    """Verify a tree on a server is refreshed and read beside every tree."""

    @pytest.fixture()
    def offline(self, monkeypatch):
        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[float(len(t)), 1.0] for t in texts]

            def embed_query(self, text):
                return [float(len(text)), 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())

    @pytest.fixture()
    def server(self, monkeypatch):
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource

        fake = FakeSource({"docs/spec.py": b"def watchdog():\n    pass\n"})
        made: list[tuple[str, str]] = []

        def build(url: str, revision: str) -> FakeSource:
            made.append((url, revision))
            return fake

        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", build)
        fake.made = made
        return fake

    @pytest.fixture()
    def project(self, tmp_path: Path, monkeypatch) -> Path:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        root = tmp_path / "proj"
        (root / "a").mkdir(parents=True)
        (root / "a" / "one.py").write_text("def one():\n    pass\n")
        return root

    def settings(self) -> Settings:
        return of_the_user(
            Settings(git=False, sources=("specs=svn+https://svn.example.invalid/hw=7",))
        )

    def test_an_include_counts_from_the_root_of_the_tree(
        self, project: Path, server
    ) -> None:
        """A config file above the directory of the indexes can hold the same one."""
        (project.parent / "ish.toml").write_text('include = ["docs/"]\n')
        settings = replace(self.settings(), include=("docs/",))
        files = bootstrap.build_files(settings)
        scan = bootstrap.build_scan(settings, self.root(), files=files)
        assert scan.accepts(self.root() / "docs" / "spec.py")

    def root(self) -> Path:
        return bootstrap.tree_base(Settings()) / "specs"

    def test_no_option_and_no_store_give_no_tree(self) -> None:
        assert bootstrap.source_roots(Settings()) == {}
        assert bootstrap.source_roots(replace(self.settings(), no_cache=True)) == {}
        assert bootstrap.build_files(Settings()).roots == ()

    def test_each_tree_has_a_root_beside_the_indexes(self, project, server) -> None:
        (root,) = bootstrap.source_roots(self.settings())
        assert root == self.root()
        files = bootstrap.build_files(self.settings())
        assert files.roots == (root,)
        assert server.made == [("https://svn.example.invalid/hw", "7")]

    def test_a_tree_of_another_scheme_reads_from_git(self, project, monkeypatch):
        from ish.adapters import file_source
        from ish.adapters.file_source.git import GitSource
        from tests.unit.application.fake_source import FakeSource

        assert file_source.FILE_SOURCES["git"] is GitSource
        made: list[tuple[str, str]] = []

        def build(url: str, revision: str) -> FakeSource:
            made.append((url, revision))
            return FakeSource()

        monkeypatch.setitem(file_source.FILE_SOURCES, "git", build)
        settings = Settings(
            git=False, sources=("lib=git+https://git.example.invalid/hw/lib.git=v1",)
        )
        (root,) = bootstrap.build_files(settings).roots
        assert root.name == "lib"
        assert made == [("https://git.example.invalid/hw/lib.git", "v1")]

    def test_a_source_that_keeps_its_listing_gets_a_directory(
        self, project, monkeypatch
    ) -> None:
        """It is beside the indexes, which the list protects."""
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource

        given: list[Path] = []

        class Kept(FakeSource):
            def keep_in(self, directory: Path) -> None:
                given.append(directory)

        monkeypatch.setitem(file_source.FILE_SOURCES, "git", lambda *_named: Kept())
        settings = Settings(git=False, sources=("lib=https://git.example.invalid/lib",))
        for indexed in (False, True):
            bootstrap.build_files(settings, indexed=indexed)
        listings = bootstrap.index_dir(settings) / "listings"
        assert given == [listings] * 2
        assert not listings.exists()

    def test_a_refresh_reads_the_tree_last_and_a_search_finds_it(
        self, project, server, offline
    ) -> None:
        settings = self.settings()
        refreshed = bootstrap.refresh_indexes(settings, project, create=True)
        assert refreshed == [project, self.root()]
        assert self.root().is_dir()
        assert list(self.root().iterdir()) == []

        search = bootstrap.build_search(settings, project, create=True)
        found = {m.chunk.path for m in search.search("watchdog", limit=10)}
        search.close()
        assert self.root() / "docs/spec.py" in found
        assert project / "a/one.py" in found

    def test_a_search_inside_an_indexed_tree_reads_the_tree_too(
        self, project, server, offline
    ) -> None:
        settings = self.settings()
        bootstrap.refresh_indexes(settings, project, create=True)
        search = bootstrap.build_search(settings, project / "a", create=True)
        paths = {m.chunk.path for m in search.search("watchdog", limit=10)}
        search.close()
        assert paths == {project / "a/one.py", self.root() / "docs/spec.py"}

    def test_a_search_of_the_tree_itself_reads_it_alone(
        self, project, server, offline
    ) -> None:
        settings = self.settings()
        bootstrap.refresh_indexes(settings, project, create=True)
        search = bootstrap.build_search(settings, self.root(), create=True)
        paths = {c.path for c in search.all_chunks()}
        search.close()
        assert paths == {self.root() / "docs/spec.py"}

    def test_a_search_of_a_place_in_the_tree_reads_that_place_alone(
        self, project, server, offline
    ) -> None:
        server.put("top.md", b"# Top\n\nThe watchdog.\n")
        settings = self.settings()
        bootstrap.refresh_indexes(settings, project, create=True)
        search = bootstrap.build_search(settings, self.root() / "docs", create=True)
        paths = {m.chunk.path for m in search.search("watchdog", limit=10)}
        search.close()
        assert paths == {self.root() / "docs/spec.py"}

    def test_a_place_is_found_on_the_disk_first_then_in_a_tree(
        self, project, monkeypatch
    ) -> None:
        settings = self.settings()
        monkeypatch.chdir(project)
        assert bootstrap.locate(settings, Path("a")) == Path("a")
        assert bootstrap.locate(settings, Path("specs/docs")) == self.root() / "docs"
        assert bootstrap.locate(settings, Path("other/docs")) is None
        (project / "specs").mkdir()
        assert bootstrap.locate(settings, Path("specs")) == Path("specs")

    def test_a_place_within_the_served_trees_is_found_resolved(
        self, project, monkeypatch
    ) -> None:
        settings = self.settings()
        monkeypatch.chdir(project)
        served = (project,)
        found = bootstrap.locate(settings, Path("a"), within=served)
        assert found == project.resolve() / "a"
        docs = bootstrap.locate(settings, Path("specs/docs"), within=served)
        assert docs == self.root() / "docs"

    def test_a_path_out_of_the_served_trees_is_not_found(
        self, project, monkeypatch
    ) -> None:
        settings = self.settings()
        monkeypatch.chdir(project)
        (project.parent / "outside").mkdir()
        for path in ("..", "../outside", str(project.parent / "outside"), "/"):
            assert bootstrap.locate(settings, Path(path), within=(project,)) is None
        assert bootstrap.locate(settings, Path("../outside")) == Path("../outside")

    def test_a_chunk_of_a_tree_links_to_its_page(self, project) -> None:
        from ish.domain.chunk import Chunk

        def page(entry: str, path: Path) -> str:
            settings = Settings(git=False, sources=(entry,))
            found = Chunk(path, "", "function", "python", "f", 3, 4)
            return bootstrap.build_link_resolver(settings, project).link(found)

        named = self.root() / "docs/spec.py"
        assert page("specs=https://github.com/acme/hw", named) == (
            "https://github.com/acme/hw/blob/HEAD/docs/spec.py#L3-L4"
        )
        assert page(
            "specs=https://git.example.invalid/hw==https://w/{path}", named
        ) == ("https://w/docs/spec.py")
        assert page("specs=https://git.example.invalid/hw", named) == ""
        assert page("specs=https://git.example.invalid/hw", project / "a.py") == (
            f"{(project / 'a.py').as_uri()}#L3-4"
        )

    @pytest.mark.parametrize(
        ("url", "address"),
        [
            ("wiki://wiki.example.invalid/hw", "wiki://wiki.example.invalid/hw"),
            ("wiki+https://wiki.example.invalid/hw", "https://wiki.example.invalid/hw"),
        ],
    )
    def test_a_tree_of_an_extension_is_refreshed_and_found(
        self, project, offline, packages, url, address
    ) -> None:
        packages.install_wiki()
        settings = of_the_user(
            Settings(git=False, extensions=("ish-wiki",), sources=(f"specs={url}=7",))
        )
        assert bootstrap.build_files(settings).url_of(self.root()) == address
        # Only a listing or a read imports the package.
        assert "ish_wiki_source" not in sys.modules

        refreshed = bootstrap.refresh_indexes(settings, project, create=True)
        assert refreshed == [project, self.root()]
        assert sys.modules["ish_wiki_source"].made == [(address, "7")]
        search = bootstrap.build_search(settings, project)
        found = {m.chunk.path for m in search.search("watchdog", limit=10)}
        search.close()
        assert self.root() / "pages/Watchdog.py" in found

    def test_a_source_of_an_extension_that_breaks_skips_its_tree_alone(
        self, project, offline, packages, caplog
    ) -> None:
        from tests.unit.packages import SOURCE

        packages.install(
            "ish-wiki",
            {"ish.file_sources": {"wiki": "ish_wiki_source:WikiSource"}},
            {
                "ish_wiki_source": SOURCE.replace(
                    "def listing(self):",
                    "def listing(self):\n        if 'bad' in self.url:\n"
                    "            raise IndexError('no line')",
                )
            },
        )
        entries = ("bad=wiki://h/bad", "whole=wiki://h/whole")
        settings = of_the_user(
            Settings(git=False, extensions=("ish-wiki",), sources=entries)
        )
        with caplog.at_level("WARNING"):
            refreshed = bootstrap.refresh_indexes(settings, project, create=True)
        assert refreshed == [project, self.root().with_name("whole")]
        assert "Cannot refresh wiki://h/bad: The 'wiki' source of" in caplog.text

    def test_a_chunk_of_an_extension_links_to_the_link_of_its_entry(
        self, project, packages
    ) -> None:
        from ish.domain.chunk import Chunk

        packages.install_wiki()
        found = Chunk(self.root() / "a/b.py", "", "function", "python", "f", 3, 4)

        def page(entry: str) -> str:
            settings = Settings(
                git=False, extensions=("ish-wiki",), sources=(f"specs={entry}",)
            )
            return bootstrap.build_link_resolver(settings, project).link(found)

        assert page("wiki+https://github.com/acme/hw") == ""
        assert page("wiki://h/hw==https://w/{path}") == "https://w/a/b.py"

    def test_a_prefix_that_no_package_gives_names_the_option(self, project) -> None:
        settings = Settings(git=False, sources=("specs=wiki+https://h/hw",))
        for no_cache in (False, True):
            with pytest.raises(ValueError, match="'extensions' option"):
                bootstrap.build_files(replace(settings, no_cache=no_cache))

    def test_a_wrong_source_of_the_user_file_is_a_value_error(self, project) -> None:
        settings = of_the_user(Settings(git=False, sources=("nonsense",)))
        with pytest.raises(ValueError, match="'nonsense' has no URL with a scheme"):
            bootstrap.refresh_indexes(settings, project, create=True)

    def test_a_server_that_is_down_skips_its_tree(
        self, project, server, offline, caplog
    ) -> None:
        server.down = True
        with caplog.at_level("WARNING"):
            refreshed = bootstrap.refresh_indexes(self.settings(), project, create=True)
        assert refreshed == [project]
        assert f"Cannot refresh {server.url}" in caplog.text

    @pytest.fixture()
    def repository(self, tmp_path: Path):
        from tests.unit.adapters.file_source.git.local_server import Repository

        made = Repository(tmp_path / "repository")
        made.write("docs/spec.py", "def watchdog():\n    pass\n")
        made.commit()
        return made

    def test_a_damaged_reply_of_one_server_skips_its_tree_alone(
        self, project, repository, offline, monkeypatch, caplog
    ) -> None:
        """An IndexError on one reply stopped the refresh of each tree after it."""
        from ish.adapters import file_source
        from ish.adapters.file_source.git import GitSource
        from tests.unit.adapters.file_source.git.local_server import LocalServer

        server = LocalServer(repository)

        def damaged(path: str, body: bytes | None, limit: int) -> bytes:
            # A line that holds nothing starts the pack.
            answer = server(path, body, limit)
            return answer.replace(b"packfile\n", b"packfile\n0004", 1)

        def build(url: str, revision: str) -> GitSource:
            request = damaged if "damaged" in url else server
            return GitSource(url, revision, request=request)

        monkeypatch.setitem(file_source.FILE_SOURCES, "git", build)
        entries = (
            "damaged=git+https://secret@git.example.invalid/damaged.git",
            "whole=git+https://git.example.invalid/whole.git",
        )
        settings = of_the_user(Settings(git=False, sources=entries))
        with caplog.at_level("WARNING"):
            refreshed = bootstrap.refresh_indexes(settings, project, create=True)
        assert refreshed == [project, self.root().with_name("whole")]
        assert (
            "Cannot refresh https://git.example.invalid/damaged.git: "
            "https://git.example.invalid/damaged.git: The server sent a line of a pack "
            "with no band"
        ) in caplog.text
        assert "secret" not in caplog.text

    def test_a_file_name_that_is_not_utf_8_joins_the_index(
        self, project, repository, offline, monkeypatch
    ) -> None:
        """The name reached the store as a lone surrogate, and its write failed."""
        from ish.adapters import file_source
        from ish.adapters.file_source.git import GitSource
        from tests.unit.adapters.file_source.git.local_server import LocalServer

        # git takes the name from here, so no file system has to hold it.
        blob = repository.git("rev-parse", "HEAD:docs/spec.py")
        repository.git(
            "update-index", "--add", "--cacheinfo", f"100644,{blob},caf\udce9.py"
        )
        repository.git("commit", "-q", "-m", "name")

        def build(url: str, revision: str) -> GitSource:
            return GitSource(url, revision, request=LocalServer(repository))

        monkeypatch.setitem(file_source.FILE_SOURCES, "git", build)
        entries = ("specs=git+https://git.example.invalid/specs.git",)
        settings = of_the_user(Settings(git=False, sources=entries))
        refreshed = bootstrap.refresh_indexes(settings, project, create=True)
        assert refreshed == [project, self.root()]
        search = bootstrap.build_search(settings, self.root(), create=True)
        paths = {c.path for c in search.all_chunks()}
        search.close()
        assert paths == {self.root() / "docs/spec.py", self.root() / "caf\\xe9.py"}

    def test_a_tree_another_process_fills_is_skipped(
        self, project, server, offline, monkeypatch, caplog
    ) -> None:
        real = bootstrap.build_search

        def busy(settings, root, *args, files=None, **kwargs):
            if files is not None:
                raise StoreBusy("held")
            return real(settings, root, *args, **kwargs)

        monkeypatch.setattr(bootstrap, "build_search", busy)
        with caplog.at_level("WARNING"):
            assert bootstrap.refresh_indexes(self.settings(), project, create=True) == [
                project
            ]
        assert "held" in caplog.text

    def test_a_tree_of_this_machine_that_fails_still_stops_the_refresh(
        self, project, server, offline, monkeypatch
    ) -> None:
        from ish.application.search import Search

        def broken(self, root, on_progress=None, *, wait=False):
            raise PermissionError("denied")

        monkeypatch.setattr(Search, "build_index", broken)
        with pytest.raises(PermissionError):
            bootstrap.refresh_indexes(self.settings(), project, create=True)

    def test_a_held_index_of_a_tree_is_left_out_of_a_search(
        self, project, server, offline, monkeypatch, caplog
    ) -> None:
        from ish.adapters.vector_store import sqlite

        settings = self.settings()
        bootstrap.refresh_indexes(settings, project, create=True)
        real = sqlite.SqliteReader

        def held(path, *args, root=None, **kwargs):
            if root == self.root():
                raise StoreBusy(f"Another process holds {path}.")
            return real(path, *args, root=root, **kwargs)

        monkeypatch.setattr(sqlite, "SqliteReader", held)
        with caplog.at_level("WARNING"):
            search = bootstrap.build_search(settings, project, create=True)
            paths = {m.chunk.path for m in search.search("watchdog", limit=10)}
            search.close()
        assert paths == {project / "a/one.py"}
        assert "Leaving it out of this search" in caplog.text

    def test_a_search_of_several_indexes_reads_the_tree_beside_them(
        self, project, server, offline
    ) -> None:
        settings = self.settings()
        (project / "b").mkdir()
        (project / "b" / "two.py").write_text("def two():\n    pass\n")
        for sub in ("a", "b"):
            search = bootstrap.build_search(
                replace(settings, federate=False), project / sub, create=True
            )
            search.build_index(project / sub)
            search.close()
        bootstrap.refresh_indexes(settings, project / "a", create=True)
        search = bootstrap.build_search(settings, project, create=True)
        paths = {m.chunk.path for m in search.search("watchdog", limit=10)}
        search.close()
        assert paths == {
            project / "a/one.py",
            project / "b/two.py",
            self.root() / "docs/spec.py",
        }


class TestSourceGlobs:
    """A scan gets the include and exclude globs of every source."""

    def test_no_source_gives_none(self) -> None:
        assert bootstrap.source_globs(Settings()) == []

    def test_each_place_with_globs_gives_its_own(self, tmp_path: Path) -> None:
        settings = Settings(
            sources=(
                f"hw={tmp_path}",
                f"inner={tmp_path / 'inner'}",
                f"bare={tmp_path / 'bare'}",
            ),
            source_include=("hw=docs/**", "inner=x"),
            source_exclude=("hw=**/old/**",),
        )
        assert bootstrap.source_globs(settings) == [
            SourceGlobs(tmp_path.resolve(), ("docs/**",), ("**/old/**",)),
            SourceGlobs((tmp_path / "inner").resolve(), ("x",), ()),
        ]

    def test_a_tree_on_a_server_gives_its_globs(self, tmp_path: Path) -> None:
        settings = Settings(
            cache_dir=str(tmp_path),
            sources=("fw=https://x.invalid/fw.git",),
            source_exclude=("fw = gen/**",),
        )
        root = bootstrap.tree_base(settings) / "fw"
        assert bootstrap.source_globs(settings) == [SourceGlobs(root, (), ("gen/**",))]

    def test_a_glob_of_a_name_no_source_has_is_refused(self, tmp_path: Path) -> None:
        settings = Settings(sources=(f"hw={tmp_path}",), source_include=("fw=a",))
        with pytest.raises(ValueError, match="'source_include' option names 'fw'"):
            bootstrap.source_globs(settings)

    def test_a_scan_above_the_source_applies_them(self, tmp_path: Path) -> None:
        source = tmp_path / "hw"
        (source / "old").mkdir(parents=True)
        (source / "a.md").write_text("# A\n")
        (source / "old" / "b.md").write_text("# B\n")
        settings = Settings(
            git=False, sources=(f"hw={source}",), source_exclude=("hw=old",)
        )
        scan = bootstrap.build_scan(settings, tmp_path, identity=(None, None))
        assert [p.name for p in scan.discover(tmp_path)] == ["a.md"]


class TestPathRules:
    """A glob of path_labels and path_types matches the name of a path."""

    def test_a_type_glob_sorts_a_file_of_a_place(self, tmp_path: Path) -> None:
        settings = Settings(sources=(f"hw={tmp_path}",), path_types=("regmap=hw/regs",))
        sort_into = bootstrap.build_vocabulary(settings).categorize
        path = tmp_path.resolve() / "regs" / "a.yaml"
        chunk = Chunk(
            path=path,
            text="x",
            kind="document",
            language="yaml",
            symbol="a",
            start_line=1,
            end_line=1,
        )
        assert sort_into(chunk) == "regmap"

    def test_labels_join_the_source_and_each_glob(self, tmp_path: Path) -> None:
        settings = Settings(
            sources=(f"hw:board={tmp_path}",), path_labels=("registers=hw/regs",)
        )
        labels_of = bootstrap.build_labels(settings, bootstrap.build_files(settings))
        path = tmp_path.resolve() / "regs" / "a.yaml"
        assert labels_of(path) == {"board", "registers"}
        assert labels_of(tmp_path.resolve() / "b.md") == {"board"}

    def test_with_no_files_only_the_globs_give_labels(self) -> None:
        labels_of = bootstrap.build_labels(Settings(path_labels=("gen=gen",)))
        assert labels_of(Path("/p/gen/a.c")) == {"gen"}


class TestChatStore:
    def test_chats_are_kept_in_the_data_directory(self) -> None:
        from ish import paths
        from ish.adapters.chat_store import ChatFolder

        store = bootstrap.build_chat_store(Settings())
        assert isinstance(store, ChatFolder)
        assert store._folder == paths.data_dir() / "chats"

    def test_keep_chats_off_keeps_none(self) -> None:
        assert bootstrap.build_chat_store(Settings(keep_chats=False)) is None


class TestIncludeOfANestedTree:
    """A tree inside a repository read its include from its own root.

    The repository set include = ["src/", "tests/", "docs/"]. An index
    of src/ish matched those from src/ish, found no file, and stayed
    empty.
    """

    @pytest.fixture()
    def repo(self, tmp_path: Path) -> Path:
        root = tmp_path / "repo"
        (root / "src" / "pkg").mkdir(parents=True)
        (root / "docs").mkdir()
        (root / "src" / "pkg" / "mod.py").write_text("def f():\n    pass\n")
        (root / "docs" / "guide.md").write_text("# Guide\n")
        (root / ".ish").mkdir()
        (root / ".ish" / "config.toml").write_text('git = false\ninclude = ["src/"]\n')
        return root

    def test_a_nested_tree_reads_the_files_of_the_pattern(self, repo: Path) -> None:
        from ish.settings import load_settings

        nested = repo / "src" / "pkg"
        scan = bootstrap.build_scan(load_settings(start=nested), nested)
        assert scan.accepts(nested / "mod.py")

    def test_a_root_that_is_one_file_asks_git_of_its_directory(
        self, repo: Path
    ) -> None:
        """git lists nothing of a file, and an ignored file then read as visible."""
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / ".gitignore").write_text("*.key.py\n/build/\n")
        (repo / "build").mkdir()
        for name in ("lost.key.py", "build/made.py", "seen.py"):
            (repo / name).write_text("def f():\n    pass\n")
            scan = bootstrap.build_scan(Settings(), repo / name)
            assert scan.accepts(repo / name) is (name == "seen.py"), name

    def test_the_root_reads_the_same_files(self, repo: Path) -> None:
        from ish.settings import load_settings

        scan = bootstrap.build_scan(load_settings(start=repo), repo)
        assert scan.accepts(repo / "src" / "pkg" / "mod.py")
        assert not scan.accepts(repo / "docs" / "guide.md")

    def test_an_include_of_the_line_is_matched_from_the_tree(self, repo: Path) -> None:
        """A flag is not written from a config file, so the tree anchors it."""
        from ish.settings import load_settings

        nested = repo / "src" / "pkg"
        settings = load_settings({"include": ["pkg/"]}, start=nested)
        scan = bootstrap.build_scan(settings, nested)
        assert not scan.accepts(nested / "mod.py")


class TestThePdfParser:
    """The option reaches the parser, and docling keeps its documents."""

    def _pdf(self, settings: Settings):
        (wrapped,) = bootstrap.build_parsers(replace(settings, languages=("pdf",)))
        return wrapped._inner._inner

    def test_text_reads_a_pdf_and_keeps_nothing(self) -> None:
        parser = self._pdf(Settings())
        assert (parser.pdf_parser, parser.kept) == ("text", None)
        assert bootstrap.kept_documents(Settings()) is None

    def test_docling_keeps_its_documents_beside_the_indexes(self, tmp_path) -> None:
        settings = Settings(pdf_parser="docling", cache_dir=str(tmp_path))
        parser = self._pdf(settings)
        assert parser.pdf_parser == "docling"
        assert parser.kept.folder == tmp_path / "docling"

    def test_the_scan_reads_docling_as_slow_through_the_wrappers(
        self, tmp_path, monkeypatch
    ) -> None:
        from ish.adapters.parser.pdf import _convert
        from ish.adapters.parser.pdf import parser as parser_module

        # docling is installed, and its reader does not rest.
        monkeypatch.setattr(_convert.importlib.util, "find_spec", lambda n: object())
        monkeypatch.setattr(parser_module, "OUTAGES", parser_module.Outages())
        pdf = tmp_path / "spec.pdf"
        for reader, slow in (("text", False), ("docling", True)):
            settings = Settings(
                pdf_parser=reader, cache_dir=str(tmp_path), languages=("pdf",)
            )
            assert bootstrap.build_scan(settings, tmp_path).slow(pdf) is slow

    def test_a_parser_that_answers_is_not_slow(self, tmp_path) -> None:
        from ish.application.ports.parser import is_slow

        settings = Settings(
            pdf_parser="docling", cache_dir=str(tmp_path), languages=("pdf",)
        )
        (wrapped,) = bootstrap.build_parsers(settings, answering=True)
        assert is_slow(wrapped) is False

    def test_a_refresh_prunes_the_kept_documents(self, tmp_path) -> None:
        """A document that no indexed PDF names any more is deleted."""
        from ish.adapters.parser.pdf._kept import KeptDocuments

        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.md").write_text("# A\n\ntext\n")
        kept = KeptDocuments(tmp_path / "cache" / "docling")
        kept.keep(tree / "gone.pdf", "gone", b"{}")
        settings = Settings(
            pdf_parser="docling", cache_dir=str(tmp_path / "cache"), no_cache=True
        )
        search = bootstrap.build_search(settings, tree, create=True)
        try:
            search._index._embedder = _Fixed()
            search._index.refresh(tree)
        finally:
            search.close()
        assert kept.load("gone") is None

    def test_text_prunes_every_kept_document_of_the_tree(self, tmp_path) -> None:
        """A document holds the text of its PDF. Back on text, nothing names it."""
        from ish.adapters.parser.pdf._kept import KeptDocuments

        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.md").write_text("# A\n\ntext\n")
        kept = KeptDocuments(tmp_path / "cache" / "docling")
        kept.keep(tree / "a.pdf", "mine", b"{}")
        kept.keep(tmp_path / "other" / "b.pdf", "theirs", b"{}")
        settings = Settings(cache_dir=str(tmp_path / "cache"), no_cache=True)
        search = bootstrap.build_search(settings, tree, create=True)
        try:
            search._index._embedder = _Fixed()
            search._index.refresh(tree)
        finally:
            search.close()
        assert kept.load("mine") is None
        assert kept.load("theirs") == b"{}"

    def test_text_creates_no_folder_of_kept_documents(self, tmp_path) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.md").write_text("# A\n\ntext\n")
        settings = Settings(cache_dir=str(tmp_path / "cache"), no_cache=True)
        search = bootstrap.build_search(settings, tree, create=True)
        try:
            search._index._embedder = _Fixed()
            search._index.refresh(tree)
        finally:
            search.close()
        assert not (tmp_path / "cache" / "docling").exists()


class TestAnAnswerReadsAPdfWithoutDocling:
    """A question never waits for a conversion. The text of the pages stands in."""

    def _chunk(self, path: Path):
        from ish.domain.chunk import Chunk
        from ish.domain.location import PageRange

        return Chunk(path, "", "section", "pdf", "1 Scope", 1, 3, PageRange(2, 2))

    def test_no_kept_document_reads_the_pages_as_text(
        self, tmp_path, monkeypatch
    ) -> None:
        from ish.adapters.parser.pdf import _convert
        from tests.unit.adapters.parser.pdf.pdf_files import pdf

        real = _convert.read
        asked: list[str] = []

        def read(mode, data, limits, command=None):
            asked.append(mode)
            return real(mode, data, limits, command)

        monkeypatch.setattr(_convert, "read", read)
        doc = tmp_path / "spec.pdf"
        doc.write_bytes(pdf([["cover"], ["1 Scope", "words"]]))
        settings = Settings(pdf_parser="docling", cache_dir=str(tmp_path / "cache"))
        reader = bootstrap.build_reader(settings)
        assert reader(self._chunk(doc)) == "1 Scope\nwords\n"
        assert "docling" not in asked

    def test_a_place_that_cannot_be_read_falls_back(self, tmp_path) -> None:
        doc = tmp_path / "spec.pdf"
        doc.write_bytes(b"no pdf at all")
        settings = Settings(pdf_parser="docling", cache_dir=str(tmp_path / "cache"))
        assert bootstrap.build_reader(settings)(self._chunk(doc)) is None


class _Fixed:
    model_name = "fixed"

    def embed_documents(self, texts):
        return [[1.0] for _ in texts]

    def embed_query(self, text):
        return [1.0]


class TestUnderReadsAPathFromTheTopOfTheTree:
    """`under` names a directory from the top of the tree that a search reads."""

    @staticmethod
    def kept(under: str, *paths: str) -> list[str]:
        filters = Filters(under=under)
        keep = bootstrap.build_result_filter(Settings(), filters, root=Path("/p"))
        assert keep is not None
        chunks = [
            Chunk(Path(path), "", "function", "python", "x", 1, 1) for path in paths
        ]
        return [chunk.path.as_posix() for chunk in chunks if keep(chunk)]

    def test_a_file_of_the_tree_matches_from_its_top(self) -> None:
        assert self.kept("/src/", "/p/src/a.py", "/p/lib/src/b.py") == ["/p/src/a.py"]

    def test_a_file_outside_the_tree_matches_by_its_whole_path(self) -> None:
        assert self.kept("/q/src", "/q/src/a.py", "/p/q/b.py") == ["/q/src/a.py"]

    def test_a_relative_path_reads_from_a_slash(self) -> None:
        assert self.kept("src", "src/a.py", "lib/a.py") == ["src/a.py"]


class TestTheChannelToTheDaemon:
    """Verify how a program finds the daemon, and how each end opens."""

    def _record(self, address: Path) -> DaemonRecord:
        return DaemonRecord(
            address=str(address),
            pid=os.getpid(),
            version="0.30.0",
            prefix=sys.prefix,
            index=bootstrap.index_dir(Settings()),
            started=1.0,
            started_by="person",
        )

    def test_a_program_finds_the_daemon_with_another_runtime_directory(
        self, short_runtime_dir: Path, monkeypatch
    ) -> None:
        """A cron job has no ``XDG_RUNTIME_DIR``."""
        lock = bootstrap.build_daemon_lock()
        assert bootstrap.read_daemon() is None
        doorway = bootstrap.build_doorway(lock)
        bootstrap.write_daemon(self._record(bootstrap.daemon_socket()))
        monkeypatch.delenv("XDG_RUNTIME_DIR")
        found = bootstrap.read_daemon()
        assert found is not None
        assert Path(found.address).parent == short_runtime_dir
        program = bootstrap.build_channel(found.address)
        daemon = doorway.accept()
        program.send("status")
        assert daemon.receive(30) == "status"
        for each in (program, daemon, doorway):
            each.close()
        lock.free()

    def test_the_lock_and_the_record_are_in_the_data_directory(
        self, short_runtime_dir: Path
    ) -> None:
        """A ``cache_dir`` moves the indexes, and one daemon serves the user."""
        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        bootstrap.write_daemon(self._record(bootstrap.daemon_socket()))
        lock.free()
        names = {path.name for path in bootstrap.data_dir().iterdir()}
        assert names == {"daemon.lock", "daemon.json"}

    def test_only_the_daemon_that_holds_the_lock_deletes_the_record(self) -> None:
        """The record of the next daemon has the same name."""
        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        bootstrap.write_daemon(self._record(bootstrap.daemon_socket()))
        lock.free()
        bootstrap.forget_daemon(lock)
        assert (bootstrap.data_dir() / "daemon.json").exists()
        assert lock.take()
        for _again in range(2):
            bootstrap.forget_daemon(lock)
            assert not (bootstrap.data_dir() / "daemon.json").exists()
        lock.free()

    def test_each_data_directory_has_a_socket_of_its_own(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        first = bootstrap.daemon_socket()
        assert re.fullmatch(r"daemon-[0-9a-f]{12}\.sock", first.name)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "other"))
        assert bootstrap.daemon_socket() != first
        # One directory under two names is one data directory.
        (tmp_path / "other").mkdir()
        (tmp_path / "link").symlink_to(tmp_path / "other")
        second = bootstrap.daemon_socket()
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "link"))
        assert bootstrap.daemon_socket() == second

    def test_windows_opens_a_pipe_whose_key_only_the_record_holds(
        self, short_runtime_dir, monkeypatch
    ) -> None:
        """A program that has the address alone does not reach the daemon."""
        monkeypatch.setattr(bootstrap, "on_windows", lambda: True)
        if os.name == "posix":
            # The library takes a Unix socket for such a name.
            name = str(short_runtime_dir.parent / "0.pipe")
            monkeypatch.setattr(pipe, "pipe_name", lambda: name)
        lock = bootstrap.build_daemon_lock()
        doorway = bootstrap.build_doorway(lock)
        record = replace(
            self._record(bootstrap.daemon_socket()), address=doorway.address
        )

        def refused() -> str:
            with pytest.raises(Unreachable) as said:
                bootstrap.build_channel(doorway.address)
            return said.value.kind

        assert refused() == "absent"
        bootstrap.write_daemon(replace(record, key="00"))
        assert refused() == "absent"
        with monkeypatch.context() as patch:
            # Such a record names no pipe of a daemon, so nobody connects to one.
            patch.setattr(pipe, "connect", lambda *_given: pytest.fail("It connects"))
            for other in ({"key": ""}, {"address": "x", "key": doorway.key}):
                bootstrap.write_daemon(replace(record, **other))
                assert refused() == "absent"
        bootstrap.write_daemon(replace(record, key=doorway.key))
        program = bootstrap.build_channel(doorway.address)
        accepted = doorway.accept()
        program.send("status")
        assert accepted.receive(60) == "status"
        for each in (program, accepted, doorway):
            each.close()
        lock.free()


class TestTheStartOfTheDaemon:
    """What starts the daemon looks at the lock that the daemon takes."""

    LIMIT = {"seconds": bootstrap.SERVICE_SECONDS}

    @pytest.fixture()
    def did(self, monkeypatch) -> list[object]:
        """What each start did. No process starts, and no service manager runs."""
        did: list[object] = []

        def service(**named: float) -> MagicMock:
            did.append(named)
            manager = MagicMock()
            manager.state.return_value = ServiceState(False, False, False)
            return manager

        monkeypatch.setattr(bootstrap, "build_service_manager", service)
        monkeypatch.setattr(
            detached.DetachedStarter, "start", lambda self: did.append(self._command)
        )
        return did

    def test_a_free_lock_starts_the_module_of_the_daemon(
        self, build_starter, did
    ) -> None:
        build_starter(Settings()).start()
        command = [*bootstrap.daemon_command(console=True), "--detached"]
        assert did == [self.LIMIT, command]
        # The look leaves the lock to the daemon.
        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        build_starter(Settings()).start()
        lock.free()
        assert did == [self.LIMIT, command, self.LIMIT]

    def test_the_daemon_gets_the_python_with_a_console(
        self, build_starter, did, monkeypatch
    ) -> None:
        """With no console, each git that it runs opens a window on Windows."""
        monkeypatch.setattr(
            programs, "python", lambda _platform, *, console: f"console={console}"
        )
        build_starter(Settings()).start()
        assert did[1][0] == "console=True"

    def test_the_option_turns_the_start_off(self, build_starter, did) -> None:
        with pytest.raises(NoDaemon) as absent:
            build_starter(Settings(daemon="never")).start()
        assert absent.value.kind is Absence.NEVER
        assert did == [self.LIMIT]

    @pytest.mark.parametrize("value", ["false", '"Never"', '"off"', "0"])
    def test_a_word_that_ish_does_not_know_starts_none(
        self, build_starter, did, monkeypatch, value: str
    ) -> None:
        """A person who writes ``daemon = false`` wants no daemon."""
        monkeypatch.delenv("ISH_DAEMON")
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text(f"daemon = {value}")
        with pytest.raises(ConfigError, match="It takes auto or never"):
            build_starter(load_settings(projects=False))
        assert did == []

    def test_a_search_loads_nothing_that_starts_a_daemon(self) -> None:
        code = (
            "import sys\n"
            "from ish import bootstrap\n"
            "names = ('ish.adapters.starter', 'ish.application.starting',\n"
            "         'ish.adapters.daemon', 'ish.adapters.service_manager')\n"
            "print(*(m for m in sys.modules if m.startswith(names)))"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert done.stdout.split() == []

    def test_an_update_after_the_first_call_moves_no_module_of_the_channel(
        self,
    ) -> None:
        """A program that stays open can call the daemon long after an update."""
        code = (
            "import sys\n"
            "from ish import bootstrap\n"
            "from ish.application.ports.channel import Unreachable\n"
            "bootstrap.build_daemon().close()\n"
            "class Moved:\n"
            "    def find_spec(self, name, *_given):\n"
            "        if name.startswith('ish.'):\n"
            "            raise ModuleNotFoundError(name)\n"
            "sys.meta_path.insert(0, Moved())\n"
            "bootstrap.read_daemon()\n"
            "try:\n"
            "    bootstrap.build_channel('gone')\n"
            "except Unreachable:\n"
            "    print('asked')"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert done.stdout.split() == ["asked"]

    def test_an_update_after_the_start_moves_no_module_of_an_answer(
        self, tmp_path: Path
    ) -> None:
        """A program that stays open reads a file, or answers, hours after its start."""
        (tmp_path / "one.py").write_text("def one():\n    return 1\n")
        code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from ish import bootstrap\n"
            "from ish.interfaces.python.api import Ish\n"
            "from ish.settings import Settings\n"
            "bootstrap.load_readers()\n"
            "class Moved:\n"
            "    def find_spec(self, name, *_given):\n"
            "        if name.startswith('ish.'):\n"
            "            raise ModuleNotFoundError(name)\n"
            "sys.meta_path.insert(0, Moved())\n"
            "settings = Settings(language_model='ollama', answer_model='m',\n"
            "                    allowed_language_models=('ollama',))\n"
            "(chunk,) = Ish(Path('.'), settings=settings).scan()\n"
            "print(bootstrap.build_reader(settings)(chunk), end='')\n"
            "print(type(bootstrap.build_language_model(settings)).__name__)\n"
            "import ish.application.asking, ish.application.sources"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path
        )
        assert done.returncode == 0, done.stderr
        assert done.stdout.splitlines() == [
            "def one():",
            "    return 1",
            "OllamaLanguageModel",
        ]


class TestTheServiceOfTheUser:
    def test_the_service_runs_the_module_of_the_server(self) -> None:
        assert bootstrap.daemon_command(
            "linux",
        )[1:] == ["-P", "-m", "ish.interfaces.daemon"]

    def test_each_system_has_its_manager(self, monkeypatch) -> None:
        """Each manager runs the Python of its own system."""
        monkeypatch.setattr(
            programs, "python", lambda platform="none", *, console: platform
        )
        for platform, manager in SERVICE_MANAGERS.items():
            built = bootstrap.build_service_manager(platform)
            assert isinstance(built, manager)
            assert built._command == bootstrap.daemon_command(platform)
            assert built._command[0] == platform

    def test_another_system_gets_the_manager_of_linux(self) -> None:
        built = bootstrap.build_service_manager("freebsd14")
        assert isinstance(built, SERVICE_MANAGERS["linux"])

    def test_a_caller_can_give_the_system_less_time(self) -> None:
        for platform in SERVICE_MANAGERS:
            assert bootstrap.build_service_manager(platform)._seconds == 30
            built = bootstrap.build_service_manager(platform, seconds=2)
            assert built._seconds == 2

    def test_no_interface_is_imported_to_start_it(self) -> None:
        code = (
            "import sys\n"
            "from ish import bootstrap\n"
            "adapters = 'ish.adapters.service_manager'\n"
            "assert not [m for m in sys.modules if m.startswith(adapters)]\n"
            "assert callable(bootstrap.build_service_manager().start)\n"
            "print(*(m for m in sys.modules if m.startswith('ish.interfaces')))"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert done.stdout.split() == []

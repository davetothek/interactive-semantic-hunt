"""The config files of the owner decide each read and each refresh of an index.

The owner is the tree whose index holds a text: the path itself, or the
indexed tree above it. Each test gives every model an embedder of its own, so
a vector of one model never matches a question that another one embedded.
"""

import asyncio
import json
import re
import subprocess
import threading
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.adapters.vector_store.sqlite import SqliteVectorStore
from ish.application import stored
from ish.application.ports.embedder import ModelUnavailable
from ish.application.ports.language_model import Passage, Reply
from ish.domain.chunk import Chunk
from ish.interfaces import heartbeat
from ish.interfaces.cli import opening
from ish.interfaces.cli.main import main
from ish.interfaces.python.api import Ish
from ish.settings import (
    CONFIG_BASENAME,
    CONFIG_DIRNAME,
    ConfigError,
    Settings,
    index_settings,
    load_settings,
    to_unignore,
    user_config_path,
)
from tests.config_files import of_the_user
from tests.unit.adapters.parser.ooxml_files import docx, para
from tests.unit.application.fake_source import FakeSource

ENTRY = "specs=svn://svn.example.invalid/hw"


class _Embedder:
    """Embed each text of one model alike, and record the model of each call."""

    def __init__(self, model: str, calls: list[tuple[str, str]]) -> None:
        self.model_name = model
        self._calls = calls

    def embed_documents(self, texts):
        self._calls.append(("text", self.model_name))
        return [[1.0, float(len(text))] for text in texts]

    def embed_query(self, text):
        self._calls.append(("query", self.model_name))
        return [1.0, float(len(text))]


@pytest.fixture()
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Return what each model embedded, in order. ``gone`` is no model."""
    found: list[tuple[str, str]] = []

    def build(settings: Settings) -> _Embedder:
        if settings.model == "gone":
            raise ModelUnavailable("There is no model 'gone'.")
        return _Embedder(settings.model or "default", found)

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", build)
    return found


def _config(tree: Path, text: str) -> Path:
    path = tree / CONFIG_DIRNAME / CONFIG_BASENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _databases() -> list[Path]:
    return sorted(bootstrap.index_dir(Settings()).glob("*.db"))


def _generation(tree: Path) -> str:
    import sqlite3

    path = bootstrap.catalog(Settings()).path_for(tree)
    with sqlite3.connect(path) as db:
        (found,) = db.execute("SELECT value FROM meta WHERE key = 'generation'")
    db.close()
    return found[0]


def _repository(path: Path) -> None:
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)


def _symbols(ish: Ish) -> list[str | None]:
    """Return the name of each chunk that a search of *ish* gives, sorted."""
    return sorted(chunk.symbol or "" for chunk, _ in ish.search("x", limit=50))


@pytest.fixture()
def tree(tmp_path: Path, calls) -> Path:
    """Return an indexed tree whose folder ``sub`` has a config file of its own."""
    tree = (tmp_path / "tree").resolve()
    (tree / "sub").mkdir(parents=True)
    (tree / "top.py").write_text("def watchdog():\n    pass\n")
    (tree / "sub" / "low.py").write_text("def kick():\n    pass\n")
    _config(tree, 'model = "of-the-tree"\ngit = false\nmax_chunks = 9\n')
    _config(tree / "sub", 'model = "of-the-folder"\nmax_chunks = 7\nlimit = 3\n')
    with Ish(tree) as ish:
        assert ish.index() == 2
    calls.clear()
    return tree


class TestAFolderInsideAnIndexedTree:
    """A folder with a config file made each refresh read its files again in turn."""

    def test_the_session_takes_what_decides_the_index_from_the_tree(
        self, tree: Path, calls
    ) -> None:
        with Ish(tree / "sub") as ish:
            assert ish.owner == tree
            assert (ish.settings.model, ish.settings.max_chunks) == ("of-the-tree", 9)
            # An option of a query is one of the session.
            assert ish.settings.limit == 3
            assert [chunk.symbol for chunk, _ in ish.search("kick")] == ["kick"]
        assert calls == [("query", "of-the-tree")]

    def test_no_round_writes_the_index_again(self, tree: Path, calls) -> None:
        before, stored = _generation(tree), _databases()
        for path in (tree / "sub", tree, tree / "sub"):
            with Ish(path) as ish:
                assert ish.index() == 2
                ish.search("kick")
                assert ish.index(here=True) == 2
        assert _generation(tree) == before
        assert _databases() == stored
        assert {kind for kind, _model in calls} == {"query"}

    def test_an_index_run_reads_the_whole_tree(self, tree: Path, calls) -> None:
        (tree / "new.py").write_text("def added():\n    pass\n")
        with Ish(tree / "sub") as ish:
            assert ish.index() == 3
        assert calls == [("text", "of-the-tree")]

    def test_a_refresh_of_it_is_one_of_the_whole_tree(self, tree: Path) -> None:
        (tree / "new.py").write_text("def added():\n    pass\n")
        (tree / "sub" / "low.py").write_text("def changed():\n    pass\n")
        with Ish(tree / "sub") as ish:
            ish.refresh()
            assert [chunk.symbol for chunk, _ in ish.search("x")] == ["changed"]
        assert bootstrap.build_daemon().asked[-1] == [tree]
        with Ish(tree) as ish:
            assert "added" in _symbols(ish)

    def test_the_command_names_the_tree(self, tree: Path, capsys, caplog) -> None:
        assert main(["index", str(tree / "sub")]) == 0
        said = capsys.readouterr().err.splitlines()
        assert said[-2:] == [
            f"The index of {tree} holds {tree / 'sub'}.",
            f"The index of {tree} holds 2 chunks.",
        ]

    def test_the_file_of_the_folder_is_named_as_no_rule_of_the_index(
        self, tree: Path, caplog
    ) -> None:
        with Ish(tree / "sub") as ish:
            ish.search("kick")
            ish.search("kick again")
        assert sorted(caplog.messages) == [
            f"{name} in {tree / 'sub' / CONFIG_DIRNAME / CONFIG_BASENAME} does not "
            f"change a stored index. Set {name} in "
            f"{tree / CONFIG_DIRNAME / CONFIG_BASENAME}."
            for name in ("max_chunks", "model")
        ]

    def test_an_index_that_the_folder_has_already_stays_its_own(
        self, tmp_path: Path, calls
    ) -> None:
        """The person made it before the index of the tree, and can forget it."""
        tree = (tmp_path / "t").resolve()
        (tree / "sub").mkdir(parents=True)
        (tree / "sub" / "low.py").write_text("def kick():\n    pass\n")
        _config(tree, 'model = "of-the-tree"\ngit = false\n')
        _config(tree / "sub", 'model = "of-the-folder"\n')
        for path in (tree / "sub", tree):
            with Ish(path, federate=False) as ish:
                ish.index()
        before = [_generation(path) for path in (tree / "sub", tree)]
        for path in (tree / "sub", tree, tree / "sub"):
            with Ish(path) as ish:
                ish.index()
                assert ish.index(here=True) == ish.held()
        assert [_generation(path) for path in (tree / "sub", tree)] == before
        calls.clear()
        with Ish(tree / "sub") as ish:
            assert ish.owner == tree / "sub"
            ish.search("kick")
            ish.forget_own()
            assert [chunk.symbol for chunk, _ in ish.search("kick")] == ["kick"]
            assert ish.owner == tree
        assert calls == [("query", "of-the-folder"), ("query", "of-the-tree")]

    def test_the_setup_checks_the_model_of_the_tree(
        self, tree: Path, monkeypatch
    ) -> None:
        """It said that a model is ready which no search of the folder uses."""
        from ish.interfaces.cli.setup import settings_here

        monkeypatch.chdir(tree / "sub")
        assert settings_here().model == "of-the-tree"

    def test_the_agent_hears_what_the_index_of_the_tree_leaves_out(
        self, tree: Path, monkeypatch, capsys
    ) -> None:
        import io
        import sys

        from ish.interfaces.mcp import server

        _config(tree, "[[grepable]]\npath = '/gen/'\nholds = 'one table per item'\n")
        monkeypatch.chdir(tree / "sub")
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hello) + "\n"))
        assert server.main([]) == 0
        said = json.loads(capsys.readouterr().out.splitlines()[0])
        assert "`/gen/` holds one table per item" in said["result"]["instructions"]

    def test_a_server_of_the_folder_keeps_the_tree(self, tree: Path) -> None:
        """It refreshes the index above it, so no client does the same beside it."""
        status = heartbeat.Status(tree / "sub", 4242, time.time())
        with Ish(tree / "sub") as ish:
            assert ish.keepers().kept == frozenset()
            heartbeat.write(heartbeat.status_for(tree / "sub"), status)
            assert ish.keepers().servers == {tree: ish.kept_by()}
            assert ish.keepers().kept == {tree}


class TestAFolderThatTheIndexAboveLeavesOut:
    """Its search found nothing, with status 0 and no word of why."""

    class Model:
        model_name = "m"

        def step(self, *_given, **_rest) -> Reply:
            return Reply(passages=(Passage("No.", ()),), covered=False)

    @pytest.fixture()
    def ignored(self, tmp_path: Path, calls) -> Path:
        """Return a folder that git ignores, whose own config sets git to false."""
        tree = (tmp_path / "tree").resolve()
        (tree / "gen+1").mkdir(parents=True)
        _repository(tree)
        (tree / ".gitignore").write_text("/gen+1/\n")
        (tree / "top.py").write_text("def watchdog():\n    pass\n")
        (tree / "gen+1" / "low.py").write_text("def kick():\n    pass\n")
        _config(tree / "gen+1", "git = false\n")
        with Ish(tree) as ish:
            assert ish.index() == 1
        return tree / "gen+1"

    def _says(self, folder: Path) -> str:
        config = folder.parent / CONFIG_DIRNAME / CONFIG_BASENAME
        return (
            f"The index of {folder.parent} holds nothing of {folder}. If git ignores "
            f"it, add 'gen\\+1/' to unignore in {config}."
        )

    def test_the_advice_puts_the_folder_in_the_index(self, ignored: Path) -> None:
        with Ish(ignored) as ish:
            said = ish.left_out()
        assert said == self._says(ignored)
        value = said.partition("add ")[2].partition(" to unignore")[0]
        _config(ignored.parent, f"unignore = [{value}]\n")
        with Ish(ignored) as ish:
            ish.refresh()
            assert [chunk.symbol for chunk, _ in ish.search("kick")] == ["kick"]
            assert ish.left_out() is None

    def test_a_file_that_is_left_out_is_named_as_a_file(self, ignored: Path) -> None:
        with Ish(ignored / "low.py") as ish:
            assert "add 'gen\\+1/low\\.py' to unignore" in (ish.left_out() or "")

    def test_the_expression_starts_where_the_scan_matches_it(self, tree: Path) -> None:
        """An ``include`` of the user file matches from the top of its tree."""
        assert to_unignore(tree / "sub", tree / "sub" / "a", ()).startswith("add 'a' ")

    @pytest.mark.parametrize(
        "name", ["it's gen", 'it\'s "x"', "a\tb", "a\x7fb", "gen é+1"]
    )
    def test_the_expression_is_toml_for_each_name(self, tree: Path, name: str) -> None:
        """A quote in the name made a file that stopped each search of the tree."""
        said = to_unignore(tree, tree / name, ())
        value = said.removeprefix("add ").partition(" to unignore")[0]
        [pattern] = tomllib.loads(f"unignore = [{value}]")["unignore"]
        assert re.fullmatch(pattern, name)

    def test_no_word_of_git_where_git_hides_nothing(
        self, ignored: Path, monkeypatch
    ) -> None:
        """No file of git can add a folder to the tree of a source on a server."""
        source = FakeSource({"docs/a.py": b"def watchdog():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        settings = of_the_user(Settings(sources=(ENTRY,)))
        [root] = bootstrap.source_roots(settings)
        bootstrap.refresh_indexes(settings, root, create=True)
        (root / "none").mkdir()
        _config(ignored.parent, "git = false\nexclude = ['gen']\n")
        for folder in (root / "none", ignored):
            with Ish(folder) as ish:
                said = f"The index of {folder.parent} holds nothing of {folder}."
                assert ish.left_out() == said

    def test_the_answer_lists_no_file_of_the_tree(
        self, ignored: Path, monkeypatch
    ) -> None:
        """An empty search of a folder took twice as long in a large tree."""
        with Ish(ignored) as ish:
            ish.search("kick")
            monkeypatch.setattr(SqliteVectorStore, "indexed_paths", None)
            assert ish.left_out() == self._says(ignored)

    def test_no_text_for_a_folder_that_the_index_holds(self, tree: Path) -> None:
        for path in (tree, tree / "sub"):
            with Ish(path) as ish:
                assert ish.left_out() is None
                found = [chunk for chunk, _ in ish.search("kick")]
                assert ish.left_out(found) is None

    def test_a_client_over_http_learns_no_path_above(self, ignored: Path) -> None:
        gate = bootstrap.build_served(Settings(), (ignored,))
        with Ish(ignored, served=gate) as ish:
            assert ish.left_out() == f"The index holds nothing of {ignored}."

    def test_a_client_over_http_hears_of_no_file_that_it_may_not_read(
        self, tree: Path
    ) -> None:
        """The folder holds one file, and the gate of the server refuses it."""
        gate = bootstrap.build_served(Settings(), (tree / "top.py",))
        with Ish(tree / "sub", served=gate) as ish:
            assert ish.left_out() == f"The index holds nothing of {ish.path}."
        with Ish(tree / "sub") as ish:
            assert ish.left_out() is None

    @pytest.mark.parametrize("words", [["index"], ["search", "kick"]])
    def test_each_command_says_so(
        self, ignored: Path, words: list[str], caplog, capsys
    ) -> None:
        before = _generation(ignored.parent)
        assert main([*words, str(ignored)]) == 0
        assert self._says(ignored) in caplog.messages
        assert f"holds {ignored}." not in capsys.readouterr().err
        assert _generation(ignored.parent) == before

    def test_the_file_of_the_folder_is_told_what_adds_it(
        self, ignored: Path, caplog
    ) -> None:
        """The advice to set git in the tree adds each file that git ignores."""
        with Ish(ignored) as ish:
            ish.search("kick")
        config = ignored.parent / CONFIG_DIRNAME / CONFIG_BASENAME
        assert caplog.messages == [
            f"git in {ignored / CONFIG_DIRNAME / CONFIG_BASENAME} does not change a "
            f"stored index. If git ignores {ignored}, add 'gen\\+1/' to unignore in "
            f"{config}."
        ]

    def test_an_answer_carries_it(
        self, ignored: Path, monkeypatch, caplog, capsys
    ) -> None:
        monkeypatch.setattr(
            bootstrap, "build_language_model", lambda s, **_: self.Model()
        )
        with Ish(ignored) as ish:
            assert ish.ask("what kicks").note == self._says(ignored)
        main(["ask", "what kicks", str(ignored)])
        assert self._says(ignored) in caplog.messages

    def test_a_result_of_a_source_beside_hides_no_word_of_it(
        self, ignored: Path, tmp_path: Path
    ) -> None:
        from ish.interfaces.mcp.server import IshTools

        place = (tmp_path / "notes").resolve()
        place.mkdir()
        (place / "n.md").write_text("# Kick\n\nnotes\n")
        settings = of_the_user(Settings(sources=(f"notes={place}",)))
        bootstrap.refresh_indexes(settings, place, create=True)
        found = IshTools(settings, ignored).search({"query": "kick"})
        assert "n.md:1-3" in found
        assert found.meta["note"] == self._says(ignored)
        above = IshTools(settings, ignored.parent).search({"query": "kick"})
        assert "note" not in above.meta

    def test_the_tools_of_an_agent_say_it(self, ignored: Path, monkeypatch) -> None:
        from ish.interfaces.mcp.server import IshTools

        tools = IshTools(Settings(), ignored)
        found = tools.search({"query": "kick"})
        assert self._says(ignored) in str(found)
        monkeypatch.setattr(
            bootstrap, "build_language_model", lambda s, **_: self.Model()
        )
        answer = json.loads(tools.ask({"question": "what kicks"}))
        assert answer["note"] == self._says(ignored)


class TestAFolderWithIndexesBelowIt:
    """``ish index`` gave the count of the indexes below as if it had run there."""

    @pytest.fixture()
    def folder(self, tree: Path) -> Path:
        (tree / "sub" / "deep").mkdir()
        (tree / "sub" / "deep" / "in.py").write_text("def deepest():\n    pass\n")
        with Ish(tree) as ish:
            ish.forget_own()
        for path in (tree / "sub" / "deep", tree):
            with Ish(path, federate=False) as ish:
                ish.index()
        return tree / "sub"

    def test_the_index_command_refreshes_the_indexes_below(
        self, folder: Path, capsys
    ) -> None:
        (folder / "deep" / "late.py").write_text("def late():\n    pass\n")
        assert main(["index", str(folder)]) == 0
        assert capsys.readouterr().err == (
            f"{folder} has no index of its own. A search of it reads the 1 index "
            "below it, with 2 chunks.\n"
        )

    def test_only_such_a_folder_reads_indexes_below(
        self, folder: Path, tree: Path
    ) -> None:
        for path, below in (
            (folder, [folder / "deep"]),
            (tree, []),
            (folder / "deep", []),
        ):
            with Ish(path) as ish:
                assert ish.read_below() == below
        with Ish(folder, federate=False) as ish:
            assert ish.read_below() == []


class TestARepositoryInAPlainFolder:
    """The index belongs to the folder, so git of the repository decides nothing."""

    @pytest.fixture()
    def plain(self, tmp_path: Path, calls) -> Path:
        plain = (tmp_path / "plain").resolve()
        (plain / "repo" / "gen").mkdir(parents=True)
        _repository(plain / "repo")
        (plain / "repo" / ".gitignore").write_text("/out.py\n")
        for name in ("kept", "out", "gen/made"):
            path = plain / "repo" / f"{name}.py"
            path.write_text(f"def {path.stem}():\n    pass\n")
        return plain

    def test_no_command_adds_or_drops_a_file_in_turn(self, plain: Path, caplog) -> None:
        repo = plain / "repo"
        assert main(["index", str(plain)]) == 0
        before = _generation(plain)
        for words in (["search", "x"], ["index"], ["--refresh", "x"]):
            for path in (repo, plain):
                assert main([*words, str(path)]) == 0
        with Ish(repo) as ish:
            assert _symbols(ish) == ["kept", "made", "out"]
        assert _generation(plain) == before
        assert not [text for text in caplog.messages if "git" in text]

    def test_a_pattern_counts_from_the_folder_of_the_index(self, plain: Path) -> None:
        _config(plain, 'exclude = ["repo/gen/"]\n')
        with Ish(plain) as ish:
            assert ish.index() == 2
        before = _generation(plain)
        with Ish(plain / "repo") as ish:
            assert _symbols(ish) == ["kept", "out"]
            ish.index()
        assert _generation(plain) == before

    def test_an_index_in_a_repository_keeps_its_rules(
        self, plain: Path, tmp_path: Path
    ) -> None:
        """A folder of the repository reads what git shows of it, as the tree does."""
        repo = plain / "repo"
        (repo / "gen" / ".gitignore").write_text("made.py\n")
        (repo / "gen" / "new.py").write_text("def fresh():\n    pass\n")
        with Ish(repo) as ish:
            assert ish.index() == 2
        before = _generation(repo)
        with Ish(repo / "gen") as ish:
            assert _symbols(ish) == ["fresh"]
        assert _generation(repo) == before


class TestAServerOfAnotherWorktree:
    """It refreshes the indexes that record its repository, and no other."""

    @pytest.fixture()
    def one(self, tmp_path: Path, calls) -> Path:
        """Return a repository in a plain folder. A server keeps its worktree."""
        one, worktree = (tmp_path / "src/one").resolve(), (tmp_path / "wt").resolve()
        one.mkdir(parents=True)
        (one / "a.py").write_text("def first():\n    pass\n")
        _repository(one)
        git = ["git", "-C", str(one), "-c", "user.name=a", "-c", "user.email=a@b.c"]
        for words in (
            ["add", "-A"],
            ["commit", "-qm", "x"],
            ["worktree", "add", "-q", str(worktree)],
        ):
            subprocess.run([*git, *words], check=True, capture_output=True)
        with Ish(worktree) as ish:
            ish.index()
        repository, _checkout = bootstrap.repository_identity(worktree)
        heartbeat.write(
            heartbeat.status_for(worktree),
            heartbeat.Status(worktree, 4242, time.time(), repository=repository),
        )
        return one

    def test_the_index_of_a_plain_folder_is_not_kept(self, one: Path) -> None:
        """Each new file stayed out of the results while the server ran."""
        with Ish(one.parent) as ish:
            ish.index()
        (one / "new.py").write_text("def second():\n    pass\n")
        with Ish(one) as ish:
            assert ish.kept_by() is None
            assert ish.keepers().kept == frozenset()
            ish.refresh()
            assert _symbols(ish) == ["first", "second"]

    @pytest.mark.parametrize("folder", ["", "docs"])
    def test_an_index_of_the_repository_is_kept(self, one: Path, folder: str) -> None:
        (one / "docs").mkdir()
        with Ish(one) as ish:
            assert ish.kept_by() is not None, "a build records the repository"
        built = bootstrap.build_search(load_settings(start=one), one, create=True)
        built.build_index(one)
        built.close()
        with Ish(one / folder) as ish:
            assert ish.kept_by() is not None
            assert ish.keepers().kept == {one}

    def test_a_server_of_the_repository_refreshes_the_folder_above(
        self, one: Path
    ) -> None:
        """It took the index of the other worktree for one below the repository."""
        with Ish(one.parent) as ish:
            ish.index()
        for create in (False, True):
            found = bootstrap.refresh_indexes(
                Settings(), one, checkouts=True, create=create
            )
            assert one.parent in found


class TestAnOwnerThatGoes:
    def test_the_index_run_builds_the_index_of_the_tree_again(
        self, tree: Path, monkeypatch
    ) -> None:
        """Another program can forget the index after the session chose it."""
        built = bootstrap.build_search
        gone: list[Path] = []

        def build(settings, path, **options):
            if path == tree and not gone:
                gone.append(path)
                with Ish(tree) as other:
                    gone.append(path)
                    other.forget_own()
            return built(settings, path, **options)

        with Ish(tree / "sub") as ish:
            assert ish.owner == tree
            monkeypatch.setattr(bootstrap, "build_search", build)
            assert ish.index() == 2
            assert ish.owner == tree
        assert gone


class TestAPreviewWhileTheModelLoads:
    def test_it_does_not_wait_for_the_open(self, tree: Path, monkeypatch) -> None:
        """The window froze for as long as the model took to load."""
        built = bootstrap.build_search
        opening_now, load = threading.Event(), threading.Event()

        def build(*given, **options):
            opening_now.set()
            assert load.wait(timeout=30)
            return built(*given, **options)

        monkeypatch.setattr(bootstrap, "build_search", build)
        read: list[tuple[str, ...]] = []
        with Ish(tree / "sub") as ish:
            opener = threading.Thread(target=lambda: ish.search("kick"))
            opener.start()
            assert opening_now.wait(timeout=30)
            preview = threading.Thread(
                target=lambda: read.append(ish.encodings_of(tree / "sub" / "low.py"))
            )
            preview.start()
            preview.join(timeout=10)
            waited = preview.is_alive()
            load.set()
            for thread in (opener, preview):
                thread.join(timeout=30)
        assert not waited
        assert read == [()]


class TestAnIndexThatAppearsAboveTheSession:
    @pytest.fixture()
    def low(self, tree: Path) -> Path:
        """Return the folder of the tree, whose index is gone."""
        with Ish(tree) as ish:
            ish.forget_own()
        return tree / "sub"

    def test_the_session_takes_its_settings(self, tree: Path, low: Path, calls) -> None:
        with Ish(low) as ish:
            assert ish.owner == low
            assert ish.settings.model == "of-the-folder"
            assert ish.search("kick") == []
            with Ish(tree) as above:
                above.index()
            calls.clear()
            assert [chunk.symbol for chunk, _ in ish.search("kick")] == ["kick"]
            assert ish.owner == tree
            assert ish.settings.model == "of-the-tree"
        assert calls == [("query", "of-the-tree")]

    def test_a_text_is_read_again_by_its_rules(self, tree: Path, low: Path) -> None:
        path = low / "note.md"
        path.write_bytes("# Kick\n\nSærlig.\n".encode("cp1252"))
        with Ish(low) as ish:
            chunk = Chunk(path, "", "section", "markdown", "Kick", 1, 3)
            assert ish.text_of(chunk) is None
            _config(tree, 'git = false\nencodings = ["cp1252"]\n')
            with Ish(tree) as above:
                above.index()
            ish.search("kick")
            assert "Særlig" in (ish.text_of(chunk) or "")

    def test_a_text_that_the_rules_before_gave_is_not_kept(
        self, tree: Path, low: Path
    ) -> None:
        """Both encodings read the bytes, and only the owner knows which is right."""
        path = low / "note.md"
        path.write_bytes("# Kick\n\nSærlig.\n".encode("cp1252"))
        _config(low, 'encodings = ["cp437"]\n')
        with Ish(low) as ish:
            chunk = Chunk(path, "", "section", "markdown", "Kick", 1, 3)
            assert "S\u00b5rlig" in (ish.text_of(chunk) or "")
            _config(tree, 'git = false\nencodings = ["cp1252"]\n')
            with Ish(tree) as above:
                above.index()
            ish.search("kick")
            assert "Særlig" in (ish.text_of(chunk) or "")

    def test_a_config_that_breaks_stops_the_search_until_it_reads_again(
        self, tree: Path, low: Path
    ) -> None:
        """A person edits the file while a window of the folder is open."""
        with Ish(low) as ish:
            assert ish.settings.model == "of-the-folder"
            with Ish(tree) as above:
                above.index()
            config = _config(tree, "model = = 1\n")
            for _ in range(2):
                with pytest.raises(ConfigError, match=f"Cannot parse {config}"):
                    ish.search("kick")
            assert ish.settings.model == "of-the-folder"
            _config(tree, 'model = "of-the-tree"\ngit = false\n')
            assert [chunk.symbol for chunk, _ in ish.search("kick")] == ["kick"]
            assert ish.settings.model == "of-the-tree"


class TestWhatDoesNotDecideAStoredIndex:
    """A variable, a flag, and a keyword change no stored index, and say so once."""

    @pytest.mark.parametrize("words", [["index"], ["search", "kick"]])
    def test_the_command_line(
        self, tree: Path, words: list[str], monkeypatch, calls, caplog
    ) -> None:
        monkeypatch.setenv("ISH_MODEL", "of-the-shell")
        before = _generation(tree)
        for _ in range(2):
            assert main([*words, str(tree), "--max-chunks", "1"]) == 0
        assert _generation(tree) == before
        assert {model for _kind, model in calls} <= {"of-the-tree"}
        config = tree / CONFIG_DIRNAME / CONFIG_BASENAME
        assert sorted(caplog.messages) == [
            f"--max-chunks does not change a stored index. Set max_chunks in {config}.",
            f"ISH_MODEL does not change a stored index. Set model in {config}.",
        ]

    def test_a_keyword_of_python(self, tree: Path, caplog) -> None:
        with Ish(tree, max_chunks=1, limit=1) as ish:
            assert ish.settings.max_chunks == 9
            assert len(ish.search("kick")) == 1
        assert caplog.messages == [
            "The keyword max_chunks does not change a stored index. "
            f"Set max_chunks in {tree / CONFIG_DIRNAME / CONFIG_BASENAME}."
        ]

    def test_an_index_in_memory_takes_them_all(
        self, tree: Path, monkeypatch, calls, caplog
    ) -> None:
        monkeypatch.setenv("ISH_MODEL", "of-the-shell")
        with Ish(tree / "sub", no_cache=True, max_chunks=5) as ish:
            assert ish.owner == tree / "sub"
            assert ish.settings.max_chunks == 5
            assert [chunk.symbol for chunk, _ in ish.search("kick")] == ["kick"]
        assert {model for _kind, model in calls} == {"of-the-shell"}
        assert caplog.messages == []

    def test_a_scan_of_the_disk_takes_them_all(
        self, tree: Path, monkeypatch, capsys, caplog
    ) -> None:
        monkeypatch.setenv("ISH_EXCLUDE", "/sub/")
        words = ["list", str(tree), "--sources", f"code={tree}"]
        assert main(words) == 0
        assert capsys.readouterr().out == "code/top.py:1-2  function  watchdog\n"
        assert caplog.messages == []


class TestASourceWithAModelOfItsOwn:
    """A person keeps a source on a model of its own, with one line in its root."""

    @pytest.fixture()
    def root(self, tmp_path: Path, monkeypatch, calls) -> Path:
        source = FakeSource({"docs/a.py": b"def watchdog():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        settings = of_the_user(Settings(sources=(ENTRY,)))
        [root] = bootstrap.source_roots(settings)
        _config(root, 'model = "of-the-specs"\n')
        monkeypatch.chdir(tmp_path)
        # The shell of the person can hold another model.
        monkeypatch.setenv("ISH_MODEL", "of-the-shell")
        return root

    def test_the_command_line(self, root: Path, calls, capsys) -> None:
        assert main(["search", "watchdog", "specs", "--refresh"]) == 0
        assert "specs/docs/a.py:1-2" in capsys.readouterr().out
        before = _generation(root)
        assert main(["search", "watchdog", "specs/docs"]) == 0
        assert "specs/docs/a.py:1-2" in capsys.readouterr().out
        assert calls == [
            ("text", "of-the-specs"),
            ("query", "of-the-specs"),
            ("query", "of-the-specs"),
        ]
        assert main(["search", "watchdog", "specs", "--refresh"]) == 0
        assert _generation(root) == before

    def test_the_picker(self, root: Path, calls) -> None:
        from ish.interfaces.tui.app import IshApp
        from tests.unit.interfaces.tui.fakes import _ready, _until

        bootstrap.refresh_indexes(load_settings(start=root), root, create=True)
        calls.clear()
        opened = opening.open_tree({}, False, root)
        app = IshApp(opened.session, root)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"watchdog")
                await _until(lambda: ("query", "of-the-specs") in calls)

        try:
            asyncio.run(body())
        finally:
            opened.session.close()
        assert {model for _kind, model in calls} == {"of-the-specs"}

    def test_the_session_of_the_window(self, root: Path, calls) -> None:
        from ish.interfaces.gui.app import _load_settings, _open_session

        assert _load_settings(root).model == "of-the-specs"
        with _open_session(root) as session:
            assert session.index() == 1
            assert [c.symbol for c, _ in session.search("watchdog")] == ["watchdog"]
        assert calls == [("text", "of-the-specs"), ("query", "of-the-specs")]


class TestSeveralModels:
    def test_words_alone_find_an_index_of_another_model(
        self, tree: Path, tmp_path: Path, calls
    ) -> None:
        """One search embeds its query once, with the model of its own path."""
        with Ish(tmp_path) as ish:
            assert ish.owner == tmp_path
            assert ish.search("reset the board") == []
            assert [c.symbol for c, _ in ish.search("find WATCHDOG")] == ["watchdog"]
        assert {model for _kind, model in calls} == {"default"}


class TestTheDirectoryOfASourceThatNobodyNames:
    """A search of it, and ``ish index``, emptied its index."""

    @pytest.fixture()
    def root(self, monkeypatch, tmp_path: Path, calls) -> Path:
        source = FakeSource({"a.py": b"def watchdog():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        settings = of_the_user(Settings(sources=(ENTRY,)))
        [root] = bootstrap.source_roots(settings)
        bootstrap.refresh_indexes(settings, root, create=True)
        of_the_user(Settings())
        return root

    @pytest.mark.parametrize(
        "words", [["index"], ["search", "watchdog"], ["list"], ["list", "types"]]
    )
    def test_each_command_leaves_its_index(
        self, root: Path, words: list[str], caplog, capsys
    ) -> None:
        before = _generation(root)
        assert main([*words, str(root)]) == 0
        assert _generation(root) == before
        said = [text for text in caplog.messages if "does not name" in text]
        assert said == (
            [
                f"{root} is the directory of a source that your config file does not "
                "name. ish leaves its index as it is. To refresh it, name the source "
                f"in sources in {user_config_path()}."
            ]
            if words == ["index"]
            else []
        )

    def test_a_folder_of_it_leaves_its_index_too(
        self, tmp_path: Path, monkeypatch, calls, capsys
    ) -> None:
        source = FakeSource({"docs/a.py": b"def watchdog():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        settings = of_the_user(Settings(sources=(ENTRY,)))
        [root] = bootstrap.source_roots(settings)
        bootstrap.refresh_indexes(settings, root, create=True)
        of_the_user(Settings())
        (root / "docs").mkdir()
        before = _generation(root)
        for words in (["index"], ["search", "watchdog"]):
            assert main([*words, str(root / "docs")]) == 0
        assert _generation(root) == before
        assert "docs/a.py" in capsys.readouterr().out

    def test_a_refresh_says_why_it_leaves_it(self, root: Path, caplog) -> None:
        with Ish(root) as ish:
            assert ish.index() == ish.held() == 1
        assert "that your config file does not name" in caplog.text


class TestATreeThatCannotBeRefreshed:
    """It stops itself alone."""

    @pytest.fixture()
    def parent(self, tmp_path: Path, calls) -> Path:
        parent = (tmp_path / "parent").resolve()
        for name in ("a", "b"):
            (parent / name).mkdir(parents=True)
            (parent / name / "one.py").write_text("def one():\n    pass\n")
            with Ish(parent / name, git=False) as ish:
                ish.index()
        return parent

    @pytest.mark.parametrize(
        ("text", "why"),
        [
            ('exclude = ["("]\n', "exclude"),
            ('languages = ["klingon"]\n', "klingon"),
            ('model = "gone"\n', "There is no model 'gone'."),
            ('encodings = ["nope"]\n', "nope"),
        ],
    )
    def test_a_bad_value_leaves_the_others_current(
        self, parent: Path, text: str, why: str, caplog
    ) -> None:
        _config(parent / "a", text)
        settings = load_settings(start=parent)
        assert bootstrap.refresh_indexes(settings, parent) == [parent / "b"]
        [said] = caplog.messages
        assert said.startswith(f"Cannot refresh {parent / 'a'}: ")
        assert why in said

    def test_a_model_of_one_tree_alone_is_an_error(self, parent: Path, capsys) -> None:
        _config(parent / "a", 'model = "gone"\n')
        assert main(["--refresh", str(parent / "a")]) == 1
        assert "There is no model 'gone'." in capsys.readouterr().err


class TestTheRulesOfEachIndexThatASearchReads:
    """A search of a parent reads each text as the index of its tree did."""

    @pytest.fixture()
    def parent(self, tmp_path: Path, calls) -> Iterator[Ish]:
        parent = (tmp_path / "parent").resolve()
        (parent / "a").mkdir(parents=True)
        (parent / "a" / "note.md").write_bytes("# Kick\n\nSærlig.\n".encode("cp1252"))
        _config(parent / "a", 'encodings = ["cp1252"]\ngit = false\n')
        with Ish(parent / "a") as ish:
            assert ish.index() == 1
        with Ish(parent) as ish:
            yield ish

    def test_the_encodings_of_its_tree(self, parent: Ish) -> None:
        [(chunk, _score)] = parent.search("kick()")
        assert parent.settings.encodings == ()
        assert parent.encodings_of(chunk.path) == ("cp1252",)
        assert "Særlig" in (parent.text_of(chunk) or "")
        assert "Særlig" in parent.preview(chunk)

    def test_a_config_that_nobody_can_read_gives_those_of_the_session(
        self, parent: Ish, caplog
    ) -> None:
        [(chunk, _score)] = parent.search("kick()")
        config = _config(parent.path / "a", "encodings = = 1\n")
        assert parent.encodings_of(chunk.path) == ()
        assert f"Cannot parse {config}" in caplog.text

    @pytest.mark.parametrize(
        ("text", "why"),
        [
            ('languages = ["klingon"]\n', "klingon"),
            ('encodings = ["nope"]\n', "'nope'"),
        ],
    )
    def test_a_config_that_no_parser_takes_stops_no_other_tree(
        self, parent: Ish, text: str, why: str, caplog
    ) -> None:
        """One bad child ended ``ish search PARENT --format text`` with an error."""
        other = parent.path / "b"
        other.mkdir()
        (other / "one.md").write_text("# One\n\nkick\n")
        with Ish(other, git=False) as ish:
            assert ish.index() == 1
        _config(parent.path / "a", text)
        for _ in range(2):
            found = {c.path.parent: parent.text_of(c) for c, _ in parent.search("x")}
        assert set(found) == {parent.path / "a", other}
        assert "kick" in (found[other] or "")
        [said] = [text for text in caplog.messages if why in text]
        assert said.startswith(f"ish reads the files of {parent.path / 'a'} without")

    def test_an_index_inside_an_index_reads_by_its_own_rules(
        self, tmp_path: Path, calls
    ) -> None:
        """The search of the outer tree could not read the text of the inner one."""
        tree = (tmp_path / "t").resolve()
        (tree / "sub").mkdir(parents=True)
        (tree / "sub" / "note.md").write_bytes("# Kick\n\nSærlig.\n".encode("cp1252"))
        (tree / "sub" / "part.py").write_text("def part():\n    pass\n")
        (tree / "top.md").write_text("# Top\n\nwords\n")
        _config(tree, 'git = false\nlanguages = ["markdown"]\n')
        _config(
            tree / "sub",
            'encodings = ["cp1252"]\nlanguages = ["markdown", "python"]\n',
        )
        for path, chunks in ((tree / "sub", 2), (tree, 1)):
            with Ish(path, federate=False) as ish:
                assert ish.index() == chunks
        with Ish(tree) as ish:
            found = {c.symbol: c for c, _ in ish.search("kick()", limit=9)}
            assert "Særlig" in (ish.text_of(found["Kick"]) or "")
            assert "def part" in (ish.text_of(found["part"]) or "")
            # A place of a kept answer names no language, so its suffix does.
            assert ish._language_of(tree / "sub" / "part.py") == "python"
            assert ish._language_of(tree / "part.py") == "text"

    def test_a_config_that_changes_decides_the_next_read(
        self, parent: Ish, caplog
    ) -> None:
        """An open session kept the first config that it read until it ended."""
        [(chunk, _score)] = parent.search("kick()")
        inner = parent.path / "a"
        for text, encodings in (
            ('encodings = ["cp437"]\ngit = false\n', ("cp437",)),
            ('encodings = ["nope"]\n', ()),
            ('encodings = ["cp1252"]\n', ("cp1252",)),
        ):
            _config(inner, text)
            for _ in range(2):
                parent.search("kick()")
                assert parent.encodings_of(chunk.path) == encodings
        assert "Særlig" in (parent.text_of(chunk) or "")
        assert len([text for text in caplog.messages if "'nope'" in text]) == 1

    def test_a_user_file_that_changes_decides_the_next_read(self, parent: Ish) -> None:
        [(chunk, _score)] = parent.search("kick()")
        _config(parent.path / "a", "git = false\n")
        for name in ("cp437", "cp1252"):
            of_the_user(Settings(encodings=(name,)))
            parent.search("kick()")
            assert parent.encodings_of(chunk.path) == (name,)

    def test_a_folder_that_gets_an_index_reads_by_its_own_rules(
        self, tmp_path: Path, calls
    ) -> None:
        """Both encodings read the bytes, and the text of the first one was kept."""
        tree = (tmp_path / "t").resolve()
        (tree / "sub").mkdir(parents=True)
        path = tree / "sub" / "note.md"
        path.write_bytes("# Kick\n\nSærlig.\n".encode("cp1252"))
        _config(tree, 'encodings = ["cp437"]\ngit = false\nlanguages = ["python"]\n')
        _config(tree / "sub", 'encodings = ["cp1252"]\nlanguages = ["markdown"]\n')
        chunk = Chunk(path, "", "section", "markdown", "Kick", 1, 3)
        with Ish(tree) as ish:
            ish.index()
            assert "Særlig" not in (ish.text_of(chunk) or "Særlig")
            bootstrap.build_search(
                index_settings(Settings(), tree / "sub"),
                tree / "sub",
                create=True,
                entries=[],
            ).build_index(tree / "sub")
            ish.search("kick")
            assert "Særlig" in (ish.text_of(chunk) or "")


class TestAnIndexInsideThatReadsLess:
    """The config of the inner tree took texts of the outer index away."""

    class Model:
        """Give each source it reads back as the answer."""

        model_name = "m"

        def __init__(self) -> None:
            self.read: list[str] = []

        def step(self, _question, sources, *_given, **_rest) -> Reply:
            self.read += [source.text for source in sources]
            return Reply(passages=(Passage("No.", ()),), covered=False)

    WORDS = {
        "Watchdog text of word": "doc.docx",
        "The reset value is 7.": "inc.adoc",
        "Særlig.": "note.md",
    }

    @pytest.fixture()
    def outer(self, tmp_path: Path, calls) -> Path:
        """Return a tree whose folder ``sub`` has an index of Python files alone.

        Its other encoding reads the bytes too, and gives another text.
        """
        outer = (tmp_path / "t").resolve()
        sub = outer / "sub"
        sub.mkdir(parents=True)
        (sub / "note.md").write_bytes("# Kick\n\nSærlig.\n".encode("cp1252"))
        (sub / "plain.py").write_text("def plain():\n    pass\n")
        (sub / "doc.docx").write_bytes(docx(para("Watchdog text of word")))
        (sub / "inc.adoc").write_text("= Regs\n\n== Watchdog\n\ninclude::a.txt[]\n")
        (sub / "a.txt").write_text("The reset value is 7.\n")
        _config(outer, 'git = false\nencodings = ["cp1252"]\n')
        _config(sub, 'languages = ["python"]\nencodings = ["cp437"]\n')
        for path, chunks in ((sub, 1), (outer, 5)):
            with Ish(path, federate=False) as ish:
                assert ish.index() == chunks
        return outer

    def _assert_whole(self, texts: Iterator[str | None]) -> None:
        joined = "\n".join(text or "" for text in texts)
        for words in self.WORDS:
            assert words in joined

    @pytest.mark.parametrize("gated", [False, True])
    def test_each_reader_gives_the_text_of_the_outer_index(
        self, outer: Path, gated: bool, monkeypatch
    ) -> None:
        gate = bootstrap.build_served(Settings(), (outer,)) if gated else None
        model = self.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        with Ish(outer, served=gate) as ish:
            found = [chunk for chunk, _ in ish.search("x", limit=9)]
            assert len(found) == 5
            self._assert_whole(ish.text_of(chunk) for chunk in found)
            self._assert_whole(text for text, _ in ish.excerpts(found))
            self._assert_whole(entry.text for entry in ish.sources("x", 9).chunks)
            self._assert_whole(ish.reread(chunk).text for chunk in found)
            shown = "\n".join(ish.preview(chunk) for chunk in found)
            assert "Særlig." in shown
            assert "Watchdog text of word" in shown
            [note] = [chunk for chunk in found if chunk.path.name == "note.md"]
            assert "Særlig." in (ish.whole(note).text or "")
            ish.ask("x")
        self._assert_whole(iter(model.read))

    def test_the_command_line(self, outer: Path, capsys) -> None:
        assert main(["search", "x", str(outer), "--format", "text"]) == 0
        self._assert_whole(iter([capsys.readouterr().out]))

    def test_an_index_older_than_its_config_loses_no_text(self, outer: Path) -> None:
        """A search of the outer tree does not refresh the inner index."""
        sub = outer / "sub"
        config = _config(sub, "git = false\n")
        with Ish(sub) as ish:
            assert ish.index() == 5
        config.write_text('languages = ["python"]\n')
        with Ish(outer) as ish:
            found = [chunk for chunk, _ in ish.search("x", limit=9)]
            self._assert_whole(ish.text_of(chunk) for chunk in found)

    def test_no_index_is_asked_when_the_rules_are_the_same(
        self, outer: Path, monkeypatch
    ) -> None:
        (outer / "sub" / CONFIG_DIRNAME / CONFIG_BASENAME).unlink()
        monkeypatch.setattr(stored, "rules_trees", None)
        with Ish(outer) as ish:
            assert ish.encodings_of(outer / "sub" / "note.md") == ("cp1252",)


@pytest.mark.usefixtures("calls")
class TestTwoIndexesThatReadOneFile:
    """Both encodings read the bytes, and each index holds its own chunk of them."""

    OUTER, INNER = "cp1252", "cp1251"

    def _indexed(self, tmp_path: Path, text: str, outer: str = "") -> Path:
        """Return a tree with a note of *text*, and an index of its folder too."""
        tree = (tmp_path / "t").resolve()
        (tree / "sub").mkdir(parents=True)
        (tree / "top.md").write_text("# Top\n")
        (tree / "sub" / "note.md").write_bytes(text.encode(self.OUTER))
        _config(tree, f'git = false\nencodings = ["{self.OUTER}"]\n{outer}')
        _config(tree / "sub", f'encodings = ["{self.INNER}"]\nexclude = []\n')
        for path in (tree / "sub", tree):
            with Ish(path, federate=False) as ish:
                ish.index()
        return tree

    def _notes(self, ish: Ish) -> dict[str, Chunk]:
        found = [chunk for chunk, _ in ish.search("x", limit=9)]
        return {c.symbol or "": c for c in found if c.path.name == "note.md"}

    def test_each_chunk_reads_as_its_own_index_did(self, tmp_path: Path) -> None:
        """A chunk of the other index at the same lines gave its rules to both."""
        from ish.interfaces.tui.app import IshApp

        text = "# Sær\n\næøå\n"
        with Ish(self._indexed(tmp_path, text)) as ish:
            found = self._notes(ish)
            wrong = text.encode(self.OUTER).decode(self.INNER)
            expected = {"Sær": text, "S\u0436r": wrong}
            assert set(found) == set(expected)
            for symbol, chunk in found.items():
                for read in (
                    ish.text_of(chunk),
                    ish.excerpt(chunk)[0],
                    ish.preview(chunk),
                    ish.whole(chunk).text,
                    IshApp(ish, ish.path)._around(chunk).text,
                ):
                    assert (read or "").strip() == expected[symbol].strip()

    def test_the_outer_index_decides_a_chunk_that_both_hold(
        self, tmp_path: Path
    ) -> None:
        """A search of the outer tree gave the text of the inner encoding."""
        with Ish(self._indexed(tmp_path, "# Kick\n\næøå\n")) as ish:
            [chunk] = self._notes(ish).values()
            assert "æøå" in (ish.text_of(chunk) or "")
            assert "æøå" in ish.preview(chunk)
            assert ish.encodings_of(chunk.path) == (self.OUTER, self.INNER)

    def test_a_copy_of_a_source_opens_as_the_index_of_the_chunk_read_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A file on a server opens from a copy, which `opening()` decodes."""
        text = "# Sær\n\næøå\n"
        source = FakeSource(
            {"top.md": b"# Top\n", "sub/note.md": text.encode("cp1252")}
        )
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        given = of_the_user(Settings(sources=(ENTRY,)))
        [root] = bootstrap.source_roots(given)
        _config(root, f'encodings = ["{self.OUTER}"]\n')
        _config(root / "sub", f'encodings = ["{self.INNER}"]\n')
        for path in (root / "sub", root):
            bootstrap.refresh_indexes(given, path, create=True)
        with Ish(root) as ish:
            found = self._notes(ish)
            expected = {"Sær": text, "S\u0436r": text.encode("cp1252").decode("cp1251")}
            assert set(found) == set(expected)
            for symbol, chunk in found.items():
                path = ish.opening(chunk).file
                assert path is not None
                assert path.read_text(encoding="utf-8") == expected[symbol]

    def test_a_source_of_a_kept_chat_reads_by_its_lines(self, tmp_path: Path) -> None:
        """It names no kind. The outer index holds other lines of the file."""
        tree = self._indexed(tmp_path, "# Kick\n\næøå\n")
        path = tree / "sub" / "note.md"
        path.write_bytes(path.read_bytes() + "\n# More\n\nø\n".encode(self.OUTER))
        with Ish(tree / "sub") as ish:
            ish.index()
        with Ish(tree) as ish:
            kept = Chunk(path, "", "", "", "Kick", 1, 4)
            [inner] = [c for c in ish.chunks() if c.identity[:2] == (1, 4)]
            assert inner.symbol == "Kick"
            assert "\u0436\u0448\u0435" in (ish.reread(kept).text or "")

    def test_an_inner_index_older_than_its_config_loses_no_text(
        self, tmp_path: Path
    ) -> None:
        """Another chunk at the same lines counted as the one of the index."""
        text = "# S\u0436r\n\n\u0436\u0448\u0435\n".encode(self.INNER).decode(
            self.OUTER
        )
        tree = self._indexed(tmp_path, text, "exclude = ['sub']\n")
        config = _config(tree / "sub", 'encodings = ["cp437"]\nexclude = []\n')
        _config(tree, f"git = false\nexclude = ['sub']\nencodings = ['{self.INNER}']\n")
        with Ish(tree) as ish:
            [(symbol, chunk)] = self._notes(ish).items()
            assert symbol == "S\u0436r"
            assert "\u0436\u0448\u0435" in (ish.text_of(chunk) or "")
            # The config of the folder takes no such file now.
            config.write_text('languages = ["python"]\nexclude = []\n')
            ish.search("x")
            assert ish.encodings_of(chunk.path) == (self.INNER,)
            assert "\u0436\u0448\u0435" in (ish.whole(chunk).text or "")
            assert ish._language_of(chunk.path) == "markdown"


class TestWhatTheUserFileGives:
    """Each option of the user file reaches the reads that need it."""

    def test_an_include_counts_from_the_tree_of_the_index(self, tree: Path) -> None:
        """Counted from the folder, it matched nothing, and the search pruned all."""
        of_the_user(Settings(include=("sub/",)))
        with Ish(tree) as ish:
            assert ish.index() == 1
        before = _generation(tree)
        with Ish(tree / "sub") as ish:
            assert [chunk.symbol for chunk, _ in ish.search("kick")] == ["kick"]
            assert ish.index() == 1
        assert _generation(tree) == before

    def test_a_source_of_a_flag_is_no_place_of_a_server(self, monkeypatch) -> None:
        source = FakeSource({"a.py": b"def watchdog():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        given = Settings(sources=(ENTRY,))
        [root] = bootstrap.source_roots(given)
        assert bootstrap.locate(given, Path("specs")) == root
        assert bootstrap.locate(given, Path("specs"), within=()) is None
        assert bootstrap.build_served(given, ())(root / "a.py") is False
        of_the_user(given)
        assert bootstrap.locate(Settings(), Path("specs"), within=()) == root
        assert bootstrap.build_served(Settings(), ())(root / "a.py") is True

    def test_a_session_reads_the_sources_of_the_user_file_alone(
        self, tree: Path, monkeypatch
    ) -> None:
        source = FakeSource({"a.py": b"def watchdog():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        given = Settings(sources=(ENTRY,))
        with Ish(tree, settings=given) as ish:
            assert ish.files.roots == ()
        of_the_user(given)
        with Ish(tree) as ish:
            assert ish.files.roots == tuple(bootstrap.source_roots(given))


class TestAnInvalidSource:
    def test_the_settings_of_a_folder_still_read(self, tree: Path) -> None:
        """A window reads them as it opens, and then shows why a search fails."""
        of_the_user(Settings(sources=("nourl",)))
        with Ish(tree / "sub") as ish:
            assert ish.settings.limit == 3
            with pytest.raises(ValueError, match="'nourl' has no URL"):
                ish.search("kick")

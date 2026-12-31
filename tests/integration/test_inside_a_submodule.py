"""Prove which index a search inside a git submodule reads.

Make a real repository with a real submodule, and index the whole of it. A fake
git cannot pin this: the claim is that a submodule reports another repository
than the tree around it, and a worktree inside the tree reports the same one.
"""

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.board import Board
from ish.application.freshness import is_watched, no_index
from ish.application.keeping import Keeping
from ish.application.ports.daemon import Phase, TreeState
from ish.application.ports.vector_store import StoreBusy, StoreUnreadable
from ish.interfaces import daemon_control as control
from ish.interfaces.cli import run
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.processes import shown
from ish.interfaces.python.api import Ish
from ish.settings import (
    ConfigError,
    Settings,
    index_settings,
    load_settings,
    user_config_path,
)
from tests.aged import daemon_of_the_test
from tests.integration.test_worktrees import CountingBackend, git
from tests.local_daemon import TestIndexer, at_once

FILES = {
    "src/app.md": "# Start\n\nThe program reads its options.\n",
    "docs/guide.md": "# Guide\n\nHow to start the program.\n",
}
MODULE = {
    "pump.md": "# Pump pressure\n\nThe pump holds 4 bar.\n",
    "deep/valve.md": "# Valve\n\nThe valve opens at 6 bar.\n",
}


def write(tree: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def repository(tree: Path, files: dict[str, str]) -> Path:
    """Make a repository at *tree* whose one commit holds *files*."""
    write(tree, files)
    git(tree, "init", "-q")
    git(tree, "config", "user.email", "t@example.com")
    git(tree, "config", "user.name", "Test")
    git(tree, "add", ".")
    git(tree, "commit", "-qm", "first")
    return tree


def config(tree: Path, text: str) -> None:
    write(tree, {".ish/config.toml": text})


def index(path: Path) -> int:
    with Ish(path) as ish:
        return ish.index()


def trees() -> set[Path]:
    """Return the tree of each stored index."""
    return {entry.tree for entry in bootstrap.catalog(Settings()).entries()}


def names(ish: Ish, query: str = "x", **filters) -> set[str]:
    """Return the path of each result of *query*, from the path of *ish*."""
    found = ish.search(query, limit=50, **filters)
    return {str(chunk.path.relative_to(ish.path)) for chunk, _ in found}


@pytest.fixture()
def root(tmp_path: Path, monkeypatch) -> Path:
    """A repository with ``git = false`` and the submodule ``specs``, not indexed."""
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", CountingBackend)
    CountingBackend.embedded = []
    library = repository(tmp_path / "library", MODULE)
    root = repository((tmp_path / "root").resolve(), FILES)
    git(
        root,
        *("-c", "protocol.file.allow=always"),
        *("submodule", "add", "-q", str(library), "specs"),
    )
    git(root, "commit", "-qm", "add the submodule")
    config(root, "git = false\n")
    return root


@pytest.fixture()
def indexed(root: Path) -> Path:
    """The same repository, with one index that holds the submodule too."""
    assert index(root) == 4
    assert trees() == {root}
    CountingBackend.embedded.clear()
    return root


class TestASubmoduleInTheIndexOfItsRoot:
    """A search in a submodule said that it has no index, beside one that holds it."""

    def test_the_command_line_finds_its_files(self, indexed: Path, capsys) -> None:
        assert run(["pump pressure", str(indexed / "specs")]) == 0
        shown = capsys.readouterr()
        assert "pump.md" in shown.out
        assert "guide.md" not in shown.out
        assert "no index" not in shown.err
        assert CountingBackend.embedded == []

    @pytest.mark.parametrize(
        ("folder", "held"),
        [
            ("docs", {"guide.md"}),
            ("specs", {"pump.md", "deep/valve.md"}),
            ("specs/deep", {"valve.md"}),
        ],
    )
    def test_each_read_is_that_of_an_ordinary_folder(
        self, indexed: Path, folder: str, held: set[str]
    ) -> None:
        path = indexed / folder
        with Ish(path) as ish:
            assert ish.no_index() is None and ish.left_out() is None
            assert ish.stored() and not ish.has_own_index()
            assert ish.owner == indexed
            assert ish.settings.git is False
            assert names(ish) == held
            assert {str(c.path.relative_to(path)) for c in ish.chunks()} == held
            # The count is that of the whole index, for each folder in it.
            assert ish.held() == 4
            assert ish.trees_in_use() == list(ish.checks()) == [indexed]
            assert ish.reach().notice is None

    def test_a_filter_with_a_path_counts_from_the_submodule(
        self, indexed: Path
    ) -> None:
        with Ish(indexed / "specs") as ish:
            assert names(ish, under="/deep/") == {"deep/valve.md"}
            assert names(ish, "under:^/deep/ valve") == {"deep/valve.md"}
            assert names(ish, under="/docs/") == set()

    def test_the_tools_of_an_agent_read_it(self, indexed: Path) -> None:
        specs = indexed / "specs"
        tools = IshTools(load_settings(start=specs), specs)
        try:
            assert json.loads(tools.index_exists({})) == {"exists": True, "chunks": 4}
            assert "4 bar" in tools.read_file({"file": "pump.md"})
            found = tools.sources({"query": "pump pressure", "format": "json"})
            assert "4 bar" in found and "guide.md" not in found
        finally:
            tools.close()

    def test_a_refresh_from_inside_is_one_of_the_root(self, indexed: Path) -> None:
        write(indexed, {"specs/new.md": "# Filter\n\nChange it.\n"})
        write(indexed, {"docs/new.md": "# Oil\n\nChange it too.\n"})
        with Ish(indexed / "specs") as ish:
            ish.refresh()
            assert "new.md" in names(ish)
        with Ish(indexed) as ish:
            assert {"specs/new.md", "docs/new.md"} <= names(ish)
        assert trees() == {indexed}
        assert len(CountingBackend.embedded) == 2

    @pytest.mark.parametrize("folder", ["docs", "specs", "specs/deep"])
    def test_the_index_command_names_the_root(
        self, indexed: Path, folder: str, capsys
    ) -> None:
        for more in ([], ["--here"]):
            assert run(["index", str(indexed / folder), *more]) == 0
            assert capsys.readouterr().err.splitlines()[-2:] == [
                f"The index of {indexed} holds {indexed / folder}.",
                f"The index of {indexed} holds 4 chunks.",
            ]
        assert trees() == {indexed}
        assert CountingBackend.embedded == []

    def test_the_daemon_keeps_the_index_of_the_root_for_it(self, indexed: Path) -> None:
        """A watched submodule gets no index beside the one that holds it."""
        specs = indexed / "specs"
        assert bootstrap.build_watch_list().add(specs)
        write(specs, {"new.md": "# Filter\n\nChange it.\n"})
        keeping = Keeping(
            [TestIndexer(load_settings(start=specs))],
            Board(),
            bootstrap.build_watch_list(),
            start=at_once,
        )
        keeping.keep([specs])
        while keeping.turn():
            pass
        assert [state.tree for state in keeping.states()] == [indexed]
        assert trees() == {indexed}
        with Ish(specs) as ish:
            assert "new.md" in names(ish)
        with Ish(indexed) as ish, pytest.raises(StoreBusy) as refused:
            ish.forget_own()
        assert str(refused.value) == is_watched(specs)

    def test_an_index_of_its_own_wins(self, root: Path) -> None:
        index(root / "specs")
        index(root)
        write(root, {"specs/new.md": "# Filter\n\nChange it.\n"})
        with Ish(root / "specs") as ish:
            assert ish.owner == root / "specs"
            assert ish.index() == 3
        with Ish(root, federate=False) as ish:
            assert "specs/new.md" not in names(ish)

    def test_a_folder_that_the_index_lacks_is_that_of_an_ordinary_folder(
        self, indexed: Path, capsys
    ) -> None:
        """A second index of the folder would hide each file that comes later."""
        for folder in (indexed / "docs" / "new", indexed / "specs" / "new"):
            folder.mkdir()
            said = f"The index of {indexed} holds nothing of {folder}."
            assert run(["index", str(folder)]) == 0
            assert said in capsys.readouterr().err
            write(folder, {"a.md": "# Added\n\nLater.\n"})
            assert run(["index", str(folder)]) == 0
            assert run(["added", str(folder)]) == 0
            assert "a.md" in capsys.readouterr().out
        assert trees() == {indexed}

    def test_the_watch_command_shows_the_index_that_holds_it(
        self, indexed: Path, capsys
    ) -> None:
        """The daemon keeps the index of the root for it, and said nothing of it."""
        assert run(["watch", str(indexed / "specs")]) == 0
        capsys.readouterr()
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says = {indexed: TreeState(indexed, checked=time.time() - 40)}
        assert run(["watch"]) == 0
        said = capsys.readouterr().out
        assert f"{indexed / 'specs'}  {shown(indexed)}: " in said
        assert "s ago" in said


class TestASubmoduleThatTheIndexLeavesOut:
    """git lists no file of a submodule, so the index of the root holds none."""

    @pytest.fixture()
    def tracked(self, root: Path) -> Path:
        config(root, "")
        assert index(root) == 2
        return root

    def test_it_has_no_index(self, tracked: Path, capsys) -> None:
        specs = tracked / "specs"
        assert run(["pump pressure", str(specs)]) == 1
        assert no_index(specs) in capsys.readouterr().err
        with Ish(specs) as ish:
            assert ish.owner == specs and not ish.stored()

    def test_a_daemon_that_builds_the_index_of_the_root_again_reads_none_of_it(
        self, tracked: Path
    ) -> None:
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says = {tracked: TreeState(tracked, Phase.REFRESHING)}
        with Ish(tracked / "specs") as ish:
            assert ish.no_index() == no_index(tracked / "specs")

    def test_the_index_of_the_root_can_go_while_the_daemon_keeps_the_submodule(
        self, tracked: Path
    ) -> None:
        """The refusal named the submodule, whose files that index does not hold."""
        assert run(["watch", str(tracked / "specs")]) == 0
        with Ish(tracked) as ish:
            assert list(ish.forget_own()) == [tracked]

    def test_the_index_command_gives_it_one(self, tracked: Path) -> None:
        assert index(tracked / "specs") == 2
        assert trees() == {tracked, tracked / "specs"}
        with Ish(tracked / "specs") as ish:
            assert names(ish) == {"pump.md", "deep/valve.md"}

    def test_the_watch_command_has_no_word_of_it(self, tracked: Path, capsys) -> None:
        assert run(["watch", str(tracked / "specs")]) == 0
        capsys.readouterr()
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says = {tracked: TreeState(tracked, checked=time.time() - 40)}
        assert run(["watch"]) == 0
        assert control.NO_WORD in capsys.readouterr().out

    def test_an_open_session_follows_the_options_of_the_root(
        self, tracked: Path
    ) -> None:
        """The file of the index stays the same, so its name and inode say nothing."""
        specs = tracked / "specs"
        with Ish(specs) as ish:
            assert names(ish) == set() and ish.settings.git is True
            config(tracked, "git = false\n")
            assert names(ish) == set()
            assert ish.owner == tracked and ish.settings.git is False
            assert ish.no_index() is None
            assert ish.left_out() == f"The index of {tracked} holds nothing of {specs}."
            index(tracked)
            assert names(ish) == {"pump.md", "deep/valve.md"}
            config(tracked, "")
            assert names(ish) == set()
            assert ish.owner == specs
            assert ish.no_index() == no_index(specs)

    @pytest.mark.parametrize("git_option", ["", "git = false\n"])
    def test_an_open_session_goes_on_beside_a_config_that_nobody_can_read(
        self, tracked: Path, git_option: str
    ) -> None:
        """An editor can save half of the file. A session in a folder goes on too."""
        config(tracked, git_option)
        index(tracked)
        with Ish(tracked / "docs") as folder, Ish(tracked / "specs") as ish:
            held, owner = names(ish), ish.owner
            assert names(folder) == {"guide.md"}
            config(tracked, "git = = false\n")
            assert (names(ish), ish.owner) == (held, owner)
            assert names(folder) == {"guide.md"}
            config(tracked, "git = false\n")
            index(tracked)
            assert names(ish) == {"pump.md", "deep/valve.md"}

    def test_an_open_session_decides_again_after_a_config_that_did_not_read(
        self, indexed: Path
    ) -> None:
        """The options of the root moved it while its own config was half saved."""
        specs = indexed / "specs"
        with Ish(specs) as ish:
            assert ish.owner == indexed
            config(specs, "git = = false\n")
            config(indexed, "")
            with pytest.raises(ConfigError):
                names(ish)
            config(specs, "")
            assert names(ish) == set()
            assert (ish.owner, ish.no_index()) == (specs, no_index(specs))


class TestTheOptionsOfTheRootDecide:
    """What the index of the root holds decided it, and one held file hid the rest."""

    @pytest.fixture(params=["a tracked file", "a folder that unignore names"])
    def partly(self, root: Path, request) -> tuple[Path, set[str]]:
        """Return a repository in the tree, whose index holds a part of it."""
        if request.param == "a folder that unignore names":
            config(root, 'unignore = ["specs/deep/"]\n')
            assert index(root) == 3
            return root / "specs", {"pump.md", "deep/valve.md"}
        tool = root / "tool"
        write(root, {".gitignore": "tool/*\n", "tool/readme.md": "# Tool\n\nOne.\n"})
        git(root, "add", ".gitignore")
        git(root, "add", "-f", "tool/readme.md")
        git(root, "commit", "-qm", "keep one file of the tool")
        repository(tool, MODULE)
        config(root, "")
        assert index(root) == 3
        return tool, {"readme.md", "pump.md", "deep/valve.md"}

    def test_a_part_of_it_hides_no_other_file(
        self, partly: tuple[Path, set[str]], capsys
    ) -> None:
        tree, files = partly
        assert run(["pump", str(tree)]) == 1
        assert no_index(tree) in capsys.readouterr().err
        assert run(["index", str(tree)]) == 0
        with Ish(tree) as ish:
            assert ish.owner == tree and names(ish) == files

    def test_one_that_arrives_later_is_a_folder_of_the_tree(
        self, indexed: Path, capsys
    ) -> None:
        """The index holds nothing of it yet, and ish asked for a second index."""
        folder, later = indexed / "new", repository(indexed / "later", MODULE)
        write(folder, MODULE)
        for path in (folder, later):
            assert run(["pump", str(path)]) == 0
            said = capsys.readouterr().err
            assert f"The index of {indexed} holds nothing of {path}." in said
        assert run(["index", str(later)]) == 0
        assert trees() == {indexed}
        with Ish(later) as ish:
            assert names(ish) == {"pump.md", "deep/valve.md"}

    def test_the_first_index_command_after_a_change_takes_the_new_options(
        self, indexed: Path
    ) -> None:
        specs = indexed / "specs"
        config(indexed, "")
        assert index(specs) == 2
        assert trees() == {indexed, specs}
        with Ish(specs) as ish:
            ish.forget_own()
            config(indexed, "git = false\n")
            assert ish.index() == 4
        assert trees() == {indexed}

    @pytest.mark.parametrize(
        ("options", "own", "building"),
        [
            ('unignore = ["specs"]\n', "", True),
            ("git = false\n", "git = true\n", True),
            ('unignore = ["specs/deep/"]\n', "", False),
            ('git = false\nexclude = ["^/specs/"]\n', "", False),
        ],
    )
    def test_the_text_during_a_build_says_what_the_index_will_hold(
        self, root: Path, options: str, own: str, building: bool
    ) -> None:
        specs = root / "specs"
        config(root, options)
        config(specs, own)
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says = {root: TreeState(root, Phase.REFRESHING)}
        with Ish(specs) as ish:
            assert ish.no_index() == no_index(specs, building=building)
        daemon.says = {}
        index(root)
        with Ish(specs) as ish:
            assert (ish.no_index() is None) is building

    def test_a_damaged_index_that_never_held_it_stops_nothing(
        self, indexed: Path
    ) -> None:
        specs, docs = indexed / "specs", indexed / "docs"
        file = bootstrap.catalog(Settings()).path_for(indexed)
        with closing(sqlite3.connect(file)) as damaged, damaged:
            damaged.execute("DROP TABLE files")
        said = []
        for folder in (docs, specs):
            with Ish(folder) as ish, pytest.raises(StoreUnreadable) as refused:
                ish.search("x")
            said.append(str(refused.value))
        assert said[0] == said[1]
        config(indexed, "")
        assert index(specs) == 2
        with Ish(specs) as ish:
            assert names(ish) == {"pump.md", "deep/valve.md"}

    def test_one_with_a_name_is_a_source_of_another_tree(
        self, indexed: Path, tmp_path: Path
    ) -> None:
        """No index of the source came, and a search of the tree left it out."""
        specs = indexed / "specs"
        other = tmp_path / "other"
        write(other, {"o.md": "# Other\n\nHello there.\n"})
        source = {"name": "lib", "path": str(specs), "labels": ["hw"]}
        table = "".join(
            f"{key} = {json.dumps(given)}\n" for key, given in source.items()
        )
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text(f"[[sources]]\n{table}")
        index(other)
        with Ish(other) as ish:
            found = {chunk.path for chunk, _ in ish.search("x", limit=50)}
            assert found == {other / "o.md", specs / "pump.md", specs / "deep/valve.md"}
            labeled = ish.search("x", limit=50, label=["hw"])
            assert {chunk.path.parent for chunk, _ in labeled} == {
                specs,
                specs / "deep",
            }
            (listed,) = ish.entries("sources")
            assert (listed["name"], listed["chunks"]) == ("lib", 2)

    @pytest.mark.parametrize("git_option", ["", "git = false\n"])
    def test_a_config_of_the_root_of_no_use_stops_nothing_in_it(
        self, root: Path, git_option: str, capsys
    ) -> None:
        """The submodule replaces the bad pattern, so its own config is good."""
        specs = root / "specs"
        config(root, git_option)
        index(root)
        config(root, git_option + 'exclude = ["("]\n')
        config(specs, "exclude = []\n")
        assert run(["pump", str(specs)]) == 1
        assert no_index(specs) in capsys.readouterr().err
        assert run(["index", str(specs)]) == 0
        assert trees() == {root, specs}
        with Ish(specs) as ish:
            assert names(ish) == {"pump.md", "deep/valve.md"}


ALL = {"pump.md", "deep/valve.md", "deep/far/tool.py"}
DEEP = {"deep/valve.md", "deep/far/tool.py"}


class TestTheRuleIsWhatTheWalkDoes:
    """Compare the answer from the options with the files that a walk takes."""

    @staticmethod
    def walked(tree: Path, folder: Path) -> set[str]:
        """Return the files that a real walk of *tree* takes in *folder*."""
        scan = bootstrap.build_scan(index_settings(Settings(), tree), tree)
        found = [path for path in scan.discover(tree) if folder in path.parents]
        return {str(path.relative_to(folder)) for path in found}

    @pytest.mark.parametrize(
        ("options", "files", "taken"),
        [
            # Git chooses the files, and it names none of another repository.
            ("", set(), False),
            ('unignore = ["specs"]', ALL, True),
            ('unignore = ["specs/"]', ALL, True),
            ('unignore = [".*"]', ALL, True),
            ('unignore = ["docs/"]', set(), False),
            ('unignore = ["specs/deep/"]', DEEP, False),
            ('unignore = ["specs/.+/"]', DEEP, False),
            ('unignore = ["specs/[^/]+$"]', {"pump.md"}, False),
            ('unignore = [".*[.]md$"]', ALL - {"deep/far/tool.py"}, False),
            ('unignore = ["specs/"]\nexclude = ["/deep/"]', {"pump.md"}, True),
            ('unignore = ["specs/"]\nexclude = ["^/specs/$"]', set(), False),
            ('unignore = ["specs/"]\ninclude = ["docs/"]', set(), False),
            # The walk alone chooses them.
            ("git = false", ALL, True),
            ('git = false\nunignore = ["docs/"]', ALL, True),
            ('git = false\ninclude = ["specs"]', ALL, True),
            ('git = false\ninclude = ["docs/", "specs/"]', ALL, True),
            ('git = false\ninclude = ["docs/"]', set(), False),
            ('git = false\ninclude = ["specs/deep/"]', DEEP, False),
            ('git = false\ninclude = ["specs/[^/]+$"]', {"pump.md"}, False),
            ('git = false\nexclude = ["^/specs/"]', set(), False),
            ('git = false\nexclude = ["^/specs/$"]', set(), False),
            ('git = false\nexclude = ["^/specs/.+"]', set(), False),
            ('git = false\nexclude = ["^/specs/deep/"]', {"pump.md"}, True),
            ('git = false\nexclude = ["^/specs/[^/]+$"]', DEEP, True),
            ('git = false\nexclude = ["[.]md$"]', {"deep/far/tool.py"}, True),
            ('git = false\nexclude = ["/[^./]+$"]', ALL, True),
            ('git = false\nexclude = ["\\\\d"]', ALL, True),
            ('git = false\nexclude = ["/[^./]+$", "\\\\d"]', ALL, True),
            ('git = false\nexclude = ["/specs/[^/]+$", "/[^./]+$"]', DEEP, True),
            (
                'git = false\nexclude = ["^/specs/.+/", "/[^./]+$"]',
                {"pump.md"},
                True,
            ),
            # It leaves out each file that is here, and not each one that can come.
            ('git = false\nexclude = ["[a-z][.][a-z]+$"]', set(), True),
            ('git = false\nignore = ["specs"]', set(), False),
            ('git = false\nignore = ["deep"]', {"pump.md"}, True),
            ('git = false\ngrepable = ["^/specs/ = maps"]', set(), False),
            ('git = false\ngrepable = ["^/specs/$ = maps"]', set(), False),
            ('git = false\ngrepable = ["^/specs/deep/ = maps"]', {"pump.md"}, True),
            ('git = false\ngrepable = ["\\\\d = maps"]', ALL, True),
        ],
    )
    def test_of_a_submodule(
        self, root: Path, options: str, files: set[str], taken: bool
    ) -> None:
        specs = root / "specs"
        write(specs, {"deep/far/tool.py": "def turn() -> None:\n    pass\n"})
        config(root, options)
        assert self.walked(root, specs) == files
        assert bootstrap.OuterTrees()(root, root, specs) is taken

    @pytest.mark.parametrize(
        ("options", "taken"),
        [
            ("git = false", True),
            ('git = false\nexclude = ["^/parts/other/lib/"]', False),
            ('git = false\nexclude = ["^/other/lib/"]', True),
            ('git = false\nexclude = ["/other/$"]', False),
            ('git = false\nignore = ["other"]', False),
            ('git = false\nignore = ["parts"]', False),
            ('git = false\ninclude = ["parts/other/"]', True),
            ('git = false\ninclude = ["other/"]', False),
            ('unignore = [".*"]', True),
        ],
    )
    def test_of_a_clone_in_an_indexed_folder(
        self, root: Path, options: str, taken: bool
    ) -> None:
        """Each pattern counts from the place where the walk reads it."""
        parts = root / "parts"
        inner = repository(parts / "other" / "lib", MODULE)
        config(root, options)
        assert self.walked(parts, inner) == (set(MODULE) if taken else set())
        assert bootstrap.OuterTrees()(parts, root, inner) is taken

    def test_a_pattern_counts_from_the_checkout_that_the_index_records(
        self, root: Path
    ) -> None:
        """A refresh can record another one while a session is open."""
        parts = root / "parts"
        config(root, 'git = false\nexclude = ["^/parts/lib/"]\n')
        takes = bootstrap.OuterTrees()
        assert takes(parts, root, parts / "lib") is False
        assert takes(parts, parts, parts / "lib") is True


class TestTheConfigOfTheRootIsReadOnce:
    @pytest.fixture()
    def read(self, monkeypatch) -> list[Path]:
        """Return each tree whose options the rule reads from the disk."""
        trees, real = [], bootstrap.OuterTrees._scan_of

        def counted(tree: Path, checkout: Path | None):
            trees.append(tree)
            return real(tree, checkout)

        monkeypatch.setattr(bootstrap.OuterTrees, "_scan_of", staticmethod(counted))
        return trees

    @staticmethod
    def ask_all(ish: Ish) -> None:
        ish.search("x")
        ish.no_index()
        ish.status()
        ish.chunks()
        ish.checks()

    def test_once_for_a_session_and_a_stamp(self, indexed: Path, read) -> None:
        with Ish(indexed / "specs") as ish:
            self.ask_all(ish)
            self.ask_all(ish)
            assert read == [indexed]
            assert set(ish.outer_configs()) == {indexed}
            config(indexed, 'git = false\nexclude = ["/deep/"]\n')
            self.ask_all(ish)
            self.ask_all(ish)
            assert read == [indexed, indexed]
            assert ish.owner == indexed

    def test_never_for_an_ordinary_folder(self, indexed: Path, read) -> None:
        with Ish(indexed / "docs") as ish:
            self.ask_all(ish)
            assert ish.outer_configs() == {}
        assert read == []


class TestAWorktreeInsideTheTree:
    """It is another checkout of the same repository, at a commit of its own."""

    def test_the_index_of_the_main_checkout_does_not_cover_it(
        self, root: Path, capsys
    ) -> None:
        """With ``git = false``, that index holds the files of the worktree too."""
        worktree = root / "trees" / "feature"
        git(root, "worktree", "add", "-q", "-b", "feature", str(worktree))
        assert index(root) == 6
        assert run(["guide", str(worktree)]) == 1
        assert no_index(worktree) in capsys.readouterr().err
        assert index(worktree) == 2
        assert trees() == {root, worktree}

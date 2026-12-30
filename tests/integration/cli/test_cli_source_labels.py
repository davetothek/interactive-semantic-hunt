"""Run ish beside a source that says what each of its files is about.

A package gives the source, and the source gives the labels. Each interface then
finds a page by its label, with no rule of the user. The example source is a
workshop manual.
"""

import json
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.cli import complete, run
from ish.interfaces.cli.main import main
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.integration.cli.test_cli_ask import FakeEmbedder
from tests.unit.packages import Packages, forget_packages

NEW, OLD = "manual://m.example.invalid/new", "manual://m.example.invalid/old"
LABELS = {
    NEW: {"brakes/Pads.md": ["brakes"], "engine/Belt.md": ["engine", "draft"]},
    # The page of one name in another source has the labels of that source.
    OLD: {"brakes/Pads.md": ["stopped"], "engine/Pump.md": ["engine"]},
}
MODULE = "ish_manual_source"


@pytest.fixture()
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a directory with one file, which holds no labeled page."""
    made = (tmp_path / "work").resolve()
    (made / "docs").mkdir(parents=True)
    (made / "docs" / "notes.md").write_text("# Notes\n\nHow to change the pads.\n")
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: FakeEmbedder())
    monkeypatch.chdir(made)
    return made


@pytest.fixture()
def settings(packages: Packages, tree: Path) -> Settings:
    """Index the two manuals beside *tree*, then forget the package."""
    packages.install_manual(LABELS)
    made = of_the_user(
        Settings(
            git=False,
            extensions=("ish-manual",),
            sources=(f"shop/new:shop={NEW}", f"shop/old={OLD}"),
            path_labels=("motor=shop/new/engine",),
        )
    )
    bootstrap.refresh_indexes(made, tree, create=True)
    forget_packages()
    del sys.modules[MODULE]
    return made


def found(session: Ish, *label: str, query: str = "change") -> set[str | None]:
    """Return the name of each file that a search with *label* gives."""
    hits = session.search(query, limit=50, label=label)
    return {session.files.name_of(chunk.path) for chunk, _score in hits}


class TestASearch:
    def test_a_label_of_the_source_finds_its_file_alone(
        self, settings: Settings, tree: Path
    ) -> None:
        with Ish(tree, settings=settings) as session:
            assert found(session, "brakes") == {"shop/new/brakes/Pads.md"}
            assert found(session, "stopped") == {"shop/old/brakes/Pads.md"}
            assert found(session, "engine") == {
                "shop/new/engine/Belt.md",
                "shop/old/engine/Pump.md",
            }
            assert found(session, query="label:draft change") == {
                "shop/new/engine/Belt.md"
            }

    def test_it_joins_the_labels_of_the_user(
        self, settings: Settings, tree: Path
    ) -> None:
        with Ish(tree, settings=settings) as session:
            belt = {"shop/new/engine/Belt.md"}
            assert found(session, "shop", "motor", "engine") == belt
            assert found(session, "shop", "stopped") == set()

    def test_a_search_with_no_label_asks_no_package(
        self, settings: Settings, tree: Path
    ) -> None:
        with Ish(tree, settings=settings) as session:
            assert len(found(session)) == 7
            assert session.search("type:doc under:shop change")
            assert session.chunks(lang=["markdown"])
        assert MODULE not in sys.modules

    def test_a_search_asks_each_source_once(
        self, settings: Settings, tree: Path
    ) -> None:
        with Ish(tree, settings=settings) as session:
            found(session, "engine")
            asked = sys.modules[MODULE].asked
            assert sorted(asked) == [NEW, OLD]
            found(session, "engine")
            assert sorted(asked) == [NEW, NEW, OLD, OLD]

    def test_an_open_session_sees_what_another_process_brought(
        self, settings: Settings, tree: Path, packages: Packages
    ) -> None:
        with Ish(tree, settings=settings) as session:
            assert found(session, "clutch") == set()
            assert "clutch" not in session.values("label:")
            packages.label_manual({NEW: {"engine/Pump.md": ["clutch"]}})
            assert found(session, "clutch") == {"shop/new/engine/Pump.md"}
            assert "clutch" in session.values("label:")
            assert session.complete("label:cl") == "label:clutch "
            assert "clutch" in [entry["name"] for entry in session.entries("labels")]

    def test_the_command_line_takes_the_label(
        self, settings: Settings, tree: Path, capsys
    ) -> None:
        assert main(["change", ".", "--label", "brakes", "--format", "plain"]) == 0
        (line,) = capsys.readouterr().out.splitlines()
        assert "shop/new/brakes/Pads.md" in line


class TestTheLists:
    COUNTS = {
        "brakes": 1,
        "draft": 1,
        "engine": 2,
        "motor": 2,
        "shop": 3,
        "stopped": 1,
    }

    def test_the_list_of_the_labels_counts_them(
        self, settings: Settings, tree: Path, capsys
    ) -> None:
        with Ish(tree, settings=settings) as session:
            entries = session.listing("labels")
        assert {entry["name"]: entry["chunks"] for entry in entries} == self.COUNTS
        assert run(["list", "labels", "."]) == 0
        assert "stopped" in capsys.readouterr().out

    @pytest.mark.parametrize("over_http", [False, True])
    def test_the_tools_of_a_server_know_them(
        self, settings: Settings, tree: Path, over_http: bool
    ) -> None:
        tools = IshTools(settings, tree, over_http=over_http)
        try:
            query = {"query": "change", "label": ["stopped"], "format": "plain"}
            (entry,) = tools.search(query).meta["entries"]
            listed = json.loads(tools.listing({"kind": "labels"}))["entries"]
            told = json.loads(tools.about({}))
            grown = json.loads(tools.complete_filter({"query": "x label:st"}))
            choices = json.loads(tools.complete_filter({"query": "label:"}))
        finally:
            tools.close()
        assert entry["path"] == "shop/old/brakes/Pads.md"
        assert {each["name"]: each["chunks"] for each in listed} == self.COUNTS
        assert told["here"]["labels"] == self.COUNTS
        assert grown["text"] == "x label:stopped "
        assert choices["candidates"] == sorted(self.COUNTS)


class TestAPageOutsideTheIndex:
    """An option keeps the page out, so its label finds nothing.

    A server over HTTP told each client the subject of such a page.
    """

    @pytest.fixture(
        params=[
            {"source_exclude": ("shop/new=engine/Belt.md",)},
            {"exclude": ("/engine/Belt",)},
        ],
        ids=["source_exclude", "exclude"],
    )
    def narrowed(
        self, request: pytest.FixtureRequest, packages: Packages, tree: Path
    ) -> Settings:
        """Index the new manual with no belt, and label a page that nobody lists."""
        packages.install_manual(
            {
                NEW: {
                    "brakes/Pads.md": ["brakes"],
                    "engine/Belt.md": ["brakes", "hidden"],
                    "engine/Gone.md": ["gone"],
                }
            }
        )
        made = of_the_user(
            Settings(
                git=False,
                extensions=("ish-manual",),
                sources=(f"shop/new:shop={NEW}",),
                **request.param,
            )
        )
        bootstrap.refresh_indexes(made, tree, create=True)
        return made

    @pytest.mark.parametrize("over_http", [False, True])
    def test_no_tool_names_its_label(
        self, narrowed: Settings, tree: Path, over_http: bool
    ) -> None:
        tools = IshTools(narrowed, tree, over_http=over_http)
        try:
            listed = json.loads(tools.listing({"kind": "labels"}))["entries"]
            told = json.loads(tools.about({}))
            choices = json.loads(tools.complete_filter({"query": "label:"}))
            grown = json.loads(tools.complete_filter({"query": "label:hi"}))
            reply = tools.search_code({"query": "label:hidden change"})
        finally:
            tools.close()
        counts = {"brakes": 1, "shop": 2}
        assert {each["name"]: each["chunks"] for each in listed} == counts
        assert told["here"]["labels"] == counts
        assert choices["candidates"] == ["brakes", "shop"]
        assert grown["text"] == "label:hi"
        assert reply.meta["nothing"]["text"] == "No label has the name hidden."

    def test_no_terminal_offers_its_label(
        self, narrowed: Settings, tree: Path, capsys
    ) -> None:
        with Ish(tree, settings=narrowed) as session:
            assert session.values("label:") == ["brakes", "shop"]
        assert complete.main(["--values", "label:", str(tree)]) == 0
        assert capsys.readouterr().out.split() == ["brakes", "shop"]


class TestTheNotice:
    @pytest.fixture()
    def tools(self, settings: Settings, tree: Path) -> Iterator[IshTools]:
        made = IshTools(settings, tree)
        yield made
        made.close()

    def test_a_label_of_the_source_is_no_unknown_one(self, tools: IshTools) -> None:
        """The page has a label, and the search leaves the page out for its type."""
        reply = tools.search_code({"query": "label:brakes type:code change"})
        assert reply.meta["nothing"]["text"] == (
            "No results for change with type:code label:brakes."
        )

    def test_a_label_of_nobody_is_named(self, tools: IshTools) -> None:
        reply = tools.search_code({"query": "label:clutch change"})
        assert reply.meta["nothing"]["text"] == "No label has the name clutch."


class TestACompletion:
    """``ish-complete`` starts for each key, so it imports what the key needs."""

    def test_a_label_of_the_source_is_offered(
        self, settings: Settings, tree: Path, capsys
    ) -> None:
        assert complete.main(["--values", "label:", str(tree)]) == 0
        # The user file holds no rule of path_labels.
        assert capsys.readouterr().out.split() == [
            "brakes",
            "draft",
            "engine",
            "shop",
            "stopped",
        ]
        assert complete.main(["label:st", str(tree)]) == 0
        assert capsys.readouterr().out == "label:stopped "

    @pytest.mark.parametrize("word", ["la", "type:d", "lang:mark", "under:/s", "text"])
    def test_another_word_imports_no_package(
        self, settings: Settings, tree: Path, word: str
    ) -> None:
        assert complete.main([word, str(tree)]) == 0
        with Ish(tree, settings=settings) as session:
            session.complete(word)
            session.candidates(word)
        assert MODULE not in sys.modules

    def test_a_tree_with_no_source_of_a_package_reads_no_package(
        self, settings: Settings, tree: Path, monkeypatch, capsys
    ) -> None:
        """A package of a parser is no reason to build a source of git."""
        git = "fw:board=https://git.example.invalid/fw.git"
        of_the_user(replace(settings, sources=(git,), path_labels=()))
        monkeypatch.setattr(bootstrap, "build_files", _refuse)
        assert complete.main(["label:b", str(tree)]) == 0
        assert capsys.readouterr().out == "label:board "


def _refuse(*_given: object, **_named: object) -> None:
    raise AssertionError("a completion needs no file source here")

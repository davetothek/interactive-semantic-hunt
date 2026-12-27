"""Run ish on a source that asks for a credit, and on one that asks for none.

Each interface shows the credit once for the texts of the source: the CLI,
the tools of MCP, and the commands and the tools that read a server. The
example source is a wiki.
"""

import json
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.cli import run
from ish.interfaces.cli.main import main
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.remote import RemoteTools
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_ask import (
    FakeEmbedder,
    FakeModel,
    StreamingModel,
    _model,
)
from tests.unit.interfaces.mcp.test_mcp_http import Running
from tests.unit.packages import SOURCE, Packages, forget_packages

CREDIT = "Example Wiki, CC BY 4.0, https://example.com/license"
LINE = f"Credit: {CREDIT}"
QUESTION = "what does the watchdog do"
FLAGS = ["--no-cache", "--no-git"]


def _tree(folder: Path) -> Path:
    docs = folder / "docs"
    docs.mkdir(parents=True)
    (docs / "boot.md").write_text("# Watchdog\n\nThe watchdog resets the board.\n")
    (docs / "kick.md").write_text("# Kick\n\nKick the watchdog in time.\n")
    return folder.resolve()


@pytest.fixture()
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a directory with two pages, which the options below name ``wiki``."""
    made = _tree(tmp_path / "pages")
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: FakeEmbedder())
    monkeypatch.chdir(made)
    return made


def _named(wiki: Path) -> list[str]:
    return ["--sources", f"wiki={wiki}"]


def _credited(wiki: Path) -> list[str]:
    return [*_named(wiki), "--source-credit", f"wiki={CREDIT}"]


class TestTheCommandLine:
    def _out(self, capsys, *words: str) -> str:
        assert main([*words, *FLAGS]) == 0
        return capsys.readouterr().out

    @pytest.mark.parametrize("words", [["watchdog"], []])
    def test_the_text_shape_ends_with_the_credit_once(
        self, wiki: Path, capsys, words: list[str]
    ) -> None:
        shape = [*words, ".", "--format", "text", *_named(wiki)]
        plain = self._out(capsys, *shape)
        assert "redit" not in plain
        assert self._out(capsys, *shape, "--source-credit", f"wiki={CREDIT}") == (
            f"{plain}{LINE}\n"
        )

    @pytest.mark.parametrize("shape", ["plain", "grep"])
    def test_a_line_of_a_result_shows_no_credit(
        self, wiki: Path, capsys, shape: str
    ) -> None:
        """A script reads each line of these shapes as a result."""
        search = ["watchdog", ".", "--format", shape]
        plain = self._out(capsys, *search, *_named(wiki))
        assert self._out(capsys, *search, *_credited(wiki)) == plain

    def test_an_answer_ends_its_sources_with_the_credit(
        self, wiki: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        plain = self._out(capsys, "--ask", QUESTION, *_named(wiki))
        shown = self._out(capsys, "--ask", QUESTION, *_credited(wiki))
        assert shown == f"{plain}\n{LINE}\n"

    @pytest.mark.parametrize("model", [FakeModel, StreamingModel])
    @pytest.mark.parametrize("sources", ["compact", "full"])
    def test_an_answer_on_a_terminal_shows_the_credit_once(
        self, wiki: Path, monkeypatch, capsys, model: type[FakeModel], sources: str
    ) -> None:
        """A terminal has its own list of the sources, for a streamed answer too."""
        _model(monkeypatch, model())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        words = ["ask", QUESTION, "--color", "never", "--source-list", sources]
        words += ["--no-check-claims", *FLAGS]
        assert run([*words, *_named(wiki)]) == 0
        assert "redit" not in capsys.readouterr().out
        assert run([*words, *_credited(wiki)]) == 0
        shown = capsys.readouterr().out
        assert shown.splitlines().count(LINE) == shown.count("Credit:") == 1

    def test_a_copy_of_an_answer_takes_the_credit_along(
        self, wiki: Path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.cli import actions

        copied: list[str] = []
        monkeypatch.setattr(
            actions, "copy_answer", lambda _s, text: copied.append(text)
        )
        _model(monkeypatch, FakeModel())
        assert run(["ask", QUESTION, "--copy", *FLAGS, *_credited(wiki)]) == 0
        assert copied[0].endswith(f"\n\n{LINE}")

    def test_a_listing_of_the_sources_ends_a_line_with_its_credit(
        self, wiki: Path, monkeypatch, capsys
    ) -> None:
        with Ish(wiki, settings=Settings(git=False)) as ish:
            ish.index()
        of_the_user(Settings(git=False, sources=(f"wiki={wiki}",)))
        words = ["list", "sources", "."]
        assert run(words) == 0
        plain = capsys.readouterr().out
        assert run([*words, "--source-credit", f"wiki={CREDIT}"]) == 0
        assert capsys.readouterr().out.split() == [*plain.split(), *LINE.split()]


def _tools(wiki: Path, *credit: str) -> IshTools:
    settings = replace(
        Settings(),
        git=False,
        no_cache=True,
        sources=(f"wiki={wiki}",),
        source_credit=credit,
        language_model="ollama",
        allowed_language_models=("ollama",),
    )
    return IshTools(settings, wiki)


class TestTheTools:
    @pytest.fixture()
    def tools(self, wiki: Path) -> Iterator[IshTools]:
        made = _tools(wiki, f"wiki={CREDIT}")
        yield made
        made.close()

    def test_the_text_shape_gives_a_line_and_a_field(self, tools: IshTools) -> None:
        reply = tools.search({"query": "watchdog", "format": "text"})
        assert reply.splitlines()[-1] == LINE
        assert reply.count(CREDIT) == 1
        assert {e["credit"] for e in reply.meta["entries"]} == {CREDIT}
        # The results are the text of each result alone.
        assert not any(LINE in result for result in reply.meta["results"])

    def test_a_shape_of_lines_gives_the_field_beside_its_summary(
        self, tools: IshTools
    ) -> None:
        reply = tools.search({"query": "watchdog", "format": "grep"})
        assert "redit" not in reply
        for entry in reply.meta["entries"]:
            assert entry["summary"]
            assert entry["credit"] == CREDIT

    def test_a_listing_of_chunks_gives_the_line_in_the_text_shape(
        self, tools: IshTools
    ) -> None:
        assert tools.list_chunks({"format": "text"}).splitlines()[-1] == LINE
        assert "redit" not in tools.list_chunks({"format": "plain"})

    def test_an_answer_and_a_chat_give_it_with_each_source(
        self, tools: IshTools, monkeypatch
    ) -> None:
        _model(monkeypatch, FakeModel())
        answer = json.loads(tools.ask({"question": QUESTION}))
        assert answer["citations"][0]["credit"] == CREDIT
        assert answer["markdown"].endswith(LINE)
        assert "redit" not in answer["answer"]
        reply = tools.chat({"question": QUESTION})
        assert json.loads(reply)["cited"][0]["credit"] == CREDIT
        assert {s["credit"] for s in reply.meta["sources"]} == {CREDIT}

    def test_the_model_reads_no_credit(self, tools: IshTools, monkeypatch) -> None:
        """A credit is no instruction and no source, so no prompt holds it."""
        read: list[str] = []

        class Reads(FakeModel):
            def answer(self, question, sources, on_block=None, conversation=""):
                read.extend([question, conversation])
                read.extend(f"{s.title} {s.text}" for s in sources)
                return super().answer(question, sources, on_block, conversation)

        _model(monkeypatch, Reads())
        tools.chat({"question": QUESTION})
        assert "watchdog" in " ".join(read)
        assert CREDIT not in " ".join(read)

    def test_the_listings_of_the_sources_give_it(self, wiki: Path) -> None:
        settings = of_the_user(
            Settings(
                git=False,
                sources=(f"wiki={wiki}",),
                source_credit=(f"wiki={CREDIT}",),
            )
        )
        made = IshTools(settings, wiki)
        made._session_for(wiki).index()
        try:
            (listed,) = json.loads(made.listing({"kind": "sources"}))["entries"]
            (told,) = json.loads(made.about({}))["here"]["sources"]
        finally:
            made.close()
        assert listed["credit"] == told["credit"] == CREDIT

    def test_a_source_with_no_credit_adds_nothing(
        self, wiki: Path, monkeypatch
    ) -> None:
        _model(monkeypatch, FakeModel())
        made = _tools(wiki)
        try:
            replies = [
                made.search({"query": "watchdog", "format": "text"}),
                made.chat({"question": QUESTION}),
                made.list_chunks({"format": "text"}),
                made.listing({"kind": "sources"}),
            ]
        finally:
            made.close()
        for reply in replies:
            told = f"{reply}{getattr(reply, 'meta', '')}"
            assert "Credit:" not in told
            assert "'credit'" not in told and '"credit"' not in told


@pytest.fixture(scope="module")
def running_server(tmp_path_factory) -> Iterator[Served]:
    """Serve the wiki over HTTP, in place of the server of the other tests."""
    tree = _tree(tmp_path_factory.mktemp("tree") / "pages")
    settings = replace(
        Settings(),
        no_cache=True,
        git=False,
        sources=(f"wiki={tree}",),
        source_credit=(f"wiki={CREDIT}",),
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bootstrap, "build_embedder", lambda s: FakeEmbedder())
        tools = server_module.IshTools(settings, tree, over_http=True)
        made = Running(tools.tools())
        tools.search({"query": "watchdog"})
    yield Served(made)
    made.close()
    tools.close()


class TestAServer:
    def test_a_search_and_an_answer_show_what_the_server_gave(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        assert run(["remote", "search", "watchdog", "--format", "text"]) == 0
        assert capsys.readouterr().out.splitlines()[-1] == LINE
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", QUESTION]) == 0
        assert capsys.readouterr().out.endswith(f"\n\n{LINE}\n")

    def test_the_tools_of_a_server_give_it(self, served: Served, monkeypatch) -> None:
        _model(monkeypatch, FakeModel())
        tools = RemoteTools(Settings(remote=served.url))
        entries = tools.search({"query": "watchdog", "format": "text"}).meta["entries"]
        assert {entry["credit"] for entry in entries} == {CREDIT}
        answer = json.loads(tools.ask({"question": QUESTION}))
        assert answer["citations"][0]["credit"] == CREDIT
        reply = tools.chat({"question": QUESTION})
        assert reply.meta["sources"][0]["credit"] == CREDIT

    def test_a_whole_file_brings_its_credit_with_no_search_before_it(
        self, served: Served
    ) -> None:
        tools = RemoteTools(Settings(remote=served.url))
        opened = json.loads(tools.open_source({"file": "docs/boot.md", "line": 1}))
        assert opened["credit"] == CREDIT
        # The lines of the copy are the lines of the file, so it holds no credit.
        assert "redit" not in Path(opened["file"]).read_text()


class TestACreditOfAPackage:
    """A package gives the credit of its texts, and a plain search never asks it."""

    @pytest.fixture()
    def settings(self, packages: Packages, wiki: Path) -> Settings:
        packages.install(
            "ish-wiki",
            {"ish.file_sources": {"wiki": "ish_wiki_source:WikiSource"}},
            {
                "ish_wiki_source": SOURCE.replace(
                    "class WikiSource:\n",
                    f'class WikiSource:\n    credit = "{CREDIT}"\n\n',
                )
            },
        )
        made = of_the_user(
            Settings(git=False, extensions=("ish-wiki",), sources=("hw=wiki://h/hw",))
        )
        bootstrap.refresh_indexes(made, wiki, create=True)
        forget_packages()
        del sys.modules["ish_wiki_source"]
        return made

    @pytest.mark.parametrize("shape", ["plain", "grep"])
    def test_a_search_for_lines_does_not_import_the_package(
        self, settings: Settings, wiki: Path, shape: str
    ) -> None:
        tools = IshTools(settings, wiki)
        reply = tools.search({"query": "watchdog", "format": shape})
        tools.close()
        paths = [entry["path"] for entry in reply.meta["entries"]]
        assert "hw/pages/Watchdog.py" in paths
        assert "ish_wiki_source" not in sys.modules

    def test_the_text_of_a_result_brings_the_credit(
        self, settings: Settings, wiki: Path, capsys
    ) -> None:
        words = ["watchdog", "hw", "--no-git", "--format", "text"]
        named = ["--extensions", "ish-wiki", "--sources", settings.sources[0]]
        assert main([*words, *named]) == 0
        assert capsys.readouterr().out.splitlines()[-1] == LINE

    def test_the_credit_of_the_user_wins(self, settings: Settings, wiki: Path) -> None:
        with Ish(wiki, settings=settings) as ish:
            (listed,) = ish.listing("sources")
            assert listed["credit"] == CREDIT
        mine = replace(settings, source_credit=("hw=The hardware team",))
        with Ish(wiki, settings=mine) as ish:
            (listed,) = ish.listing("sources")
            assert listed["credit"] == "The hardware team"

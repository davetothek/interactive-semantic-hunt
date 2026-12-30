"""Run ish on a source whose files hold the text of web pages.

A package gives the source and says that the page is the original. The user
gives the address of a page as a template with the number of the file name.
Each interface then opens the page, and its previews show the text that ish
read. The example source is a wiki.
"""

import importlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ish import bootstrap
from ish.interfaces.cli import run
from ish.interfaces.cli.main import main
from ish.interfaces.mcp.remote import RemoteTools
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import MCP_TOKEN_ENV_VAR, Settings
from tests.config_files import of_the_user
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_ask import FakeEmbedder, FakeModel, _model
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running
from tests.unit.packages import SOURCE, Packages, forget_packages

QUESTION = "what does the watchdog do"
NAME = "pages/Watchdog (12345).py"
TEXT = "def watchdog():\n    pass\n"
TEMPLATE = "https://wiki.example.com/pages/viewpage.action?pageId={number}"
PAGE = TEMPLATE.format(number=12345)
SOURCES = f"hw=wiki://wiki.example.com/DEMO=={TEMPLATE}"


def _install(packages: Packages, says: str) -> None:
    """Install a package whose source has the member *says*, or none for ""."""
    module = SOURCE.replace("pages/Watchdog.py", NAME)
    module = module.replace("class WikiSource:\n", f"class WikiSource:\n    {says}\n\n")
    packages.install(
        "ish-wiki",
        {"ish.file_sources": {"wiki": "ish_wiki_source:WikiSource"}},
        {"ish_wiki_source": module},
    )


def _settings(tree: Path) -> Settings:
    made = of_the_user(
        Settings(
            git=False,
            extensions=("ish-wiki",),
            sources=(SOURCES,),
            language_model="ollama",
            allowed_language_models=("ollama",),
        )
    )
    bootstrap.refresh_indexes(made, tree, create=True)
    return made


@pytest.fixture()
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a directory with one file, and make it the working directory."""
    made = (tmp_path / "tree").resolve()
    made.mkdir()
    (made / "other.py").write_text("def other():\n    pass\n")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: FakeEmbedder())
    monkeypatch.chdir(made)
    return made


@pytest.fixture()
def wiki(packages: Packages, tree: Path) -> Settings:
    _install(packages, "web_original = True")
    return _settings(tree)


@pytest.fixture()
def tools(wiki: Settings, tree: Path) -> Iterator[IshTools]:
    made = IshTools(wiki, tree)
    yield made
    made.close()


def _entry(reply) -> dict:
    """Return the entry of the page among the results of *reply*."""
    (found,) = [e for e in reply.meta["entries"] if e["path"].endswith(NAME)]
    return found


class TestTheTools:
    @pytest.mark.parametrize("shape", ["plain", "grep", "text"])
    def test_a_result_carries_the_page_in_every_shape(
        self, tools: IshTools, shape: str
    ) -> None:
        reply = tools.search({"query": "watchdog", "format": shape})
        assert _entry(reply)["page"] == _entry(reply)["url"] == PAGE
        others = [e for e in reply.meta["entries"] if e is not _entry(reply)]
        assert others
        assert not any("page" in entry for entry in others)

    def test_an_answer_and_a_chat_carry_it_with_each_source(
        self, tools: IshTools, monkeypatch
    ) -> None:
        _model(monkeypatch, FakeModel())
        answer = json.loads(tools.ask({"question": QUESTION, "path": "hw"}))
        assert answer["citations"][0]["page"] == PAGE
        assert f']({PAGE} "web page")' in answer["markdown"]
        reply = tools.chat({"question": QUESTION, "path": "hw"})
        turn = json.loads(reply)
        assert turn["cited"][0]["page"] == PAGE
        assert {s["page"] for s in reply.meta["sources"]} == {PAGE}
        why = tools.chat({"command": "/why", "chat": turn["chat"], "path": "hw"})
        assert json.loads(why)["reasons"][0]["page"] == PAGE
        pinned = tools.chat({"command": "/pin 1", "chat": turn["chat"], "path": "hw"})
        assert pinned.meta["pinned"][0]["page"] == PAGE


class TestTheAnswerOfTheCommandLine:
    def test_the_link_of_the_page_has_its_title(
        self, wiki: Settings, monkeypatch, capsys
    ) -> None:
        """The Neovim client gives a link with this title to the browser."""
        _model(monkeypatch, FakeModel())
        named = ["--extensions", "ish-wiki", "--sources", SOURCES]
        assert main(["--ask", QUESTION, "hw", "--no-git", *named]) == 0
        links = [li for li in capsys.readouterr().out.splitlines() if PAGE in li]
        assert links == [f'[^1]: [Watchdog (12345).py:1-2]({PAGE} "web page")']

    def test_a_terminal_links_the_source_to_the_page(
        self, wiki: Settings, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        named = ["--extensions", "ish-wiki", "--sources", SOURCES]
        words = ["ask", QUESTION, "hw", "--no-git", "--no-check-claims"]
        assert run([*words, "--source-list", "full", "--color", "always", *named]) == 0
        shown = capsys.readouterr().out
        assert f";{PAGE}\x1b\\" in shown
        assert "web page" not in shown


class TestThePicker:
    def test_a_picked_result_prints_the_address_of_its_page(
        self, wiki: Settings, tree: Path, monkeypatch, capsys
    ) -> None:
        """A pipe gets what opens the result. The path of the page is no file here."""
        with Ish(tree, settings=wiki) as ish:
            page, other = sorted(ish.chunks(), key=lambda c: "hw" not in str(c.path))
        app = MagicMock()
        app.return_value.run.side_effect = [(page, 0.99), (other, 0.99)]
        monkeypatch.setattr("ish.interfaces.tui.app.IshApp", app)
        named = ["--no-git", "--extensions", "ish-wiki", "--sources", SOURCES]
        assert main(["pick", str(tree), *named]) == 0
        assert capsys.readouterr().out == f"{PAGE}\n"
        assert main(["pick", str(tree), *named]) == 0
        assert capsys.readouterr().out == "other.py:1\n"


class TestAServer:
    @pytest.fixture()
    def served(
        self, wiki: Settings, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Iterator[Served]:
        tools = IshTools(wiki, tree, over_http=True)
        running = Running(tools.tools())
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
        yield Served(running)
        running.close()
        tools.close()

    def test_every_reply_of_the_server_carries_the_page(
        self, served: Served, monkeypatch
    ) -> None:
        _model(monkeypatch, FakeModel())
        here = RemoteTools(
            Settings(
                remote=served.url,
                language_model="ollama",
                allowed_language_models=("ollama",),
            )
        )
        reply = here.search({"query": "watchdog", "format": "grep"})
        assert _entry(reply)["page"] == PAGE
        answer = json.loads(here.ask({"question": QUESTION, "under": "hw"}))
        assert answer["citations"][0]["page"] == PAGE
        # An editor client previews the text, so the copy comes with the page.
        assert Path(answer["citations"][0]["copy"]).read_text().strip() == TEXT.strip()
        chat = here.chat({"question": QUESTION, "under": "hw"})
        assert chat.meta["sources"][0]["page"] == PAGE

    def test_an_open_gives_the_page_and_the_copy_with_no_search_before_it(
        self, served: Served
    ) -> None:
        here = RemoteTools(Settings(remote=served.url))
        opened = json.loads(here.open_source({"file": f"hw/{NAME}", "line": 1}))
        assert opened["page"] == PAGE
        assert Path(opened["file"]).read_text() == TEXT
        other = json.loads(here.open_source({"file": "other.py", "line": 1}))
        assert "page" not in other


class TestAPackageThatSaysNothing:
    """The user can give the address of a page, and the file is still the original."""

    @pytest.mark.parametrize("says", ["", "web_original = False"])
    def test_a_result_has_a_link_and_no_page(
        self, packages: Packages, tree: Path, says: str
    ) -> None:
        _install(packages, says)
        settings = _settings(tree)
        tools = IshTools(settings, tree)
        try:
            entry = _entry(tools.search({"query": "watchdog"}))
        finally:
            tools.close()
        assert entry["url"] == PAGE
        assert "page" not in entry
        with Ish(tree, settings=settings) as ish:
            (chunk,) = [c for c in ish.chunks() if c.path.name.startswith("Watch")]
            found = ish.opening(chunk)
        assert found.address == ""
        assert found.file is not None
        assert found.file.read_text() == TEXT


LINES = "https://wiki.example.com/{path}#L{start}"
PARTS = "\n\n".join(f"def watchdog_{n}():\n    return {n}\n" for n in range(3))


class TestAPageWithTheLinesOfAResult:
    """The address of a page can name the lines, so each result has its own."""

    @pytest.fixture()
    def server(
        self, packages: Packages, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Iterator[Settings]:
        """Serve a file of three functions, and return the settings of a client."""
        module = SOURCE.replace(
            "class WikiSource:\n", "class WikiSource:\n    web_original = True\n\n"
        ).replace('b"def watchdog():\\n    pass\\n"', repr(PARTS.encode()))
        packages.install(
            "ish-wiki",
            {"ish.file_sources": {"wiki": "ish_wiki_source:WikiSource"}},
            {"ish_wiki_source": module},
        )
        entry = f"hw=wiki://wiki.example.com/DEMO=={LINES}"
        settings = of_the_user(
            Settings(git=False, extensions=("ish-wiki",), sources=(entry,))
        )
        bootstrap.refresh_indexes(settings, tree, create=True)
        tools = IshTools(settings, tree, over_http=True)
        running = Running(tools.tools())
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
        yield Settings(remote=Served(running).url)
        running.close()
        tools.close()

    def test_a_result_of_a_server_opens_at_its_own_lines(
        self, server: Settings
    ) -> None:
        remote = RemoteIsh(server)
        found = [m.chunk for m in remote.find("watchdog", 5) if "hw" in str(m.chunk)]
        starts = sorted(chunk.start_line for chunk in found)
        assert starts == [1, 5, 9]
        for chunk in found:
            page = f"https://wiki.example.com/pages/Watchdog.py#L{chunk.start_line}"
            assert remote.link(chunk) == remote.page_of(chunk) == page
            assert remote.opening(chunk).address == page

    def test_an_open_by_line_names_the_page_of_that_line(
        self, server: Settings
    ) -> None:
        """With no search before it, ish knows the page of the file alone."""
        here = RemoteTools(server)
        asked = {"file": "hw/pages/Watchdog.py", "line": 5, "last": 6}
        page = "https://wiki.example.com/pages/Watchdog.py"
        assert json.loads(here.open_source(asked))["page"] == f"{page}#L1"
        here._remote.find("watchdog", 5)
        assert json.loads(here.open_source(asked))["page"] == f"{page}#L5"


class TestABrokenPackage:
    """A source whose package no longer loads takes no time of each result."""

    @pytest.mark.parametrize("shape", ["plain", "grep"])
    def test_the_searches_of_a_session_import_it_once(
        self, wiki: Settings, packages: Packages, tree: Path, shape: str
    ) -> None:
        log = tree.parent / "imports"
        (packages.directory / "ish_wiki_source.py").write_text(
            f"open({str(log)!r}, 'a').write('x')\nraise RuntimeError('broken')\n"
        )
        forget_packages()
        sys.modules.pop("ish_wiki_source", None)
        importlib.invalidate_caches()
        tools = IshTools(wiki, tree)
        try:
            replies = [
                tools.search({"query": "watchdog", "format": shape}) for _ in range(2)
            ]
        finally:
            tools.close()
        assert log.read_text() == "x"
        for reply in replies:
            assert _entry(reply)["url"] == PAGE
            assert "page" not in _entry(reply)

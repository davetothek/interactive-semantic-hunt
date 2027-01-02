"""Test the ish tools exposed over MCP."""

import json
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ish import bootstrap
from ish.application.about import MAX_DOC_CHARS
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.progress import READ
from ish.application.search import Search
from ish.domain.chunk import Chunk
from ish.interfaces.conversation import CHAT_COMMANDS
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.server import AGENT_INSTRUCTIONS, IshTools, main
from ish.interfaces.python import api
from ish.interfaces.python.api import NotRefreshed
from ish.settings import Settings
from tests.aged import age, daemon_of_the_test, join_uses
from tests.config_files import of_the_user


@pytest.fixture(autouse=True)
def unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer with no check of the claims and no challenge.

    The tests of this module pin how an answer searches, reads, and
    reports. The check and the challenge add turns of their own, and
    ``tests/unit/interfaces/python/test_checks.py`` covers them.
    """
    monkeypatch.setattr(api, "checks", lambda *args, **named: {})


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text(
        "def load_config():\n"
        "    return {}\n"
        "\n"
        "\n"
        "class Client:\n"
        "    def go(self):\n"
        "        pass\n"
    )
    return tmp_path


@pytest.fixture()
def tools(project: Path, tmp_path_factory):
    from dataclasses import replace

    settings = replace(
        Settings(),
        no_cache=True,
        cache_dir=str(tmp_path_factory.mktemp("idx")),
    )
    made = IshTools(settings, project)
    yield made
    made.close()


class StubEmbedder:
    """Score by shared word count, so ranking is predictable."""

    model_name = "stub"

    @classmethod
    def from_option(
        cls, model: str, context_tokens=None, pull=False, runtime=None
    ) -> "StubEmbedder":
        return cls()

    def embed_documents(self, texts):
        return [self._vector(t) for t in texts]

    def embed_query(self, text):
        return self._vector(text)

    @staticmethod
    def _vector(text: str):
        low = text.lower()
        return [
            float(low.count("config")),
            float(low.count("client")),
            float(len(low)) / 100.0,
        ]


def http_tools(tools: IshTools) -> list:
    """Return the tools that a server over HTTP of the same tree offers."""
    return IshTools(tools._settings, tools._root, over_http=True).tools()


@pytest.fixture()
def stub_backend(monkeypatch):
    """Replace the embedding backend so tests need no daemon."""
    import ish.bootstrap as bootstrap

    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)


class TestListChunks:
    """Verify the survey tool."""

    def test_lists_definitions(self, tools: IshTools, project: Path) -> None:
        out = tools.list_chunks({"path": str(project)})
        assert "load_config" in out
        assert "Client.go" in out

    def test_defaults_to_the_server_root(self, tools: IshTools) -> None:
        assert "load_config" in tools.list_chunks({})

    def test_reports_an_empty_tree(self, tools: IshTools, tmp_path: Path) -> None:
        empty = tmp_path / "nothing"
        empty.mkdir()
        assert "No source files" in tools.list_chunks({"path": str(empty)})

    def test_missing_path_is_reported(self, tools: IshTools) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            tools.list_chunks({"path": "/no/such/place"})


class TestSearch:
    """Verify the ranked search tool."""

    def test_requires_a_query(self, tools: IshTools) -> None:
        with pytest.raises(ValueError, match="query"):
            tools.search({})

    def test_blank_query_is_rejected(self, tools: IshTools) -> None:
        with pytest.raises(ValueError, match="query"):
            tools.search({"query": "   "})

    def test_ranks_results(self, tools: IshTools, stub_backend, project: Path) -> None:
        out = tools.search({"query": "config", "path": str(project)})
        assert "load_config" in out.splitlines()[0]

    def test_limit_is_honored(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        out = tools.search({"query": "config", "path": str(project), "limit": 1})
        assert len(out.splitlines()) == 1

    def test_reports_no_results(
        self, tools: IshTools, stub_backend, tmp_path: Path
    ) -> None:
        empty = tmp_path / "bare"
        empty.mkdir()
        assert "No results" in tools.search({"query": "x", "path": str(empty)})


class TestIndexStatus:
    """Verify the status tool."""

    def test_reports_counts_and_backend(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        tools._session_for(project.resolve()).index()

        out = tools.index_status({"path": str(project)})
        assert "chunks   : 3" in out
        assert "files    : 1 with chunks, 0 with none" in out
        assert "3 python" in out
        assert "ollama" in out

    def test_a_file_that_yielded_nothing_is_counted(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        (project / "notes.md").write_text("<!-- nothing to read -->\n")
        tools._session_for(project.resolve()).index()
        out = tools.index_status({"path": str(project)})
        assert "files    : 1 with chunks, 1 with none" in out

    def test_the_status_lists_the_grepable_paths(
        self, project: Path, stub_backend, tmp_path_factory
    ) -> None:
        settings = Settings(
            no_cache=True,
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            grepable=("/gen/=one table per item", "/fix/"),
        )
        made = IshTools(settings, project)
        try:
            out = made.index_status({"path": str(project)})
        finally:
            made.close()
        assert "  grepable : /gen/ holds one table per item\n" in out
        assert "  grepable : /fix/\n" in out

    def test_the_status_names_no_grepable_path_when_there_is_none(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        assert "grepable" not in tools.index_status({"path": str(project)})

    def test_the_status_reads_and_does_not_build(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        """A status call that indexed first held the caller for the whole run.

        The server refreshes each tree on a thread of its own, so a
        status call has nothing to build and nothing to wait for.
        """
        out = tools.index_status({"path": str(project)})

        assert "chunks   : 0" in out
        assert tools._session_for(project.resolve())._indexed is False


class TestReuse:
    """Verify that an index is opened once and kept warm."""

    def test_same_root_reuses_the_use_case(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        tools.search({"query": "config", "path": str(project)})
        tools.search({"query": "client", "path": str(project)})
        assert len(tools._by_root) == 1

    def test_separate_roots_get_separate_indexes(
        self, tools: IshTools, stub_backend, project: Path, tmp_path: Path
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()
        (other / "b.py").write_text("def other(): pass\n")

        tools.search({"query": "config", "path": str(project)})
        tools.search({"query": "other", "path": str(other)})
        assert len(tools._by_root) == 2

    def test_close_releases_everything(
        self, project: Path, stub_backend, tmp_path_factory
    ) -> None:
        from dataclasses import replace

        settings = replace(Settings(), no_cache=True)
        made = IshTools(settings, project)
        made.search({"query": "config"})
        assert made._by_root
        made.close()
        assert made._by_root == {}


class TestToolDefinitions:
    """Verify what the host is told about the tools."""

    def test_every_tool_is_offered(self, tools: IshTools) -> None:
        assert [t.name for t in tools.tools()] == [
            "search_code",
            "ask",
            "list_chunks",
            "list",
            "index_status",
            "refresh_index",
            "complete_filter",
            "index_exists",
            "chat",
            "chats",
            "words",
            "about",
        ]

    def test_search_requires_a_query(self, tools: IshTools) -> None:
        search = tools.tools()[0]
        assert search.schema["required"] == ["query"]

    def test_the_search_says_a_result_is_a_pointer(self, tools: IshTools) -> None:
        search = next(t for t in tools.tools() if t.name == "search_code")
        assert "pointer, not evidence" in search.description
        assert "text" in search.schema["properties"]["format"]["enum"]

    def test_a_type_filter_takes_a_type_the_tree_names(self, tools: IshTools) -> None:
        search = next(t for t in tools.tools() if t.name == "search_code")
        assert "enum" not in search.schema["properties"]["type"]["items"]

    def test_every_tool_describes_itself(self, tools: IshTools) -> None:
        for tool in tools.tools():
            assert len(tool.description) > 40, tool.name
            assert tool.schema["type"] == "object"


class TestListing:
    """The list tool names the sources, labels, and types, with their counts."""

    @pytest.fixture()
    def listed(self, project: Path, tmp_path_factory, stub_backend):
        settings = Settings(
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            git=False,
            sources=(f"app:fw={project}",),
            path_types=("entry=app/app.py",),
        )
        of_the_user(settings)
        made = IshTools(settings, project)
        made._session_for(project.resolve()).index()
        yield made
        made.close()

    def test_types_are_counted_from_the_stored_index(self, listed: IshTools) -> None:
        reply = json.loads(listed.listing({"kind": "types"}))
        assert reply["kind"] == "types"
        assert {"name": "entry", "chunks": 3} in reply["entries"]

    def test_a_source_names_where_it_is_on_stdio(
        self, listed: IshTools, project: Path
    ) -> None:
        [source] = json.loads(listed.listing({"kind": "sources"}))["entries"]
        assert source["where"] == str(project)
        assert source["labels"] == ["fw"]

    def test_a_source_names_no_place_over_http(self, listed: IshTools) -> None:
        served = IshTools(listed._settings, listed._root, over_http=True)
        handler = next(t for t in served.tools() if t.name == "list")
        try:
            [source] = json.loads(handler.handler({"kind": "sources"}))["entries"]
        finally:
            served.close()
        assert "where" not in source
        assert source["chunks"] == 3

    def test_a_filter_narrows_the_count(self, listed: IshTools) -> None:
        reply = json.loads(listed.listing({"kind": "labels", "type": ["doc"]}))
        assert reply["entries"] == []

    def test_no_filter_names_a_label_that_holds_nothing(self, listed: IshTools) -> None:
        reply = json.loads(listed.listing({"kind": "labels"}))
        assert {e["name"] for e in reply["entries"]} == {"fw"}

    def test_another_kind_is_refused(self, listed: IshTools) -> None:
        with pytest.raises(ValueError, match="Cannot list"):
            listed.listing({"kind": "files"})

    def test_the_kind_is_required(self, listed: IshTools) -> None:
        tool = next(t for t in listed.tools() if t.name == "list")
        assert tool.schema["required"] == ["kind"]
        assert tool.schema["properties"]["kind"]["enum"] == [
            "sources",
            "labels",
            "types",
        ]


class TestCompleteFilter:
    """Verify a filter word is finished without a process start.

    `ish-complete` costs about 107 ms a Tab, nearly all of it
    interpreter start. The server already holds the registries, so it
    answers the same question from memory.
    """

    def _ask(self, tools: IshTools, query: str, **more) -> dict:
        import json

        return json.loads(tools.complete_filter({"query": query, **more}))

    def test_a_key_is_finished(self, tools: IshTools) -> None:
        assert self._ask(tools, "state machine ty")["text"] == "state machine type:"

    def test_a_value_is_finished_and_spaced(self, tools: IshTools) -> None:
        assert self._ask(tools, "type:d")["text"] == "type:doc "

    def test_a_language_is_finished(self, tools: IshTools) -> None:
        assert self._ask(tools, "lang:j")["text"] == "lang:json "

    def test_an_alias_grows_beside_its_language(self, tools: IshTools) -> None:
        """`python` and `python3` share an opening, so the word grows to it."""
        answer = self._ask(tools, "lang:pyt")
        assert answer["text"] == "lang:python"
        assert answer["candidates"] == ["python", "python3"]

    def test_a_word_that_fits_nothing_is_left_alone(self, tools: IshTools) -> None:
        answer = self._ask(tools, "exposure")
        assert answer == {"text": "exposure", "candidates": []}

    def test_the_choices_are_named_when_several_fit(self, tools: IshTools) -> None:
        answer = self._ask(tools, "type:c")
        assert answer["text"] == "type:co"
        assert answer["candidates"] == ["code", "config"]

    def test_a_subtree_is_offered_under_the_path_asked(
        self, tools: IshTools, project: Path
    ) -> None:
        (project / "src").mkdir()
        (project / "docs").mkdir()
        answer = self._ask(tools, "under:/", path=str(project))
        assert answer["candidates"] == ["/docs/", "/src/"]

    def test_the_server_root_is_the_default(
        self, tools: IshTools, project: Path
    ) -> None:
        (project / "only").mkdir()
        assert self._ask(tools, "under:/")["text"] == "under:/only/ "

    def test_the_query_is_offered_and_required(self, tools: IshTools) -> None:
        tool = next(t for t in tools.tools() if t.name == "complete_filter")
        assert tool.schema["required"] == ["query"]
        assert set(tool.schema["properties"]) == {"query", "path"}


class TestEntryPoint:
    """Verify the process wrapper."""

    @pytest.mark.parametrize("flag", ["-V", "--version"])
    def test_the_version_ends_the_program_before_it_opens_a_tree(
        self, monkeypatch, tmp_path: Path, capsys, flag: str
    ) -> None:
        (tmp_path / "ish.toml").write_text("= x")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("ish.interfaces.installed.version", lambda: "9.9.9")
        with pytest.raises(SystemExit) as stopped:
            main([flag])
        assert stopped.value.code == 0
        assert capsys.readouterr().out == "ish-mcp 9.9.9\n"

    def test_a_config_that_does_not_read_is_one_line(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        (tmp_path / "ish.toml").write_text("= x")
        monkeypatch.chdir(tmp_path)
        assert main([]) == 1
        said = capsys.readouterr()
        assert said.out == ""
        assert "ish.toml" in said.err and "Traceback" not in said.err

    def test_empty_stdin_exits_cleanly(self, monkeypatch, tmp_path: Path) -> None:
        import io
        import sys

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        monkeypatch.setattr(sys, "stdout", io.StringIO())
        assert main([]) == 0

    def test_the_handshake_gives_the_agent_instructions(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """An agent learns to read a chunk before it states what it says."""
        import io
        import json
        import sys

        monkeypatch.chdir(tmp_path)
        out = io.StringIO()
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hello) + "\n"))
        monkeypatch.setattr(sys, "stdout", out)
        main([])

        reply = json.loads(out.getvalue().splitlines()[0])
        assert reply["result"]["instructions"] == AGENT_INSTRUCTIONS

    def test_the_handshake_gives_the_keymap(self, monkeypatch, tmp_path: Path) -> None:
        """The VS Code extension takes it while its setting is ``auto``."""
        import io
        import json
        import sys

        (tmp_path / ".ish").mkdir()
        (tmp_path / ".ish" / "config.toml").write_text('keymap = "vim"\n')
        monkeypatch.chdir(tmp_path)
        out = io.StringIO()
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hello) + "\n"))
        monkeypatch.setattr(sys, "stdout", out)
        main([])

        reply = json.loads(out.getvalue().splitlines()[0])
        assert reply["result"]["_meta"] == {"keymap": "vim"}

    def test_the_handshake_names_the_grepable_paths(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """An agent learns which files a search never returns, and greps them."""
        import io
        import json
        import sys

        (tmp_path / ".ish").mkdir()
        (tmp_path / ".ish" / "config.toml").write_text(
            "[[grepable]]\npath = '/gen/'\nholds = 'one table per item'\n"
        )
        monkeypatch.chdir(tmp_path)
        out = io.StringIO()
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hello) + "\n"))
        monkeypatch.setattr(sys, "stdout", out)
        main([])

        said = json.loads(out.getvalue().splitlines()[0])["result"]["instructions"]
        assert said.startswith(AGENT_INSTRUCTIONS)
        assert said.endswith("- `/gen/` holds one table per item")
        assert "grep" in said.removeprefix(AGENT_INSTRUCTIONS).lower()

    def test_protocol_goes_to_stdout_only(self, monkeypatch, tmp_path: Path) -> None:
        """Log output on stdout would corrupt the transport."""
        import io
        import json
        import sys

        monkeypatch.chdir(tmp_path)
        out = io.StringIO()
        monkeypatch.setattr(
            sys,
            "stdin",
            io.StringIO(
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"
            ),
        )
        monkeypatch.setattr(sys, "stdout", out)
        main([])

        for line in out.getvalue().splitlines():
            json.loads(line)  # every line must be a protocol message


class TestVersionReporting:
    """Verify the version handed to the host."""

    def test_reports_the_installed_version(self) -> None:
        from ish.interfaces.mcp.server import installed_version

        assert installed_version() != ""

    def test_falls_back_when_not_installed(self, monkeypatch) -> None:
        import importlib.metadata

        from ish.interfaces.mcp.server import installed_version

        def missing(name):
            raise importlib.metadata.PackageNotFoundError(name)

        monkeypatch.setattr(importlib.metadata, "version", missing)
        assert installed_version() == "unknown"


class TestInterrupt:
    """Verify a clean stop when the host goes away."""

    def test_keyboard_interrupt_exits_zero(self, monkeypatch, tmp_path: Path) -> None:
        import io
        import sys

        from ish.interfaces.mcp import server as module

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        monkeypatch.setattr(sys, "stdout", io.StringIO())

        def interrupted(self, transport):
            raise KeyboardInterrupt

        monkeypatch.setattr(module.Server, "serve_on", interrupted)
        assert module.main([]) == 0


class TestListingRespectsTheResultFilter:
    """Verify the listing tool narrows the same way a search does."""

    def test_language_filter_applies(self, project: Path, tmp_path_factory) -> None:
        from dataclasses import replace

        (project / "guide.md").write_text("# Guide\n\nText.\n")

        settings = replace(
            Settings(),
            no_cache=True,
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            lang=("markdown",),
        )
        tools = IshTools(settings, project)
        try:
            out = tools.list_chunks({"path": str(project)})
        finally:
            tools.close()

        assert "Guide" in out
        assert "load_config" not in out


class TestOnlyQueryScopeIsOverridable:
    """Verify no tool accepts an option that decides what is indexed.

    A call that could set an index-scope option would make the next
    refresh prune whatever that call excluded. Searching one language
    over MCP would delete every other language from the index.
    """

    def _properties(self, tools: IshTools) -> set[str]:
        names: set[str] = set()
        for tool in tools.tools():
            names.update(tool.schema.get("properties", {}))
        return names

    def test_no_index_scope_option_is_exposed(self, tools: IshTools) -> None:
        from ish.settings import option_names, query_scope_names

        index_scope = set(option_names()) - set(query_scope_names())
        offered = self._properties(tools)

        leaked = offered & index_scope
        assert not leaked, f"MCP must not accept index-scope options: {leaked}"

    def test_every_exposed_option_is_a_setting_or_an_input(
        self, tools: IshTools
    ) -> None:
        from ish.settings import query_scope_names

        allowed = set(query_scope_names()) | {
            "query",
            "question",
            "brief",
            "path",
            "kind",
            # The chat tool: the id of a chat, the full answer of its last
            # turn, and a command of a chat.
            "chat",
            "more",
            "command",
            # The chats tool: pin, unpin, or delete a kept chat. The words
            # tool: find, add, remove, or suggest.
            "action",
            # The words tool: the words that mean the same.
            "words",
        }
        assert self._properties(tools) <= allowed

    def test_search_offers_the_narrowing_options(self, tools: IshTools) -> None:
        search = next(t for t in tools.tools() if t.name == "search_code")
        properties = search.schema["properties"]
        assert "lang" in properties
        assert "under" in properties
        assert "limit" in properties


class TestPerCallNarrowing:
    """Verify a single call can narrow without touching the index."""

    def test_lang_narrows_one_call(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        (project / "guide.md").write_text("# Guide\n\nSome configuration text.\n")

        everything = tools.search({"query": "config", "path": str(project)})
        markdown = tools.search(
            {"query": "config", "path": str(project), "lang": ["markdown"]}
        )

        assert "load_config" in everything
        assert "load_config" not in markdown
        assert "Guide" in markdown

    def test_under_narrows_one_call(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        nested = project / "inner"
        nested.mkdir()
        (nested / "deep.py").write_text("def deep_config(): return 1\n")

        narrowed = tools.search(
            {"query": "config", "path": str(project), "under": "/inner/"}
        )
        assert "deep_config" in narrowed
        assert "load_config" not in narrowed

    def test_narrowing_leaves_the_index_whole(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        """The hazard this rule exists to prevent."""
        (project / "guide.md").write_text("# Guide\n\nText.\n")

        tools.search({"query": "config", "path": str(project), "lang": ["markdown"]})
        after = tools.index_status({"path": str(project)})

        assert "python" in after
        assert "markdown" in after

    def test_a_call_without_narrowing_uses_the_configured_value(
        self, project: Path, stub_backend, tmp_path_factory
    ) -> None:
        from dataclasses import replace

        settings = replace(
            Settings(),
            no_cache=True,
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            lang=("markdown",),
        )
        made = IshTools(settings, project)
        try:
            out = made.search({"query": "config", "path": str(project)})
        finally:
            made.close()
        assert "No results" in out or "load_config" not in out


class TestOutputShape:
    """Verify a caller can ask for the shape it can parse."""

    def test_grep_shape_on_request(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        out = tools.search({"query": "config", "path": str(project), "format": "grep"})
        for line in out.splitlines():
            parts = line.split(":")
            assert parts[1].isdigit(), line
            assert parts[2] == "1", line

    def test_text_shape_shows_what_each_chunk_says(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        out = tools.search({"query": "config", "path": str(project), "format": "text"})
        assert "    def load_config():" in out.splitlines()

    def test_plain_shape_by_default(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        out = tools.search({"query": "config", "path": str(project)})
        assert out.startswith("[")

    def test_listing_honours_the_shape(self, tools: IshTools, project: Path) -> None:
        out = tools.list_chunks({"path": str(project), "format": "grep"})
        assert all(line.split(":")[2] == "1" for line in out.splitlines())

    def test_paths_are_written_from_the_path_asked_about(
        self,
        tools: IshTools,
        stub_backend,
        project: Path,
        monkeypatch,
        tmp_path_factory,
    ) -> None:
        """A shared server answers callers in other directories.

        Its own working directory means nothing to them, and an editor
        resolves a result against the directory it asked about.
        """
        monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))
        out = tools.search({"query": "config", "path": str(project), "format": "grep"})
        assert out.splitlines()[0].startswith("app.py:")
        listed = tools.list_chunks({"path": str(project)})
        assert all(line.startswith("app.py:") for line in listed.splitlines())

    def test_the_shape_is_offered_by_the_tools(self, tools: IshTools) -> None:
        search = next(t for t in tools.tools() if t.name == "search_code")
        assert "format" in search.schema["properties"]


class TestQueryOfOnlyFilters:
    """Verify a query that narrows but asks nothing is reported."""

    def test_filters_alone_are_an_error(self, tools: IshTools, project: Path) -> None:
        with pytest.raises(ValueError, match="only filters"):
            tools.search({"query": "lang:python type:code", "path": str(project)})

    def test_a_query_beside_a_filter_is_fine(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        assert tools.search({"query": "lang:python config", "path": str(project)})


class TestRefreshIsNotPerCall:
    """Verify a question never waits for a walk of the tree.

    An editor asks on every character. Re-checking each time walks the
    tree, and for a parent read from the indexes below it builds every
    chunk only to count them.
    """

    def _counted(self, tools: IshTools, project: Path) -> list[int]:
        counted: list[int] = []
        session = tools._session_for(project.resolve())
        original = session.refresh

        def watched(on_progress=None):
            counted.append(1)
            return original(on_progress)

        session.refresh = watched
        return counted

    def test_a_burst_of_queries_re_checks_once(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        counted = self._counted(tools, project)
        for _ in range(5):
            tools.search({"query": "config", "path": str(project)})
        assert counted == [1]

    def test_the_query_path_never_walks_the_tree_again(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        """Freshness is a thread's job, so a question never waits for it."""
        counted = self._counted(tools, project)
        for _ in range(20):
            tools.search({"query": "config", "path": str(project)})
        tools.close()
        assert counted == [1]

    def test_the_first_query_always_re_checks(
        self, tools: IshTools, stub_backend, project: Path
    ) -> None:
        counted = self._counted(tools, project)
        tools.search({"query": "config", "path": str(project)})
        assert counted == [1]


class TestAnEditBecomesSearchable:
    """Verify a file changed while the server runs comes into view.

    The server outlives the files it describes, and an editor asks about
    code it is in the middle of changing.
    """

    @pytest.fixture()
    def quick(self, project: Path, stub_backend) -> IshTools:
        """A server that refreshes only when asked, over a tree with an index."""
        made = IshTools(Settings(git=False, refresh_seconds=0), project)
        made._session_for(project.resolve()).index()
        return made

    def test_a_new_file_is_found_after_asking(
        self, quick: IshTools, project: Path
    ) -> None:
        """This is the shape an editor uses: ask when the picker opens."""
        quick.search({"query": "gadget", "path": str(project)})
        (project / "late.py").write_text("def gadget_maker():\n    return 1\n")
        quick.refresh({"path": str(project)})
        daemon = daemon_of_the_test()
        assert daemon.asked[-1] == [project.resolve()]
        # The daemon of a test does the round of such a call only when somebody waits.
        daemon.index(daemon.asked[-1])
        try:
            assert "gadget_maker" in quick.search(
                {"query": "gadget", "path": str(project)}
            )
        finally:
            quick.close()

    def test_asking_returns_before_the_work_is_done(
        self, quick: IshTools, project: Path
    ) -> None:
        """Searching must keep working while the index is rebuilt."""
        quick.search({"query": "config", "path": str(project)})
        said = quick.refresh({"path": str(project)})
        try:
            assert "background" in said
            assert quick.search({"query": "config", "path": str(project)})
        finally:
            quick.close()

    def test_the_status_says_what_is_running(
        self, quick: IshTools, project: Path
    ) -> None:
        quick.search({"query": "config", "path": str(project)})
        tree = project.resolve()
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says[tree] = TreeState(tree, Phase.REFRESHING, READ, 3, 9)
        try:
            shown = quick.index_status({"path": str(project)})
            assert "  refreshing: Reading 3 of 9 files\n" in shown
        finally:
            quick.close()

    def test_the_status_says_no_when_nothing_runs(
        self, quick: IshTools, project: Path
    ) -> None:
        try:
            assert "refreshing: no" in quick.index_status({"path": str(project)})
        finally:
            quick.close()

    def test_the_tree_is_named_beside_what_it_is_doing(
        self, project: Path, stub_backend
    ) -> None:
        """A count alone does not say which tree is being read."""
        trees = _two_trees(project)
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says[trees[1]] = TreeState(trees[1], Phase.REFRESHING, READ, 3, 9)
        quick = IshTools(Settings(git=False), project)
        try:
            shown = quick.index_status({})
        finally:
            quick.close()
        assert "  refreshing: Refreshing 2 of 2: b, Reading 3 of 9 files\n" in shown

    def test_many_searches_start_one_thread_at_most(
        self, quick: IshTools, project: Path
    ) -> None:
        before = threading.active_count()
        for _ in range(4):
            quick.search({"query": "config", "path": str(project)})
        try:
            assert threading.active_count() <= before + 1
        finally:
            quick.close()

    def test_a_failing_refresh_shows_why_and_stops_no_search(
        self, quick: IshTools, project: Path
    ) -> None:
        tree = project.resolve()
        daemon = daemon_of_the_test()
        daemon.runs()
        broken = Problem(ProblemKind.EMBEDDER, {"said": "The model\nis gone."})
        daemon.says[tree] = TreeState(tree, problem=broken)
        try:
            shown = quick.index_status({"path": str(project)})
            assert "  problem  : The model is gone.\n  embedder : " in shown
            assert "load_config" in quick.search({"query": "config"})
        finally:
            quick.close()

    def test_many_threads_open_one_session(
        self, quick: IshTools, project: Path
    ) -> None:
        seen = []

        def open_one() -> None:
            seen.append(quick._session_for(project.resolve()))

        threads = [threading.Thread(target=open_one) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        quick.close()
        assert len({id(session) for session in seen}) == 1


def _two_trees(parent: Path) -> list[Path]:
    """Return two indexed trees below *parent*."""
    trees = [parent.resolve() / name for name in ("a", "b")]
    for tree in trees:
        tree.mkdir()
        (tree / "one.py").write_text("def config():\n    return 1\n")
        with api.Ish(tree, settings=Settings(git=False)) as ish:
            ish.index()
    daemon_of_the_test().asked.clear()
    return trees


class TestBesideTheDaemon:
    """Verify the server leaves each refresh to the daemon.

    A thread here would walk and embed the same files beside it, and
    the embedding of one would hold the queries of the other.
    """

    @pytest.fixture()
    def tools(self, project: Path, stub_backend):
        """Return the tools over a stored index, the only one a daemon keeps."""
        settings = Settings(git=False)
        self._build(settings, project)
        made = IshTools(settings, project)
        yield made
        made.close()

    @staticmethod
    def _build(settings: Settings, project: Path) -> None:
        """Write the index of *project*, as a refresh of the daemon does."""
        bootstrap.refresh_indexes(settings, project.resolve(), create=True)

    @pytest.fixture()
    def rounds(self, tools: IshTools, monkeypatch) -> list[int]:
        """Record each refresh that this process does."""
        seen: list[int] = []
        for name in ("refresh_index", "refresh_indexes"):
            monkeypatch.setattr(bootstrap, name, lambda *a, **k: seen.append(1))
        return seen

    def test_no_call_refreshes_here(
        self, tools: IshTools, project: Path, rounds
    ) -> None:
        tools.search({"query": "config", "path": str(project)})
        tools.index_status({"path": str(project)})
        tools.refresh({"path": str(project)})
        assert rounds == []

    def test_a_refresh_request_is_passed_on(
        self, tools: IshTools, project: Path
    ) -> None:
        said = tools.refresh({"path": str(project)})
        tree = project.resolve()
        assert said == f"Asked the ish daemon to refresh {tree} in the background."
        assert daemon_of_the_test().asked == [[tree]]

    def test_a_refresh_with_no_daemon_says_why_and_refreshes_nothing(
        self, tools: IshTools, project: Path, rounds
    ) -> None:
        daemon_of_the_test().absent = NoDaemon(Absence.NEVER)
        with pytest.raises(NotRefreshed, match="the option daemon") as raised:
            tools.refresh({"path": str(project)})
        assert str(project.resolve()) in str(raised.value)
        assert rounds == []

    def test_a_daemon_that_nobody_can_ask_is_a_problem_of_the_status(
        self, tools: IshTools
    ) -> None:
        daemon_of_the_test().absent = NoDaemon(Absence.UNREACHABLE, {"pid": "42"})
        shown = tools.index_status({})
        assert "  problem  : An ish daemon runs (process 42)" in shown
        assert "  refreshing: no\n" in shown

    def test_the_problem_of_each_tree_names_it(
        self, project: Path, stub_backend
    ) -> None:
        trees = _two_trees(project)
        daemon = daemon_of_the_test()
        daemon.runs()
        broken = Problem(ProblemKind.EMBEDDER, {"said": "No model answers."})
        daemon.says[trees[0]] = TreeState(trees[0], problem=broken)
        parent = IshTools(Settings(git=False), project)
        try:
            shown = parent.index_status({})
        finally:
            parent.close()
        assert f"  problem  : {trees[0]}: No model answers.\n" in shown
        assert shown.count("  problem  :") == 1

    def test_a_refresh_of_a_parent_names_each_tree_below(
        self, project: Path, stub_backend
    ) -> None:
        first, second = _two_trees(project)
        parent = IshTools(Settings(git=False), project)
        try:
            said = parent.refresh({})
        finally:
            parent.close()
        assert said == (
            f"Asked the ish daemon to refresh {first}, {second} in the background."
        )
        assert daemon_of_the_test().asked == [[first, second]]

    def test_the_breakdown_is_counted_once_while_nothing_changes(
        self, tools: IshTools, project: Path, monkeypatch
    ) -> None:
        """Counting by language builds every chunk, and a picker asks while it waits."""
        counted: list[int] = []
        original = api.Ish.status
        monkeypatch.setattr(
            api.Ish, "status", lambda self: counted.append(1) or original(self)
        )
        for _ in range(3):
            tools.index_status({"path": str(project)})
        assert counted == [1]

    def test_the_breakdown_is_counted_again_when_something_changed(
        self, tools: IshTools, project: Path, monkeypatch
    ) -> None:
        counted: list[int] = []
        original = api.Ish.status
        monkeypatch.setattr(
            api.Ish, "status", lambda self: counted.append(1) or original(self)
        )
        tools.index_status({"path": str(project)})
        # The index grew, as it does when the daemon writes to it.
        (project / "late.py").write_text("def late():\n    pass\n")
        self._build(tools._settings, project)
        tools.index_status({"path": str(project)})
        # A write can leave the count of chunks as it is.
        (project / "late.py").unlink()
        (project / "late.md").write_text("# Late\n\nText.\n")
        self._build(tools._settings, project)
        assert "1 markdown" in tools.index_status({"path": str(project)})
        # The daemon ended another check, which found no change.
        self._build(tools._settings, project)
        age(project.resolve())
        assert "checked  : 3 h ago" in tools.index_status({"path": str(project)})
        assert counted == [1, 1, 1]


class TestAsk:
    """The ask tool answers as JSON, with a location and a link per citation."""

    class Model:
        model_name = "fake-model"

        def __init__(self, covered: bool = True) -> None:
            self.covered = covered
            self.sources: list = []
            self.text = "It loads the config"

        def answer(self, question, sources, conversation=""):
            from ish.application.ports.language_model import Passage, Reply

            self.sources = list(sources)
            return Reply(
                passages=(Passage(self.text, ("1",)), Passage(".")),
                covered=self.covered,
                input_tokens=50,
                output_tokens=6,
            )

        def step(
            self, question, sources, *_given, on_block=None, conversation="", **_rest
        ):
            # A model that asks for no further search answers at once.
            named = {"conversation": conversation}
            if on_block is not None:
                named["on_block"] = on_block
            return self.answer(question, sources, **named)

    @pytest.fixture()
    def model(self, monkeypatch) -> "TestAsk.Model":
        made = self.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: made)
        return made

    def test_the_answer_carries_numbered_citations_with_links(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        reply = json.loads(tools.ask({"question": "config", "path": str(project)}))
        assert reply["covered"] is True
        assert reply["answer"] == "It loads the config[1]."
        assert (reply["model"], reply["input_tokens"], reply["output_tokens"]) == (
            "fake-model",
            50,
            6,
        )
        (citation,) = reply["citations"]
        assert citation["n"] == 1
        assert citation["path"] == "app.py"
        assert citation["location"]["kind"] == "lines"
        assert citation["url"].startswith("file://")
        assert citation["url"].endswith(
            f"/app.py#L{citation['location']['start']}-{citation['location']['end']}"
        )
        assert "sources" not in reply
        assert (reply["rerank_input_tokens"], reply["rerank_output_tokens"]) == (0, 0)
        assert (reply["turns"], reply["searches"]) == (1, [])
        assert reply["rerank_model"] == ""
        assert reply["terms"] == []
        assert "writing" in reply["timings"]
        assert reply["seconds"] >= reply["timings"]["writing"]
        assert reply["layout"] == [
            {"kind": "prose", "heading": "", "text": "It loads the config[1]."}
        ]
        assert citation["type"] == "code"

    def test_not_covered_returns_the_closest_sources(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        model.covered = False
        reply = json.loads(tools.ask({"question": "config", "path": str(project)}))
        assert reply["covered"] is False
        assert "citations" not in reply
        assert reply["sources"]
        assert all("n" not in s and s["url"] for s in reply["sources"])

    def test_the_reply_carries_the_markdown_a_terminal_prints(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        reply = json.loads(tools.ask({"question": "config", "path": str(project)}))
        markdown = reply["markdown"]
        assert markdown.startswith("# config\n")
        assert "It loads the config" in markdown
        assert "## Sources" in markdown
        assert reply["citations"][0]["url"] in markdown

    def test_each_field_keeps_a_fenced_block_whole(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        """The marks of a part that ended in code stood on its closing fence."""
        import json

        code = "```toml\nkey  = [2]\n\nother = 1\n```"
        model.text = f"It loads the config:\n\n{code}"
        reply = json.loads(tools.ask({"question": "config", "path": str(project)}))
        assert reply["answer"].endswith(f"{code}\n[1].")
        assert reply["layout"][0]["text"] == reply["answer"]
        assert f"{code}\n[^1].\n" in reply["markdown"]

    @pytest.mark.parametrize("covered", [True, False])
    def test_a_question_about_the_whole_tree_gets_its_parts(
        self, tools: IshTools, project: Path, stub_backend, model, covered: bool
    ) -> None:
        """Each text of the reply holds the table, also when a model adds nothing."""
        import json

        model.covered = covered
        (project / "docs").mkdir(exist_ok=True)
        (project / "docs" / "README.md").write_text("# Docs\n\nThe manual.\n")
        call = {"question": "What does this tree do?", "path": str(project)}
        reply = json.loads(tools.ask(call))
        row = "| `docs/`"
        assert reply["covered"] is True
        assert "sources" not in reply
        for text in (reply["answer"], reply["markdown"]):
            assert row in text
            assert ("It loads the config" in text) is covered
        table = reply["layout"][0]
        assert (table["kind"], table["own"]) == ("table", True)
        # A model with no short answer leaves no empty block and no empty heading.
        kinds = [block["kind"] for block in reply["layout"]]
        assert kinds == (["table", "prose"] if covered else ["table"])
        assert "Short answer" not in reply["markdown"]
        assert {"cells": ["`docs/`", "1"], "cites": ""} in table["rows"]
        assert row in json.loads(tools.ask({**call, "brief": True}))["answer"]
        for brief in (True, False):
            told = json.loads(tools.chat({**call, "brief": brief}))
            assert row in told["text"]
            assert len(told["cited"]) == covered

    def test_an_uncovered_reply_carries_markdown_with_the_closest_sources(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        model.covered = False
        reply = json.loads(tools.ask({"question": "config", "path": str(project)}))
        assert reply["markdown"].startswith("# config\n")
        assert reply["sources"][0]["url"] in reply["markdown"]

    def test_a_filter_narrows_what_the_model_reads(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        tools.ask({"question": "config", "path": str(project), "lang": ["markdown"]})
        assert model.sources == []

    def test_a_question_is_required(self, tools: IshTools) -> None:
        with pytest.raises(ValueError, match="question"):
            tools.ask({"question": "  "})

    def test_brief_returns_the_short_answer_with_no_citations(
        self, tools: IshTools, project: Path, stub_backend, monkeypatch
    ) -> None:
        import json

        made = self.Model()
        asked: list[bool] = []

        def build(settings, *, brief=False, **_):
            asked.append(brief)
            return made

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        reply = json.loads(
            tools.ask({"question": "config", "path": str(project), "brief": True})
        )
        assert reply["answer"] == "It loads the config."
        assert "citations" not in reply and "layout" not in reply
        assert "markdown" not in reply
        assert asked == [True]

    def test_no_model_set_is_a_tool_error(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        from ish.application.ports.language_model import LanguageModelError

        with pytest.raises(LanguageModelError, match="No language model"):
            tools.ask({"question": "config", "path": str(project)})

    def test_the_tool_is_listed(self, tools: IshTools) -> None:
        ask = next(t for t in tools.tools() if t.name == "ask")
        assert ask.schema["required"] == ["question"]
        assert "limit" not in ask.schema["properties"]


class TestSources:
    """The sources tool returns chunks with their text, as JSON."""

    def _sources(self, tools: IshTools, **arguments) -> dict:
        import json

        return json.loads(tools.sources(arguments))

    def test_a_chunk_carries_what_a_citation_needs_and_its_text(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        reply = self._sources(tools, query="load the config", limit=1)
        (source,) = reply["sources"]
        assert source["text"].startswith("def load_config():")
        assert isinstance(source.pop("score"), float)
        assert source.pop("url").startswith("file://")
        assert source == {
            "path": "app.py",
            "name": None,
            "type": "code",
            "location": {"kind": "lines", "start": 1, "end": 2},
            "kind": "function",
            "symbol": "load_config",
            "language": "python",
            "text": "def load_config():\n    return {}\n",
        }

    def test_a_chunk_with_no_name_gives_none(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        """The client builds the chunk again, and shows a marker of its own."""
        (project / "timer.cpp").write_text("enum { TIMER_A, TIMER_B };\n")
        reply = self._sources(tools, query="timer", lang=["cpp"])
        assert [source["symbol"] for source in reply["sources"]] == [None]

    def test_the_chunks_come_in_the_order_a_search_ranks_them(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        ranked = tools.search({"query": "client", "format": "plain"}).splitlines()
        reply = self._sources(tools, query="client")
        assert [s["symbol"] for s in reply["sources"]] == [
            line.split()[-1] for line in ranked
        ]

    def test_a_term_carries_its_meaning_and_the_chunk_that_spells_it_out(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        (project / "notes.md").write_text(
            "# Gain\n\nThe Automatic Gain Control (AGC) loop reads the config.\n"
        )
        reply = self._sources(tools, query="config", lang=["markdown"])
        (term,) = reply["terms"]
        assert (term["term"], term["meaning"]) == ("AGC", "Automatic Gain Control")
        assert term["source"]["path"] == "notes.md"
        assert term["source"]["location"]["kind"] == "lines"
        assert "text" not in term["source"]

    def test_a_filter_narrows_the_chunks(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        (project / "notes.md").write_text("# Notes\n\nThe client reads a config.\n")
        reply = self._sources(tools, query="client", lang=["markdown"])
        assert {s["language"] for s in reply["sources"]} == {"markdown"}

    def test_a_query_is_required(self, tools: IshTools) -> None:
        with pytest.raises(ValueError, match="query"):
            tools.sources({"query": "  "})

    def test_a_slide_carries_its_place_and_its_lines(
        self, tools: IshTools, project: Path, stub_backend, monkeypatch
    ) -> None:
        """The lines tell two slides of one deck apart for the client."""
        from ish.application.ports.chunk_source import ChunkText, Sources
        from ish.domain.chunk import Chunk
        from ish.domain.location import SlideRange

        slide = Chunk(
            project / "deck.pptx", "", "slide", "pptx", "Clock", 7, 9, SlideRange(2, 2)
        )
        found = Sources((ChunkText(slide, 0.5, "Clock tree"),), ())
        monkeypatch.setattr(api.Ish, "sources", lambda self, *a, **k: found)
        (source,) = self._sources(tools, query="clock")["sources"]
        assert source["location"] == {"kind": "slide", "start": 2, "end": 2}
        assert source["lines"] == [7, 9]

    @pytest.mark.parametrize("limit", [0, -1, 201, "3", 2.5, True])
    def test_a_limit_out_of_bounds_fails_the_call(
        self, tools: IshTools, stub_backend, limit
    ) -> None:
        with pytest.raises(ValueError, match="limit"):
            tools.sources({"query": "config", "limit": limit})

    def test_a_call_gets_the_lines_around_a_name(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        """No chunk of the index holds a constant of a module."""
        (project / "limits.py").write_text("PUMP_LOW = 3\n")
        reply = self._sources(tools, query="what is PUMP_LOW", excerpts=4)
        (excerpt,) = reply["excerpts"]
        assert (excerpt["path"], excerpt["text"]) == ("limits.py", "PUMP_LOW = 3")
        assert (excerpt["symbol"], excerpt["kind"]) == ("PUMP_LOW", "lines")
        assert excerpt["type"] == "code"
        assert reply["sources"]

    def test_an_older_client_gets_no_excerpt(
        self, tools: IshTools, project: Path, stub_backend
    ) -> None:
        (project / "limits.py").write_text("PUMP_LOW = 3\n")
        assert self._sources(tools, query="what is PUMP_LOW")["excerpts"] == []

    @pytest.mark.parametrize("count", [0, 21, "3", True])
    def test_a_count_of_excerpts_out_of_bounds_fails_the_call(
        self, tools: IshTools, stub_backend, count
    ) -> None:
        with pytest.raises(ValueError, match="limit"):
            tools.sources({"query": "config", "excerpts": count})

    def test_no_limit_takes_the_setting_of_the_server_within_the_bound(self) -> None:
        from ish.interfaces.mcp.server import _limit

        assert _limit(None, 20, 200, "chunks") == 20
        assert _limit(None, 5000, 200, "chunks") == 200
        assert _limit(200, 20, 200, "chunks") == 200

    def test_a_limit_past_the_bound_names_the_options_that_set_it(
        self, tools: IshTools, stub_backend
    ) -> None:
        with pytest.raises(ValueError) as failed:
            tools.sources({"query": "config", "limit": 300})
        assert str(failed.value) == (
            "The limit is 300 chunks, which ask_chunks or rerank_candidates sets. "
            "This server gives from 1 to 200 for one search."
        )

    def test_no_language_model_is_built(
        self, tools: IshTools, stub_backend, monkeypatch
    ) -> None:
        def refuse(settings, **_):
            raise AssertionError("the sources tool must not build a model")

        monkeypatch.setattr(bootstrap, "build_language_model", refuse)
        monkeypatch.setattr(bootstrap, "build_reranker", refuse)
        assert self._sources(tools, query="config")["sources"]

    def test_a_server_over_http_names_no_grepable_path(self) -> None:
        """A client on another machine has no files of the tree to grep."""
        from ish.interfaces.mcp.server import agent_instructions

        settings = Settings(grepable=("/gen/=tables",))
        assert agent_instructions(settings, over_http=True) == AGENT_INSTRUCTIONS
        assert agent_instructions(settings) != AGENT_INSTRUCTIONS

    def test_only_a_server_over_http_offers_the_tool(self, tools: IshTools) -> None:
        local = [t.name for t in tools.tools()]
        assert "sources" not in local
        assert "read_file" not in local
        offered = [t.name for t in http_tools(tools)]
        # A server over HTTP runs no model, so it has no ask and no chat,
        # and it keeps no chat of a client. A client on another machine
        # has no file of the tree, so it reads a whole file through it.
        assert offered == [
            name
            for name in local
            if name not in ("ask", "index_exists", "chat", "chats", "words")
        ] + ["sources", "read_file", "grep"]

    def test_the_server_on_stdio_keeps_its_ask(self, tools: IshTools) -> None:
        assert "ask" in [t.name for t in tools.tools()]

    def test_the_tool_says_what_it_accepts(self, tools: IshTools) -> None:
        from ish.interfaces.mcp.server import MAX_SOURCES

        (sources,) = [t for t in http_tools(tools) if t.name == "sources"]
        assert sources.schema["required"] == ["query"]
        assert set(sources.schema["properties"]) == {
            "query",
            "path",
            "limit",
            "lang",
            "under",
            "type",
            "label",
            "excerpts",
            "wordbook",
        }
        assert sources.schema["properties"]["limit"]["maximum"] == MAX_SOURCES
        assert len(sources.description) > 40

    def test_each_tool_with_a_label_says_that_it_reads_the_sign(
        self, tools: IshTools
    ) -> None:
        """A client asks for this example before it sends a label with a "-"."""
        named = {
            tool.name: tool.schema["properties"]["label"]
            for tool in [*http_tools(tools), *tools.tools()]
            if "label" in tool.schema["properties"]
        }
        assert set(named) == {
            "search_code",
            "sources",
            "list_chunks",
            "list",
            "about",
            "ask",
            "chat",
            "grep",
        }
        for label in named.values():
            assert "-old" in label["items"]["examples"]
            assert "leaves out" in label["description"]

    def test_read_file_says_what_it_accepts_and_its_limit(
        self, tools: IshTools
    ) -> None:
        (read,) = [t for t in http_tools(tools) if t.name == "read_file"]
        assert read.schema["required"] == ["file"]
        # It reads the tree the server serves, never a path of the call.
        assert set(read.schema["properties"]) == {"file"}
        assert "4 MiB" in read.description

    def test_the_stdio_server_does_not_list_the_tool(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        import io
        import json
        import sys

        monkeypatch.chdir(tmp_path)
        out = io.StringIO()
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request) + "\n"))
        monkeypatch.setattr(sys, "stdout", out)
        assert main([]) == 0
        listed = json.loads(out.getvalue())["result"]["tools"]
        assert "sources" not in [tool["name"] for tool in listed]
        assert "ask" in [tool["name"] for tool in listed]


class TestBoundsOverHttp:
    """Verify one call over HTTP cannot hold the index for the other users.

    A search took any limit, and a time that grows with the square of the
    words of its query, while every user reads the same index.
    """

    LONG = "config " * 5000
    QUERY_TOO_LONG = (
        "The query or question holds 35000 characters. "
        "This server takes at most 32000. Send a shorter one."
    )
    UNDER_TOO_LONG = (
        "The under: filter holds 35000 characters. "
        "This server takes at most 4000. Name fewer directories."
    )

    @staticmethod
    def _call(tools: IshTools, name: str, **arguments) -> str:
        (tool,) = [t for t in tools if t.name == name]
        return tool.handler(arguments)

    @pytest.fixture()
    def limits(self, monkeypatch) -> list[int]:
        """The limit of each search that reaches the session."""
        found: list[int] = []

        def search(self, query, limit, **given):
            found.append(limit)
            return []

        monkeypatch.setattr(api.Ish, "search", search)
        return found

    @pytest.mark.parametrize("limit", [-1, 5001, 10**9, "5001"])
    def test_a_search_past_the_bound_fails_and_names_it(
        self, tools: IshTools, stub_backend, limits: list[int], limit
    ) -> None:
        with pytest.raises(ValueError) as failed:
            self._call(http_tools(tools), "search_code", query="config", limit=limit)
        assert str(failed.value) == (
            f"The limit is {limit} results. "
            "This server gives from 1 to 5000 for one search."
        )
        assert limits == []

    @pytest.mark.parametrize(
        ("given", "used"), [({"limit": 5000}, 5000), ({"limit": "7"}, 7), ({}, 5)]
    )
    def test_a_search_within_the_bound_takes_its_limit(
        self, tools: IshTools, stub_backend, limits: list[int], given, used
    ) -> None:
        self._call(http_tools(tools), "search_code", query="config", **given)
        assert limits == [used]

    def test_a_setting_past_the_bound_gives_the_bound(
        self, tools: IshTools, stub_backend, limits: list[int]
    ) -> None:
        from dataclasses import replace

        tools._settings = replace(tools._settings, limit=9000)
        self._call(http_tools(tools), "search_code", query="config")
        assert limits == [5000]

    @pytest.mark.parametrize(
        ("tool", "name", "said"),
        [
            ("search_code", "query", QUERY_TOO_LONG),
            ("sources", "query", QUERY_TOO_LONG),
            ("complete_filter", "query", QUERY_TOO_LONG),
            ("search_code", "under", UNDER_TOO_LONG),
            ("list_chunks", "under", UNDER_TOO_LONG),
            (
                "grep",
                "text",
                "The text to find holds 35000 characters. "
                "This server takes at most 200. Send a shorter one.",
            ),
        ],
    )
    def test_a_text_past_the_bound_fails_and_names_it(
        self, tools: IshTools, stub_backend, tool: str, name: str, said: str
    ) -> None:
        given = {"query": "config", name: self.LONG}
        with pytest.raises(ValueError) as failed:
            self._call(http_tools(tools), tool, **given)
        assert str(failed.value) == said

    def test_a_query_at_the_bound_is_answered(
        self, tools: IshTools, stub_backend
    ) -> None:
        said = self._call(http_tools(tools), "search_code", query=self.LONG[:32_000])
        assert "load_config" in said

    def test_a_caller_on_this_machine_has_no_bound(
        self, tools: IshTools, stub_backend, limits: list[int]
    ) -> None:
        self._call(tools.tools(), "search_code", query=self.LONG, limit=9000)
        assert limits == [9000]

    def test_only_the_schema_over_http_names_the_bounds(self, tools: IshTools) -> None:
        def bounds(offered) -> tuple:
            (search,) = [t for t in offered if t.name == "search_code"]
            named = search.schema["properties"]
            return named["limit"].get("maximum"), named["query"].get("maxLength")

        assert bounds(http_tools(tools)) == (5000, 32_000)
        assert bounds(tools.tools()) == (None, None)


class TestGrep:
    """A model finds an exact name in the files of a server."""

    @staticmethod
    def _grep(offered) -> Any:
        (tool,) = [t for t in offered if t.name == "grep"]
        return tool

    @pytest.fixture()
    def beside(self, tools: IshTools) -> IshTools:
        """Return the tools of a tree here, with a server set."""
        return IshTools(
            replace(tools._settings, remote="https://ish.example.com/mcp"), tools._root
        )

    def test_stdio_offers_it_only_beside_a_server(
        self, tools: IshTools, beside: IshTools
    ) -> None:
        """An agent greps the files of this machine with a tool of its own."""
        assert "grep" not in [t.name for t in tools.tools()]
        offered = beside.tools()
        assert "source" in self._grep(offered).schema["properties"]
        assert offered[-1].name == "open_source"

    def test_the_description_says_when_to_use_it(self, tools: IshTools) -> None:
        said = self._grep(http_tools(tools)).description
        for part in ("exact text", "search_code", "literal", "generated", "totals"):
            assert part in said

    def test_the_instructions_name_it(self, beside: IshTools) -> None:
        from ish.interfaces.mcp.server import SOURCE_INSTRUCTIONS, agent_instructions

        assert "grep tool" in agent_instructions(Settings(), over_http=True)
        assert 'call grep with source "server"' in SOURCE_INSTRUCTIONS

    @pytest.mark.parametrize("source", ["here", "auto"])
    def test_the_tree_here_answers(
        self, beside: IshTools, stub_backend, source: str
    ) -> None:
        beside._session_for(beside._root).index()
        reply = self._grep(beside.tools()).handler(
            {"text": "PASS", "source": source, "context": 1}
        )
        assert reply == (
            "app.py-6-    def go(self):\napp.py:7:        pass\n"
            "Lines shown: 1. Files that hold the text: 1. "
            "Files read: 1, each text file of the index and each grepable file."
        )

    def test_the_server_answers(self, beside: IshTools, monkeypatch) -> None:
        source = _through_remote_tools(beside, monkeypatch)
        asked = {"text": "PUMP_MAX", "source": "server"}
        assert self._grep(beside.tools()).handler(asked) == "read"
        assert source.reads == [("grep", {"text": "PUMP_MAX"})]

    @pytest.mark.parametrize(
        ("given", "said"),
        [
            ({}, "text"),
            ({"text": "x"}, "at least 2 characters"),
            ({"text": "ab", "context": "3"}, "must be a whole number"),
            ({"text": "ab", "context": True}, "must be a whole number"),
            ({"text": "ab", "context": 99}, "from 0 to 20 lines"),
            ({"text": "ab", "limit": 501}, "gives from 1 to 500"),
            ({"text": "ab", "case": "false"}, "'case' must be true or false"),
            ({"text": "ab", "word": 0}, "'word' must be true or false"),
        ],
    )
    def test_what_it_does_not_take_is_refused(
        self, tools: IshTools, given: dict, said: str
    ) -> None:
        with pytest.raises(ValueError, match=said):
            self._grep(http_tools(tools)).handler(given)

    def test_a_module_of_constants_is_read(self, tools: IshTools, stub_backend) -> None:
        """No search returns it, and a grep left its names out."""
        (tools._root / "limits.py").write_text("PUMP_LOW = 3\n")
        tools._session_for(tools._root).index()
        assert tools._session_for(tools._root).chunks(under="limits.py") == []
        said = self._grep(http_tools(tools)).handler({"text": "PUMP_LOW"})
        assert said == (
            "limits.py:1:PUMP_LOW = 3\n"
            "Lines shown: 1. Files that hold the text: 1. "
            "Files read: 2, each text file of the index and each grepable file."
        )

    def test_a_reply_names_the_filter(self, tools: IshTools, stub_backend) -> None:
        tools._session_for(tools._root).index()
        said = self._grep(http_tools(tools)).handler({"text": "PUMP", "under": "ap"})
        assert said.startswith("Nothing was read, because no file passes under 'ap'.")

    def test_an_idle_server_gives_back_the_files_of_its_sources(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A server held 1.1 GB of the files of others after its idle release."""
        from tests.unit.interfaces.tree_world import make_world

        world = make_world(tmp_path, monkeypatch)
        world.source.reads.clear()
        made = IshTools(world.settings, world.project)
        try:
            for path in (".", "a"):
                made.grep({"text": "watchdog", "path": str(world.project / path)})
            assert len(world.source.reads) == len(set(world.source.reads))
            assert made._greps.kept._held > 0
            made._release()
            assert made._greps.kept._held == 0
            assert made._greps._files is None
        finally:
            made.close()

    def test_a_partial_reach_says_so_below_the_totals(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from tests.unit.interfaces.tree_world import make_world

        world = make_world(tmp_path, monkeypatch)
        bare = tmp_path / "bare"
        bare.mkdir()
        made = IshTools(world.settings, bare)
        try:
            lines = made.grep({"text": "watchdog"}).splitlines()
            note = made._session_for(bare).reach().note
        finally:
            made.close()
        assert lines[0] == "specs/docs/guide.md:3:The watchdog resets the chip."
        assert lines[-2].startswith("Lines shown: 2.")
        assert note
        assert lines[-1] == note


class TestWhatTheSchemaOfPathSays:
    """An agent reads the schema before it passes the path of its working tree."""

    @staticmethod
    def _paths(offered) -> dict[str, str]:
        """Return what each tool says of its ``path``, by the name of the tool."""
        return {
            tool.name: tool.schema["properties"]["path"]["description"]
            for tool in offered
            if "path" in tool.schema["properties"]
        }

    def test_a_server_over_http_does_not_say_that_it_ignores_a_path(
        self, tools: IshTools
    ) -> None:
        """A path narrows a call there, and a path outside the tree fails it."""
        said = self._paths(http_tools(tools))
        assert {"search_code", "sources", "about", "list_chunks"} <= set(said)
        assert [name for name, text in said.items() if "ignores" in text] == []

    def test_a_tool_over_http_keeps_the_rest_of_its_schema(
        self, tools: IshTools
    ) -> None:
        def others(offered) -> dict:
            (listed,) = [t for t in offered if t.name == "list_chunks"]
            named = dict(listed.schema["properties"])
            del named["path"]
            return listed.schema | {"properties": named}

        assert others(http_tools(tools)) == others(tools.tools())

    def test_about_of_both_places_uses_its_path(self, project: Path) -> None:
        """The path names the part of the tree on this machine that it counts."""
        both = Settings(
            remote="https://docs.example.invalid/mcp", no_cache=True, git=False
        )
        said = self._paths(IshTools(both, project).tools())
        assert "ignores the path" in said["search_code"]
        assert "ignores the path" not in said["about"]

    def test_the_action_of_a_chat_says_that_it_takes_no_path(
        self, tools: IshTools
    ) -> None:
        """The refusal is no part of what ``path`` says."""
        (chats,) = [t for t in tools.tools() if t.name == "chats"]
        action = chats.schema["properties"]["action"]["description"]
        assert "Give no 'path' for a chat about a server." in action


class TestWarmReader:
    """ish-mcp parses its tree for answers on a thread, with ask_warm."""

    def test_off_by_default(self, tools: IshTools) -> None:
        assert tools.warm_reader() is None

    def test_on_it_parses_the_stored_files_and_says_so(
        self, project: Path, stub_backend, tmp_path_factory, caplog
    ) -> None:
        import logging
        from dataclasses import replace

        settings = replace(
            Settings(),
            no_cache=True,
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            ask_warm=True,
        )
        made = IshTools(settings, project)
        try:
            made._session_for(project).index()
            with caplog.at_level(logging.INFO, logger="ish.mcp"):
                thread = made.warm_reader()
                assert thread is not None
                thread.join(timeout=10)
            assert "Parsed 1 files of" in caplog.text
        finally:
            made.close()

    def test_a_failure_is_reported_and_stops_nothing(
        self, project: Path, stub_backend, tmp_path_factory, caplog, monkeypatch
    ) -> None:
        import logging
        from dataclasses import replace

        settings = replace(
            Settings(),
            no_cache=True,
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            ask_warm=True,
        )
        made = IshTools(settings, project)
        try:
            session = made._session_for(project)

            def broken(plan=None):
                raise OSError("disk gone")

            monkeypatch.setattr(session, "warm_reader", broken)
            with caplog.at_level(logging.WARNING, logger="ish.mcp"):
                thread = made.warm_reader()
                assert thread is not None
                thread.join(timeout=10)
            assert "Could not parse" in caplog.text
        finally:
            made.close()

    @pytest.fixture()
    def warmed(self, tmp_path: Path, monkeypatch) -> Iterator[tuple[IshTools, Any]]:
        """A server over HTTP with ``ask_warm``, and the source that it reads."""
        from dataclasses import replace

        from tests.unit.interfaces.tree_world import make_world

        world = make_world(tmp_path, monkeypatch)
        made = IshTools(
            replace(world.settings, ask_warm=True), world.project, over_http=True
        )
        yield made, world.source
        made.close()

    def _warm(self, tools: IshTools) -> None:
        thread = tools.warm_greps(tools._session_for(tools._root), tools._root)
        thread.join(timeout=10)
        assert not thread.is_alive()

    def test_over_http_the_first_grep_finds_its_files_here(
        self, warmed, caplog
    ) -> None:
        import logging

        tools, source = warmed
        with caplog.at_level(logging.INFO, logger="ish.mcp"):
            self._warm(tools)
        assert "Got 2 files of" in caplog.text
        source.down = True
        said = tools.grep({"text": "watchdog"})
        assert "specs/" in said
        assert "each text file of the index" in said

    def test_an_idle_server_keeps_the_files_that_it_got_at_its_start(
        self, warmed
    ) -> None:
        """The first grep after a break ended at its limit, with files left."""
        tools, source = warmed
        self._warm(tools)
        tools._release()
        source.down = True
        assert "each text file of the index" in tools.grep({"text": "watchdog"})

    @pytest.mark.parametrize("over_http", [True, False])
    def test_only_a_server_over_http_gets_the_files_of_a_grep(
        self, warmed, monkeypatch, over_http: bool
    ) -> None:
        """A silent source held the parse back for minutes, so nothing waits for it."""
        tools, _source = warmed
        made = IshTools(tools._settings, tools._root, over_http=over_http)
        started: list[Path] = []
        monkeypatch.setattr(
            made, "warm_greps", lambda session, tree: started.append(tree)
        )
        try:
            thread = made.warm_reader()
            assert thread is not None
            thread.join(timeout=10)
        finally:
            made.close()
        assert started == [tools._root] * over_http

    def test_a_server_that_closes_ends_it_between_two_parts(
        self, warmed, monkeypatch
    ) -> None:
        from ish.application import grep

        tools, _source = warmed
        monkeypatch.setattr(grep.Grep, "fetch", lambda self, wanted, until: True)
        monkeypatch.setattr(grep, "WARM_PAUSE", 60.0)
        thread = tools.warm_greps(tools._session_for(tools._root), tools._root)
        assert thread.is_alive()
        tools.close()
        thread.join(timeout=10)
        assert not thread.is_alive()

    def test_a_failure_of_it_is_reported(self, warmed, caplog, monkeypatch) -> None:
        tools, _source = warmed

        def broken(pause) -> int:
            raise OSError("no such host")

        monkeypatch.setattr(tools._session_for(tools._root), "warm_grep", broken)
        self._warm(tools)
        assert "Could not get the files of" in caplog.text


class TestChat:
    """The chat tool answers one turn in a call, and a follow-up by the id."""

    class Model:
        model_name = "fake-model"

        def __init__(self) -> None:
            self.questions: list[str] = []

        def answer(self, question, sources, conversation=""):
            from ish.application.ports.language_model import Passage, Reply

            self.questions.append(question)
            return Reply(
                passages=(Passage("It loads the config", ("1",)), Passage(".")),
                covered=True,
                input_tokens=50,
                output_tokens=6,
            )

        def step(
            self, question, sources, *_given, on_block=None, conversation="", **_rest
        ):
            # A model that asks for no further search answers at once.
            named = {"conversation": conversation}
            if on_block is not None:
                named["on_block"] = on_block
            return self.answer(question, sources, **named)

        def query(self, question, history):
            from ish.application.ports.language_model import Query

            return Query(f"config: {question}", input_tokens=9)

        def title(self, turn):
            from ish.application.ports.language_model import Title

            return Title("Config loading")

    @pytest.fixture()
    def model(self, monkeypatch) -> "TestChat.Model":
        made = self.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: made)
        return made

    def test_the_first_reply_is_the_answer_and_the_id_of_the_chat(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        call = {"question": "where is the config loaded?", "path": str(project)}
        reply = json.loads(tools.chat(call))
        assert reply["answer"] == "It loads the config[1]."
        assert reply["citations"][0]["path"] == "app.py"
        assert len(reply["chat"]) == 12
        assert reply["searched"] == ["where is the config loaded?"]
        # The reply as a chat shows it, and the source of each marker.
        assert reply["text"] == (
            "# where is the config loaded?\n\nIt loads the config [1].\n"
        )
        (cited,) = reply["cited"]
        assert (cited["n"], cited["path"]) == (1, "app.py")
        # A file of this machine needs no copy.
        assert "copy" not in cited
        assert cited["location"] == reply["citations"][0]["location"]

    def test_a_chat_is_kept_and_goes_on_in_another_server(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        """An editor opens a kept chat in a new window, with a new server."""
        import json

        first = json.loads(tools.chat({"question": "config", "path": str(project)}))
        listed = json.loads(tools.chats({"path": str(project)}))
        assert [c["chat"] for c in listed["chats"]] == [first["chat"]]
        assert [c["name"] for c in listed["commands"]] == [
            c.name for c in CHAT_COMMANDS
        ]
        full = json.loads(tools.chats({"path": str(project), "chat": first["chat"]}))
        assert full["turns"][0]["question"] == "config"
        assert full["turns"][0]["sources"][0]["path"].endswith("app.py")
        again = IshTools(tools._settings, project)
        try:
            call = {"question": "and who calls it?", "chat": first["chat"]}
            reply = json.loads(again.chat(call | {"path": str(project)}))
        finally:
            again.close()
        assert reply["chat"] == first["chat"]
        assert "Q: config" in model.questions[-1]

    def test_a_kept_chat_of_another_tree_is_refused(
        self, tools: IshTools, project: Path, tmp_path: Path, stub_backend, model
    ) -> None:
        import json

        from ish.application.ports.chat_store import StoredChat

        store = bootstrap.build_chat_store(Settings())
        now = time.time()
        store.save(StoredChat("elsewhere1", "/another/tree", now, now))
        with pytest.raises(ValueError, match="about another tree"):
            tools.chat({"question": "q", "chat": "elsewhere1", "path": str(project)})
        with pytest.raises(ValueError, match="No chat 'gone"):
            tools.chat({"question": "q", "chat": "gone", "path": str(project)})
        assert json.loads(tools.chats({"path": str(project)}))["chats"] == []

    def test_a_follow_up_carries_the_chat_to_the_model(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        first = json.loads(tools.chat({"question": "config", "path": str(project)}))
        call = {"question": "and who calls it?", "chat": first["chat"]}
        reply = json.loads(tools.chat(call | {"path": str(project)}))
        assert reply["chat"] == first["chat"]
        asked = model.questions[-1]
        assert "Q: config" in asked
        assert asked.endswith("Question: and who calls it?")
        # The model writes the search query of a follow-up from the chat.
        assert reply["searched"] == ["config: and who calls it?"]

    def test_the_turns_of_a_call_reach_the_answer(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        call = {"question": "config", "path": str(project), "ask_turns": 0}
        assert json.loads(tools.chat(call))["turns"] == 1

    def test_more_writes_the_full_answer_of_a_brief_chat(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        call = {"question": "config", "path": str(project), "brief": True}
        short = json.loads(tools.chat(call))
        assert "citations" not in short
        # A brief reply names its sources too, so it stays checkable.
        assert short["text"] == "It loads the config [1]."
        assert [cited["path"] for cited in short["cited"]] == ["app.py"]
        full = json.loads(
            tools.chat({"more": True, "chat": short["chat"], "path": str(project)})
        )
        assert full["citations"][0]["path"] == "app.py"
        assert full["chat"] == short["chat"]

    def test_a_chat_of_one_tree_is_refused_for_another(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        (project / "pkg").mkdir(exist_ok=True)
        (project / "pkg" / "mod.py").write_text("def other():\n    return 1\n")
        first = json.loads(tools.chat({"question": "config", "path": str(project)}))
        call = {"question": "and here?", "chat": first["chat"]}
        with pytest.raises(ValueError, match="is about another tree"):
            tools.chat(call | {"path": str(project / "pkg")})

    def test_too_many_turns_are_refused(self, tools: IshTools, project: Path) -> None:
        call = {"question": "config", "path": str(project), "ask_turns": 9}
        with pytest.raises(ValueError, match="'ask_turns' must be from 0 to 5."):
            tools.chat(call)

    def test_only_a_server_on_stdio_offers_the_tool(self, tools: IshTools) -> None:
        assert "chat" in [tool.name for tool in tools.tools()]
        assert "chat" not in [tool.name for tool in http_tools(tools)]
        chat = next(tool for tool in tools.tools() if tool.name == "chat")
        assert "required" not in chat.schema
        assert {"question", "chat", "more", "brief"} <= set(chat.schema["properties"])

    def test_a_reply_gives_an_editor_what_it_shows_beside_a_turn(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        from ish.interfaces.protocol import Reply

        reply = tools.chat({"question": "where is the config loaded?"})
        assert isinstance(reply, Reply)
        meta = reply.meta
        assert meta["chat"] == json.loads(reply)["chat"]
        assert meta["standing"] == "new"
        assert [step["done"] for step in meta["steps"]] == [
            "searched",
            "read 3 chunks",
            "wrote the answer",
        ]
        assert meta["steps"][-1]["text"].startswith("fake-model writing the answer")
        assert meta["steps"][-1]["stage"] == "writing"
        footer = meta["footer"]
        assert (footer["model"], footer["read"]) == ("fake-model", 3)
        assert footer["line"].startswith(f"{footer['seconds']:.1f} s · fake-model")
        assert "read 3 chunks" in footer["line"]
        # The cited sources first, each with the start of its text, then
        # the ones the answer read and did not cite.
        cited, *read = meta["sources"]
        assert (cited["n"], cited["cited"], cited["path"]) == (1, True, "app.py")
        assert cited["text"].startswith("def load_config():")
        assert len(read) == 2
        for entry in read:
            assert (entry["cited"], "n" in entry, "text" in entry) == (
                False,
                False,
                False,
            )
        assert meta["filters"] == {"type": [], "label": [], "under": "", "words": ""}
        assert meta["model"] == "fake-model"
        assert "models" not in meta

    def test_an_older_client_reads_the_reply_it_read_before(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        """A client that knows no _meta reads the JSON, which holds none of it."""
        import json

        reply = json.loads(tools.chat({"question": "where is the config loaded?"}))
        assert not {"standing", "footer", "steps", "filters", "said"} & set(reply)
        assert {"chat", "searched", "text", "cited", "answer"} <= set(reply)

    def test_retry_replaces_the_last_turn(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        first = json.loads(tools.chat({"question": "config"}))
        again = tools.chat({"command": "/retry", "chat": first["chat"]})
        assert json.loads(again)["chat"] == first["chat"]
        assert again.meta["standing"] == "replace"
        assert len(model.questions) == 2

    def test_a_command_that_steers_says_what_it_set(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        # With no chat, the command is checked, and no chat is kept.
        typed = tools.chat({"command": "/type doc"})
        assert json.loads(typed) == {
            "said": "Filters: type:doc",
            "filters": "type:doc",
            "model": "",
        }
        assert "chat" not in typed.meta
        assert typed.meta["filters"]["type"] == ["doc"]
        # With a question, the command runs first, and the answer uses it.
        first = tools.chat({"command": "/type code", "question": "config"})
        assert json.loads(first)["said"] == "Filters: type:code"
        assert first.meta["filters"]["words"] == "type:code"
        chosen = tools.chat({"command": "/model", "chat": first.meta["chat"]})
        assert json.loads(chosen)["said"] == ("Model: fake-model. Choices: fake-model.")
        assert (chosen.meta["model"], chosen.meta["models"]) == (
            "fake-model",
            ["fake-model"],
        )
        # The model answers no question for a command that steers alone.
        assert len(model.questions) == 1

    def test_about_gives_markdown_and_asks_no_model(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        (project / ".ish").mkdir()
        (project / ".ish" / "about.md").write_text("# Tools\n\nThe tools of ish.\n")
        first = json.loads(tools.chat({"question": "config"}))
        told = tools.chat({"command": "/about", "chat": first["chat"], "type": ["doc"]})
        reply = json.loads(told)
        assert reply["said"] == "The tools of ish.\n\nNo chunk passes the filters."
        assert (reply["markdown"], reply["chat"]) == (True, first["chat"])
        assert told.meta["markdown"] is True
        assert len(model.questions) == 1

    def test_edit_alone_gives_the_question_to_change(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        first = json.loads(tools.chat({"question": "config"}))
        reply = json.loads(tools.chat({"command": "/edit", "chat": first["chat"]}))
        assert reply == {
            "chat": first["chat"],
            "question": "config",
            "filters": "",
            "model": "",
        }

    def test_the_card_of_a_long_source_ends_at_a_line(self) -> None:
        from ish.interfaces.mcp.server import CARD_CHARS, _card

        line = "x" * 99 + "\n"
        card = _card(line * 50)
        assert len(card) <= CARD_CHARS
        assert card.endswith("x")
        assert _card("y" * (CARD_CHARS + 5)) == "y" * CARD_CHARS
        assert _card(None) == ""
        assert _card("short") == "short"

    def test_the_tool_describes_its_commands(self, tools: IshTools) -> None:
        chat = next(tool for tool in tools.tools() if tool.name == "chat")
        described = chat.schema["properties"]["command"]["description"]
        for word in ("/retry", "/edit", "/more", "/model", "/type", "/label"):
            assert word in described
        for word in ("/pin", "/unpin", "/why", "/fork", "/export"):
            assert word in described

    def test_pin_shows_in_the_state_and_why_gives_the_reasons(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        first = tools.chat({"question": "where is the config loaded?"})
        named = first.meta["chat"]
        assert first.meta["pinned"] == []
        pinned = tools.chat({"command": "/pin 1", "chat": named})
        assert json.loads(pinned)["said"].endswith("app.py:1-2")
        [entry] = pinned.meta["pinned"]
        assert (entry["path"], entry["symbol"]) == ("app.py", "load_config")
        why = tools.chat({"command": "/why", "chat": named})
        reply = json.loads(why)
        assert reply["said"].startswith("Why the last answer read each source")
        reasons = reply["reasons"]
        assert reasons[0]["n"] == 1
        assert reasons[0]["path"] == "app.py"
        assert {"score", "slot", "chosen"} <= set(reasons[0])
        assert all("n" not in r for r in reasons[1:])

    def test_fork_gives_the_new_chat_and_export_is_refused(
        self, tools: IshTools, project: Path, stub_backend, model
    ) -> None:
        import json

        first = tools.chat({"question": "where is the config loaded?"})
        named = first.meta["chat"]
        forked = json.loads(tools.chat({"command": "/fork", "chat": named}))
        assert forked["chat"] != named
        assert forked["said"].startswith("A new chat goes on from turn 1:")
        with pytest.raises(ValueError, match="takes no /export"):
            tools.chat({"command": "/export", "chat": named})

    def test_closing_the_server_forgets_its_chats(
        self, project: Path, stub_backend, model
    ) -> None:
        import json

        made = IshTools(Settings(git=False, no_cache=True, refresh_seconds=0), project)
        first = json.loads(made.chat({"question": "config", "path": str(project)}))
        made.close()
        assert len(made._chats) == 0
        assert first["chat"]


class TestAskTurnsPerCall:
    """A call may set the follow-up turns of its answer, within a bound."""

    def _recording(self, tools: IshTools, project: Path, monkeypatch) -> list:
        seen: list = []
        session = tools._session_for(project.resolve())

        def ask(question, **kwargs):
            from ish.application.answer import Answer

            seen.append(kwargs.get("turns"))
            return Answer(parts=(), covered=False, sources=())

        monkeypatch.setattr(session, "ask", ask)
        return seen

    def test_a_call_sets_the_turns_and_none_keeps_the_setting(
        self, tools: IshTools, project: Path, monkeypatch
    ) -> None:
        seen = self._recording(tools, project, monkeypatch)
        tools.ask({"question": "q", "path": str(project), "ask_turns": 2})
        tools.ask({"question": "q", "path": str(project)})
        assert seen == [2, None]

    @pytest.mark.parametrize("value", [-1, 6, "3", True, 1.5])
    def test_a_value_out_of_bounds_fails_the_call(
        self, tools: IshTools, project: Path, monkeypatch, value
    ) -> None:
        self._recording(tools, project, monkeypatch)
        with pytest.raises(ValueError, match="ask_turns"):
            tools.ask({"question": "q", "path": str(project), "ask_turns": value})


def _nobody_asked_the_daemon() -> bool:
    """Wait for each thread that tells the daemon, and return True when none did."""
    join_uses()
    daemon = daemon_of_the_test()
    return daemon.watched == daemon.asked == []


class TestIndexExists:
    """An editor asks whether a tree has an index, and starts none by asking."""

    @pytest.fixture()
    def stored(self, project: Path, tmp_path_factory, stub_backend):
        from dataclasses import replace

        cache = tmp_path_factory.mktemp("idx")
        settings = replace(Settings(), git=False, cache_dir=str(cache))
        made = IshTools(settings, project)
        yield made, cache
        made.close()

    def test_a_tree_with_no_index_says_so_and_starts_nothing(self, stored) -> None:
        tools, cache = stored
        before = sorted(p.name for p in cache.rglob("*"))
        assert json.loads(tools.index_exists({})) == {"exists": False, "chunks": 0}
        # No request to the daemon, and no file of an index.
        assert _nobody_asked_the_daemon()
        assert sorted(p.name for p in cache.rglob("*")) == before

    def test_a_tree_with_an_index_says_how_many_chunks(self, stored) -> None:
        tools, cache = stored
        tools._session_for(tools._root).index()
        daemon_of_the_test().asked.clear()
        indexes = sorted(cache.glob("*.db"))
        reply = json.loads(tools.index_exists({}))
        assert reply["exists"] is True
        assert reply["chunks"] >= 2
        # Counting opens the index there is, and makes no other.
        assert sorted(cache.glob("*.db")) == indexes
        assert _nobody_asked_the_daemon()

    def test_only_the_server_on_stdio_offers_it(self, stored) -> None:
        tools, _cache = stored
        assert "index_exists" in [t.name for t in tools.tools()]
        assert "index_exists" not in [t.name for t in http_tools(tools)]


class TestATreeOnAServer:
    """Verify a tool names a file of a tree on a server by the tree, and finds it."""

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch):
        from dataclasses import replace

        from tests.unit.interfaces.tree_world import make_world

        made = make_world(tmp_path, monkeypatch)
        made.settings = replace(made.settings, refresh_seconds=0)
        return made

    @pytest.fixture()
    def tree_tools(self, world):
        made = IshTools(world.settings, world.project)
        yield made
        made.close()

    def test_a_search_of_the_project_names_the_tree(self, tree_tools, world) -> None:
        out = tree_tools.search({"query": "watchdog", "path": str(world.project)})
        assert "specs/docs/spec.py:1-2  function  watchdog" in out

    def test_a_place_in_the_tree_is_a_path(self, tree_tools, world, monkeypatch):
        monkeypatch.chdir(world.project)
        out = tree_tools.search(
            {"query": "watchdog", "path": "specs/docs", "format": "text"}
        )
        assert "    return 'reset'" in out
        assert "a/one.py" not in out
        assert "specs/docs/guide.md" in tree_tools.list_chunks({"path": "specs"})

    def test_a_source_names_the_tree_and_links_to_its_page(self, tree_tools, world):
        found = json.loads(
            tree_tools.sources({"query": "watchdog", "path": str(world.project)})
        )
        spec = next(e for e in found["sources"] if e["symbol"] == "watchdog")
        assert spec["path"] == "specs/docs/spec.py"
        assert spec["url"] == "https://svn.example.invalid/hw/trunk/docs/spec.py?p=7"


class FakeServer:
    """Stand in for the tools of the server that remote names."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def handler(arguments):
            self.calls.append((name, dict(arguments)))
            return f"the server answers {name}"

        return handler

    def about(self) -> dict:
        return {"host": "docs.example.invalid", "about": "Board specifications"}


def _through_remote_tools(tools: IshTools, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Have *tools* read each server through ``RemoteTools``. Return what that reads."""
    from ish.interfaces.mcp.remote import RemoteTools
    from tests.unit.interfaces.python.test_remote import Server

    source = Server()
    monkeypatch.setattr(bootstrap, "build_chunk_source", lambda _settings: source)
    reader = RemoteTools(tools._settings)
    monkeypatch.setattr(tools, "_server", lambda _url: reader)
    return source


class TestOneServerForBothPlaces:
    """Claude installed two servers, ish and ish-remote, with the same tools."""

    URL = "https://docs.example.invalid/mcp"

    @pytest.fixture()
    def made(self, project: Path, tmp_path_factory, monkeypatch):
        from dataclasses import replace

        settings = replace(
            Settings(),
            git=False,
            remote=self.URL,
            cache_dir=str(tmp_path_factory.mktemp("idx")),
        )
        tools = IshTools(settings, project)
        server = FakeServer()
        monkeypatch.setattr(tools, "_server", lambda _url: server)
        yield tools, server
        tools.close()

    @staticmethod
    def handler(tools: IshTools, name: str):
        return next(tool for tool in tools.tools() if tool.name == name).handler

    def test_with_no_server_set_no_tool_takes_a_source(self, tools: IshTools) -> None:
        assert all("source" not in t.schema["properties"] for t in tools.tools())

    def test_with_a_server_set_each_tool_that_reads_takes_a_source(self, made) -> None:
        tools, _server = made
        taking = {t.name for t in tools.tools() if "source" in t.schema["properties"]}
        assert taking == set(server_module.ROUTED)
        # A refresh changes this tree alone, and about names both places.
        assert {"refresh_index", "index_exists", "about"}.isdisjoint(taking)

    def test_source_server_reads_the_server_and_sends_no_path(
        self, made, project: Path
    ) -> None:
        tools, server = made
        search = self.handler(tools, "search_code")
        assert search({"query": "config", "source": "server"}) == (
            "the server answers search"
        )
        assert server.calls == [("search", {"query": "config"})]
        listing = self.handler(tools, "list")
        listing({"kind": "labels", "source": "server"})
        assert server.calls[-1] == ("listing", {"kind": "labels"})

    @pytest.fixture()
    def far(self, made, monkeypatch):
        tools, _stand_in = made
        return tools, _through_remote_tools(tools, monkeypatch)

    def test_a_path_with_source_server_is_ignored_and_the_reply_says_so(
        self, far, project: Path
    ) -> None:
        """An agent passes the path of its tree with each call, by habit."""
        tools, source = far
        search = self.handler(tools, "search_code")
        call = {"query": "config", "source": "server"}
        for path in (project, project / "gone"):
            reply = search(call | {"path": str(path)})
            line, note = reply.splitlines()
            assert line == source.lines
            assert note.startswith("ish ignored the path.")
            assert str(project) not in reply
        search(call)
        assert len(source.searches) == 3
        assert len(set(source.searches)) == 1

    def test_a_server_that_the_setting_chose_says_nothing_of_the_path(
        self, far, project: Path
    ) -> None:
        """An editor gives the path of its tree with each call, and no source."""
        tools, source = far
        tools._settings = replace(tools._settings, mcp_source="server")
        search = self.handler(tools, "search_code")
        for path in (project, project / "gone"):
            assert search({"query": "config", "path": str(path)}) == source.lines

    @pytest.fixture()
    def kept(self, far, monkeypatch) -> tuple[IshTools, str]:
        """Keep a chat about the server. Return the tools and the id of the chat."""
        from tests.unit.interfaces.python import test_remote as remote

        tools, source = far
        source.found[remote.QUESTION] = remote._found(remote.EXPOSURE)
        model = remote.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        asked = {"question": remote.QUESTION, "source": "server"}
        return tools, json.loads(self.handler(tools, "chat")(asked))["chat"]

    @pytest.mark.parametrize("setting", ["server", "auto"])
    @pytest.mark.parametrize(
        ("before", "action", "pins"),
        [("unpin", "pin", [True]), ("pin", "unpin", [False]), ("pin", "delete", [])],
    )
    def test_a_call_with_no_source_and_a_path_changes_a_chat_of_the_server(
        self, setting: str, before: str, action: str, pins: list, kept, project: Path
    ) -> None:
        """The Chat view of VS Code gives the path of its tree, and no source."""
        tools, chat = kept
        tools._settings = replace(tools._settings, mcp_source=setting)
        chats = self.handler(tools, "chats")
        chats({"chat": chat, "action": before, "source": "server"})

        reply = chats({"chat": chat, "action": action, "path": str(project)})

        assert json.loads(reply)["chat"] == chat
        left = json.loads(chats({"source": "server"}))["chats"]
        assert [entry["pinned"] for entry in left] == pins

    @pytest.mark.parametrize("action", ["pin", "unpin", "delete"])
    def test_a_call_that_names_the_server_changes_no_chat_with_a_path(
        self, action: str, kept, project: Path
    ) -> None:
        tools, chat = kept
        chats = self.handler(tools, "chats")
        call = {"chat": chat, "action": action, "source": "server"}
        with pytest.raises(ValueError, match="takes no path"):
            chats(call | {"path": str(project)})
        (left,) = json.loads(chats({"source": "server"}))["chats"]
        assert (left["chat"], left["pinned"]) == (chat, False)

    @pytest.mark.parametrize("named", [{}, {"source": "auto"}])
    def test_auto_says_nothing_of_the_path_that_chose_the_server(
        self, named: dict, far, project: Path
    ) -> None:
        tools, source = far
        call = {"query": "config", "path": str(project)} | named
        assert self.handler(tools, "search_code")(call) == source.lines

    def test_source_here_reads_this_tree(
        self, made, project: Path, stub_backend
    ) -> None:
        tools, server = made
        tools._session_for(project.resolve()).index()
        found = self.handler(tools, "search_code")(
            {"query": "config", "source": "here", "path": str(project)}
        )
        assert "load_config" in found
        assert server.calls == []

    def test_auto_reads_the_server_until_the_tree_has_an_index(
        self, made, project: Path, stub_backend
    ) -> None:
        tools, server = made
        call = {"query": "config", "path": str(project)}
        assert tools.side(call) == "server"
        self.handler(tools, "search_code")(call)
        assert server.calls == [("search", {"query": "config"})]
        tools._session_for(project).index()
        assert tools.side(call) == "here"

    def test_the_setting_names_where_a_call_with_no_source_reads(
        self, project: Path, tmp_path_factory
    ) -> None:
        from dataclasses import replace

        settings = replace(
            Settings(),
            remote=self.URL,
            mcp_source="server",
            cache_dir=str(tmp_path_factory.mktemp("idx")),
        )
        tools = IshTools(settings, project)
        assert tools.side({"path": str(project)}) == "server"
        assert tools.side({"source": "here"}) == "here"
        tools.close()

    def test_with_no_server_set_auto_reads_here_and_server_is_refused(
        self, tools: IshTools
    ) -> None:
        assert tools.side({}) == "here"
        with pytest.raises(ValueError, match="No server is set"):
            tools.side({"source": "server"})

    def test_an_unknown_source_is_refused(self, made) -> None:
        tools, _server = made
        with pytest.raises(ValueError, match="'source' must be one of"):
            tools.side({"source": "everywhere"})

    def test_one_result_of_the_server_opens_through_the_server(self, made) -> None:
        tools, server = made
        call = {"file": "docs/gain.md", "line": 5}
        self.handler(tools, "open_source")(call)
        assert server.calls == [("open_source", call)]

    def test_a_server_over_http_never_offers_a_copy(self, made) -> None:
        """A copy is a file of the machine of the server, and so is its path."""
        tools, _server = made
        assert "open_source" in [t.name for t in tools.tools()]
        assert "open_source" not in [t.name for t in http_tools(tools)]

    def test_with_no_server_set_no_tool_opens_a_result(self, tools: IshTools) -> None:
        assert "open_source" not in [t.name for t in tools.tools()]

    def test_the_client_of_the_server_is_built_once_on_first_use(
        self, project: Path, monkeypatch
    ) -> None:
        from ish.interfaces.mcp import remote

        built: list[Settings] = []

        class Built:
            def __init__(self, settings: Settings) -> None:
                built.append(settings)

        monkeypatch.setattr(remote, "RemoteTools", Built)
        tools = IshTools(Settings(remote=self.URL, no_cache=True), project)
        assert built == []
        assert tools._server(self.URL) is tools._server(self.URL)
        assert len(built) == 1
        tools.close()


class TestAbout:
    """An agent did not know which place holds a subject."""

    def test_about_names_this_tree_and_the_server(
        self, project: Path, tmp_path_factory, monkeypatch, stub_backend
    ) -> None:
        import json
        from dataclasses import replace

        settings = replace(
            Settings(),
            git=False,
            remote="https://docs.example.invalid/mcp",
            about="The tools of ish",
            cache_dir=str(tmp_path_factory.mktemp("idx")),
        )
        tools = IshTools(settings, project)
        monkeypatch.setattr(tools, "_server", lambda _url: FakeServer())
        empty = json.loads(tools.about({"path": str(project)}))
        assert empty["default"] == "auto"
        assert empty["answers"] is False
        assert empty["here"] == {
            "path": str(project),
            "about": "The tools of ish",
            "chunks": 0,
        }
        assert empty["server"]["about"] == "Board specifications"
        tools._session_for(project).index()
        full = json.loads(tools.about({"path": str(project)}))["here"]
        assert full["chunks"] > 0
        assert full["types"] == {"code": full["chunks"]}
        assert "sources" not in full
        tools.close()

    def test_each_named_source_says_what_it_holds(
        self, project: Path, tmp_path_factory, stub_backend
    ) -> None:
        import json
        from dataclasses import replace

        # A source of the disk names the tree the index reads.
        settings = replace(
            Settings(),
            git=False,
            sources=(f"notes:minutes={project}",),
            source_about=("notes=Minutes of the weekly meeting",),
            cache_dir=str(tmp_path_factory.mktemp("idx")),
        )
        of_the_user(settings)
        tools = IshTools(settings, project)
        tools._session_for(project).index()
        (source,) = json.loads(tools.about({"path": str(project)}))["here"]["sources"]
        assert source["name"] == "notes"
        assert source["about"] == "Minutes of the weekly meeting"
        assert source["labels"] == ["minutes"]
        assert source["chunks"] > 0
        tools.close()

    def test_a_server_that_cannot_answer_is_named_with_why(
        self, project: Path, monkeypatch
    ) -> None:
        import json

        tools = IshTools(
            Settings(remote="https://docs.example.invalid/mcp", no_cache=True),
            project,
        )

        def unreachable(_url: str):
            raise RuntimeError("Cannot reach docs.example.invalid")

        monkeypatch.setattr(tools, "_server", unreachable)
        reply = json.loads(tools.about({"path": str(project)}))
        assert reply["server"] == {"error": "Cannot reach docs.example.invalid"}
        tools.close()

    def test_with_no_server_set_about_names_this_tree_alone(
        self, tools: IshTools, project: Path
    ) -> None:
        import json

        reply = json.loads(tools.about({"path": str(project)}))
        assert "server" not in reply
        about = next(t for t in tools.tools() if t.name == "about")
        assert "the tree of this server" in about.description

    def test_a_model_allowed_here_answers(self, project: Path) -> None:
        from ish.interfaces.mcp.server import answers_here

        assert answers_here(Settings()) is False
        named = Settings(language_model="claude-cli")
        assert answers_here(named) is False
        allowed = Settings(
            language_model="claude-cli", allowed_language_models=("claude-cli",)
        )
        assert answers_here(allowed) is True

    def test_a_server_over_http_says_what_its_tree_holds(
        self, tools: IshTools, project: Path
    ) -> None:
        import json

        served = IshTools(tools._settings, project, over_http=True)
        about = next(t for t in served.tools() if t.name == "about")
        try:
            reply = json.loads(about.handler({"path": str(project)}))
        finally:
            served.close()
        assert reply == {"about": "", "chunks": 0}
        assert "this server" in about.description

    def test_the_instructions_say_how_to_choose_a_place(self) -> None:
        from ish.interfaces.mcp.server import SOURCE_INSTRUCTIONS, agent_instructions

        both = Settings(remote="https://docs.example.invalid/mcp")
        assert SOURCE_INSTRUCTIONS in agent_instructions(both)
        assert SOURCE_INSTRUCTIONS not in agent_instructions(both, over_http=True)
        assert SOURCE_INSTRUCTIONS not in agent_instructions(Settings())


class TestOneCountOfWhatATreeHolds:
    """about listed every chunk three times, and could not take a filter."""

    @pytest.fixture()
    def held(self, tmp_path: Path, tmp_path_factory, stub_backend):
        """Return the settings and the tree of two sources, with their index."""
        tree = tmp_path / "tree"
        files = {
            "docs/README.md": "# Docs\n\nThe docs.\n",
            "docs/boot.md": "# Boot\n\nThe boot.\n",
            "firmware/src/boot.py": "def boot():\n    pass\n",
            "firmware/README.md": "# Firmware\n\nThe code.\n",
            "team.md": "# Team\n\nFour people.\n",
        }
        for name, text in files.items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text(text)
        settings = of_the_user(
            Settings(
                git=False,
                about="What the team knows.",
                sources=(f"docs={tree}/docs", f"firmware:board={tree}/firmware"),
                cache_dir=str(tmp_path_factory.mktemp("idx")),
            )
        )
        bootstrap.refresh_indexes(settings, tree, create=True)
        return settings, tree

    @pytest.fixture(params=[False, True], ids=["stdio", "http"])
    def ask(self, request, held):
        """Return a call of ``about`` that gives what the tree here holds."""
        settings, tree = held
        made = IshTools(settings, tree, over_http=request.param)
        about = next(tool for tool in made.tools() if tool.name == "about")

        def call(**arguments: Any) -> dict[str, Any]:
            told = json.loads(about.handler(arguments))
            return told if request.param else told["here"]

        yield call
        made.close()

    def test_one_call_lists_the_chunks_once(self, ask, monkeypatch) -> None:
        listed = []
        all_chunks = Search.all_chunks

        def counting(self, keep=None):
            listed.append(1)
            return all_chunks(self, keep)

        monkeypatch.setattr(Search, "all_chunks", counting)
        told = ask()
        assert listed == [1]
        assert told["chunks"] == 5
        assert told["types"] == {"doc": 4, "code": 1}
        assert told["labels"] == {"board": 2}
        assert [(s["name"], s["chunks"]) for s in told["sources"]] == [
            ("docs", 2),
            ("firmware", 2),
        ]

    @pytest.mark.parametrize(
        ("given", "types", "sources"),
        [
            ({"label": ["board"]}, {"doc": 1, "code": 1}, {"firmware": 2}),
            ({"label": ["-board"]}, {"doc": 3}, {"docs": 2}),
            ({"type": ["code"]}, {"code": 1}, {"firmware": 1}),
            ({"lang": ["markdown"]}, {"doc": 4}, {"docs": 2, "firmware": 1}),
            ({"under": "docs"}, {"doc": 2}, {"docs": 2}),
        ],
    )
    def test_a_filter_narrows_each_count(self, ask, given, types, sources) -> None:
        told = ask(**given)
        assert told["about"] == "What the team knows."
        assert told["types"] == types
        assert told["chunks"] == sum(types.values())
        assert {s["name"]: s["chunks"] for s in told["sources"]} == sources

    def test_it_says_how_old_the_counts_are(self, ask) -> None:
        assert re.fullmatch(r"\d+ s ago", ask()["checked"])
        assert re.fullmatch(r"\d+ s ago", ask(query="docs")["checked"])
        assert "checked" not in ask(label=["none"])

    def test_a_filter_that_nothing_passes_counts_nothing(self, ask) -> None:
        told = ask(label=["none"])
        assert told["chunks"] == 0
        assert told["types"] == {}
        assert "sources" not in told

    def test_the_tool_takes_the_filters_of_list(self, held) -> None:
        settings, tree = held
        made = IshTools(settings, tree)
        taken = {tool.name: tool.schema["properties"] for tool in made.tools()}
        for name in ("lang", "under", "type", "label"):
            assert taken["about"][name] == taken["list"][name]

    def test_the_filters_of_a_call_reach_the_server(self, held, monkeypatch) -> None:
        settings, tree = held
        asked: list[dict[str, Any]] = []

        def about(**narrowing: Any) -> dict[str, Any]:
            asked.append(narrowing)
            return {"about": "Board specifications"}

        settings = replace(settings, remote="https://docs.example.invalid/mcp")
        made = IshTools(settings, tree)
        monkeypatch.setattr(made, "_server", lambda _url: SimpleNamespace(about=about))
        made.about({})
        made.about({"label": ["board"], "under": "docs", "lang": []})
        assert asked == [{}, {"label": ("board",), "under": "docs"}]
        made.close()


class TestTheDocsOfAbout:
    """``about`` gives the doc that an owner wrote, of the part that a call is about."""

    FILES = {
        ".ish/about.md": "# Team\n\nWhat the team\x1b knows.\n\nThe long text.\n",
        ".ish/about/board.md": "# Boards\n\nEach board.\n",
        ".ish/about/docs.md": f"# Docs\n\nThe rules.\n\n{'word ' * 4_000}\n",
        "docs/README.md": "# Docs\n\nThe docs.\n",
        "hw/pins.py": "def pins():\n    pass\n",
        "sys/boot.py": "def boot():\n    pass\n",
        **{f"f{n:02}/a.py": f"def f{n}():\n    pass\n" for n in range(14)},
    }

    @pytest.fixture()
    def held(self, tmp_path: Path, tmp_path_factory, stub_backend):
        """Return the settings and the tree of three sources, with their index."""
        tree = tmp_path / "tree"
        for name, text in self.FILES.items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text(text)
        settings = of_the_user(
            Settings(
                git=False,
                about="The sentence.",
                sources=(
                    f"docs={tree}/docs",
                    f"board/HW:board={tree}/hw",
                    f"board/SYS:board={tree}/sys",
                ),
                exclude=(r"^(docs|hw|sys)/",),
                cache_dir=str(tmp_path_factory.mktemp("idx")),
            )
        )
        bootstrap.refresh_indexes(settings, tree, create=True)
        return settings, tree

    @pytest.fixture(params=[False, True], ids=["stdio", "http"])
    def ask(self, request, held):
        """Return a call of ``about`` that gives what the tree here holds."""
        settings, tree = held
        made = IshTools(settings, tree, over_http=request.param)
        about = next(tool for tool in made.tools() if tool.name == "about")

        def call(**arguments: Any) -> dict[str, Any]:
            told = json.loads(about.handler(arguments))
            return told if request.param else told["here"]

        yield call
        made.close()

    def test_with_no_filter_it_gives_the_doc_of_the_tree(self, ask) -> None:
        told = ask()
        assert told["doc"] == "# Team\n\nWhat the team knows.\n\nThe long text."
        assert told["about"] == "What the team knows."
        assert "doc_of" not in told and "doc_cut" not in told
        assert {s["name"]: s["about"] for s in told["sources"]} == {
            "docs": "The rules.",
            "board/HW": "",
            "board/SYS": "",
        }
        assert told["groups"] == [
            {"name": "board/", "about": "Each board.", "chunks": 2}
        ]
        assert len(told["folders"]) == 12
        assert told["folders"][0] == {"name": "f00/", "about": "", "chunks": 1}
        assert told["more_folders"] == {"count": 2, "chunks": 2}

    def test_a_filter_gives_the_doc_of_the_group_that_passes(self, ask) -> None:
        told = ask(label=["board"])
        assert (told["doc_of"], told["doc"]) == ("board", "# Boards\n\nEach board.")
        assert told["about"] == "What the team knows."
        assert "folders" not in told

    def test_a_query_names_one_part(self, ask) -> None:
        told = ask(query="docs")
        assert (told["doc_of"], told["doc_cut"]) == ("docs", True)
        assert len(told["doc"]) <= MAX_DOC_CHARS
        assert (told["about"], told["chunks"]) == ("The rules.", 1)

    def test_a_query_takes_filter_words_too(self, ask) -> None:
        assert ask(query="board type:doc")["chunks"] == 0
        assert ask(query="type:doc")["doc_of"] == "docs"

    def test_an_unknown_part_gives_the_names_and_the_whole_tree(self, ask) -> None:
        told = ask(query="dcos label:board")
        assert told.pop("error").startswith(
            "There is no part `dcos` here. The parts are: `board/`, `docs`, "
        )
        assert (told["about"], told["chunks"]) == ("What the team knows.", 2)
        assert "doc" not in told

    def test_a_part_of_the_server_alone_is_no_failure(self, held, monkeypatch) -> None:
        settings, tree = held
        asked: list[dict[str, Any]] = []

        def about(**given: Any) -> dict[str, Any]:
            asked.append(given)
            return {"about": "Pages", "doc": "# Wiki"}

        made = IshTools(replace(settings, remote="https://docs.example.invalid"), tree)
        monkeypatch.setattr(made, "_server", lambda _url: SimpleNamespace(about=about))
        told = json.loads(made.about({"query": "wiki"}))
        assert told["here"]["error"].startswith("There is no part `wiki` here.")
        assert told["here"]["chunks"] > 0
        assert told["server"]["doc"] == "# Wiki"
        assert asked == [{"query": "wiki"}]
        made.close()


class TestEveryRoutedToolReachesTheServer:
    """chats was routed with no handler on the server, and failed with 'chats'."""

    def test_each_routed_tool_names_a_handler_of_the_server_tools(self) -> None:
        from ish.interfaces.mcp.remote import RemoteTools
        from ish.interfaces.mcp.server import _REMOTE_HANDLERS, ROUTED

        assert set(_REMOTE_HANDLERS) == set(ROUTED)
        for handler in _REMOTE_HANDLERS.values():
            assert callable(getattr(RemoteTools, handler, None)), handler


class TestAReadBuildsNoIndex:
    """A tool that reads writes no file and asks no daemon for a tree with none.

    An empty index would hide from the next read that the tree has none.
    """

    @pytest.fixture()
    def stored(self, project: Path, tmp_path_factory, stub_backend):
        from dataclasses import replace

        cache = tmp_path_factory.mktemp("idx")
        settings = replace(Settings(), git=False, cache_dir=str(cache))
        made = IshTools(settings, project)
        yield made, cache
        made.close()

    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            ("list_chunks", {}),
            ("index_status", {}),
            ("complete_filter", {"query": "type:d"}),
            ("about", {}),
        ],
    )
    def test_a_read_writes_no_file_and_asks_no_daemon(
        self, stored, tool: str, arguments: dict
    ) -> None:
        tools, cache = stored
        before = sorted(p.name for p in cache.rglob("*"))
        getattr(tools, tool)(arguments)
        assert sorted(p.name for p in cache.rglob("*")) == before
        assert _nobody_asked_the_daemon()

    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            ("search", {"query": "load the config"}),
            ("listing", {"kind": "types"}),
            ("ask", {"question": "how is the config loaded?"}),
            ("chat", {"question": "how is the config loaded?"}),
            ("sources", {"query": "load the config"}),
        ],
    )
    def test_a_tool_that_reads_fails_with_the_missing_index(
        self, stored, project: Path, tool: str, arguments: dict
    ) -> None:
        tools, cache = stored
        before = sorted(p.name for p in cache.rglob("*"))
        with pytest.raises(ValueError, match=f"Run ish index {project}"):
            getattr(tools, tool)(arguments)
        assert sorted(p.name for p in cache.rglob("*")) == before
        assert _nobody_asked_the_daemon()

    def test_a_search_fails_with_the_shared_text(self, stored, project) -> None:
        from ish.application.freshness import no_index

        tools, _cache = stored
        with pytest.raises(ValueError) as raised:
            tools.search({"query": "load the config"})
        assert str(raised.value) == no_index(project)

    def test_refresh_index_asks_the_daemon(self, stored, project: Path) -> None:
        tools, _cache = stored
        tools.refresh({})
        assert daemon_of_the_test().asked == [[project.resolve()]]

    def test_the_daemon_that_refresh_index_asked_builds_the_index(
        self, project: Path, stub_backend
    ) -> None:
        # The daemon reads the settings beside each tree, so the index
        # lands in the data directory of the test, not in a cache_dir.
        settings = Settings(git=False)
        tools = IshTools(settings, project)
        try:
            tools.refresh({})
            daemon = daemon_of_the_test()
            daemon.index(daemon.asked[-1])
            assert list(bootstrap.index_dir(settings).glob("*.db"))
        finally:
            tools.close()

    def test_a_full_answer_carries_no_note(self, stored, project) -> None:
        tools, _cache = stored
        tools._session_for(project.resolve()).index()
        reply = tools.search({"query": "load the config"})
        assert "note" not in reply.meta
        assert reply.meta["results"] == reply.split("\n")

    @pytest.mark.parametrize("shape", ["plain", "grep", "text"])
    def test_a_full_answer_gives_its_entries_in_meta(
        self, stored, project, shape: str
    ) -> None:
        tools, _cache = stored
        tools._session_for(project.resolve()).index()
        reply = tools.search({"query": "load the config", "format": shape})
        assert reply.meta["results"]
        assert "\n".join(reply.meta["results"]) == reply
        if shape == "text":
            # An entry of the text shape spans lines, so one entry is not a line.
            assert all("\n" in entry for entry in reply.meta["results"])

    def test_no_result_that_looks_like_a_place_gives_no_entry(
        self, stored, project
    ) -> None:
        """A query such as ``foo:1:2:`` makes prose that looks like a result."""
        tools, _cache = stored
        tools._session_for(project.resolve()).index()
        reply = tools.search({"query": "foo:1:2: lang:cpp"})
        assert reply.startswith("No results for 'foo:1:2: lang:cpp' under ")
        assert reply.meta == {"results": [], "entries": []}

    def test_a_tree_with_an_index_is_kept_current(self, stored, project) -> None:
        tools, _cache = stored
        tools._session_for(project.resolve()).index()
        tools.search({"query": "load the config"})
        join_uses()
        assert daemon_of_the_test().watched == [[project.resolve()]]


class TestAnEditorHearsWhyAListIsEmpty:
    """The tool ``search_code`` says in ``_meta`` why it found nothing.

    An editor client wrote a text of its own, and it could not tell a query
    with no match from a filter word that is wrong or half typed.
    """

    @pytest.fixture()
    def found(self, tools: IshTools, project: Path, stub_backend):
        search = next(t for t in tools.tools() if t.name == "search_code")
        return lambda query, **more: search.handler({"query": query, **more})

    def test_a_search_with_no_result_gives_the_reason_and_the_step(self, found) -> None:
        reply = found("walrus type:doc")
        assert reply.startswith("No results for 'walrus type:doc' under ")
        assert reply.count("\n") == 0
        assert reply.meta == {
            "results": [],
            "entries": [],
            "nothing": {
                "text": "No results for walrus with type:doc.",
                "step": "Remove type:doc to search all.",
            },
        }

    def test_a_reason_with_no_step_gives_an_empty_one(self, found, monkeypatch) -> None:
        nothing = found("walrus lang:cobol under:/lib/ ").meta["nothing"]
        assert nothing["text"] == "No language has the name cobol."
        monkeypatch.setattr(api.Ish, "search", lambda *_args, **_given: [])
        assert found("walrus").meta["nothing"] == {
            "text": "No results for walrus.",
            "step": "",
        }

    def test_a_filter_of_the_call_is_in_the_reason(self, found) -> None:
        """Neovim sends the type of its list as an argument, and not in the query."""
        assert found("walrus", type=["doc"]).meta["nothing"] == {
            "text": "No results for walrus with type:doc.",
            "step": "Start a search without type:doc.",
        }

    def test_a_filter_word_half_typed_says_so(self, found) -> None:
        for query in ("config type:", "config type:c", "config lang:py,js"):
            assert found(query).meta["typing"] is True, query

    def test_any_other_search_says_no_such_thing(self, found) -> None:
        for query in ("config", "config type:code", "config type:c "):
            assert "typing" not in found(query).meta, query
        assert "nothing" not in found("config").meta


class TestATreeBesideAnIndexedPlace:
    """A read of a tree with no index of its own, beside an indexed place.

    A place beside the tree is not its index, so the daemon hears of the place alone.
    """

    @pytest.fixture()
    def world(self, tmp_path: Path, stub_backend):
        place = tmp_path / "place"
        place.mkdir()
        (place / "p.py").write_text("def penguin():\n    return 1\n")
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "w.py").write_text("def walrus():\n    return 1\n")
        settings = Settings(git=False, refresh_seconds=1, sources=(f"pl={place}",))
        of_the_user(settings)
        Ish = api.Ish
        with Ish(place, settings=settings) as indexed:
            indexed.index()
        made = IshTools(settings, tree)
        yield made, tree, bootstrap.index_dir(settings)
        made.close()

    def test_a_search_uses_the_place_alone_and_says_so(self, world) -> None:
        from ish.application.freshness import no_index
        from tests.index_files import listing, new_files

        tools, tree, index = world
        before = listing(index)
        found = tools.search({"query": "walrus"})
        # The search answers from the place, and says the tree has no index.
        assert "penguin" in found
        assert found.splitlines()[-1] == no_index(tree.resolve())
        join_uses()
        assert daemon_of_the_test().watched == [[tree.resolve().parent / "place"]]
        assert new_files(index, before) == set()

    def test_a_search_gives_the_note_in_meta_for_an_editor(self, world) -> None:
        """An editor client reads the note in ``_meta``, in every shape."""
        from ish.application.freshness import no_index

        tools, tree, _index = world
        for shape in ("plain", "grep", "text"):
            found = tools.search({"query": "walrus", "format": shape})
            entries, last = found.rsplit("\n", 1)
            assert last == no_index(tree.resolve())
            # An entry of the text shape spans lines, so one entry is not a
            # line there. Its entries join back into the text.
            results = found.meta["results"] if shape == "text" else entries.split("\n")
            assert results
            assert "\n".join(results) == entries
            assert [entry["symbol"] for entry in found.meta["entries"]] == ["penguin"]
            assert found.meta == {
                "results": results,
                "entries": found.meta["entries"],
                "note": no_index(tree.resolve()),
                "words": ["walrus"],
            }

    def test_an_entry_with_a_place_gives_the_lines_that_open_it(self) -> None:
        """An editor could not open a slide of a server: open_source takes lines."""
        from ish.application.files import Files
        from ish.domain.location import SlideRange
        from ish.interfaces.mcp.server import result_entries

        session: Any = SimpleNamespace(
            files=Files(),
            encodings_of=lambda path: (),
            link=lambda chunk: "",
            kind_of=lambda chunk: "doc",
            credit_of=lambda path: "",
            page_of=lambda chunk: "",
        )
        slide = Chunk(
            Path("/d/a.pptx"), "", "slide", "pptx", "Goals", 40, 52, SlideRange(3, 3)
        )
        plain = Chunk(Path("/d/a.md"), "", "section", "markdown", "Goals", 4, 9)
        found = [(slide, 0.5), (plain, 0.4)]
        one, two = result_entries(session, found, Path("/d"), ["Goals", "Goals"])
        assert one["location"] == {"kind": "slide", "start": 3, "end": 3}
        assert one["lines"] == [40, 52]
        assert "lines" not in two

    def test_a_search_with_no_result_gives_the_note_in_meta(self, world) -> None:
        from ish.application.freshness import no_index

        tools, tree, _index = world
        found = tools.search({"query": "walrus", "lang": ["cpp"]})
        assert found.startswith("No results")
        assert found.meta == {
            "results": [],
            "entries": [],
            "note": no_index(tree.resolve()),
        }

    def test_the_call_reply_carries_the_note(self, world) -> None:
        """The note reaches a client as ``_meta`` of the tool result."""
        from ish.application.freshness import no_index
        from ish.interfaces.protocol import Server

        tools, tree, _index = world
        server = Server("ish", "0", tools.tools())
        reply = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search_code", "arguments": {"query": "walrus"}},
            }
        )
        assert reply is not None
        text = reply["result"]["content"][0]["text"]
        meta = reply["result"]["_meta"]
        assert meta == {
            "results": text.split("\n")[:-1],
            "entries": meta["entries"],
            "note": no_index(tree.resolve()),
            "words": ["walrus"],
        }
        assert len(meta["entries"]) == len(meta["results"])

    def test_index_status_reports_the_tree_itself(self, world) -> None:
        """index_status reports the tree itself, and names the place apart."""
        from ish.application.freshness import no_index

        tools, tree, _index = world
        status = tools.index_status({"path": str(tree)})
        assert "  chunks   : 0\n" in status
        assert "  files    : 0 with chunks" in status
        assert "  languages: none" in status
        assert f"  index    : {no_index(tree.resolve())}" in status
        assert "  beside   : 1 chunks in 1 files" in status
        assert "  file     :" not in status

    def test_the_tools_that_answer_give_the_place_and_a_note(
        self, world, monkeypatch
    ) -> None:
        from ish.application.answer import Answer
        from ish.application.freshness import no_index

        tools, tree, _index = world
        note = no_index(tree.resolve())
        found = json.loads(tools.sources({"query": "walrus"}))
        assert found["note"] == note
        assert [s["symbol"] for s in found["sources"]] == ["penguin"]
        session = tools._session_for(tree.resolve())
        monkeypatch.setattr(
            session,
            "ask",
            lambda question, **kw: Answer(parts=(), covered=False, sources=()),
        )
        assert json.loads(tools.ask({"question": "walrus?"}))["note"] == note

    def test_the_list_tool_gives_the_note(self, world) -> None:
        from ish.application.freshness import no_index

        tools, tree, _index = world
        reply = json.loads(tools.listing({"kind": "types"}))
        assert reply["note"] == no_index(tree.resolve())
        assert reply["entries"]

    def test_the_chat_tool_gives_the_note(self, world, monkeypatch) -> None:
        from ish.application.answer import Answer
        from ish.application.freshness import no_index

        tools, tree, _index = world
        session = tools._session_for(tree.resolve())
        asked: list[str] = []

        def ask(question, **kw):
            asked.append(question)
            return Answer(parts=(), covered=False, sources=())

        monkeypatch.setattr(session, "ask", ask)
        monkeypatch.setattr(session, "prepare", lambda brief=False: None)
        replied = tools.chat({"question": "walrus?"})
        reply = json.loads(replied)
        assert reply["note"] == no_index(tree.resolve())
        # An editor client reads the note of _meta.
        assert replied.meta["note"] == reply["note"]
        assert asked

    def test_every_tool_names_the_note_in_its_description(self, world) -> None:
        tools, _tree, _index = world
        offered = {t.name: t.description for t in tools.tools()}
        offered |= {t.name: t.description for t in http_tools(tools)}
        for name in ("ask", "chat", "sources", "list"):
            assert "partial answer" in offered[name]
            assert "in 'note'" in offered[name]
        assert "on the last line, after the results" in offered["search_code"]

    def test_about_and_index_exists_count_the_tree_itself(self, world) -> None:
        tools, _tree, _index = world
        assert json.loads(tools.index_exists({})) == {"exists": False, "chunks": 0}
        assert json.loads(tools.about({}))["here"]["chunks"] == 0

    def test_refresh_index_builds_it(self, world) -> None:
        tools, tree, index = world
        resolved = tree.resolve()
        tools.refresh({})
        daemon = daemon_of_the_test()
        assert resolved in daemon.asked[-1]
        daemon.index(daemon.asked[-1])
        assert tools._session_for(resolved).no_index() is None


class TestSeveralServers:
    """A call names one of several servers by its name."""

    LAB = "https://lab.example.invalid/mcp"
    DOCS = "https://docs.example.invalid/mcp"

    def made(
        self, project: Path, monkeypatch, remote: str = ""
    ) -> tuple[IshTools, dict[str, FakeServer]]:
        remotes = (f"lab={self.LAB}", f"docs={self.DOCS}")
        settings = Settings(remote=remote, remotes=remotes, git=False, no_cache=True)
        tools = IshTools(settings, project)
        servers = {self.LAB: FakeServer(), self.DOCS: FakeServer()}
        monkeypatch.setattr(tools, "_server", servers.__getitem__)
        return tools, servers

    @staticmethod
    def tool(tools: IshTools, name: str):
        return next(tool for tool in tools.tools() if tool.name == name)

    def test_the_schema_of_source_lists_each_name(self, project, monkeypatch) -> None:
        tools, _servers = self.made(project, monkeypatch)
        search = self.tool(tools, "search_code").schema["properties"]["source"]
        assert search["enum"][-2:] == ["lab", "docs"]
        opened = self.tool(tools, "open_source").schema["properties"]["source"]
        assert opened["enum"] == ["server", "lab", "docs"]

    def test_a_name_reads_that_server_alone(self, project, monkeypatch) -> None:
        tools, servers = self.made(project, monkeypatch)
        self.tool(tools, "search_code").handler({"query": "gain", "source": "docs"})
        assert servers[self.DOCS].calls == [("search", {"query": "gain"})]
        call = {"file": "docs/gain.md", "line": 5}
        self.tool(tools, "open_source").handler({**call, "source": "lab"})
        assert servers[self.LAB].calls == [("open_source", call)]

    def test_a_path_with_a_name_is_ignored_and_the_reply_says_so(
        self, project, monkeypatch
    ) -> None:
        tools, _servers = self.made(project, monkeypatch, self.LAB)
        source = _through_remote_tools(tools, monkeypatch)
        call = {"query": "gain", "source": "lab", "path": str(project)}
        line, note = self.tool(tools, "search_code").handler(call).splitlines()
        assert line == source.lines
        assert note.startswith("ish ignored the path.")

    def test_server_with_none_chosen_asks_for_a_name(
        self, project, monkeypatch
    ) -> None:
        tools, _servers = self.made(project, monkeypatch)
        with pytest.raises(ValueError, match="Name one of: lab, docs"):
            self.tool(tools, "search_code").handler({"query": "x", "source": "server"})
        with pytest.raises(ValueError, match="Name one of: lab, docs"):
            self.tool(tools, "open_source").handler({"file": "a", "line": 1})
        with pytest.raises(ValueError, match="must be one of: server, lab, docs"):
            self.tool(tools, "open_source").handler(
                {"file": "a", "line": 1, "source": "here"}
            )

    def test_auto_reads_no_server_that_nobody_chose(self, project, monkeypatch) -> None:
        tools, _servers = self.made(project, monkeypatch)
        assert tools.side({"path": str(project)}) == "here"
        chosen, _servers = self.made(project, monkeypatch, remote=self.LAB)
        assert chosen._url_of("server") == self.LAB

    def test_about_gives_each_server_under_its_name(self, project, monkeypatch) -> None:
        import json

        tools, _servers = self.made(project, monkeypatch)
        reply = json.loads(tools.about({"path": str(project)}))
        assert set(reply["servers"]) == {"lab", "docs"}
        assert "server" not in reply

    def test_each_server_gets_a_client_of_its_own(self, project, monkeypatch) -> None:
        from ish.interfaces.mcp import remote

        monkeypatch.setattr(remote, "RemoteTools", lambda settings: settings.remote)
        tools = IshTools(Settings(remotes=(f"lab={self.LAB}",), no_cache=True), project)
        assert tools._server(self.LAB) == self.LAB
        assert tools._server(self.DOCS) == self.DOCS

    def test_the_instructions_name_the_servers(self) -> None:
        from ish.interfaces.mcp.server import agent_instructions

        remotes = (f"lab={self.LAB}", f"docs={self.DOCS}")
        assert '"lab", "docs"' in agent_instructions(Settings(remotes=remotes))
        one = agent_instructions(Settings(remotes=remotes[:1]))
        assert "several servers" not in one

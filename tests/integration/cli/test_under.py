"""Narrow a search to directories with `under`, the same way in each interface.

`under` takes directory paths from the top of the tree. The CLI, the MCP
server on stdio, and the MCP server over HTTP read one value to the same
results, and refuse a pattern the same way.
"""

import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.cli.main import main
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.protocol import Server
from ish.settings import Settings
from tests.integration.cli.test_cli_ask import FakeEmbedder
from tests.unit.interfaces.mcp.test_mcp_http import Running, call_tool

FILES = (
    "src/ish/a.py",
    "src/ishmael/b.py",
    "docs/c.py",
    "tests/d.py",
    "lib/c++/e.py",
    "lib/(old)/f.py",
)

# What each value of `under` keeps of FILES.
KEPT = [
    ("src/ish/,docs/", ["docs/c.py", "src/ish/a.py"]),
    ("^/src/ish/$", ["src/ish/a.py"]),
    ("lib/c++/,(old)", ["lib/c++/e.py"]),
    ("lib/(old)/", ["lib/(old)/f.py"]),
    ("/src/**", ["src/ish/a.py", "src/ishmael/b.py"]),
    ("./tests", ["tests/d.py"]),
    ("/", sorted(FILES)),
]

# One shape of the class #382 names: each group can match an empty text
# or one character, so a backtracking engine tries many ways to split
# the path before the last character fails it. `re` takes about 30 ms
# on a path of 40 characters, so a tree of 70,000 paths takes more than
# half an hour.
SLOW = "(|.)" * 16 + "!"


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: FakeEmbedder())
    root = (tmp_path / "proj").resolve()
    for number, name in enumerate(FILES):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(f"def watchdog_{number}():\n    pass\n")
    bootstrap.refresh_indexes(Settings(git=False), root, create=True)
    monkeypatch.chdir(root)
    return root


def _paths(text: str) -> list[str]:
    """Return the path of each line of the grep shape, sorted."""
    return sorted({line.split(":")[0] for line in text.splitlines() if line})


def _call(name: str, arguments: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


@pytest.fixture()
def stdio(project: Path) -> Iterator[Server]:
    tools = server_module.IshTools(Settings(git=False), project)
    yield Server("test", "0", tools.tools())
    tools.close()


@pytest.fixture()
def http(project: Path) -> Iterator[Running]:
    tools = server_module.IshTools(Settings(git=False), project, over_http=True)
    running = Running(tools.tools())
    yield running
    running.close()
    tools.close()


def _over_stdio(server: Server, arguments: dict) -> tuple[bool, str]:
    reply = server.handle_line(json.dumps(_call("search_code", arguments)))
    assert reply is not None
    return reply["result"]["isError"], reply["result"]["content"][0]["text"]


def _searched(under: str) -> dict:
    return {"query": "watchdog", "under": under, "format": "grep", "limit": 20}


class TestEveryInterfaceKeepsTheSameDirectories:
    @pytest.mark.parametrize(("under", "kept"), KEPT)
    def test_the_cli(self, project, capsys, under, kept) -> None:
        argv = ["watchdog", ".", "--no-git", "--format", "grep", "--limit", "20"]
        argv += ["--under", under]
        assert main(argv) == 0
        assert _paths(capsys.readouterr().out) == kept

    @pytest.mark.parametrize(("under", "kept"), KEPT)
    def test_the_query_word_of_the_cli(self, project, capsys, under, kept) -> None:
        argv = [
            f"under:{under} watchdog",
            ".",
            "--no-git",
            "--format",
            "grep",
            "--limit",
            "20",
        ]
        assert main(argv) == 0
        assert _paths(capsys.readouterr().out) == kept

    @pytest.mark.parametrize(("under", "kept"), KEPT)
    def test_mcp_on_stdio(self, stdio, under, kept) -> None:
        failed, text = _over_stdio(stdio, _searched(under))
        assert not failed, text
        assert _paths(text) == kept

    @pytest.mark.parametrize(("under", "kept"), KEPT)
    def test_mcp_over_http(self, http, under, kept) -> None:
        failed, text = call_tool(http, "search_code", _searched(under))
        assert not failed, text
        assert _paths(text) == kept


class TestEveryInterfaceRefusesAPattern:
    def test_the_cli(self, project, caplog) -> None:
        argv = ["watchdog", ".", "--no-git", "--under", "(src|docs)/"]
        assert main(argv) != 0
        assert "takes a directory path" in caplog.text

    def test_mcp_on_stdio(self, stdio) -> None:
        failed, text = _over_stdio(stdio, _searched("(src|docs)/"))
        assert failed
        assert "takes a directory path" in text

    def test_mcp_over_http(self, http) -> None:
        failed, text = call_tool(http, "search_code", _searched("(src|docs)/"))
        assert failed
        assert "takes a directory path" in text
        assert "(src|docs)" not in text


class TestASlowPatternOfUnderIsRefusedAtOnceOverHttp:
    """#382: a pattern of a client kept a server busy for each path it read."""

    @pytest.mark.parametrize("name", ["search_code", "sources", "list_chunks"])
    def test_the_argument(self, http, name) -> None:
        arguments = {"query": "watchdog", "under": SLOW}
        started = time.perf_counter()
        failed, text = call_tool(http, name, arguments)
        assert time.perf_counter() - started < 2.0
        assert failed
        assert "takes a directory path" in text
        assert SLOW not in text

    def test_the_word_in_the_query(self, http) -> None:
        started = time.perf_counter()
        failed, text = call_tool(
            http, "search_code", {"query": f"under:{SLOW} watchdog"}
        )
        assert time.perf_counter() - started < 2.0
        assert failed
        assert "takes a directory path" in text

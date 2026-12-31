"""Run `ish remote mcp` on stdio against a real server.

The stdio server answers `search_code` and `ask` from the tree of the
server, and the language model of this machine writes the answer.
"""

import io
import json

import pytest

from ish.interfaces.cli import run
from ish.interfaces.mcp.server import AGENT_INSTRUCTIONS
from ish.settings import MCP_TOKEN_ENV_VAR
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_ask import WATCHDOG, FakeModel, _model

QUESTION = "what does the watchdog do"


def _call(number: int, name: str, arguments: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": number,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def _serve(monkeypatch: pytest.MonkeyPatch, argv: list[str], *messages: dict):
    """Run `ish` with *messages* on stdin. Return the exit code and the replies."""
    stdout = io.StringIO()
    lines = "".join(f"{json.dumps(message)}\n" for message in messages)
    monkeypatch.setattr("sys.stdin", io.StringIO(lines))
    monkeypatch.setattr("sys.stdout", stdout)
    code = run(argv)
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    return code, {reply["id"]: reply["result"] for reply in replies}


class TestRemoteMcp:
    def test_search_and_ask_come_from_the_server(
        self, served: Served, monkeypatch
    ) -> None:
        model = FakeModel()
        _model(monkeypatch, model)
        code, results = _serve(
            monkeypatch,
            ["remote", "mcp", "--url", served.url],
            _call(1, "search_code", {"query": "watchdog"}),
            _call(2, "ask", {"question": QUESTION}),
        )
        assert code == 0
        searched = results[1]["content"][0]["text"]
        assert searched.splitlines()[0] == "[1.00] docs/boot.md:1-3  document  Watchdog"
        answer = json.loads(results[2]["content"][0]["text"])
        assert answer["covered"] is True
        (citation,) = answer["citations"]
        assert citation["path"] == "docs/boot.md"
        assert citation["url"] == "https://docs.example.invalid/tree/docs/boot.md#L1-3"
        assert answer["server"]["host"] == served.host
        assert model.questions == [QUESTION]
        assert [name for name, _ in served.calls] == ["search_code", "sources"]

    def test_the_handshake_gives_the_agent_instructions(
        self, served: Served, monkeypatch
    ) -> None:
        """An agent that reads a server learns the same rules as a local one."""
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        code, results = _serve(monkeypatch, ["remote", "mcp"], hello)
        assert code == 0
        assert results[1]["instructions"] == AGENT_INSTRUCTIONS

    def test_the_text_shape_shows_what_the_server_chunk_says(
        self, served: Served, monkeypatch
    ) -> None:
        code, results = _serve(
            monkeypatch,
            ["remote", "mcp"],
            _call(1, "search_code", {"query": "watchdog", "format": "text"}),
        )
        assert code == 0
        lines = results[1]["content"][0]["text"].splitlines()
        assert lines[0] == "[1.00] docs/boot.md:1-3  document  Watchdog"
        assert lines[1].startswith("    ")

    def test_each_citation_gives_the_words_the_answer_rests_on(
        self, served: Served, monkeypatch
    ) -> None:
        _model(monkeypatch, FakeModel())
        code, results = _serve(
            monkeypatch,
            ["remote", "mcp", "--check-claims"],
            _call(1, "ask", {"question": QUESTION}),
        )
        assert code == 0
        answer = json.loads(results[1]["content"][0]["text"])
        assert answer["citations"][0]["quotes"] == [WATCHDOG]
        assert answer["unconfirmed"] == []
        assert answer["claims_checked"] == 1

    def test_a_claim_that_fails_the_check_comes_apart_with_its_reason(
        self, served: Served, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import UNSUPPORTED, Verdicts

        class Guesser(FakeModel):
            def check(self, claims):
                return Verdicts(tuple(UNSUPPORTED for _ in claims))

            def step(self, *args, **named):
                return self.answer(*args[:2])

        _model(monkeypatch, Guesser())
        code, results = _serve(
            monkeypatch,
            ["remote", "mcp", "--check-claims"],
            _call(1, "ask", {"question": QUESTION}),
        )
        assert code == 0
        answer = json.loads(results[1]["content"][0]["text"])
        assert answer["covered"] is False
        (failed,) = answer["unconfirmed"]
        assert failed["text"] == "The watchdog resets the board"
        assert failed["reason"] == "the quoted words do not state it"
        assert failed["sources"][0]["path"] == "docs/boot.md"
        assert "Unconfirmed" in answer["markdown"]

    def test_ish_remote_names_the_server(self, served: Served, monkeypatch) -> None:
        _model(monkeypatch, FakeModel())
        code, results = _serve(
            monkeypatch, ["remote", "mcp"], _call(1, "ask", {"question": QUESTION})
        )
        assert code == 0
        assert json.loads(results[1]["content"][0]["text"])["covered"] is True

    def test_a_call_with_a_path_answers_and_sends_no_path(
        self, served: Served, monkeypatch
    ) -> None:
        code, results = _serve(
            monkeypatch,
            ["remote", "mcp"],
            _call(1, "search_code", {"query": "watchdog"}),
            _call(2, "search_code", {"query": "watchdog", "path": "/srv/docs"}),
        )
        assert code == 0
        plain, given = (results[number] for number in (1, 2))
        assert given["isError"] is False
        *lines, note = given["content"][0]["text"].splitlines()
        assert lines == plain["content"][0]["text"].splitlines()
        assert note.startswith("ish ignored the path.")
        assert given["_meta"] == plain["_meta"] | {"note": note}
        first, second = served.calls
        assert first == second

    def test_no_token_stops_the_server_before_a_request(
        self, served: Served, monkeypatch, caplog
    ) -> None:
        monkeypatch.delenv(MCP_TOKEN_ENV_VAR)
        code, results = _serve(
            monkeypatch, ["remote", "mcp"], _call(1, "search_code", {"query": "x"})
        )
        assert (code, results) == (1, {})
        assert (
            f"Set {MCP_TOKEN_ENV_VAR} to the token of {served.url}, "
            "or run: ish remote login"
        ) in caplog.text
        assert served.calls == []


class TestTheToolsThatRead:
    def test_listing_status_and_completion_come_from_the_server(
        self, served: Served, monkeypatch
    ) -> None:
        code, results = _serve(
            monkeypatch,
            ["remote", "mcp", "--url", served.url],
            _call(1, "list_chunks", {"under": "docs"}),
            _call(2, "index_status", {}),
            _call(3, "complete_filter", {"query": "ty"}),
            _call(4, "refresh_index", {}),
        )
        assert code == 0
        listed = results[1]["content"][0]["text"]
        assert "docs/boot.md:1-3" in listed
        assert "  chunks   : 2" in results[2]["content"][0]["text"]
        assert json.loads(results[3]["content"][0]["text"])["text"] == "type:"
        # A refresh changes the server, so it does not travel.
        assert results[4]["isError"] is True
        assert [name for name, _ in served.calls] == [
            "list_chunks",
            "index_status",
            "complete_filter",
        ]

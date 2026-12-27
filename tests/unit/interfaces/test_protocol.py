"""Test the JSON-RPC layer that the MCP server and the daemon share."""

import io
import json
import logging

from ish.interfaces.mcp.transport import StdioTransport
from ish.interfaces.protocol import (
    DEFAULT_VERSION,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    Arguments,
    Reply,
    Server,
    Tool,
)

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}}


def echo_tool(name: str = "echo") -> Tool:
    return Tool(
        name=name,
        description="Echo the argument back.",
        schema=SCHEMA,
        handler=lambda args: f"got {args.get('x')}",
    )


def build(*tools: Tool) -> Server:
    return Server("ish", "1.2.3", list(tools) or [echo_tool()])


def call(server: Server, method: str, params=None, request_id=1):
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return server.handle(message)


class TestInitialize:
    """Verify the handshake."""

    def test_reports_server_identity(self) -> None:
        result = call(build(), "initialize", {"protocolVersion": DEFAULT_VERSION})
        assert result["result"]["serverInfo"] == {"name": "ish", "version": "1.2.3"}

    def test_echoes_a_supported_version(self) -> None:
        result = call(build(), "initialize", {"protocolVersion": "2024-11-05"})
        assert result["result"]["protocolVersion"] == "2024-11-05"

    def test_falls_back_for_an_unknown_version(self) -> None:
        """A host asking for a revision we do not know still gets a server."""
        result = call(build(), "initialize", {"protocolVersion": "1999-01-01"})
        assert result["result"]["protocolVersion"] == DEFAULT_VERSION

    def test_declares_tool_capability(self) -> None:
        result = call(build(), "initialize", {})
        assert "tools" in result["result"]["capabilities"]

    def test_gives_the_instructions_of_the_server(self) -> None:
        """A host gives the instructions to its model before the first call."""
        server = Server("ish", "1.2.3", [echo_tool()], "Read before you claim.")
        result = call(server, "initialize", {})
        assert result["result"]["instructions"] == "Read before you claim."

    def test_gives_no_instructions_when_it_has_none(self) -> None:
        assert "instructions" not in call(build(), "initialize", {})["result"]

    def test_gives_a_client_the_meta_of_the_server(self) -> None:
        server = Server("ish", "1.2.3", [echo_tool()], meta={"keymap": "vim"})
        assert call(server, "initialize", {})["result"]["_meta"] == {"keymap": "vim"}

    def test_gives_no_meta_when_it_has_none(self) -> None:
        assert "_meta" not in call(build(), "initialize", {})["result"]


class TestToolListing:
    """Verify discovery."""

    def test_lists_every_tool(self) -> None:
        result = call(build(echo_tool("a"), echo_tool("b")), "tools/list")
        assert [t["name"] for t in result["result"]["tools"]] == ["a", "b"]

    def test_entry_carries_schema_and_description(self) -> None:
        entry = call(build(), "tools/list")["result"]["tools"][0]
        assert entry["inputSchema"] == SCHEMA
        assert entry["description"]


class TestToolCall:
    """Verify invocation and failure reporting."""

    def test_runs_the_handler(self) -> None:
        result = call(build(), "tools/call", {"name": "echo", "arguments": {"x": "hi"}})
        assert result["result"]["content"] == [{"type": "text", "text": "got hi"}]
        assert result["result"]["isError"] is False

    def test_a_plain_reply_has_no_meta(self) -> None:
        result = call(build(), "tools/call", {"name": "echo", "arguments": {"x": "hi"}})
        assert "_meta" not in result["result"]

    def test_a_reply_carries_its_meta_beside_the_text(self) -> None:
        tool = Tool(
            name="noted",
            description="Answer with a note.",
            schema=SCHEMA,
            handler=lambda args: Reply("a.py:1:1: f\nthe note", {"note": "the note"}),
        )
        result = call(build(tool), "tools/call", {"name": "noted"})["result"]
        assert result["content"] == [{"type": "text", "text": "a.py:1:1: f\nthe note"}]
        assert result["_meta"] == {"note": "the note"}
        assert result["isError"] is False
        # The reply goes out as JSON, with the text as a plain string.
        assert json.loads(json.dumps(result)) == result

    def test_missing_arguments_default_to_empty(self) -> None:
        result = call(build(), "tools/call", {"name": "echo"})
        assert result["result"]["isError"] is False

    def test_unknown_tool_is_a_tool_error(self) -> None:
        """The host should show the model why, not fail the call."""
        result = call(build(), "tools/call", {"name": "nope"})
        assert result["result"]["isError"] is True
        assert "Unknown tool" in result["result"]["content"][0]["text"]

    def test_handler_failure_is_a_tool_error(self) -> None:
        def boom(args):
            raise ValueError("the query is required")

        failing = Tool("bad", "Fails.", SCHEMA, boom)
        result = call(build(failing), "tools/call", {"name": "bad"})

        assert result["result"]["isError"] is True
        assert "the query is required" in result["result"]["content"][0]["text"]


class TestProtocolErrors:
    """Verify JSON-RPC level failures."""

    def test_unknown_method(self) -> None:
        result = call(build(), "resources/list")
        assert result["error"]["code"] == METHOD_NOT_FOUND

    def test_malformed_json(self) -> None:
        result = build().handle_line("{not json")
        assert result["error"]["code"] == PARSE_ERROR

    def test_non_object_message(self) -> None:
        result = build().handle_line("[1, 2, 3]")
        assert result["error"]["code"] < 0

    def test_ping_is_answered(self) -> None:
        assert call(build(), "ping")["result"] == {}

    def test_notification_gets_no_reply(self) -> None:
        """A message with no id must not produce output."""
        assert build().handle({"jsonrpc": "2.0", "method": "notifications/x"}) is None


class TestTransport:
    """Verify the stdio loop."""

    def test_round_trip_over_streams(self) -> None:
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
        out = io.StringIO()
        build().serve_on(StdioTransport(io.StringIO("\n".join(lines) + "\n"), out))

        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        # The notification produced nothing, so two replies for three messages.
        assert [r["id"] for r in replies] == [1, 2]

    def test_blank_lines_are_skipped(self) -> None:
        out = io.StringIO()
        message = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        build().serve_on(StdioTransport(io.StringIO(f"\n\n{message}\n\n"), out))
        assert len(out.getvalue().splitlines()) == 1

    def test_each_reply_is_one_line(self) -> None:
        """The framing is one JSON object per line."""
        out = io.StringIO()
        messages = "\n".join(
            json.dumps({"jsonrpc": "2.0", "id": i, "method": "ping"}) for i in range(3)
        )
        build().serve_on(StdioTransport(io.StringIO(messages + "\n"), out))
        assert len(out.getvalue().strip().splitlines()) == 3


class TestInternalFailure:
    """Verify that a crash inside dispatch becomes a JSON-RPC error."""

    def test_dispatch_failure_is_reported(self, monkeypatch) -> None:
        from ish.interfaces import protocol

        server = build()

        def boom(method, params, who=""):
            raise RuntimeError("the index is corrupt")

        monkeypatch.setattr(server, "_dispatch", boom)
        result = server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/list"})

        assert result["error"]["code"] == protocol.INTERNAL_ERROR
        assert "the index is corrupt" in result["error"]["message"]


class TestAudit:
    """A tool call names who made it, and never what it asked."""

    def _audit(self, caplog) -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "ish.audit"]

    def test_a_call_for_a_user_names_the_user_and_the_tool(self, caplog) -> None:
        line = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "echo", "arguments": {"x": "the secret query"}},
            }
        )
        with caplog.at_level("INFO", logger="ish.audit"):
            build().handle_line(line, who="reader")
        assert self._audit(caplog) == ["reader calls echo"]
        assert "the secret query" not in caplog.text

    def test_a_call_on_stdio_names_nobody(self, caplog) -> None:
        with caplog.at_level("INFO", logger="ish.audit"):
            call(build(), "tools/call", {"name": "echo", "arguments": {"x": "a"}})
        assert self._audit(caplog) == []


class TestNoForgedAuditLine:
    """A name a client sends cannot write a line of the audit log."""

    def _audit(self, caplog) -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "ish.audit"]

    def test_an_unknown_tool_is_not_named(self, caplog) -> None:
        line = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "evil\nINJECT [INF] fake", "arguments": {}},
            }
        )
        with caplog.at_level("INFO", logger="ish.audit"):
            build().handle_line(line, who="reader")
        assert self._audit(caplog) == ["reader calls an unknown tool"]

    def test_a_user_name_with_a_line_break_is_escaped(self, caplog) -> None:
        line = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "echo", "arguments": {}},
            }
        )
        with caplog.at_level("INFO", logger="ish.audit"):
            build().handle_line(line, who="reader\nfake")
        assert self._audit(caplog) == ["reader\\x0afake calls echo"]


class TestNoForgedLogLine:
    def test_the_protocol_a_client_asks_for_is_escaped(self, caplog) -> None:
        with caplog.at_level("INFO", logger="ish"):
            call(build(), "initialize", {"protocolVersion": "x\nadmin calls delete"})
        assert "x\\x0aadmin calls delete" in caplog.text
        assert "x\nadmin" not in caplog.text

    def test_a_notification_is_escaped(self, caplog) -> None:
        with caplog.at_level("DEBUG", logger="ish"):
            build().handle({"jsonrpc": "2.0", "method": "a\nforged"})
        assert "a\\x0aforged" in caplog.text


class TestTheErrorsOfAServer:
    """A server on a machine shows an error in full, and the daemon must not."""

    def failing(self, **given) -> Server:
        def boom(args):
            raise ValueError("hunter2")

        return Server("ish", "1", [Tool("bad", "Fails.", SCHEMA, boom)], **given)

    def test_it_gives_and_logs_the_text_by_default(self, caplog) -> None:
        reply = call(self.failing(), "tools/call", {"name": "bad"})
        assert reply == {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [{"type": "text", "text": "hunter2"}],
                "isError": True,
            },
        }
        (record,) = caplog.records
        assert record.getMessage() == "Tool bad failed"
        assert record.exc_info is not None and record.levelno == logging.ERROR

    def test_a_server_can_decide_what_each_one_hears(self, monkeypatch, caplog) -> None:
        heard: list[str] = []

        def on_failure(what: str, exc: Exception) -> str:
            heard.append(what)
            return type(exc).__name__

        server = self.failing(on_failure=on_failure)
        reply = call(server, "tools/call", {"name": "bad"})
        assert reply["result"]["content"][0]["text"] == "ValueError"

        def broken(*_given):
            raise KeyError("hunter2")

        monkeypatch.setattr(server, "_dispatch", broken)
        assert call(server, "ping")["error"]["message"] == "KeyError"
        assert heard == ["Tool bad failed", "Failed to handle ping"]
        assert caplog.records == []


class TestTheMetaOfACall:
    def test_a_handler_can_read_it_apart_from_the_arguments(self) -> None:
        seen: list[tuple[dict, object]] = []

        def note(args) -> str:
            assert isinstance(args, Arguments)
            seen.append((dict(args), args.meta))
            return ""

        server = build(Tool("note", "Note.", SCHEMA, note))
        for meta in ({"progressToken": 7}, None, "no object"):
            params = {"name": "note", "arguments": {"x": "1"}, "_meta": meta}
            call(server, "tools/call", params)
        assert seen == [
            ({"x": "1"}, {"progressToken": 7}),
            ({"x": "1"}, {}),
            ({"x": "1"}, {}),
        ]

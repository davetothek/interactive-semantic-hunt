"""Speak the Model Context Protocol: decode, dispatch, and reply.

MCP carries JSON-RPC 2.0 messages. That is small enough to implement
directly, which keeps ish free of a protocol dependency. How a message
travels is the business of a transport in ``transport.py``. This module
only turns one message into its reply.
"""

import json
import logging
from collections.abc import Callable, Mapping
from typing import Any, TextIO

from ish.interfaces.mcp.transport import StdioTransport, Transport, printable

log = logging.getLogger(__name__)

# Who called which tool, and never the arguments. A server over HTTP
# shows these lines at every verbosity.
audit = logging.getLogger("ish.audit")

# Protocol revisions this server understands. Echo back whichever the
# client asked for when it is one of these, so a newer host still works.
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_VERSION = SUPPORTED_VERSIONS[0]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INTERNAL_ERROR = -32603


class Reply(str):
    """The text of a tool result, with the ``_meta`` a client reads apart from it.

    A handler returns a ``Reply`` in place of a plain string when an
    editor client must find a part of the reply without reading the text.
    A host that knows no ``_meta`` reads the text alone.
    """

    meta: dict[str, Any]

    def __new__(cls, text: str, meta: Mapping[str, Any]) -> "Reply":
        reply = super().__new__(cls, text)
        reply.meta = dict(meta)
        return reply


class Tool:
    """One callable the host may invoke."""

    def __init__(
        self,
        name: str,
        description: str,
        schema: Mapping[str, Any],
        handler: Callable[[Mapping[str, Any]], str],
    ) -> None:
        self.name = name
        self.description = description
        self.schema = schema
        self.handler = handler

    def describe(self) -> dict[str, Any]:
        """Render the entry that ``tools/list`` returns."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.schema,
        }


class Server:
    """Dispatch JSON-RPC messages to a set of tools."""

    def __init__(
        self,
        name: str,
        version: str,
        tools: list[Tool],
        instructions: str = "",
        meta: Mapping[str, Any] | None = None,
    ) -> None:
        """Serve *tools*. A client reads *meta* as ``_meta`` of the handshake."""
        self._name = name
        self._version = version
        self._tools = {tool.name: tool for tool in tools}
        self._instructions = instructions
        self._meta = dict(meta or {})

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def serve(self, stream_in: TextIO, stream_out: TextIO) -> None:
        """Serve messages one per line on two streams, until input closes."""
        self.serve_on(StdioTransport(stream_in, stream_out))

    def serve_on(self, transport: Transport) -> None:
        """Serve messages over *transport* until its client goes away."""
        log.info("MCP server ready with %d tools", len(self._tools))
        transport.serve(self)
        log.info("MCP server stopped")

    def handle_line(self, line: str, who: str = "") -> dict[str, Any] | None:
        """Handle one raw message. Return the reply, or None to stay quiet.

        *who* is the user the transport admitted the message for.
        """
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            return _error(None, PARSE_ERROR, f"Cannot parse the message: {exc}")

        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, "Expected a JSON object.")

        return self.handle(message, who)

    def handle(
        self, message: Mapping[str, Any], who: str = ""
    ) -> dict[str, Any] | None:
        """Dispatch one decoded message for *who*."""
        method = message.get("method")
        request_id = message.get("id")

        # A message with no id is a notification, which takes no reply.
        if request_id is None:
            log.debug("Notification: %s", printable(str(method)))
            return None

        try:
            result = self._dispatch(str(method), message.get("params") or {}, who)
        except _MethodNotFound:
            return _error(request_id, METHOD_NOT_FOUND, f"Unknown method: {method}")
        except Exception as exc:
            log.exception("Failed to handle %s", method)
            return _error(request_id, INTERNAL_ERROR, str(exc))

        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    # ------------------------------------------------------------------
    # Methods
    # ------------------------------------------------------------------

    def _dispatch(
        self, method: str, params: Mapping[str, Any], who: str = ""
    ) -> dict[str, Any]:
        if method == "initialize":
            return self._initialize(params)
        if method == "tools/list":
            return {"tools": [tool.describe() for tool in self._tools.values()]}
        if method == "tools/call":
            return self._call(params, who)
        if method == "ping":
            return {}
        raise _MethodNotFound

    def _initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Agree a protocol revision and announce what this server offers."""
        asked = params.get("protocolVersion")
        version = asked if asked in SUPPORTED_VERSIONS else DEFAULT_VERSION
        log.info(
            "Client asked for protocol %s, replying with %s",
            printable(str(asked)),
            version,
        )
        reply: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self._name, "version": self._version},
        }
        # A host gives the instructions to its model, which reads them
        # before it calls a tool.
        if self._instructions:
            reply["instructions"] = self._instructions
        if self._meta:
            reply["_meta"] = self._meta
        return reply

    def _call(self, params: Mapping[str, Any], who: str = "") -> dict[str, Any]:
        """Run one tool and wrap whatever it returns as text content.

        Report a tool failure through ``isError`` rather than a JSON-RPC
        error, so the host can show the reason to the model. Write who
        called which tool to the audit log, and never the arguments.
        """
        name = params.get("name")
        tool = self._tools.get(str(name))
        if who:
            # Name only a tool the server has. A name the client made up
            # could hold a line break that forges a line of the log.
            called = name if tool is not None else "an unknown tool"
            audit.info("%s calls %s", printable(who), called)
        if tool is None:
            return _tool_error(f"Unknown tool: {name}")

        try:
            text = tool.handler(params.get("arguments") or {})
        except Exception as exc:
            log.exception("Tool %s failed", name)
            return _tool_error(str(exc))

        result: dict[str, Any] = {
            "content": [{"type": "text", "text": str(text)}],
            "isError": False,
        }
        if isinstance(text, Reply):
            result["_meta"] = text.meta
        return result


class _MethodNotFound(Exception):
    """Raise for a JSON-RPC method this server does not implement."""


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    """Build a JSON-RPC error reply."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _tool_error(message: str) -> dict[str, Any]:
    """Build a failed tool result."""
    return {"content": [{"type": "text", "text": message}], "isError": True}

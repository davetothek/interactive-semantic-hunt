"""The messages that each client of an ish server sends, over any transport.

A client over HTTP and a client of the daemon open a session the same way, and
number each request. How a message travels, and what an error means, is the
business of each client.
"""

from importlib.metadata import version
from typing import Any

PROTOCOL_VERSION = "2025-06-18"

INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
"""What a client sends after the reply to ``initialize``. It takes no reply."""


def opening() -> dict[str, Any]:
    """Return the parameters of ``initialize``, the first request of a session."""
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {
            "name": "ish",
            "version": version("interactive-semantic-hunt"),
        },
    }


def request_of(number: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Return the request *number*, which gets a reply with that number."""
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}

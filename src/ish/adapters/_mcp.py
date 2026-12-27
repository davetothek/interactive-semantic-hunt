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


def installed_version() -> str:
    """Return the version of the ish on the disk.

    Return ``unknown`` for a source tree with no install, and while a tool writes
    the install. Python then raises an error that depends on its version.
    """
    try:
        return version("interactive-semantic-hunt") or "unknown"
    except Exception:  # noqa: BLE001 - see above
        return "unknown"


VERSION = installed_version()
"""The version of ish that this program gives of itself.

Read it once, at the import. A later update changes the disk and not this program.
"""


def opening() -> dict[str, Any]:
    """Return the parameters of ``initialize``, the first request of a session."""
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "ish", "version": VERSION},
    }


def request_of(number: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Return the request *number*, which gets a reply with that number."""
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}

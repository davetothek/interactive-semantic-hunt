"""Call the tools of an ish MCP server over HTTP.

A run that reads the chunks of a server needs a few tool calls and
nothing else. The client speaks the JSON-RPC that the server serves over
HTTP: it opens the session with ``initialize``, calls the tool, and
returns the text the tool answered with. It uses the standard library
only, as the Ollama adapter does, so the run loads no client package.
"""

import http.client
import json
import urllib.error
import urllib.request
from importlib.metadata import version
from typing import Any
from urllib.parse import urlsplit

from ish.adapters._http import (
    MAX_REPLY_BYTES,
    REDIRECTS,
    NotJson,
    TooLarge,
    decoded,
    open_without_redirects,
    read_within,
)
from ish.application.ports.chunk_source import ChunkSourceError

PROTOCOL_VERSION = "2025-06-18"

# A search answers in well under a second. A server that opens a large
# index for its first call takes longer, so give it a minute.
TIMEOUT_SECONDS = 60.0

# How long the body of one reply may take to arrive. An ish server sends a
# reply for at most 30 s, so on a direct link the server is the first to
# stop. A file of 4 MiB then needs about 1.2 Mbit/s as plain text, and
# about 8 Mbit/s at its longest, 28 MiB as JSON. A reverse proxy that
# keeps the reply takes it from the server at once. The client then has
# this time, and the longest file needs about 400 kbit/s.
REPLY_SECONDS = 600.0


class RemoteClient:
    """Call the tools of one MCP server, behind one bearer token."""

    def __init__(
        self,
        url: str,
        token: str,
        token_variable: str,
        timeout: float = TIMEOUT_SECONDS,
        *,
        login: bool = False,
    ) -> None:
        """Talk to the server at *url*.

        *token_variable* is the environment variable a token comes from.
        An error about the token names it, and never shows the token.
        With *login*, the token is the login token of ``ish remote login``,
        and a refusal says to sign in again.
        Raise ``ChunkSourceError`` for a URL that is not http or https,
        for a URL that holds a user name or a password, and for an
        empty token.
        """
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            # An address with an `@` can hold a password. Do not show it.
            shown = "The URL of the server" if "@" in url else repr(url)
            raise ChunkSourceError(f"{shown} is not an http or https URL.")
        if "@" in parts.netloc:
            # Each error and the usage line name the server. A password
            # in the address would reach a log, so refuse it unseen.
            raise ChunkSourceError(
                "The URL of the server holds a user name or a password. "
                f"Give the URL alone. The token goes in {token_variable}."
            )
        if not token:
            raise ChunkSourceError(
                f"Set {token_variable} to the token of {url}, or run: ish remote login"
            )
        self._url = url
        self.host = parts.netloc
        self._token = token
        self._token_variable = token_variable
        self._login = login
        self._timeout = timeout
        self._last_id = 0
        self._open = False
        # What the server called its version when the session opened.
        self.server_version = ""
        # The arguments each tool of the server takes, once asked for.
        self._arguments: dict[str, set[str]] | None = None

    def call(self, tool: str, arguments: dict[str, Any]) -> str:
        """Return the text that *tool* answers with, as ``answer()`` reads it."""
        return self.answer(tool, arguments)[0]

    def answer(
        self, tool: str, arguments: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """Return the text that *tool* answers with, and the ``_meta`` beside it.

        The ``_meta`` is empty when the server sends none. Raise
        ``ChunkSourceError`` when the server cannot be reached, refuses
        the token, or reports that the tool failed.
        """
        self._start()
        result = self._request("tools/call", {"name": tool, "arguments": arguments})
        text = "".join(
            str(item.get("text", ""))
            for item in result.get("content", [])
            if item.get("type") == "text"
        )
        if result.get("isError"):
            raise ChunkSourceError(text or f"The {tool} tool failed on {self._url}.")
        meta = result.get("_meta")
        return text, meta if isinstance(meta, dict) else {}

    def require(self, tool: str, argument: str) -> None:
        """Raise ``ChunkSourceError`` when *tool* of the server lacks *argument*.

        A server ignores an argument it does not know, so a filter it
        cannot apply would give results that it did not narrow. A server
        of an older release can also lack the tool itself. Ask the
        server for its tools once a session, and only when a call needs
        a tool or an argument that an older release lacks.
        """
        self._start()
        if self._arguments is None:
            listed = self._request("tools/list", {}).get("tools", [])
            self._arguments = {
                str(entry.get("name")): set(
                    entry.get("inputSchema", {}).get("properties", {})
                )
                for entry in listed
                if isinstance(entry, dict)
            }
        release = self.server_version or "an older release"
        if tool not in self._arguments:
            raise ChunkSourceError(
                f"{self.host} runs ish {release}, which has no {tool} tool. "
                "Update ish on the server."
            )
        if argument not in self._arguments[tool]:
            raise ChunkSourceError(
                f"{self.host} runs ish {release}, which cannot filter "
                f"{tool} by {argument}. Update ish on the server."
            )

    def _start(self) -> None:
        """Open the session with ``initialize``, once."""
        if not self._open:
            opened = self._request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {
                        "name": "ish",
                        "version": version("interactive-semantic-hunt"),
                    },
                },
            )
            info = opened.get("serverInfo")
            if isinstance(info, dict):
                self.server_version = str(info.get("version") or "")
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self._open = True

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return its result."""
        self._last_id += 1
        reply = self._post(
            {"jsonrpc": "2.0", "id": self._last_id, "method": method, "params": params}
        )
        if not isinstance(reply, dict):
            raise ChunkSourceError(f"{self._url} sent no reply to {method}.")
        if "error" in reply:
            message = reply["error"].get("message", "unknown error")
            raise ChunkSourceError(f"{self._url} refused {method}: {message}")
        return reply.get("result") or {}

    def _post(self, message: dict[str, Any]) -> Any:
        """Post *message* and return the JSON reply, or None for an empty one."""
        request = urllib.request.Request(
            self._url,
            data=json.dumps(message).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        try:
            with open_without_redirects(request, self._timeout) as response:
                body = read_within(response, MAX_REPLY_BYTES, REPLY_SECONDS)
        except TooLarge as exc:
            raise ChunkSourceError(f"{self._url}: {exc}") from exc
        except urllib.error.HTTPError as exc:
            if exc.code in REDIRECTS:
                raise ChunkSourceError(
                    f"{self._url} answered with a redirect. ish follows no "
                    "redirect, so the token goes to no other address. Give the "
                    "URL the server answers on."
                ) from exc
            if exc.code == 401 and self._login:
                raise ChunkSourceError(
                    f"{self._url} refused your login. Run: ish remote login"
                ) from exc
            if exc.code == 401:
                raise ChunkSourceError(
                    f"{self._url} refused the token in {self._token_variable}."
                ) from exc
            raise ChunkSourceError(f"{self._url} answered HTTP {exc.code}.") from exc
        except (OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise ChunkSourceError(f"Cannot reach {self._url}: {reason}") from exc
        if not body:
            return None
        try:
            return decoded(body)
        except NotJson as exc:
            raise ChunkSourceError(f"{self._url} did not answer with JSON.") from exc

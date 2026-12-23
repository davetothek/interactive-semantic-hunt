"""Keep the server of ``ish gui`` to its own window.

The loopback address keeps other machines out, but not the pages that a
browser of this machine shows. A browser names the page that asks in two
headers. ``Host`` is the address the page used to reach the server.
``Origin`` is the page that sent the request, when the browser sends it.
NiceGUI accepts each value of both, for its pages and for its socket.
"""

from collections.abc import Iterable
from typing import Any


class OwnWindowOnly:
    """Refuse each request and each socket that the window did not send."""

    def __init__(self, app: Any, *, port: int) -> None:
        """Wrap *app*, the server that listens on *port* of the loopback address."""
        self.app = app
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        self.hosts = {host.encode() for host in hosts}
        self.origins = {f"http://{host}".encode() for host in hosts}
        self.refusal = f"This server answers only http://{hosts[0]}.\n".encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """Pass on what the window sent, and refuse the rest with a 403."""
        if scope["type"] == "lifespan" or self._own(scope["headers"]):
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            # A close before the accept makes the server answer 403.
            await send({"type": "websocket.close", "code": 1008})
        else:
            headers = [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(self.refusal)).encode()),
            ]
            await send(
                {"type": "http.response.start", "status": 403, "headers": headers}
            )
            await send({"type": "http.response.body", "body": self.refusal})

    def _own(self, headers: Iterable[tuple[bytes, bytes]]) -> bool:
        """Return True when *headers* name this window and no other page.

        A browser sends no ``Origin`` when the person opens the address,
        so a request with none passes.
        """
        named = [(name.lower(), value.lower()) for name, value in headers]
        hosts = [value for name, value in named if name == b"host"]
        origins = {value for name, value in named if name == b"origin"}
        return len(hosts) == 1 and hosts[0] in self.hosts and origins <= self.origins

"""Keep the server of ``ish gui`` to its own window.

The loopback address keeps other machines out, but not the pages that a
browser of this machine shows. A browser tells what asks in three
headers. ``Host`` is the address that the request uses to reach the
server. ``Origin`` is the page that sent the request, which a browser
leaves out of most requests with GET. ``Sec-Fetch-Site`` tells whether
that page is of the same server. NiceGUI accepts each value of each, for
its pages and for its socket.
"""

from collections.abc import Iterable
from typing import Any

from ish.interfaces.gui.address import HOST, address

# The relations of a request that the window or the person sends: from a
# page of the same server, and from no page. A page on another port of this
# machine is ``same-site``, so that value is not one of them.
_OWN_SITES = (b"same-origin", b"none")


class OwnWindowOnly:
    """Refuse each request and each socket that the window did not send."""

    def __init__(self, app: Any, *, port: int) -> None:
        """Wrap *app*, the server that listens on *port* of the loopback address."""
        self.app = app
        names = (HOST, "localhost")
        self.hosts = {f"{name}:{port}".encode() for name in names}
        self.origins = {address(port, name).encode() for name in names}
        self.refusal = f"This server answers only {address(port)}.\n".encode()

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
        so a request with none passes. A program that is no browser, or an
        old one, sends no ``Sec-Fetch-Site``, so that passes too.
        """
        named = [(name.lower(), value.lower()) for name, value in headers]
        hosts = [value for name, value in named if name == b"host"]
        origins = {value for name, value in named if name == b"origin"}
        sites = [value for name, value in named if name == b"sec-fetch-site"]
        return (
            len(hosts) == 1
            and hosts[0] in self.hosts
            and origins <= self.origins
            and (not sites or (len(sites) == 1 and sites[0] in _OWN_SITES))
        )

"""Send one JSON request over HTTP with the standard library.

An adapter that reaches a service over HTTP sends a JSON body and reads
a JSON reply, and the ways that can fail are the same for every service.
``post_json`` raises one exception for each, and the adapter writes the
message its reader needs: which service, and what to do.

The HTTP client costs 20 ms to import, which a search never pays, so the
imports run inside the call.
"""

import socket
import threading
import time
from collections.abc import Callable
from typing import Any


class HttpFailure(Exception):
    """A request that brought back no usable reply."""


class Timeout(HttpFailure):
    """The service did not answer in time."""


class Refused(HttpFailure):
    """The service answered with an error status."""

    def __init__(self, code: int, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class Unreachable(HttpFailure):
    """No connection reached the service."""

    def __init__(self, reason: object) -> None:
        super().__init__(str(reason))
        self.reason = reason


class NotJson(HttpFailure):
    """The service answered with a body that is not JSON."""


def post_json(
    url: str,
    payload: object,
    *,
    timeout: float,
    headers: dict[str, str] | None = None,
) -> dict:
    """Post *payload* as JSON to *url* and return the decoded reply.

    Raise ``Timeout``, ``Refused``, ``Unreachable``, or ``NotJson``. Each
    carries the error it stands for as its cause.
    """
    import json
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except TimeoutError as exc:
        raise Timeout(str(exc)) from exc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace").strip()
        raise Refused(exc.code, detail) from exc
    except urllib.error.URLError as exc:
        raise Unreachable(exc.reason) from exc
    except json.JSONDecodeError as exc:
        raise NotJson(str(exc)) from exc


# The status codes of a redirect.
REDIRECTS = (301, 302, 303, 307, 308)

# How long an address of a host is used before it is looked up again.
# On one server, every lookup of a Bitbucket host waited 5 to 8 s for an
# IPv6 answer that never came, and a request looked the host up again.
# One file of a git source cost 16 lookups, 88 s of 107 s.
ADDRESS_SECONDS = 600.0

Lookup = Callable[[str, int], list[Any]]


class Addresses:
    """Remember the addresses of each host, so a request skips the lookup.

    Look a host up once, and use what came back for ``ADDRESS_SECONDS``.
    Forget a host when no address of it takes a connection, so the next
    request looks it up again.
    """

    def __init__(
        self,
        lookup: Lookup | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lookup = lookup or (
            lambda host, port: socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        )
        self._clock = clock
        self._found: dict[tuple[str, int], tuple[float, list[Any]]] = {}
        self._lock = threading.Lock()

    def connect(
        self,
        address: tuple[str, int],
        timeout: object = None,
        source_address: tuple[str, int] | None = None,
        **_more: Any,
    ) -> socket.socket:
        """Return a socket connected to *address*, as ``socket.create_connection``.

        Raise ``OSError`` when no address of the host takes a connection.
        """
        host, port = address
        key = (host, int(port))
        with self._lock:
            held = self._found.get(key)
        now = self._clock()
        if held is None or now - held[0] > ADDRESS_SECONDS:
            held = (now, self._lookup(host, int(port)))
            with self._lock:
                self._found[key] = held
        failure: OSError = OSError(f"{host} has no address")
        for family, kind, protocol, _name, place in held[1]:
            sock = socket.socket(family, kind, protocol)
            try:
                # http.client passes a marker object for "no timeout".
                if isinstance(timeout, int | float):
                    sock.settimeout(timeout)
                if source_address is not None:
                    sock.bind(source_address)
                sock.connect(place)
            except OSError as exc:
                sock.close()
                failure = exc
                continue
            return sock
        with self._lock:
            self._found.pop(key, None)
        raise failure


ADDRESSES = Addresses()
"""The addresses every request of this process shares."""


def open_without_redirects(request: Any, timeout: float) -> Any:
    """Open *request* and return the response. Follow no redirect.

    A redirect sends the request again, with its headers, to an address
    that the server chose. A request that carries a token or a password
    must reach only the address the user gave, so a redirect comes back
    as an ``HTTPError`` with its status. The default handler of https
    checks the certificate of the server.

    A plain http request goes to no proxy. A proxy of the environment
    would read the token or the password in the clear, and a password
    goes over plain http only to this machine. An https request may use
    a proxy, which then carries the TLS of the server unread.
    """
    import http.client
    import urllib.request

    class _Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    # Connect through the addresses the process remembers. The TLS of
    # https still names the host, so its certificate is checked as before.
    class _Plain(http.client.HTTPConnection):
        def __init__(self, *args: Any, **named: Any) -> None:
            super().__init__(*args, **named)
            self._create_connection = ADDRESSES.connect

    class _Secure(http.client.HTTPSConnection):
        def __init__(self, *args: Any, **named: Any) -> None:
            super().__init__(*args, **named)
            self._create_connection = ADDRESSES.connect

    class _OpenPlain(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(_Plain, req)

    class _OpenSecure(urllib.request.HTTPSHandler):
        def https_open(self, req):
            # With no context, the connection checks the certificate.
            return self.do_open(_Secure, req)

    handlers: list[Any] = [_Stay, _OpenPlain, _OpenSecure]
    if request.type == "http":
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)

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
    """No connection reached the service, or what answered broke HTTP."""

    def __init__(self, reason: object) -> None:
        super().__init__(str(reason))
        self.reason = reason


class NotJson(HttpFailure):
    """The service answered with a body that is not JSON."""


class TooLarge(NotJson):
    """The service answered with a body over the bound, so no part is decoded."""

    def __init__(self, most: int) -> None:
        super().__init__(f"The reply is longer than {most:,} bytes.")


# The most bytes of one reply. A file of 4 MiB takes at most 28 MiB, 200
# sources with the longest chunks about 38 MB, and the text listing of an
# index about 500 bytes a chunk, so this holds about 270,000 chunks.
MAX_REPLY_BYTES = 128 * 1024 * 1024

# The most bytes of the body of an error status.
MAX_ERROR_BYTES = 64 * 1024

# The most bytes to take from the connection at a time.
_READ_BYTES = 64 * 1024


def read_within(
    response: Any,
    most: int,
    seconds: float,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """Return the body of *response*, of at most *most* bytes.

    The timeout of a request limits one read, so a body that arrives a
    byte at a time never meets it. Give the whole body *seconds*.
    Raise TooLarge for a longer body, TimeoutError for a slower
    one, and ConnectionError when the connection ends in the body.

    The clock is read after each part of the body. The headers, the size
    lines of a reply in chunks, and its trailers are no part of the body,
    so only the timeout of the request limits each read of those.
    """
    import http.client

    end = clock() + seconds
    body = bytearray()
    try:
        # read1() waits for one packet, not for all the bytes asked for.
        while part := response.read1(min(_READ_BYTES, most + 1 - len(body))):
            body += part
            if len(body) > most:
                raise TooLarge(most)
            if clock() > end:
                raise TimeoutError(f"The reply did not arrive within {seconds:g} s.")
    except http.client.HTTPException as exc:
        raise ConnectionError("The connection ended in the reply.") from exc
    # http.client counts down the bytes that Content-Length promised, and
    # read1() reports no error when the connection ends before them.
    if getattr(response, "length", None):
        raise ConnectionError("The connection ended in the reply.")
    return bytes(body)


def read_error(error: Any, seconds: float) -> bytes:
    """Return the body of the error status *error*, or no bytes.

    The status says what failed, so a body that does not arrive, or that
    is longer than MAX_ERROR_BYTES, raises nothing.
    """
    try:
        return read_within(error, MAX_ERROR_BYTES, seconds)
    except (OSError, TooLarge):
        return b""


def decoded(body: bytes) -> Any:
    """Return the JSON of *body*. Raise NotJson.

    The parser gives a RecursionError for a value that nests too deep.
    """
    import json

    try:
        return json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise NotJson(str(exc)) from exc


def post_json(
    url: str,
    payload: object,
    *,
    timeout: float,
    headers: dict[str, str] | None = None,
) -> dict:
    """Post *payload* as JSON to *url* and return the decoded reply.

    The body of the reply gets *timeout* seconds in all. Raise
    ``Timeout``, ``Refused``, ``Unreachable``, or ``NotJson``. Each that
    stands for another error carries it as its cause.
    """
    import http.client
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
            body = read_within(response, MAX_REPLY_BYTES, timeout)
    except TimeoutError as exc:
        raise Timeout(str(exc)) from exc
    except urllib.error.HTTPError as exc:
        detail = read_error(exc, timeout).decode("utf-8", "replace").strip()
        raise Refused(exc.code, detail) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise Unreachable(getattr(exc, "reason", exc)) from exc
    return decoded(body)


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

    Raise ``OSError`` when no reply comes, and ``http.client.HTTPException``
    for a reply that breaks HTTP, such as one of more than 100 headers.
    A caller handles both.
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

"""Send one JSON request over HTTP with the standard library.

An adapter that reaches a service over HTTP sends a JSON body and reads
a JSON reply, and the ways that can fail are the same for every service.
``post_json`` raises one exception for each, and the adapter writes the
message its reader needs: which service, and what to do.

The HTTP client costs 20 ms to import, which a search never pays, so the
imports run inside the call.
"""

import contextlib
import functools
import io
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from ish.domain.stop import Stop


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


class _TimedReader(io.RawIOBase):
    """Read one answer from its socket, and end each read at a deadline.

    http.client reads the status line, the headers, the size lines of a
    body in chunks, and the trailers one line at a time. The timeout of
    the socket limits one packet, so a line that arrives a byte at a
    time never meets it. Every byte of the answer comes through this
    reader, so the deadline counts each of those lines too.
    """

    def __init__(self, sock: socket.socket, raw: io.RawIOBase) -> None:
        self._sock = sock
        self._raw = raw
        # The timeout of the request, which each packet gets.
        self._step: Any = sock.gettimeout()
        self.give(self._step)

    def give(self, seconds: float) -> None:
        """Give the reads from now on *seconds* in all."""
        self._seconds = seconds
        self._end = time.monotonic() + seconds

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        """Read one packet into *buffer*. Raise TimeoutError at the deadline."""
        self._sock.settimeout(min(self._step, self._left()))
        try:
            return self._raw.readinto(buffer)
        except TimeoutError:
            # Name the deadline when it is the cause.
            self._left()
            raise
        finally:
            # A TLS handshake in a tunnel, and the next request of a kept
            # connection, use the timeout of the request.
            self._sock.settimeout(self._step)

    def close(self) -> None:
        self._raw.close()
        super().close()

    def _left(self) -> float:
        """Return the seconds before the deadline. Raise TimeoutError for none."""
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"The reply did not arrive within {self._seconds:g} s.")
        return left


def _timed_response(sock: socket.socket, *args: Any, **named: Any) -> Any:
    """Return the answer that *sock* brings, with a deadline for its head.

    http.client makes the answer after it sends the request. The head,
    with each interim answer before it, gets the timeout of the request.
    ``read_within()`` then gives the body its own time.
    """
    import http.client

    response: Any = http.client.HTTPResponse(sock, *args, **named)
    response.timed = _TimedReader(sock, response.fp.detach())
    response.fp = io.BufferedReader(response.timed)
    return response


class Sockets:
    """The sockets of one request, which another thread can end.

    A socket belongs to the connection that made it, which closes it, and
    the TLS of https takes it over. So hold a copy of each. A shutdown of
    the copy ends the connection itself, also while it waits for a reply.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: list[socket.socket] = []
        self._ended = False

    def take(self, sock: socket.socket) -> None:
        """Hold *sock*, which connects next. Raise OSError after ``end()``."""
        with self._lock:
            if self._ended:
                raise ConnectionAbortedError("The request ended before it connected.")
            self._held.append(sock.dup())

    def end(self) -> None:
        """End each connection, and let the request open no other."""
        with self._lock:
            self._ended = True
            for each in self._held:
                # The server can be first, and a socket can still connect.
                with contextlib.suppress(OSError):
                    each.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        """Close each copy, after the request."""
        with self._lock:
            for each in self._held:
                each.close()
            self._held.clear()


def set_up(connection: Any, sockets: Sockets | None = None) -> None:
    """Make *connection*, of http.client, connect and read as each one of ish does.

    Connect through the addresses that the process remembers. The TLS of
    https still names the host, so its certificate is checked. Read each
    answer to a deadline. With *sockets*, hold each socket there.
    """
    connect: Any = ADDRESSES.connect
    if sockets is not None:
        connect = functools.partial(connect, take=sockets.take)
    connection._create_connection = connect
    connection.response_class = _timed_response


def read_within(
    response: Any,
    most: int,
    seconds: float,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """Return the body of *response*, of at most *most* bytes.

    The timeout of a request limits one read, so a body that arrives a
    byte at a time never meets it. Give the whole body *seconds*, with
    the size lines and the trailers of a body in chunks. An answer that
    did not come through ``set_up()`` has no reader that keeps the
    deadline, so read the clock after each part of the body too.
    Raise TooLarge for a longer body, TimeoutError for a slower
    one, and ConnectionError when the connection ends in the body.
    """
    import http.client

    timed = getattr(response, "timed", None)
    if timed is not None:
        timed.give(seconds)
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
    stop: Stop | None = None,
) -> dict:
    """Post *payload* as JSON to *url* and return the decoded reply.

    The head of the reply gets *timeout* seconds in all, and so does its
    body. Raise ``Timeout``, ``Refused``, ``Unreachable``, or ``NotJson``.
    Each that stands for another error carries it as its cause.

    A person ends the request through *stop*. That closes its connection,
    also while the service works on the reply, and raises ``Stopped``.
    """
    if stop is None:
        return _posted(url, payload, timeout, headers or {}, None)
    sockets = Sockets()
    try:
        with stop.ends(sockets.end):
            return _posted(url, payload, timeout, headers or {}, sockets)
    finally:
        sockets.close()


def _posted(
    url: str,
    payload: object,
    timeout: float,
    headers: dict[str, str],
    sockets: Sockets | None,
) -> dict:
    """Send the request of ``post_json()``, with each socket held in *sockets*."""
    import http.client
    import json
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
    )
    more = {} if sockets is None else {"sockets": sockets}
    try:
        with open_request(request, timeout, **more) as response:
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
        *,
        take: Callable[[socket.socket], None] | None = None,
        **_more: Any,
    ) -> socket.socket:
        """Return a socket connected to *address*, as ``socket.create_connection``.

        Give each socket to *take* before it connects. Raise ``OSError``
        when no address of the host takes a connection.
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
                if take is not None:
                    take(sock)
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


def _handlers(sockets: Sockets | None = None) -> list[Any]:
    """Return the handlers of http and https that use ``set_up()``.

    With *sockets*, each connection holds its socket there.
    """
    import http.client
    import urllib.request

    class _Plain(http.client.HTTPConnection):
        def __init__(self, *args: Any, **named: Any) -> None:
            super().__init__(*args, **named)
            set_up(self, sockets)

    class _Secure(http.client.HTTPSConnection):
        def __init__(self, *args: Any, **named: Any) -> None:
            super().__init__(*args, **named)
            set_up(self, sockets)

    class _OpenPlain(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(_Plain, req)

    class _OpenSecure(urllib.request.HTTPSHandler):
        def https_open(self, req):
            # With no context, the connection checks the certificate.
            return self.do_open(_Secure, req)

    return [_OpenPlain, _OpenSecure]


@functools.cache
def _opener() -> Any:
    """Return the opener of ``open_request()``.

    Each new opener reads the certificates of the machine, 4 ms, so keep
    one for the process, as ``urlopen()`` does.
    """
    import urllib.request

    return urllib.request.build_opener(*_handlers())


def open_request(
    request: Any, timeout: float, *, sockets: Sockets | None = None
) -> Any:
    """Open *request* and return the response, as ``urlopen()`` of urllib.

    Follow a redirect, and use the proxy of the environment. Send a
    token or a password that only one address may get through
    ``open_without_redirects()``. Both give the head of the answer
    *timeout* in all, and raise the same errors. With *sockets*, hold
    there each socket that the request opens, so another thread can end it.
    """
    if sockets is None:
        return _opener().open(request, timeout=timeout)
    import urllib.request

    opener = urllib.request.build_opener(*_handlers(sockets))
    return opener.open(request, timeout=timeout)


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

    The head of the answer gets *timeout* in all. Read the body with
    ``read_within()``, which gives it its own time.

    Raise ``OSError`` when no reply comes, and ``http.client.HTTPException``
    for a reply that breaks HTTP, such as one of more than 100 headers.
    A caller handles both.
    """
    import urllib.request

    class _Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    handlers: list[Any] = [_Stay, *_handlers()]
    if request.type == "http":
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)

"""Keep the connections to a server open across requests.

urllib opens a new connection for each request, and each request over
https makes a new TLS handshake. On one server, 21 s of 45 s of fetches
went to the connection and the handshake, about 1 s for each of 44
requests. ``Connections`` keeps a connection open after its answer, so
the next request to the same origin uses it again.

A request through a proxy of the environment goes through urllib, which
reads the proxy settings. A request that is not http or https goes
through urllib too.
"""

import http.client
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from io import BytesIO
from typing import Any
from urllib.parse import urlsplit

from ish.adapters import _http
from ish.adapters._http import open_without_redirects

# Open a request with a timeout, and return its answer of at most a number
# of bytes. Raise ``_http.TooLarge`` for a longer one. A request with its own
# time for the body gives it as ``body_seconds``.
Fallback = Callable[..., bytes]
# Make a connection that is not open yet, from a scheme, a host, a port,
# and a timeout.
Connect = Callable[[str, str, int, float], http.client.HTTPConnection]
# Run an action after a number of seconds, on another thread.
Schedule = Callable[[float, Callable[[], None]], None]
Origin = tuple[str, str, int]

# How long a connection stays open with no request. A server closes an
# idle connection after some time, and a closed one holds a socket here.
IDLE_SECONDS = 30.0
# The most idle connections kept for one origin. A question and the
# warm-up send at most two requests at one time.
MOST_IDLE = 4
# How long the body of one answer may take. The largest one, of 1 GB,
# arrives in this time at 5 Mbit/s. The head of the answer has the timeout
# of the request.
BODY_SECONDS = 1800.0
# How long the body of an error status may take. It is short, and only its
# end tells whether the connection is free.
ERROR_SECONDS = 60.0
_PORTS = {"http": 80, "https": 443}


class _Plain(http.client.HTTPConnection):
    def __init__(self, *args: Any, **named: Any) -> None:
        super().__init__(*args, **named)
        _http.set_up(self)


class _Secure(http.client.HTTPSConnection):
    def __init__(self, *args: Any, **named: Any) -> None:
        # With no context, the connection checks the certificate of the host.
        super().__init__(*args, **named)
        _http.set_up(self)


def _connect(
    scheme: str, host: str, port: int, timeout: float
) -> http.client.HTTPConnection:
    """Return a connection to *host*, through the addresses the process remembers."""
    kind = _Secure if scheme == "https" else _Plain
    return kind(host, port, timeout=timeout)


def _later(seconds: float, action: Callable[[], None]) -> None:
    """Run *action* after *seconds* on a daemon thread, so it never holds the exit."""
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.start()


def _proxied(scheme: str, netloc: str) -> bool:
    """Return True when urllib sends a request to *netloc* through a proxy.

    A plain http request goes to no proxy, as ``open_without_redirects``
    keeps it. An https request uses the proxy of the environment, unless
    the bypass list names the host.
    """
    return (
        scheme == "https"
        and "https" in urllib.request.getproxies()
        and not urllib.request.proxy_bypass(netloc)
    )


class Connections:
    """Send each request on a kept connection to its origin, or on a new one.

    Each connection serves one request at a time: a request takes it out
    of the pool and puts it back after the whole answer is read. A lock
    keeps the pool, and no request runs under it.
    """

    def __init__(
        self,
        fallback: Fallback,
        *,
        connect: Connect = _connect,
        clock: Callable[[], float] = time.monotonic,
        schedule: Schedule = _later,
        proxied: Callable[[str, str], bool] = _proxied,
    ) -> None:
        self._fallback = fallback
        self._connect = connect
        self._clock = clock
        self._schedule = schedule
        self._proxied = proxied
        # The idle connections of each origin, the oldest first, each
        # with the time it went back to the pool.
        self._idle: dict[Origin, list[tuple[float, http.client.HTTPConnection]]] = {}
        self._sweeping = False
        self._lock = threading.Lock()

    def __call__(
        self,
        request: urllib.request.Request,
        timeout: float,
        limit: int,
        *,
        body_seconds: float | None = None,
    ) -> bytes:
        """Return the body of the answer to *request*, of at most *limit* bytes.

        Raise ``_http.TooLarge`` for a longer body. Raise
        ``urllib.error.HTTPError`` for a status that is not 2xx, with its
        headers and a body to read. Follow no redirect. The body has
        ``body_seconds`` to arrive, or ``BODY_SECONDS`` with no value.
        """
        parts = urlsplit(request.full_url)
        try:
            port = parts.port
        except ValueError:
            return self._through_urllib(request, timeout, limit, body_seconds)
        if (
            parts.scheme not in _PORTS
            or not parts.hostname
            or parts.username is not None
            or self._proxied(parts.scheme, parts.netloc)
        ):
            return self._through_urllib(request, timeout, limit, body_seconds)
        origin = (parts.scheme, parts.hostname, port or _PORTS[parts.scheme])
        kept = self._take(origin)
        if kept is not None:
            try:
                response = _ask(kept, request, timeout)
            except (ConnectionResetError, BrokenPipeError):
                # The server closed the kept connection while it was idle.
                # RemoteDisconnected is a ConnectionResetError. Each request
                # of a file source only reads, such as a GET, or a POST of
                # upload-pack or of a batch of Git LFS. None changes the
                # server, so send it again on a new connection, once.
                pass
            else:
                return self._answer(
                    origin, kept, response, request, limit, body_seconds
                )
        connection = self._connect(*origin, timeout)
        response = _ask(connection, request, timeout)
        return self._answer(origin, connection, response, request, limit, body_seconds)

    def _through_urllib(
        self,
        request: urllib.request.Request,
        timeout: float,
        limit: int,
        body_seconds: float | None,
    ) -> bytes:
        """Send *request* through the fallback, with the time of its body."""
        own = {} if body_seconds is None else {"body_seconds": body_seconds}
        return self._fallback(request, timeout, limit, **own)

    def forget(self) -> None:
        """Drop every idle connection and the lock, in the child of a fork.

        The child shares each socket with its parent, so a request of the
        child on a kept connection would break the TLS of the parent. The
        child closes no connection, because a close of a TLS connection
        can send a message on the socket of the parent. A lock that
        another thread held at the fork stays held in the child, so the
        child gets a new lock.
        """
        self._lock = threading.Lock()
        self._idle = {}
        self._sweeping = False

    def _answer(
        self,
        origin: Origin,
        connection: http.client.HTTPConnection,
        response: http.client.HTTPResponse,
        request: urllib.request.Request,
        limit: int,
        body_seconds: float | None,
    ) -> bytes:
        """Read the body of *response*, and keep *connection* when it is free again."""
        ok = 200 <= response.status < 300
        try:
            if ok:
                seconds = BODY_SECONDS if body_seconds is None else body_seconds
                data = _http.read_within(response, limit, seconds)
            else:
                data = _http.read_error(response, ERROR_SECONDS)
        except BaseException:
            response.close()
            connection.close()
            raise
        # A connection is free only after the whole answer is read, and
        # only while the server keeps it open. An answer that is read to its
        # length has no byte left, but can still be open.
        whole = response.isclosed() or response.length == 0
        response.close()
        if whole and connection.sock is not None:
            self._put(origin, connection)
        else:
            connection.close()
        if not ok:
            raise urllib.error.HTTPError(
                request.full_url,
                response.status,
                response.reason,
                response.headers,
                BytesIO(data),
            )
        return data

    def _take(self, origin: Origin) -> http.client.HTTPConnection | None:
        """Return the newest idle connection to *origin*, or None."""
        self._expire()
        with self._lock:
            kept = self._idle.get(origin)
            if not kept:
                return None
            return kept.pop()[1]

    def _put(self, origin: Origin, connection: http.client.HTTPConnection) -> None:
        """Keep *connection* for the next request to *origin*, or close it."""
        with self._lock:
            kept = self._idle.setdefault(origin, [])
            full = len(kept) >= MOST_IDLE
            if not full:
                kept.append((self._clock(), connection))
            start = not full and not self._sweeping
            self._sweeping = self._sweeping or start
        if full:
            connection.close()
        if start:
            self._schedule(IDLE_SECONDS, self._sweep)

    def _sweep(self) -> None:
        """Close the old idle connections, and look again while any stay."""
        self._expire()
        with self._lock:
            self._sweeping = any(self._idle.values())
            again = self._sweeping
        if again:
            self._schedule(IDLE_SECONDS, self._sweep)

    def _expire(self) -> None:
        """Close each connection that was idle for ``IDLE_SECONDS`` or more."""
        now = self._clock()
        old: list[http.client.HTTPConnection] = []
        with self._lock:
            for origin, kept in list(self._idle.items()):
                fresh = [
                    (since, each) for since, each in kept if now - since < IDLE_SECONDS
                ]
                old += [each for since, each in kept if now - since >= IDLE_SECONDS]
                if fresh:
                    self._idle[origin] = fresh
                else:
                    del self._idle[origin]
        for each in old:
            each.close()


def _ask(
    connection: http.client.HTTPConnection,
    request: urllib.request.Request,
    timeout: float,
) -> http.client.HTTPResponse:
    """Send *request* on *connection*, and return the answer with its body unread.

    Close *connection* when the request fails.
    """
    connection.timeout = timeout
    try:
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
        connection.request(
            request.get_method(),
            request.selector,
            request.data,
            dict(request.header_items()),
        )
        return connection.getresponse()
    except BaseException:
        connection.close()
        raise


def _open(
    request: urllib.request.Request,
    timeout: float,
    limit: int,
    *,
    body_seconds: float | None = None,
) -> bytes:
    with open_without_redirects(request, timeout) as answer:
        seconds = BODY_SECONDS if body_seconds is None else body_seconds
        return _http.read_within(answer, limit, seconds)


# The connections that every source of this process shares, by origin.
CONNECTIONS = Connections(_open)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=CONNECTIONS.forget)

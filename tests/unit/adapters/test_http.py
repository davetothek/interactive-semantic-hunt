"""Test the one JSON request every HTTP adapter sends."""

import http.client
import io
import json
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from typing import cast

import pytest

from ish.adapters import _http
from tests.unit.adapters.slow_server import BODIES, HEADS, LIMIT, LONG, slow_server


class _Reply(io.BytesIO):
    """A fake response of urllib."""


class _Slow(io.BytesIO):
    """A body that arrives one byte a read, 10 s after the one before."""

    def __init__(self, body: bytes) -> None:
        super().__init__(body)
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    def read1(self, size: int | None = -1) -> bytes:
        self.now += 10
        return super().read(1)


class _Socket:
    """The end of a connection that holds *raw*, the reply of a server."""

    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def makefile(self, mode: str) -> io.BytesIO:
        return io.BytesIO(self._raw)


def _response(headers: bytes, body: bytes) -> http.client.HTTPResponse:
    raw = b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n\r\n" + body
    response = http.client.HTTPResponse(cast(socket.socket, _Socket(raw)))
    response.begin()
    return response


# A reply of more headers than http.client reads.
MANY_HEADERS = b"HTTP/1.1 200 OK\r\n" + b"X-More: 1\r\n" * 101 + b"\r\n{}"


@contextmanager
def replying(*parts: bytes) -> Iterator[tuple[str, list[int]]]:
    """Send *parts* as the whole reply to each request, on this machine.

    Give the address of the server, and the size of each part it sent. The
    server stops when the client closes the connection.
    """
    sent: list[int] = []

    class Answer(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                for part in parts:
                    self.wfile.write(part)
                    sent.append(len(part))
            except OSError:
                self.close_connection = True

        do_GET = do_POST

        def log_message(self, format, *args) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", sent
    finally:
        server.shutdown()
        server.server_close()


def _serve(monkeypatch: pytest.MonkeyPatch, outcome: object) -> list:
    sent: list = []

    def answer(request, timeout):
        sent.append((request, timeout))
        if isinstance(outcome, BaseException):
            raise outcome
        return _Reply(outcome)

    monkeypatch.setattr(_http, "open_request", answer)
    return sent


class TestPostJson:
    """Send JSON, read JSON, and name each way a request fails."""

    def test_the_reply_is_decoded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent = _serve(monkeypatch, b'{"ok": true}')
        reply = _http.post_json("http://x/api", {"a": 1}, timeout=5, headers={"k": "v"})
        request, timeout = sent[0]
        assert reply == {"ok": True}
        assert json.loads(request.data) == {"a": 1}
        assert request.get_header("Content-type") == "application/json"
        assert request.get_header("K") == "v"
        assert timeout == 5

    def test_a_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _serve(monkeypatch, TimeoutError("slow"))
        with pytest.raises(_http.Timeout) as caught:
            _http.post_json("http://x", {}, timeout=1)
        assert isinstance(caught.value.__cause__, TimeoutError)

    def test_a_refusal_keeps_its_status_and_body(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        error = urllib.error.HTTPError("u", 404, "nf", None, io.BytesIO(b" gone \n"))
        _serve(monkeypatch, error)
        with pytest.raises(_http.Refused) as caught:
            _http.post_json("http://x", {}, timeout=1)
        assert (caught.value.code, caught.value.detail) == (404, "gone")

    def test_no_connection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _serve(monkeypatch, urllib.error.URLError("no route"))
        with pytest.raises(_http.Unreachable) as caught:
            _http.post_json("http://x", {}, timeout=1)
        assert caught.value.reason == "no route"

    def test_a_reply_with_too_many_headers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("no_proxy", "*")
        with (
            replying(MANY_HEADERS) as (url, _sent),
            pytest.raises(_http.Unreachable, match="more than 100 headers"),
        ):
            _http.post_json(url, {}, timeout=5)

    def test_a_body_that_is_not_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _serve(monkeypatch, b"<html>")
        with pytest.raises(_http.NotJson):
            _http.post_json("http://x", {}, timeout=1)

    def test_every_failure_is_an_http_failure(self) -> None:
        for kind in (_http.Timeout, _http.Refused, _http.Unreachable, _http.NotJson):
            assert issubclass(kind, _http.HttpFailure)

    def test_a_reply_that_nests_too_deep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _serve(monkeypatch, b"[" * 200_000)
        with pytest.raises(_http.NotJson):
            _http.post_json("http://x", {}, timeout=1)

    def test_a_reply_that_never_ends(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(_http, "MAX_REPLY_BYTES", 20)
        _serve(monkeypatch, json.dumps("a" * 100).encode())
        with pytest.raises(_http.TooLarge):
            _http.post_json("http://x", {}, timeout=1)

    def test_a_connection_that_ends_in_the_reply(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = _response(b"Content-Length: 90", b'{"ok"')
        monkeypatch.setattr(_http, "open_request", lambda *_, **__: response)
        with pytest.raises(_http.Unreachable, match="ended in the reply"):
            _http.post_json("http://x", {}, timeout=1)

    def test_a_long_refusal_keeps_its_status(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        page = io.BytesIO(b"x" * (_http.MAX_ERROR_BYTES + 1))
        _serve(monkeypatch, urllib.error.HTTPError("u", 502, "bad", None, page))
        with pytest.raises(_http.Refused) as caught:
            _http.post_json("http://x", {}, timeout=1)
        assert (caught.value.code, caught.value.detail) == (502, "")


class TestReadWithin:
    """The body of a reply has a most in bytes and an end in time."""

    def test_a_body_at_the_bound_is_whole(self) -> None:
        assert _http.read_within(_Reply(b"hello"), 5, 1) == b"hello"

    def test_a_body_over_the_bound(self) -> None:
        body = _Reply(b"x" * 1_000_000)
        with pytest.raises(_http.TooLarge, match="longer than 5 bytes"):
            _http.read_within(body, 5, 1)
        assert body.tell() == 6

    def test_a_body_that_drips_past_the_deadline(self) -> None:
        body = _Slow(b"x" * 1_000)
        with pytest.raises(TimeoutError, match="did not arrive within 60 s"):
            _http.read_within(body, 5_000, 60, body.clock)
        assert body.tell() == 7

    def test_a_slow_body_that_meets_the_deadline(self) -> None:
        body = _Slow(b"hello")
        assert _http.read_within(body, 5_000, 60, body.clock) == b"hello"

    @pytest.mark.parametrize(
        ("headers", "body"),
        [
            (b"Content-Length: 5", b"hello"),
            (b"Transfer-Encoding: chunked", b"2\r\nhe\r\n3\r\nllo\r\n0\r\n\r\n"),
            (b"Connection: close", b"hello"),
        ],
    )
    def test_each_way_a_body_ends(self, headers: bytes, body: bytes) -> None:
        assert _http.read_within(_response(headers, body), 9, 1) == b"hello"

    @pytest.mark.parametrize(
        ("headers", "body"),
        [
            (b"Content-Length: 9", b"hello"),
            (b"Transfer-Encoding: chunked", b"9\r\nhello"),
        ],
    )
    def test_a_body_that_breaks_off(self, headers: bytes, body: bytes) -> None:
        with pytest.raises(ConnectionError, match="ended in the reply"):
            _http.read_within(_response(headers, body), 9, 1)

    def test_a_chunk_of_a_negative_size(self) -> None:
        """A chunk of size -1 makes ``read()`` take all that the server sends.

        A version of ``http.client`` can refuse such a size. The reply then
        ends there, with the error of a connection that ends.
        """
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n-1\r\n"
        stream = [b"x" * 1_000_000] * 64
        with replying(head, *stream) as (url, sent):
            request = urllib.request.Request(url)
            with (
                _http.open_without_redirects(request, 10) as response,
                pytest.raises((_http.TooLarge, ConnectionError)) as refused,
            ):
                _http.read_within(response, 100_000, 10)
        said = {
            _http.TooLarge: "The reply is longer than 100,000 bytes.",
            ConnectionError: "The connection ended in the reply.",
        }
        assert str(refused.value) == said[refused.type]
        # The buffers of the connection hold a few parts that no one read.
        assert len(sent) < len(stream) / 2


class TestASlowPartOfAnAnswer:
    """The clock was read only between the parts of a body.

    The socket limits one packet, so a server that sent the status line,
    a header, a size line, or a trailer a byte at a time held the
    refresh until the server stopped.
    """

    @pytest.mark.parametrize("part", HEADS)
    def test_the_head_ends_at_the_timeout_of_the_request(self, part: str) -> None:
        with slow_server(*HEADS[part]) as url:
            request = urllib.request.Request(url)
            with pytest.raises(TimeoutError, match=f"within {LIMIT:g} s"):
                _http.open_without_redirects(request, LIMIT)

    @pytest.mark.parametrize("part", HEADS)
    def test_the_head_of_a_reply_in_json_ends_at_the_timeout(
        self, part: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("no_proxy", "*")
        with (
            slow_server(*HEADS[part]) as url,
            pytest.raises(_http.Timeout, match=f"within {LIMIT:g} s"),
        ):
            _http.post_json(url, {}, timeout=LIMIT)

    @pytest.mark.parametrize("part", BODIES)
    def test_the_body_ends_at_its_own_limit(self, part: str) -> None:
        with slow_server(*BODIES[part]) as url:
            request = urllib.request.Request(url)
            with (
                _http.open_without_redirects(request, LONG) as response,
                pytest.raises(TimeoutError, match=f"within {LIMIT:g} s"),
            ):
                _http.read_within(response, 1000, LIMIT)

    def test_the_answer_of_a_proxy_ends_at_the_timeout(self, monkeypatch) -> None:
        with slow_server(*HEADS["status line"]) as url:
            monkeypatch.setenv("https_proxy", url)
            monkeypatch.delenv("no_proxy", raising=False)
            monkeypatch.delenv("NO_PROXY", raising=False)
            request = urllib.request.Request("https://git.example.invalid/")
            with pytest.raises(urllib.error.URLError, match=f"within {LIMIT:g} s"):
                _http.open_without_redirects(request, LIMIT)


class TestTheTimeOfAnAnswer:
    """The head and the body of an answer each have a deadline."""

    HEAD = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n"

    @pytest.fixture
    def ends(self):
        near, far = socket.socketpair()
        with near, far:
            yield near, far

    def test_the_body_gets_its_own_time(self, ends, monkeypatch) -> None:
        near, far = ends
        now = [0.0]
        monkeypatch.setattr(_http, "time", SimpleNamespace(monotonic=lambda: now[0]))
        near.settimeout(10)
        response = _http._timed_response(near)
        far.sendall(self.HEAD)
        response.begin()
        now[0] = 1000.0
        far.sendall(b"ok")
        with response:
            assert _http.read_within(response, 2, 5.0) == b"ok"

    @pytest.mark.parametrize(
        ("step", "seconds", "message"),
        [(0.05, LONG, "timed out"), (LONG, 0.05, "within 0.05 s")],
        ids=["the request", "the body"],
    )
    def test_the_first_limit_ends_a_silent_body(
        self, ends, step: float, seconds: float, message: str
    ) -> None:
        near, far = ends
        near.settimeout(step)
        response = _http._timed_response(near)
        far.sendall(self.HEAD)
        response.begin()
        with response, pytest.raises(TimeoutError, match=message):
            _http.read_within(response, 2, seconds)
        # The next request on this connection has its whole timeout.
        assert near.gettimeout() == step


class TestOpenRequest:
    """A request with no secret of a server goes where urllib sends it."""

    OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"

    @pytest.fixture(autouse=True)
    def new_opener(self) -> Iterator[None]:
        """Read the proxy of the environment again, here and in the next test."""
        _http._opener.cache_clear()
        yield
        _http._opener.cache_clear()

    def test_a_redirect_is_followed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("no_proxy", "*")
        with replying(self.OK) as (there, _sent):
            moved = f"HTTP/1.1 302 Found\r\nLocation: {there}\r\n\r\n".encode()
            with (
                replying(moved) as (here, _sent),
                _http.open_request(urllib.request.Request(here), LONG) as response,
            ):
                assert _http.read_within(response, 2, LONG) == b"ok"

    def test_the_proxy_of_the_environment_gets_the_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        with replying(self.OK) as (proxy, _sent):
            monkeypatch.setenv("http_proxy", proxy)
            request = urllib.request.Request("http://model.invalid/")
            with _http.open_request(request, LONG) as response:
                assert _http.read_within(response, 2, LONG) == b"ok"


class TestNoRedirect:
    """A request with a token reaches the address the user gave, and no other."""

    def test_a_redirect_comes_back_and_the_other_address_gets_nothing(self) -> None:
        import threading
        import urllib.error
        import urllib.request
        from http.server import BaseHTTPRequestHandler, HTTPServer

        from ish.adapters._http import open_without_redirects

        reached: list[str | None] = []

        class Other(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                reached.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args) -> None:
                return None

        other = HTTPServer(("127.0.0.1", 0), Other)
        target = f"http://127.0.0.1:{other.server_address[1]}/mcp"

        class Moved(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.send_response(307)
                self.send_header("Location", target)
                self.end_headers()

            def log_message(self, format, *args) -> None:
                return None

        moved = HTTPServer(("127.0.0.1", 0), Moved)
        servers = [other, moved]
        threads = [
            threading.Thread(target=s.serve_forever, daemon=True) for s in servers
        ]
        for thread in threads:
            thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{moved.server_address[1]}/mcp",
                data=b"{}",
                headers={"Authorization": "Bearer test-token-EXAMPLE"},
            )
            with pytest.raises(urllib.error.HTTPError) as refused:
                open_without_redirects(request, 10)
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()
        assert refused.value.code == 307
        assert reached == []


class TestNoProxyForPlainHttp:
    """A proxy of the environment never reads a plain http request."""

    def test_plain_http_goes_straight_to_the_server(self, monkeypatch) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        from ish.adapters._http import open_without_redirects

        seen: dict[str, list[str]] = {"server": [], "proxy": []}

        def handler(name: str):
            class Recorded(BaseHTTPRequestHandler):
                def do_POST(self) -> None:
                    seen[name].append(self.path)
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")

                def log_message(self, format, *args) -> None:
                    return None

            return Recorded

        server = HTTPServer(("127.0.0.1", 0), handler("server"))
        proxy = HTTPServer(("127.0.0.1", 0), handler("proxy"))
        threads = [
            threading.Thread(target=s.serve_forever, daemon=True)
            for s in (server, proxy)
        ]
        for thread in threads:
            thread.start()
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy.server_address[1]}")
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_address[1]}/login",
                data=b'{"password": "hunter2-EXAMPLE"}',
            )
            with open_without_redirects(request, 10) as response:
                assert response.read() == b"{}"
        finally:
            for each in (server, proxy):
                each.shutdown()
                each.server_close()
        assert seen == {"server": ["/login"], "proxy": []}


class _Server:
    """A plain http server on this machine that answers each GET with ok."""

    def __init__(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Answer(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, format, *args) -> None:
                return None

        self.http = HTTPServer(("127.0.0.1", 0), Answer)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def _local(port: int) -> list:
    import socket

    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]


class TestAHostIsLookedUpOncePerRequestRun:
    """Each request looked its host up again.

    On one server every lookup of the Bitbucket host waited 5 to 8 s for
    an IPv6 answer that never came. One file of a git source cost 16
    lookups, 88 s of 107 s, and a chat gave up before the answer.
    """

    def test_two_requests_share_one_lookup(self, monkeypatch) -> None:
        server = _Server()
        asked: list[tuple[str, int]] = []

        def lookup(host: str, port: int) -> list:
            asked.append((host, port))
            return _local(server.port)

        monkeypatch.setattr(_http, "ADDRESSES", _http.Addresses(lookup))
        try:
            for _ in range(2):
                request = urllib.request.Request(f"http://git.invalid:{server.port}/x")
                with _http.open_without_redirects(request, 10) as response:
                    assert response.read() == b"ok"
        finally:
            server.close()
        assert asked == [("git.invalid", server.port)]

    def test_https_connects_through_the_same_addresses(self, monkeypatch) -> None:
        server = _Server()
        asked: list[str] = []

        def lookup(host: str, port: int) -> list:
            asked.append(host)
            return _local(server.port)

        monkeypatch.setattr(_http, "ADDRESSES", _http.Addresses(lookup))
        try:
            request = urllib.request.Request(f"https://git.invalid:{server.port}/x")
            # The server speaks no TLS, so the handshake fails after the connect.
            with pytest.raises(urllib.error.URLError):
                _http.open_without_redirects(request, 10)
        finally:
            server.close()
        assert asked == ["git.invalid"]


class TestAddresses:
    def test_an_address_is_looked_up_again_when_it_is_old(self) -> None:
        server = _Server()
        now = [0.0]
        asked: list[str] = []

        def lookup(host: str, port: int) -> list:
            asked.append(host)
            return _local(server.port)

        addresses = _http.Addresses(lookup, clock=lambda: now[0])
        try:
            addresses.connect(("git.invalid", server.port), 5).close()
            now[0] = _http.ADDRESS_SECONDS - 1
            addresses.connect(("git.invalid", server.port), 5).close()
            now[0] = _http.ADDRESS_SECONDS + 1
            addresses.connect(("git.invalid", server.port), 5).close()
        finally:
            server.close()
        assert asked == ["git.invalid", "git.invalid"]

    def test_the_next_address_is_tried_when_one_refuses(self) -> None:
        server = _Server()
        closed = _Server()
        closed.close()
        addresses = _http.Addresses(
            lambda host, port: _local(closed.port) + _local(server.port)
        )
        try:
            sock = addresses.connect(
                ("git.invalid", 80), source_address=("127.0.0.1", 0)
            )
            assert sock.getpeername()[1] == server.port
            sock.close()
        finally:
            server.close()

    def test_a_host_no_address_of_which_answers_is_forgotten(self) -> None:
        closed = _Server()
        closed.close()
        asked: list[str] = []

        def lookup(host: str, port: int) -> list:
            asked.append(host)
            return _local(closed.port)

        addresses = _http.Addresses(lookup)
        for _ in range(2):
            with pytest.raises(OSError):
                addresses.connect(("git.invalid", 80), 5)
        assert asked == ["git.invalid", "git.invalid"]

    def test_a_host_with_no_address_names_itself(self) -> None:
        with pytest.raises(OSError, match="git.invalid has no address"):
            _http.Addresses(lambda host, port: []).connect(("git.invalid", 80))

    def test_the_default_lookup_asks_the_system(self, monkeypatch) -> None:
        import socket

        asked: list[tuple] = []

        def system(host, port, family, kind):
            asked.append((host, port, family, kind))
            return []

        monkeypatch.setattr(socket, "getaddrinfo", system)
        with pytest.raises(OSError):
            _http.Addresses().connect(("git.invalid", 443))
        assert asked == [("git.invalid", 443, 0, socket.SOCK_STREAM)]

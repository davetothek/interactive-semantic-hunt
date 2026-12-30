"""Test the connections that the file sources keep open across requests."""

import http.client
import io
import os
import threading
import urllib.error
import urllib.request
import warnings
from collections.abc import Callable
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from ish.adapters import _http
from ish.adapters.file_source import _connections as pool
from ish.adapters.file_source._connections import Connections
from ish.adapters.file_source.git import _transport as transport
from tests.unit.adapters.slow_server import (
    BODIES,
    HEADS,
    LIMIT,
    LONG,
    send_slowly,
    slow_server,
)

URL = "https://git.example.invalid/hw/specs.git/info/refs"


class FakeResponse:
    """An answer with a body that a read takes a part of, or all of."""

    def __init__(
        self,
        body: bytes = b"answer",
        status: int = 200,
        *,
        stays_open: bool = True,
        headers: Message | None = None,
        broken: Exception | None = None,
        missing: int | None = None,
    ) -> None:
        self.status = status
        self.reason = "Reason"
        self.headers = headers or Message()
        self._body = io.BytesIO(body)
        self._stays_open = stays_open
        self._broken = broken
        # The bytes of the declared length that did not come, as http.client
        # counts them.
        self.length = missing
        self.closed = False

    def read1(self, amount: int) -> bytes:
        if self._broken is not None:
            raise self._broken
        return self._body.read(amount)

    def isclosed(self) -> bool:
        return self._body.tell() == len(self._body.getvalue())

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    """A connection that records each request and answers from a list."""

    def __init__(self, name: str, *answers: FakeResponse | Exception) -> None:
        self.name = name
        self.answers = list(answers)
        self.sent: list[tuple[str, str, bytes | None, dict[str, str]]] = []
        self.sock: FakeSocket | None = None
        self.timeout: float | None = None
        self.closed = False

    def request(
        self, method: str, selector: str, body: bytes | None, headers: dict[str, str]
    ) -> None:
        self.sent.append((method, selector, body, headers))
        if self.sock is None:
            self.sock = FakeSocket()

    def getresponse(self) -> FakeResponse:
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if not answer._stays_open:
            self.sock = None
        return answer

    def close(self) -> None:
        self.closed = True
        self.sock = None


class FakeSocket:
    def __init__(self) -> None:
        self.timeouts: list[float] = []

    def settimeout(self, seconds: float) -> None:
        self.timeouts.append(seconds)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Scheduled:
    """Record each scheduled action, to run it when a test says so."""

    def __init__(self) -> None:
        self.actions: list[tuple[float, Callable[[], None]]] = []

    def __call__(self, seconds: float, action: Callable[[], None]) -> None:
        self.actions.append((seconds, action))


class Fallback:
    def __init__(self) -> None:
        self.requests: list[tuple[str, float, int]] = []

    def __call__(
        self, request: urllib.request.Request, timeout: float, limit: int
    ) -> bytes:
        self.requests.append((request.full_url, timeout, limit))
        return b"through urllib"


def made(
    *connections: FakeConnection,
    proxied: bool = False,
    clock: Clock | None = None,
    schedule: Scheduled | None = None,
) -> tuple[Connections, list[tuple[str, str, int, float]], Fallback]:
    """Return a pool that makes the given connections in turn, and its records."""
    asked: list[tuple[str, str, int, float]] = []
    queue = list(connections)

    def connect(scheme: str, host: str, port: int, timeout: float) -> FakeConnection:
        asked.append((scheme, host, port, timeout))
        return queue.pop(0)

    fallback = Fallback()
    connections_ = Connections(
        fallback,
        connect=connect,
        clock=clock or Clock(),
        schedule=schedule or Scheduled(),
        proxied=lambda scheme, netloc: proxied,
    )
    return connections_, asked, fallback


def get(url: str = URL, **headers: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers=headers)


class TestAConnectionIsKept:
    """Each request opened a new connection and a new TLS handshake.

    On one server, 21 s of 45 s of fetches went to the connection and
    the handshake, about 1 s for each of 44 requests.
    """

    def test_two_requests_share_one_connection(self) -> None:
        first = FakeConnection("first", FakeResponse(b"one"), FakeResponse(b"two"))
        connections, asked, _ = made(first)
        assert connections(get(), 5, 100) == b"one"
        assert connections(get(URL + "?service=x"), 7, 100) == b"two"
        assert asked == [("https", "git.example.invalid", 443, 5)]
        assert [selector for _, selector, _, _ in first.sent] == [
            "/hw/specs.git/info/refs",
            "/hw/specs.git/info/refs?service=x",
        ]
        assert first.timeout == 7
        assert first.sock is not None and first.sock.timeouts == [7]

    def test_the_request_keeps_its_method_body_and_headers(self) -> None:
        first = FakeConnection("first", FakeResponse())
        connections, _, _ = made(first)
        request = urllib.request.Request(
            "http://127.0.0.1:8080/r/git-upload-pack",
            data=b"body",
            headers={"User-Agent": transport.AGENT, "Git-Protocol": "version=2"},
        )
        connections(request, 5, 100)
        assert first.sent == [
            (
                "POST",
                "/r/git-upload-pack",
                b"body",
                {"User-agent": transport.AGENT, "Git-protocol": "version=2"},
            )
        ]

    def test_each_origin_has_its_own_connection(self) -> None:
        first = FakeConnection("first", FakeResponse())
        second = FakeConnection("second", FakeResponse())
        connections, asked, _ = made(first, second)
        connections(get(), 5, 100)
        connections(get("https://media.example.invalid:8443/o"), 5, 100)
        assert [port for _, _, port, _ in asked] == [443, 8443]

    def test_an_answer_past_its_limit_closes_its_connection(self) -> None:
        first = FakeConnection("first", FakeResponse(b"content"))
        second = FakeConnection("second", FakeResponse(b"more"))
        connections, asked, _ = made(first, second)
        with pytest.raises(_http.TooLarge):
            connections(get(), 5, 3)
        assert first.closed
        assert connections(get(), 5, 100) == b"more"
        assert len(asked) == 2

    def test_a_connection_the_server_closes_is_not_kept(self) -> None:
        first = FakeConnection("first", FakeResponse(stays_open=False))
        second = FakeConnection("second", FakeResponse())
        connections, asked, _ = made(first, second)
        connections(get(), 5, 100)
        connections(get(), 5, 100)
        assert len(asked) == 2

    def test_a_body_that_breaks_off_closes_its_connection(self) -> None:
        broken = http.client.IncompleteRead(b"")
        first = FakeConnection("first", FakeResponse(broken=broken))
        connections, _, _ = made(first)
        with pytest.raises(ConnectionError):
            connections(get(), 5, 100)
        assert first.closed

    def test_a_body_shorter_than_its_length_closes_its_connection(self) -> None:
        """A read of a number of bytes gives such a body with no error."""
        first = FakeConnection("first", FakeResponse(b"half", missing=4))
        connections, _, _ = made(first)
        with pytest.raises(ConnectionError):
            connections(get(), 5, 100)
        assert first.closed

    def test_an_answer_read_to_its_length_keeps_its_connection(self) -> None:
        """Python 3.12 leaves such an answer open, and it has no byte left."""
        whole = FakeResponse(b"whole", missing=0)
        whole.isclosed = lambda: False
        first = FakeConnection("first", whole, FakeResponse(b"next"))
        connections, asked, _ = made(first)
        assert connections(get(), 5, 100) == b"whole"
        assert whole.closed
        assert connections(get(), 5, 100) == b"next"
        assert len(asked) == 1

    def test_at_most_a_few_idle_connections_stay_for_one_origin(self) -> None:
        connections, _, _ = made()
        made_ = [FakeConnection(str(n)) for n in range(pool.MOST_IDLE + 1)]
        origin = ("https", "git.example.invalid", 443)
        for each in made_:
            connections._put(origin, each)
        assert not any(each.closed for each in made_[:-1])
        assert made_[-1].closed


class TestAnErrorStatus:
    """The redirect and the sign-in logic read the status, the headers, and the body."""

    def test_a_status_that_is_not_2xx_raises_an_http_error(self) -> None:
        headers = Message()
        headers["Location"] = "https://other.example.invalid/o"
        first = FakeConnection("first", FakeResponse(b"moved", 302, headers=headers))
        connections, _, _ = made(first)
        with pytest.raises(urllib.error.HTTPError) as caught:
            connections(get(), 5, 100)
        error = caught.value
        assert error.code == 302
        assert error.reason == "Reason"
        assert error.headers.get("Location") == "https://other.example.invalid/o"
        assert error.read() == b"moved"
        error.close()
        assert not first.closed

    def test_the_connection_of_an_error_is_kept(self) -> None:
        first = FakeConnection("first", FakeResponse(b"", 401), FakeResponse(b"ok"))
        connections, asked, _ = made(first)
        with pytest.raises(urllib.error.HTTPError):
            connections(get(), 5, 100)
        assert connections(get(), 5, 100) == b"ok"
        assert len(asked) == 1

    def test_a_long_error_body_closes_its_connection(self) -> None:
        body = b"x" * (_http.MAX_ERROR_BYTES + 2)
        first = FakeConnection("first", FakeResponse(body, 500))
        connections, _, _ = made(first)
        with pytest.raises(urllib.error.HTTPError) as caught:
            connections(get(), 5, 100)
        assert caught.value.read() == b""
        assert first.closed


class TestAClosedConnectionIsSentAgainOnce:
    """A server closes an idle connection, and the next request on it fails."""

    @pytest.mark.parametrize(
        "lost",
        [
            http.client.RemoteDisconnected("closed"),
            BrokenPipeError(),
            ConnectionResetError(),
        ],
    )
    def test_a_kept_connection_that_fails_is_replaced(self, lost) -> None:
        first = FakeConnection("first", FakeResponse(b"one"), lost)
        second = FakeConnection("second", FakeResponse(b"two"))
        connections, asked, _ = made(first, second)
        connections(get(), 5, 100)
        assert connections(get(), 5, 100) == b"two"
        assert first.closed
        assert len(asked) == 2
        assert len(second.sent) == 1

    def test_a_new_connection_that_fails_is_not_sent_again(self) -> None:
        first = FakeConnection("first", http.client.RemoteDisconnected("closed"))
        connections, asked, _ = made(first)
        with pytest.raises(http.client.RemoteDisconnected):
            connections(get(), 5, 100)
        assert first.closed
        assert len(asked) == 1

    def test_the_second_failure_is_raised(self) -> None:
        first = FakeConnection("first", FakeResponse(), ConnectionResetError())
        second = FakeConnection("second", ConnectionResetError())
        connections, asked, _ = made(first, second)
        connections(get(), 5, 100)
        with pytest.raises(ConnectionResetError):
            connections(get(), 5, 100)
        assert len(asked) == 2

    def test_another_failure_is_not_sent_again(self) -> None:
        first = FakeConnection("first", FakeResponse(), TimeoutError("slow"))
        connections, asked, _ = made(first)
        connections(get(), 5, 100)
        with pytest.raises(TimeoutError):
            connections(get(), 5, 100)
        assert first.closed
        assert len(asked) == 1


class TestTwoThreads:
    """A question and the warm-up send requests to one source at one time."""

    def test_two_requests_in_flight_never_share_a_connection(self) -> None:
        both = threading.Barrier(2, timeout=5)

        class Waits(FakeConnection):
            def getresponse(self) -> FakeResponse:
                both.wait()
                return super().getresponse()

        first = Waits("first", FakeResponse(b"a"), FakeResponse(b"c"))
        second = Waits("second", FakeResponse(b"b"), FakeResponse(b"d"))
        connections, asked, _ = made(first, second)
        answers: list[bytes] = []

        def ask() -> None:
            answers.append(connections(get(), 5, 100))

        threads = [threading.Thread(target=ask) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        assert sorted(answers) == [b"a", b"b"]
        assert len(asked) == 2
        assert len(first.sent) == len(second.sent) == 1
        threads = [threading.Thread(target=ask) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        assert sorted(answers) == [b"a", b"b", b"c", b"d"]
        assert len(asked) == 2


class TestIdleConnectionsExpire:
    """A long-lived server must not hold the sockets of closed connections."""

    def test_an_old_connection_is_closed_before_a_request(self) -> None:
        clock = Clock()
        first = FakeConnection("first", FakeResponse())
        second = FakeConnection("second", FakeResponse())
        connections, asked, _ = made(first, second, clock=clock)
        connections(get(), 5, 100)
        clock.now += pool.IDLE_SECONDS
        connections(get(), 5, 100)
        assert first.closed
        assert len(asked) == 2

    def test_a_young_connection_is_used(self) -> None:
        clock = Clock()
        first = FakeConnection("first", FakeResponse(), FakeResponse())
        connections, asked, _ = made(first, clock=clock)
        connections(get(), 5, 100)
        clock.now += pool.IDLE_SECONDS - 1
        connections(get(), 5, 100)
        assert len(asked) == 1

    def test_a_sweep_closes_idle_connections_with_no_request(self) -> None:
        clock = Clock()
        schedule = Scheduled()
        first = FakeConnection("first", FakeResponse())
        second = FakeConnection("second", FakeResponse())
        connections, _, _ = made(first, second, clock=clock, schedule=schedule)
        connections(get(), 5, 100)
        clock.now += 10
        connections(get("https://media.example.invalid/o"), 5, 100)
        assert [seconds for seconds, _ in schedule.actions] == [pool.IDLE_SECONDS]
        clock.now += pool.IDLE_SECONDS - 10
        schedule.actions.pop(0)[1]()
        assert first.closed and not second.closed
        assert len(schedule.actions) == 1
        clock.now += pool.IDLE_SECONDS
        schedule.actions.pop(0)[1]()
        assert second.closed
        assert schedule.actions == []

    def test_a_request_after_the_sweep_stopped_starts_it_again(self) -> None:
        clock = Clock()
        schedule = Scheduled()
        first = FakeConnection("first", FakeResponse())
        second = FakeConnection("second", FakeResponse())
        connections, _, _ = made(first, second, clock=clock, schedule=schedule)
        connections(get(), 5, 100)
        clock.now += pool.IDLE_SECONDS
        schedule.actions.pop(0)[1]()
        assert schedule.actions == []
        connections(get(), 5, 100)
        assert len(schedule.actions) == 1

    def test_the_default_schedule_runs_the_action_on_a_daemon_thread(self) -> None:
        ran = threading.Event()
        daemon: list[bool] = []

        def action() -> None:
            daemon.append(threading.current_thread().daemon)
            ran.set()

        pool._later(0, action)
        assert ran.wait(5)
        assert daemon == [True]


class TestUrllibStillServes:
    """urllib reads the proxy of the environment, and http.client does not."""

    def test_a_proxied_request_goes_through_urllib(self) -> None:
        connections, asked, fallback = made(proxied=True)
        assert connections(get(), 5, 9) == b"through urllib"
        assert fallback.requests == [(URL, 5, 9)]
        assert asked == []

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/hostname",
            "https://user@git.example.invalid/r",
            "https://git.example.invalid:x/r",
            "https:///r",
        ],
    )
    def test_an_address_the_pool_does_not_serve_goes_through_urllib(self, url) -> None:
        connections, asked, fallback = made()
        assert connections(get(url), 5, 100) == b"through urllib"
        assert asked == []

    def test_https_uses_the_proxy_of_the_environment(self, monkeypatch) -> None:
        monkeypatch.setenv("https_proxy", "http://proxy.example.invalid:3128")
        monkeypatch.delenv("HTTPS_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)
        assert pool._proxied("https", "git.example.invalid")

    def test_the_bypass_list_skips_the_proxy(self, monkeypatch) -> None:
        monkeypatch.setenv("https_proxy", "http://proxy.example.invalid:3128")
        monkeypatch.setenv("no_proxy", "git.example.invalid")
        monkeypatch.delenv("NO_PROXY", raising=False)
        assert not pool._proxied("https", "git.example.invalid")

    def test_no_proxy_in_the_environment_uses_the_pool(self, monkeypatch) -> None:
        for name in ("https_proxy", "HTTPS_PROXY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
        assert not pool._proxied("https", "git.example.invalid")

    def test_plain_http_never_uses_a_proxy(self, monkeypatch) -> None:
        monkeypatch.setenv("http_proxy", "http://proxy.example.invalid:3128")
        assert not pool._proxied("http", "git.example.invalid")

    def test_the_opener_reads_a_url(self, tmp_path: Path) -> None:
        page = tmp_path / "page"
        page.write_bytes(b"content")
        request = urllib.request.Request(page.as_uri())
        assert pool._open(request, 5, 7) == b"content"
        with pytest.raises(_http.TooLarge):
            pool._open(request, 5, 6)


class TestTheConnectionsConnectThroughTheKeptAddresses:
    def test_https_checks_the_certificate_of_the_host(self) -> None:
        made_ = pool._connect("https", "git.example.invalid", 443, 5)
        assert isinstance(made_, http.client.HTTPSConnection)
        assert made_.host == "git.example.invalid"
        assert made_.timeout == 5
        assert made_._create_connection == _http.ADDRESSES.connect
        assert made_._context.check_hostname

    def test_http_is_a_plain_connection(self) -> None:
        made_ = pool._connect("http", "127.0.0.1", 8080, 5)
        assert not isinstance(made_, http.client.HTTPSConnection)
        assert made_._create_connection == _http.ADDRESSES.connect


Answer = Callable[[BaseHTTPRequestHandler], None]


def sized(body: bytes, status: int = 200, *, then_close: bool = False) -> Answer:
    """Answer with a Content-Length, and close the connection after it on request.

    A close after it sends no ``Connection: close``, so the client keeps
    the connection, as when a server closes an idle connection.
    """

    def answer(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(status)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        handler.close_connection = then_close

    return answer


def chunked(*parts: bytes) -> Answer:
    """Answer in chunks, with no Content-Length."""

    def answer(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        for part in parts:
            handler.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
        handler.wfile.write(b"0\r\n\r\n")

    return answer


def unsized(body: bytes) -> Answer:
    """Answer with no length, and close the connection to end the body."""

    def answer(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(body)
        handler.close_connection = True

    return answer


def short(body: bytes, declared: int) -> Answer:
    """Answer with fewer bytes than the header declares, then close."""

    def answer(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Length", str(declared))
        handler.end_headers()
        handler.wfile.write(body)
        handler.close_connection = True

    return answer


def slow(at_once: bytes, slowly: bytes) -> Answer:
    """Answer with raw bytes, the last of them a byte at a time."""

    def answer(handler: BaseHTTPRequestHandler) -> None:
        send_slowly(handler.connection, at_once, slowly)
        handler.close_connection = True

    return answer


class LocalServer:
    """An HTTP/1.1 server on this machine that counts the connections it accepts."""

    def __init__(self, answers: dict[str, Answer]) -> None:
        accepted: list[object] = []
        served: list[str] = []
        self.accepted = accepted
        self.served = served

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self) -> None:
                accepted.append(self.client_address)
                super().setup()

            def do_GET(self) -> None:
                served.append(self.path)
                answers[self.path](self)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                served.append(self.path)
                answers[self.path](self)

            def log_message(self, format, *args) -> None:
                return None

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.connections = Connections(
            pool._open, schedule=lambda seconds, action: None
        )

    def ask(
        self,
        path: str,
        limit: int = 1 << 20,
        body: bytes | None = None,
        body_seconds: float | None = None,
    ):
        port = self.http.server_address[1]
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", body)
        return self.connections(request, 5, limit, body_seconds=body_seconds)

    def close(self) -> None:
        for kept in self.connections._idle.values():
            for _, each in kept:
                each.close()
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def local(monkeypatch):
    """Return a function that starts a LocalServer. Close each after the test."""
    for name in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    started: list[LocalServer] = []

    def start(answers: dict[str, Answer]) -> LocalServer:
        started.append(LocalServer(answers))
        return started[-1]

    yield start
    for server in started:
        server.close()


class TestARealServer:
    """Requests to a server on this machine, read by http.client itself."""

    def test_one_connection_serves_every_request(self, local) -> None:
        answers = {f"/{n}": sized(f"/{n}".encode()) for n in range(5)}
        answers["/p"] = sized(b"gone", 404)
        answers["/last"] = sized(b"/last")
        server = local(answers)
        for n in range(5):
            assert server.ask(f"/{n}") == f"/{n}".encode()
        with pytest.raises(urllib.error.HTTPError) as caught:
            server.ask("/p", body=b"body")
        assert caught.value.code == 404
        assert caught.value.read() == b"gone"
        assert server.ask("/last") == b"/last"
        assert len(server.accepted) == 1

    def test_a_chunked_answer_keeps_its_connection(self, local) -> None:
        server = local({"/c": chunked(b"one", b"two"), "/next": sized(b"next")})
        assert server.ask("/c") == b"onetwo"
        assert server.ask("/c") == b"onetwo"
        assert server.ask("/next") == b"next"
        assert len(server.accepted) == 1

    def test_an_answer_with_no_length_closes_its_connection(self, local) -> None:
        server = local({"/u": unsized(b"to the end"), "/next": sized(b"next")})
        assert server.ask("/u") == b"to the end"
        assert server.ask("/next") == b"next"
        assert len(server.accepted) == 2

    def test_a_read_shorter_than_the_body_drops_its_connection(self, local) -> None:
        server = local({"/long": sized(b"x" * 100), "/next": sized(b"next")})
        with pytest.raises(_http.TooLarge):
            server.ask("/long", 10)
        assert server.ask("/next") == b"next"
        assert len(server.accepted) == 2

    def test_a_body_that_ends_early_fails(self, local) -> None:
        server = local({"/s": short(b"half", 8), "/next": sized(b"next")})
        with pytest.raises(ConnectionError):
            server.ask("/s")
        assert server.ask("/next") == b"next"

    def test_a_body_that_ends_early_fails_through_urllib_too(self, local) -> None:
        server = local({"/s": short(b"half", 8)})
        port = server.http.server_address[1]
        request = urllib.request.Request(f"http://127.0.0.1:{port}/s")
        with pytest.raises(ConnectionError):
            pool._open(request, 5, 100)

    def test_a_connection_the_server_closed_is_sent_again(self, local) -> None:
        server = local({"/one": sized(b"one", then_close=True), "/two": sized(b"two")})
        assert server.ask("/one") == b"one"
        assert server.ask("/two") == b"two"
        assert len(server.accepted) == 2
        assert server.served == ["/one", "/two"]


class TestASlowPartOfAnAnswer:
    """A status line, a header, a size line, or a trailer had no limit in all."""

    @staticmethod
    def ask(url: str, timeout: float) -> None:
        """Ask *url*, and check that no connection stays after the error."""
        connections = Connections(pool._open)
        with pytest.raises(TimeoutError, match=f"within {LIMIT:g} s"):
            connections(urllib.request.Request(url), timeout, 1000)
        assert connections._idle == {}

    @pytest.mark.parametrize("part", HEADS)
    def test_the_head_ends_at_the_timeout_of_the_request(self, part: str) -> None:
        with slow_server(*HEADS[part]) as url:
            self.ask(url, LIMIT)

    @pytest.mark.parametrize("part", BODIES)
    def test_the_body_ends_at_its_own_limit(self, part: str, monkeypatch) -> None:
        monkeypatch.setattr(pool, "BODY_SECONDS", LIMIT)
        with slow_server(*BODIES[part]) as url:
            self.ask(url, LONG)

    @pytest.mark.parametrize("part", BODIES)
    @pytest.mark.parametrize("proxied", [False, True], ids=["new", "urllib"])
    def test_a_request_can_set_the_limit_of_its_body(
        self, part: str, proxied: bool
    ) -> None:
        connections = Connections(pool._open, proxied=lambda scheme, netloc: proxied)
        with slow_server(*BODIES[part]) as url:
            with pytest.raises(TimeoutError, match=f"within {LIMIT:g} s"):
                connections(urllib.request.Request(url), LONG, 1000, body_seconds=LIMIT)
        assert connections._idle == {}

    @pytest.mark.parametrize("part", BODIES)
    def test_a_request_on_a_kept_connection_can_set_the_limit_of_its_body(
        self, local, part: str
    ) -> None:
        server = local({"/fast": sized(b"fast"), "/slow": slow(*BODIES[part])})
        assert server.ask("/fast") == b"fast"
        with pytest.raises(TimeoutError, match=f"within {LIMIT:g} s"):
            server.ask("/slow", body_seconds=LIMIT)
        assert server.served == ["/fast", "/slow"]
        assert len(server.accepted) == 1
        assert not any(server.connections._idle.values())

    def test_each_request_of_a_kept_connection_has_a_new_deadline(
        self, local, monkeypatch
    ) -> None:
        server = local({"/a": sized(b"a"), "/b": sized(b"b")})
        now = [0.0]
        monkeypatch.setattr(_http, "time", SimpleNamespace(monotonic=lambda: now[0]))
        assert server.ask("/a") == b"a"
        now[0] = 1000.0
        assert server.ask("/b") == b"b"
        assert len(server.accepted) == 1


class TestAForkKeepsNoConnection:
    """A child after a fork shares each socket with its parent.

    A request of the child on a kept connection would break the TLS of
    the parent, and a lock held at the fork stays held in the child.
    """

    def test_forget_drops_every_idle_connection(self) -> None:
        connections, _, _ = made()
        kept = FakeConnection("kept")
        connections._put(("https", "git.example.invalid", 443), kept)
        connections._lock.acquire()
        connections.forget()
        assert connections._idle == {}
        assert not connections._sweeping
        assert connections._lock.acquire(blocking=False)
        assert not kept.closed

    def test_the_child_of_a_fork_starts_with_no_connection(self) -> None:
        origin = ("https", "git.example.invalid", 443)
        transport.CONNECTIONS._put(origin, FakeConnection("kept"))
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                child = os.fork()
            if child == 0:
                os._exit(0 if transport.CONNECTIONS._idle == {} else 1)
            _, status = os.waitpid(child, 0)
            assert os.waitstatus_to_exitcode(status) == 0
            assert origin in transport.CONNECTIONS._idle
        finally:
            transport.CONNECTIONS.forget()

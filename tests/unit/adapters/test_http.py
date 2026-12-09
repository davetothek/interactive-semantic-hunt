"""Test the one JSON request every HTTP adapter sends."""

import io
import json
import urllib.error
import urllib.request

import pytest

from ish.adapters import _http


class _Reply:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> "_Reply":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _serve(monkeypatch: pytest.MonkeyPatch, outcome: object) -> list:
    sent: list = []

    def urlopen(request, timeout):
        sent.append((request, timeout))
        if isinstance(outcome, BaseException):
            raise outcome
        return _Reply(outcome)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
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

    def test_a_body_that_is_not_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _serve(monkeypatch, b"<html>")
        with pytest.raises(_http.NotJson):
            _http.post_json("http://x", {}, timeout=1)

    def test_every_failure_is_an_http_failure(self) -> None:
        for kind in (_http.Timeout, _http.Refused, _http.Unreachable, _http.NotJson):
            assert issubclass(kind, _http.HttpFailure)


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

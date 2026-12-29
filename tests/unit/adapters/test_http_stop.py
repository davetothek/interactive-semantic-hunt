"""Test that a person ends a request over HTTP from another thread."""

import socket
import threading

import pytest

from ish.adapters import _http
from ish.domain.stop import Stop, Stopped
from tests.unit.adapters.silent_server import PATIENCE, silent_server


class TestAStoppedRequest:
    @pytest.mark.parametrize("scheme", ["http", "https"])
    def test_the_connection_closes(self, scheme: str) -> None:
        """Over https the stop comes in the TLS handshake, before any request."""
        stop = Stop()
        raised: list[BaseException] = []

        def ask(url: str) -> None:
            try:
                _http.post_json(url, {}, timeout=PATIENCE, stop=stop)
            except Stopped as exc:
                raised.append(exc)

        with silent_server() as server:
            thread = threading.Thread(target=ask, args=(f"{scheme}://{server.place}/",))
            thread.start()
            assert server.asked.wait(PATIENCE)
            assert stop.stop()
            thread.join(PATIENCE)
            assert not thread.is_alive()
            assert server.closed.wait(PATIENCE)
        assert len(raised) == 1

    def test_a_request_that_no_one_stops_raises_its_own_error(self) -> None:
        with silent_server() as server, pytest.raises(_http.Timeout):
            _http.post_json(f"http://{server.place}/", {}, timeout=0.2, stop=Stop())


class TestSockets:
    def test_a_socket_after_the_end_does_not_connect(self) -> None:
        """A stop during the lookup of a host finds no socket to close."""
        sockets = _http.Sockets()
        sockets.end()
        addresses = _http.Addresses(
            lookup=lambda host, port: [
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", (host, port))
            ]
        )
        with silent_server() as server:
            host, _, port = server.place.partition(":")
            with pytest.raises(ConnectionAbortedError):
                addresses.connect((host, int(port)), take=sockets.take)
            assert not server.asked.is_set()

    def test_the_end_of_a_socket_that_never_connected_raises_nothing(self) -> None:
        sockets = _http.Sockets()
        with socket.socket() as made:
            sockets.take(made)
            sockets.end()
            sockets.end()
        sockets.close()

"""Test that the server of the window answers its own window alone."""

import asyncio
from typing import Any

import pytest

from ish.interfaces.gui import guard
from ish.interfaces.gui.guard import OwnWindowOnly

PORT = 8123
OWN = f"127.0.0.1:{PORT}"
LOCALHOST = f"localhost:{PORT}"


def ask(kind: str, *headers: tuple[str, str]) -> tuple[bool, list[dict]]:
    """Send a request of *kind*. Return whether it passed, and what was sent."""
    passed: list[Any] = []
    sent: list[dict] = []

    async def served(scope, receive, send) -> None:
        passed.append(scope)

    async def receive() -> dict:
        raise AssertionError("The guard reads no body.")

    async def send(message: dict) -> None:
        sent.append(message)

    scope: dict[str, Any] = {"type": kind}
    if kind != "lifespan":
        scope["headers"] = [(name.encode(), value.encode()) for name, value in headers]
    asyncio.run(OwnWindowOnly(served, port=PORT)(scope, receive, send))
    return bool(passed), sent


@pytest.mark.parametrize("kind", ["http", "websocket"])
class TestAnotherPageReachesNothing:
    """Each page that the browser shows could read and drive the window."""

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param([("host", OWN)], id="address"),
            pytest.param([("host", LOCALHOST)], id="localhost"),
            pytest.param([("host", OWN), ("origin", f"http://{OWN}")], id="origin"),
            pytest.param(
                [("host", LOCALHOST), ("origin", f"http://{LOCALHOST}")],
                id="localhost-origin",
            ),
            pytest.param(
                [("Host", LOCALHOST.upper()), ("Origin", f"HTTP://{LOCALHOST}")],
                id="upper-case",
            ),
            pytest.param([("host", OWN), ("sec-fetch-site", "none")], id="typed"),
            pytest.param(
                [("host", OWN), ("Sec-Fetch-Site", "same-origin")], id="same-origin"
            ),
        ],
    )
    def test_the_window_passes(self, kind: str, headers) -> None:
        assert ask(kind, *headers) == (True, [])

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param([], id="no-host"),
            pytest.param([("host", f"other.example:{PORT}")], id="host"),
            pytest.param([("host", "127.0.0.1")], id="no-port"),
            pytest.param([("host", "127.0.0.1:1")], id="port"),
            pytest.param([("host", f"{OWN}.other.example")], id="host-prefix"),
            pytest.param(
                [("host", OWN), ("host", f"other.example:{PORT}")], id="two-hosts"
            ),
            pytest.param(
                [("host", OWN), ("origin", "https://other.example")], id="origin"
            ),
            pytest.param([("host", OWN), ("origin", "null")], id="null-origin"),
            pytest.param(
                [("host", OWN), ("origin", "http://127.0.0.1:1")], id="origin-port"
            ),
            pytest.param(
                [("host", OWN), ("origin", f"https://{OWN}")], id="origin-scheme"
            ),
            pytest.param(
                [
                    ("host", OWN),
                    ("origin", f"http://{OWN}"),
                    ("origin", "https://other.example"),
                ],
                id="two-origins",
            ),
            # An image or a frame of another page sends no Origin.
            pytest.param(
                [("host", OWN), ("sec-fetch-site", "cross-site")], id="cross-site"
            ),
            pytest.param(
                [("host", OWN), ("sec-fetch-site", "same-site")], id="same-site"
            ),
            pytest.param([("host", OWN), ("sec-fetch-site", "")], id="empty-site"),
            pytest.param(
                [
                    ("host", OWN),
                    ("origin", f"http://{OWN}"),
                    ("sec-fetch-site", "cross-site"),
                ],
                id="cross-site-own-origin",
            ),
            pytest.param(
                [
                    ("host", OWN),
                    ("sec-fetch-site", "none"),
                    ("sec-fetch-site", "none"),
                ],
                id="two-sites",
            ),
        ],
    )
    def test_another_page_is_refused(self, kind: str, headers) -> None:
        passed, sent = ask(kind, *headers)
        assert not passed
        if kind == "websocket":
            assert sent == [{"type": "websocket.close", "code": 1008}]
        else:
            assert sent[0]["status"] == 403
            assert (
                sent[1]["body"] == b"This server answers only http://127.0.0.1:8123.\n"
            )


def test_the_start_and_the_stop_of_the_server_pass() -> None:
    assert ask("lifespan") == (True, [])


@pytest.mark.parametrize("host", [OWN, LOCALHOST])
def test_the_origin_has_the_form_of_the_address(monkeypatch, host: str) -> None:
    """The guard would refuse its own window if the two forms were different."""
    monkeypatch.setattr(
        guard, "address", lambda port, host="127.0.0.1": f"https://{host}:{port}"
    )
    assert ask("http", ("host", host), ("origin", f"https://{host}"))[0]
    assert not ask("http", ("host", host), ("origin", f"http://{host}"))[0]

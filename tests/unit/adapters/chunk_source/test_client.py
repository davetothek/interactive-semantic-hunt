"""Test the MCP client against a real HTTP server on a free port."""

import io
import itertools
import json
from collections.abc import Iterator
from email.message import Message
from functools import partial
from typing import ClassVar
from urllib.error import HTTPError

import pytest

from ish.adapters._http import read_within
from ish.adapters.chunk_source import _client as _client_module
from ish.adapters.chunk_source._client import RemoteClient
from ish.application.ports.chunk_source import ChunkSourceError, SourceTooOld
from ish.application.preview import MAX_WHOLE_BYTES
from ish.interfaces.mcp import transport
from ish.interfaces.protocol import Tool
from ish.settings import MCP_TOKEN_ENV_VAR
from tests.unit.adapters.test_http import MANY_HEADERS, replying
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running


def _echo(arguments: dict) -> str:
    return json.dumps(arguments)


def _broken(arguments: dict) -> str:
    raise ValueError("The 'question' argument is required.")


@pytest.fixture()
def running() -> Iterator[Running]:
    made = Running(
        [
            Tool("echo", "Return the arguments.", {"type": "object"}, _echo),
            Tool("broken", "Fail.", {"type": "object"}, _broken),
        ]
    )
    yield made
    made.close()


def _client(running: Running, token: str = TOKEN) -> RemoteClient:
    return RemoteClient(f"{running.url}/mcp", token, MCP_TOKEN_ENV_VAR, timeout=5)


class TestCall:
    def test_a_call_returns_the_text_of_the_tool(self, running: Running) -> None:
        text = _client(running).call("echo", {"question": "q", "brief": True})
        assert json.loads(text) == {"question": "q", "brief": True}

    def test_the_session_opens_once_before_the_first_call(
        self, running: Running
    ) -> None:
        client = _client(running)
        client.call("echo", {})
        client.call("echo", {})
        methods = [json.loads(line)["method"] for line in running.calls]
        assert methods == [
            "initialize",
            "notifications/initialized",
            "tools/call",
            "tools/call",
        ]

    def test_a_failed_tool_raises_with_its_message(self, running: Running) -> None:
        with pytest.raises(ChunkSourceError, match="question"):
            _client(running).call("broken", {})

    def test_an_unknown_tool_raises(self, running: Running) -> None:
        with pytest.raises(ChunkSourceError, match="nope"):
            _client(running).call("nope", {})


class TestRequire:
    """A server ignores an argument it does not know, so the client asks first."""

    LABELED = {"type": "object", "properties": {"label": {"type": "array"}}}

    def test_a_tool_that_takes_the_argument_passes(self) -> None:
        made = Running([Tool("echo", "Return.", self.LABELED, _echo)])
        try:
            client = _client(made)
            client.require("echo", "label")
            client.require("echo", "label")
            methods = [json.loads(line)["method"] for line in made.calls]
        finally:
            made.close()
        assert methods.count("tools/list") == 1

    def test_a_tool_that_lacks_it_is_refused_with_the_release(
        self, running: Running
    ) -> None:
        client = _client(running)
        with pytest.raises(ChunkSourceError) as refused:
            client.require("echo", "label")
        assert client.server_version
        assert str(refused.value) == (
            f"{client.host} runs ish {client.server_version}, which cannot "
            "filter echo by label. Update ish on the server."
        )

    def test_a_tool_the_server_lacks_is_refused_with_the_release(
        self, running: Running
    ) -> None:
        """A server of an older release lacks a newer tool, such as read_file."""
        client = _client(running)
        with pytest.raises(ChunkSourceError) as refused:
            client.require("nope", "file")
        assert str(refused.value) == (
            f"{client.host} runs ish {client.server_version}, which has no nope "
            "tool. Update ish on the server."
        )

    @pytest.mark.parametrize(
        "label",
        [
            {"type": "array"},
            {"type": "array", "items": {"type": "string"}},
            {"items": {"examples": ["board", "board,specs"]}},
            {"items": {"examples": "-old"}},
            {"items": {"examples": [3]}},
            {"items": "junk"},
            "junk",
        ],
    )
    def test_an_argument_with_no_example_of_the_sign_is_refused(self, label) -> None:
        """A server of 0.34.0 reads "-old" as the name of a label, with no error."""
        schema = {"type": "object", "properties": {"label": label}}
        made = Running([Tool("echo", "Return.", schema, _echo)])
        try:
            client = _client(made)
            client.require("echo", "label")
            with pytest.raises(SourceTooOld) as refused:
                client.require("echo", "label", sign="-")
        finally:
            made.close()
        assert str(refused.value) == (
            f"{client.host} runs ish {client.server_version}, which cannot leave "
            "out a label. Update ish on the server."
        )

    SIGNED: ClassVar = {
        "type": "object",
        "properties": {
            "label": {"type": "array", "items": {"examples": ["board", "-old"]}}
        },
    }

    def test_a_server_that_was_updated_is_asked_again(self) -> None:
        """A client kept the first tool list, and refused until it started again."""
        tool = Tool("echo", "Return.", self.LABELED, _echo)
        made = Running([tool])
        try:
            client = _client(made)
            with pytest.raises(SourceTooOld):
                client.require("echo", "label", sign="-")
            client.server_version = "0.34.0"
            tool.schema = self.SIGNED
            client.require("echo", "label", sign="-")
            assert client.server_version == "0"
            asked = len(made.calls)
            client.require("echo", "label", sign="-")
            assert len(made.calls) == asked
        finally:
            made.close()

    def test_a_first_refusal_asks_once(self) -> None:
        made = Running([Tool("echo", "Return.", self.LABELED, _echo)])
        try:
            with pytest.raises(SourceTooOld):
                _client(made).require("echo", "label", sign="-")
            methods = [json.loads(line)["method"] for line in made.calls]
        finally:
            made.close()
        assert methods == ["initialize", "notifications/initialized", "tools/list"]

    def test_an_example_with_the_sign_passes(self) -> None:
        label = {"type": "array", "items": {"examples": ["board", "-old"]}}
        schema = {"type": "object", "properties": {"label": label}}
        made = Running([Tool("echo", "Return.", schema, _echo)])
        try:
            _client(made).require("echo", "label", sign="-")
        finally:
            made.close()


class TestRefusal:
    @pytest.mark.parametrize(
        "url", ["ish.example.com/mcp", "ftp://host/mcp", "http://"]
    )
    def test_a_url_that_is_not_http_is_refused(self, url: str) -> None:
        with pytest.raises(ChunkSourceError, match="not an http or https URL"):
            RemoteClient(url, TOKEN, MCP_TOKEN_ENV_VAR)

    def test_the_host_names_the_server(self, running: Running) -> None:
        assert _client(running).host == running.url.removeprefix("http://")

    def test_an_at_sign_in_the_path_is_no_password(self) -> None:
        client = RemoteClient(
            "https://docs.example.invalid/@team/mcp", TOKEN, MCP_TOKEN_ENV_VAR
        )
        assert client.host == "docs.example.invalid"

    def test_no_token_is_refused_before_any_request(self, running: Running) -> None:
        with pytest.raises(ChunkSourceError, match=MCP_TOKEN_ENV_VAR):
            _client(running, token="")
        assert running.calls == []

    def test_a_wrong_token_names_the_variable(self, running: Running) -> None:
        with pytest.raises(
            ChunkSourceError, match=f"refused the token in {MCP_TOKEN_ENV_VAR}"
        ):
            _client(running, token="wrong").call("echo", {})

    def test_a_login_the_server_refuses_says_to_sign_in_again(
        self, running: Running
    ) -> None:
        client = RemoteClient(
            f"{running.url}/mcp", "wrong", MCP_TOKEN_ENV_VAR, timeout=5, login=True
        )
        with pytest.raises(ChunkSourceError) as refused:
            client.call("echo", {})
        assert str(refused.value) == (
            f"{running.url}/mcp refused your login. Run: ish remote login"
        )

    def test_another_status_names_the_code(self, running: Running) -> None:
        client = RemoteClient(
            f"{running.url}/other", TOKEN, MCP_TOKEN_ENV_VAR, timeout=5
        )
        with pytest.raises(ChunkSourceError, match="HTTP 404"):
            client.call("echo", {})

    def test_a_server_that_is_not_there_cannot_be_reached(
        self, running: Running
    ) -> None:
        url = f"{running.url}/mcp"
        running.close()
        with pytest.raises(ChunkSourceError, match="Cannot reach"):
            RemoteClient(url, TOKEN, MCP_TOKEN_ENV_VAR, timeout=5).call("echo", {})


class TestUrlWithAPassword:
    """The host and each error name the server, so its URL holds no secret.

    A URL such as ``https://user:password@host/mcp`` put the password in
    the line that names the server, and in every error of a call.
    """

    PASSWORD = "hunter2-EXAMPLE"

    @pytest.mark.parametrize(
        "url",
        [
            f"https://reader:{PASSWORD}@docs.example.invalid/mcp",
            f"https://{PASSWORD}@docs.example.invalid/mcp",
            f"ftp://reader:{PASSWORD}@docs.example.invalid/mcp",
            f"reader:{PASSWORD}@docs.example.invalid/mcp",
        ],
    )
    def test_the_url_is_refused_and_the_error_does_not_show_it(self, url: str) -> None:
        with pytest.raises(ChunkSourceError) as failure:
            RemoteClient(url, TOKEN, MCP_TOKEN_ENV_VAR)
        assert self.PASSWORD not in str(failure.value)
        assert "reader" not in str(failure.value)

    def test_the_error_says_where_the_token_goes(self) -> None:
        url = f"https://reader:{self.PASSWORD}@docs.example.invalid/mcp"
        with pytest.raises(ChunkSourceError) as failure:
            RemoteClient(url, TOKEN, MCP_TOKEN_ENV_VAR)
        assert str(failure.value) == (
            "The URL of the server holds a user name or a password. "
            f"Give the URL alone. The token goes in {MCP_TOKEN_ENV_VAR}."
        )

    def test_a_url_with_no_password_is_still_shown(self) -> None:
        with pytest.raises(ChunkSourceError) as failure:
            RemoteClient("ish.example.com/mcp", TOKEN, MCP_TOKEN_ENV_VAR)
        assert str(failure.value) == (
            "'ish.example.com/mcp' is not an http or https URL."
        )


class TestUrlWithAQuery:
    """An error named the server with its query, which can hold a token."""

    URL = "https://ish.example.com/mcp?key=EXAMPLE#EXAMPLE"

    def _message(self, monkeypatch, answer) -> str:
        monkeypatch.setattr(_client_module, "open_without_redirects", answer)
        with pytest.raises(ChunkSourceError) as failure:
            RemoteClient(self.URL, TOKEN, MCP_TOKEN_ENV_VAR).call("echo", {})
        return str(failure.value)

    @pytest.mark.parametrize("code", [302, 401, 500])
    def test_a_refused_request_shows_no_query(self, monkeypatch, code: int) -> None:
        def refused(request, timeout):
            raise HTTPError(request.full_url, code, "no", Message(), None)

        text = self._message(monkeypatch, refused)
        assert text.startswith("https://ish.example.com/mcp ")
        assert "EXAMPLE" not in text

    @pytest.mark.parametrize(
        "body", [b"", b"<html>", b"[]", b'{"error": {}}', b'{"result": {"isError": 1}}']
    )
    def test_a_bad_reply_shows_no_query(self, monkeypatch, body: bytes) -> None:
        text = self._message(monkeypatch, lambda *_: io.BytesIO(body))
        assert "https://ish.example.com/mcp" in text
        assert "EXAMPLE" not in text

    def test_a_reply_over_the_bound_shows_no_query(self, monkeypatch) -> None:
        monkeypatch.setattr(_client_module, "MAX_REPLY_BYTES", 1)
        text = self._message(monkeypatch, lambda *_: io.BytesIO(b"{}"))
        assert "EXAMPLE" not in text

    def test_a_server_that_is_not_there_shows_no_query(self, monkeypatch) -> None:
        def nobody(request, timeout):
            raise ConnectionRefusedError("refused")

        assert self._message(monkeypatch, nobody) == (
            "Cannot reach https://ish.example.com/mcp: refused"
        )

    @pytest.mark.parametrize(
        ("url", "token"), [(URL, ""), (URL.replace("https", "ftp"), TOKEN)]
    )
    def test_a_client_that_is_refused_shows_no_query(self, url, token) -> None:
        with pytest.raises(ChunkSourceError) as failure:
            RemoteClient(url, token, MCP_TOKEN_ENV_VAR)
        assert "ish.example.com/mcp" in str(failure.value)
        assert "EXAMPLE" not in str(failure.value)


class TestBadReplies:
    """A server that breaks the protocol gets a message, not a traceback."""

    def _replying(self, monkeypatch, body: bytes) -> RemoteClient:
        monkeypatch.setattr(
            "ish.adapters.chunk_source._client.open_without_redirects",
            lambda request, timeout: io.BytesIO(body),
        )
        return RemoteClient("https://example.invalid/mcp", TOKEN, MCP_TOKEN_ENV_VAR)

    def test_a_body_that_is_not_json(self, monkeypatch) -> None:
        with pytest.raises(ChunkSourceError, match="did not answer with JSON"):
            self._replying(monkeypatch, b"<html>").call("echo", {})

    def test_an_empty_reply_to_a_request(self, monkeypatch) -> None:
        with pytest.raises(ChunkSourceError, match="no reply to initialize"):
            self._replying(monkeypatch, b"").call("echo", {})

    def test_a_server_with_no_version_and_a_strange_tool_list(
        self, monkeypatch
    ) -> None:
        tools = ["junk", {"name": "echo", "inputSchema": {"properties": {}}}]
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}})
        client = self._replying(monkeypatch, body.encode())
        with pytest.raises(ChunkSourceError, match="runs ish an older release,"):
            client.require("echo", "label")

    @pytest.mark.parametrize(
        "reply",
        [
            [],
            "junk",
            {},
            {"error": "junk"},
            {"result": "junk"},
            {"result": ["junk"]},
            {"result": {"content": "junk"}},
            {"result": {"content": ["junk"]}},
            {"result": {"content": None}},
        ],
    )
    def test_a_reply_in_the_wrong_shape_says_so(self, monkeypatch, reply) -> None:
        """Such a reply gave "'str' object has no attribute 'get'"."""
        client = self._replying(monkeypatch, json.dumps(reply).encode())
        with pytest.raises(ChunkSourceError) as failure:
            client.call("echo", {})
        assert str(failure.value) == (
            "https://example.invalid/mcp sent a reply that ish does not understand."
        )

    @pytest.mark.parametrize(
        "tools",
        [
            "junk",
            [{"name": "echo", "inputSchema": "junk"}],
            [{"name": "echo", "inputSchema": {"properties": [["junk"]]}}],
        ],
    )
    def test_a_tool_list_in_the_wrong_shape_says_so(self, monkeypatch, tools) -> None:
        body = json.dumps({"result": {"tools": tools}}).encode()
        with pytest.raises(ChunkSourceError, match="ish does not understand"):
            self._replying(monkeypatch, body).require("echo", "label")

    def test_the_words_of_an_error_stay_on_one_line_with_no_token(
        self, monkeypatch
    ) -> None:
        words = "bad\x1b[2J\nhttps://ish.example.com/mcp?token=EXAMPLE"
        body = json.dumps({"error": {"message": words}}).encode()
        with pytest.raises(ChunkSourceError) as failure:
            self._replying(monkeypatch, body).call("echo", {})
        assert str(failure.value).endswith(
            "refused initialize: bad\N{REPLACEMENT CHARACTER}[2J "
            "https://ish.example.com/mcp"
        )

    def test_a_json_rpc_error(self, monkeypatch) -> None:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"message": "bad"}})
        with pytest.raises(ChunkSourceError, match="refused initialize: bad"):
            self._replying(monkeypatch, body.encode()).call("echo", {})

    def test_a_reply_that_nests_too_deep(self, monkeypatch) -> None:
        with pytest.raises(ChunkSourceError, match="did not answer with JSON"):
            self._replying(monkeypatch, b"[" * 200_000).call("echo", {})

    def test_a_reply_over_the_bound(self, monkeypatch) -> None:
        monkeypatch.setattr(_client_module, "MAX_REPLY_BYTES", 100)
        with pytest.raises(ChunkSourceError, match="mcp: The reply is longer than 100"):
            self._replying(monkeypatch, b" " * 101).call("echo", {})

    def test_a_reply_that_drips_past_the_deadline(self, monkeypatch) -> None:
        client = self._replying(monkeypatch, b" " * 100)
        ticks = itertools.count(step=_client_module.REPLY_SECONDS)
        monkeypatch.setattr(
            _client_module,
            "read_within",
            partial(read_within, clock=lambda: next(ticks) * 1.5),
        )
        with pytest.raises(ChunkSourceError, match="did not arrive within 600 s"):
            client.call("echo", {})

    def test_the_bound_leaves_room_for_the_largest_file(self) -> None:
        # Each control character takes seven bytes, because the text is
        # JSON inside JSON.
        whole = json.dumps(json.dumps({"text": "\x01" * 1_000})).encode()
        assert len(whole) / 1_000 * MAX_WHOLE_BYTES < _client_module.MAX_REPLY_BYTES

    def test_a_reply_with_too_many_headers(self) -> None:
        with (
            replying(MANY_HEADERS) as (url, _sent),
            pytest.raises(ChunkSourceError, match=f"Cannot reach {url}/mcp: got more"),
        ):
            RemoteClient(f"{url}/mcp", TOKEN, MCP_TOKEN_ENV_VAR).call("echo", {})

    def test_the_client_waits_longer_than_the_server_sends(self) -> None:
        assert _client_module.REPLY_SECONDS > transport.SOCKET_SECONDS


class TestNoRedirect:
    def test_a_redirect_sends_the_token_nowhere(self, monkeypatch) -> None:
        import io
        import urllib.error

        def moved(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, 308, "Moved", {}, io.BytesIO(b"")
            )

        monkeypatch.setattr(
            "ish.adapters.chunk_source._client.open_without_redirects", moved
        )
        client = RemoteClient("https://example.invalid/mcp", TOKEN, MCP_TOKEN_ENV_VAR)
        with pytest.raises(ChunkSourceError) as refused:
            client.call("echo", {})
        assert str(refused.value) == (
            "https://example.invalid/mcp answered with a redirect. ish follows no "
            "redirect, so the token goes to no other address. Give the URL the "
            "server answers on."
        )

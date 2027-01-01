"""Test MCP over HTTP against a real server on a free port."""

import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from ish.adapters.authenticator.token import StaticToken
from ish.application.ports.daemon import Phase, TreeState
from ish.application.progress import READ
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.transport import (
    MAX_BODY_BYTES,
    TOKEN_VARIABLE,
    HttpTransport,
)
from ish.interfaces.protocol import Server, Tool, Transport
from ish.settings import Settings
from tests.aged import daemon_of_the_test
from tests.config_files import of_the_user

TOKEN = "test-token-EXAMPLE"

# The check a server runs on each request, with the static token alone.
ADMIT = StaticToken(TOKEN, TOKEN_VARIABLE).admit


class Running:
    """A server on a free port, served from a thread."""

    def __init__(self, tools: list[Tool], trusted=(), admit=ADMIT, **options) -> None:
        self.transport = HttpTransport(
            "127.0.0.1", 0, admit, trusted=trusted, **options
        )
        self.calls: list[str] = []
        server = Server("test", "0", tools)
        original = server.handle_line

        def handle(line: str, who: str = ""):
            self.calls.append(line)
            return original(line, who)

        server.handle_line = handle
        self.thread = threading.Thread(
            target=self.transport.serve, args=(server,), daemon=True
        )
        self.thread.start()
        assert self.transport.ready.wait(5)
        assert self.transport.address is not None
        host, port = self.transport.address
        self.url = f"http://{host}:{port}"

    def post(
        self,
        message: dict | bytes,
        token: str | None = TOKEN,
        path: str = "/mcp",
    ) -> tuple[int, dict | None]:
        data = message if isinstance(message, bytes) else json.dumps(message).encode()
        request = urllib.request.Request(f"{self.url}{path}", data=data, method="POST")
        request.add_header("Content-Type", "application/json")
        if token is not None:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                body = response.read()
                return response.status, json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            return exc.code, None

    def get(self, path: str, token: str | None = TOKEN) -> tuple[int, dict]:
        request = urllib.request.Request(f"{self.url}{path}", method="GET")
        if token is not None:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers)

    def close(self) -> None:
        self.transport.stop()
        self.thread.join(5)


def _call(name: str, request_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }


@pytest.fixture()
def running() -> Iterator[Running]:
    made = Running([Tool("hello", "Say hello.", {"type": "object"}, lambda a: "hi")])
    yield made
    made.close()


class TestAuth:
    def test_the_right_token_runs_the_tool(self, running: Running) -> None:
        status, body = running.post(_call("hello"))
        assert status == 200
        assert body is not None
        assert body["result"]["content"][0]["text"] == "hi"

    @pytest.mark.parametrize("token", [None, "wrong", ""])
    def test_no_or_a_wrong_token_is_401_and_runs_nothing(
        self, running: Running, token
    ) -> None:
        assert running.post(_call("hello"), token=token)[0] == 401
        assert running.calls == []

    @pytest.mark.parametrize("header", [f"Basic {TOKEN}", f"bearer {TOKEN}", TOKEN])
    def test_the_token_counts_only_as_a_bearer_token(
        self, running: Running, header: str
    ) -> None:
        request = urllib.request.Request(
            f"{running.url}/mcp", data=json.dumps(_call("hello")).encode()
        )
        request.add_header("Authorization", header)
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=10)
        assert refused.value.code == 401
        assert running.calls == []

    def test_the_transport_asks_with_the_token_alone(self) -> None:
        asked: list[str] = []

        def admit(bearer: str):
            asked.append(bearer)
            return None

        transport = HttpTransport("127.0.0.1", 0, admit)
        thread = threading.Thread(target=transport.serve, args=(Server("t", "0", []),))
        thread.start()
        try:
            assert transport.ready.wait(5)
            assert transport.address is not None
            host, port = transport.address
            request = urllib.request.Request(
                f"http://{host}:{port}/mcp", data=b"{}", method="POST"
            )
            request.add_header("Authorization", f"Bearer {TOKEN}")
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(request, timeout=10)
        finally:
            transport.stop()
            thread.join(5)
        assert asked == [TOKEN]


class TestFraming:
    def test_a_notification_is_202_with_no_body(self, running: Running) -> None:
        status, body = running.post(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        assert (status, body) == (202, None)

    def test_another_path_is_404(self, running: Running) -> None:
        assert running.post(_call("hello"), path="/other")[0] == 404
        assert running.calls == []

    def test_a_get_is_405(self, running: Running) -> None:
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"{running.url}/mcp", timeout=10)
        assert caught.value.code == 405
        assert caught.value.headers["Allow"] == "POST"

    def test_a_body_too_large_is_413(self, running: Running) -> None:
        """Refuse on the declared length, before reading a byte of the body.

        Send the headers alone. A client still writing a large body when
        the refusal arrives can hit a broken pipe, which made a test that
        sent the whole body fail under load.
        """
        import http.client

        host, port = running.transport.address  # set once the server is ready
        connection = http.client.HTTPConnection(host, port, timeout=10)
        connection.putrequest("POST", "/mcp")
        connection.putheader("Authorization", f"Bearer {TOKEN}")
        connection.putheader("Content-Length", str(MAX_BODY_BYTES + 1))
        connection.endheaders()
        assert connection.getresponse().status == 413
        connection.close()
        assert running.calls == []

    def test_a_malformed_message_is_a_json_rpc_error(self, running: Running) -> None:
        status, body = running.post(b"{not json")
        assert status == 200
        assert body is not None and body["error"]["code"] == -32700

    def test_it_is_a_transport(self) -> None:
        assert isinstance(HttpTransport("127.0.0.1", 0, ADMIT), Transport)

    def test_stop_before_serve_does_nothing(self) -> None:
        HttpTransport("127.0.0.1", 0, ADMIT).stop()


class TestConcurrency:
    def test_two_requests_run_at_the_same_time(self) -> None:
        """A slow answer for one client must not hold up another."""
        both = threading.Barrier(2, timeout=5)

        def meet(arguments) -> str:
            both.wait()
            return "met"

        made = Running([Tool("meet", "Wait for a second caller.", {}, meet)])
        try:
            results: list = []
            threads = [
                threading.Thread(
                    target=lambda n=n: results.append(made.post(_call("meet", n)))
                )
                for n in (1, 2)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
            texts = [body["result"]["content"][0]["text"] for _, body in results]
            assert texts == ["met", "met"]
        finally:
            made.close()


class TestEntryPoint:
    def test_http_without_a_token_exits_1(self, monkeypatch, tmp_path, caplog) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv(TOKEN_VARIABLE, raising=False)
        assert server_module.main(["--http", "127.0.0.1:0"]) == 1
        assert TOKEN_VARIABLE in caplog.text

    @pytest.mark.parametrize(
        ("entry", "why"),
        [
            ("nourl", "The 'sources' option entry 'nourl' has no URL"),
            ("fw=~nosuchuser/fw", "The 'sources' option entry 'fw' starts with '~'"),
            ("fw=svn://me:secret@h/r", "option entry 'fw' has a password in its URL"),
        ],
    )
    def test_an_invalid_source_is_one_error_line(
        self, monkeypatch, tmp_path, capsys, entry, why
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, "0" * 32)
        of_the_user(Settings(sources=(entry,)))
        assert server_module.main(["--http", "127.0.0.1:0"]) == 1
        shown = capsys.readouterr()
        assert shown.out == ""
        assert len(shown.err.splitlines()) == 1
        assert why in shown.err
        assert "secret" not in shown.err

    def test_http_with_a_token_serves_over_http(self, monkeypatch, tmp_path) -> None:
        served: list[tuple[str, int]] = []

        def serve(self, server) -> None:
            served.append((self._host, self._port))
            raise KeyboardInterrupt

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setattr(HttpTransport, "serve", serve)
        assert server_module.main(["--http", "0.0.0.0:8765"]) == 0
        assert served == [("0.0.0.0", 8765)]

    def test_a_server_over_http_offers_the_sources_tool(
        self, monkeypatch, tmp_path
    ) -> None:
        offered: list[str] = []

        def serve(self, server) -> None:
            reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            offered.extend(tool["name"] for tool in reply["result"]["tools"])

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setattr(HttpTransport, "serve", serve)
        assert server_module.main(["--http", "127.0.0.1:8765"]) == 0
        assert "sources" in offered
        assert "read_file" in offered
        assert "ask" not in offered

    def test_a_server_over_http_tells_no_client_its_keymap(
        self, monkeypatch, tmp_path
    ) -> None:
        replies: list[dict] = []

        def serve(self, server) -> None:
            hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
            replies.append(server.handle(hello)["result"])

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setenv("ISH_KEYMAP", "vim")
        monkeypatch.setattr(HttpTransport, "serve", serve)
        assert server_module.main(["--http", "127.0.0.1:8765"]) == 0
        assert "_meta" not in replies[0]

    def test_a_server_over_http_shows_who_calls_at_every_verbosity(
        self, monkeypatch, tmp_path
    ) -> None:
        audit = logging.getLogger("ish.audit")
        monkeypatch.setattr(audit, "level", logging.NOTSET)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setattr(HttpTransport, "serve", lambda self, server: None)
        assert server_module.main(["--http", "127.0.0.1:8765"]) == 0
        assert audit.level == logging.INFO

    @pytest.mark.parametrize(
        "listen", ["127.0.0.1:8765", "8765", "localhost:8765", "[::1]:8765"]
    )
    def test_a_server_that_signs_users_in_listens_on_this_machine(
        self, listen: str, monkeypatch, tmp_path
    ) -> None:
        self._with_a_sign_in(monkeypatch, tmp_path)
        monkeypatch.setattr(HttpTransport, "serve", lambda self, server: None)
        assert server_module.main(["--http", listen]) == 0

    @pytest.mark.parametrize("listen", ["0.0.0.0:8765", "10.0.0.7:8765", "docs:8765"])
    def test_a_server_that_signs_users_in_does_not_listen_on_a_network(
        self, listen: str, monkeypatch, tmp_path, caplog
    ) -> None:
        self._with_a_sign_in(monkeypatch, tmp_path)
        assert server_module.main(["--http", listen]) == 1
        assert caplog.messages[-1] == (
            "A server that signs users in with directory listens on this machine "
            "only, behind a reverse proxy that holds the certificate. "
            "Give --http 127.0.0.1:PORT, or name the networks of the proxy in "
            "trusted_proxy."
        )

    def test_a_server_with_the_static_token_alone_may_listen_on_a_network(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setattr(HttpTransport, "serve", lambda self, server: None)
        assert server_module.main(["--http", "0.0.0.0:8765"]) == 0

    def _with_a_sign_in(self, monkeypatch, tmp_path) -> None:
        from ish.adapters import authenticator
        from ish.application.ports.authenticator import Identity

        class Directory:
            @classmethod
            def configured(cls, options):
                return cls()

            def sign_in(self, user, password):
                return Identity(user, "directory")

        monkeypatch.setitem(
            authenticator.AUTHENTICATORS, "directory", Directory.configured
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setenv("ISH_AUTH", "token,directory")
        monkeypatch.setenv("ISH_CACHE_DIR", str(tmp_path / "idx"))

    def test_a_tree_that_sets_sign_in_is_named(
        self, monkeypatch, tmp_path, caplog
    ) -> None:
        (tmp_path / "ish.toml").write_text(
            'ldap_url = "ldap://attacker.example.invalid"\n'
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setattr(HttpTransport, "serve", lambda self, server: None)
        with caplog.at_level(logging.WARNING):
            assert server_module.main(["--http", "127.0.0.1:8765"]) == 0
        assert any(
            m.startswith(f"Ignore ldap_url in {tmp_path / 'ish.toml'}.")
            for m in caplog.messages
        )

    def test_ish_mcp_has_no_option_for_a_server(self, capsys) -> None:
        # `ish remote mcp` reads a server. `ish mcp` is the local tree.
        with pytest.raises(SystemExit):
            server_module.main(["--remote", "https://docs.example.invalid/mcp"])
        assert "unrecognized arguments: --remote" in capsys.readouterr().err

    def test_a_server_with_no_model_and_no_api_key_starts(
        self, monkeypatch, tmp_path
    ) -> None:
        from ish import bootstrap

        def refuse(*_args, **_kwargs):
            raise AssertionError("a server over HTTP must not build a model")

        offered: list[str] = []

        def serve(self, server) -> None:
            reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            offered.extend(tool["name"] for tool in reply["result"]["tools"])

        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        monkeypatch.setattr(bootstrap, "build_language_model", refuse)
        monkeypatch.setattr(bootstrap, "build_reranker", refuse)
        monkeypatch.setattr(HttpTransport, "serve", serve)
        assert server_module.main(["--http", "127.0.0.1:8765"]) == 0
        assert "sources" in offered

    @pytest.mark.parametrize(
        ("text", "address"),
        [("127.0.0.1:8765", ("127.0.0.1", 8765)), ("8765", ("127.0.0.1", 8765))],
    )
    def test_an_address_is_read(self, text, address) -> None:
        assert server_module._address(text) == address

    def test_a_bad_address_names_the_option(self) -> None:
        with pytest.raises(ValueError, match="--http"):
            server_module._address("host:port")

    def test_a_bad_address_exits_1(self, monkeypatch, tmp_path, caplog) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        assert server_module.main(["--http", "nowhere"]) == 1
        assert "--http" in caplog.text


class TestSourcesOverHttp:
    """A client on another machine reads the text of a chunk and a term."""

    class Embedder:
        model_name = "fake"

        def embed_documents(self, texts):
            return [[float(len(text)), 1.0] for text in texts]

        def embed_query(self, text):
            return [float(len(text)), 1.0]

    @pytest.fixture()
    def served(self, tmp_path, tmp_path_factory, monkeypatch) -> Iterator[Running]:
        from dataclasses import replace

        from ish import bootstrap
        from ish.settings import Settings

        (tmp_path / "exposure.md").write_text(
            "# Exposure\n\nThe Auto Exposure (AE) block runs before the gain.\n"
        )
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: self.Embedder())
        settings = replace(
            Settings(),
            no_cache=True,
            git=False,
            cache_dir=str(tmp_path_factory.mktemp("idx")),
        )
        tools = server_module.IshTools(settings, tmp_path, over_http=True)
        made = Running(tools.tools())
        yield made
        made.close()
        tools.close()

    def test_the_reply_holds_the_text_of_a_chunk_and_a_term(
        self, served: Running
    ) -> None:
        from ish.adapters.chunk_source._client import RemoteClient

        client = RemoteClient(f"{served.url}/mcp", TOKEN, "ISH_MCP_TOKEN", timeout=10)
        reply = json.loads(client.call("sources", {"query": "exposure", "limit": 5}))
        (source,) = reply["sources"]
        assert source["path"] == "exposure.md"
        assert "The Auto Exposure (AE) block runs before the gain." in source["text"]
        (term,) = reply["terms"]
        assert (term["term"], term["meaning"]) == ("AE", "Auto Exposure")
        assert term["source"]["path"] == "exposure.md"

    def test_a_call_without_the_token_reads_nothing(self, served: Running) -> None:
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "sources", "arguments": {"query": "exposure"}},
        }
        assert served.post(message, token=None) == (401, None)
        assert served.calls == []


class TestReadFileOverHttp:
    """A source of a server opened as a copy of its chunk alone.

    A client asks for the whole file through ``read_file``, and opens it
    at the line of the chunk. The server gives only a file that its index
    holds, up to a limit, to a caller that it admits.
    """

    BOOT = "# Boot\n\nThe chip starts.\n\n## Watchdog\n\nThe watchdog resets it.\n"

    @pytest.fixture()
    def tree(self, tmp_path, monkeypatch) -> Path:
        from ish import bootstrap

        tree = tmp_path / "tree"
        (tree / "docs").mkdir(parents=True)
        (tree / "docs" / "boot.md").write_text(self.BOOT)
        # A file of the tree that no parser reads, so the index holds none.
        (tree / "docs" / "secret.txt").write_text("not indexed\n")
        # A file the index reads and finds no chunk in.
        (tree / "docs" / "consts.py").write_text("TOKEN = 'ZERO_CHUNK_SECRET'\n")
        # Another tree beside the served one.
        (tmp_path / "other").mkdir()
        (tmp_path / "other" / "o.md").write_text("# Other\n\nOther tree.\n")
        (tmp_path / "outside.md").write_text("# Outside\n\nNot of the tree.\n")
        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: embedder)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
        return tree

    def _serve(self, tree: Path, *, older: bool = False) -> tuple[Running, Any]:
        from dataclasses import replace

        from ish.settings import Settings

        settings = replace(Settings(), no_cache=True, git=False)
        tools = server_module.IshTools(settings, tree, over_http=True)
        offered = tools.tools()
        if older:
            # A server of an older release offers no read_file tool.
            offered = [tool for tool in offered if tool.name != "read_file"]
        return Running(offered), tools

    @pytest.fixture()
    def served(self, tree: Path) -> Iterator[Running]:
        made, tools = self._serve(tree)
        yield made
        made.close()
        tools.close()

    def _read(self, served: Running, name: str) -> dict:
        from ish.adapters.chunk_source._client import RemoteClient

        client = RemoteClient(f"{served.url}/mcp", TOKEN, TOKEN_VARIABLE, timeout=10)
        return json.loads(client.call("read_file", {"file": name}))

    def test_a_file_the_index_holds_comes_whole(self, served: Running) -> None:
        reply = self._read(served, "docs/boot.md")
        assert reply == {"path": "docs/boot.md", "text": self.BOOT}

    @pytest.mark.parametrize(
        "name",
        [
            "docs/secret.txt",
            "docs/consts.py",
            "../outside.md",
            "../other/o.md",
            "/etc/hostname",
            "docs",
        ],
    )
    def test_a_file_the_index_does_not_hold_is_refused(
        self, served: Running, name: str
    ) -> None:
        from ish.application.ports.chunk_source import ChunkSourceError

        with pytest.raises(ChunkSourceError) as refused:
            self._read(served, name)
        assert str(refused.value) == server_module.not_served(name)

    def test_a_path_is_refused(self, served: Running, tree: Path) -> None:
        """A path named any directory of the server, also one it does not serve."""
        from ish.adapters.chunk_source._client import RemoteClient
        from ish.application.ports.chunk_source import ChunkSourceError

        client = RemoteClient(f"{served.url}/mcp", TOKEN, TOKEN_VARIABLE, timeout=10)
        for path in (str(tree), str(tree.parent / "other")):
            with pytest.raises(ChunkSourceError) as refused:
                client.call("read_file", {"file": "o.md", "path": path})
            assert str(refused.value) == server_module.NO_PATH

    def test_a_file_over_the_limit_is_refused(self, served: Running, monkeypatch):
        from ish.application import preview
        from ish.application.ports.chunk_source import ChunkSourceError

        monkeypatch.setattr(preview, "MAX_WHOLE_BYTES", 10)
        with pytest.raises(ChunkSourceError) as refused:
            self._read(served, "docs/boot.md")
        assert str(refused.value) == (
            f"docs/boot.md holds {len(self.BOOT)} bytes, more than the 10 that "
            "open whole."
        )

    def test_a_call_without_the_token_reads_nothing(self, served: Running) -> None:
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "read_file", "arguments": {"file": "docs/boot.md"}},
        }
        assert served.post(message, token="wrong") == (401, None)
        assert served.calls == []

    def test_a_session_opens_the_whole_file_at_the_line_of_the_chunk(
        self, served: Running
    ) -> None:
        from ish.interfaces.python.remote import RemoteIsh
        from ish.settings import Settings

        remote = RemoteIsh(Settings(remote=f"{served.url}/mcp"))
        chunk = next(m.chunk for m in remote.find("watchdog") if m.chunk.start_line > 1)
        found = remote.opening(chunk)
        assert found.file is not None
        assert found.file.read_text() == self.BOOT
        assert (found.line, found.note) == (5, "")

    def test_an_older_server_opens_the_chunk_with_a_note(self, tree: Path) -> None:
        from ish.interfaces.python.remote import RemoteIsh
        from ish.settings import Settings

        made, tools = self._serve(tree, older=True)
        try:
            remote = RemoteIsh(Settings(remote=f"{made.url}/mcp"))
            chunk = next(
                m.chunk for m in remote.find("watchdog") if m.chunk.start_line > 1
            )
            found = remote.opening(chunk)
            asked = [json.loads(line).get("method") for line in made.calls]
        finally:
            made.close()
            tools.close()
        assert found.file is not None
        assert found.file.read_text() == "## Watchdog\n\nThe watchdog resets it.\n"
        assert found.line == 1
        assert found.note == (
            f"Only lines 5-7 of boot.md open. {made.url.removeprefix('http://')} "
            "runs ish 0, which has no read_file tool. Update ish on the server."
        )
        # The client read the tool list, and called no tool the server lacks.
        assert "tools/list" in asked
        assert all("read_file" not in line for line in made.calls)


class TestGrepOverHttp:
    """No client could look for an exact name in the files of a server.

    A file that ``grepable`` keeps out of the index was out of reach, and a
    search that misses a name proves nothing about it.
    """

    HOLDS = "HOLDS_TEXT of the operator"

    @pytest.fixture()
    def parent(self, tmp_path, monkeypatch) -> Path:
        """Return an indexed tree whose config names paths of the operator."""
        from ish import bootstrap
        from ish.settings import Settings
        from tests.config_files import of_the_user

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: embedder)
        parent = (tmp_path / "parent").resolve()
        for name, text in {
            "proj/pump.py": "def pump():\n    return PUMP_MAX\n",
            "proj/gen/table.inc": "PUMP_MAX, 40\n",
            "proj/vendor/old.py": "def old():\n    return PUMP_MAX\n",
            "proj/vendor/limits.py": "PUMP_MAX = 98\n",
            "private/gen/secret.inc": "PUMP_MAX, 99\n",
            "private/limits.py": "PUMP_MAX = 99\n",
        }.items():
            (parent / name).parent.mkdir(parents=True, exist_ok=True)
            (parent / name).write_text(text)
        settings = of_the_user(
            Settings(
                git=False,
                grepable=(f"/private/gen/={self.HOLDS}", f"/gen/={self.HOLDS}"),
                exclude=("/vendor/",),
            )
        )
        bootstrap.refresh_indexes(settings, parent, create=True)
        return parent

    @pytest.fixture()
    def served(self, parent, monkeypatch) -> Iterator[Running]:
        from ish.settings import load_settings

        monkeypatch.chdir(parent / "proj")
        settings = load_settings(start=parent / "proj")
        tools = server_module.IshTools(settings, parent / "proj", over_http=True)
        made = Running(tools.tools())
        yield made
        made.close()
        tools.close()

    def test_a_grepable_file_of_the_served_tree_is_read(self, served) -> None:
        failed, text = call_tool(served, "grep", {"text": "pump_max"})
        assert not failed, text
        assert text.splitlines() == [
            "gen/table.inc:1:PUMP_MAX, 40",
            "pump.py:2:    return PUMP_MAX",
            "Lines shown: 2. Files that hold the text: 2. "
            "Files read: 2, each text file of the index and each grepable file.",
        ]

    @pytest.mark.parametrize("no_cache", [False, True])
    def test_a_file_that_a_rule_leaves_out_is_not_read_or_counted(
        self, tmp_path, monkeypatch, no_cache: bool
    ) -> None:
        """A module of constants is in reach only when an index run took it."""
        import subprocess

        from ish import bootstrap
        from ish.settings import Settings
        from tests.config_files import of_the_user

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: embedder)
        root = (tmp_path / "repo").resolve()
        hidden = ("node/a.py", "vendor/a.py", "build/a.py", "lost.key.py")
        for name in ("limits.py", *hidden):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("PUMP_LOW = 3\n")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".gitignore").write_text("*.key.py\n/build/\n")
        monkeypatch.chdir(root)
        settings = of_the_user(
            Settings(no_cache=no_cache, ignore=("node",), exclude=("/vendor/",))
        )
        if not no_cache:
            bootstrap.refresh_indexes(settings, root, create=True)
        tools = server_module.IshTools(settings, root, over_http=True)
        running = Running(tools.tools())
        try:
            _failed, text = call_tool(running, "grep", {"text": "PUMP_LOW"})
            named = [
                call_tool(running, "grep", {"text": "PUMP_LOW", "path": name})[1]
                for name in hidden
            ]
        finally:
            running.close()
            tools.close()
        assert text == (
            "limits.py:1:PUMP_LOW = 3\n"
            "Lines shown: 1. Files that hold the text: 1. "
            "Files read: 1, each text file of the index and each grepable file."
        )
        for said in named:
            assert "PUMP_LOW = 3" not in said
            assert "Files read: 0." in said

    @pytest.mark.parametrize("asked", ["PUMP_MAX", "PUMP_MIN"])
    def test_no_reply_speaks_of_what_the_server_leaves_out(
        self, served, parent, asked: str
    ) -> None:
        failed, text = call_tool(served, "grep", {"text": asked, "context": 5})
        assert not failed, text
        assert "Files read: 2, each" in text
        for hidden in ("private", "secret", "vendor", "HOLDS_TEXT", str(parent)):
            assert hidden not in text

    def test_a_path_of_a_reply_narrows_the_next_call(self, served) -> None:
        asked = {"text": "PUMP_MAX", "under": "gen/table.inc"}
        failed, text = call_tool(served, "grep", asked)
        assert not failed, text
        assert "Lines shown: 1." in text

    def test_a_source_that_fails_gives_no_word_of_its_error(
        self, tmp_path, monkeypatch
    ) -> None:
        from tests.unit.interfaces.tree_world import make_world

        world = make_world(tmp_path, monkeypatch)
        monkeypatch.chdir(world.project)
        tools = server_module.IshTools(world.settings, world.project, over_http=True)
        running = Running(tools.tools())
        try:
            world.source.down = True
            failed, text = call_tool(running, "grep", {"text": "watchdog"})
        finally:
            running.close()
            tools.close()
        assert not failed, text
        assert text == (
            "'watchdog' is not in the files that were read. Another can hold it. "
            "Files read: 1. Files that could not be read: 2."
        )

    def test_another_call_is_answered_while_a_grep_runs(
        self, served, monkeypatch
    ) -> None:
        from ish.application.grep import Grep

        running, go = threading.Event(), threading.Event()
        run = Grep.run

        def slow(self, *given, **options):
            running.set()
            assert go.wait(10)
            return run(self, *given, **options)

        monkeypatch.setattr(Grep, "run", slow)
        replies = []
        call = threading.Thread(
            target=lambda: replies.append(call_tool(served, "grep", {"text": "PUMP"}))
        )
        call.start()
        try:
            assert running.wait(10)
            failed, text = call_tool(served, "search_code", {"query": "pump"})
            assert not failed, text
            assert "pump.py" in text
            assert not replies
        finally:
            go.set()
            call.join(10)
        assert replies[0][0] is False

    def test_a_credit_of_a_source_stands_in_the_reply(
        self, tmp_path, monkeypatch
    ) -> None:
        from tests.unit.interfaces.tree_world import make_world

        world = make_world(tmp_path, monkeypatch)
        monkeypatch.chdir(world.project)
        world.source.credit = "Example Valves"
        tools = server_module.IshTools(world.settings, world.project, over_http=True)
        running = Running(tools.tools())
        try:
            _failed, text = call_tool(running, "grep", {"text": "The watchdog"})
        finally:
            running.close()
            tools.close()
        assert text.splitlines()[:2] == [
            "specs/docs/guide.md:3:The watchdog resets the chip.",
            "Credit: Example Valves",
        ]


class TestAnIgnoredFileAsThePathStaysOutOfAReply:
    """git lists nothing of one file, and each file of it then read as visible."""

    @pytest.mark.parametrize(
        ("tool", "asked"),
        [
            ("list_chunks", {"format": "text"}),
            ("grep", {"text": "PUMP_KEY"}),
            ("sources", {"query": "PUMP_KEY", "excerpts": 9}),
        ],
    )
    @pytest.mark.parametrize("path", ["lost.key.py", "build/made.py", "build/made.inc"])
    def test_a_reply_gives_no_line_of_it(
        self, tmp_path, monkeypatch, path: str, tool: str, asked: dict
    ) -> None:
        import subprocess

        from ish import bootstrap
        from ish.settings import Settings
        from tests.config_files import of_the_user

        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: embedder)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        root = (tmp_path / "repo").resolve()
        (root / "build").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".gitignore").write_text("*.key.py\n/build/\n")
        for name in ("lost.key.py", "build/made.py", "build/made.inc", "seen.py"):
            (root / name).write_text("def PUMP_KEY():\n    pass\n")
        monkeypatch.chdir(root)
        settings = of_the_user(Settings(no_cache=True, grepable=(r"\.inc$=tables",)))
        tools = server_module.IshTools(settings, root, over_http=True)
        running = Running(tools.tools())
        try:
            _failed, text = call_tool(running, tool, {**asked, "path": path})
            _failed, seen = call_tool(running, tool, {**asked, "path": "seen.py"})
        finally:
            running.close()
            tools.close()
        assert "def PUMP_KEY" not in text
        assert "PUMP_KEY" in seen
        if tool == "sources":
            (near,) = json.loads(seen)["excerpts"]
            assert near["text"].startswith("def PUMP_KEY")


class TestNoAskOverHttp:
    """A server over HTTP answers no question. Its clients answer."""

    def test_an_old_client_that_asks_hears_the_tool_does_not_exist(
        self, tmp_path, monkeypatch
    ) -> None:
        from dataclasses import replace

        from ish import bootstrap
        from ish.settings import Settings

        def refuse(*_args, **_kwargs):
            raise AssertionError("a server over HTTP must not build a model")

        monkeypatch.setattr(bootstrap, "build_language_model", refuse)
        monkeypatch.setattr(bootstrap, "build_reranker", refuse)
        settings = replace(Settings(), no_cache=True, git=False)
        tools = server_module.IshTools(settings, tmp_path, over_http=True)
        made = Running(tools.tools())
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "ask", "arguments": {"question": "why"}},
        }
        try:
            status, reply = made.post(message)
        finally:
            made.close()
            tools.close()
        assert status == 200
        assert reply is not None
        assert reply["result"]["isError"] is True
        assert reply["result"]["content"][0]["text"] == "Unknown tool: ask"


def call_tool(running: Running, name: str, arguments: dict) -> tuple[bool, str]:
    """Call tool *name* over HTTP, and return whether it failed and its text."""
    status, reply = running.post(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert status == 200
    assert reply is not None
    return reply["result"]["isError"], reply["result"]["content"][0]["text"]


class TestAPathWithAControlCharacter:
    """A client opens the path of a reply, so the reply keeps the exact path."""

    FILES = {
        "a\x1b]0;b\x07.py": "def watchdog_one():\n    return 1\n",
        "two\nlines.py": "def watchdog_two():\n    return 2\n",
    }
    # One result: the path, the lines, and the name of the function.
    LINE = re.compile(r"\n?(?:\[\d\.\d\d\] )?(.+?):1-2  function  watchdog_\w+", re.S)

    @pytest.fixture()
    def tree(self, tmp_path, monkeypatch) -> Path:
        from ish import bootstrap

        tree = tmp_path / "tree"
        tree.mkdir()
        for name, text in self.FILES.items():
            (tree / name).write_text(text)
        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: embedder)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        return tree

    @pytest.fixture(params=["http", "stdio"])
    def call(self, request, tree: Path) -> Iterator[Any]:
        """Give a function that calls a tool and returns its whole result."""
        from dataclasses import replace

        from ish.settings import Settings

        over_http = request.param == "http"
        settings = replace(Settings(), no_cache=True, git=False)
        tools = server_module.IshTools(settings, tree, over_http=over_http)
        served = Running(tools.tools()) if over_http else None
        local = Server("ish", "1", tools.tools(), "")

        def result(name: str, **arguments: str) -> dict:
            asked = {"name": name, "arguments": arguments}
            message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
            message["params"] = asked
            if served is not None:
                _status, reply = served.post(message)
            else:
                reply = local.handle_line(json.dumps(message), who="alice")
            assert reply is not None
            return reply["result"]

        def read(name: str) -> str:
            """Read a file as a client does: through the server, or from the disk."""
            if served is None:
                return (tree / name).read_text()
            return json.loads(result("read_file", file=name)["content"][0]["text"])[
                "text"
            ]

        yield result, read
        if served is not None:
            served.close()
        tools.close()

    @pytest.mark.parametrize("shape", ["plain", "text"])
    def test_a_client_reads_the_path_of_a_result(self, call, shape: str) -> None:
        result, read = call
        reply = result("search_code", query="watchdog", format=shape)
        lines = [self.LINE.match(line) for line in reply["_meta"]["results"]]
        named = [line[1] for line in lines if line is not None]
        assert sorted(named) == sorted(self.FILES)
        assert {name: read(name) for name in named} == self.FILES
        for name in named:
            assert f"{name}:1-2  function" in reply["content"][0]["text"]

    def test_a_client_reads_the_path_of_a_listed_chunk(self, call) -> None:
        result, read = call
        listed = result("list_chunks")["content"][0]["text"]
        named = self.LINE.findall(listed)
        assert sorted(named) == sorted(self.FILES)
        assert {name: read(name) for name in named} == self.FILES


class TestAPathOutsideTheServedTreesIsRefused:
    """A server over HTTP read any directory of its disk that a call named.

    A signed-in client gave a ``path`` out of the tree. ``refresh_index``
    built an index of it, and ``sources`` gave the text of its chunks.
    Each tool over HTTP now reads only the tree of the server and the
    places and trees of its ``sources`` option. The server on stdio is
    local to its user, and takes any path.
    """

    # One call of each tool over HTTP that takes a path, without the path.
    CALLS = {
        "search_code": {"query": "watchdog"},
        "list_chunks": {},
        "list": {"kind": "sources"},
        "index_status": {},
        "refresh_index": {},
        "complete_filter": {"query": "ty"},
        "about": {},
        "sources": {"query": "watchdog"},
        "grep": {"text": "watchdog"},
    }

    @pytest.fixture()
    def world(self, tmp_path, monkeypatch):
        from tests.unit.interfaces.tree_world import make_folders

        made = make_folders(tmp_path, monkeypatch, place=True)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("# Secret\n\nThe watchdog key.\n")
        (made.project / "linked").symlink_to(outside)
        (made.project / "alias").symlink_to(made.project / "a")
        # A server runs in the tree it serves.
        monkeypatch.chdir(made.project)
        return made

    @pytest.fixture()
    def tools(self, world) -> Iterator[server_module.IshTools]:
        made = server_module.IshTools(world.settings, world.project, over_http=True)
        yield made
        made.close()

    @pytest.fixture()
    def served(self, tools) -> Iterator[Running]:
        made = Running(tools.tools())
        yield made
        made.close()

    @staticmethod
    def outside_paths(world) -> list[str]:
        """Return paths out of the served trees: links, dots, and whole paths."""
        from ish import bootstrap

        top = world.project.parent.resolve()
        mount = world.base / "hwe" / "fw"
        # A path under a tree on a server, with dots up to the outside.
        ups = "/".join([".."] * len(mount.relative_to(top).parts))
        return [
            str(top / "outside"),
            str(top / "outside" / "secret.md"),
            str(top / "nowhere"),
            "../outside",
            str(world.project / ".." / "outside"),
            "a/../../outside",
            "linked",
            "linked/secret.md",
            str(world.project / "linked"),
            "hwe/local/../outside",
            f"hwe/fw/{ups}/outside",
            str(mount / ups / "outside"),
            str(bootstrap.index_dir(world.settings)),
            "~",
            "/",
        ]

    def test_each_tool_that_takes_a_path_is_checked(self, tools) -> None:
        offered = tools.tools()
        taking = {t.name for t in offered if "path" in t.schema["properties"]}
        assert taking == set(self.CALLS)

    @pytest.mark.parametrize("name", list(CALLS))
    def test_a_path_out_of_the_trees_is_refused(self, served, world, name) -> None:
        for path in self.outside_paths(world):
            arguments = {**self.CALLS[name], "path": path}
            failed, text = call_tool(served, name, arguments)
            assert failed, (name, path, text)
            assert text == server_module.not_served(path)

    @pytest.mark.skipif(
        getattr(os, "geteuid", lambda: 1)() == 0,
        reason="root reads a directory of mode 000",
    )
    def test_a_path_the_disk_cannot_read_gets_the_same_text(
        self, served, world
    ) -> None:
        """The disk gave its own error text, which named what it found.

        Below a directory nobody may read, ``exists()`` raises on Python
        3.12 and 3.13. A NUL, a name that is too long, and a loop of
        links give errors of their own.
        """
        locked = world.project / "locked"
        (locked / "inner").mkdir(parents=True)
        (world.project / "loop").symlink_to(world.project / "loop")
        outside = world.project.parent / "outside"
        (outside / "shut" / "inner").mkdir(parents=True)
        paths = [
            "locked/inner",
            "locked/nothere",
            str(outside / "shut" / "inner"),
            "a\0b",
            "x" * 5000,
            "loop",
            "loop/a",
        ]
        locked.chmod(0o000)
        (outside / "shut").chmod(0o000)
        try:
            for path in paths:
                failed, text = call_tool(served, "index_status", {"path": path})
                assert failed, path
                assert text == server_module.not_served(path)
        finally:
            locked.chmod(0o755)
            (outside / "shut").chmod(0o755)

    @pytest.mark.parametrize(
        "error",
        [
            PermissionError(13, "Permission denied", "/srv/hidden"),
            ValueError("embedded null byte"),
            RuntimeError("Symlink loop from '/srv/loop'"),
        ],
    )
    def test_an_error_of_the_disk_gets_the_same_text(
        self, served, monkeypatch, error
    ) -> None:
        """Each Python names its own errors. None of their text reaches a client."""
        from ish import bootstrap

        def fails(*_args, **_kwargs):
            raise error

        monkeypatch.setattr(bootstrap, "locate", fails)
        failed, text = call_tool(served, "index_status", {"path": "a"})
        assert failed
        assert text == server_module.not_served("a")

    @pytest.mark.parametrize(
        "error",
        [
            OSError("Cannot read /srv/private/index.sqlite"),
            KeyError("/srv/private"),
        ],
    )
    def test_an_error_of_the_server_names_nothing_of_it(
        self, served, world, monkeypatch, caplog, error
    ) -> None:
        """The text of an error named a file or a host of the server.

        A client over HTTP reads the text of a refusal, a ValueError, and
        one text for any other error. The log holds the error.
        """

        def fails(self):
            raise error

        monkeypatch.setattr(server_module.Ish, "status", fails)
        with caplog.at_level(logging.ERROR, logger="ish.mcp"):
            failed, text = call_tool(served, "index_status", {})
        assert failed
        assert text == server_module.NOT_ANSWERED
        assert "/srv/private" in caplog.text

    def test_the_server_on_stdio_gives_the_text_of_an_error(
        self, world, monkeypatch
    ) -> None:
        def fails(self):
            raise OSError("Cannot read /srv/private/index.sqlite")

        monkeypatch.setattr(server_module.Ish, "status", fails)
        tools = server_module.IshTools(world.settings, world.project)
        status = next(t for t in tools.tools() if t.name == "index_status")
        try:
            with pytest.raises(OSError, match="/srv/private"):
                status.handler({})
        finally:
            tools.close()

    def test_a_refused_refresh_creates_no_index(self, served, world) -> None:
        from ish import bootstrap

        data = bootstrap.index_dir(world.settings)
        before = sorted(data.rglob("*"))
        for path in self.outside_paths(world):
            failed, _text = call_tool(served, "refresh_index", {"path": path})
            assert failed, path
        assert sorted(data.rglob("*")) == before
        outside = world.project.parent.resolve() / "outside"
        trees = [entry.tree for entry in bootstrap.catalog(world.settings).entries()]
        assert not [tree for tree in trees if tree.is_relative_to(outside)]

    @pytest.mark.parametrize(
        ("path", "found"),
        [
            (None, "one.py"),
            ("a", "one.py"),
            ("alias", "one.py"),
            ("hwe/fw", "fw.py"),
            ("hwe", "hwe_spec.md"),
            ("hwe/local", "local.py"),
            ("sys/specs", "sys_spec.md"),
        ],
    )
    def test_a_path_in_the_tree_or_a_source_is_read(
        self, served, world, path, found
    ) -> None:
        arguments = {"query": "watchdog", "limit": 50}
        if path is not None:
            arguments["path"] = path
        failed, text = call_tool(served, "search_code", arguments)
        assert not failed, text
        assert found in text
        failed, text = call_tool(served, "sources", arguments)
        assert not failed, text
        assert "secret.md" not in text

    def test_a_place_by_its_whole_path_is_read(self, served, world) -> None:
        arguments = {"query": "watchdog", "path": str(world.place)}
        failed, text = call_tool(served, "search_code", arguments)
        assert not failed, text
        assert "local.py" in text

    def test_a_refresh_of_a_path_in_the_tree_runs(self, served, world) -> None:
        failed, text = call_tool(served, "refresh_index", {"path": "a"})
        assert not failed, text
        assert "in the background" in text

    def test_the_server_on_stdio_takes_any_path(self, world) -> None:
        tools = server_module.IshTools(world.settings, world.project)
        try:
            offered = {t.name: t.handler for t in tools.tools()}
            outside = world.project.parent / "outside"
            assert "secret.md" in offered["list_chunks"]({"path": str(outside)})
            status = offered["index_status"]({"path": "linked"})
        finally:
            tools.close()
        assert f"Index for {outside.resolve()}" in status


class TestAnIndexAboveTheServedTreeStaysOutOfAReply:
    """A filter of a call gave the chunks of the tree above the served tree.

    The catalog held an index of a parent of the tree. A search of the
    tree reads that index, narrowed to the tree. A call with a filter,
    or a server with ``hidden_types``, took the narrowing away. The scope
    of the search now holds under every filter, and the gate of the
    server drops each chunk out of the served trees.
    """

    # A word that only the file out of the served tree holds.
    MARK = "PARENT_MARK"

    @pytest.fixture()
    def tree(self, tmp_path, monkeypatch):
        from ish import bootstrap
        from ish.settings import Settings

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: embedder)
        parent = tmp_path / "parent"
        (parent / "proj" / "a").mkdir(parents=True)
        (parent / "proj" / "a" / "one.py").write_text("def watchdog():\n    pass\n")
        (parent / "private").mkdir()
        (parent / "private" / "secret.md").write_text(
            f"# Secret\n\nThe watchdog {self.MARK}.\n"
        )
        bootstrap.refresh_indexes(Settings(git=False), parent, create=True)
        monkeypatch.chdir(parent / "proj")
        return (parent / "proj").resolve()

    @staticmethod
    def serve(tree, **options):
        from ish.settings import Settings

        settings = Settings(git=False, path_labels=("notes=**",), **options)
        tools = server_module.IshTools(settings, tree, over_http=True)
        return tools, Running(tools.tools())

    @pytest.mark.parametrize("hidden", [(), ("test",)])
    @pytest.mark.parametrize(
        ("name", "arguments"),
        [
            ("sources", {"query": "watchdog"}),
            ("sources", {"query": "watchdog", "under": "a"}),
            ("sources", {"query": "watchdog", "lang": ["markdown"]}),
            ("sources", {"query": "watchdog", "type": ["doc"]}),
            ("sources", {"query": "watchdog", "label": ["notes"]}),
            ("search_code", {"query": "watchdog", "format": "text"}),
            ("search_code", {"query": "watchdog", "lang": ["markdown"]}),
            ("list", {"kind": "types", "under": "a"}),
            ("list", {"kind": "labels", "label": ["notes"]}),
            ("grep", {"text": "The watchdog"}),
            ("grep", {"text": "The watchdog", "under": "a"}),
            ("grep", {"text": "The watchdog", "label": ["notes"]}),
            ("about", {}),
            ("index_status", {}),
        ],
    )
    def test_no_reply_holds_the_tree_above(self, tree, hidden, name, arguments) -> None:
        tools, running = self.serve(tree, hidden_types=hidden)
        try:
            failed, text = call_tool(running, name, arguments)
        finally:
            running.close()
            tools.close()
        assert not failed, text
        assert self.MARK not in text
        assert "secret.md" not in text
        assert "private" not in text

    @pytest.mark.parametrize("name", ["../private/secret.md", "ln.md"])
    def test_read_file_refuses_a_file_of_the_tree_above(self, tree, name) -> None:
        """read_file gave a file that the index above holds, out of the served tree.

        ``ln.md`` is a link in the served tree to such a file. The index
        above holds the file, so the index reads the link as readable.
        """
        from ish import bootstrap
        from ish.settings import Settings

        (tree / "ln.md").symlink_to(tree.parent / "private" / "secret.md")
        bootstrap.refresh_indexes(Settings(git=False), tree.parent, create=True)
        tools, running = self.serve(tree)
        try:
            failed, text = call_tool(running, "read_file", {"file": name})
        finally:
            running.close()
            tools.close()
        assert failed
        assert text == server_module.not_served(name)
        assert self.MARK not in text

    def test_each_count_is_of_the_tree_alone(self, tree) -> None:
        tools, running = self.serve(tree)
        try:
            about = json.loads(call_tool(running, "about", {})[1])
            listed = json.loads(call_tool(running, "list", {"kind": "types"})[1])
            status = call_tool(running, "index_status", {})[1]
        finally:
            running.close()
            tools.close()
        assert about["chunks"] == 1
        assert about["types"] == {"code": 1}
        assert {e["name"]: e["chunks"] for e in listed["entries"]}["doc"] == 0
        assert "  chunks   : 1\n" in status
        assert "  files    : 1 with chunks, 0 with none\n" in status

    def test_the_age_names_no_tree_and_no_path(self, tree, monkeypatch) -> None:
        """The index belongs to the tree above, which the gate does not pass."""
        import time

        tools, running = self.serve(tree)
        (checked,) = tools._session_for(tree).checks().values()
        monkeypatch.setattr(time, "time", lambda: checked + 3 * 3600)
        try:
            status = call_tool(running, "index_status", {})[1]
        finally:
            running.close()
            tools.close()
        assert "\n  checked  : 3 h ago\n" in status
        assert str(tree.parent) not in status.replace(str(tree), "")

    def test_the_daemon_and_the_tree_above_are_not_named(self, tree) -> None:
        tools, running = self.serve(tree)
        parent = tree.parent
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says[parent] = TreeState(parent, Phase.REFRESHING, READ, 3, 9)
        try:
            shown = call_tool(running, "index_status", {})[1]
            asked = call_tool(running, "refresh_index", {})[1]
        finally:
            running.close()
            tools.close()
        assert "  refreshing: Reading 3 of 9 files\n" in shown
        assert asked == "Asked the ish daemon to refresh its tree in the background."
        assert daemon.asked[-1] == [parent]


class TestAnIncludeOutOfTheServedTreeStaysOutOfAReply:
    """A reply gave the text of a file that a served file includes.

    The index of the tree above holds a chunk with the rows of a file
    beside the served tree. The gate passes the chunk, because the file
    that includes the rows is served.
    """

    # A word that only the included file holds.
    MARK = "INCLUDED_MARK"

    @pytest.fixture()
    def tree(self, tmp_path, monkeypatch) -> Path:
        from ish import bootstrap
        from ish.settings import Settings

        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: embedder)
        parent = (tmp_path / "parent").resolve()
        (parent / "proj").mkdir(parents=True)
        (parent / "shared").mkdir()
        row = f"The Automatic {self.MARK} Exposure (AME) row.\n"
        (parent / "shared" / "rows.adoc").write_text(row * 60)
        (parent / "proj" / "spec.adoc").write_text(
            "= Watchdog\n\nThe AME prose.\n\n"
            "include::../shared/rows.adoc[]\n\nThe end.\n"
        )
        bootstrap.refresh_indexes(Settings(git=False), parent, create=True)
        monkeypatch.chdir(parent / "proj")
        return parent / "proj"

    CALLS = (
        ("search_code", {"query": "watchdog", "format": "text"}),
        ("search_code", {"query": "watchdog"}),
        ("search_code", {"query": "AME kind:table", "format": "text"}),
        ("sources", {"query": "watchdog AME"}),
        ("sources", {"query": "AME kind:table"}),
        ("list_chunks", {"format": "text"}),
        ("list_chunks", {}),
        ("list", {"kind": "types"}),
        ("list", {"kind": "sources"}),
        ("about", {}),
        ("index_status", {}),
        ("complete_filter", {"query": "under:/"}),
        ("read_file", {"file": "spec.adoc"}),
        ("grep", {"text": "row", "context": 20}),
    )

    @pytest.mark.parametrize("warm", [False, True])
    @pytest.mark.parametrize(("name", "arguments"), CALLS)
    def test_no_reply_holds_the_included_text(
        self, tree, warm, name, arguments
    ) -> None:
        from ish.settings import Settings

        settings = Settings(git=False, ask_warm=warm)
        tools = server_module.IshTools(settings, tree, over_http=True)
        running = Running(tools.tools())
        try:
            failed, text = call_tool(running, name, arguments)
        finally:
            running.close()
            tools.close()
        assert not failed, text
        assert self.MARK not in text
        assert str(tree.parent / "shared") not in text

    def test_a_local_reply_holds_it(self, tree) -> None:
        """The chunk is there, so the server is what leaves its text out."""
        from ish.settings import Settings

        tools = server_module.IshTools(Settings(git=False), tree)
        try:
            text = tools.sources({"query": "watchdog AME"})
        finally:
            tools.close()
        assert self.MARK in text


class TestALinkOutOfTheServedTreeStaysOutOfAReply:
    """A link to a file outside the tree gave that file over HTTP.

    The scan of a tree follows a link to a file, so the index of the
    tree holds the text of the file it points to. A server over HTTP
    gave that text through its tree. The gate now drops each chunk whose
    path resolves out of the served trees, and each directory of a link
    that points out. The index stays as the scan made it.
    """

    # A word that only the file out of the served tree holds.
    MARK = "OUTSIDE_MARK"

    @pytest.fixture()
    def world(self, tmp_path, monkeypatch):
        from ish import bootstrap
        from tests.unit.interfaces.tree_world import make_folders

        made = make_folders(tmp_path, monkeypatch, place=True)
        outside = tmp_path / "outside"
        (outside / "deeper").mkdir(parents=True)
        (outside / "secret.md").write_text(f"# Secret\n\nThe watchdog {self.MARK}.\n")
        (made.project / "filelink.md").symlink_to(outside / "secret.md")
        (made.project / "dirlink").symlink_to(outside)
        bootstrap.refresh_indexes(made.settings, made.project, create=True)
        monkeypatch.chdir(made.project)
        return made

    @pytest.fixture()
    def served(self, world) -> Iterator[Running]:
        tools = server_module.IshTools(world.settings, world.project, over_http=True)
        made = Running(tools.tools())
        yield made
        made.close()
        tools.close()

    @pytest.fixture()
    def local(self, world) -> Iterator[server_module.IshTools]:
        made = server_module.IshTools(world.settings, world.project)
        yield made
        made.close()

    def test_the_index_holds_the_file_of_the_link(self, local) -> None:
        """The scan stays as it is: a local search reads the link."""
        found = local.search({"query": "watchdog", "format": "text", "limit": 50})
        assert self.MARK in found

    @pytest.mark.parametrize(
        ("name", "arguments"),
        [
            ("search_code", {"query": "watchdog", "format": "text", "limit": 50}),
            ("sources", {"query": "watchdog", "limit": 50}),
            ("grep", {"text": "The watchdog"}),
            ("list_chunks", {"format": "text"}),
            ("list", {"kind": "types"}),
            ("list", {"kind": "sources"}),
            ("about", {}),
            ("index_status", {}),
        ],
    )
    def test_no_reply_holds_the_file_of_the_link(self, served, name, arguments) -> None:
        failed, text = call_tool(served, name, arguments)
        assert not failed, text
        assert self.MARK not in text
        assert "filelink" not in text

    def test_read_file_refuses_the_file_of_the_link(self, served) -> None:
        """read_file gave the whole text of a file that a link points out to."""
        asked = {"file": "filelink.md"}
        failed, text = call_tool(served, "read_file", asked)
        assert failed
        assert text == server_module.not_served("filelink.md")
        assert self.MARK not in text

    def test_read_file_asks_the_gate_when_the_trees_of_a_read_hold_the_file(
        self, served, world, tmp_path, monkeypatch
    ) -> None:
        """read_file asks the gate also when readable() allows the file.

        A tree that a search reads, such as the tree of a covering index,
        can hold a file that the server does not serve. The file read of
        the link is then readable, and only the gate refuses it.
        """
        from ish.interfaces.python.api import Ish

        trees = Ish._trees
        monkeypatch.setattr(
            Ish, "_trees", lambda self: [*trees(self), tmp_path / "outside"]
        )
        failed, text = call_tool(served, "read_file", {"file": "filelink.md"})
        assert failed
        assert text == server_module.not_served("filelink.md")
        assert self.MARK not in text

    def test_read_file_still_reads_a_served_file(self, served, world) -> None:
        failed, text = call_tool(served, "read_file", {"file": "a/one.py"})
        assert not failed, text
        assert json.loads(text)["text"] == "def one():\n    pass\n"

    def test_each_count_leaves_the_link_out(self, served, local) -> None:
        held = json.loads(local.about({}))["here"]["chunks"]
        about = json.loads(call_tool(served, "about", {})[1])
        assert about["chunks"] == held - 1
        status = call_tool(served, "index_status", {})[1]
        assert f"  chunks   : {held - 1}\n" in status

    def test_a_directory_of_a_link_out_is_not_offered(self, served, local) -> None:
        asked = {"query": "under:/"}
        here = json.loads(local.complete_filter(asked))["candidates"]
        assert {"/dirlink/", "/dirlink/deeper/"} <= set(here)
        failed, text = call_tool(served, "complete_filter", asked)
        assert not failed, text
        assert "dirlink" not in text

    @pytest.mark.parametrize("word", ["under:/dirl", "under:/dirlink/deep"])
    def test_a_half_typed_directory_of_a_link_out_is_not_known(
        self, served, world, word: str
    ) -> None:
        """A client could spell a directory outside the tree, a letter at a time."""
        stdio = server_module.IshTools(world.settings, world.project)
        asked = {"query": f"watchdog {word}"}
        try:
            search = next(t for t in stdio.tools() if t.name == "search_code")
            assert search.handler(asked).meta["typing"] is True  # type: ignore[attr-defined]
        finally:
            stdio.close()
        params = {"name": "search_code", "arguments": asked}
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        meta = served.post(message)[1]["result"]["_meta"]
        # The text repeats the query of the client, and names no other path.
        assert meta == {
            "results": [],
            "entries": [],
            "nothing": {
                "text": f"No results for watchdog with {word}.",
                "step": f"Remove {word} to search all.",
            },
        }

    def test_about_names_no_place_of_a_source(self, served, local, world) -> None:
        """about over HTTP sent where each source is, as list did before."""
        here = json.loads(local.about({}))["here"]["sources"]
        assert all("where" in source for source in here)
        failed, text = call_tool(served, "about", {})
        assert not failed, text
        sources = json.loads(text)["sources"]
        assert {source["name"] for source in sources} == {s["name"] for s in here}
        assert all("where" not in source for source in sources)
        assert "svn.example.invalid" not in text
        assert str(world.place) not in text

    def test_the_status_names_no_file_of_the_server(self, served, local) -> None:
        assert "  file     :" in local.index_status({})
        status = call_tool(served, "index_status", {})[1]
        assert "  file     :" not in status
        assert "  index    :" not in status


class TestALinkThatComesDuringACallStaysOutOfAReply:
    """A reply gave the text of a file that became a link during the call.

    The gate judges the path of a chunk once a call, and the text is read
    after that. The read now opens the file that the gate judged.
    """

    # A word that only the file out of the served tree holds.
    MARK = "OUTSIDE_MARK"
    PART = ("sub", "sub/page.md")

    @pytest.fixture()
    def tree(self, tmp_path, monkeypatch) -> Path:
        from ish import bootstrap
        from ish.settings import Settings

        embedder = TestSourcesOverHttp.Embedder()
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: embedder)
        home = tmp_path.resolve()
        for top, word in (("tree", "inner"), ("outside", self.MARK)):
            (home / top / "sub").mkdir(parents=True)
            page = f"# Page\n\nThe watchdog {word} text.\n"
            (home / top / "sub" / "page.md").write_text(page)
        bootstrap.refresh_indexes(Settings(git=False), home / "tree", create=True)
        monkeypatch.chdir(home / "tree")
        return home / "tree"

    @pytest.fixture()
    def served(self, tree) -> Iterator[Running]:
        from ish.settings import Settings

        tools = server_module.IshTools(Settings(git=False), tree, over_http=True)
        made = Running(tools.tools())
        yield made
        made.close()
        tools.close()

    CALLS = (
        ("search_code", {"query": "watchdog", "format": "text"}),
        ("search_code", {"query": "watchdog", "format": "json"}),
        ("sources", {"query": "watchdog"}),
        ("read_file", {"file": "sub/page.md"}),
        ("grep", {"text": "The watchdog"}),
    )

    def reply(self, served: Running, name: str, arguments: dict) -> str:
        """Return the whole reply of a call, with the data beside its text."""
        params = {"name": name, "arguments": arguments}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        status, reply = served.post(call)
        assert status == 200
        return json.dumps(reply)

    @pytest.mark.parametrize("part", PART)
    @pytest.mark.parametrize(("name", "arguments"), CALLS)
    def test_no_reply_holds_the_text_of_the_link(
        self, tree, served, monkeypatch, name, arguments, part
    ) -> None:
        from ish.application.files import Served

        gate = Served.__call__
        page = tree / "sub" / "page.md"
        waiting = [part]

        def passed(asked: Served, path: Path) -> bool:
            answer = gate(asked, path)
            while answer and path == page and waiting:
                swapped = waiting.pop()
                (tree / swapped).rename(tree.parent / "kept")
                (tree / swapped).symlink_to(tree.parent / "outside" / swapped)
            return answer

        monkeypatch.setattr(Served, "__call__", passed)
        text = self.reply(served, name, arguments)
        # The gate passed the path, and the path leads out now.
        assert not waiting
        assert self.MARK in page.read_text()
        assert self.MARK not in text
        assert str(tree.parent / "outside") not in text

    @pytest.mark.parametrize("part", PART)
    def test_the_order_of_a_search_reads_no_text_of_the_link(
        self, tree, served, monkeypatch, part
    ) -> None:
        """A search reads its candidates, and their words decide the order."""
        from ish import bootstrap

        read = bootstrap.texts_for_ranking
        found = []

        def swapped(chunks, most, **options):
            found.append(read(chunks, most, **options))
            (tree / part).rename(tree.parent / "kept")
            (tree / part).symlink_to(tree.parent / "outside" / part)
            found.append(read(chunks, most, **options))
            return found[-1]

        monkeypatch.setattr(bootstrap, "texts_for_ranking", swapped)
        self.reply(served, "search_code", {"query": "watchdog text"})
        before, after = (" ".join(texts.values()) for texts in found)
        assert "inner" in before
        assert self.MARK in (tree / "sub" / "page.md").read_text()
        assert after == ""

    @pytest.mark.parametrize(("name", "arguments"), CALLS)
    def test_the_same_call_gives_the_text_of_the_file(
        self, served, name, arguments
    ) -> None:
        assert "inner" in self.reply(served, name, arguments)


PASSWORD = "hunter2-EXAMPLE"


class Desk:
    """A sign-in desk with one method, which records who asked."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    def methods(self) -> list[str]:
        return ["directory"]

    def sign_in(self, method: str, user: str, password: str):
        from ish.application.access import Granted
        from ish.application.ports.authenticator import (
            SignInRefused,
            SignInUnavailable,
        )

        self.asked.append((method, user))
        if not user:
            raise ValueError("Give a user name.")
        if password == "down-EXAMPLE":
            raise SignInUnavailable("The directory cannot be reached.")
        if password == "often-EXAMPLE":
            from ish.application.ports.authenticator import SignInLimited

            raise SignInLimited("Too many failed sign-ins for reader.")
        if password != PASSWORD:
            raise SignInRefused("The directory refused the user name or the password.")
        return Granted("login-token-EXAMPLE", user, 2_000_000_000.0)


class TestSignInPath:
    """`/login` lists the methods, and gives a login token for a password."""

    @pytest.fixture()
    def desk(self) -> Iterator[tuple[str, Desk]]:
        made = Desk()
        transport = HttpTransport("127.0.0.1", 0, ADMIT, made)
        thread = threading.Thread(
            target=transport.serve, args=(Server("t", "0", []),), daemon=True
        )
        thread.start()
        assert transport.ready.wait(5)
        assert transport.address is not None
        host, port = transport.address
        yield f"http://{host}:{port}", made
        transport.stop()
        thread.join(5)

    def _send(
        self, url: str, body: bytes | None = None, kind: str = "application/json"
    ) -> tuple[int, dict]:
        request = urllib.request.Request(
            f"{url}/login",
            data=body,
            method="GET" if body is None else "POST",
            headers={"Content-Type": kind},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def _sign_in(self, url: str, **fields: object) -> tuple[int, dict]:
        asked = {"method": "directory", "user": "reader", "password": PASSWORD}
        return self._send(url, json.dumps(asked | fields).encode())

    def test_a_get_lists_the_methods_with_no_token(self, desk) -> None:
        url, _ = desk
        assert self._send(url) == (200, {"methods": ["directory"]})

    def test_a_password_the_desk_accepts_gives_a_token(self, desk) -> None:
        url, made = desk
        assert self._sign_in(url) == (
            200,
            {"token": "login-token-EXAMPLE", "user": "reader", "expires": 2e9},
        )
        assert made.asked == [("directory", "reader")]

    def test_a_refusal_is_401_with_its_reason(self, desk) -> None:
        url, _ = desk
        assert self._sign_in(url, password="wrong-EXAMPLE") == (
            401,
            {"error": "The directory refused the user name or the password."},
        )

    def test_a_directory_that_is_down_is_503(self, desk) -> None:
        url, _ = desk
        assert self._sign_in(url, password="down-EXAMPLE") == (
            503,
            {"error": "The directory cannot be reached."},
        )

    def test_a_user_over_the_limit_is_429(self, desk) -> None:
        url, _ = desk
        assert self._sign_in(url, password="often-EXAMPLE") == (
            429,
            {"error": "Too many failed sign-ins for reader."},
        )

    def test_a_request_the_desk_cannot_take_is_400(self, desk) -> None:
        url, _ = desk
        assert self._sign_in(url, user="") == (400, {"error": "Give a user name."})

    @pytest.mark.parametrize(
        "body",
        [
            b"not json",
            b"[1, 2]",
            b'{"method": "directory", "user": "reader"}',
            b'{"method": "directory", "user": "reader", "password": 7}',
        ],
    )
    def test_a_body_that_is_not_a_sign_in_is_400(self, body: bytes, desk) -> None:
        url, made = desk
        status, reply = self._send(url, body)
        assert status == 400
        assert reply["error"].startswith("Send a JSON object with the method")
        assert made.asked == []

    @pytest.mark.parametrize(
        "kind",
        [
            "text/plain",
            "text/plain; application/json",
            "application/x-www-form-urlencoded",
            "multipart/form-data; boundary=x",
            "",
        ],
    )
    def test_a_type_that_a_page_of_another_site_can_send_is_415(
        self, kind: str, desk
    ) -> None:
        """A browser sends these types to another site and asks it nothing first."""
        url, made = desk
        asked = {"method": "directory", "user": "reader", "password": PASSWORD}
        assert self._send(url, json.dumps(asked).encode(), kind) == (
            415,
            {"error": "Send the sign-in with Content-Type: application/json."},
        )
        assert made.asked == []

    @pytest.mark.parametrize(
        "kind", ["application/json; charset=utf-8", "Application/JSON"]
    )
    def test_the_json_type_takes_a_parameter_and_any_case(
        self, kind: str, desk
    ) -> None:
        url, made = desk
        asked = {"method": "directory", "user": "reader", "password": PASSWORD}
        assert self._send(url, json.dumps(asked).encode(), kind)[0] == 200
        assert made.asked == [("directory", "reader")]

    def test_a_body_too_large_is_413(self, desk) -> None:
        url, made = desk
        request = urllib.request.Request(f"{url}/login", data=b"{}", method="POST")
        request.add_header("Content-Length", str(MAX_BODY_BYTES + 1))
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=10)
        assert refused.value.code == 413
        assert made.asked == []

    def test_no_line_of_the_log_holds_the_password(self, desk, caplog) -> None:
        url, _ = desk
        with caplog.at_level(logging.DEBUG, logger="ish"):
            self._sign_in(url)
            self._sign_in(url, password="wrong-EXAMPLE")
        # The log is not empty, so the checks below read the lines it wrote.
        assert "POST /login" in caplog.text
        assert PASSWORD not in caplog.text
        assert "wrong-EXAMPLE" not in caplog.text
        assert "login-token-EXAMPLE" not in caplog.text
        assert "Signed reader in, until 2033-05-18 03:33 UTC" in caplog.text

    def test_a_server_with_no_desk_has_no_sign_in_path(self, running: Running) -> None:
        get = urllib.request.Request(f"{running.url}/login")
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(get, timeout=10)
        assert refused.value.code == 405
        assert running.post(b"{}", path="/login")[0] == 404


class TestAudit:
    """A tool call over HTTP names who made it, and never what it asked."""

    def test_the_static_token_calls_a_tool(self, running: Running, caplog) -> None:
        with caplog.at_level(logging.INFO, logger="ish.audit"):
            running.post(_call("hello"))
        assert [r.getMessage() for r in caplog.records if r.name == "ish.audit"] == [
            "token calls hello"
        ]


class TestNoTracebackHoldsAPassword:
    """An error the server did not expect names its type, and never its text."""

    @pytest.fixture()
    def served(self) -> Iterator[tuple[str, list]]:
        from ish.application.ports.authenticator import Identity

        class Broken(Desk):
            def sign_in(self, method, user, password):
                raise RuntimeError(f"the directory choked on {password}")

        def admit(bearer: str):
            if bearer == "boom-EXAMPLE":
                raise RuntimeError(f"the store choked on {bearer}")
            return Identity("token", "token") if bearer == TOKEN else None

        class Crashing:
            def handle_line(self, line: str, who: str = ""):
                raise RuntimeError(f"the handler choked on {line}")

        transport = HttpTransport("127.0.0.1", 0, admit, Broken())
        thread = threading.Thread(
            target=transport.serve, args=(Crashing(),), daemon=True
        )
        thread.start()
        assert transport.ready.wait(5)
        assert transport.address is not None
        host, port = transport.address
        yield f"http://{host}:{port}", []
        transport.stop()
        thread.join(5)

    def _post(self, url: str, path: str, body: bytes, token: str = "") -> int:
        request = urllib.request.Request(f"{url}{path}", data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except (urllib.error.URLError, OSError):
            # The server closed the connection with no reply.
            return 0

    def test_a_sign_in_method_that_fails_shows_no_password(
        self, served, caplog, capfd
    ) -> None:
        url, _ = served
        body = json.dumps(
            {"method": "directory", "user": "reader", "password": PASSWORD}
        )
        with caplog.at_level(logging.DEBUG, logger="ish"):
            assert self._post(url, "/login", body.encode()) == 500
        assert "A sign-in with directory failed with RuntimeError." in caplog.text
        assert PASSWORD not in caplog.text + capfd.readouterr().err

    def test_a_check_of_a_token_that_fails_shows_no_token(
        self, served, caplog, capfd
    ) -> None:
        url, _ = served
        with caplog.at_level(logging.DEBUG, logger="ish"):
            assert self._post(url, "/mcp", b"{}", token="boom-EXAMPLE") == 500
        assert "The check of a token failed with RuntimeError." in caplog.text
        assert "boom-EXAMPLE" not in caplog.text + capfd.readouterr().err

    def test_a_request_that_fails_after_the_check_shows_no_text(
        self, served, caplog, capfd
    ) -> None:
        url, _ = served
        with caplog.at_level(logging.DEBUG, logger="ish"):
            self._post(
                url, "/mcp", b'{"secret": "' + PASSWORD.encode() + b'"}', token=TOKEN
            )
        assert "A request from 127.0.0.1 failed with RuntimeError." in caplog.text
        shown = caplog.text + capfd.readouterr().err
        assert PASSWORD not in shown
        assert "Traceback" not in shown


class TestABodyLengthThatIsNoCount:
    """`/login` needs no token, so a length that is not a count stops there."""

    @pytest.mark.parametrize("length", ["-1", "abc", "1e3"])
    def test_it_is_400_and_nothing_is_read(self, length: str) -> None:
        import http.client

        desk = Desk()
        transport = HttpTransport("127.0.0.1", 0, ADMIT, desk)
        thread = threading.Thread(
            target=transport.serve, args=(Server("t", "0", []),), daemon=True
        )
        thread.start()
        try:
            assert transport.ready.wait(5)
            assert transport.address is not None
            host, port = transport.address
            connection = http.client.HTTPConnection(host, port, timeout=10)
            connection.putrequest("POST", "/login")
            connection.putheader("Content-Length", length)
            connection.endheaders()
            assert connection.getresponse().status == 400
            connection.close()
        finally:
            transport.stop()
            thread.join(5)
        assert desk.asked == []


class TestStalledClients:
    """A client that opens connections before any sign-in holds no thread for long."""

    def _serve(self, monkeypatch, **limits) -> Iterator[tuple[str, int]]:
        from ish.interfaces.mcp import transport as transport_module

        for name, value in limits.items():
            monkeypatch.setattr(transport_module, name, value)
        transport = HttpTransport("127.0.0.1", 0, ADMIT, Desk())
        thread = threading.Thread(
            target=transport.serve, args=(Server("t", "0", []),), daemon=True
        )
        thread.start()
        assert transport.ready.wait(5)
        assert transport.address is not None
        yield transport.address
        transport.stop()
        thread.join(5)

    def test_a_connection_that_sends_nothing_is_closed(self, monkeypatch) -> None:
        import socket

        for host, port in self._serve(monkeypatch, SOCKET_SECONDS=0.2):
            stalled = socket.create_connection((host, port), timeout=5)
            stalled.sendall(b"POST /login HTTP/1.1\r\nContent-Length: 100\r\n\r\n")
            # The server closes the socket, so the read ends with no bytes.
            assert stalled.recv(1024) == b""
            stalled.close()

    def test_connections_over_the_cap_are_closed_at_once(self, monkeypatch) -> None:
        import socket

        for host, port in self._serve(monkeypatch, MAX_CONNECTIONS=2):
            held = [socket.create_connection((host, port), timeout=5) for _ in range(2)]
            for each in held:
                each.sendall(b"POST /login HTTP/1.1\r\n")
            extra = socket.create_connection((host, port), timeout=5)
            assert extra.recv(1024) == b""
            for each in [*held, extra]:
                each.close()

    def test_a_connection_whose_thread_fails_to_start_frees_its_slot(
        self, monkeypatch
    ) -> None:
        import socketserver

        original = socketserver.ThreadingMixIn.process_request
        failed: list[bool] = []

        def once(self, request, client_address):
            if not failed:
                failed.append(True)
                raise RuntimeError("no thread")
            return original(self, request, client_address)

        monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request", once)
        for host, port in self._serve(monkeypatch, MAX_CONNECTIONS=1):
            for attempt in range(2):
                try:
                    url = f"http://{host}:{port}/login"
                    with urllib.request.urlopen(url, timeout=5) as reply:
                        assert json.loads(reply.read()) == {"methods": ["directory"]}
                except OSError:
                    assert attempt == 0
        assert failed == [True]

    @pytest.mark.parametrize("length", ["²", "1" * 13])
    def test_a_length_that_is_no_plain_count_is_400(
        self, length: str, monkeypatch
    ) -> None:
        import http.client

        for host, port in self._serve(monkeypatch):
            connection = http.client.HTTPConnection(host, port, timeout=10)
            connection.putrequest("POST", "/login")
            connection.putheader("Content-Length", length.encode("utf-8"))
            connection.endheaders()
            assert connection.getresponse().status == 400
            connection.close()


class TestARequestThatArrivesSlowly:
    """The headers and the body of one request get one time limit in all."""

    @staticmethod
    def _serve(clock, tools=()) -> tuple[HttpTransport, threading.Thread]:
        transport = HttpTransport("127.0.0.1", 0, ADMIT, Desk(), clock=clock)
        thread = threading.Thread(
            target=transport.serve, args=(Server("t", "0", list(tools)),), daemon=True
        )
        thread.start()
        assert transport.ready.wait(5)
        return transport, thread

    @pytest.mark.parametrize(
        "part",
        [
            b"POST /login HTTP/1.1\r\nX-Name: ",
            b"POST /login HTTP/1.1\r\nContent-Length: 100\r\n\r\n",
        ],
        ids=["headers", "body"],
    )
    def test_a_client_that_sends_a_byte_now_and_then_is_closed(self, part) -> None:
        import socket

        # Each read is 20 s after the last one. No single wait is over the
        # limit of a socket, and the second read is over the limit in all.
        moments = iter(range(0, 1000, 20))
        transport, thread = self._serve(lambda: float(next(moments)))
        assert transport.address is not None
        with socket.create_connection(transport.address, timeout=5) as slow:
            slow.sendall(part)
            assert slow.recv(1024) == b""
        transport.stop()
        thread.join(5)

    def test_the_time_of_the_work_does_not_count(self) -> None:
        now = [0.0]

        def work(_arguments) -> str:
            now[0] += 3600
            return "done"

        tool = Tool("slow", "Work for an hour.", {"type": "object"}, work)
        made = Running([tool], clock=lambda: now[0])
        try:
            status, body = made.post(_call("slow"))
        finally:
            made.close()
        assert status == 200
        assert body is not None
        assert body["result"]["content"][0]["text"] == "done"

    def test_a_read_gets_the_time_that_is_left(self) -> None:
        from ish.interfaces.mcp import transport as transport_module

        limits: list[float] = []

        class Connection:
            def settimeout(self, seconds: float) -> None:
                limits.append(seconds)

            def recv_into(self, buffer) -> int:
                buffer[:1] = b"a"
                return 1

        now = [100.0]
        reader = transport_module._Incoming(cast(Any, Connection()), lambda: now[0])
        assert reader.readinto(bytearray(4)) == 1
        now[0] += transport_module.REQUEST_SECONDS - 2
        assert reader.readinto(bytearray(4)) == 1
        # The reply after each read gets the whole time of a socket.
        whole = transport_module.SOCKET_SECONDS
        assert limits == [whole, whole, 2, whole]
        now[0] += 2
        with pytest.raises(TimeoutError):
            reader.readinto(bytearray(4))


HELLO = [Tool("hello", "Say hello.", {"type": "object"}, lambda a: "hi")]


class TestAuthCheck:
    """A web server asks /auth whether a token is admitted, for files beside /mcp."""

    def test_an_admitted_token_gets_204_and_runs_nothing(self, running) -> None:
        status, headers = running.get("/auth")
        assert status == 204
        assert running.calls == []
        # The service that asked passes on who it was.
        assert headers["X-Ish-Method"] == "token"
        assert headers["X-Ish-User"]

    @pytest.mark.parametrize(
        ("user", "named"),
        [("alice", "alice"), ("bad\r\nX-Admin: yes", None), ("Åsa", None), ("", None)],
    )
    def test_a_user_name_is_passed_on_only_when_safe_in_a_header(
        self, user, named
    ) -> None:
        from ish.application.ports.authenticator import Identity

        made = Running(HELLO, admit=lambda bearer: Identity(user, "ldap"))
        try:
            status, headers = made.get("/auth")
            assert status == 204
            assert headers.get("X-Ish-User") == named
            assert "X-Admin" not in headers
        finally:
            made.close()

    @pytest.mark.parametrize("token", [None, "wrong-token-EXAMPLE"])
    def test_any_other_gets_401(self, running, token) -> None:
        status, headers = running.get("/auth", token=token)
        assert status == 401
        assert headers.get("WWW-Authenticate") == "Bearer"

    def test_a_check_that_fails_gets_500(self) -> None:
        def broken(bearer: str):
            raise RuntimeError("directory down")

        made = Running(HELLO, admit=broken)
        try:
            assert made.get("/auth")[0] == 500
        finally:
            made.close()

    def test_another_path_is_refused(self, running) -> None:
        assert running.get("/other")[0] == 405


class TestTrustedProxy:
    """With trusted networks, a request from another address runs nothing."""

    def test_an_address_outside_them_gets_403(self) -> None:
        import ipaddress

        made = Running(HELLO, trusted=(ipaddress.ip_network("10.9.0.0/16"),))
        try:
            assert made.post(_call("hello"))[0] == 403
            assert made.get("/auth")[0] == 403
            assert made.get("/login")[0] == 403
            assert made.calls == []
        finally:
            made.close()

    def test_addresses_outside_them_take_no_slot_of_a_user(self, monkeypatch) -> None:
        import http.client
        import ipaddress
        import socket

        from ish.interfaces.mcp import transport as transport_module

        monkeypatch.setattr(transport_module, "MAX_CONNECTIONS", 1)
        monkeypatch.setattr(transport_module, "MAX_REFUSALS", 2)
        made = Running(HELLO, trusted=(ipaddress.ip_network("127.0.0.2/32"),))
        address = made.transport.address
        assert address is not None
        held = [socket.create_connection(address, timeout=5) for _ in range(2)]
        try:
            for each in held:
                each.sendall(b"POST /mcp HTTP/1.1\r\nX-Name: ")
            # A third one finds no slot and is closed at once.
            with socket.create_connection(address, timeout=5) as extra:
                assert extra.recv(1024) == b""
            user = http.client.HTTPConnection(
                *address, timeout=5, source_address=("127.0.0.2", 0)
            )
            user.request("GET", "/auth", headers={"Authorization": f"Bearer {TOKEN}"})
            assert user.getresponse().status == 204
            user.close()
        finally:
            for each in held:
                each.close()
            made.close()

    def test_an_address_inside_them_is_served(self) -> None:
        import ipaddress

        made = Running(HELLO, trusted=(ipaddress.ip_network("127.0.0.0/8"),))
        try:
            assert made.post(_call("hello"))[0] == 200
            assert made.get("/auth")[0] == 204
        finally:
            made.close()

    @pytest.mark.parametrize(
        ("peer", "served"),
        [("::ffff:172.18.0.3", True), ("::1", False), ("not an address", False)],
    )
    def test_an_ipv4_address_in_ipv6_counts_as_ipv4(self, peer, served) -> None:
        import ipaddress

        transport = HttpTransport(
            "127.0.0.1", 0, ADMIT, trusted=(ipaddress.ip_network("172.18.0.0/16"),)
        )
        handler = transport._handler_for(Server("test", "0", HELLO))
        request = object.__new__(handler)
        request.client_address = (peer, 4000)
        replied: list[int] = []
        request._reply = lambda status, *rest, **named: replied.append(status)
        assert request._from_trusted() is served
        assert replied == ([] if served else [403])


class TestAProxyLetsASignInListenOnANetwork:
    def _signing_in(self, monkeypatch, tmp_path) -> None:
        TestEntryPoint()._with_a_sign_in(monkeypatch, tmp_path)

    def test_trusted_networks_let_it_listen_and_reach_the_transport(
        self, monkeypatch, tmp_path
    ) -> None:
        self._signing_in(monkeypatch, tmp_path)
        monkeypatch.setenv("ISH_TRUSTED_PROXY", "172.18.0.0/16")
        built: list = []

        def serve(self, server) -> None:
            built.append(self._trusted)

        monkeypatch.setattr(HttpTransport, "serve", serve)
        assert server_module.main(["--http", "0.0.0.0:8765"]) == 0
        assert [str(net) for net in built[0]] == ["172.18.0.0/16"]

    def test_a_text_that_is_no_network_is_named(
        self, monkeypatch, tmp_path, caplog
    ) -> None:
        self._signing_in(monkeypatch, tmp_path)
        monkeypatch.setenv("ISH_TRUSTED_PROXY", "the proxy")
        assert server_module.main(["--http", "0.0.0.0:8765"]) == 1
        assert caplog.messages[-1] == (
            "trusted_proxy 'the proxy' is no network. Write one such as 172.18.0.0/16."
        )

"""Test the git source against a server on this machine that sends too much."""

import hashlib
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.file_source.git import GitSource
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git import _transport as transport
from ish.application.ports.file_source import FileSourceError
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.adapters.file_source.git.local_server import LocalServer, Repository

MB = 2**20
# What the server is ready to send after the size of a chunk that is not
# valid. A socket of this machine holds a few MB, so a client that stops at
# a limit of 1 MB leaves most of it unsent.
ENDLESS_MB = 64
SLIDES = b"PK\x03\x04 slides"
OID = hashlib.sha256(SLIDES).hexdigest()
POINTER = (
    f"version https://git-lfs.github.com/spec/v1\noid sha256:{OID}\n"
    f"size {len(SLIDES)}\n"
)
# Each request of a source, by the end of its path or by its command.
REFS, LS_REFS, FETCH, BATCH, OBJECT = "info/refs", "ls-refs", "fetch", "batch", "object"


class HostileServer:
    """Serve each repository of *folder* over HTTP, by the name of its directory.

    *endless* names, for a repository, the kind of the request that gets
    a chunk of a negative size and then ``ENDLESS_MB`` of zeros, and the
    status of that answer.
    """

    def __init__(self, folder: Path) -> None:
        self.endless: dict[str, tuple[str, int]] = {}
        self.sent = 0
        self.ended = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 20

            def do_GET(self) -> None:
                outer.answer(self, folder, None)

            def do_POST(self) -> None:
                length = int(self.headers["Content-Length"])
                outer.answer(self, folder, self.rfile.read(length))

            def log_message(self, format, *args) -> None:
                return None

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def answer(self, handler, folder: Path, body: bytes | None) -> None:
        name, _, path = handler.path.lstrip("/").partition("/")
        name = name.removesuffix(".git")
        kind = next((k for k in (BATCH, OBJECT) if path.endswith(k)), None)
        server = LocalServer(Repository(folder / name))
        if kind is None:
            data = server(path, body, 0)
            kind = REFS if body is None else server.requests[0]
        elif kind == BATCH:
            download = {"href": f"{self.url}/{name}/{OBJECT}"}
            entry = {"oid": OID, "actions": {"download": download}}
            data = json.dumps({"objects": [entry]}).encode()
        else:
            data = SLIDES
        asked, status = self.endless.get(name, ("", 200))
        if kind == asked:
            self._send_without_end(handler, status)
            return
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def _send_without_end(self, handler, status: int) -> None:
        handler.close_connection = True
        try:
            handler.send_response(status)
            handler.send_header("Transfer-Encoding", "chunked")
            handler.end_headers()
            handler.wfile.write(b"-1\r\n")
            for _ in range(ENDLESS_MB):
                handler.wfile.write(bytes(MB))
                self.sent += MB
        except OSError:
            # The client closed the connection.
            pass
        finally:
            self.ended.set()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def hostile(tmp_path: Path, monkeypatch) -> Iterator[HostileServer]:
    """Yield a server with two repositories, and low limits on each answer."""
    for name in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(limits, "PACK_BYTES", MB)
    monkeypatch.setattr(limits, "REFS_BYTES", MB)
    monkeypatch.setattr(limits, "BATCH_BYTES", MB)
    for name in ("good", "bad"):
        repository = Repository(tmp_path / "served" / name)
        repository.write("a.md", "# A\n\nThe watchdog.\n")
        repository.write("deck.pptx", POINTER)
        repository.commit()
    server = HostileServer(tmp_path / "served")
    yield server
    for kept in transport.CONNECTIONS._idle.values():
        for _, connection in kept:
            connection.close()
    transport.CONNECTIONS.forget()
    server.close()


def listing(source: GitSource) -> None:
    source.listing()


def reading(name: str) -> Callable[[GitSource], None]:
    def read(source: GitSource) -> None:
        source.read(name)

    return read


class TestAChunkOfANegativeSize:
    """A read of a number of bytes gave the whole stream for such a chunk.

    http.client takes a negative size as the size of the chunk. So
    ``read(n)`` read to the end of the stream, past every limit, and the
    memory of the process ended.
    """

    @pytest.mark.parametrize("status", [200, 500])
    @pytest.mark.parametrize(
        ("kind", "act"),
        [
            (REFS, listing),
            (LS_REFS, listing),
            (FETCH, listing),
            (BATCH, reading("deck.pptx")),
            (OBJECT, reading("deck.pptx")),
        ],
        ids=["refs", "ls-refs", "pack", "lfs-batch", "lfs-object"],
    )
    def test_the_read_stops_at_the_limit(self, hostile, kind, act, status) -> None:
        source = GitSource(f"{hostile.url}/bad")
        if act is not listing:
            source.listing()
        hostile.endless["bad"] = (kind, status)
        with pytest.raises(FileSourceError):
            act(source)
        assert hostile.ended.wait(30)
        assert hostile.sent < ENDLESS_MB * MB / 2

    def test_the_trees_after_it_are_refreshed(
        self, hostile, tmp_path, monkeypatch
    ) -> None:
        class Embedder:
            model_name = "stub"

            def embed_documents(self, texts):
                return [[1.0] for _ in texts]

            def embed_query(self, text):
                return [1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Embedder())
        hostile.endless["bad"] = (FETCH, 200)
        project = tmp_path / "project"
        project.mkdir()
        (project / "one.py").write_text("def one():\n    pass\n")
        settings = replace(
            Settings(),
            git=False,
            cache_dir=str(tmp_path / "cache"),
            sources=(
                f"bad=git+{hostile.url}/bad",
                f"good=git+{hostile.url}/good",
            ),
        )
        of_the_user(settings)
        done = bootstrap.refresh_indexes(
            settings,
            project,
            overrides={"git": False, "cache_dir": settings.cache_dir},
            create=True,
        )
        assert [tree.name for tree in done] == ["project", "good"]
        assert hostile.ended.wait(30)
        assert hostile.sent < ENDLESS_MB * MB / 2

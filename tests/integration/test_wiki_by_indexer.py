"""Test that the processes that refresh a wiki share one list of its pages.

The daemon refreshes in a process that leaves after each change. So the kept
list has to reach the next process, or each refresh lists the whole wiki.

The wiki is on the loopback address, over https as each wiki is.
"""

import os
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.file_source.confluence._listing import QUIET_SECONDS
from ish.adapters.indexer.process import ChildIndexer
from ish.application.ports.indexer import Job
from ish.interfaces.python.api import Ish
from ish.runtime import runtime_dir
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.stub_ollama import StubOllama
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    HANDBOOK,
    TOKEN,
    FakeWiki,
    handbook,
)

FLASH = "Install guide/Flash the board (12347).md"


class ServedWiki:
    """Serve *wiki* over https, with a certificate that signs itself."""

    def __init__(self, wiki: FakeWiki, folder: Path) -> None:
        self.certificate = folder / "certificate.pem"
        key = folder / "key.pem"
        options = "req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1"
        subprocess.run(
            ["openssl", *options.split(), "-addext", "subjectAltName=IP:127.0.0.1"]
            + ["-keyout", str(key), "-out", str(self.certificate)],
            check=True,
            capture_output=True,
        )
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                request = urllib.request.Request(
                    f"{wiki.site}{self.path}",
                    headers={"Authorization": self.headers.get("Authorization", "")},
                )
                try:
                    with lock:
                        status, body = 200, wiki(request, 1, 2**20, body_seconds=1)
                except urllib.error.HTTPError as exc:
                    status, body = exc.code, b""
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                """Write nothing to the output of the test."""

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.certificate, key)
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._http.socket = context.wrap_socket(self._http.socket, server_side=True)
        self.host = f"127.0.0.1.invalid:{self._http.server_port}"
        wiki.site = f"https://127.0.0.1:{self._http.server_port}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture()
def wiki(tmp_path: Path, monkeypatch) -> Iterator[FakeWiki]:
    """A wiki that each process of the test can reach, with the token in git."""
    made = handbook()
    served, ollama = ServedWiki(made, tmp_path), StubOllama()
    tokens = tmp_path / "tokens"
    tokens.write_text(f"https://confluence:{TOKEN}@{served.host.replace(':', '%3a')}\n")
    for name, value in {
        "SSL_CERT_FILE": str(served.certificate),
        "no_proxy": "127.0.0.1",
        "OLLAMA_HOST": ollama.address,
        "GIT_CONFIG_GLOBAL": str(tmp_path / "none"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": f"store --file={tokens.as_posix()}",
    }.items():
        monkeypatch.setenv(name, value)
    yield made
    served.close()
    ollama.close()


@pytest.fixture()
def indexer(build_indexer) -> Iterator[ChildIndexer]:
    made = build_indexer()
    yield made
    made.stop()


def later(seconds: float) -> None:
    """Make the last question to the wiki *seconds* older."""
    (kept,) = (runtime_dir() / "listings").iterdir()
    asked = kept.stat().st_mtime - seconds
    os.utime(kept, (asked, asked))


def test_the_list_reaches_the_next_process(
    wiki: FakeWiki, indexer: ChildIndexer, tmp_path: Path
) -> None:
    tree = f"wiki=confluence+{wiki.site}/spaces/DEMO/pages/12345/Handbook"
    settings = of_the_user(Settings(git=False, sources=(tree,)))
    (root,) = bootstrap.source_roots(settings)

    def refresh() -> list[str]:
        """Refresh in a process of its own, and return what the wiki was asked."""
        assert indexer._child is None
        wiki.asked.clear()
        plan = indexer.plan(root, create=True)
        assert plan is not None
        for owner in plan.owners:
            indexer.refresh(Job(owner, create=True), lambda _step: None)
        indexer.stop()
        return list(wiki.asked)

    assert refresh() == ["search 0", "batch 12345 12347 12346 12348"]
    assert refresh() == []
    later(QUIET_SECONDS)
    assert refresh() == ["newest"]
    wiki.edit(12347, "<p>Turn the wheel.</p>")
    later(QUIET_SECONDS)
    assert refresh() == ["newest", "page 12347"]

    with Ish(tmp_path, settings=settings) as ish:
        paths = {chunk.path for chunk in ish.chunks()}
    assert {path.relative_to(root).as_posix() for path in paths} == HANDBOOK
    assert root / FLASH in paths

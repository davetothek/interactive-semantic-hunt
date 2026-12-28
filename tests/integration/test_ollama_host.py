"""Test which Ollama daemon gets the requests, with a real server for each."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import _http
from ish.application.ports.language_model import Source
from ish.interfaces import doctor
from ish.interfaces.python.api import Ish
from ish.settings import load_settings, user_config_path


class Daemon:
    """Answer as Ollama does on a free port, and keep the path of each request."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        daemon = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                daemon.asked.append(self.path)
                body = self.rfile.read(int(self.headers["Content-Length"]))
                texts = json.loads(body).get("input", [])
                self.send_response(200)
                self.end_headers()
                reply = {
                    "embeddings": [[1.0, float(len(text))] for text in texts],
                    "message": {"content": '{"covered": false, "passages": []}'},
                }
                self.wfile.write(json.dumps(reply).encode())

            def log_message(self, *args: object) -> None:
                """Write nothing to the output of the test."""

        self._http = HTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"127.0.0.1:{self._http.server_port}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture()
def named() -> Iterator[Daemon]:
    """Give the daemon that the user file names."""
    daemon = Daemon()
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'ollama_host = "{daemon.address}"\n'
        'language_model = "ollama"\nallowed_language_models = ["ollama"]\n'
        'answer_model = "stub"\n'
    )
    yield daemon
    daemon.close()


@pytest.fixture()
def other(monkeypatch: pytest.MonkeyPatch) -> Iterator[Daemon]:
    """Give the daemon that ``OLLAMA_HOST`` names."""
    daemon = Daemon()
    monkeypatch.setenv("OLLAMA_HOST", daemon.address)
    yield daemon
    daemon.close()


@pytest.fixture()
def proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[Daemon]:
    """Give the proxy of the environment, which answers for each daemon."""
    daemon = Daemon()
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", f"http://{daemon.address}")
    # The opener keeps the proxy that it read first.
    _http._opener.cache_clear()
    yield daemon
    _http._opener.cache_clear()
    daemon.close()


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "ish.toml").write_text("git = false\n")
    (tree / "mod.py").write_text("def first():\n    return 1\n")
    return tree


def test_the_option_wins_over_the_variable_for_both_backends(
    named: Daemon, other: Daemon, tree: Path
) -> None:
    settings = load_settings(start=tree)
    bootstrap.build_embedder(settings).embed_query("q")
    source = Source(id="1", title="mod.py", text="def first()")
    bootstrap.build_language_model(settings).answer("q", [source])
    assert named.asked == ["/api/embed", "/api/chat"]
    assert other.asked == []


def test_a_file_in_a_tree_names_no_daemon(
    named: Daemon, other: Daemon, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (tree / "ish.toml").open("a") as file:
        file.write(f'ollama_host = "{other.address}"\n')
    bootstrap.build_embedder(load_settings(start=tree)).embed_query("q")
    assert (named.asked, other.asked) == (["/api/embed"], [])
    assert f"Ignore ollama_host in {tree / 'ish.toml'}" in capsys.readouterr().err


def test_a_session_keeps_one_daemon_for_its_refreshes_and_its_queries(
    named: Daemon, other: Daemon, tree: Path
) -> None:
    """A refresh reads the config files again, and the caller chose the daemon."""
    with Ish(tree, ollama_host=other.address) as session:
        session.index(here=True)
        assert other.asked == ["/api/embed"]
        session.search("first")
    assert other.asked == ["/api/embed", "/api/embed"]
    assert named.asked == []


def test_a_proxy_gets_no_user_and_no_password(proxy: Daemon, tree: Path) -> None:
    """The library gives a proxy the whole address, so ish sends no request."""
    good = load_settings({"ollama_host": "gpu.example:1"}, start=tree)
    (check,) = doctor.check_embedder(good)
    assert check.level == doctor.OK
    assert proxy.asked == ["http://gpu.example:1/api/embed"]
    secret = load_settings({"ollama_host": "bob:hunter2@gpu.example:1"}, start=tree)
    (check,) = doctor.check_embedder(secret)
    assert check.level == doctor.FAIL
    assert "http://gpu.example:1: the address is not valid" in check.detail
    assert "hunter2" not in check.detail
    assert len(proxy.asked) == 1


@pytest.mark.parametrize("place", ["proxy.example:abc", "proxy..example:1"])
def test_a_proxy_that_is_not_valid_is_no_fault_of_the_daemon(
    proxy: Daemon, tree: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    monkeypatch.setenv("http_proxy", f"http://bob:hunter2@{place}")
    good = load_settings({"ollama_host": "gpu.example:1"}, start=tree)
    (check,) = doctor.check_embedder(good)
    assert "http://gpu.example:1: a proxy variable of the environment" in check.detail
    assert "hunter2" not in check.detail
    assert proxy.asked == []


def test_doctor_reports_a_bad_address_for_both_backends(
    named: Daemon, tree: Path
) -> None:
    given = {"ollama_host": f"bob:hunter2%40{named.address}"}
    settings = load_settings(given, start=tree)
    for (check,) in (
        doctor.check_embedder(settings),
        doctor.check_language_model(settings),
    ):
        assert check.level == doctor.FAIL
        assert f"http://{named.address}: the address is not valid" in check.detail
        assert "hunter2" not in check.detail
        assert check.fix.startswith(("Do what the error says.", "Fix what it names."))
    assert named.asked == []


def test_doctor_names_the_daemon_that_answers(named: Daemon, tree: Path) -> None:
    (check,) = doctor.check_embedder(load_settings(start=tree))
    assert f" at http://{named.address} answers a query in " in check.detail

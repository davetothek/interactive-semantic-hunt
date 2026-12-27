"""Test how the Ollama adapters find the daemon they share and read its errors."""

import http.client
import io
import traceback
import urllib.error

import pytest

from ish.adapters import _http
from ish.adapters._ollama import (
    DEFAULT_HOST,
    BadAddress,
    error_text,
    is_loopback,
    normalize_host,
    post,
    resolve_host,
)
from ish.domain.address import shown_url


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("http://localhost:11434", True),
        ("http://127.0.0.1:11434", True),
        ("http://[::1]:11434", True),
        ("http://gpu-box:11434", False),
        ("http://10.0.0.5:9999", False),
        ("http://:11434", False),
        ("http://[::1", False),
    ],
)
def test_a_host_is_read_as_local_or_remote(host: str, local: bool) -> None:
    assert is_loopback(host) is local


@pytest.mark.parametrize(
    ("given", "url"),
    [
        ("gpu-box:11434", "http://gpu-box:11434"),
        ("http://gpu-box:11434/", "http://gpu-box:11434"),
        ("https://ollama.example.com", "https://ollama.example.com"),
    ],
)
def test_a_bare_host_becomes_a_url(given: str, url: str) -> None:
    assert normalize_host(given) == url


class TestResolveHost:
    """An option wins, then OLLAMA_HOST, then this machine."""

    def test_an_option_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OLLAMA_HOST", "env-box:1")
        assert resolve_host("option-box:2") == "http://option-box:2"

    def test_the_variable_comes_next(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OLLAMA_HOST", "env-box:1")
        assert resolve_host(None) == "http://env-box:1"

    def test_this_machine_is_last(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OLLAMA_HOST", raising=False)
        assert resolve_host("") == DEFAULT_HOST


@pytest.fixture()
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer each request, and keep its address."""
    urls: list[str] = []

    def answer(request, timeout):  # noqa: ARG001
        urls.append(request.full_url)
        return io.BytesIO(b"{}")

    monkeypatch.setattr(_http, "open_request", answer)
    return urls


class TestPost:
    """The standard library quotes an address that it cannot read."""

    @pytest.mark.parametrize(
        "host",
        [
            "http://bob:hunter2@127.0.0.1",
            "http://bob:hunter2@daemon.invalid:9",
            "http://bob:[hunter2]@127.0.0.1:9",
            "http://127.0.0.1:9/hunter2 x",
            "http://hunter2..invalid:9",
        ],
    )
    def test_an_address_that_cannot_work_is_not_quoted(self, host: str) -> None:
        with pytest.raises(BadAddress, match="address is not valid") as caught:
            post(host, "/api/embed", {}, timeout=1)
        assert "hunter2" not in "".join(traceback.format_exception(caught.value))

    @pytest.mark.parametrize(
        "given",
        [
            "bob:hunter2@gpu.example:9",
            "https://bob@gpu.example",
            "HTTP://bob:hunter2@gpu.example:9",
            "bob:hunter2%40gpu.example:9",
            "bob:hunt/er2@gpu.example:9",
            "bob:/hunter2@gpu.example:9",
            "http:/bob:hunter2@gpu.example:9",
            "gpu.example:9?key=hunter2",
            "gpu.example:9/ollama?key=hunter2",
            "gpu.example:9#hunter2",
        ],
    )
    def test_no_request_leaves_for_an_address_with_a_secret(
        self, sent: list[str], given: str
    ) -> None:
        with pytest.raises(BadAddress):
            post(normalize_host(given), "/api/embed", {}, timeout=1)
        assert sent == []
        assert "hunter2" not in shown_url(normalize_host(given))

    @pytest.mark.parametrize(
        "given",
        [
            "gpu-box",
            "gpu.example:9/p@th",
            "0.0.0.0:9",
            "[::1]:9",
            "::1:9",
            "https://gpu.example/ollama",
            "http://gateway.example/http://gpu-box:9",
        ],
    )
    def test_an_address_that_works_gets_its_request(
        self, sent: list[str], given: str
    ) -> None:
        post(normalize_host(given), "/api/embed", {}, timeout=1)
        assert sent == [f"{normalize_host(given)}/api/embed"]

    @pytest.mark.parametrize("host", ["http://127.0.0.1:9", "http://127.0.0.1:9/p@th"])
    @pytest.mark.parametrize(
        "failure", [ConnectionRefusedError("refused"), http.client.BadStatusLine("x")]
    )
    def test_another_failure_keeps_its_reason(
        self, monkeypatch: pytest.MonkeyPatch, failure: Exception, host: str
    ) -> None:
        def fail(request, timeout):  # noqa: ARG001
            raise failure

        monkeypatch.setattr(_http, "open_request", fail)
        with pytest.raises(_http.Unreachable) as caught:
            post(host, "/api/embed", {}, timeout=1)
        assert caught.value.reason is failure

    def test_a_certificate_that_fails_is_no_bad_address(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The error of a certificate is a ValueError too."""
        import ssl

        def fail(request, timeout):  # noqa: ARG001
            raise urllib.error.URLError(ssl.SSLCertVerificationError("expired"))

        monkeypatch.setattr(_http, "open_request", fail)
        with pytest.raises(_http.Unreachable, match="expired"):
            post("https://gpu.example", "/api/embed", {}, timeout=1)


@pytest.mark.parametrize(
    ("detail", "text"),
    [
        (
            '{"error":"model \\"nomic-embed-text\\" not found, try pulling it first"}',
            'model "nomic-embed-text" not found, try pulling it first',
        ),
        ("not found", "not found"),
        ('{"status":"no"}', '{"status":"no"}'),
        ('{"error":{"message":"no"}}', '{"error":{"message":"no"}}'),
        ('["error"]', '["error"]'),
        ("", ""),
    ],
)
def test_an_error_body_gives_its_message(detail: str, text: str) -> None:
    """Show the reason of the daemon, and any other body as it came."""
    assert error_text(detail) == text

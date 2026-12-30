"""Test one request to the REST API of a wiki, and the reading of its answer."""

import json
import shutil
import subprocess
import threading
import traceback
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from ish.adapters import _http
from ish.adapters.file_source._connections import CONNECTIONS, Connections
from ish.adapters.file_source._credentials import git_credentials
from ish.adapters.file_source._requests import Answered, TooLarge
from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._api import Busy, Reply, Wiki
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import words_of
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    SITE,
    TOKEN,
    Answer,
    handbook,
    keeps,
    refusal,
)

COMMAND = (
    r"printf 'Token: '; read -rs TOKEN; printf 'protocol=https\n"
    r"host=wiki.example.com.invalid\nusername=confluence\npassword=%s\n\n' "
    r'"$TOKEN" | git credential approve; unset TOKEN'
)


def asked(answer: Answer = None, site: str = SITE, **options) -> Reply:
    """Return the reply to a request for one page, or raise its error."""
    server = handbook()
    server.site = site
    server.instead = lambda words: answer
    wiki = Wiki(site, **{"credentials": keeps, "opener": server, **options})
    return wiki.get("content/12347", expand="version")


def error_of(answer: Answer = None, **options) -> FileSourceError:
    """Return the error of one request. Neither its text nor its trace has the token."""
    with pytest.raises(FileSourceError) as caught:
        asked(answer, **options)
    assert TOKEN not in "".join(traceback.format_exception(caught.value))
    return caught.value


class TestARequest:
    """Verify each request goes to the wiki, signed in from the first one."""

    def test_it_names_the_place_and_the_query(self) -> None:
        server = handbook()
        Wiki(SITE, credentials=keeps, opener=server).get(
            "content/search",
            cql='space = "DEMO" and type = page',
            limit=5,
            expand="version",
        )
        (sent,) = server.requests
        assert sent.full_url == (
            f"{SITE}/rest/api/content/search?"
            "cql=space%20%3D%20%22DEMO%22%20and%20type%20%3D%20page"
            "&limit=5&expand=version"
        )
        assert sent.get_header("Authorization") == f"Bearer {TOKEN}"
        assert sent.get_header("Accept") == "application/json"
        assert sent.get_header("User-agent") == "ish"

    def test_the_site_keeps_its_context_path(self) -> None:
        assert asked(site=f"{SITE}/tools/wiki").text("title") == "Flash the board"

    def test_it_has_the_limits_of_a_wiki(self) -> None:
        given: list[tuple[float, int, float]] = []

        def opener(request, timeout, limit, *, body_seconds):
            given.append((timeout, limit, body_seconds))
            return b"{}"

        Wiki(SITE, credentials=keeps, opener=opener).get("content/1")
        assert given == [
            (limits.STEP_SECONDS, limits.ANSWER_BYTES, limits.BODY_SECONDS)
        ]

    def test_it_uses_the_connections_that_every_source_shares(self) -> None:
        wiki = Wiki(SITE)
        assert wiki._opener is CONNECTIONS
        assert wiki._credentials is git_credentials


class TestTheToken:
    """Verify the token comes from git, under a host that is not a real one."""

    def test_git_is_asked_once_for_a_host_that_git_never_contacts(self) -> None:
        urls: list[str] = []

        def finds(url: str) -> tuple[str, str]:
            urls.append(url)
            return keeps(url)

        wiki = Wiki(SITE, credentials=finds, opener=handbook())
        wiki.get("content/12346", expand="version")
        wiki.get("content/12347", expand="version")
        assert urls == ["https://confluence@wiki.example.com.invalid"]

    def test_a_port_is_a_part_of_the_host(self) -> None:
        urls: list[str] = []

        def finds(url: str) -> None:
            urls.append(url)

        said = str(error_of(site=f"{SITE}:8443/wiki", credentials=finds))
        assert urls == ["https://confluence@wiki.example.com.invalid:8443"]
        assert r"\nhost=wiki.example.com.invalid:8443\n" in said

    @pytest.mark.parametrize(
        "found", [None, ("confluence", ""), ("x-token-auth", TOKEN), ("", TOKEN)]
    )
    def test_with_no_token_nothing_is_sent(self, found) -> None:
        """An anonymous listing looks whole, and the index would lose pages."""
        server = handbook()
        said = str(error_of(credentials=lambda url: found, opener=server))
        assert server.asked == []
        assert said.startswith(f"git keeps no token for {SITE}. ")
        assert said.endswith(f" In bash or zsh, run: {COMMAND}")
        assert "git config --get-all credential.helper" in said

    def test_the_token_of_a_git_server_is_not_sent(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A helper that git binds to no server answers for each host."""
        helper = f"!f() {{ echo username=x-token-auth; echo password={TOKEN}; }}; f"
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", helper)
        server = handbook()
        said = str(error_of(credentials=git_credentials, opener=server))
        assert said.startswith(f"git keeps no token for {SITE}. ")
        assert server.asked == []

    def test_a_long_host_leaves_the_command_whole(self) -> None:
        """A problem of a refresh shows the first 500 characters of an error."""
        host = f"{'wiki-' * 9}a.example.com"
        site = f"https://{host}"
        for answer, found in ((None, None), (refusal(401), keeps(site))):
            said = str(error_of(answer, site=site, credentials=lambda url, f=found: f))
            command = COMMAND.replace("wiki.example.com", host)
            assert words_of(said).endswith(command)

    @pytest.mark.parametrize("shell", ["bash", "zsh"])
    def test_the_command_saves_the_token_that_the_source_reads(
        self, shell: str, tmp_path: Path, monkeypatch
    ) -> None:
        if shutil.which(shell) is None:
            pytest.skip(f"{shell} is not installed")
        kept = tmp_path / "kept"
        kept.write_text("https://me:other@wiki.example.com\n")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"store --file={kept}")
        said = str(error_of(credentials=git_credentials))
        done = subprocess.run(
            [shell, "-c", said.partition("bash or zsh, run: ")[2]],
            input=f"{TOKEN}\n".encode(),
            capture_output=True,
            check=True,
        )
        assert TOKEN.encode() not in done.stdout + done.stderr
        assert asked(credentials=git_credentials).text("title") == "Flash the board"
        # A git server on the host of the wiki keeps its own login.
        assert git_credentials(SITE) == ("me", "other")

    def test_a_token_of_two_lines_is_never_sent_or_shown(self) -> None:
        """http.client quotes a header that it refuses, before it connects."""
        said = error_of(
            credentials=lambda url: ("confluence", f"{TOKEN}\nX-Other: 1"),
            opener=CONNECTIONS,
        )
        assert str(said) == f"Cannot reach {SITE}: the request is not valid"


class TestARefusal:
    """Verify each status of the wiki gives an error that says what to do."""

    def test_a_token_that_the_wiki_refuses(self) -> None:
        said = str(error_of(refusal(401, f"Bearer {TOKEN}")))
        assert said.startswith(f"{SITE} refused the token that git keeps for it. ")
        assert said.endswith(COMMAND)

    def test_a_new_token_serves_the_next_request(self) -> None:
        tokens = ["old", TOKEN]
        wiki = Wiki(
            SITE,
            credentials=lambda url: ("confluence", tokens.pop(0)),
            opener=handbook(),
        )
        with pytest.raises(FileSourceError, match="refused the token"):
            wiki.get("content/12347", expand="version")
        assert (
            wiki.get("content/12347", expand="version").text("title")
            == "Flash the board"
        )

    @pytest.mark.parametrize(
        ("location", "place"),
        [
            (
                f"https://login.example.com/{TOKEN}?t={TOKEN}",
                "https://login.example.com",
            ),
            (f"https://me:{TOKEN}@login.example.com/", "https://login.example.com"),
            (f"/login.action?token={TOKEN}", "another page"),
            ("https://[", "another page"),
            (None, "another page"),
        ],
    )
    def test_a_redirect_is_not_followed(self, location: str, place: str) -> None:
        headers = {} if location is None else {"Location": location}
        said = str(error_of(refusal(302, **headers)))
        assert said.startswith(f"{SITE} redirects ish to {place}. ")
        assert said.endswith(COMMAND)

    @pytest.mark.parametrize("code", [429, 502, 503, 504])
    def test_a_wiki_that_is_busy_counts_as_silent(self, code: int) -> None:
        error = error_of(refusal(code, TOKEN))
        assert isinstance(error, SourceTimeout)
        assert f"answered {code}" in str(error)
        # A gateway that waited too long for one answer can give the next one.
        assert isinstance(error, Busy) == (code != 504)

    @pytest.mark.parametrize(
        ("code", "said"),
        [(500, "500 Internal Server Error"), (404, "404"), (599, "599")],
    )
    def test_another_status_is_an_answer(self, code: int, said: str) -> None:
        """The words of the server can repeat the token of the request."""
        error = error_of(refusal(code, f"no {TOKEN}"))
        assert isinstance(error, Answered)
        assert error.status == code
        assert str(error).startswith(f"{SITE}/rest/api/content/12347 answered {said}")

    def test_a_failure_of_the_connection(self) -> None:
        assert (
            str(error_of(ConnectionResetError("gone"))) == f"Cannot reach {SITE}: gone"
        )
        assert isinstance(error_of(TimeoutError("late")), SourceTimeout)
        error = error_of(_http.TooLarge(limits.ANSWER_BYTES))
        assert isinstance(error, TooLarge)
        assert "more than 64 MB" in str(error)

    @pytest.mark.parametrize("body", [b"", b"<html>", b"\xff", b"[" * 100_000, b"{"])
    def test_an_answer_that_is_not_json(self, body: bytes) -> None:
        assert str(error_of(body)) == f"{SITE} sent an answer that is not JSON"

    @pytest.mark.parametrize("body", [b"[]", b"1", b'"a"', b"null"])
    def test_an_answer_that_is_no_object(self, body: bytes) -> None:
        assert str(error_of(body)) == f"{SITE} sent a damaged answer"


class TestAConnection:
    """Send a request over a socket, through the connections of every source."""

    @pytest.fixture()
    def server(self) -> Iterator[HTTPServer]:
        """Answer each request with the next of ``answers``, and note its headers."""

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 20

            def do_GET(self) -> None:
                made.asked.append((self.path, self.headers["Authorization"]))
                code, headers, body = made.answers.pop(0)
                self.send_response(code)
                for name, value in {**headers, "Content-Length": len(body)}.items():
                    self.send_header(name, str(value))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args) -> None:
                return None

        made = HTTPServer(("127.0.0.1", 0), Handler)
        made.asked, made.answers = [], []
        thread = threading.Thread(target=made.serve_forever, daemon=True)
        thread.start()
        yield made
        made.shutdown()
        made.server_close()
        thread.join(20)

    def test_the_token_reaches_the_wiki_and_no_other_address(self, server) -> None:
        site = f"http://127.0.0.1:{server.server_port}"
        server.answers = [
            (200, {}, b'{"title": "A"}'),
            (302, {"Location": f"{site}/login"}, b""),
            (429, {"Retry-After": "9"}, b"slow down"),
        ]
        pool = Connections(pytest.fail, schedule=lambda seconds, action: None)
        wiki = Wiki(site, credentials=keeps, opener=pool)
        assert wiki.get("content/1", expand="version").title() == "A"
        with pytest.raises(FileSourceError, match=f"redirects ish to {site}"):
            wiki.get("content/2")
        with pytest.raises(SourceTimeout, match="answered 429 Too Many Requests"):
            wiki.get("content/3")
        # The server waits for the next request on a connection that stays open.
        pool.forget()
        assert server.asked == [
            ("/rest/api/content/1?expand=version", f"Bearer {TOKEN}"),
            ("/rest/api/content/2?", f"Bearer {TOKEN}"),
            ("/rest/api/content/3?", f"Bearer {TOKEN}"),
        ]


def reply(**fields) -> Reply:
    return Reply(json.loads(json.dumps(fields)), SITE)


class TestReply:
    """Verify each field of an answer has the type that ish needs."""

    def test_a_field_of_each_type(self) -> None:
        made = reply(
            title="A", total=7, version={"number": 8}, results=[{"id": "1"}], id="12"
        )
        assert made.text("title") == "A"
        assert made.count("total") == 7
        assert made.inner("version").count("number") == 8
        assert [each.number() for each in made.each("results")] == ["1"]
        assert made.number() == "12"
        assert "title" in made
        assert "next" not in made

    @pytest.mark.parametrize(("title", "text"), [("A", "A"), (None, ""), ("", "")])
    def test_a_page_can_have_no_title(self, title, text: str) -> None:
        assert reply(title=title).title() == text
        assert reply().title() == ""

    def test_half_a_character_is_marked(self) -> None:
        """UTF-8 holds no such half, so the index would refuse the text."""
        assert Reply(json.loads(r'{"title": "a\ud83d"}'), SITE).title() == "a\ufffd"

    @pytest.mark.parametrize(
        ("read", "value"),
        [
            (read, value)
            for read, values in {
                "text": [None, 1, [], {}],
                "title": [1, [], True],
                "count": [None, "1", 1.0, True, -1, 2**63],
                "inner": [None, "a", []],
                "each": [None, "a", {}, ["a"], [None]],
                "number": [None, 12, "", "0", "012", "1a", "\u0661", "1" * 20, "1\n"],
            }.items()
            for value in values
        ],
    )
    def test_a_field_of_another_type_fails(self, read: str, value) -> None:
        name = {"number": "id", "title": "title"}.get(read, "field")
        made = reply(**{name: value})
        names = () if read in ("number", "title") else (name,)
        with pytest.raises(FileSourceError) as caught:
            getattr(made, read)(*names)
        assert str(caught.value) in (
            f"{SITE} sent a damaged answer, with no valid {name!r}",
            f"{SITE} sent a damaged answer",
        )

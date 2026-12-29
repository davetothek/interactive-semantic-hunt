"""Test one request of the git protocol over HTTP, and the credential git keeps."""

import base64
import http.client
import io
import subprocess
import traceback
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

from ish.adapters import _http
from ish.adapters.file_source import _credentials
from ish.adapters.file_source._connections import _open
from ish.adapters.file_source._requests import TooLarge
from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.git import _transport as transport
from ish.adapters.file_source.git._limits import PACK_BYTES
from ish.adapters.file_source.git._transport import Answered, HttpGit, git_credentials
from ish.application.ports.file_source import FileSourceError

URL = "https://git.example.invalid/hw/specs.git"


def refusal(code: int, reason: str = "No") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, reason, Message(), io.BytesIO())


class Server:
    """Answer each request with the next of *answers*, and record the request."""

    def __init__(self, *answers: bytes | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[urllib.request.Request] = []
        self.limits: list[int] = []

    def __call__(
        self, request: urllib.request.Request, timeout: float, limit: int
    ) -> bytes:
        self.requests.append(request)
        self.limits.append(limit)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if len(answer) > limit:
            raise _http.TooLarge(limit)
        return answer


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class TestRequests:
    """Verify a request names version 2, and a POST names its body type."""

    def test_a_get_asks_for_version_2(self) -> None:
        server = Server(b"advertised")
        assert HttpGit(URL + "/", opener=server)("info/refs", None) == b"advertised"
        sent = server.requests[0]
        assert sent.full_url == URL + "/info/refs"
        assert sent.get_method() == "GET"
        assert sent.get_header("Git-protocol") == "version=2"
        assert sent.get_header("User-agent") == transport.AGENT
        assert sent.get_header("Authorization") is None

    def test_a_post_names_its_body(self) -> None:
        server = Server(b"answer")
        HttpGit(URL, opener=server)("git-upload-pack", b"body")
        sent = server.requests[0]
        assert sent.get_method() == "POST"
        assert sent.data == b"body"
        assert sent.get_header("Content-type") == (
            "application/x-git-upload-pack-request"
        )
        assert sent.get_header("Accept") == "application/x-git-upload-pack-result"

    def test_the_opener_reads_a_url(self, tmp_path: Path) -> None:
        page = tmp_path / "page"
        page.write_bytes(b"content")
        request = urllib.request.Request(page.as_uri())
        assert _open(request, 5, 7) == b"content"
        with pytest.raises(_http.TooLarge):
            _open(request, 5, 6)


class TestAnAnswerPastItsLimit:
    """An answer of the git protocol had no limit, so a server filled the memory."""

    def test_the_answer_fails_with_the_limit_in_the_message(self) -> None:
        made = HttpGit(URL, opener=Server(b"x" * (2 * 2**20 + 1)))
        with pytest.raises(TooLarge) as caught:
            made("info/refs", None, 2 * 2**20)
        assert str(caught.value) == (
            f"{URL} sent an answer of more than 2 MB, the most that ish reads of it"
        )

    def test_an_answer_at_the_limit_is_returned(self) -> None:
        assert HttpGit(URL, opener=Server(b"12345"))("info/refs", None, 5) == b"12345"

    def test_the_answer_of_another_host_names_that_host(self) -> None:
        made = HttpGit(URL, opener=Server(b"x" * (2**20 + 1)))
        with pytest.raises(TooLarge) as caught:
            made.send("https://media.example.com/o?token=secret", None, {}, 2**20)
        assert str(caught.value) == (
            "https://media.example.com sent an answer of more than 1 MB, the most "
            "that ish reads of it"
        )

    def test_the_limit_of_a_request_reaches_the_opener(self) -> None:
        server = Server(refusal(401), b"answer", b"pack")
        made = HttpGit(URL, credentials=lambda url: ("u", "p"), opener=server)
        made("info/refs", None, 9)
        made("git-upload-pack", b"body")
        assert server.limits == [9, 9, PACK_BYTES]


class TestSignIn:
    """Verify a server that asks for a sign-in gets the credential git keeps."""

    def test_a_401_is_asked_again_with_the_credential(self) -> None:
        server = Server(refusal(401), b"answer", b"next")
        asked: list[str] = []

        def keeps(url: str) -> tuple[str, str]:
            asked.append(url)
            return "user", "secret"

        made = HttpGit(URL, credentials=keeps, opener=server)
        assert made("info/refs", None) == b"answer"
        assert made("git-upload-pack", b"body") == b"next"
        assert asked == [URL]
        assert [r.get_header("Authorization") for r in server.requests] == [
            None,
            basic("user", "secret"),
            basic("user", "secret"),
        ]

    def test_a_user_name_in_the_url_chooses_the_login(self) -> None:
        """The request asked for the host "me@git.example.invalid"."""
        server = Server(refusal(401), b"answer", b"batch")
        asked: list[str] = []

        def keeps(url: str) -> tuple[str, str]:
            asked.append(url)
            return "me", "secret"

        url = URL.replace("https://", "https://me@")
        made = HttpGit(url, credentials=keeps, opener=server)
        assert made("info/refs", None) == b"answer"
        assert made.send(f"{url}/info/lfs", b"{}", {}, 100) == b"batch"
        assert asked == [url]
        assert [r.full_url for r in server.requests] == [
            f"{URL}/info/refs",
            f"{URL}/info/refs",
            f"{URL}/info/lfs",
        ]
        assert server.requests[2].get_header("Authorization") == basic("me", "secret")

    def test_no_credential_fails_at_once(self) -> None:
        made = HttpGit(URL, credentials=lambda url: None, opener=Server(refusal(401)))
        with pytest.raises(FileSourceError, match="git keeps no credential"):
            made("info/refs", None)

    def test_a_refused_credential_fails(self) -> None:
        server = Server(refusal(401), refusal(401))
        made = HttpGit(URL, credentials=lambda url: ("u", "p"), opener=server)
        with pytest.raises(FileSourceError, match="refused the credential"):
            made("info/refs", None)

    def test_a_credential_refused_later_is_not_asked_for_again(self) -> None:
        server = Server(refusal(401), b"answer", refusal(401))
        asked: list[str] = []

        def keeps(url: str) -> tuple[str, str]:
            asked.append(url)
            return "u", "p"

        made = HttpGit(URL, credentials=keeps, opener=server)
        made("info/refs", None)
        with pytest.raises(FileSourceError, match="refused the credential"):
            made("git-upload-pack", b"body")
        assert len(asked) == 1


class TestFailures:
    """Verify each way a request fails names the repository."""

    @pytest.mark.parametrize(
        ("failure", "words"),
        [
            (refusal(404), "is not a git repository"),
            (refusal(302, "Found"), "moved to another address"),
            (refusal(500, "Server Error"), "info/refs answered 500 Server Error"),
            (urllib.error.URLError("refused"), "Cannot reach"),
            (TimeoutError("timed out"), "Cannot reach"),
            (ValueError("bad URL"), "Cannot reach"),
        ],
    )
    def test_the_request_fails(self, failure, words) -> None:
        with pytest.raises(FileSourceError, match=words):
            HttpGit(URL, opener=Server(failure))("info/refs", None)

    @pytest.mark.parametrize(
        ("failure", "slow"),
        [
            (TimeoutError("The read operation timed out"), True),
            (urllib.error.URLError(TimeoutError("timed out")), True),
            (urllib.error.URLError(ConnectionRefusedError("refused")), False),
            (ConnectionResetError("reset"), False),
        ],
    )
    def test_a_timeout_differs_from_another_failure(self, failure, slow) -> None:
        """A source leaves a server alone after a timeout, to connect too."""
        with pytest.raises(FileSourceError, match="Cannot reach") as caught:
            HttpGit(URL, opener=Server(failure))("info/refs", None)
        assert isinstance(caught.value, SourceTimeout) == slow


SIGNED_URL = "https://user:secret@git.example.invalid/hw/specs.git"


class TestAFailureIsSafeToShow:
    """A message quoted what the server said, and the URL with its user part.

    A message reaches a terminal and a log. So it holds no password, no
    query of an address, and no control character.
    """

    @pytest.mark.parametrize(
        ("failure", "message"),
        [
            (refusal(404), f"{URL} is not a git repository"),
            (refusal(500, "Bad\x1b[2J"), f"{URL}/info/refs answered 500 Bad\ufffd[2J"),
            (OSError("no\x1b[2J"), f"Cannot reach {URL}: no\ufffd[2J"),
            (
                http.client.BadStatusLine("x"),
                f"{URL} sent a broken answer: BadStatusLine",
            ),
            (ValueError("bad"), f"Cannot reach {URL}: the request is not valid"),
        ],
        ids=["missing", "refused", "unreachable", "broken", "not-valid"],
    )
    def test_a_failure_names_the_url_with_no_user(self, failure, message) -> None:
        with pytest.raises(FileSourceError) as caught:
            HttpGit(SIGNED_URL, opener=Server(failure))("info/refs", None)
        assert str(caught.value) == message

    def test_a_missing_credential_names_the_url_with_no_user(self) -> None:
        made = HttpGit(
            SIGNED_URL, credentials=lambda url: None, opener=Server(refusal(401))
        )
        with pytest.raises(FileSourceError) as caught:
            made("info/refs", None)
        assert str(caught.value).startswith(f"{URL} asks for a sign-in")

    def test_a_moved_repository_names_the_address_with_no_secret(self) -> None:
        answer = moved("https://user:secret@new.example.invalid/x.git?token=secret")
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=Server(answer))("info/refs", None)
        assert str(caught.value) == (
            f"{URL} moved to https://new.example.invalid/x.git. Name that address in "
            f"the url of the tree."
        )

    def test_a_url_with_no_scheme_fails_as_the_server(self) -> None:
        """The request raised a ValueError before the connection."""
        with pytest.raises(FileSourceError) as caught:
            HttpGit("git.example.invalid/hw", opener=Server())("info/refs", None)
        assert str(caught.value) == (
            "Cannot reach git.example.invalid/hw: the request is not valid"
        )

    def test_a_port_that_is_not_a_number_is_an_address_that_is_not_valid(self) -> None:
        """The client raised InvalidURL, which read as a broken answer."""
        failure = http.client.InvalidURL("nonnumeric port: 'x'")
        with pytest.raises(FileSourceError) as caught:
            HttpGit(SIGNED_URL, opener=Server(failure))("info/refs", None)
        assert str(caught.value) == f"{URL} is not a valid address"

    def test_the_host_of_an_object_is_safe_to_show(self) -> None:
        made = HttpGit(URL, opener=Server(OSError("no")))
        with pytest.raises(FileSourceError) as caught:
            made.send("https://u:secret@a\x1b.invalid/o?t=secret", None, {}, 100)
        assert str(caught.value) == "Cannot reach https://a\ufffd.invalid: no"

    def test_the_reason_of_a_refused_object_is_safe_to_show(self) -> None:
        made = HttpGit(URL, opener=Server(refusal(403, "No\x1b[2J")))
        with pytest.raises(FileSourceError) as caught:
            made.send("https://a.invalid/o", None, {}, 100)
        assert str(caught.value) == "https://a.invalid/o answered 403 No\ufffd[2J"

    def test_a_refused_request_keeps_the_status(self) -> None:
        made = HttpGit(URL, opener=Server(refusal(422)))
        with pytest.raises(Answered) as caught:
            made.send("https://a.invalid/o", b"{}", {}, 100)
        assert caught.value.status == 422


class TestATracebackIsSafeToShow:
    """The cause of an error held the raw words of the server, or an address.

    A log at the debug level writes the traceback, and a traceback shows
    each cause.
    """

    def shown(self, caught: pytest.ExceptionInfo[FileSourceError]) -> str:
        lines = traceback.format_exception(caught.value, limit=0)
        return "".join(lines)

    @pytest.mark.parametrize(
        "failure",
        [
            refusal(404, "secret"),
            refusal(302, "secret"),
            refusal(500, "see https://a.invalid/?token=secret"),
            OSError("no route to https://user:secret@a.invalid/"),
            http.client.BadStatusLine("secret"),
            ValueError("secret"),
        ],
        ids=["missing", "moved", "refused", "unreachable", "broken", "not-valid"],
    )
    def test_a_failed_request(self, failure) -> None:
        with pytest.raises(FileSourceError) as caught:
            HttpGit(SIGNED_URL, opener=Server(failure))("info/refs", None)
        assert "FileSourceError" in self.shown(caught)
        assert "secret" not in self.shown(caught)

    def test_a_refused_object(self) -> None:
        answer = refusal(403, "see https://a.invalid/?token=secret")
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=Server(answer)).send(
                "https://a.invalid/o?token=secret", None, {}, 9
            )
        assert "secret" not in self.shown(caught)

    def test_an_address_that_cannot_be_read(self) -> None:
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=Server()).send("https://[secret]/o", None, {}, 9)
        assert "secret" not in self.shown(caught)

    def test_a_redirect_to_an_address_that_cannot_be_read(self) -> None:
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=Server(moved("https://[secret]/o"))).send(
                f"{URL}/o", None, {}, 9
            )
        assert "secret" not in self.shown(caught)


class TestARequestOutsideTheProtocol:
    """Verify a request of Git LFS gets the credential at the repository alone."""

    def signed(self, server: Server) -> HttpGit:
        made = HttpGit(URL, credentials=lambda url: ("user", "secret"), opener=server)
        made._authorization = basic("user", "secret")
        return made

    def test_a_request_at_the_repository_is_signed(self) -> None:
        server = Server(b"answer")
        made = self.signed(server)
        headers = {"Accept": "application/vnd.git-lfs+json"}
        batch = f"{URL}/info/lfs/objects/batch"
        assert made.send(batch, b"{}", headers, 100) == b"answer"
        sent = server.requests[0]
        assert sent.full_url == batch
        assert sent.get_method() == "POST"
        assert sent.get_header("Accept") == "application/vnd.git-lfs+json"
        assert sent.get_header("Authorization") == basic("user", "secret")
        assert sent.get_header("Git-protocol") is None

    @pytest.mark.parametrize(
        "href",
        [
            "https://media.example.com/hw/specs.git/o",
            "http://git.example.invalid/hw/specs.git/o",
            "https://git.example.invalid:8443/hw/specs.git/o",
        ],
    )
    def test_another_origin_gets_no_credential(self, href) -> None:
        server = Server(b"object")
        assert self.signed(server).send(href, None, {}, 100) == b"object"
        assert server.requests[0].get_header("Authorization") is None

    def test_a_host_with_a_backslash_gets_no_credential(self) -> None:
        """Parsers differ on where a host with a backslash ends.

        So such a host is never the repository.
        """
        server = Server(b"object")
        href = "https://evil\\@git.example.invalid/hw/specs.git/o"
        self.signed(server).send(href, None, {}, 100)
        assert server.requests[0].get_header("Authorization") is None

    @pytest.mark.parametrize(
        "href",
        ["https://git.example.invalid:abc/o", "https:///hw/specs.git/o"],
    )
    def test_an_address_with_no_clear_origin_gets_no_credential(self, href) -> None:
        server = Server(b"object")
        self.signed(server).send(href, None, {}, 100)
        assert server.requests[0].get_header("Authorization") is None

    def test_the_default_port_is_the_origin_of_the_repository(self) -> None:
        server = Server(b"object")
        self.signed(server).send("https://git.example.invalid:443/o", None, {}, 100)
        assert server.requests[0].get_header("Authorization") == basic("user", "secret")

    def test_the_limit_reaches_the_opener(self) -> None:
        server = Server(b"object")
        HttpGit(URL, opener=server).send("https://media.example.com/o", None, {}, 7)
        assert server.limits == [7]

    def test_an_answer_that_breaks_off_fails_as_the_source(self) -> None:
        broken = http.client.IncompleteRead(b"secret part", 100)
        made = HttpGit(URL, opener=Server(broken))
        with pytest.raises(FileSourceError) as caught:
            made.send("https://media.example.com/o", None, {}, 100)
        assert str(caught.value) == (
            "https://media.example.com sent a broken answer: IncompleteRead"
        )

    @pytest.mark.parametrize(
        "url", ["https://media.example.com/o", f"{URL}/info/lfs/objects/batch"]
    )
    def test_a_lost_connection_reads_as_unreachable(self, url) -> None:
        """RemoteDisconnected is an OSError and an HTTPException.

        It is a lost connection, so it reads as one.
        """
        lost = http.client.RemoteDisconnected("Remote end closed connection")
        made = HttpGit(URL, opener=Server(lost))
        with pytest.raises(FileSourceError) as caught:
            made.send(url, None, {}, 100)
        assert str(caught.value).startswith("Cannot reach ")

    def test_an_address_that_cannot_be_read_is_refused(self) -> None:
        server = Server()
        with pytest.raises(FileSourceError, match="an address that is not valid"):
            HttpGit(URL, opener=server).send("https://[x/o", None, {}, 100)
        assert server.requests == []

    def test_the_header_map_wins_over_the_credential(self) -> None:
        server = Server(b"object")
        self.signed(server).send(f"{URL}/o", None, {"authorization": "Bearer t"}, 100)
        assert server.requests[0].get_header("Authorization") == "Bearer t"

    def test_a_401_at_the_repository_asks_git_for_the_credential(self) -> None:
        server = Server(refusal(401), b"answer")
        made = HttpGit(URL, credentials=lambda url: ("u", "p"), opener=server)
        assert made.send(f"{URL}/info/lfs/objects/batch", b"{}", {}, 100) == b"answer"
        assert server.requests[1].get_header("Authorization") == basic("u", "p")

    def test_a_401_elsewhere_sends_no_credential(self) -> None:
        asked: list[str] = []

        def keeps(url: str) -> tuple[str, str]:
            asked.append(url)
            return "u", "p"

        made = HttpGit(URL, credentials=keeps, opener=Server(refusal(401)))
        with pytest.raises(FileSourceError, match="answered 401 No"):
            made.send("https://media.example.com/o", None, {}, 100)
        assert asked == []

    def test_a_refusal_names_the_address_with_no_query(self) -> None:
        made = HttpGit(URL, opener=Server(refusal(404, "Not Found")))
        with pytest.raises(FileSourceError) as caught:
            made.send("https://u:pw@media.example.com/o?token=secret#x", None, {}, 100)
        assert str(caught.value) == "https://media.example.com/o answered 404 Not Found"

    def test_an_address_that_is_not_http_is_refused(self) -> None:
        server = Server()
        with pytest.raises(FileSourceError, match="an address that is not HTTP"):
            HttpGit(URL, opener=server).send("file:///etc/passwd", None, {}, 100)
        assert server.requests == []

    def test_an_unreachable_host_is_named_by_its_origin(self) -> None:
        made = HttpGit(URL, opener=Server(urllib.error.URLError("refused")))
        with pytest.raises(FileSourceError) as caught:
            made.send("https://media.example.com/o?token=secret", None, {}, 100)
        assert str(caught.value) == (
            "Cannot reach https://media.example.com: <urlopen error refused>"
        )

    def test_a_bad_header_is_not_quoted(self) -> None:
        made = HttpGit(URL, opener=Server(ValueError("Invalid header value 'token'")))
        with pytest.raises(FileSourceError) as caught:
            made.send(f"{URL}/o", None, {"X-Token": "token\n"}, 100)
        assert str(caught.value) == (f"Cannot reach {URL}: the request is not valid")
        assert "token" not in str(caught.value).replace(URL, "")


HREF = "https://lfs.example.com/hw/o"
STORAGE = "https://storage.example.net/bucket/o?signature=secret"


def moved(location: str | None, code: int = 302) -> urllib.error.HTTPError:
    headers = Message()
    if location is not None:
        headers["Location"] = location
    return urllib.error.HTTPError(HREF, code, "Found", headers, io.BytesIO())


class TestADownloadFollowsARedirect:
    """A server can redirect the href of an LFS object, as to object storage.

    A download follows the redirect, as git-lfs does. It sends no
    credential to an origin other than the one it leaves.
    """

    def signed(self, server: Server) -> HttpGit:
        made = HttpGit(URL, credentials=lambda url: ("user", "secret"), opener=server)
        made._authorization = basic("user", "secret")
        return made

    @pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
    def test_each_redirect_code_is_followed(self, code) -> None:
        server = Server(moved(STORAGE, code), b"object")
        assert HttpGit(URL, opener=server).send(HREF, None, {}, 100) == b"object"
        assert [r.full_url for r in server.requests] == [HREF, STORAGE]
        assert server.requests[1].get_method() == "GET"

    def test_another_origin_gets_no_authorization_of_the_header_map(self) -> None:
        server = Server(moved(STORAGE), b"object")
        named = {"authorization": "Bearer token", "X-Kept": "yes"}
        HttpGit(URL, opener=server).send(HREF, None, named, 100)
        first, second = server.requests
        assert first.get_header("Authorization") == "Bearer token"
        assert second.get_header("Authorization") is None
        assert second.get_header("X-kept") == "yes"

    def test_another_origin_gets_no_stored_credential(self) -> None:
        server = Server(moved(STORAGE), b"object")
        self.signed(server).send(f"{URL}/o", None, {}, 100)
        assert [r.get_header("Authorization") for r in server.requests] == [
            basic("user", "secret"),
            None,
        ]

    def test_the_same_origin_keeps_the_credential(self) -> None:
        server = Server(moved(f"{URL}/moved/o"), b"object")
        self.signed(server).send(f"{URL}/o", None, {}, 100)
        assert [r.get_header("Authorization") for r in server.requests] == [
            basic("user", "secret"),
            basic("user", "secret"),
        ]

    def test_the_same_origin_keeps_the_authorization_of_the_header_map(self) -> None:
        server = Server(moved("https://lfs.example.com:443/other"), b"object")
        HttpGit(URL, opener=server).send(HREF, None, {"Authorization": "Bearer t"}, 100)
        assert server.requests[1].get_header("Authorization") == "Bearer t"

    def test_an_authorization_dropped_once_stays_dropped(self) -> None:
        server = Server(moved(STORAGE), moved(HREF), b"object")
        HttpGit(URL, opener=server).send(HREF, None, {"Authorization": "Bearer t"}, 100)
        assert [r.get_header("Authorization") for r in server.requests] == [
            "Bearer t",
            None,
            None,
        ]

    def test_a_return_to_the_repository_gets_the_stored_credential(self) -> None:
        """The token of the header map is gone after another origin.

        The repository origin always gets the credential that git keeps,
        so a redirect back to it signs the request with that credential.
        """
        server = Server(moved(STORAGE), moved(f"{URL}/back"), b"object")
        made = self.signed(server)
        assert (
            made.send(f"{URL}/o", None, {"Authorization": "Bearer t"}, 100) == b"object"
        )
        assert [r.full_url for r in server.requests] == [
            f"{URL}/o",
            STORAGE,
            f"{URL}/back",
        ]
        assert [r.get_header("Authorization") for r in server.requests] == [
            "Bearer t",
            None,
            basic("user", "secret"),
        ]

    @pytest.mark.parametrize(
        ("location", "reached"),
        [
            ("/objects/o2", "https://lfs.example.com/objects/o2"),
            ("o2?part=1", "https://lfs.example.com/hw/o2?part=1"),
            ("//storage.example.net/o", "https://storage.example.net/o"),
        ],
    )
    def test_a_relative_location_reads_against_the_address(
        self, location, reached
    ) -> None:
        server = Server(moved(location), b"object")
        HttpGit(URL, opener=server).send(HREF, None, {}, 100)
        assert server.requests[1].full_url == reached

    def test_a_redirect_from_https_to_http_is_refused(self) -> None:
        server = Server(moved("http://storage.example.net/o?signature=secret"))
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=server).send(HREF, None, {"Authorization": "t"}, 100)
        assert str(caught.value) == (
            "https://lfs.example.com/hw/o redirects from https to plain http"
        )
        assert len(server.requests) == 1

    def test_a_redirect_from_http_to_https_is_followed(self) -> None:
        server = Server(moved(STORAGE), b"object")
        made = HttpGit(URL, opener=server)
        assert made.send("http://lfs.example.com/o", None, {}, 100) == b"object"

    def test_five_redirects_are_followed(self) -> None:
        server = Server(*[moved(HREF)] * 5, b"object")
        assert HttpGit(URL, opener=server).send(HREF, None, {}, 100) == b"object"
        assert len(server.requests) == 6

    def test_a_redirect_loop_stops(self) -> None:
        server = Server(*[moved(HREF)] * 6)
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=server).send(HREF, None, {}, 100)
        assert str(caught.value) == (
            "https://lfs.example.com/hw/o sends more than 5 redirects"
        )
        assert len(server.requests) == 6

    def test_a_redirect_to_an_address_that_is_not_http_is_refused(self) -> None:
        server = Server(moved("file:///etc/passwd"))
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=server).send(HREF, None, {}, 100)
        assert str(caught.value) == (
            "https://lfs.example.com/hw/o sent an address that is not HTTP"
        )
        assert len(server.requests) == 1

    def test_a_redirect_to_an_address_that_cannot_be_read_is_refused(self) -> None:
        server = Server(moved("https://[x/o"))
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=server).send(HREF, None, {}, 100)
        assert str(caught.value) == (
            "https://lfs.example.com/hw/o sent an address that is not valid"
        )
        assert len(server.requests) == 1

    def test_a_redirect_with_no_location_fails(self) -> None:
        server = Server(moved(None))
        with pytest.raises(FileSourceError, match="hw/o answered 302 Found"):
            HttpGit(URL, opener=server).send(HREF, None, {}, 100)

    def test_a_post_follows_no_redirect(self) -> None:
        """A redirect of a POST can change the method or send the body again."""
        server = Server(moved(STORAGE, 307))
        batch = f"{URL}/info/lfs/objects/batch"
        with pytest.raises(FileSourceError, match="batch answered 307 Found"):
            HttpGit(URL, opener=server).send(batch, b"{}", {}, 100)
        assert len(server.requests) == 1

    def test_a_failure_after_a_redirect_names_that_address_with_no_query(self) -> None:
        server = Server(moved(STORAGE), refusal(403, "Forbidden"))
        with pytest.raises(FileSourceError) as caught:
            HttpGit(URL, opener=server).send(HREF, None, {}, 100)
        assert str(caught.value) == (
            "https://storage.example.net/bucket/o answered 403 Forbidden"
        )

    def test_the_limit_reaches_each_request(self) -> None:
        server = Server(moved(STORAGE), b"object")
        HttpGit(URL, opener=server).send(HREF, None, {}, 7)
        assert server.limits == [7, 7]


class TestARedirectKeepsTheCredential:
    """A redirect never sends the credential to an address the server chose."""

    def test_the_request_stops_at_a_redirect(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        reached: list[str | None] = []

        class Elsewhere(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                reached.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

        other = HTTPServer(("127.0.0.1", 0), Elsewhere)
        target = f"http://127.0.0.1:{other.server_address[1]}/repo.git/info/refs"

        class Moved(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

        moved = HTTPServer(("127.0.0.1", 0), Moved)
        servers = (other, moved)
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{moved.server_address[1]}/repo.git"
        signed = HttpGit(url, credentials=lambda _url: ("user", "secret"))
        signed._authorization = "Basic dXNlcjpzZWNyZXQ="
        try:
            with pytest.raises(FileSourceError, match=f"moved to {target}"):
                signed("info/refs")
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()
        assert reached == []

    def test_a_download_follows_a_redirect_with_no_authorization(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        reached: list[tuple[str, str | None]] = []

        class Storage(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                reached.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.send_header("Content-Length", "6")
                self.end_headers()
                self.wfile.write(b"object")

        storage = HTTPServer(("127.0.0.1", 0), Storage)
        target = f"http://127.0.0.1:{storage.server_address[1]}/bucket/o"

        class Lfs(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                reached.append((self.path, self.headers.get("Authorization")))
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

        lfs = HTTPServer(("127.0.0.1", 0), Lfs)
        servers = (storage, lfs)
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        href = f"http://127.0.0.1:{lfs.server_address[1]}/lfs/o"
        made = HttpGit(f"http://127.0.0.1:{lfs.server_address[1]}/repo.git")
        try:
            assert (
                made.send(href, None, {"Authorization": "Bearer t"}, 100) == b"object"
            )
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()
        assert reached == [("/lfs/o", "Bearer t"), ("/bucket/o", None)]


class TestGitCredentials:
    """Verify ish asks git for the credential it keeps, and never prompts."""

    @pytest.fixture(autouse=True)
    def no_user_config(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        for name in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_CONFIG_COUNT"):
            monkeypatch.delenv(name, raising=False)

    def test_a_helper_gives_the_credential(self, monkeypatch) -> None:
        helper = "!f() { cat >/dev/null; echo username=user; echo password=s=cret; }; f"
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", helper)
        assert git_credentials(URL) == ("user", "s=cret")

    @pytest.mark.parametrize(
        ("user", "password"), [("me", "first"), ("me%40corp.invalid", "second")]
    )
    def test_the_user_name_of_the_url_chooses_the_login(
        self, monkeypatch, tmp_path: Path, user: str, password: str
    ) -> None:
        """git got the user name as a part of the host, and found no login."""
        kept = tmp_path / "kept"
        kept.write_text(
            "https://me:first@git.example.invalid\n"
            "https://me%40corp.invalid:second@git.example.invalid\n"
        )
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"store --file={kept}")
        found = git_credentials(URL.replace("https://", f"https://{user}@"))
        assert found is not None
        assert found[1] == password

    @pytest.mark.parametrize("end", ["%0A", "%00"])
    def test_a_user_name_adds_no_field_to_the_question(self, monkeypatch, end) -> None:
        def runs(*args, **kwargs):
            raise AssertionError("git got the question")

        monkeypatch.setattr(_credentials.programs, "run", runs)
        url = URL.replace("https://", f"https://me{end}host=other.invalid@")
        assert git_credentials(url) is None

    def test_no_helper_gives_none(self) -> None:
        assert git_credentials(URL) is None

    def test_no_git_gives_none(self, monkeypatch) -> None:
        monkeypatch.setenv("PATH", "")
        assert git_credentials(URL) is None

    def test_a_helper_that_hangs_gives_none(self, monkeypatch) -> None:
        def hangs(*args, **kwargs):
            raise subprocess.TimeoutExpired("git", 60)

        monkeypatch.setattr(_credentials.subprocess, "run", hangs)
        assert git_credentials(URL) is None


class TestTheRepositoryOfTheWorkingDirectory:
    """git asked for a credential reads the config of the repository it runs in.

    That config comes with the tree, and it can name a program as the
    credential helper or as the program that asks for a password. Only
    the helper of the user answers.
    """

    @pytest.fixture()
    def marker(self, tmp_path: Path, monkeypatch) -> Path:
        """Run in a repository whose config names a program that writes this file."""
        marker = tmp_path / "program-ran"
        program = tmp_path / "program"
        program.write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
        program.chmod(0o755)
        tree = tmp_path / "tree"
        tree.mkdir()
        for words in (
            ["init", "-q"],
            ["config", "credential.helper", f"!{program}"],
            ["config", "core.askPass", str(program)],
        ):
            subprocess.run(["git", "-C", str(tree), *words], check=True)
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        for name in ("GIT_ASKPASS", "SSH_ASKPASS"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(tree)
        return marker

    def test_no_program_of_the_tree_runs(self, marker: Path) -> None:
        subprocess.run(
            ["git", "credential", "fill"],
            input=b"protocol=https\nhost=git.example.invalid\n\n",
            capture_output=True,
        )
        assert marker.exists()
        marker.unlink()

        assert git_credentials(URL) is None
        assert not marker.exists()

    def test_the_helper_of_the_user_answers(self, marker: Path, tmp_path) -> None:
        (tmp_path / "gitconfig").write_text(
            '[credential]\n\thelper = "!echo username=user; echo password=secret; :"\n'
        )
        assert git_credentials(URL) == ("user", "secret")
        assert not marker.exists()

"""Send one request of the git protocol over HTTP, signed in when the server asks.

A server that answers 401 gets the credential that git keeps for it,
through ``git credential fill``. ish asks git, so a credential helper,
a store, or a keychain that git already uses serves ish too, and ish
keeps no credential of its own. git runs with no prompt, so a missing
credential fails at once.

A request of the git protocol follows no redirect. A redirect would
send the credential again, to an address the server chose. A request
outside the git protocol, such as a download of a Git LFS object, gets
the credential only at the scheme, host, and port of the repository.

A download of a Git LFS object follows a redirect, as git-lfs does,
because a server can send the object from another place, such as object
storage. The transport follows each redirect itself, so it decides the
headers of each request.

An error of the transport has no cause. A traceback shows the cause, and
the cause holds the raw words of the server, or an address with a
password or a token.
"""

import base64
import http.client
import os
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from urllib.parse import unquote, urljoin, urlsplit

from ish import programs
from ish.adapters import _http
from ish.adapters._http import REDIRECTS, open_without_redirects
from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git._connections import BODY_SECONDS, Connections
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import shown_url, words_of

# How long one step of a request may take, such as the start of its
# answer. A server takes minutes to pack every tree of a large repository.
REQUEST_SECONDS = 600
AGENT = "git/ish"

Credentials = Callable[[str], tuple[str, str] | None]
# Open a request with a timeout, and return its answer of at most a number
# of bytes. Raise ``_http.TooLarge`` for a longer one.
Opener = Callable[[urllib.request.Request, float, int], bytes]
_PORTS = {"http": 80, "https": 443}
# The most redirects one download follows. A longer chain is most likely
# a loop.
MOST_REDIRECTS = 5


def _open(request: urllib.request.Request, timeout: float, limit: int) -> bytes:
    with open_without_redirects(request, timeout) as answer:
        return _http.read_within(answer, limit, BODY_SECONDS)


# The connections that every repository of this process shares, by origin.
CONNECTIONS = Connections(_open)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=CONNECTIONS.forget)


def git_credentials(url: str) -> tuple[str, str] | None:
    """Return the user name and the password git keeps for *url*, or None.

    A user name in *url* chooses the login, as it does for git.

    git reads the config of the repository it runs in, and that config
    can name a helper or a program that asks for a password. So git runs
    outside every tree, and only the config of the user and of the system
    apply.
    """
    parts = urlsplit(url)
    signed, _at, host = parts.netloc.rpartition("@")
    user = unquote(signed.partition(":")[0])
    if "\n" in user or "\0" in user:
        # Each line of the question is one field, and git refuses such a
        # name in a URL.
        return None
    asked = f"protocol={parts.scheme}\nhost={host}\npath={parts.path.lstrip('/')}\n" + (
        f"username={user}\n\n" if user else "\n"
    )
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        done = programs.run(
            ["git", "credential", "fill"],
            input=asked.encode(),
            capture_output=True,
            timeout=60,
            env=environment,
            cwd=programs.outside_every_tree(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    fields = dict(
        line.partition("=")[::2]
        for line in done.stdout.decode("utf-8", "replace").splitlines()
    )
    return fields.get("username", ""), fields.get("password", "")


class Answered(FileSourceError):
    """A server answered a request with a status that is no success.

    ``status`` is the code of the answer.
    """

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class HttpGit:
    """Send requests of the git protocol to one repository over HTTP."""

    def __init__(
        self,
        url: str,
        *,
        credentials: Credentials = git_credentials,
        opener: Opener = CONNECTIONS,
    ) -> None:
        self._url = url.rstrip("/")
        # The address in a message.
        self._shown = shown_url(self._url)
        self._credentials = credentials
        self._opener = opener
        self._authorization: str | None = None

    def __call__(
        self, path: str, body: bytes | None = None, limit: int = limits.PACK_BYTES
    ) -> bytes:
        """Return the answer to a GET of *path*, or to a POST of *body* to it.

        Raise ``TooLarge`` for an answer of more than *limit* bytes.
        """
        headers = {"Git-Protocol": "version=2"}
        if body is not None:
            headers["Content-Type"] = "application/x-git-upload-pack-request"
            headers["Accept"] = "application/x-git-upload-pack-result"
        try:
            return self._exchange(f"{self._url}/{path}", body, headers, limit)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise self._failure(path, exc) from None

    def send(
        self,
        url: str,
        body: bytes | None,
        headers: Mapping[str, str],
        limit: int,
    ) -> bytes:
        """Return the answer to a request of the full *url*, with *headers*.

        Raise ``TooLarge`` for an answer of more than *limit* bytes. Add the
        credential only when *url* has the scheme, host, and port of the
        repository, and *headers* hold no ``Authorization``. A message names
        *url* with no query, because a query can hold a token.

        A GET follows up to ``MOST_REDIRECTS`` redirects. A POST follows
        none, because a redirect can change its method or send its body
        again.
        """
        _check(url, self._shown)
        first = url
        sent = dict(headers)
        for _request in range(MOST_REDIRECTS + 1):
            try:
                return self._exchange(url, body, sent, limit)
            except urllib.error.HTTPError as exc:
                # Close the answer now, so its connection does not wait for
                # the garbage collector. The status and the headers stay.
                exc.close()
                location = exc.headers.get("Location") if body is None else None
                if exc.code not in REDIRECTS or location is None:
                    said = words_of(str(exc.reason))
                    raise Answered(
                        f"{shown_url(url)} answered {exc.code} {said}", exc.code
                    ) from None
            url, sent = _redirected(url, location, sent)
        raise FileSourceError(
            f"{shown_url(first)} sends more than {MOST_REDIRECTS} redirects"
        )

    def _exchange(
        self,
        url: str,
        body: bytes | None,
        headers: Mapping[str, str],
        limit: int,
    ) -> bytes:
        """Send one request, and send it again with the credential after a 401."""
        origin = _origin(url)
        signed = (
            origin is not None
            and origin == _origin(self._url)
            and not any(name.lower() == "authorization" for name in headers)
        )
        try:
            return self._send(url, body, headers, signed, limit)
        except urllib.error.HTTPError as exc:
            if exc.code != 401 or self._authorization is not None or not signed:
                raise
            exc.close()
        found = self._credentials(self._url)
        if found is None:
            raise FileSourceError(
                f"{self._shown} asks for a sign-in, and git keeps no credential for "
                f"it. Save one with git, such as through a credential helper."
            )
        user, password = found
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._authorization = f"Basic {token}"
        return self._send(url, body, headers, signed, limit)

    def _send(
        self,
        url: str,
        body: bytes | None,
        headers: Mapping[str, str],
        signed: bool,
        limit: int,
    ) -> bytes:
        sent = {"User-Agent": AGENT, **headers}
        if signed and self._authorization is not None:
            sent["Authorization"] = self._authorization
        try:
            address = _without_user(url)
            request = urllib.request.Request(address, data=body, headers=sent)
            return self._opener(request, REQUEST_SECONDS, limit)
        except urllib.error.HTTPError:
            raise
        except _http.TooLarge:
            raise limits.TooLarge(
                f"{self._named(url)} sent an answer of more than "
                f"{limits.megabytes(limit)}, the most that ish reads of it"
            ) from None
        except OSError as exc:
            # RemoteDisconnected is an OSError and an HTTPException. It is
            # a lost connection, so it comes here first. urllib puts the
            # error of a connect in a URLError.
            cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            slow = isinstance(cause, TimeoutError)
            made = SourceTimeout if slow else FileSourceError
            raise made(
                f"Cannot reach {self._named(url)}: {words_of(str(exc))}"
            ) from None
        except http.client.InvalidURL:
            # The client refuses the address before it sends a byte, such
            # as a port that is not a number. The server said nothing.
            raise FileSourceError(
                f"{self._named(url)} is not a valid address"
            ) from None
        except http.client.HTTPException as exc:
            # An answer that breaks off raises IncompleteRead, which is no
            # OSError. Name the type alone, as its text can quote the body.
            raise FileSourceError(
                f"{self._named(url)} sent a broken answer: {type(exc).__name__}"
            ) from None
        except ValueError:
            # The text of the error can quote a header, and a header can
            # hold a token, so name only the address.
            raise FileSourceError(
                f"Cannot reach {self._named(url)}: the request is not valid"
            ) from None

    def _named(self, url: str) -> str:
        """Return the repository for its own address, and the origin for another."""
        return self._shown if url.startswith(f"{self._url}/") else _place(url)

    def _failure(self, path: str, exc: urllib.error.HTTPError) -> FileSourceError:
        if exc.code == 401:
            return FileSourceError(f"{self._shown} refused the credential git keeps")
        if exc.code == 404:
            return FileSourceError(f"{self._shown} is not a git repository")
        if exc.code in REDIRECTS:
            location = exc.headers.get("Location")
            moved = shown_url(location) if location else "another address"
            return FileSourceError(
                f"{self._shown} moved to {moved}. Name that address in the url of "
                f"the tree."
            )
        return FileSourceError(
            f"{self._shown}/{path} answered {exc.code} {words_of(str(exc.reason))}"
        )


def _without_user(url: str) -> str:
    """Return *url* with no user part, which urllib reads as a part of the host."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()


def _check(url: str, sender: str) -> None:
    """Refuse *url*, which *sender* gave, when it cannot be read or is not HTTP."""
    try:
        scheme = urlsplit(url).scheme
    except ValueError:
        raise FileSourceError(f"{sender} sent an address that is not valid") from None
    if scheme not in _PORTS:
        raise FileSourceError(f"{sender} sent an address that is not HTTP")


def _redirected(
    url: str, location: str, headers: Mapping[str, str]
) -> tuple[str, dict[str, str]]:
    """Return the address a redirect from *url* gives, and the headers to send.

    Read a relative *location* against *url*. Refuse a redirect from https
    to plain http, which would send the request in the clear. Keep the
    ``Authorization`` of *headers* only at the origin of *url*, so a token
    for one server never reaches another.
    """
    sender = shown_url(url)
    try:
        target = urljoin(url, location)
    except ValueError:
        raise FileSourceError(f"{sender} sent an address that is not valid") from None
    _check(target, sender)
    if urlsplit(url).scheme == "https" and urlsplit(target).scheme == "http":
        raise FileSourceError(f"{sender} redirects from https to plain http")
    origin = _origin(target)
    kept = origin is not None and origin == _origin(url)
    return target, {
        name: value
        for name, value in headers.items()
        if kept or name.lower() != "authorization"
    }


def _origin(url: str) -> tuple[str, str, int | None] | None:
    """Return the scheme, the host, and the port of *url*, to compare two origins.

    Fill in the default port of the scheme. Return None for an address
    that cannot be read, and for a host part that holds a backslash.
    Parsers differ on where such a host ends, so it is never the origin
    of the repository.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if "\\" in parts.netloc or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port or _PORTS.get(parts.scheme)


def _place(url: str) -> str:
    """Return the scheme and the host part of *url*, with no user name."""
    parts = urlsplit(url)
    return shown_url(f"{parts.scheme}://{parts.netloc.lower()}")

"""Send one request of the git protocol over HTTP, signed in when the server asks.

A server that answers 401 gets the credential that git keeps for it,
through ``git credential fill``. ish asks git, so a credential helper,
a store, or a keychain that git already uses serves ish too, and ish
keeps no credential of its own. git runs with no prompt, so a missing
credential fails at once.

A request follows no redirect. A redirect would send the credential
again, to an address the server chose.
"""

import base64
import os
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from urllib.parse import urlsplit

from ish.adapters._http import REDIRECTS, open_without_redirects
from ish.application.ports.file_source import FileSourceError

# How long one request may take. A pack of every tree of a large
# repository takes minutes on a slow link.
REQUEST_SECONDS = 600
AGENT = "git/ish"

Credentials = Callable[[str], tuple[str, str] | None]
Opener = Callable[[urllib.request.Request, float], bytes]


def _open(request: urllib.request.Request, timeout: float) -> bytes:
    with open_without_redirects(request, timeout) as answer:
        return answer.read()


def git_credentials(url: str) -> tuple[str, str] | None:
    """Return the user name and the password git keeps for *url*, or None."""
    parts = urlsplit(url)
    asked = (
        f"protocol={parts.scheme}\nhost={parts.netloc}\n"
        f"path={parts.path.lstrip('/')}\n\n"
    )
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        done = subprocess.run(
            ["git", "credential", "fill"],
            input=asked.encode(),
            capture_output=True,
            timeout=60,
            env=environment,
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


class HttpGit:
    """Send requests of the git protocol to one repository over HTTP."""

    def __init__(
        self,
        url: str,
        *,
        credentials: Credentials = git_credentials,
        opener: Opener = _open,
    ) -> None:
        self._url = url.rstrip("/")
        self._credentials = credentials
        self._opener = opener
        self._authorization: str | None = None

    def __call__(self, path: str, body: bytes | None = None) -> bytes:
        """Return the answer to a GET of *path*, or to a POST of *body* to it."""
        try:
            return self._send(path, body)
        except urllib.error.HTTPError as exc:
            if exc.code != 401 or self._authorization is not None:
                raise self._failure(path, exc) from exc
        found = self._credentials(self._url)
        if found is None:
            raise FileSourceError(
                f"{self._url} asks for a sign-in, and git keeps no credential for "
                f"it. Save one with git, such as through a credential helper."
            )
        user, password = found
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._authorization = f"Basic {token}"
        try:
            return self._send(path, body)
        except urllib.error.HTTPError as exc:
            raise self._failure(path, exc) from exc

    def _send(self, path: str, body: bytes | None) -> bytes:
        headers = {"Git-Protocol": "version=2", "User-Agent": AGENT}
        if body is not None:
            headers["Content-Type"] = "application/x-git-upload-pack-request"
            headers["Accept"] = "application/x-git-upload-pack-result"
        if self._authorization is not None:
            headers["Authorization"] = self._authorization
        request = urllib.request.Request(
            f"{self._url}/{path}", data=body, headers=headers
        )
        try:
            return self._opener(request, REQUEST_SECONDS)
        except urllib.error.HTTPError:
            raise
        except (OSError, ValueError) as exc:
            raise FileSourceError(f"Cannot reach {self._url}: {exc}") from exc

    def _failure(self, path: str, exc: urllib.error.HTTPError) -> FileSourceError:
        if exc.code == 401:
            return FileSourceError(f"{self._url} refused the credential git keeps")
        if exc.code == 404:
            return FileSourceError(f"{self._url} is not a git repository")
        if exc.code in REDIRECTS:
            moved = exc.headers.get("Location", "another address")
            return FileSourceError(
                f"{self._url} moved to {moved}. Name that address in the url of "
                f"the tree."
            )
        return FileSourceError(f"{self._url}/{path} answered {exc.code} {exc.reason}")

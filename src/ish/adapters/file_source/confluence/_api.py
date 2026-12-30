"""Send one request to the REST API of a wiki, and read its answer.

Each request holds the token from the start. A wiki that anybody can read
answers a request with no token too, and leaves out each page that the
token could read. Such a listing looks whole, so the index would lose the
pages. With no token, ish sends nothing.

The token is a personal access token, and git keeps it. The host of its
entry is the one of the wiki with ``.invalid`` at the end, which names no
server. Under the real host, git could give the token to a git server there.

A request follows no redirect, because a redirect sends the token to an
address that the server chose. No message quotes the words of the server,
because they can repeat the token.
"""

import http.client
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from ish.adapters import _http
from ish.adapters.file_source._connections import CONNECTIONS
from ish.adapters.file_source._credentials import git_credentials
from ish.adapters.file_source._requests import Answered, failures
from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.confluence import _limits as limits
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import shown_url
from ish.domain.text import storable

AGENT = "ish"
# The user name of the entry of git. A token has none.
USER = "confluence"

Credentials = Callable[[str], tuple[str, str] | None]
# Open a request with a timeout, and return its answer of at most a number
# of bytes, whose body arrives in ``body_seconds``.
Opener = Callable[..., bytes]

# The number of a page. The index holds an integer of 64 bits.
_PAGE = re.compile(r"[1-9][0-9]{0,18}")
_MOST = 2**63 - 1

# The statuses of a server that has too much to do, or that does not run now.
_BUSY = frozenset({429, 502, 503})
# The status of a gateway that got no answer of the wiki in time.
_LATE = 504


class Busy(SourceTimeout):
    """The wiki answered that it takes no request now."""


class Unsigned(FileSourceError):
    """The wiki takes no request, because the token is missing or refused.

    *reason* is one sentence that says so, and *advice* holds the command that
    saves a token. The text of the error has both.
    """

    def __init__(self, reason: str, advice: str) -> None:
        super().__init__(f"{reason} {advice}")
        self.reason, self.advice = reason, advice


class Reply:
    """One JSON object of an answer. Each read of a field checks its type.

    Raise ``FileSourceError`` for a field that is not there or that has
    another type. The error names the field, never its value.
    """

    __slots__ = ("_fields", "_shown")

    def __init__(self, value: object, shown: str) -> None:
        """Read *value*, which the wiki at *shown* sent."""
        if not isinstance(value, dict):
            raise FileSourceError(f"{shown} sent a damaged answer")
        self._fields = value
        self._shown = shown

    def __contains__(self, name: str) -> bool:
        return name in self._fields

    def text(self, name: str) -> str:
        """Return the text of the field *name*, which UTF-8 can hold."""
        return storable(self._of(name, str))

    def count(self, name: str) -> int:
        """Return the number of the field *name*, which the index can hold."""
        value = self._of(name, int)
        if isinstance(value, bool) or not 0 <= value <= _MOST:
            raise self._damaged(name)
        return value

    def inner(self, name: str) -> "Reply":
        """Return the object of the field *name*."""
        return Reply(self._of(name, dict), self._shown)

    def each(self, name: str) -> "list[Reply]":
        """Return each object of the list *name*."""
        return [Reply(value, self._shown) for value in self._of(name, list)]

    def number(self) -> str:
        """Return the number of the page that this object is."""
        number = self._of("id", str)
        if not _PAGE.fullmatch(number):
            raise self._damaged("id")
        return number

    def title(self) -> str:
        """Return the title of the page that this object is, or "" for none."""
        return "" if self._fields.get("title") is None else self.text("title")

    def _of(self, name: str, kind: type) -> Any:
        value = self._fields.get(name)
        if not isinstance(value, kind):
            raise self._damaged(name)
        return value

    def _damaged(self, name: str) -> FileSourceError:
        return FileSourceError(
            f"{self._shown} sent a damaged answer, with no valid {name!r}"
        )


class Wiki:
    """Ask the REST API of one wiki. Any number of threads can ask at one time."""

    def __init__(
        self,
        site: str,
        *,
        credentials: Credentials = git_credentials,
        opener: Opener = CONNECTIONS,
    ) -> None:
        """Ask the wiki at *site*, an address with no slash at its end."""
        self._site = site
        host, colon, port = urlsplit(site).netloc.partition(":")
        self._keeper = f"{host}.invalid{colon}{port}"
        self._credentials = credentials
        self._opener = opener
        self._token = ""

    def get(self, place: str, **query: str | int) -> Reply:
        """Return the answer to a GET of *place* with *query*.

        Raise ``Answered`` for a status that is no success, ``TooLarge`` for
        an answer past its limit, ``Unsigned`` for a token that does not serve,
        and ``SourceTimeout`` for no answer in time. That is a ``Busy`` when
        the wiki has too much to do.
        """
        token = self._signed()
        address = f"{self._site}/rest/api/{place}"
        most = limits.ANSWER_BYTES
        try:
            with failures(lambda: self._site, most):
                request = urllib.request.Request(
                    f"{address}?{urlencode(query, quote_via=quote)}",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                        "User-Agent": AGENT,
                    },
                )
                data = self._opener(
                    request,
                    limits.STEP_SECONDS,
                    most,
                    body_seconds=limits.BODY_SECONDS,
                )
        except urllib.error.HTTPError as exc:
            exc.close()
            raise self._refusal(address, exc) from None
        try:
            return Reply(_http.decoded(data), self._site)
        except _http.NotJson:
            raise FileSourceError(
                f"{self._site} sent an answer that is not JSON"
            ) from None

    def _signed(self) -> str:
        """Return the token that git keeps. Ask git only once for it.

        A helper that git binds to no server gives its one password for each
        host. Its user name is another one, so such a password is no token.
        """
        if not self._token:
            found = self._credentials(f"https://{USER}@{self._keeper}")
            if found is None or found[0] != USER or not found[1]:
                raise self._unsigned(f"git keeps no token for {self._site}.")
            self._token = found[1]
        return self._token

    def _refusal(self, address: str, exc: urllib.error.HTTPError) -> FileSourceError:
        """Return the error of a status that is no success."""
        if exc.code == 401:
            # The next request asks git again, so a new token serves it.
            self._token = ""
            return self._unsigned(
                f"{self._site} refused the token that git keeps for it."
            )
        if exc.code in _http.REDIRECTS:
            place = _origin(exc.headers.get("Location"))
            return self._unsigned(f"{self._site} redirects ish to {place}.")
        phrase = http.client.responses.get(exc.code, "")
        said = f"{address} answered {exc.code} {phrase}".rstrip()
        if exc.code in _BUSY:
            return Busy(said)
        return SourceTimeout(said) if exc.code == _LATE else Answered(said, exc.code)

    def _unsigned(self, reason: str) -> Unsigned:
        """Return an error with *reason*, and with the command that saves a token.

        The command comes last, so a person can copy all of the end. A
        report of a refresh cuts a long error, so the text before it is short.
        """
        return Unsigned(
            reason,
            f"Make a personal access token in your wiki profile. git saves "
            f"it only when 'git config --get-all credential.helper' shows a helper. "
            f"In bash or zsh, run: "
            f"printf 'Token: '; read -rs TOKEN; printf 'protocol=https\\n"
            f"host={self._keeper}\\nusername={USER}\\npassword=%s\\n\\n' "
            f'"$TOKEN" | git credential approve; unset TOKEN',
        )


def _origin(location: str | None) -> str:
    """Return the scheme and the host of *location*, or "another page" for none.

    Show no path, because a server can put anything in it.
    """
    try:
        parts = urlsplit(location or "")
    except ValueError:
        return "another page"
    host = parts.netloc.rpartition("@")[2]
    return shown_url(f"{parts.scheme}://{host}") if host else "another page"

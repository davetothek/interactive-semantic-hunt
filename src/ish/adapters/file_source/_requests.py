"""Name the ways one request of a file source over HTTP can fail.

An error of a request has no cause. A traceback shows the cause, and the
cause holds the raw words of the server, or an address with a password or
a token.
"""

import contextlib
import http.client
import urllib.error
from collections.abc import Callable, Iterator

from ish.adapters import _http
from ish.adapters.file_source._silence import SourceTimeout
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import words_of


class Answered(FileSourceError):
    """A server answered a request with a status that is no success.

    ``status`` is the code of the answer.
    """

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class TooLarge(FileSourceError):
    """A server sent more than a limit of ish allows."""


def megabytes(size: int) -> str:
    """Return *size* in MB, for a message that names a limit."""
    return f"{size / 2**20:g} MB"


@contextlib.contextmanager
def failures(named: Callable[[], str], limit: int) -> Iterator[None]:
    """Raise ``FileSourceError`` for a request in the block that fails.

    *named* returns the server as a message shows it. *limit* is the most
    bytes of the answer. An ``HTTPError`` passes, because each source reads
    a status in its own way. An answer past *limit* raises ``TooLarge``,
    and a silent server raises ``SourceTimeout``.
    """
    try:
        yield
    except urllib.error.HTTPError:
        raise
    except _http.TooLarge:
        raise TooLarge(
            f"{named()} sent an answer of more than "
            f"{megabytes(limit)}, the most that ish reads of it"
        ) from None
    except OSError as exc:
        # RemoteDisconnected is an OSError and an HTTPException. It is
        # a lost connection, so it comes here first. urllib puts the
        # error of a connect in a URLError.
        cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        slow = isinstance(cause, TimeoutError)
        made = SourceTimeout if slow else FileSourceError
        raise made(f"Cannot reach {named()}: {words_of(str(exc))}") from None
    except http.client.InvalidURL:
        # The client refuses the address before it sends a byte, such
        # as a port that is not a number. The server said nothing.
        raise FileSourceError(f"{named()} is not a valid address") from None
    except http.client.HTTPException as exc:
        # An answer that breaks off raises IncompleteRead, which is no
        # OSError. Name the type alone, as its text can quote the body.
        raise FileSourceError(
            f"{named()} sent a broken answer: {type(exc).__name__}"
        ) from None
    except ValueError:
        # The text of the error can quote a header, and a header can
        # hold a token, so name only the address.
        raise FileSourceError(
            f"Cannot reach {named()}: the request is not valid"
        ) from None

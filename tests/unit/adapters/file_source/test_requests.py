"""Test what each file source over HTTP raises for a request that fails."""

import http.client
import urllib.error
from email.message import Message

import pytest

from ish.adapters import _http
from ish.adapters.file_source._requests import Answered, TooLarge, failures
from ish.adapters.file_source._silence import SourceTimeout
from ish.application.ports.file_source import FileSourceError

NAME = "https://wiki.example.com"


def ask(error: BaseException, limit: int = 2**20) -> None:
    """Raise *error* from a request to ``NAME`` of at most *limit* bytes."""
    with failures(lambda: NAME, limit):
        raise error


@pytest.mark.parametrize(
    ("error", "made", "message"),
    [
        (
            _http.TooLarge(2**20),
            TooLarge,
            f"{NAME} sent an answer of more than 1 MB, the most that ish reads of it",
        ),
        (TimeoutError("late"), SourceTimeout, f"Cannot reach {NAME}: late"),
        (
            urllib.error.URLError(TimeoutError("late")),
            SourceTimeout,
            f"Cannot reach {NAME}: <urlopen error late>",
        ),
        (ConnectionResetError("gone"), FileSourceError, f"Cannot reach {NAME}: gone"),
        (
            http.client.InvalidURL("secret"),
            FileSourceError,
            f"{NAME} is not a valid address",
        ),
        (
            http.client.IncompleteRead(b"secret"),
            FileSourceError,
            f"{NAME} sent a broken answer: IncompleteRead",
        ),
        (
            ValueError("secret"),
            FileSourceError,
            f"Cannot reach {NAME}: the request is not valid",
        ),
    ],
)
def test_an_error_of_a_request_becomes_an_error_of_the_source(
    error: Exception, made: type[FileSourceError], message: str
) -> None:
    with pytest.raises(FileSourceError) as caught:
        ask(error)
    assert type(caught.value) is made
    assert str(caught.value) == message
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_an_error_status_passes_to_the_source() -> None:
    status = urllib.error.HTTPError(NAME, 404, "Not Found", Message(), None)
    with pytest.raises(urllib.error.HTTPError) as caught:
        ask(status)
    assert caught.value is status


def test_a_request_with_no_error_names_no_server() -> None:
    def named() -> str:
        raise AssertionError("no message needs the name")

    with failures(named, 1):
        pass


def test_an_answered_error_keeps_its_status() -> None:
    assert Answered("No", 422).status == 422

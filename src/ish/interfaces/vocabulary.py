"""The words that the picker, the chat of the terminal, and the window share.

Each front end draws its own screen. All of them take from here what to
call the state of an index and the side that a search reads, so a person
who learns one screen reads the next one at once. A front end that
starts a sentence with one of these words calls ``sentence()``.
"""

from enum import StrEnum
from typing import Protocol
from urllib.parse import urlparse


class Index(StrEnum):
    """The state of the index of a tree, with the one text that names it."""

    OPENING = "opening the index"
    REFRESHING = "refreshing"
    UP_TO_DATE = "up to date"
    PARTIAL = "partial"
    NO_INDEX = "no index"
    FAILED = "index failed"


class Reached(Protocol):
    """What a read of a tree reaches, as ``Reach`` of the session says it."""

    @property
    def partial(self) -> bool:
        """Return True for an answer from the sources beside a tree."""
        ...

    @property
    def empty(self) -> bool:
        """Return True when a read of the tree reaches no index."""
        ...


# The side of a tree that this machine holds.
THIS_MACHINE = "this machine"

# The side that a window names before the person has set a server.
A_SERVER = "server"


def index_words(state: Index) -> str:
    """Return the text of *state*, in lower case."""
    return state.value


def state_of(reach: Reached) -> Index:
    """Return the state of the index that a read reaches, once it is current."""
    if reach.empty:
        return Index.NO_INDEX
    return Index.PARTIAL if reach.partial else Index.UP_TO_DATE


def host_of(place: str) -> str | None:
    """Return the host of the server that *place* names, or None for a path.

    A place that is a URL without a host gives the whole place.
    """
    if "://" not in place:
        return None
    return urlparse(place).hostname or place


def side_words(host: str | None) -> str:
    """Return the name of the side that a search reads.

    *host* is the name of the server, or None for this machine.
    """
    return THIS_MACHINE if host is None else host


def sentence(words: str) -> str:
    """Return *words* with a capital letter, as a label or a pill starts."""
    return words[:1].upper() + words[1:]

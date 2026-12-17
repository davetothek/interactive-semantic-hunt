"""The home of what the views of the window share.

The window holds the session, the side the views read, the workers, the
status line, the filters, and the settings. Each view receives the window
as a ``Home`` and reads only what the protocol names. A view never
reaches into another view: what two views do together goes through a
method of the home.
"""

from typing import Any, Protocol

from ish.domain.chunk import Chunk
from ish.interfaces.python.session import Session
from ish.interfaces.worker import DaemonWorker


class Home(Protocol):
    """What a view of the window may read and call."""

    session: Any
    remote: Any
    remote_on: bool
    status: Any
    limit: int
    # Whether the stored index is readable.
    stored: bool
    # The text of a partial answer, which each local search shows.
    note: str | None
    indexer: DaemonWorker
    lister: DaemonWorker
    # The types and labels chosen in the filters, of the side shown.
    types: list[str]
    labels: list[str]
    # The text of each source a server sent, by its chunk.
    source_texts: dict[Chunk, str]

    @property
    def source(self) -> Session:
        """Return the session the views read: the server, or this machine."""
        ...

    def filters_row(self, view: str) -> None:
        """Add the type and label filters, which every view shares."""
        ...

    def filter_words(self) -> str:
        """Return the chosen filters as the words a query writes them in."""
        ...

    def ask_sign_in(self) -> None:
        """Ask the person to sign in to the server."""
        ...

    def source_html(self, chunk: Chunk) -> str:
        """Return the source of *chunk* as highlighted HTML."""
        ...

    def open_in_editor(self, chunk: Chunk) -> None:
        """Open *chunk* in the editor, or say why it cannot."""
        ...


def needs_login(exc: BaseException) -> bool:
    """Return True when *exc* says the person must sign in to the server.

    The client of a server names ``ish remote login`` in each error that
    a sign-in mends: no token yet, and a login the server refused.
    """
    return "ish remote login" in str(exc)

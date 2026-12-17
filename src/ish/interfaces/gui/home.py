"""The home of what the views of the window share.

The window holds the session, the side the views read, the workers, the
status line, the filters, and the settings. Each view receives the window
as a ``Home`` and reads only what the protocol names. A view never
reaches into another view: what two views do together goes through a
method of the home.
"""

from pathlib import Path
from typing import Any, Protocol

from ish.domain.chunk import Chunk
from ish.interfaces.python.session import Session
from ish.interfaces.worker import DaemonWorker


class Home(Protocol):
    """What a view of the window may read and call."""

    session: Any
    native: bool
    # The trees opened last, newest first. The first is the one open now.
    trees: list[str]
    remote: Any
    remote_on: bool
    status: Any
    # The icon bar of the views, whose value is the view shown.
    tabs: Any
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

    def set_remote(self, on: bool, *, keep: bool = True) -> None:
        """Read the server when *on*, or this machine, and search again."""
        ...

    async def search_again(self) -> None:
        """Search again for the query of the Search view."""
        ...

    async def open_tree(self, tree: Path) -> None:
        """Read *tree* from now on, in place of the tree open now."""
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


def short_path(path: Path) -> str:
    """Return *path* with the home directory written as ``~``."""
    home = Path.home()
    if path == home or path.is_relative_to(home):
        return "~/" + str(path.relative_to(home)) if path != home else "~"
    return str(path)

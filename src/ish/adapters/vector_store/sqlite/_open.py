"""Open the file of an index to read it, and tell why a file does not open.

The files are in WAL mode. SQLite reads such a file through a ``-wal`` and a
``-shm`` file beside it, and makes the two when they are not there. In a
directory that this process may not write, it cannot. ``immutable=1`` then
reads the file alone, takes no lock, and sees no write of another program.
Give it with ``mode=ro``, because it alone makes a file that is missing.

So decide for each file alone. An index can be at rest while another index of
its repository writes the shared store beside it. Never use ``immutable=1``
beside a ``-wal`` file, because it does not see the commits that wait there.
"""

import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from ish.application.ports.vector_store import StoreBusy

BUSY_SECONDS = 2.0
"""How long to wait for a lock before the store says the index is busy.

Long enough for a commit in flight to land. Short enough that a caller
hears an answer. One index run held a call for 1800 s, and the caller
gave up with nothing to act on.
"""

# What SQLite says of a file that this process may not write, or whose WAL
# files it cannot make. The code differs between releases of SQLite.
NOT_PERMITTED = (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN)


class Look(NamedTuple):
    """What changes when another program writes a file: a look at its disk entry."""

    file: tuple[int, int, int, int] | None
    # Whether commits can wait beside it.
    wal: bool


def look_at(path: Path) -> Look:
    """Return how the database file at *path* is now. Do not open it."""
    try:
        found = path.stat()
    except OSError:
        return Look(None, wal=False)
    file = (found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns)
    return Look(file, wal=path.with_name(path.name + "-wal").exists())


def _either_way(path: Path, open_as: Callable[[str], object]) -> bool:
    """Call *open_as* with the URI that reads *path*. Return True for an immutable one.

    The file name carries the name of the tree. A ``#``, ``?``, or ``%``
    in it ends or changes a URI that is written by hand, so quote the
    path as a URI.
    """
    uri = Path(os.path.abspath(path)).as_uri()
    try:
        open_as(f"{uri}?mode=ro")
    except sqlite3.OperationalError as exc:
        if code_of(exc) not in NOT_PERMITTED or look_at(path).wal:
            raise
    else:
        return False
    open_as(f"{uri}?mode=ro&immutable=1")
    return True


def connect_to_read(path: Path) -> tuple[sqlite3.Connection, bool]:
    """Open the database file at *path* read-only. Say whether it is immutable.

    Change no row, and make no file but the WAL files of SQLite. An immutable
    connection sees no write of another program, so a caller that keeps it
    compares ``look_at()``.
    """
    opened: list[sqlite3.Connection] = []

    def connect(uri: str) -> None:
        db = sqlite3.connect(
            uri, uri=True, timeout=BUSY_SECONDS, check_same_thread=False
        )
        try:
            # SQLite opens the file at the first read of it.
            db.execute("PRAGMA schema_version").fetchone()
        except BaseException:
            db.close()
            raise
        opened.append(db)

    immutable = _either_way(path, connect)
    return opened[0], immutable


def read_only(path: Path) -> sqlite3.Connection:
    """Open the database file at *path* read-only, for one look."""
    return connect_to_read(path)[0]


def attach_to_read(db: sqlite3.Connection, path: Path, name: str) -> bool:
    """Attach the file at *path* to *db* read-only, as *name*.

    Return True when it is immutable. *db* comes from ``connect_to_read()``.
    """
    return _either_way(
        path, lambda uri: db.execute(f"ATTACH DATABASE ? AS {name}", (uri,))
    )


def busy(path: Path, exc: sqlite3.OperationalError) -> Exception:
    """Return the error to raise for *exc*, named when a writer holds the file."""
    text = str(exc)
    if "lock" not in text and "busy" not in text:
        return exc
    return StoreBusy(
        f"Another process holds the index {path}. "
        f"An index run keeps the file until the run ends."
    )


def code_of(exc: sqlite3.DatabaseError) -> int:
    """Return the code of *exc* without its variant, which the high bytes hold."""
    return exc.sqlite_errorcode & 0xFF

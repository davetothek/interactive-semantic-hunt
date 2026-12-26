"""Let one writer into an index at a time, across processes and threads.

SQLite serializes the transactions of an index. A refresh is many
transactions, and a sweep between two of them deletes a vector that the
next one needs. So each writer holds the lock of the index from its
first read to its last write.

The vectors store that the indexes of a repository share has a lock of its
own. A sweep holds it from before it lists the indexes to its end. An index
that is new in the repository passes that lock once before its first write.
See ``sweeping()``.

Only a sweep holds two locks at one time: the lock of the shared store
first, and then the lock of each index. So no two programs wait for each
other.

The lock is a file beside the index. ``adapters/_file_lock.py`` takes and
frees it, and says why nothing may delete the file. A reader takes no
lock, and an ish release that knows no lock ignores it.
"""

import contextlib
import logging
import os
import sys
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from pathlib import Path

from ish.adapters._file_lock import LOOK_SECONDS, NO_LOCKS, free, open_lock
from ish.adapters._file_lock import take as _lock
from ish.application.ports.vector_store import LockFailed, StoreBusy

log = logging.getLogger(__name__)

LOCK_SUFFIX = ".lock"
"""What the name of the lock file adds to the name of its index file."""

# The files that a warning already named, so a server that refreshes every
# half minute says it once.
_REPORTED: set[Path] = set()


def lock_file(index_path: Path) -> Path:
    """Return the lock file of the index at *index_path*."""
    return index_path.with_name(index_path.name + LOCK_SUFFIX)


def _nothing() -> None:
    """Do nothing between two looks at the lock."""


def writing(
    index_path: Path,
    tree: Path | None,
    *,
    wait: bool = False,
    on_wait: Callable[[], None] = _nothing,
    pause: Callable[[float], None] = time.sleep,
    platform: str = sys.platform,
) -> AbstractContextManager[None]:
    """Hold the lock of the index at *index_path* until the context ends.

    *tree* is the tree that a message names. ``_holding()`` gives the
    terms.
    """
    return _holding(
        lock_file(index_path),
        f"the index of {tree or index_path}",
        "refreshes",
        wait=wait,
        on_wait=on_wait,
        pause=pause,
        platform=platform,
    )


def sweeping(
    shared: Path,
    repository: Path | None,
    *,
    wait: bool = False,
    on_wait: Callable[[], None] = _nothing,
) -> AbstractContextManager[None]:
    """Hold the lock of the vectors store at *shared* until the context ends.

    *repository* is what a message names. A sweep holds the lock, and then
    lists the indexes that share the store. A new index takes the lock and
    frees it at once, before its first write. Each sweep after that lists
    the index and waits for its lock, and no sweep before that still runs.
    """
    return _holding(
        lock_file(shared),
        f"the vectors of {repository or shared}",
        "sweeps",
        wait=wait,
        on_wait=on_wait,
    )


@contextlib.contextmanager
def _holding(
    path: Path,
    what: str,
    doing: str,
    *,
    wait: bool,
    on_wait: Callable[[], None],
    pause: Callable[[float], None] = time.sleep,
    platform: str = sys.platform,
) -> Generator[None]:
    """Hold the lock file at *path* until the context ends.

    A message names *what* the lock protects, and what the holder is
    *doing* with it. Raise ``StoreBusy`` when another writer holds the
    lock. With *wait*, say so once and wait. Call *on_wait* after each look
    that finds the lock held. An error that it raises ends the wait, and so
    does ctrl+c.

    Go on without a lock where the file system has none, and warn once.
    Raise ``LockFailed`` for every other error, such as a lock file of
    another user. Another writer can hold the lock then, and nobody here
    can tell.
    """
    try:
        descriptor = open_lock(path)
    except OSError as exc:
        raise _failed(what, path, exc) from exc
    try:
        told = False
        while not _take(descriptor, path, what, platform):
            busy = StoreBusy(f"Another ish program {doing} {what} now.")
            if not wait:
                raise busy
            if not told:
                log.warning("%s Waiting until it ends.", busy)
                told = True
            on_wait()
            pause(LOOK_SECONDS)
        try:
            yield
        finally:
            free(descriptor, platform)
    finally:
        os.close(descriptor)


def _failed(what: str, path: Path, exc: OSError) -> LockFailed:
    """Return the error for the lock file at *path* that *exc* keeps from a writer."""
    return LockFailed(
        f"Cannot lock {what} through {path}: {exc.strerror}. "
        "ish changes nothing there, because another program can write now."
    )


def _take(descriptor: int, path: Path, what: str, platform: str) -> bool:
    """Take the lock of an open file. Return False when another writer holds it.

    Return True where the file system has no locks, after a warning. Raise
    ``LockFailed`` for another error.
    """
    try:
        return _lock(descriptor, platform)
    except OSError as exc:
        if exc.errno not in NO_LOCKS:
            raise _failed(what, path, exc) from exc
        warn_once(
            path,
            f"Cannot lock {path}: {exc}. Run one ish program at a time on this index.",
        )
    return True


def warn_once(path: Path, text: str) -> None:
    """Log *text* as a warning about *path*, once in this process."""
    if path not in _REPORTED:
        _REPORTED.add(path)
        log.warning("%s", text)

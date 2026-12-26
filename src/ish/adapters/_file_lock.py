"""Lock an open file, on each system that ish runs on.

The system frees the lock when the process of its holder ends, also when
the process is killed. The lock is advisory, so it stops only a program
that asks for it.

Never delete a lock file. A process that holds the lock holds the file,
not its name. After a delete, the next process makes a new file under the
name and gets a lock of its own at once. Then two programs hold the lock.

``take()`` raises where the disk has no locks. Each caller decides what
that means for it.
"""

import contextlib
import errno
import os
import sys
from pathlib import Path

LOOK_SECONDS = 0.1
"""How long a program that waits rests between two looks at a lock."""

NO_LOCKS = frozenset(
    {errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS, errno.EINVAL}
)
"""What the lock call gives where the file system has no locks."""

# Who may read a lock file: the user alone.
FILE_MODE = 0o600


def open_lock(path: Path, *, create: bool = True) -> int:
    """Open the lock file at *path*, and return its descriptor.

    Make the file when it is not there, unless *create* is False.
    """
    return os.open(path, os.O_RDWR | (os.O_CREAT if create else 0), FILE_MODE)


def take(descriptor: int, platform: str = sys.platform) -> bool:
    """Take the lock of an open file. Return False when another holder has it.

    Wait for nothing. Raise ``OSError`` for each other answer of the
    system. Its number is one of ``NO_LOCKS`` where the disk has no locks.
    """
    # Windows says that access is denied for a lock that is held.
    held = PermissionError if platform == "win32" else BlockingIOError
    try:
        _call(descriptor, platform)
    except held:
        return False
    return True


def free(descriptor: int, platform: str = sys.platform) -> None:
    """Free the lock of an open file, before the file closes.

    Windows can free the lock of a closed file late. Pass over the error
    of a file system that has no locks.
    """
    with contextlib.suppress(OSError):
        _call(descriptor, platform, free=True)


def _call(descriptor: int, platform: str, *, free: bool = False) -> None:
    """Lock an open file, or free its lock, and wait for nothing.

    Use ``flock`` on POSIX. It locks the open file, so two threads that
    each open it exclude each other. ``lockf`` locks for the process, so
    it lets both in. ``locking`` of Windows locks for the open file too.
    It locks the first byte, which need not be there.
    """
    if platform == "win32":
        import msvcrt

        # Only Windows defines them.
        mode = getattr(msvcrt, "LK_UNLCK" if free else "LK_NBLCK")
        getattr(msvcrt, "locking")(descriptor, mode, 1)  # noqa: B009
        return
    import fcntl

    fcntl.flock(descriptor, fcntl.LOCK_UN if free else fcntl.LOCK_EX | fcntl.LOCK_NB)

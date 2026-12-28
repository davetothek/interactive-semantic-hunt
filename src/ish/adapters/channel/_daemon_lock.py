"""Let one daemon run for each data directory of a user.

A daemon holds the lock for its whole life, and only its holder opens a
doorway or replaces the socket file of a daemon that died. The lock of an
index goes on with a warning where the disk has no locks. This one does
not, because two daemons would then take the doorway from each other.

ish never deletes the lock file. A person can, with the whole data
directory, and the next daemon then locks a new file at the path. Only the
lock of the file at the path counts, so the older daemon gives way.
"""

import contextlib
import os
import time
from collections.abc import Callable
from pathlib import Path

from ish.adapters._file_lock import LOOK_SECONDS, NO_LOCKS, free, open_lock, take
from ish.adapters.channel._errors import unreachable
from ish.application.ports.channel import Unreachable

DIRECTORY_MODE = 0o700

# How long a daemon that starts looks for the lock, and opens its doorway
# again when it loses the lock. A program that only asks whether a daemon
# runs holds the lock for an instant.
TAKE_SECONDS = 1.0


class DaemonLock:
    """Hold the lock file at one path, from ``take()`` to ``free()``."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        """Name the lock file at *path*. Open and make nothing."""
        self.path = path
        self._clock = clock
        self._pause = pause
        self._descriptor: int | None = None

    def take(self, seconds: float = 0.0) -> bool:
        """Take the lock, and return True when this object holds it.

        Look again for *seconds* while another program holds it. A program
        that only asks whether a daemon runs holds it for an instant. Look
        again too when the directory goes before the file opens. Give up
        the lock of a file that is no longer at the path, and take the one
        that is there. Raise ``Unreachable`` when nobody can tell who holds
        the lock, and keep the lock that this object has.
        """
        if self._descriptor is not None:
            if self._is_at_path(self._descriptor):
                return True
            self.free()
        end = self._clock() + seconds
        while True:
            try:
                if self._look():
                    return True
                if self._clock() >= end:
                    return False
            except (FileNotFoundError, FileExistsError) as exc:
                if self._clock() >= end:
                    raise unreachable(exc, self.path) from exc
            self._pause(LOOK_SECONDS)

    def held(self) -> bool:
        """Return True while this object holds the lock of the file at the path.

        Take nothing. Return False when nobody can tell, because the next
        ``take()`` raises the error.
        """
        descriptor = self._descriptor
        with contextlib.suppress(Unreachable):
            return descriptor is not None and self._is_at_path(descriptor)
        return False

    def free(self) -> None:
        """Free the lock. Do nothing when this object does not hold it."""
        if self._descriptor is None:
            return
        descriptor, self._descriptor = self._descriptor, None
        free(descriptor)
        os.close(descriptor)

    def taken(self) -> bool:
        """Return True while a program holds the lock. Make no file.

        Raise ``Unreachable`` when nobody can tell.
        """
        try:
            descriptor = open_lock(self.path, create=False)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise unreachable(exc, self.path) from exc
        try:
            if not self._took(descriptor):
                return True
            free(descriptor)
            return False
        finally:
            os.close(descriptor)

    def _look(self) -> bool:
        """Open the lock file, and keep it open only when its lock is free.

        Raise ``FileNotFoundError`` or ``FileExistsError`` when the directory
        goes at the same time. ``mkdir`` gives the second one.
        """
        try:
            self.path.parent.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
            descriptor = open_lock(self.path)
        except (FileNotFoundError, FileExistsError):
            raise
        except OSError as exc:
            raise unreachable(exc, self.path) from exc
        # Another thread can set the descriptor of this object, so that one
        # does not say whether this call keeps its file.
        kept = False
        try:
            # The file can go between the open and the lock.
            kept = self._took(descriptor) and self._is_at_path(descriptor)
            if kept:
                self._descriptor = descriptor
            return kept
        finally:
            if not kept:
                os.close(descriptor)

    def _is_at_path(self, descriptor: int) -> bool:
        """Return True while the open file is the one that the path names.

        Only a missing file says that it is gone. Raise ``Unreachable`` for
        another error, such as a directory that this user cannot enter.
        """
        try:
            return os.path.samestat(os.fstat(descriptor), self.path.stat())
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise unreachable(exc, self.path) from exc

    def _took(self, descriptor: int) -> bool:
        """Take the lock of the open file, unless another program holds it."""
        try:
            return take(descriptor)
        except OSError as exc:
            if exc.errno in NO_LOCKS:
                raise Unreachable("locks", self.path) from exc
            raise unreachable(exc, self.path) from exc

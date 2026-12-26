"""Talk to the ish daemon over a Unix socket.

The directory of the socket file decides who may connect. Another user can
make a directory under the temporary directory first, so each side looks
at it before it uses the socket. The directory must be a real one, belong
to this user, and be closed to all others.

A socket here never blocks. Each wait is a ``poll()`` with a limit, so one
thread can send within its own limit while another one receives.
"""

import contextlib
import math
import os
import select
import socket
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ish.adapters.channel._daemon_lock import DIRECTORY_MODE, DaemonLock
from ish.adapters.channel._errors import unreachable
from ish.application.ports.channel import (
    MAX_LINE_FROM_DAEMON,
    MAX_LINE_TO_DAEMON,
    SEND_SECONDS,
    ChannelClosed,
    DoorwayTaken,
    LineTooLong,
    Unreachable,
)

# Who may connect to the socket: the user alone.
SOCKET_MODE = 0o600

# How long a daemon that starts looks for the lock. A program that only
# asks whether a daemon runs holds it for an instant.
TAKE_SECONDS = 1.0

# How many programs can wait for the daemon to accept them.
BACKLOG = 64

# The most bytes of one read.
READ_BYTES = 64 * 1024


class UnixChannel:
    """Lines over one connected socket."""

    def __init__(
        self,
        connected: socket.socket,
        most: int,
        *,
        send_seconds: float = SEND_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Own the socket *connected*. *most* is the limit of a line of the peer."""
        connected.setblocking(False)
        self._socket = connected
        self._most = most
        self._send_seconds = send_seconds
        self._clock = clock
        self._sending = threading.Lock()
        self._receiving = threading.Lock()
        self._closed = False
        self._buffer = bytearray()
        # How much of the buffer holds no line end.
        self._searched = 0

    def send(self, line: str) -> None:
        """Send *line*. End the channel when the peer does not take it in time."""
        rest = memoryview(line.encode("utf-8") + b"\n")
        with self._sending:
            left = self._send_seconds
            end = self._clock() + left
            while rest:
                if left < 0 or not self._ready(select.POLLOUT, left):
                    # The peer holds a part of a line, so no other line can follow.
                    self._end()
                    raise ChannelClosed
                try:
                    rest = rest[self._socket.send(rest) :]
                except BlockingIOError:
                    # The socket had no room after all. Look again.
                    pass
                except OSError as exc:
                    raise ChannelClosed from exc
                left = end - self._clock()

    def receive(self, seconds: float | None) -> str | None:
        """Return the next line, or None when none is whole after *seconds*."""
        with self._receiving:
            left = math.inf if seconds is None else seconds
            end = self._clock() + left
            while (line := self._next_line()) is None:
                if left < 0 or not self._ready(select.POLLIN, left):
                    return None
                self._buffer += self._read()
                left = end - self._clock()
            return line

    def close(self) -> None:
        """End the channel, and wake each thread that sends or receives."""
        # A line that is still in the buffer does not leave a closed channel.
        self._closed = True
        self._end()
        # Close the socket when no thread uses it. The system gives its number
        # to the next file, and a thread that still waits would watch that file.
        with self._sending, self._receiving:
            self._socket.close()

    def _end(self) -> None:
        """End the talk in both directions, and keep the socket open."""
        with contextlib.suppress(OSError):
            self._socket.shutdown(socket.SHUT_RDWR)

    def _ready(self, event: int, seconds: float) -> bool:
        """Wait until the socket can do *event*. Return False after *seconds*."""
        if self._closed:
            raise ChannelClosed
        return _wait({self._socket: event}, seconds)

    def _read(self) -> bytes:
        """Return what came, or raise ``ChannelClosed`` when no more can come."""
        try:
            data = self._socket.recv(READ_BYTES)
        except BlockingIOError:
            return b""
        except OSError as exc:
            raise ChannelClosed from exc
        if not data:
            raise ChannelClosed
        return data

    def _next_line(self) -> str | None:
        """Take the next whole line from the buffer, or return None.

        A byte that is not UTF-8 becomes U+FFFD, and the reader of the
        message judges the line.
        """
        if self._closed:
            raise ChannelClosed
        found = self._buffer.find(b"\n", self._searched)
        length = len(self._buffer) if found < 0 else found
        if length > self._most:
            raise LineTooLong(self._most)
        if found < 0:
            self._searched = length
            return None
        line = self._buffer[:found].decode("utf-8", "replace")
        del self._buffer[: found + 1]
        self._searched = 0
        return line


class UnixDoorway:
    """The socket file where programs reach the daemon."""

    def __init__(self, listening: socket.socket, path: Path) -> None:
        """Own the socket *listening*, whose file is at *path*."""
        listening.setblocking(False)
        self._socket = listening
        self._path = path
        self._file = _file_at(path)
        # ``close()`` writes to one end, which wakes ``accept()`` at the other.
        self._bell, self._rope = socket.socketpair()
        self._accepting = threading.Lock()
        # The first ``close()`` takes it for good, so each other one does nothing.
        self._closing = threading.Lock()
        self._closed = False

    def accept(self) -> UnixChannel:
        """Wait for the next program, and return its channel."""
        with self._accepting:
            while not self._closed:
                _wait({self._socket: select.POLLIN, self._bell: select.POLLIN})
                try:
                    connected, _ = self._socket.accept()
                except (BlockingIOError, ConnectionAbortedError):
                    # The doorway closes, or the program is gone again.
                    continue
                except OSError as exc:
                    raise unreachable(exc, self._path) from exc
                return UnixChannel(connected, MAX_LINE_TO_DAEMON)
            raise ChannelClosed

    def intact(self) -> bool:
        """Return True while the file at the path is the one of this doorway."""
        found = None if self._closed else _file_at(self._path)
        return found is not None and found == self._file

    def close(self) -> None:
        """Close the doorway, and delete its file. Leave the file of another one."""
        if not self._closing.acquire(blocking=False):
            return
        ours = self.intact()
        self._closed = True
        self._rope.send(b"\n")
        with self._accepting:
            if ours:
                with contextlib.suppress(OSError):
                    self._path.unlink()
            for each in (self._socket, self._bell, self._rope):
                each.close()


def connect(path: Path) -> UnixChannel:
    """Return a channel to the daemon whose socket file is at *path*.

    Raise ``Unreachable`` when nobody listens there, or when the directory
    is not one that this user alone can enter.
    """
    _check(path.parent)
    try:
        connecting = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError as exc:
        raise unreachable(exc, path) from exc
    try:
        # A blocking socket would wait with no limit for a daemon that hangs.
        connecting.setblocking(False)
        connecting.connect(str(path))
    except OSError as exc:
        connecting.close()
        raise unreachable(exc, path) from exc
    return UnixChannel(connecting, MAX_LINE_FROM_DAEMON)


def open_doorway(path: Path, lock: DaemonLock) -> UnixDoorway:
    """Open the doorway at *path* as the holder of *lock*.

    Take the lock first, and keep it: the caller frees it at the end of the
    daemon. A daemon that lost its socket file opens another doorway under
    the lock that it holds. Raise ``DoorwayTaken`` when another daemon holds
    the lock, and ``Unreachable`` when the doorway does not open.
    """
    if not lock.take(TAKE_SECONDS):
        raise DoorwayTaken(lock.path)
    _make_private(path.parent)
    try:
        listening = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError as exc:
        raise unreachable(exc, path) from exc
    try:
        # Only the holder of the lock listens here, so nobody uses this file.
        path.unlink(missing_ok=True)
        listening.bind(str(path))
        path.chmod(SOCKET_MODE)
        listening.listen(BACKLOG)
        return UnixDoorway(listening, path)
    except OSError as exc:
        listening.close()
        raise unreachable(exc, path) from exc


def _make_private(directory: Path) -> None:
    """Make *directory* when it is not there, and close it to all other users.

    Another part of ish can make the runtime directory first, with the mode
    of the user. The owner alone can change that mode, so change it only
    after the check of the owner.
    """
    try:
        with contextlib.suppress(FileExistsError):
            directory.mkdir(mode=DIRECTORY_MODE, parents=True)
        if _open_to_others(_own(directory)):
            directory.chmod(DIRECTORY_MODE)
    except OSError as exc:
        raise unreachable(exc, directory) from exc
    _check(directory)


def _check(directory: Path) -> None:
    """Raise ``Unreachable`` unless this user alone can enter *directory*."""
    if _open_to_others(_own(directory)):
        raise Unreachable("shared", directory)


def _own(directory: Path) -> os.stat_result:
    """Return the status of *directory*, a real directory of this user.

    Follow no link: another user could point it at a directory of this one.
    """
    try:
        status = directory.lstat()
    except OSError as exc:
        raise unreachable(exc, directory) from exc
    if not stat.S_ISDIR(status.st_mode):
        raise Unreachable("directory", directory)
    if status.st_uid != os.getuid():
        raise Unreachable("owner", directory)
    return status


def _open_to_others(status: os.stat_result) -> bool:
    """Return True when the group or another user has a right to the directory."""
    return bool(status.st_mode & (stat.S_IRWXG | stat.S_IRWXO))


def _file_at(path: Path) -> tuple[int, int] | None:
    """Return what names the file at *path*, whatever its name is, or None."""
    try:
        status = path.lstat()
    except OSError:
        return None
    return status.st_dev, status.st_ino


def _wait(events: dict[socket.socket, int], seconds: float = math.inf) -> bool:
    """Wait until a socket is ready for its event. Return False after *seconds*.

    A socket whose peer is gone is ready too, and its next call says so.
    """
    poller = select.poll()
    for each, event in events.items():
        poller.register(each, event)
    return bool(poller.poll(None if seconds == math.inf else max(0.0, seconds) * 1000))

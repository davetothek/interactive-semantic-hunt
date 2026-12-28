"""Talk to the ish daemon over a named pipe of Windows.

``multiprocessing.connection`` moves the lines, one message for each. Use
``send_bytes()`` and ``recv_bytes()`` alone, because the other calls of that
library unpickle what the peer sends. The library takes the family from the
address, so on Linux and macOS the same code runs over a Unix socket.

A pipe has no file, and its rights let another account open it for a read. So
the daemon makes a key of its own at each start, and each side proves that it
has the key before a line passes. The record of the daemon holds the name and
the key. A name is random too, so no other program can take it first.

The library waits with no limit in three places: for the proof of a peer, for
a peer that does not read, and for a program that connects. The first two get
a thread that this module can leave. ``close()`` connects to its own pipe to
end the third one.

Never close a connection while a thread uses it. Windows can give its handle to
the next file, and the thread would then work on that file. The last thread that
uses a connection closes it.
"""

import contextlib
import os
import queue
import threading
import time
from multiprocessing import AuthenticationError
from multiprocessing.connection import (
    Client,
    Connection,
    Listener,
    Pipe,
    answer_challenge,
    deliver_challenge,
    wait,
)
from pathlib import Path

from ish.adapters.channel._daemon_lock import TAKE_SECONDS, DaemonLock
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

# The start of the name of each pipe. Windows gives pipes a place of their own.
NAME = "\\\\.\\pipe\\ish-"

# How many random bytes a key has.
KEY_BYTES = 32

# How long a peer has to prove that it has the key.
PROOF_SECONDS = 5.0

# How many programs can prove it at a time. The doorway drops each one past these.
MAX_PROOFS = 64

# The rest after an error of the system. The next try can fail at once.
REST_SECONDS = 1.0

# How many names a doorway tries.
NAMES = 3


class PipeChannel:
    """Lines over one connection, one message for each."""

    def __init__(
        self, connection: Connection, most: int, *, send_seconds: float = SEND_SECONDS
    ) -> None:
        """Own *connection*. *most* is the limit of a line of the peer."""
        self._connection = connection
        self._most = most
        self._send_seconds = send_seconds
        # The close of the rope wakes ``receive()``, which also waits for the bell.
        self._bell, self._rope = Pipe(duplex=False)
        self._sending = threading.Lock()
        self._receiving = threading.Lock()
        # Guards the two below.
        self._state = threading.Condition()
        self._writing = False
        self._closed = False

    def send(self, line: str) -> None:
        """Send *line*. End the channel when the peer does not take it in time.

        A thread writes, because the write has no limit of its own. It then stays,
        with the connection, until the peer reads or goes, or this process ends.
        """
        failed: list[OSError] = []

        def write() -> None:
            try:
                self._connection.send_bytes(line.encode("utf-8"))
            except OSError as exc:
                failed.append(exc)
            with self._state:
                self._writing = False
                self._state.notify_all()
                closed = self._closed
            if closed:
                self._drop()

        with self._sending, self._state:
            if self._closed:
                raise ChannelClosed
            threading.Thread(target=write, name="ish-write", daemon=True).start()
            self._writing = True
            self._state.wait_for(
                lambda: self._closed or not self._writing, self._send_seconds
            )
            if self._writing:
                # The peer has a part of a line, so no other line can follow.
                self._end()
            if self._closed or failed:
                raise ChannelClosed

    def receive(self, seconds: float | None) -> str | None:
        """Return the next line, or None when none is whole after *seconds*.

        Windows gives a message as a whole, so the read after the wait does not
        wait. A byte that is not UTF-8 becomes U+FFFD, and the reader of the
        message judges the line.
        """
        with self._receiving:
            self._check()
            if not self._connection.readable:
                raise LineTooLong(self._most)
            try:
                ready = wait([self._connection, self._bell], seconds)
                self._check()
                if not ready:
                    return None
                return self._connection.recv_bytes(self._most).decode(
                    "utf-8", "replace"
                )
            except (EOFError, OSError) as exc:
                # The library reads no more after a message past the limit.
                if not self._connection.readable:
                    raise LineTooLong(self._most) from exc
                raise ChannelClosed from exc

    def close(self) -> None:
        """End the channel, and wake each thread that sends or receives."""
        with self._state:
            self._end()
        self._drop()

    def _check(self) -> None:
        if self._closed:
            raise ChannelClosed

    def _end(self) -> None:
        """End each wait. Hold the state for this."""
        self._closed = True
        self._state.notify_all()
        self._rope.close()

    def _drop(self) -> None:
        """Close the connection of a channel that ended, unless a write uses it."""
        with self._receiving, self._state:
            if not self._writing:
                self._connection.close()
                self._bell.close()


class PipeDoorway:
    """The pipe where programs reach the daemon, for each one with the key."""

    def __init__(self, listener: Listener, key: str, lock: DaemonLock) -> None:
        """Own *listener*, which knows no key. The daemon holds *lock*."""
        self.address = str(listener.address)
        self.key = key
        self._listener = listener
        self._lock = lock
        # Each program that has the key, each error, and None at the end.
        self._found: queue.SimpleQueue[PipeChannel | Exception | None] = (
            queue.SimpleQueue()
        )
        self._proofs = threading.Semaphore(MAX_PROOFS)
        # Guards the order of the queue: nothing comes after the None.
        self._giving = threading.Lock()
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._listen, name="ish-pipe")
        self._thread.daemon = True
        self._thread.start()

    def accept(self) -> PipeChannel:
        """Wait for the next program that has the key, and return its channel."""
        found = self._found.get()
        if found is None:
            # Each later call ends too.
            self._found.put(None)
            raise ChannelClosed
        if isinstance(found, OSError):
            raise unreachable(found, Path(self.address)) from found
        if isinstance(found, Exception):
            raise found
        return found

    def intact(self) -> bool:
        """Return True while this daemon holds the lock.

        Nobody can delete or replace a pipe that is open, so the pipe itself needs
        no look. The next daemon has a pipe of its own, and the lock says whose
        record counts.
        """
        return not self._closed.is_set() and self._lock.held()

    def close(self) -> None:
        """Close the doorway. The pipe goes with its last connection."""
        with self._giving:
            if self._closed.is_set():
                return
            self._closed.set()
            self._found.put(None)
        # The library cannot end an accept, so be the program that it waits for.
        with contextlib.suppress(OSError):
            Client(self.address).close()
        self._thread.join(PROOF_SECONDS)

    def _listen(self) -> None:
        """Take each program, until ``close()``. No program holds up the next one."""
        while not self._closed.is_set():
            try:
                self._take(self._listener.accept())
            except (OSError, RuntimeError) as exc:
                # Too many open files, or no thread for one more program.
                self._give(exc)
                self._closed.wait(REST_SECONDS)
        self._listener.close()

    def _take(self, connection: Connection) -> None:
        """Let the program behind *connection* prove its key on a thread."""
        if self._closed.is_set() or not self._proofs.acquire(blocking=False):
            connection.close()
            return
        proof = threading.Thread(
            target=self._let_in, args=[connection], name="ish-proof", daemon=True
        )
        try:
            proof.start()
        except RuntimeError:
            self._proofs.release()
            connection.close()
            raise

    def _let_in(self, connection: Connection) -> None:
        channel = _proven(connection, self.key, MAX_LINE_TO_DAEMON, asks_first=True)
        self._proofs.release()
        if channel is not None and not self._give(channel):
            channel.close()

    def _give(self, found: PipeChannel | Exception) -> bool:
        """Give *found* to ``accept()``. Return False when the doorway is closed."""
        with self._giving:
            if self._closed.is_set():
                return False
            self._found.put(found)
            return True


class _InTime:
    """A connection for the proof alone, whose reads end after *seconds* together."""

    def __init__(self, connection: Connection, seconds: float) -> None:
        self.send_bytes = connection.send_bytes
        self._connection = connection
        self._end = time.monotonic() + seconds

    def recv_bytes(self, most: int) -> bytes:
        if not self._connection.poll(max(0.0, self._end - time.monotonic())):
            raise TimeoutError
        return self._connection.recv_bytes(most)


def _proven(
    connection: Connection, key: str, most: int, *, asks_first: bool
) -> PipeChannel | None:
    """Return the channel once each side showed the other one that it has *key*.

    Neither side sends the key. The daemon asks first. Close the connection and
    return None for a peer that has another key, that says something else, or that
    says nothing for ``PROOF_SECONDS``.
    """
    steps = [deliver_challenge, answer_challenge]
    in_time = _InTime(connection, PROOF_SECONDS)
    try:
        for step in steps if asks_first else reversed(steps):
            step(in_time, key.encode())  # ty: ignore[invalid-argument-type]
        return PipeChannel(connection, most)
    except (AuthenticationError, EOFError, OSError):
        connection.close()
        return None


def pipe_name() -> str:
    """Return a name that no other program can guess."""
    return NAME + os.urandom(16).hex()


def connect(address: str, key: str) -> PipeChannel:
    """Return a channel to the daemon whose pipe has the name *address*.

    Raise ``Unreachable`` when nobody listens there. A peer that does not prove
    *key* is no daemon that the record names, so nobody listens then either.
    """
    path = Path(address)
    try:
        connection = Client(address)
    except OSError as exc:
        raise unreachable(exc, path) from exc
    channel = _proven(connection, key, MAX_LINE_FROM_DAEMON, asks_first=False)
    if channel is None:
        raise Unreachable("absent", path)
    return channel


def open_doorway(lock: DaemonLock) -> PipeDoorway:
    """Open a doorway with a new name and a new key, as the holder of *lock*.

    Take the lock first, and keep it: the caller frees it at the end of the
    daemon. Raise ``DoorwayTaken`` when another daemon holds the lock. Raise
    ``Unreachable`` when the doorway does not open under any of ``NAMES`` names.
    """
    if not lock.take(TAKE_SECONDS):
        raise DoorwayTaken(lock.path)
    return PipeDoorway(_listener(), os.urandom(KEY_BYTES).hex(), lock)


def _listener() -> Listener:
    """Make a pipe. Try another name after an error, because this one can be taken.

    Windows gives one error for a name in use and for a right that is missing.
    """
    for _again in range(NAMES - 1):
        with contextlib.suppress(OSError):
            return Listener(pipe_name())
    name = pipe_name()
    try:
        return Listener(name)
    except OSError as exc:
        raise unreachable(exc, Path(name)) from exc

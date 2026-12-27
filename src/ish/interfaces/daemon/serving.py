"""Serve the programs that talk to the daemon, within its limits.

A connection has one thread, and one more once it watches a tree. A program that
does not read or that dies holds these alone. So no program holds a refresh,
another program, or the end of the daemon.
"""

import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable
from functools import partial

from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports import daemon as messages
from ish.application.ports.channel import (
    Channel,
    ChannelClosed,
    DaemonRecord,
    Doorway,
    DoorwayTaken,
    LineTooLong,
    Unreachable,
)
from ish.application.ports.daemon import StopReason
from ish.application.problems import problem_of, text_of
from ish.interfaces.daemon._threads import on_a_thread
from ish.interfaces.daemon.tools import (
    Control,
    ControlTools,
    Message,
    notification,
    told,
)
from ish.interfaces.protocol import INTERNAL_ERROR, INVALID_REQUEST, error_reply

log = logging.getLogger(__name__)

MAX_CONNECTIONS = 64
"""The most programs that the daemon serves at once."""

HANDSHAKE_SECONDS = 5.0
"""How long a program has to send ``initialize``."""

GOODBYE_SECONDS = 2.0
"""How long the end of the daemon waits for the programs to take the last message."""

LOOK_SECONDS = 30.0
"""The time between two looks at the file of the doorway."""

REST_SECONDS = 1.0
"""The rest after a program that the doorway did not let in, such as with too many
open files. The next try can fail at once."""


class Connection:
    """One program that talks to the daemon. Give *ended* a call at its end."""

    def __init__(
        self, channel: Channel, control: Control, ended: Callable[["Connection"], None]
    ) -> None:
        self._channel = channel
        self._tools = ControlTools(control, self.send)
        self._server = self._tools.server()
        self._ended = ended
        self._left = False

    def send(self, message: Message) -> None:
        """Send *message*. Raise ``ChannelClosed`` when the program does not take it."""
        if self._left:
            raise ChannelClosed
        self._channel.send(json.dumps(message))

    def run(self) -> None:
        """Answer the program until it leaves or breaks a limit."""
        try:
            with contextlib.suppress(ChannelClosed):
                self._serve()
        finally:
            self.close()
            self._ended(self)

    def leave(self, reason: StopReason) -> None:
        """Say that the daemon ends, and close. Another thread can be in a call."""
        # No message comes after the one that says the end.
        self._left = True
        last = notification(messages.STOPPING, reason=reason.value)
        with contextlib.suppress(ChannelClosed):
            self._channel.send(json.dumps(last))
        self.close()

    def close(self) -> None:
        """Close the channel. Any thread can call it, and more than once."""
        self._tools.close()
        self._channel.close()

    def _serve(self) -> None:
        try:
            line = self._channel.receive(HANDSHAKE_SECONDS)
            if line is None:
                return
            reply = self._handle(line)
            if "serverInfo" not in (reply or {}).get("result", {}):
                refusal = "The first message must be initialize."
                self.send(error_reply(None, INVALID_REQUEST, refusal))
                return
            while True:
                try:
                    if reply is not None:
                        self.send(reply)
                finally:
                    # A program can ask the daemon to end and leave at once.
                    self._tools.replied()
                # A wait with no limit always gives a line.
                reply = self._handle(self._channel.receive(None) or "")
        except LineTooLong as exc:
            refusal = f"A message holds at most {exc.most} bytes."
            self.send(error_reply(None, INVALID_REQUEST, refusal))

    def _handle(self, line: str) -> Message | None:
        """Return the reply to *line*, also when it is a text that breaks the reader."""
        try:
            return self._server.handle_line(line)
        except Exception as exc:  # noqa: BLE001 - such as brackets without an end
            text = told("Cannot read a message", exc)
            return error_reply(None, INTERNAL_ERROR, text)


class Serving:
    """Every connection of the daemon, from ``admit()`` to ``close()``."""

    def __init__(
        self,
        keeping: Keeping,
        board: Board,
        record: DaemonRecord,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._control = Control(keeping, board, record, self._stop)
        self._end = keeping.end
        self._clock = clock
        self._lock = threading.Lock()
        self._open: set[Connection] = set()
        self._reason: StopReason | None = None
        self._leaving = False
        # Whether the last program found no room. The log says so once.
        self._full = False
        self._goodbyes: list[threading.Thread] = []
        self._until = 0.0

    def admit(self, channel: Channel) -> None:
        """Serve the program behind *channel* on a thread, or say why not."""
        connection = Connection(channel, self._control, self._drop)
        with self._lock:
            leaving, full = self._leaving, len(self._open) >= MAX_CONNECTIONS
            said, self._full = self._full, full
            if not leaving and not full:
                self._open.add(connection)
        if leaving:
            connection.leave(self._reason or StopReason.ASKED)
        elif full:
            if not said:
                most = MAX_CONNECTIONS
                log.warning("The daemon serves %d programs, and no more.", most)
            with contextlib.suppress(ChannelClosed):
                connection.send(error_reply(None, messages.FULL, "full"))
            connection.close()
        else:
            try:
                on_a_thread("ish-connection", connection.run)
            except RuntimeError:
                # The system gives no more threads.
                self._drop(connection)
                connection.close()
                raise

    def leave(self) -> None:
        """Say to each program that the daemon ends. Wait for none of them."""
        with self._lock:
            self._leaving = True
            connections = list(self._open)
        self._until = self._clock() + GOODBYE_SECONDS
        reason = self._reason or StopReason.ASKED
        self._goodbyes = [
            on_a_thread("ish-goodbye", partial(connection.leave, reason))
            for connection in connections
        ]

    def close(self) -> None:
        """Close each connection, once its program had the time for the last message."""
        for thread in self._goodbyes:
            thread.join(max(0.0, self._until - self._clock()))
        with self._lock:
            connections = list(self._open)
        for connection in connections:
            connection.close()

    def _stop(self, reason: StopReason) -> None:
        """End the daemon because a program asks. The first reason counts."""
        with self._lock:
            self._reason = self._reason or reason
        self._end()

    def _drop(self, connection: Connection) -> None:
        with self._lock:
            self._open.discard(connection)


class Entrance:
    """The doorway of the daemon, which stays open until ``close()``.

    *enter* opens a doorway and says to the other programs where it is. *admit*
    gets each program. *forget* takes back what *enter* said. A daemon whose
    doorway does not open works on, and tries again.
    """

    def __init__(
        self,
        enter: Callable[[], Doorway],
        admit: Callable[[Channel], None],
        forget: Callable[[], None],
    ) -> None:
        self._enter = enter
        self._admit = admit
        self._forget = forget
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._doorway: Doorway | None = None
        self._fails = False

    def open(self) -> None:
        """Open the doorway, and look after it on a thread."""
        self.look()
        on_a_thread("ish-entrance", self._look_after)

    def look(self) -> None:
        """Open the doorway again when its file is gone or is not its own.

        This looks at no ``daemon.json``. Only a new doorway writes that file again.
        """
        with self._lock:
            if self._closed.is_set():
                return
            if self._doorway is not None:
                if self._doorway.intact():
                    return
                self._doorway.close()
                self._doorway = None
            try:
                doorway = self._doorway = self._enter()
            except (Unreachable, DoorwayTaken) as exc:
                self._say(exc)
                return
            self._fails = False
        on_a_thread("ish-doorway", lambda: self._let_in(doorway))

    def close(self) -> None:
        """Close the doorway for good. Each program that came in stays."""
        self._closed.set()
        with self._lock:
            if self._doorway is not None:
                self._doorway.close()
        self._forget()

    def _look_after(self) -> None:
        while not self._closed.wait(LOOK_SECONDS):
            self.look()

    def _say(self, exc: Unreachable | DoorwayTaken) -> None:
        """Log once why the doorway does not open, until it opens again."""
        kind = exc.kind if isinstance(exc, Unreachable) else "taken"
        if not self._fails:
            log.warning(
                "No program can call this ish daemon (%s: %s). It keeps the trees "
                "current all the same.",
                kind,
                exc.path,
            )
        self._fails = True

    def _let_in(self, doorway: Doorway) -> None:
        """Admit each program, until *doorway* closes."""
        said = False
        while True:
            try:
                self._admit(doorway.accept())
                said = False
            except ChannelClosed:
                return
            except (Unreachable, RuntimeError) as exc:
                # Too many open files, or no thread for one more program.
                if not said:
                    cause = exc.__cause__ if isinstance(exc.__cause__, OSError) else exc
                    why = text_of(problem_of(cause))
                    log.warning("Cannot let a program in: %s", why)
                said = True
                self._closed.wait(REST_SECONDS)

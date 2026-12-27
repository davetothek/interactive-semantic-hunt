"""Channel protocol definition: one line of text between two programs.

A program and the ish daemon of the same user talk over a channel, one
JSON message a line. The daemon opens a doorway, and each program that
comes through it gives one channel. Each system has its own adapter. A
program finds the doorway through the record that the daemon keeps.

An error holds a kind and its fields, and no sentence. The caller knows
what the person asked for, so the caller writes the text.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

MAX_LINE_TO_DAEMON = 64 * 1024
"""The most bytes of a line that the daemon reads, without its line end."""

MAX_LINE_FROM_DAEMON = 1024 * 1024
"""The most bytes of a line that a program reads, without its line end."""

SEND_SECONDS = 5.0
"""How long one line may wait for a peer that does not read."""

Obstacle = Literal[
    "absent",
    "denied",
    "owner",
    "shared",
    "directory",
    "long",
    "locks",
    "failed",
]
"""Why a program cannot reach or open a doorway.

- ``absent``: nobody listens there.
- ``denied``: the system does not let this program do it.
- ``owner``: the directory belongs to another user.
- ``shared``: other users can enter the directory.
- ``directory``: the place of the directory holds a link or a file.
- ``long``: the system takes no address of that length.
- ``locks``: the disk has no file locks.
- ``failed``: another error of the system, which is the cause of this one.
"""


StartedBy = Literal["service", "person", "host"]
"""Who started a daemon: the service manager, a person, or another program."""


@dataclass(frozen=True, slots=True)
class DaemonRecord:
    """The daemon that runs, as a program finds it.

    *address* is where its doorway is. *prefix* is the install of Python
    that it runs from, and *index* the directory of the indexes that it
    writes. *started* is wall-clock time.

    *key* opens the doorway, and it is the one secret here. The daemon makes it at
    each start, and only the file of the record holds it. No repr shows it. Give it
    to no log, status, error, or command line. It is empty where the directory of
    the doorway keeps other users out.

    A daemon whose doorway does not open gives the reason in *obstacle* and
    *obstacle_path*, which are the kind and the path of its ``Unreachable``.
    """

    address: str
    pid: int
    version: str
    prefix: str
    index: Path
    started: float
    started_by: StartedBy
    obstacle: Obstacle | None = None
    obstacle_path: str = ""
    key: str = field(default="", repr=False)


class ChannelClosed(Exception):
    """Report a channel or a doorway that is at its end, from either side."""


class LineTooLong(Exception):
    """Report a line of the peer that is longer than *most* bytes."""

    def __init__(self, most: int) -> None:
        super().__init__(most)
        self.most = most


class DoorwayTaken(Exception):
    """Report that another daemon holds the lock at *path*."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.path = path


class Unreachable(Exception):
    """Report a doorway that does not open, or that a program cannot reach.

    *path* is the file or the directory that *kind* is about.
    """

    def __init__(self, kind: Obstacle, path: Path) -> None:
        super().__init__(kind, path)
        self.kind: Obstacle = kind
        self.path = path


@runtime_checkable
class Channel(Protocol):
    """Contract for the lines between two programs.

    One thread can send while another one receives. A close from any
    thread ends both.
    """

    def send(self, line: str) -> None:
        """Send *line*, which holds no line end.

        Raise ``ChannelClosed`` when the peer is gone. Do so too when the
        peer does not take the line in ``SEND_SECONDS``, and end the channel.
        """
        ...

    def receive(self, seconds: float | None) -> str | None:
        """Return the next line, or None when none is whole after *seconds*.

        Wait with no limit for None. Raise ``ChannelClosed`` at the end of
        the channel. Raise ``LineTooLong`` for a line past the limit, and
        for each call after that. The channel still sends then, so the
        caller can say why it closes.
        """
        ...

    def close(self) -> None:
        """End the channel, and drop each line that no call returned.

        A second call does nothing. Never call this from a signal handler:
        it waits for the thread that sends or receives, and that thread can
        be the one that the handler stopped. Let the handler raise an error,
        and close the channel after the error left the call.
        """
        ...


@runtime_checkable
class Doorway(Protocol):
    """Contract for the place where programs reach the daemon.

    *address* and *key* are what a program needs to connect, as ``DaemonRecord``
    holds them.
    """

    address: str
    key: str

    def accept(self) -> Channel:
        """Wait for the next program, and return its channel.

        Raise ``ChannelClosed`` when the doorway closes. Raise
        ``Unreachable`` for another error of the system, such as too many
        open files. The doorway stays open then, and the program still
        waits. The next call can fail at once, so rest before it.
        """
        ...

    def intact(self) -> bool:
        """Return True while a program that looks for the doorway finds this one.

        Return False too when nobody can tell. The daemon then opens the
        doorway again, and that call raises the error.
        """
        ...

    def close(self) -> None:
        """Close the doorway, and wake a thread that waits in ``accept()``.

        Each channel that it gave stays open. A second call does nothing.
        Never call this from a signal handler, for the reason that
        ``Channel.close()`` gives.
        """
        ...

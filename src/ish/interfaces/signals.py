"""Leave on SIGTERM the way an interrupt leaves, so each ``finally`` runs.

Python ends a process at once on SIGTERM, and no ``finally`` runs. A
process that ran a child, such as ``claude`` for an answer, then leaves
the child running, and the child spends the quota of the person. Under
``terminated_as_interrupt()``, SIGTERM raises ``KeyboardInterrupt`` in
the main thread. Each ``finally`` on the way out runs: the code that
started a child stops it, and the status file of ``ish-serve`` goes.
``ish-serve``, ``ish-mcp``, ``ish remote mcp``, and the windows of the
terminal run under it.

A server on stdio also ends when the process that started it goes away,
through ``parent_watched()``. An editor starts it as the leader of a
process group of its own, so a signal to the group of the editor does
not reach it, and a server busy with an answer reads no end of its input
until the answer ends.
"""

import os
import signal
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

# How often the watch of ``parent_watched()`` asks for the parent, in
# seconds. A process that outlives its editor by this long costs little.
PARENT_SECONDS = 1.0


def exit_on_signal(signum: int, _frame: object) -> None:
    """Leave on SIGTERM the way an interrupt leaves.

    Ignore each SIGTERM after this one, so a second signal cannot stop
    the ``finally`` that the first one started.
    """
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt(f"signal {signum}")


@contextmanager
def terminated_as_interrupt(
    handler: Callable[[int, object], None] = exit_on_signal,
) -> Iterator[None]:
    """Raise ``KeyboardInterrupt`` on SIGTERM while the block runs.

    A block that must end in an order of its own gives another *handler*.
    The window of the terminal does, because it runs an event loop.

    A signal handler is a main-thread thing. A test that runs the block
    on another thread runs it without the handler. Put back the handler
    that was there before at the end.
    """
    previous = None
    if threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def _terminate() -> None:
    """Send SIGTERM to this process."""
    os.kill(os.getpid(), signal.SIGTERM)


@contextmanager
def parent_watched(
    interval: float = PARENT_SECONDS,
    *,
    parent: Callable[[], int] = os.getppid,
    end: Callable[[], None] = _terminate,
) -> Iterator[threading.Thread | None]:
    """End this process with SIGTERM when the process that started it goes.

    While the block runs, ask for the parent every *interval* seconds on
    a daemon thread, and call *end* once when the parent is another.
    Give the thread to the block. On POSIX an orphan gets a new parent.
    Windows gives none, so there no watch starts, and the block gets None.
    """
    if sys.platform == "win32":
        yield None
        return
    first = parent()
    done = threading.Event()

    def watch() -> None:
        while not done.wait(interval):
            if parent() != first:
                end()
                return

    thread = threading.Thread(target=watch, name="ish-parent", daemon=True)
    thread.start()
    try:
        yield thread
    finally:
        done.set()

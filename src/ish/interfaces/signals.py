"""Leave on SIGTERM the way an interrupt leaves, so each ``finally`` runs.

Python ends a process at once on SIGTERM, and no ``finally`` runs. A
process that ran a child, such as ``claude`` for an answer, then leaves
the child running, and the child spends the quota of the person. Under
``terminated_as_interrupt()``, SIGTERM raises ``KeyboardInterrupt`` in
the main thread. Each ``finally`` on the way out runs, so the code that
started a child stops it. ``ish daemon``, its indexer, ``ish-mcp``,
``ish remote mcp``, and the windows of the terminal run under it.

A model that a person can stop runs in a session of its own, so the SIGHUP of
a closed terminal reaches ish and not the model. The windows of the terminal
and ``ish gui`` start such a model, so they run under ``hangup_terminates()``.
``ish ask`` and the line chat start each model in the session of the terminal,
whose SIGHUP ends both.

``ish update`` runs under ``not_terminated()``, because an install that stops in the
middle is broken.
"""

import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager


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


@contextmanager
def hangup_terminates() -> Iterator[None]:
    """Take the end of the terminal as SIGTERM while the block runs.

    So the block needs one order to end in, that of its SIGTERM. Take the first
    SIGHUP alone. A shell and the system can each send one, and a second SIGTERM
    would stop the end that the first one started. Under ``nohup``, SIGHUP is
    ignored already, and it stays so. Windows has no SIGHUP.
    """
    hangup = getattr(signal, "SIGHUP", None)
    if (
        hangup is None
        or threading.current_thread() is not threading.main_thread()
        or signal.getsignal(hangup) is signal.SIG_IGN
    ):
        yield
        return

    def end(_signum: int, _frame: object) -> None:
        signal.signal(hangup, lambda *_given: None)
        signal.raise_signal(signal.SIGTERM)

    previous = signal.signal(hangup, end)
    try:
        yield
    finally:
        signal.signal(hangup, previous)


@contextmanager
def not_terminated() -> Iterator[None]:
    """Let the block reach its end after SIGTERM, and after its terminal closes.

    Ctrl+c still stops the block. A program that the block starts gets each signal
    as before, so a closed terminal ends it. Ignore none here, because a child takes
    that over. It then dies later, at its first write to the closed terminal. Under
    ``nohup``, SIGHUP is ignored already, and it stays so.
    """
    previous = {}
    if threading.current_thread() is threading.main_thread():
        # Windows has no SIGHUP.
        for name in ("SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum and signal.getsignal(signum) is not signal.SIG_IGN:
                previous[signum] = signal.signal(signum, lambda *_given: None)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

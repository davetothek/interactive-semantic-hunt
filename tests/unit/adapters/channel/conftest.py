"""Fixtures for the tests of the channel to the daemon."""

import itertools
import os
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ish.adapters.channel import pipe
from ish.adapters.channel._daemon_lock import DaemonLock

SOON = 30
"""How long a test waits for a thread that must end."""


@pytest.fixture()
def short_dir() -> Iterator[Path]:
    """Give a directory with a short path, because a socket takes no long one."""
    place = "/tmp" if os.name == "posix" else None
    with tempfile.TemporaryDirectory(prefix="ish-", dir=place) as name:
        yield Path(name)


@pytest.fixture()
def lock(short_dir) -> Iterator[DaemonLock]:
    held = DaemonLock(short_dir / "daemon.lock")
    yield held
    held.free()


@pytest.fixture()
def pipe_names(short_dir, monkeypatch) -> None:
    """Give each pipe a name that this system takes.

    The library takes the family from the name. Windows keeps the real one, and
    another system gets the path of a socket.
    """
    if os.name == "posix":
        numbers = itertools.count()
        monkeypatch.setattr(
            pipe, "pipe_name", lambda: str(short_dir / f"{next(numbers)}.pipe")
        )


def in_a_thread(call: Callable[[], object]) -> Callable[[], object]:
    """Run *call* on a thread. Return a function that waits for its answer.

    An error of the call is its answer.
    """
    answers: list[object] = []

    def run() -> None:
        try:
            answers.append(call())
        except Exception as exc:
            answers.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def answer() -> object:
        thread.join(SOON)
        assert not thread.is_alive()
        return answers[0]

    return answer

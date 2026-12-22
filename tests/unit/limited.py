"""Run a call that may never end, with a limit of its own."""

import os
import threading
from collections.abc import Callable
from pathlib import Path

LIMIT = 10


def limited[T](pipe: Path, call: Callable[[], T]) -> T:
    """Return what *call* returns, or raise what it raises, within ``LIMIT`` seconds.

    *pipe* is the named pipe that the call can wait for. When the limit
    is over, open the pipe for a write and close it, so the read on the
    thread ends, and fail.
    """
    results: list[T] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(call())
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(LIMIT)
    if thread.is_alive():
        os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
        thread.join(LIMIT)
        raise AssertionError(f"The call waited for {pipe.name}")
    if errors:
        raise errors[0]
    return results[0]

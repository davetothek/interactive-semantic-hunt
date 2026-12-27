"""Run each thread of the daemon so that no error of it shows its text.

Python prints the text of an error that ends a thread, and such a text can hold a
secret. The log gets the type of the error and its place alone.
"""

import logging
import threading
from collections.abc import Callable

from ish.application.problems import problem_of, text_of

log = logging.getLogger(__name__)


def on_a_thread(name: str, work: Callable[[], None]) -> threading.Thread:
    """Start *work* on a thread that does not hold the process open."""

    def run() -> None:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - the log gets no text of it
            log.error("The thread %s failed: %s", name, text_of(problem_of(exc)))

    thread = threading.Thread(target=run, name=name, daemon=True)
    thread.start()
    return thread

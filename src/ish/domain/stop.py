"""Stop, the handle by which a person ends work that costs time and money.

A model works for up to a minute, and says nothing while it thinks. So an
error raised between two blocks of an answer stops it too late. The handle
travels with each call instead. A backend registers how it ends its own
request, and ``stop()`` runs that from the thread of the person.

The handle knows no process and no socket. It imports no layer.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class Stopped(Exception):
    """A person stopped the work, so it has no result.

    This is no failure of a model. A caller that goes on without a model
    after one fails must not go on after this.
    """

    def __init__(self) -> None:
        super().__init__("A person stopped the work.")


class Stop:
    """End the work of one turn, from any thread, once.

    The work either stops or finishes. ``stop()`` and ``finish()`` decide
    under one lock, so a turn that a person stopped is never kept, and a
    kept turn is never called stopped.
    """

    def __init__(self) -> None:
        # A backend ends its request under the lock, on the thread of
        # ``stop()``. An end that reads the handle must not wait for itself.
        self._lock = threading.RLock()
        self._ends: list[Callable[[], None]] = []
        self._stopped = False
        self._finished = False

    @property
    def stopped(self) -> bool:
        """Return True after a stop."""
        return self._stopped

    def stop(self) -> bool:
        """End each request that runs, and let no other start.

        Return False when the work is stopped or finished already.
        """
        with self._lock:
            if self._stopped or self._finished:
                return False
            self._stopped = True
            for end in self._ends:
                end()
            return True

    def check(self) -> None:
        """Raise ``Stopped`` after a stop."""
        if self._stopped:
            raise Stopped

    def finish(self) -> None:
        """Say that the result counts, so no later stop ends it.

        Raise ``Stopped`` when a stop came first.
        """
        with self._lock:
            self.check()
            self._finished = True

    @contextmanager
    def ends(self, end: Callable[[], None]) -> Iterator[None]:
        """Run a request that *end* ends from another thread.

        Raise ``Stopped`` with no request after a stop. A stop during the
        request calls *end*, and the block then raises ``Stopped``, whatever
        error the ended request gave. *end* must not raise and must not wait.
        ``stop()`` never calls it after the block.
        """
        with self._lock:
            self.check()
            self._ends.append(end)
        try:
            yield
        except Exception as exc:
            if self._stopped and not isinstance(exc, Stopped):
                raise Stopped from exc
            raise
        finally:
            with self._lock:
                self._ends.remove(end)
        self.check()

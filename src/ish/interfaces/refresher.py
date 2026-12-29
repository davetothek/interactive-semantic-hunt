"""Refresh the stored index of a session on a thread, behind a field.

A person types into the picker, a chat, and the window of ``ish gui``
from the first frame. A walk of a large tree takes most of a second, and
an index run after an upgrade can take minutes, so none of them waits
for it. The picker, the chat of the terminal, the line chat, and the
window start the refresh here. A question that comes first reads what
the index holds, and its reply says that a refresh still runs. After a
refresh that failed, a question still reads what is stored, and its
reply says why the refresh failed.

The ish daemon refreshes a stored index, and the thread follows it. While a
program beside the daemon writes the index, the thread looks again until that
program ends and the daemon refreshed. No question waits for this, and until the
thread ends a reply says that the refresh is not complete. A Refresh of the
window that finds the index in use waits here too, so the window stays in use and
can end the wait.

``stop()`` ends the following at once, and the daemon goes on. An index in
memory is the work of this process, which ends at its next step. The window waits
for that end before it closes the session of a tree it leaves. A program that
ends, such as the picker or a chat, stops the refresh and closes its session at
once. A step under way then fails on the closed store, and no callback reports it.
"""

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import partial
from typing import Any

from ish import bootstrap
from ish.application.ports.vector_store import StoreBusy
from ish.application.progress import WAIT, Progress, ProgressCallback
from ish.interfaces.python.api import Ish
from ish.interfaces.python.session import Reach
from ish.interfaces.threads import cap_blas_threads

LOOK_SECONDS = 1.0
"""How long the thread rests before it looks again at an index that is held."""


def _nothing() -> None:
    """Do nothing. A caller with no step before the refresh gives this."""


class _Stopped(Exception):
    """End a refresh that ``stop()`` asked to end, at its next step."""


def load_readers() -> threading.Thread:
    """Load what a later read or answer needs, for a front end with no refresh.

    An update of ish can move a module while the program stays open. Return
    the daemon thread at once, so the window shows first.
    """
    thread = threading.Thread(
        target=bootstrap.load_readers, name="ish-readers", daemon=True
    )
    thread.start()
    return thread


class Refresher:
    """Refresh the stored index of one session on a daemon thread."""

    def __init__(self, session: Ish, *, build: bool = False) -> None:
        """Refresh the index of *session*, and build one only with *build*."""
        self.session = session
        self._build = build
        self._stop = threading.Event()

    def stop(self) -> None:
        """End the refresh, and call no callback after it.

        Call it before the session closes. The following of the daemon ends at
        once, and the refresh of the daemon goes on. The refresh of an index in
        memory ends at its next step, within one request to the embedder.
        """
        self._stop.set()
        self.session.hang_up()

    @property
    def stopped(self) -> bool:
        """Return True once ``stop()`` asked the refresh to end."""
        return self._stop.is_set()

    def work(
        self,
        *,
        on_step: ProgressCallback,
        on_ready: Callable[[Reach], None],
        on_error: Callable[[Exception], None],
        on_model_error: Callable[[Exception], None] = lambda _error: None,
        before: Callable[[], None] = _nothing,
    ) -> Callable[[], None]:
        """Mark the refresh as under way now, and return the work that runs it.

        From now on a question reads what is there, and fills no index in
        memory. Run the work on a thread that no question waits on.
        The work caps the threads of numpy, runs *before*, and refreshes
        with each step to *on_step*. After *before* it loads what a later read
        or answer needs, because an update of ish can move a module while the
        program stays open. Once the refresh ends, it gives the reach of the tree
        to *on_ready*, and loads the embedding model of a tree with an
        index, so the first question does not wait for it. It gives a
        failure of the refresh to *on_error*, and a failure of the model
        to *on_model_error*. Each callback runs on the thread of the
        work. It builds no index for a tree with none, unless a person asked
        for that and *build* says so.
        """
        pending = self.session.refresh_pending()
        return partial(
            self._run, pending, on_step, on_ready, on_error, on_model_error, before
        )

    def start(
        self,
        *,
        on_step: ProgressCallback,
        on_ready: Callable[[Reach], None],
        on_error: Callable[[Exception], None],
        on_model_error: Callable[[Exception], None] = lambda _error: None,
        before: Callable[[], None] = _nothing,
        name: str = "ish-index",
    ) -> threading.Thread:
        """Start the work of ``work()`` on a daemon thread named *name*.

        Return the thread at once. A window with a worker of its own runs
        the work there instead.
        """
        thread = threading.Thread(
            target=self.work(
                on_step=on_step,
                on_ready=on_ready,
                on_error=on_error,
                on_model_error=on_model_error,
                before=before,
            ),
            name=name,
            daemon=True,
        )
        thread.start()
        return thread

    def _refresh(self, on_step: ProgressCallback) -> bool:
        """Refresh the index once. Return False while another program holds it."""
        if not self._build:
            self.session.refresh(on_step)
            return not self.session.refresh_waits
        try:
            self.session.index(on_step, wait=False)
        except StoreBusy:
            return False
        return True

    def _step(self, on_step: ProgressCallback, step: Progress) -> None:
        """Give *step* to *on_step*, unless ``stop()`` asked the refresh to end."""
        if self._stop.is_set():
            raise _Stopped
        on_step(step)

    def _run(
        self,
        pending: AbstractContextManager[Any],
        on_step: ProgressCallback,
        on_ready: Callable[[Reach], None],
        on_error: Callable[[Exception], None],
        on_model_error: Callable[[Exception], None],
        before: Callable[[], None],
    ) -> None:
        try:
            with pending:
                try:
                    cap_blas_threads()
                    before()
                    bootstrap.load_readers()
                    step = partial(self._step, on_step)
                    while not self._refresh(step):
                        step(Progress(WAIT))
                        if self._stop.wait(LOOK_SECONDS):
                            return
                except _Stopped:
                    return
            if self._stop.is_set():
                return
            reach = self.session.reach()
            if reach.failed is not None:
                on_error(RuntimeError(reach.failed))
                return
            on_ready(reach)
        except Exception as exc:
            if not self._stop.is_set():
                on_error(exc)
            return
        if reach.empty or self._stop.is_set():
            return
        try:
            self.session.warm()
        except Exception as exc:
            on_model_error(exc)

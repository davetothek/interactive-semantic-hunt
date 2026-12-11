"""One thread that runs calls in turn, and that exit never waits for.

The TUI and the GUI search on it. The embedding backend serves one
request at a time, so more threads only make the newest query wait
behind queries nobody wants any more.
"""

import asyncio
import queue
import threading


class DaemonWorker:
    """Run one call at a time on a thread that exit never waits for.

    A thread pool registers an exit hook that joins its threads however
    it is shut down, so a request in flight held the whole process open.
    """

    def __init__(self, name: str) -> None:
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._serve, name=name, daemon=True)
        self._thread.start()

    def submit(self, loop, function, *arguments):
        """Return a future for *function*, run on this worker's thread."""
        future = loop.create_future()
        self._queue.put((loop, future, function, arguments))
        return future

    def stop(self) -> None:
        """Ask the thread to finish. It is a daemon, so exit need not wait."""
        self._queue.put(None)

    def _serve(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            loop, future, function, arguments = item
            try:
                result = function(*arguments)
            except BaseException as exc:  # noqa: BLE001 - carried to the caller
                _hand_back(loop, future.set_exception, exc)
            else:
                _hand_back(loop, future.set_result, result)


def _hand_back(loop, setter, value) -> None:
    """Give *value* to the loop that waits for it, or drop it when the loop closed.

    A window that closes while a call runs leaves nobody to wait. Raising
    here would end the thread, and every later call would wait for ever.
    """
    try:
        loop.call_soon_threadsafe(_settle, setter, value)
    except RuntimeError:
        pass


def _settle(setter, value) -> None:
    """Complete a future unless the caller stopped waiting."""
    try:
        setter(value)
    except asyncio.InvalidStateError:
        pass

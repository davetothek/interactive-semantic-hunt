"""One thread that runs calls in turn, and that exit never waits for.

The TUI and the GUI search on it. The embedding backend serves one
request at a time, so more threads only make the newest query wait
behind queries nobody wants any more.
"""

import asyncio
import queue
import threading
from typing import Any

from ish.domain.stop import Stop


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

    def join(self) -> None:
        """Wait for the last call to end, once ``stop()`` asked for the end.

        Call it before you close what the calls use, and never on the
        loop of a window. A call can wait for a server or an embedder.
        """
        self._thread.join()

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


class RunningReply:
    """One reply that runs on a worker, for the window that waits for it.

    ``said`` is the text that a stop shows, and empty until a stop. Make it on
    the loop of the window.
    """

    def __init__(self, stop: Stop) -> None:
        self.stop = stop
        self.said = ""
        self._ended = asyncio.Event()

    def end(self, said: str) -> None:
        """End the wait of the window, which then shows *said*."""
        self.said = said
        self._ended.set()

    async def result(self, reply: "asyncio.Future[Any]") -> Any:
        """Return what *reply* gives, or None as soon as ``end()`` is called.

        The thread can still wait for a call that no stop ends. Its next call
        waits for that one, and the window waits for neither.
        """
        ended = asyncio.ensure_future(self._ended.wait())
        try:
            await asyncio.wait((reply, ended), return_when=asyncio.FIRST_COMPLETED)
        finally:
            ended.cancel()
        if not self.said:
            return reply.result()
        # Nobody reads the error of the stopped call, so take it here.
        reply.add_done_callback(lambda done: done.exception())
        return None


def in_thread(loop, function, *arguments, name: str = "ish-wait"):
    """Return a future for *function*, run on a new daemon thread of its own.

    Use it for a wait that must not hold the lists, and that exit never
    waits for. Each call starts its own thread, so two waits never wait for
    each other. A thread pool would join its threads at exit.
    """
    future = loop.create_future()

    def run() -> None:
        try:
            result = function(*arguments)
        except BaseException as exc:  # noqa: BLE001 - carried to the caller
            _hand_back(loop, future.set_exception, exc)
        else:
            _hand_back(loop, future.set_result, result)

    threading.Thread(target=run, name=name, daemon=True).start()
    return future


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

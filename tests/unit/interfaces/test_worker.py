"""Test the one thread that runs the calls of the TUI and the GUI in turn."""

import asyncio

from ish.interfaces.worker import DaemonWorker


class TestALoopThatClosed:
    """A call that ended after its window closed killed the thread of the worker."""

    def test_the_result_is_dropped_and_the_next_call_runs(self) -> None:
        worker = DaemonWorker("test-worker")
        closed = asyncio.new_event_loop()
        late = closed.create_future()
        closed.close()

        async def go() -> int:
            loop = asyncio.get_running_loop()
            worker._queue.put((closed, late, lambda: 1, ()))
            return await worker.submit(loop, lambda: 2)

        try:
            assert asyncio.run(go()) == 2
        finally:
            worker.stop()

    def test_an_error_for_a_loop_that_closed_is_dropped_too(self) -> None:
        worker = DaemonWorker("test-worker")
        closed = asyncio.new_event_loop()
        late = closed.create_future()
        closed.close()

        def fail() -> None:
            raise ValueError("nobody waits")

        async def go() -> int:
            loop = asyncio.get_running_loop()
            worker._queue.put((closed, late, fail, ()))
            return await worker.submit(loop, lambda: 3)

        try:
            assert asyncio.run(go()) == 3
        finally:
            worker.stop()

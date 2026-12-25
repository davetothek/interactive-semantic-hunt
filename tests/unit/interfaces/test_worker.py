"""Test the one thread that runs the calls of the TUI and the GUI in turn."""

import asyncio
import threading

import pytest

from ish.interfaces.worker import DaemonWorker, in_thread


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


class TestInThread:
    """A wait for a program ran on the default pool, which exit joins."""

    def test_a_call_runs_on_a_daemon_thread_of_its_own(self) -> None:
        seen: list[threading.Thread] = []

        async def go() -> int:
            loop = asyncio.get_running_loop()

            def call() -> int:
                seen.append(threading.current_thread())
                return 5

            return await in_thread(loop, call, name="ish-test-wait")

        assert asyncio.run(go()) == 5
        assert seen[0].daemon
        assert seen[0].name == "ish-test-wait"
        assert seen[0] is not threading.main_thread()

    def test_two_waits_never_wait_for_each_other(self) -> None:
        go_first = threading.Event()

        async def go() -> str:
            loop = asyncio.get_running_loop()
            first = in_thread(loop, lambda: go_first.wait(5))
            second = await in_thread(loop, lambda: "second")
            assert not first.done()
            go_first.set()
            await first
            return second

        assert asyncio.run(go()) == "second"

    def test_an_error_goes_to_the_caller(self) -> None:
        def fail() -> None:
            raise ValueError("no")

        async def go() -> None:
            await in_thread(asyncio.get_running_loop(), fail)

        with pytest.raises(ValueError, match="no"):
            asyncio.run(go())


class TestJoin:
    def test_the_join_waits_for_the_call_that_runs(self) -> None:
        worker = DaemonWorker("ish-test")
        inside, go_on = threading.Event(), threading.Event()
        done: list[str] = []

        def call() -> None:
            inside.set()
            go_on.wait()
            done.append("call")

        async def go() -> None:
            loop = asyncio.get_running_loop()
            waiting = asyncio.ensure_future(worker.submit(loop, call))
            await asyncio.to_thread(inside.wait)
            worker.stop()
            joining = asyncio.ensure_future(asyncio.to_thread(worker.join))
            await asyncio.sleep(0)
            assert not joining.done()
            go_on.set()
            await joining
            assert done == ["call"]
            await waiting

        asyncio.run(go())

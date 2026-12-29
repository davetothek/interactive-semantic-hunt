"""Test the handle that ends the work of a person who no longer waits for it."""

import threading

import pytest

from ish.domain.stop import Stop, Stopped


class TestStop:
    def test_a_new_handle_lets_the_work_run(self) -> None:
        stop = Stop()
        stop.check()
        assert not stop.stopped

    def test_a_stop_raises_at_the_next_check(self) -> None:
        stop = Stop()
        assert stop.stop()
        assert stop.stopped
        with pytest.raises(Stopped):
            stop.check()

    def test_a_second_stop_does_nothing(self) -> None:
        stop = Stop()
        ended: list[str] = []
        with pytest.raises(Stopped), stop.ends(lambda: ended.append("request")):
            assert stop.stop()
            assert not stop.stop()
        assert ended == ["request"]


class TestEnds:
    def test_a_stop_ends_each_request_that_runs(self) -> None:
        stop = Stop()
        ended: list[str] = []
        with (
            pytest.raises(Stopped),
            stop.ends(lambda: ended.append("outer")),
            stop.ends(lambda: ended.append("inner")),
        ):
            stop.stop()
        assert ended == ["outer", "inner"]

    def test_a_request_that_ended_is_not_ended_again(self) -> None:
        stop = Stop()
        ended: list[str] = []
        with stop.ends(lambda: ended.append("request")):
            pass
        stop.stop()
        assert ended == []

    def test_a_request_after_the_stop_does_not_start(self) -> None:
        stop = Stop()
        stop.stop()
        started: list[str] = []
        with pytest.raises(Stopped), stop.ends(lambda: None):
            started.append("request")
        assert started == []

    def test_the_error_of_a_stopped_request_says_that_it_was_stopped(self) -> None:
        stop = Stop()
        broken = ConnectionError("the connection ended")
        with pytest.raises(Stopped) as caught, stop.ends(lambda: None):
            stop.stop()
            raise broken
        assert caught.value.__cause__ is broken

    def test_an_error_with_no_stop_stays_what_it_is(self) -> None:
        with pytest.raises(ConnectionError), Stop().ends(lambda: None):
            raise ConnectionError

    def test_ctrl_c_in_a_stopped_request_stays_ctrl_c(self) -> None:
        stop = Stop()
        with pytest.raises(KeyboardInterrupt), stop.ends(lambda: None):
            stop.stop()
            raise KeyboardInterrupt

    def test_a_stop_reaches_a_request_of_another_thread(self) -> None:
        stop = Stop()
        runs, ended = threading.Event(), threading.Event()
        said: list[str] = []

        def work() -> None:
            try:
                with stop.ends(ended.set):
                    runs.set()
                    assert ended.wait(60)
            except Stopped:
                said.append("stopped")

        thread = threading.Thread(target=work)
        thread.start()
        assert runs.wait(60)
        stop.stop()
        thread.join(60)
        assert said == ["stopped"]


class TestFinish:
    """Either the stop wins or the result, never both."""

    def test_finished_work_cannot_be_stopped(self) -> None:
        stop = Stop()
        stop.finish()
        assert not stop.stop()
        assert not stop.stopped
        stop.check()

    def test_stopped_work_cannot_finish(self) -> None:
        stop = Stop()
        stop.stop()
        with pytest.raises(Stopped):
            stop.finish()

"""Test that SIGTERM leaves the way an interrupt leaves."""

import signal
import threading

import pytest

from ish.interfaces import signals


class TestTerminatedAsInterrupt:
    def test_a_termination_signal_leaves_like_an_interrupt(self, monkeypatch) -> None:
        installed: list[object] = []
        monkeypatch.setattr(
            signals.signal, "signal", lambda signum, handler: installed.append(handler)
        )
        with pytest.raises(KeyboardInterrupt, match="signal 15"):
            signals.exit_on_signal(15, None)
        # A second SIGTERM cannot stop the finally that the first started.
        assert installed == [signal.SIG_IGN]

    def test_the_handler_holds_for_the_block_and_goes_after(self) -> None:
        before = signal.getsignal(signal.SIGTERM)
        with signals.terminated_as_interrupt():
            assert signal.getsignal(signal.SIGTERM) is signals.exit_on_signal
        assert signal.getsignal(signal.SIGTERM) is before

    def test_another_thread_runs_the_block_with_no_handler(self) -> None:
        seen: list[object] = []

        def block() -> None:
            with signals.terminated_as_interrupt():
                seen.append(signal.getsignal(signal.SIGTERM))

        before = signal.getsignal(signal.SIGTERM)
        thread = threading.Thread(target=block)
        thread.start()
        thread.join(10)
        assert seen == [before]

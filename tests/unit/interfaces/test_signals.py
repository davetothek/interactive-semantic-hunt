"""Test what SIGTERM and a closed terminal do to a program of ish."""

import signal
import subprocess
import sys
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


def _ends() -> list[signal.Signals]:
    """Return the signals that end a program from outside. Windows has no SIGHUP."""
    return [
        getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)
    ]


@pytest.fixture()
def ended():
    """Keep each SIGTERM that comes, in place of the end of the tests."""
    kept: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda signum, _frame: kept.append(signum))
    yield kept
    signal.signal(signal.SIGTERM, before)


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no SIGHUP")
class TestHangupTerminates:
    """A model in a session of its own never heard that its terminal closed."""

    def test_the_first_one_is_a_termination_and_the_next_does_nothing(
        self, ended
    ) -> None:
        """The shell and the system can each send one as a terminal closes."""
        before = signal.getsignal(signal.SIGHUP)
        with signals.hangup_terminates():
            for _ in range(3):
                signal.raise_signal(signal.SIGHUP)
            assert ended == [signal.SIGTERM]
        assert signal.getsignal(signal.SIGHUP) is before

    def test_it_ends_a_block_that_a_termination_ends(self) -> None:
        reached: list[str] = []
        with pytest.raises(KeyboardInterrupt, match="signal 15"):
            with signals.terminated_as_interrupt(), signals.hangup_terminates():
                try:
                    signal.raise_signal(signal.SIGHUP)
                finally:
                    reached.append("finally")
        assert reached == ["finally"]

    def test_nohup_still_ignores_it(self, ended) -> None:
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            with signals.hangup_terminates():
                signal.raise_signal(signal.SIGHUP)
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
        finally:
            signal.signal(signal.SIGHUP, before)
        assert ended == []

    def test_a_system_with_no_such_signal_runs_the_block(self, monkeypatch) -> None:
        before = signal.getsignal(signal.SIGHUP)
        hangup = signal.SIGHUP
        monkeypatch.delattr(signals.signal, "SIGHUP")
        with signals.hangup_terminates():
            assert signal.getsignal(hangup) is before

    def test_another_thread_runs_the_block_with_no_handler(self) -> None:
        seen: list[object] = []

        def block() -> None:
            with signals.hangup_terminates():
                seen.append(signal.getsignal(signal.SIGHUP))

        before = signal.getsignal(signal.SIGHUP)
        thread = threading.Thread(target=block)
        thread.start()
        thread.join(10)
        assert seen == [before]


class TestNotTerminated:
    def test_each_signal_lets_the_block_reach_its_end(self) -> None:
        before = [signal.getsignal(signum) for signum in _ends()]
        reached = []
        with signals.not_terminated():
            for signum in _ends():
                signal.raise_signal(signum)
                reached.append(signum)
        assert reached == _ends()
        assert [signal.getsignal(signum) for signum in _ends()] == before

    @pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no SIGHUP")
    def test_each_signal_still_ends_a_child(self) -> None:
        """One that outlives its terminal dies at a write to it, in the middle."""
        with signals.not_terminated():
            for signum in _ends():
                code = f"import signal; signal.raise_signal({signum:d})"
                child = subprocess.run([sys.executable, "-c", code], check=False)
                assert child.returncode == -signum

    def test_a_signal_that_is_ignored_already_stays_ignored(self) -> None:
        for signum in _ends():
            before = signal.signal(signum, signal.SIG_IGN)
            try:
                with signals.not_terminated():
                    assert signal.getsignal(signum) is signal.SIG_IGN
                assert signal.getsignal(signum) is signal.SIG_IGN
            finally:
                signal.signal(signum, before)

    def test_another_thread_runs_the_block_with_no_handler(self) -> None:
        seen: list[object] = []

        def block() -> None:
            with signals.not_terminated():
                seen.append(signal.getsignal(signal.SIGTERM))

        before = signal.getsignal(signal.SIGTERM)
        thread = threading.Thread(target=block)
        thread.start()
        thread.join(10)
        assert seen == [before]

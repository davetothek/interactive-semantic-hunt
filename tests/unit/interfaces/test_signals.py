"""Test that SIGTERM leaves the way an interrupt leaves, and the watch of the parent."""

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


class TestParentWatched:
    """A server busy with an answer outlived a killed VS Code until the answer ended."""

    def test_a_new_parent_ends_the_process(self, monkeypatch) -> None:
        monkeypatch.setattr(signals.sys, "platform", "linux")
        parents = iter([100, 100, 100, 1])
        ended: list[bool] = []
        with signals.parent_watched(
            0, parent=lambda: next(parents), end=lambda: ended.append(True)
        ) as thread:
            assert thread is not None
            thread.join(10)
        assert ended == [True]

    def test_the_same_parent_ends_nothing_and_the_watch_stops_with_the_block(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(signals.sys, "platform", "linux")
        ended: list[bool] = []
        with signals.parent_watched(
            0, parent=lambda: 100, end=lambda: ended.append(True)
        ) as thread:
            assert thread is not None and thread.is_alive()
        thread.join(10)
        assert not thread.is_alive()
        assert ended == []

    def test_windows_gives_an_orphan_no_new_parent_so_no_watch_starts(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(signals.sys, "platform", "win32")
        with signals.parent_watched(parent=lambda: 1 / 0) as thread:
            assert thread is None

    def test_the_end_is_a_termination_signal_to_this_process(self, monkeypatch) -> None:
        sent: list[tuple[int, int]] = []
        monkeypatch.setattr(
            signals.os, "kill", lambda pid, sig: sent.append((pid, sig))
        )
        signals._terminate()
        assert sent == [(signals.os.getpid(), signal.SIGTERM)]

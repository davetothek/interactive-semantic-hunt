"""Test the refresh behind a field, which the picker and the chats share."""

import threading
from contextlib import ExitStack

import pytest

from ish.application.progress import EMBED, WAIT, Progress
from ish.interfaces import refresher as module
from ish.interfaces.python.api import Reach
from ish.interfaces.refresher import Refresher


class Session:
    """Record what the refresh asks of the session, in order."""

    def __init__(self, reach: Reach | None = None, failure: str = "") -> None:
        self.done: list[str] = []
        self.reached = reach or Reach()
        self.failure = failure
        self.model_failure = ""
        # Set when the refresh may end.
        self.release = threading.Event()
        self.release.set()

    refresh_waits = False

    def hang_up(self) -> None:
        """Hold no call of a daemon."""

    def refresh_pending(self) -> ExitStack:
        self.done.append("pending")
        stack = ExitStack()
        stack.callback(self.done.append, "settled")
        return stack

    def index(self, on_progress=None, *, wait: bool = True) -> int:
        assert not wait, "a wait inside the call ends at no stop"
        self.done.append("index")
        return 1

    def refresh(self, on_progress=None) -> int:
        self.done.append("refresh")
        on_progress(Progress(EMBED, done=1, total=2))
        self.release.wait()
        if self.failure:
            raise RuntimeError(self.failure)
        return 2

    def reach(self) -> Reach:
        self.done.append("reach")
        return self.reached

    def warm(self) -> None:
        self.done.append("warm")
        if self.model_failure:
            raise RuntimeError(self.model_failure)


@pytest.fixture(autouse=True)
def uncapped(monkeypatch) -> list[str]:
    """Record the cap and the thread it runs on, and load no numpy."""
    names: list[str] = []
    monkeypatch.setattr(
        module,
        "cap_blas_threads",
        lambda: names.append(threading.current_thread().name),
    )
    return names


def _start(session: Session, **given) -> tuple[threading.Thread, dict]:
    seen: dict = {"steps": [], "ready": [], "errors": []}
    thread = Refresher(session).start(  # type: ignore[arg-type]
        on_step=seen["steps"].append,
        on_ready=seen["ready"].append,
        on_error=seen["errors"].append,
        **given,
    )
    return thread, seen


class TestTheRefreshRunsBehind:
    def test_the_refresh_is_marked_before_the_thread_runs(self) -> None:
        session = Session()
        session.release.clear()
        thread, _seen = _start(session)
        # The mark comes first, so a question asked now reads what is
        # stored and starts no second refresh.
        assert session.done[0] == "pending"
        session.release.set()
        thread.join()

    def test_each_step_comes_then_the_reach_then_the_model(
        self, uncapped: list[str]
    ) -> None:
        session = Session()
        thread, seen = _start(
            session, before=lambda: session.done.append("before"), name="ish-x"
        )
        thread.join()
        assert session.done == [
            "pending",
            "before",
            "refresh",
            "settled",
            "reach",
            "warm",
        ]
        assert seen["steps"] == [Progress(EMBED, done=1, total=2)]
        assert seen["ready"] == [Reach()]
        assert seen["errors"] == []
        assert uncapped == ["ish-x"]
        assert thread.daemon

    def test_what_a_later_read_needs_loads_once_the_field_shows(
        self, monkeypatch
    ) -> None:
        """An update of ish moves no module of a front end that stays open."""
        session = Session()
        monkeypatch.setattr(
            module.bootstrap, "load_readers", lambda: session.done.append("load")
        )
        thread, _seen = _start(session, before=lambda: session.done.append("before"))
        thread.join()
        assert session.done[:4] == ["pending", "before", "load", "refresh"]

    def test_a_tree_with_no_index_loads_no_model(self) -> None:
        session = Session(Reach("no index"))
        thread, seen = _start(session)
        thread.join()
        assert "warm" not in session.done
        assert seen["ready"] == [Reach("no index")]

    def test_a_failure_ends_the_mark_and_is_given_back(self) -> None:
        session = Session(failure="disk full")
        thread, seen = _start(session)
        thread.join()
        assert "settled" in session.done
        assert [str(e) for e in seen["errors"]] == ["disk full"]
        assert seen["ready"] == []

    def test_an_index_that_does_not_lock_is_a_failure(self) -> None:
        """The session goes on with what is stored, and says why."""
        session = Session(Reach(failed="no lock"))
        thread, seen = _start(session)
        thread.join()
        assert [str(e) for e in seen["errors"]] == ["no lock"]
        assert seen["ready"] == []


class TestAWorkerOfAWindowRunsTheWork:
    def test_the_mark_comes_when_the_work_is_made(self, uncapped: list[str]) -> None:
        session = Session()
        seen: list = []
        work = Refresher(session).work(  # type: ignore[arg-type]
            on_step=seen.append, on_ready=seen.append, on_error=seen.append
        )
        assert session.done == ["pending"]
        work()
        assert session.done == ["pending", "refresh", "settled", "reach", "warm"]
        assert uncapped == [threading.current_thread().name]


class TestAStoppedRefreshEndsQuietly:
    """A window that left a tree closed its session under the refresh.

    The refresh then failed on a closed store, and the refresh of the
    next tree waited behind it.
    """

    def test_a_stop_ends_the_refresh_at_its_next_step(self) -> None:
        session = Session()
        refresher = Refresher(session)  # type: ignore[arg-type]
        seen: dict = {"steps": [], "ready": [], "errors": []}
        refresher.stop()
        assert refresher.stopped
        refresher.work(
            on_step=seen["steps"].append,
            on_ready=seen["ready"].append,
            on_error=seen["errors"].append,
        )()
        assert seen == {"steps": [], "ready": [], "errors": []}
        # The mark ends, and no reach and no model follow.
        assert session.done == ["pending", "refresh", "settled"]

    def test_a_stop_after_the_refresh_gives_no_reach(self) -> None:
        session = Session()
        refresher = Refresher(session)  # type: ignore[arg-type]
        seen: list = []

        def step(progress) -> None:
            # The last step passes, and the stop comes before the reach.
            refresher.stop()

        refresher.work(on_step=step, on_ready=seen.append, on_error=seen.append)()
        assert seen == []
        assert "reach" not in session.done

    def test_a_stop_during_the_reach_loads_no_model(self) -> None:
        session = Session()
        refresher = Refresher(session)  # type: ignore[arg-type]
        refresher.work(
            on_step=lambda step: None,
            on_ready=lambda reach: refresher.stop(),
            on_error=lambda error: None,
        )()
        assert "warm" not in session.done

    def test_a_failure_after_a_stop_says_nothing(self) -> None:
        session = Session(failure="closed")
        refresher = Refresher(session)  # type: ignore[arg-type]
        errors: list = []

        def step(progress) -> None:
            # The store closes as the step returns, before the next step.
            refresher._stop.set()

        refresher.work(on_step=step, on_ready=errors.append, on_error=errors.append)()
        assert errors == []


class Held(Session):
    """Refresh nothing at first, because another program holds the index."""

    def __init__(self, times: int) -> None:
        super().__init__()
        self.times = times

    @property
    def refresh_waits(self) -> bool:  # type: ignore[override]
        return self.done.count("refresh") <= self.times


class TestAnIndexThatAnotherProgramHolds:
    """The other program read the tree before the last edits.

    A thread that passed the index by once left those edits out of each
    answer of the session.
    """

    def test_the_thread_looks_again_until_it_refreshes(self, monkeypatch) -> None:
        monkeypatch.setattr(module, "LOOK_SECONDS", 0)
        session = Held(times=2)
        thread, seen = _start(session)
        thread.join()
        # The mark holds through the wait, so each reply says it is not done.
        assert session.done == [
            "pending",
            *["refresh"] * 3,
            "settled",
            "reach",
            "warm",
        ]
        assert [s.stage for s in seen["steps"]].count(WAIT) == 2
        assert seen["errors"] == []

    def test_a_refresh_that_a_person_asked_for_builds_the_index(self) -> None:
        """A forget of the other program can take the index during the wait."""
        session = Session()
        Refresher(session, build=True).work(  # type: ignore[arg-type]
            on_step=lambda _step: None,
            on_ready=lambda _reach: None,
            on_error=lambda _error: None,
        )()
        assert session.done == ["pending", "index", "settled", "reach", "warm"]

    def test_a_stop_ends_the_wait_at_once(self, monkeypatch) -> None:
        monkeypatch.setattr(module, "LOOK_SECONDS", 3600)
        session = Held(times=1)
        refresher = Refresher(session)  # type: ignore[arg-type]
        waits = threading.Event()
        seen: list = []
        thread = refresher.start(
            on_step=lambda step: waits.set() if step.stage == WAIT else None,
            on_ready=seen.append,
            on_error=seen.append,
        )
        assert waits.wait(30)
        refresher.stop()
        thread.join(30)
        assert not thread.is_alive()
        assert seen == []
        assert session.done == ["pending", "refresh", "settled"]


class TestAModelThatFailsIsNoFailedRefresh:
    def test_the_model_failure_comes_apart(self) -> None:
        session = Session()
        session.model_failure = "no daemon"
        model: list = []
        thread, seen = _start(session, on_model_error=model.append)
        thread.join()
        assert seen["errors"] == []
        assert seen["ready"] == [Reach()]
        assert [str(e) for e in model] == ["no daemon"]

    def test_with_no_listener_the_model_failure_is_dropped(self) -> None:
        session = Session()
        session.model_failure = "no daemon"
        thread, seen = _start(session)
        thread.join()
        assert seen["errors"] == []

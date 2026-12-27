"""Test the adapter against small programs that speak its lines.

Each program is a few lines of Python with no ish in it, so a test decides
what the child says and when it ends.
"""

import json
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from queue import Empty, SimpleQueue

import pytest

from ish.adapters.embedder import ollama
from ish.adapters.file_source import svn
from ish.adapters.indexer import process
from ish.adapters.indexer.process import (
    KILL_SECONDS,
    LOOK_SECONDS,
    STOP_SECONDS,
    ChildIndexer,
)
from ish.adapters.parser.pdf._convert import DOCLING_LIMITS
from ish.application import keeping as keeping_module
from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports.daemon import Phase, ProblemKind, TreeState
from ish.application.ports.indexer import (
    PLAN_SECONDS,
    Attempt,
    Indexer,
    IndexerFailed,
    IndexerStopped,
    Job,
    Owner,
    Plan,
    longest_silence,
    parse_event,
)
from ish.application.progress import DISCOVER, EMBED, READ, Progress
from ish.application.slots import LONG_SECONDS, STEP_SECONDS
from ish.application.watching import IN_USE_SECONDS
from ish.bootstrap import build_watch_list
from ish.domain.stamp import FileStamp

TREE = Path("/tmp/tree")
JOB = Job(Owner(TREE))
START = (
    "import json, os, sys\n"
    "def say(**event): print(json.dumps(event), flush=True)\n"
    "def ask(): return json.loads(sys.stdin.readline() or 'null')\n"
)
Make = Callable[[str], ChildIndexer]


@pytest.fixture()
def child(tmp_path: Path) -> Iterator[Make]:
    """Return an indexer whose child runs the given lines after ``START``."""
    made: list[ChildIndexer] = []

    def make(code: str) -> ChildIndexer:
        made.append(ChildIndexer([sys.executable, "-I", "-c", START + code]))
        return made[-1]

    yield make
    for indexer in made:
        indexer.stop()


def ignore(_step: Progress) -> None:
    """Take a step."""


def test_it_is_an_indexer(child: Make) -> None:
    assert isinstance(child(""), Indexer)


def test_nothing_starts_before_the_first_request(child: Make) -> None:
    indexer = child("")
    assert indexer._child is None
    indexer.stop()


def test_a_plan_of_no_directory(child: Make) -> None:
    indexer = child("assert ask()['plan']\nsay(plan=None, leaves=False)\nask()\n")
    assert indexer.plan(TREE) is None


def test_the_steps_come_in_order_and_one_child_takes_each_request(
    child: Make,
) -> None:
    indexer = child(
        "number = 0\n"
        "while ask():\n"
        "    number += 1\n"
        "    say(step=['embed', number, 9, 0], left={})\n"
        "    say(leaves=False)\n"
    )
    steps: list[Progress] = []
    indexer.refresh(JOB, steps.append)
    indexer.refresh(JOB, steps.append)
    assert [step.done for step in steps] == [1, 2]


def test_a_child_that_says_it_leaves_is_gone_after_the_answer(child: Make) -> None:
    indexer = child("ask()\nsay(leaves=True)\n")
    indexer.refresh(JOB, ignore)
    assert indexer._child is None


def test_a_new_child_gets_the_request_that_an_old_one_did_not_take(
    child: Make, tmp_path: Path
) -> None:
    """A child leaves after a long wait, or when the disk holds another ish."""
    first = tmp_path / "first"
    indexer = child(
        f"first = {str(first)!r}\n"
        "ask()\n"
        "say(leaves=False)\n"
        "if not os.path.exists(first):\n"
        "    open(first, 'w').close()\n"
        "    ask()\n"
        "    sys.exit(0)\n"
        "ask()\n"
    )
    indexer.refresh(JOB, ignore)
    before = indexer._child
    indexer.refresh(JOB, ignore)
    assert indexer._child not in (None, before)


def test_a_new_child_gets_the_request_when_a_kill_ended_the_idle_one(
    child: Make,
) -> None:
    """With no interval, nobody asks again, and the index stays out of date."""
    indexer = child("while ask():\n    say(leaves=False)\n")
    indexer.refresh(JOB, ignore)
    before = indexer._child
    assert before is not None
    before._process.kill()
    before._process.wait(30)
    indexer.refresh(JOB, ignore)
    assert indexer._child not in (None, before)


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("sys.exit(0)\n", "0"),
        ("ask()\nsys.exit(3)\n", "3"),
        (
            "ask()\nsay(leaves=False)\nask()\n"
            "say(step=['embed', 1, 9, 0], left={})\nsys.exit(3)\n",
            "3",
        ),
    ],
)
def test_a_child_that_ends_with_no_answer_is_a_crash(
    child: Make, code: str, status: str
) -> None:
    indexer = child(code)
    with pytest.raises(IndexerFailed) as failed:
        for _round in range(2):
            indexer.refresh(JOB, ignore)
    assert failed.value.problem.kind == ProblemKind.CRASH
    assert failed.value.problem.fields == {"status": status}


def test_a_problem_of_the_child_is_an_error_here(child: Make) -> None:
    indexer = child(
        "ask()\nsay(problem='source', fields={'said': 'No answer.'}, leaves=True)\n"
    )
    with pytest.raises(IndexerFailed) as failed:
        indexer.refresh(JOB, ignore)
    assert failed.value.problem.fields == {"said": "No answer."}


def test_an_error_of_the_caller_stops_the_child(child: Make) -> None:
    indexer = child("ask()\nsay(step=['embed', 1, 9, 0], left={})\nask()\n")

    def boom(_step: Progress) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        indexer.refresh(JOB, boom)
    assert indexer._child is None


def test_a_wait_for_an_event_looks_again(child: Make, monkeypatch) -> None:
    """The wait has an end, because Windows gives no interrupt to a longer one."""
    monkeypatch.setattr(process, "LOOK_SECONDS", 0.001)
    indexer = child("ask()\nask()\nsay(leaves=False)\nask()\n")
    looks: list[float] = []

    class Events(SimpleQueue):
        """Let the child answer once a wait ended with no event."""

        def get(self, block: bool = True, timeout: float | None = None):
            try:
                return super().get(block, timeout)
            except Empty:
                looks.append(timeout or 0)
                if len(looks) == 1:
                    assert indexer._child is not None
                    indexer._child.send({"go": "on"})
                raise

    monkeypatch.setattr(process, "SimpleQueue", Events)
    indexer.refresh(JOB, ignore)
    assert looks[0] == 0.001


def test_a_call_whose_caller_wants_no_more_ends_soon(child: Make, monkeypatch) -> None:
    """No event comes, and the thread of the call must still end."""
    monkeypatch.setattr(process, "LOOK_SECONDS", 0.001)
    indexer = child("ask()\nask()\n")
    looks = iter([False, False, True])
    with pytest.raises(IndexerStopped):
        indexer.refresh(JOB, ignore, lambda: next(looks))
    assert indexer._child is None


def test_a_call_that_nobody_wants_starts_no_child(child: Make, monkeypatch) -> None:
    """A second interrupt killed the child, and nobody would end a new one."""
    indexer = child("")
    indexer.kill()
    monkeypatch.setattr(process, "_Child", None)
    with pytest.raises(IndexerStopped):
        indexer.refresh(JOB, ignore, lambda: True)
    assert indexer._child is None


class TestAChildThatGivesNoSign:
    """The looks of the call count the time, so a test names a look of hours."""

    WAITS = "import threading\nthreading.Event().wait()\n"

    @pytest.fixture(autouse=True)
    def no_wait(self, monkeypatch) -> None:
        monkeypatch.setattr(process, "STOP_SECONDS", 0.01)

    @pytest.fixture()
    def looks(self, monkeypatch) -> list[float]:
        """Keep the time of each look that finds nothing after the last event.

        Such a look ends at once. The wait for each event before it is a real one.
        """
        seen: list[float] = []

        class Events(SimpleQueue):
            quiet = False

            def get(self, block: bool = True, timeout: float | None = None):
                if self.quiet:
                    seen.append(timeout or 0)
                    raise Empty
                event = super().get(timeout=30)
                self.quiet = b"last" in event
                return event

        monkeypatch.setattr(process, "SimpleQueue", Events)
        return seen

    @pytest.mark.parametrize(
        ("stage", "longest"), [("discover", 2700), ("read", 5400), ("embed", 5400)]
    )
    def test_it_is_ended_after_the_limit_of_its_stage(
        self, child: Make, looks: list[float], stage: str, longest: float
    ) -> None:
        indexer = child(
            f"ask()\nsay(step=[{stage!r}, 1, 9, 0], left={{}}, last=1)\n{self.WAITS}"
        )
        with pytest.raises(IndexerFailed) as failed:
            indexer.refresh(JOB, ignore)
        assert failed.value.problem.kind == ProblemKind.HANGS
        assert failed.value.problem.fields == {"seconds": str(longest)}
        assert sum(looks) == longest
        assert indexer._child is None

    def test_one_that_no_kill_ends_holds_no_later_call(
        self, child: Make, looks, monkeypatch, tmp_path: Path
    ) -> None:
        """A call on a dead disk ends for no signal, and its slot must be free."""
        first = tmp_path / "first"
        indexer = child(
            "ask()\n"
            f"if not os.path.exists({str(first)!r}):\n"
            f"    open({str(first)!r}, 'w').close()\n"
            "    say(step=['discover', 0, 0, 0], left={}, last=1)\n"
            "    import threading\n"
            "    threading.Event().wait()\n"
            "say(plan=None, leaves=True, last=1)\n"
        )
        dead: list[subprocess.Popen] = []

        def no_kill(this: process._Child) -> None:
            dead.append(this._process)

        with monkeypatch.context() as patch:
            patch.setattr(process, "KILL_SECONDS", 0.01)
            patch.setattr(process._Child, "_kill_group", no_kill)
            with pytest.raises(IndexerFailed):
                indexer.refresh(JOB, ignore)
        (stays,) = dead
        assert stays.poll() is None
        assert indexer.plan(TREE) is None
        stays.kill()
        stays.wait(30)

    def test_the_limits_leave_time_for_honest_work(self) -> None:
        """A PDF gives no step while docling reads it, and ``svn list`` none too."""
        assert longest_silence(Progress(READ)) > DOCLING_LIMITS.wall
        assert (
            longest_silence(Progress(DISCOVER))
            > svn.LIST_SECONDS + 2 * svn.READ_SECONDS
        )
        assert (
            longest_silence(Progress(EMBED))
            > ollama.TIMEOUT_SECONDS * ollama.RETRY_ATTEMPTS
        )

    def test_one_round_ahead_ends_before_the_use_of_an_index_does(self) -> None:
        """An index in use is due no more after that time. Several can pass it."""
        end = LOOK_SECONDS + STOP_SECONDS + KILL_SECONDS
        assert end <= 7
        assert LONG_SECONDS + STEP_SECONDS + end < IN_USE_SECONDS
        assert PLAN_SECONDS + end < IN_USE_SECONDS


class TestTheParseThatAChildDiesIn:
    PARSE = Attempt(TREE / "a.c", FileStamp(1, 2), "7")

    @pytest.mark.parametrize("ended", [False, True])
    def test_only_a_parse_that_did_not_end_is_named(
        self, child: Make, ended: bool
    ) -> None:
        after = "say(parse=None)\n" if ended else ""
        line = json.dumps(parse_event(self.PARSE))
        indexer = child(f"ask()\nprint({line!r}, flush=True)\n{after}sys.exit(3)\n")
        with pytest.raises(IndexerFailed) as failed:
            indexer.refresh(JOB, ignore)
        assert failed.value.parsing == (None if ended else self.PARSE)

    def test_the_next_request_forgets_it(self, child: Make) -> None:
        line = json.dumps(parse_event(self.PARSE))
        indexer = child(
            f"ask()\nprint({line!r}, flush=True)\nsay(leaves=False)\n"
            "ask()\nsay(step=['read', 1, 9, 0], left={})\nsys.exit(3)\n"
        )
        indexer.refresh(JOB, ignore)
        with pytest.raises(IndexerFailed) as failed:
            indexer.refresh(JOB, ignore)
        assert failed.value.parsing is None


def test_a_child_that_does_not_end_is_killed(child: Make, monkeypatch, caplog) -> None:
    monkeypatch.setattr(process, "STOP_SECONDS", 0.01)
    indexer = child(
        "ask()\nsay(leaves=False)\nimport threading\nthreading.Event().wait()\n"
    )
    indexer.refresh(JOB, ignore)
    started = indexer._child
    assert started is not None
    with caplog.at_level(logging.INFO, "ish"):
        indexer.stop()
    assert started._process.returncode not in (None, 0)
    assert "does not end" in caplog.text


def test_a_second_interrupt_kills_the_child(child: Make, monkeypatch) -> None:
    """A person who presses ctrl+c again waits for nothing more."""
    indexer = child(
        "ask()\nsay(leaves=False)\nimport threading\nthreading.Event().wait()\n"
    )
    indexer.refresh(JOB, ignore)
    assert indexer._child is not None
    started = indexer._child._process
    wait = started.wait

    def interrupted(_seconds: float) -> None:
        monkeypatch.setattr(started, "wait", wait)
        raise KeyboardInterrupt

    monkeypatch.setattr(started, "wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        indexer.stop()
    assert started.returncode not in (None, 0)


def test_a_second_interrupt_of_the_daemon_kills_the_child_of_a_round(
    child: Make, monkeypatch
) -> None:
    """The wait for the child is on another thread, which gets no interrupt."""
    # Only a kill ends the child, however slow the machine is.
    monkeypatch.setattr(process, "STOP_SECONDS", 3600)
    monkeypatch.setattr(keeping_module, "END_SECONDS", 0)
    indexer = child(
        "ask()\nsay(step=['read', 1, 9, 0], left={})\n"
        "import threading\nthreading.Event().wait()\n"
    )
    plan = Plan(TREE, (Owner(TREE),))
    monkeypatch.setattr(indexer, "plan", lambda *_given, **_named: plan)
    reads, waits = threading.Event(), threading.Event()
    children: list[subprocess.Popen] = []
    end = process._Child.end

    def ending(this: process._Child) -> int | None:
        children.append(this._process)
        waits.set()
        return end(this)

    class Posts(Board):
        def post(self, state: TreeState) -> None:
            super().post(state)
            if state.stage == READ:
                reads.set()

    def start(work: Callable[[], None]) -> Callable[[], None]:
        thread = threading.Thread(target=work, daemon=True)
        thread.start()

        def interrupted() -> None:
            assert waits.wait(30)
            raise KeyboardInterrupt

        return interrupted

    board = Posts()
    keeping = Keeping([indexer], board, build_watch_list(), start=start)
    wait = keeping._wake.wait

    def until_it_reads(seconds: float) -> None:
        if [state.phase for state in board.states()] != [Phase.REFRESHING]:
            wait(seconds)
            return
        assert reads.wait(30)
        raise KeyboardInterrupt

    monkeypatch.setattr(process._Child, "end", ending)
    monkeypatch.setattr(keeping._wake, "wait", until_it_reads)
    keeping.keep([TREE])
    with pytest.raises(KeyboardInterrupt):
        keeping.run()
    (started,) = children
    try:
        assert started.wait(30) != 0
    finally:
        started.kill()


@pytest.mark.skipif(os.name != "posix", reason="Windows kills the child alone")
def test_a_kill_reaches_each_process_that_the_child_started(
    child: Make, monkeypatch
) -> None:
    """The reader of a PDF is one. It holds the output here, until it ends."""
    monkeypatch.setattr(process, "STOP_SECONDS", 0.01)
    waits = "import threading; threading.Event().wait()"
    indexer = child(
        "import subprocess\n"
        f"subprocess.Popen([sys.executable, '-I', '-c', {waits!r}])\n"
        f"ask()\nsay(leaves=False)\n{waits}\n"
    )
    indexer.refresh(JOB, ignore)
    started = indexer._child
    assert started is not None
    indexer.stop()
    assert started._events.get(timeout=30) is None


def test_windows_kills_the_child_alone_and_gives_it_a_group(monkeypatch) -> None:
    """Without a group, ctrl+c of the console reaches the child too."""
    given: dict[str, object] = {}
    real = subprocess.Popen

    def popen(command, **options):
        given.update(options)
        options.update(creationflags=0)
        return real(command, **options)

    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(process, "os", type("Windows", (), {"name": "nt"}))
    monkeypatch.setattr(process, "STOP_SECONDS", 0.01)
    code = "import threading\nthreading.Event().wait()\n"
    indexer = ChildIndexer([sys.executable, "-I", "-c", code])
    started = indexer._child = process._Child(indexer._command)
    indexer.stop()
    assert given["creationflags"] == 512
    assert given["start_new_session"] is False
    assert started._process.returncode not in (None, 0)


class TestTheLogOfTheChild:
    SAYS = (
        "while ask():\n"
        "    say(log=[30, 'ish.scan', 'one file 100% broken'])\n"
        "    say(leaves={leaves})\n"
    )

    def levels(self, indexer: ChildIndexer, caplog, job: Job = JOB) -> list[int]:
        caplog.clear()
        with caplog.at_level(logging.INFO, "ish"):
            indexer.refresh(job, ignore)
        assert {r.getMessage() for r in caplog.records} == {"one file 100% broken"}
        assert {r.name for r in caplog.records} == {"ish.scan"}
        return [record.levelno for record in caplog.records]

    def test_a_warning_of_a_new_child_is_no_news(self, child: Make, caplog) -> None:
        """Some modules warn once in a process, and each child is a new one."""
        indexer = child(self.SAYS.format(leaves=True))
        assert self.levels(indexer, caplog) == [logging.WARNING]
        assert self.levels(indexer, caplog) == [logging.INFO]
        other = Job(Owner(TREE / "other"))
        assert self.levels(indexer, caplog, other) == [logging.WARNING]

    def test_one_child_decides_how_often_it_warns(self, child: Make, caplog) -> None:
        indexer = child(self.SAYS.format(leaves=False))
        assert self.levels(indexer, caplog) == [logging.WARNING]
        assert self.levels(indexer, caplog) == [logging.WARNING]


@pytest.mark.skipif(os.name != "posix", reason="Windows has no sessions")
def test_the_child_leads_a_session_of_its_own(child: Make) -> None:
    """Ctrl+c of the terminal then reaches the server alone."""
    indexer = child("ask()\nsay(leaves=False)\nask()\n")
    indexer.refresh(JOB, ignore)
    assert indexer._child is not None
    pid = indexer._child._process.pid
    assert os.getsid(pid) == pid

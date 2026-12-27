"""Test the adapter against small programs that speak its lines.

Each program is a few lines of Python with no ish in it, so a test decides
what the child says and when it ends.
"""

import logging
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from queue import Empty, SimpleQueue

import pytest

from ish.adapters.indexer import process
from ish.adapters.indexer.process import ChildIndexer
from ish.application.ports.daemon import ProblemKind
from ish.application.ports.indexer import Indexer, IndexerFailed, Job, Owner
from ish.application.progress import Progress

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


def test_a_plan_gives_the_owners(child: Make) -> None:
    indexer = child(
        "tree = ask()['plan']\n"
        "say(owners=[{'tree': tree, 'identity': None}], leaves=False)\n"
        "ask()\n"
    )
    assert indexer.plan(TREE) == [Owner(TREE)]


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

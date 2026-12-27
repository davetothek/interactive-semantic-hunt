"""Test the process that refreshes an index, and ``ish-daemon`` that starts it.

Each test starts the real programs. No test sleeps: a daemon that holds an
answer stops a refresh at a known place. ``ish-daemon`` and its indexer share
one standard error, so its end says that both processes are gone.
"""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.indexer.process import ChildIndexer
from ish.application.index import EMBED_BATCH
from ish.application.ports.daemon import ProblemKind
from ish.application.ports.indexer import IndexerFailed, Job, Owner
from ish.application.progress import READY, REFRESH, Progress
from ish.interfaces import heartbeat
from ish.interfaces.python.api import Ish
from tests.stub_ollama import StubOllama

posix = pytest.mark.skipif(os.name != "posix", reason="Windows has no such signal")
FILES = EMBED_BATCH + 6


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    """More files than one batch of vectors holds."""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "ish.toml").write_text('git = false\ninclude = [".*\\\\.py$"]\n')
    for number in range(FILES):
        (tree / f"m{number:03}.py").write_text(f"def name_{number}():\n    pass\n")
    return tree


@pytest.fixture()
def ollama(monkeypatch) -> Iterator[Callable[..., StubOllama]]:
    """Start the daemon that each process of the test asks."""
    made: list[StubOllama] = []

    def start(answers: int | None = None) -> StubOllama:
        made.append(StubOllama(answers))
        monkeypatch.setenv("OLLAMA_HOST", made[-1].address)
        return made[-1]

    yield start
    for stub in made:
        stub.close()


@pytest.fixture()
def indexer(build_indexer) -> Iterator[ChildIndexer]:
    made = build_indexer()
    yield made
    made.stop()


def refresh(indexer: ChildIndexer, tree: Path) -> list[Progress]:
    """Refresh the index of *tree*, and return the steps."""
    steps: list[Progress] = []
    indexer.refresh(Job(owner_of(indexer, tree), create=True), steps.append)
    return steps


def owner_of(indexer: ChildIndexer, tree: Path) -> Owner:
    """Return the only index that a refresh of *tree* visits."""
    plan = indexer.plan(tree, create=True)
    assert plan is not None
    (owner,) = plan.owners
    return owner


def stored_files(tree: Path) -> int:
    """Return how many files the index of *tree* holds. Each has one chunk."""
    with Ish(tree) as ish:
        return ish.held()


class TestTheChild:
    def test_the_real_command_plans_and_refreshes(
        self, indexer: ChildIndexer, tree: Path, ollama
    ) -> None:
        ollama()
        assert indexer.plan(tree / "gone") is None
        steps = refresh(indexer, tree)
        assert steps[0].stage == REFRESH
        assert stored_files(tree) == FILES

    def test_it_leaves_after_a_change_and_stays_without_one(
        self, indexer: ChildIndexer, tree: Path, ollama
    ) -> None:
        """A process that wrote an index keeps the memory of that run."""
        ollama()
        refresh(indexer, tree)
        assert indexer._child is None
        assert refresh(indexer, tree)[-1].stage == READY
        stays = indexer._child
        assert stays is not None
        refresh(indexer, tree)
        assert indexer._child is stays

    @posix
    def test_a_killed_child_frees_the_index_and_the_next_one_completes_it(
        self, indexer: ChildIndexer, tree: Path, ollama
    ) -> None:
        stub = ollama(EMBED_BATCH)

        def kill(step: Progress) -> None:
            if step.done == EMBED_BATCH:
                assert stub.holding.wait(30)
                assert indexer._child is not None
                indexer._child._kill()

        owner = owner_of(indexer, tree)
        with pytest.raises(IndexerFailed) as failed:
            indexer.refresh(Job(owner, create=True), kill)
        assert failed.value.problem.kind == ProblemKind.CRASH
        assert failed.value.problem.fields == {"status": "-9"}
        assert stored_files(tree) == EMBED_BATCH
        before = len(stub.asked)
        stub.release()
        refresh(indexer, tree)
        assert stored_files(tree) == FILES
        assert len(stub.asked) - before == FILES - EMBED_BATCH

    @posix
    def test_a_termination_ends_the_child_as_an_interrupt_does(
        self, indexer: ChildIndexer, tree: Path, ollama
    ) -> None:
        """Each ``finally`` runs then, so no process that it started stays."""
        stub = ollama(EMBED_BATCH)

        def terminate(step: Progress) -> None:
            if step.done == EMBED_BATCH:
                assert stub.holding.wait(30)
                assert indexer._child is not None
                indexer._child._process.terminate()

        owner = owner_of(indexer, tree)
        with pytest.raises(IndexerFailed) as failed:
            indexer.refresh(Job(owner, create=True), terminate)
        assert failed.value.problem.fields == {"status": "1"}

    def test_a_refresh_with_no_change_loads_no_numpy(self, tree: Path, ollama) -> None:
        ollama()
        code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from ish.application.ports.indexer import Job\n"
            "from ish.interfaces.indexer import InProcess\n"
            f"tree = Path({str(tree)!r})\n"
            "for _round in range(2):\n"
            "    indexer = InProcess()\n"
            "    (owner,) = indexer.plan(tree, create=True).owners\n"
            "    indexer.refresh(Job(owner, create=True, warm=tree), lambda _: None)\n"
            "    print(indexer.changed, 'numpy' in sys.modules)\n"
        )
        words = [sys.executable, "-c", code]
        done = subprocess.run(words, capture_output=True, text=True, check=True)
        assert done.stdout.splitlines() == ["True True", "False True"]
        done = subprocess.run(words, capture_output=True, text=True, check=True)
        assert done.stdout.splitlines() == ["False False", "False False"]


class Serving:
    """A real ``ish-daemon`` of one tree, as the service starts it."""

    def __init__(self, tree: Path, monkeypatch) -> None:
        monkeypatch.setenv("ISH_WATCH_TREES", str(tree))
        self.process = subprocess.Popen(
            bootstrap.daemon_command(), stderr=subprocess.PIPE, text=True
        )
        self.status = heartbeat.status_for(tree)

    def wait_for_status(self) -> None:
        """Return once the thread of the status files wrote one."""
        deadline = time.monotonic() + 30
        while not self.status.exists():
            assert time.monotonic() < deadline and self.process.poll() is None

    def end(self) -> tuple[int, str]:
        """Wait until the server and its indexer are gone. Return the exit and the log.

        A process that stays holds the standard error, and the wait then fails.
        """
        _out, log = self.process.communicate(timeout=30)
        return self.process.returncode, log


@posix
class TestTheServer:
    """Its child holds the refresh, so a signal does not wait for one."""

    @pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
    def test_a_signal_while_the_model_embeds_ends_both_processes(
        self, tree: Path, ollama, monkeypatch, signum: signal.Signals
    ) -> None:
        stub = ollama(EMBED_BATCH)
        serving = Serving(tree, monkeypatch)
        assert stub.holding.wait(30)
        serving.wait_for_status()
        serving.process.send_signal(signum)
        assert serving.end() == (0, "")
        assert not serving.status.exists()
        assert stored_files(tree) == EMBED_BATCH

    def test_a_killed_server_takes_its_child_with_it(
        self, indexer: ChildIndexer, tree: Path, ollama, monkeypatch
    ) -> None:
        """The child has nobody to report to, and it holds the lock."""
        stub = ollama(EMBED_BATCH)
        serving = Serving(tree, monkeypatch)
        assert stub.holding.wait(30)
        serving.process.kill()
        assert serving.end() == (-signal.SIGKILL, "")
        stub.release()
        refresh(indexer, tree)
        assert stored_files(tree) == FILES

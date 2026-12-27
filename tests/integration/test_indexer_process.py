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
from typing import ClassVar

import pytest

from ish import bootstrap
from ish.adapters.indexer.process import ChildIndexer
from ish.application.board import Board
from ish.application.index import EMBED_BATCH
from ish.application.keeping import Keeping
from ish.application.ports.daemon import ProblemKind
from ish.application.ports.indexer import IndexerFailed, Job, Owner
from ish.application.progress import READY, REFRESH, Progress
from ish.application.watching import WAITS
from ish.interfaces import heartbeat
from ish.interfaces.python.api import Ish
from tests.kept_paths import at_once
from tests.stub_ollama import StubOllama
from tests.unit.interfaces.daemon.talking import Program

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


def wait_until(done: Callable[[], bool]) -> None:
    """Return once *done* is true. Fail after a time that no slow machine needs."""
    deadline = time.monotonic() + 60
    while not done():
        assert time.monotonic() < deadline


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
                indexer._child.kill()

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


DEADLY = """
import os, signal
from ish.domain.chunk import Chunk

class Deadly:
    language = "deadly"
    suffixes = frozenset({".deadly"})

    def parse(self, path, source):
        if source.startswith("SIG"):
            os.kill(os.getpid(), getattr(signal, source.strip()))
        return [Chunk(path, source, "text", "deadly", source.strip(), 1, 1)]

def parser():
    return Deadly()
"""


@pytest.fixture()
def deadly(tree: Path) -> Path:
    """Read each ``.deadly`` file with a parser that gives its process a signal."""
    parsers = bootstrap.plugin_dir()
    parsers.mkdir(parents=True)
    (parsers / "deadly.py").write_text(DEADLY)
    (tree / "ish.toml").write_text('git = false\ninclude = [".*[.](py|deadly)$"]\n')
    return tree


@posix
class TestAFileThatKillsItsParser:
    def test_the_files_after_it_come_and_its_old_chunks_stay(
        self, indexer: ChildIndexer, deadly: Path, ollama
    ) -> None:
        ollama()
        bad, after = deadly / "n.deadly", deadly / "o.deadly"
        bad.write_text("old")
        now = [1000.0]
        board = Board()
        started = time.time() - now[0]
        keeping = Keeping(
            [indexer],
            board,
            bootstrap.build_watch_list(),
            clock=lambda: now[0],
            wall=lambda: started + now[0],
            start=at_once,
        )
        keeping.keep([deadly])

        def rounds() -> set[str]:
            while keeping.turn():
                pass
            with Ish(deadly) as ish:
                # Read what is stored. A refresh here would end the test itself.
                ish.refresh_pending()
                found = ish.chunks()
            return {chunk.symbol for chunk in found if chunk.language == "deadly"}

        assert rounds() == {"old"}
        bad.write_text("SIGKILL")
        after.write_text("after")
        for wait in (60, WAITS[0]):
            now[0] += wait
            assert rounds() == {"old"}
            assert board.states()[0].problem is not None
        now[0] += WAITS[1]
        assert rounds() == {"old", "after"}
        assert board.states()[0].problem is None
        bad.write_text("correct")
        now[0] += 60
        assert rounds() == {"correct", "after"}


class Serving:
    """A real ``ish-daemon`` of some trees, as the service starts it.

    With *at_once*, it waits for no time before it starts its second child.
    """

    started: ClassVar[list[subprocess.Popen[str]]] = []

    AT_ONCE = (
        "from ish.application import slots\n"
        "slots.SECOND_SECONDS = 0\n"
        "from ish.interfaces import daemon\n"
        "raise SystemExit(daemon.main([]))\n"
    )

    def __init__(self, *trees: Path, monkeypatch, at_once: bool = False) -> None:
        monkeypatch.setenv("ISH_WATCH_TREES", ",".join(map(str, trees)))
        words = [sys.executable, "-c", self.AT_ONCE]
        self.process = subprocess.Popen(
            words if at_once else bootstrap.daemon_command(),
            stderr=subprocess.PIPE,
            text=True,
        )
        self.started.append(self.process)
        tree = trees[0]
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

    @pytest.fixture(autouse=True)
    def _runs(self, short_runtime_dir: Path) -> Iterator[None]:
        """Give each server a socket, and leave none after a test that fails."""
        yield
        for process in Serving.started:
            if process.poll() is None:
                process.kill()
                process.wait(30)
        Serving.started.clear()

    @pytest.mark.parametrize("end", ["SIGTERM", "stop"])
    def test_each_program_hears_the_end_in_a_long_batch(
        self, tree: Path, ollama, monkeypatch, end: str
    ) -> None:
        """One program reads nothing, and it holds neither the end nor the others."""
        stub = ollama(EMBED_BATCH)
        serving = Serving(tree, monkeypatch=monkeypatch)
        assert stub.holding.wait(30)
        wait_until(lambda: bootstrap.read_daemon() is not None)
        record = bootstrap.read_daemon()
        assert record is not None
        programs = [
            Program(bootstrap.build_channel(record.address)) for _one in range(3)
        ]
        for program in programs:
            program.ask("initialize", {})
        silent, listens, asks = programs
        # The reply is longer than the room between two processes.
        silent.start("status", trees=[f"/p/{number}" for number in range(4000)])
        began = time.monotonic()
        if end == "stop":
            assert asks.call("stop", reason="update") == {}
        else:
            serving.process.send_signal(signal.SIGTERM)
        reason = "update" if end == "stop" else "asked"
        assert listens.rest()[-1]["params"] == {"reason": reason}
        code, log = serving.end()
        if end == "stop":
            # The service then starts the version that the update brings.
            assert code == 75
            assert log.count("\n") == 1 and "another version of ish" in log
        else:
            assert (code, log) == (0, "")
        assert time.monotonic() - began < 7
        assert bootstrap.read_daemon() is None
        for program in programs:
            program.channel.close()

    @pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
    def test_a_signal_while_the_model_embeds_ends_both_processes(
        self, tree: Path, ollama, monkeypatch, signum: signal.Signals
    ) -> None:
        stub = ollama(EMBED_BATCH)
        serving = Serving(tree, monkeypatch=monkeypatch)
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
        serving = Serving(tree, monkeypatch=monkeypatch)
        assert stub.holding.wait(30)
        serving.process.kill()
        assert serving.end() == (-signal.SIGKILL, "")
        stub.release()
        refresh(indexer, tree)
        assert stored_files(tree) == FILES

    @pytest.fixture()
    def other(self, tree: Path) -> Path:
        other = tree.parent / "other"
        other.mkdir()
        (other / "ish.toml").write_text((tree / "ish.toml").read_text())
        (other / "o.py").write_text("def other():\n    pass\n")
        return other

    @pytest.mark.parametrize("name", ["SIGTERM", "SIGKILL"])
    def test_the_end_of_the_server_ends_both_of_its_children(
        self, tree: Path, other: Path, ollama, monkeypatch, name: str
    ) -> None:
        stub = ollama(0)
        serving = Serving(tree, other, monkeypatch=monkeypatch, at_once=True)
        wait_until(lambda: any("other" in text for text in stub.asked))
        wait_until(lambda: any("name_0" in text for text in stub.asked))
        serving.process.send_signal(signal.Signals[name])
        assert serving.end() == (0 if name == "SIGTERM" else -signal.SIGKILL, "")

    def test_a_child_that_hangs_ends_too(
        self, deadly: Path, other: Path, ollama, monkeypatch
    ) -> None:
        """A child that is stopped reads no input, and only a kill ends it."""
        ollama()
        (deadly / "n.deadly").write_text("SIGSTOP")
        serving = Serving(deadly, other, monkeypatch=monkeypatch, at_once=True)
        # The other tree gets its index while the first child hangs.
        wait_until(lambda: stored_files(other) == 1)
        serving.process.terminate()
        assert serving.end() == (0, "")

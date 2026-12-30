"""Test the program that refreshes one index at a time for the ish daemon.

The program runs in the process of the test, on pipes. The tests under
``tests/integration`` run it as a process.
"""

import json
import logging
import os
import runpy
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from ish import bootstrap
from ish.adapters.embedder import ollama
from ish.adapters.embedder._turn import Turn
from ish.adapters.vector_store.sqlite._lock import writing
from ish.application.ports import indexer as lines
from ish.application.ports.embedder import ModelUnavailable
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.indexer import Attempt, Indexer, IndexerStopped, Job, Owner
from ish.application.progress import EMBED, FAILED, HELD, READ, Progress
from ish.application.search import WARM_QUERY
from ish.domain.stamp import FileStamp
from ish.interfaces import indexer
from ish.interfaces.indexer import InProcess
from ish.interfaces.python.api import Ish
from ish.runtime import runtime_dir
from ish.settings import Settings, load_settings, user_config_path
from tests.unit.interfaces.daemon.stub import StubEmbedder

SECRET = "hunter2"


@pytest.fixture()
def tree(tmp_path: Path, monkeypatch) -> Path:
    """A tree of one file, and an embedder that needs no model."""
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.py").write_text("def a():\n    pass\n")
    return tree


@pytest.fixture(autouse=True)
def log_again() -> Iterator[None]:
    """Put the handlers and the level of the log back."""
    logger = logging.getLogger("ish")
    before = logger.handlers[:], logger.level, logger.propagate
    yield
    logger.handlers[:], logger.level, logger.propagate = before


def plan(tree: Path) -> lines.Line:
    return lines.plan_request(tree, create=True, watched=False)


def refresh(tree: Path) -> lines.Line:
    return lines.job_request(Job(Owner(tree), create=True))


class Child:
    """The program with pipes in place of its standard streams."""

    def __init__(self) -> None:
        self.given, self._ask = os.pipe()
        self._said, self.taken = os.pipe()
        self.errors_read, self.errors = os.pipe()

    def ask(self, *requests: lines.Line) -> None:
        for request in requests:
            os.write(self._ask, json.dumps(request).encode() + b"\n")

    def close(self) -> None:
        os.close(self._ask)

    def run(self, *words: str) -> tuple[int, list[dict[str, Any]]]:
        """Run the program to its end. Return its exit code and its events."""
        code = indexer.main(list(words), (self.given, self.taken, self.errors))
        for descriptor in (self.given, self.taken, self.errors):
            os.close(descriptor)
        # The program ends without the copy that it made, as a process does.
        for handler in logging.getLogger("ish").handlers:
            if isinstance(handler, indexer._Sender):
                os.close(handler._descriptor)
        with open(self._said, "rb") as said:
            return code, [json.loads(line) for line in said]


@pytest.fixture()
def child() -> Child:
    return Child()


def take(monkeypatch, count: int) -> None:
    """Let the program take *count* requests, and leave at the next one.

    The end of the input can interrupt the last request, so a test keeps the
    input open.
    """
    checks = iter([False] * count + [True])
    monkeypatch.setattr(InProcess, "outdated", lambda self: next(checks))


def answers(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event for event in events if "leaves" in event]


class TestTheProgram:
    def test_it_plans_and_it_refreshes_and_then_it_leaves(
        self, child: Child, tree: Path
    ) -> None:
        """The refresh wrote the index, so no other request gets an answer."""
        child.ask(plan(tree), refresh(tree), refresh(tree))
        code, events = child.run()
        assert code == 0
        planned, refreshed = answers(events)
        made = lines.plan_of(planned)
        assert made is not None and [owner.tree for owner in made.owners] == [tree]
        assert planned["leaves"] is False
        assert refreshed == {"leaves": True}
        steps = [lines.step_of(event) for event in events if "step" in event]
        assert steps[-1].stage == EMBED
        child.close()

    def test_it_stays_after_a_refresh_with_no_change(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        InProcess().refresh(Job(Owner(tree), create=True), lambda _step: None)
        take(monkeypatch, 2)
        child.ask(refresh(tree), refresh(tree), refresh(tree))
        code, events = child.run()
        child.close()
        assert code == 0
        assert answers(events) == [{"leaves": False}, {"leaves": False}]

    @pytest.mark.parametrize("reindex", [False, True])
    def test_it_reads_each_file_again_only_for_a_reindex(
        self, tree: Path, reindex: bool
    ) -> None:
        steps: list[Progress] = []
        made = InProcess()
        made.refresh(Job(Owner(tree), create=True), lambda _step: None)
        made.refresh(Job(Owner(tree), reindex=reindex), steps.append)
        assert [step.total for step in steps if step.stage == READ][-1:] == [1] * (
            reindex
        )

    def test_it_leaves_when_no_request_comes(self, child: Child, monkeypatch) -> None:
        monkeypatch.setattr(indexer, "IDLE_SECONDS", 0.001)
        assert child.run() == (0, [])
        child.close()

    @pytest.mark.parametrize("what", ["ish", "extension"])
    def test_it_takes_no_request_when_the_disk_holds_another_program(
        self, child: Child, tree: Path, monkeypatch, what: str
    ) -> None:
        """The answer of an old program would divide the files another way."""
        if what == "ish":
            versions = iter(["1.0.0", "1.0.1"])
            monkeypatch.setattr(indexer, "version", lambda: next(versions))
        else:
            monkeypatch.setattr(bootstrap, "extensions_outdated", lambda: True)
        child.ask(plan(tree))
        assert child.run() == (0, [])
        child.close()

    def test_an_interrupt_ends_it(self, child: Child, tree: Path, monkeypatch) -> None:
        def interrupted(*_args, **_options) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(InProcess, "refresh", interrupted)
        child.ask(refresh(tree))
        assert child.run() == (1, [])
        child.close()

    def test_no_other_code_gets_its_streams(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        """A library that prints would break a line, and a child could read one."""

        def noisy(*_args, **_options) -> None:
            os.write(child.taken, b"a word of a library\n")
            assert os.read(child.given, 10) == b""
            return None

        monkeypatch.setattr(InProcess, "plan", noisy)
        take(monkeypatch, 1)
        child.ask(plan(tree), plan(tree))
        assert child.run()[1] == [{"plan": None, "leaves": False}]
        assert os.read(child.errors_read, 100) == b"a word of a library\n"
        child.close()

    def test_it_ends_when_nobody_reads_its_events(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        os.close(child._said)
        take(monkeypatch, 1)
        child.ask(plan(tree), plan(tree))
        assert indexer.main([], (child.given, child.taken, child.errors)) == 0
        child.close()

    def test_python_runs_it_as_a_module(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(sys, "argv", ["indexer", "--help"])
        monkeypatch.delitem(sys.modules, bootstrap.INDEXER)
        with pytest.raises(SystemExit) as left:
            runpy.run_module(bootstrap.INDEXER, run_name="__main__")
        assert left.value.code == 0
        assert "for the ish daemon" in capsys.readouterr().out


class TestTheParses:
    """A parser of C code can end the process, and then only a name is left."""

    def parses(self, child: Child, tree: Path, monkeypatch, **more) -> list[Any]:
        """Refresh *tree*. Return each parse that the program tells of."""
        (tree / "b.py").write_text("def b():\n    pass\n")
        take(monkeypatch, 1)
        job = Job(Owner(tree), create=True, **more)
        child.ask(lines.job_request(job), plan(tree))
        _code, events = child.run()
        child.close()
        return [lines.parse_of(event) for event in events if "parse" in event]

    def test_it_names_none_unless_the_job_asks(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        assert self.parses(child, tree, monkeypatch) == []

    def test_it_names_each_one_before_it_and_ends_it_after(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        told = self.parses(child, tree, monkeypatch, names=True)
        assert [parse and parse.path.name for parse in told] == [
            "a.py",
            None,
            "b.py",
            None,
        ]
        assert told[0].chunking == bootstrap.chunking_stamp(Settings())

    def test_it_reads_no_file_that_the_job_leaves(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        state = (tree / "a.py").stat()
        bad = Attempt(
            tree / "a.py",
            FileStamp(state.st_mtime_ns, state.st_size),
            bootstrap.chunking_stamp(Settings()),
        )
        told = self.parses(child, tree, monkeypatch, names=True, leave=(bad,))
        assert [parse and parse.path.name for parse in told] == ["b.py", None]


class TestAFailure:
    """A problem has a kind and facts, and no text that ish did not write."""

    def failed(self, child: Child, tree: Path, monkeypatch, exc: Exception) -> str:
        def fails(*_args, **_options) -> None:
            try:
                raise OSError(f"the cause has {SECRET}")
            except OSError as cause:
                logging.getLogger("ish.test").warning("It broke", exc_info=True)
                raise exc from cause

        monkeypatch.setattr(bootstrap, "refresh_index", fails)
        child.ask(refresh(tree))
        code, events = child.run("-vvv")
        child.close()
        assert code == 0
        (answer,) = answers(events)
        assert answer["leaves"] is True
        assert {"log": [30, "ish.test", "It broke"]} in events
        text = json.dumps(events)
        assert SECRET not in text
        assert "Traceback" not in text
        return answer["problem"]

    def test_an_error_leaves_its_text_and_its_traceback_out(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        exc = ValueError(f"a password is {SECRET}")
        assert self.failed(child, tree, monkeypatch, exc) == "other"

    def test_a_config_that_nobody_can_read_is_a_problem_of_the_config(
        self, child: Child, tree: Path, monkeypatch
    ) -> None:
        exc = indexer.ConfigError("The file is no TOML.")
        assert self.failed(child, tree, monkeypatch, exc) == "config"

    @pytest.mark.parametrize("asks", [plan, refresh])
    def test_a_wrong_source_says_what_to_correct(
        self, child: Child, tree: Path, asks: Callable[[Path], lines.Line]
    ) -> None:
        """The type and the place of the error help nobody with a config file."""
        config = user_config_path()
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(f'sources = ["lib = https://b:{SECRET}@host.example/x"]\n')
        child.ask(asks(tree))
        _code, events = child.run()
        child.close()
        (answer,) = answers(events)
        assert answer["problem"] == "config"
        text = json.dumps(events)
        assert "'lib' has a password in its URL. Remove it" in text
        assert SECRET not in text

    def test_a_config_that_breaks_before_the_model_loads_says_why(
        self, tree: Path, monkeypatch, caplog
    ) -> None:
        def broken(_settings, **_named) -> None:
            raise indexer.ConfigError("The file is no TOML.")

        made = InProcess()
        made.refresh(Job(Owner(tree), create=True), lambda _step: None)
        monkeypatch.setattr(bootstrap, "build_embedder", broken)
        with caplog.at_level(logging.INFO, "ish"):
            made._warm(tree)
        assert "Cannot warm the backend: The file is no TOML." in caplog.text


class TestAModelThatStaysLoaded:
    """Each tree asks for its model in each round, and most of them share one."""

    @pytest.fixture()
    def asked(self, monkeypatch) -> list[str]:
        """Return the model of each request that only wakes it."""
        asked: list[str] = []

        def post(_host, _path, payload, **_named):
            if any(WARM_QUERY in text for text in payload["input"]):
                asked.append(payload["model"])
            return {"embeddings": [[1.0, 2.0] for _text in payload["input"]]}

        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", ollama.OllamaEmbedder)
        monkeypatch.setattr(ollama, "post", post)
        return asked

    @staticmethod
    def trees(tmp_path: Path, *models: str, alike: bool = False) -> list[Path]:
        """Make a tree for each of *models*, each with an option of its own.

        With *alike*, the trees of one model have the same settings.
        """
        made = []
        for number, model in enumerate(models):
            tree = tmp_path / f"tree{number}"
            (tree / ".ish").mkdir(parents=True)
            limit = 10 if alike else 10 + number
            text = f'model = "{model}"\nlimit = {limit}\n'
            (tree / ".ish" / "config.toml").write_text(text)
            made.append(tree)
        return made

    @pytest.mark.parametrize("alike", [True, False])
    def test_the_trees_of_one_model_wake_it_each_two_minutes(
        self, tmp_path: Path, asked: list[str], alike: bool
    ) -> None:
        """Ollama unloads it after 5 minutes, and a search then waits for it."""
        now = [1000.0]
        made = InProcess(clock=lambda: now[0])
        trees = self.trees(tmp_path, "one", "one", "one", alike=alike)
        count = []
        for _round in range(9):
            for tree in trees:
                made._warm(tree)
            count.append(len(asked))
            now[0] += 30
        assert count == [1, 1, 1, 1, 2, 2, 2, 2, 3]

    def test_each_model_has_its_own_time(
        self, tmp_path: Path, asked: list[str]
    ) -> None:
        made = InProcess(clock=lambda: 1000.0)
        for tree in self.trees(tmp_path, "one", "two", "one", "two"):
            made._warm(tree)
        assert asked == ["one", "two"]

    def test_a_model_that_gave_no_answer_is_asked_in_the_next_round(
        self, tmp_path: Path, asked: list[str], monkeypatch
    ) -> None:
        def down(*_given, **_named):
            raise OSError("no answer")

        (tree,) = self.trees(tmp_path, "one")
        made = InProcess(clock=lambda: 1000.0)
        with monkeypatch.context() as broken:
            broken.setattr(ollama.OllamaEmbedder, "embed_query", down)
            made._warm(tree)
        assert asked == []
        made._warm(tree)
        assert asked == ["one"]


def test_a_source_gets_a_plan_before_its_first_index(tree: Path) -> None:
    """Its directory comes with the index, so the disk does not know it yet."""
    config = user_config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('sources = ["lib = https://host.invalid/x"]\n')
    (root,) = bootstrap.source_roots(load_settings(projects=False))
    made = InProcess().plan(root, create=True)
    assert made is not None and [owner.tree for owner in made.owners] == [root]
    assert not root.exists()
    assert InProcess().plan(root.with_name("other"), create=True) is None


def event(*, happened: bool) -> threading.Event:
    made = threading.Event()
    if happened:
        made.set()
    return made


class TestTheEndOfTheInput:
    """The program that asked is gone, so nobody hears of the refresh."""

    def did(self, working: threading.Event, done: threading.Event) -> list[str]:
        """Return what the thread does when the input ends."""
        did: list[str] = []
        given, ask = os.pipe()
        requests = indexer._Requests(
            given,
            interrupt=lambda: did.append("interrupt"),
            leave=lambda code: did.append(f"leave {code}"),
        )
        requests.working, requests.done = working, done
        os.close(ask)
        requests.thread.join(30)
        assert requests.next(0) is None
        return did

    def test_it_interrupts_a_refresh(self) -> None:
        did = self.did(event(happened=True), event(happened=True))
        assert did == ["interrupt"]

    def test_it_waits_for_an_idle_program_to_leave(self) -> None:
        assert self.did(event(happened=False), event(happened=True)) == []

    def test_it_ends_a_refresh_that_starts_late_and_goes_on(self, monkeypatch) -> None:
        """The program can take a request after its input closed."""
        waits: list[float] = []
        working = event(happened=False)

        class Never(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                waits.append(timeout or 0)
                working.set()
                return False

        monkeypatch.setattr(indexer, "GRACE_SECONDS", 2)
        assert self.did(working, Never()) == ["interrupt", "leave 1"]
        assert waits == [1, 1]


class TestInProcess:
    def test_it_ends_at_a_step_when_the_caller_wants_no_more(self, tree: Path) -> None:
        job = Job(Owner(tree), create=True)
        with pytest.raises(IndexerStopped):
            InProcess().refresh(job, lambda _step: None, lambda: True)

    def test_it_is_an_indexer(self) -> None:
        made = InProcess()
        assert isinstance(made, Indexer)
        made.stop()

    def test_a_tree_that_it_leaves_out_is_a_step(self, tree: Path) -> None:
        (tree / ".ish").mkdir()
        (tree / ".ish" / "config.toml").write_text("max_chunks = [\n")
        steps: list[Progress] = []
        made = InProcess()
        made.refresh(Job(Owner(tree), create=True), steps.append)
        assert steps[-1].left_out
        assert made.changed is False

    def test_a_folder_that_does_not_open_stops_its_own_index_alone(
        self, tree: Path
    ) -> None:
        inner = tree / "closed" / "inner"
        (inner / ".ish").mkdir(parents=True)
        (inner / ".ish" / "config.toml").write_text("refresh_seconds = 9\n")
        (inner / "b.py").write_text("def b():\n    pass\n")
        made = InProcess()
        for path in (inner, tree):
            made.refresh(Job(Owner(path), create=True), lambda _step: None)
        inner.parent.chmod(0o000)
        try:
            for path, trees in ((tree, {tree, inner}), (inner, {inner})):
                found = made.plan(path, create=True, watched=True)
                assert found is not None
                assert {owner.tree for owner in found.owners} == trees
            made.refresh(Job(Owner(tree)), lambda _step: None)
            steps: list[Progress] = []
            made.refresh(Job(Owner(inner)), steps.append)
            assert "Cannot read" in steps[-1].left[inner]
        finally:
            inner.parent.chmod(0o700)

    def test_a_config_that_does_not_open_is_a_config(self, tree: Path) -> None:
        """A folder with a config is a tree, not only a folder of indexes."""
        inner = tree / "inner"
        inner.mkdir()
        InProcess().refresh(Job(Owner(inner), create=True), lambda _step: None)
        config = tree / ".ish"
        config.mkdir()
        config.chmod(0o000)
        try:
            found = InProcess().plan(tree, create=True, watched=True)
        finally:
            config.chmod(0o700)
        assert found is not None
        assert {owner.tree for owner in found.owners} == {tree, inner}

    def test_it_passes_an_index_by_that_another_program_writes(
        self, tree: Path
    ) -> None:
        InProcess().refresh(Job(Owner(tree), create=True), lambda _step: None)
        index = bootstrap.catalog(Settings()).path_for(tree)
        stages: list[str] = []
        with writing(index, tree):
            InProcess().refresh(
                Job(Owner(tree)), lambda progress: stages.append(progress.stage)
            )
        assert stages[-1] == HELD

    def test_a_plan_says_what_a_keeper_must_know(self, tree: Path, monkeypatch) -> None:
        """The program that asks reads no file of a tree itself."""
        (tree / "ish.toml").write_text("refresh_seconds = 7\n")
        inner = tree / "inner"
        (inner / ".ish").mkdir(parents=True)
        (inner / ".ish" / "config.toml").write_text("refresh_seconds = 9\n")
        (inner / "b.py").write_text("def b():\n    pass\n")
        made = InProcess()
        beside = tree.parent / "beside"
        beside.mkdir()
        for path in (inner, tree, beside):
            made.refresh(Job(Owner(path), create=True), lambda _step: None)
        monkeypatch.setattr(
            bootstrap, "repository_identity", lambda root: (tree / ".git", root)
        )
        found = made.plan(tree / "inner" / "..", create=True)
        assert found is not None
        assert (found.tree, found.identity) == (tree, (tree / ".git", tree))
        assert found.interval == 7.0
        assert {owner.tree: owner.interval for owner in found.owners} == {
            tree: 7.0,
            inner: 9.0,
        }
        assert all(owner.checked is not None for owner in found.owners)

    def test_a_plan_gives_no_check_of_an_index_whose_file_is_gone(
        self, tree: Path
    ) -> None:
        """The daemon took it for an index that is there, and never built it again."""
        InProcess().refresh(Job(Owner(tree), create=True), lambda _step: None)
        bootstrap.catalog(Settings()).path_for(tree).unlink()
        found = InProcess().plan(tree, create=True)
        assert found is not None
        assert [(owner.tree, owner.checked) for owner in found.owners] == [(tree, None)]

    def test_a_path_that_is_no_directory_has_no_plan(self, tree: Path) -> None:
        assert InProcess().plan(tree / "a.py", create=True, watched=True) is None
        assert InProcess().plan(tree / "gone", create=True) is None

    def test_a_file_that_a_program_names_is_a_tree(self, tree: Path) -> None:
        """``ish index FILE`` builds an index, and a path of the list is a folder."""
        path, made = tree / "a.py", InProcess()
        found = made.plan(path, create=True)
        assert found is not None
        assert [owner.tree for owner in found.owners] == [path]
        made.refresh(Job(*found.owners, create=True), lambda _step: None)
        with Ish(path) as ish:
            assert ish.held() == 1

    @pytest.mark.parametrize(
        ("asks", "whole"),
        [
            ({"create": True}, True),
            ({"create": True, "watched": True}, False),
            ({}, False),
        ],
        ids=["index", "list", "use"],
    )
    def test_a_folder_that_a_program_names_gets_an_index_of_its_own(
        self, tree: Path, asks: dict[str, bool], whole: bool
    ) -> None:
        """A path of the list keeps the index below it, and gets none."""
        InProcess().refresh(Job(Owner(tree), create=True), lambda _step: None)
        found = InProcess().plan(tree.parent, **asks)
        assert found is not None
        assert (tree.parent in {owner.tree for owner in found.owners}) is whole

    def test_a_tree_that_went_after_its_plan_keeps_its_chunks(self, tree: Path) -> None:
        """The refresh read it as a tree with no file."""
        InProcess().refresh(Job(Owner(tree), create=True), lambda _step: None)
        tree.rename(tree.parent / "away")
        steps: list[Progress] = []
        InProcess().refresh(Job(Owner(tree), create=True), steps.append)
        assert steps[-1].stage == FAILED
        (tree.parent / "away").rename(tree)
        with Ish(tree) as ish:
            assert ish.held() == 1

    def test_it_asks_git_nothing_that_the_plan_knows(
        self, tree: Path, monkeypatch
    ) -> None:
        """Each round of an idle tree would pay for one more process of git."""
        subprocess.run(["git", "init", "-q", str(tree)], check=True)
        InProcess().refresh(Job(Owner(tree), create=True), lambda _step: None)
        found = InProcess().plan(tree)
        assert found is not None
        (owner,) = found.owners
        asked: list[Path] = []
        monkeypatch.setattr(bootstrap, "repository_identity", asked.append)
        InProcess().refresh(Job(owner), lambda _step: None)
        assert asked == []

    def test_a_first_vector_is_a_change_before_the_model_loads(
        self, tree: Path
    ) -> None:
        """A model that runs in this process loads numpy with its threads."""
        made = InProcess()
        changed: dict[str, bool] = {}
        made.refresh(
            Job(Owner(tree), create=True),
            lambda step: changed.update({step.stage: made.changed}),
        )
        assert (changed[READ], changed[EMBED]) == (False, True)

    def test_a_file_that_is_gone_is_a_change(self, tree: Path) -> None:
        """Such a refresh embeds nothing, and it loads the matrix."""
        (tree / "b.py").write_text("def b():\n    pass\n")
        InProcess().refresh(Job(Owner(tree), create=True), lambda _step: None)
        (tree / "b.py").unlink()
        made = InProcess()
        stages: list[str] = []
        made.refresh(Job(Owner(tree)), lambda step: stages.append(step.stage))
        assert EMBED not in stages
        assert made.changed

    def test_it_loads_a_model_once(self, tree: Path) -> None:
        made = InProcess()
        job = Job(Owner(tree), create=True, warm=tree)
        made.refresh(job, lambda _step: None)
        warm = made._embedder
        assert warm is not None
        made.refresh(job, lambda _step: None)
        assert made._embedder is warm

    @pytest.mark.parametrize("error", [ModelUnavailable, FileSourceError])
    def test_an_index_that_fails_does_not_stop_the_warm_model_of_its_path(
        self, tree: Path, monkeypatch, error: type[Exception]
    ) -> None:
        """The next index of the path has a model that works, and gets no warm job."""

        def fails(*_given, **_named) -> None:
            raise error("no answer")

        monkeypatch.setattr(bootstrap, "refresh_index", fails)
        warmed: list[Path] = []
        made = InProcess()
        monkeypatch.setattr(made, "_warm", warmed.append)
        with pytest.raises(error):
            made.refresh(Job(Owner(tree)), lambda _step: None)
        assert warmed == []
        with pytest.raises(error):
            made.refresh(Job(Owner(tree), warm=tree), lambda _step: None)
        assert warmed == [tree]

    def test_a_model_that_stays_loaded_holds_back_no_index_run(
        self, tree: Path, monkeypatch
    ) -> None:
        """Each next ``ish index`` waited 2 s for a person who was not there."""
        asked: list[str] = []

        def post(_host, _path, payload, **_named):
            asked.extend(payload["input"])
            return {"embeddings": [[1.0, 2.0] for _text in payload["input"]]}

        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", ollama.OllamaEmbedder)
        monkeypatch.setattr(ollama, "post", post)
        job = Job(Owner(tree), create=True, warm=tree)
        InProcess().refresh(job, lambda _step: None)
        assert [WARM_QUERY in text for text in asked] == [False, True]
        turn = Turn.shared(runtime_dir())
        assert not turn.held()
        # A query that a person waits for does hold it back.
        bootstrap.build_embedder(Settings()).embed_query("where")
        assert turn.held()

    def test_the_real_indexer_starts_nothing_before_a_request(
        self, build_indexer
    ) -> None:
        made = build_indexer(1)
        assert made._command == bootstrap.indexer_command(1)
        assert made._child is None


@pytest.mark.parametrize("line", [[], ["--for-a-file"]])
def test_a_log_in_a_file_gets_no_text_of_an_error(
    child: Child, tree: Path, monkeypatch, line: list[str]
) -> None:
    def warns(*_given) -> tuple[None, None]:
        logging.getLogger("ish").warning("Cannot ask git: %s", ValueError("hunter2"))
        return None, None

    monkeypatch.setattr(indexer.bootstrap, "repository_identity", warns)
    take(monkeypatch, 1)
    child.ask(plan(tree), plan(tree))
    _code, events = child.run(*line)
    child.close()
    said = json.dumps(events)
    assert "Cannot ask git: " in said
    assert ("hunter2" in said) is not bool(line)


def test_each_line_is_whole_when_two_threads_write() -> None:
    said, taken = os.pipe()
    sender = indexer._Sender(taken)
    both = [
        threading.Thread(target=lambda: [sender.send({"n": "x" * 500})] * 20)
        for _thread in range(2)
    ]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join()
    os.close(taken)
    with open(said, "rb") as lines_said:
        assert {json.loads(line)["n"] for line in lines_said} == {"x" * 500}

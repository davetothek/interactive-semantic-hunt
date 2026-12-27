"""Test ish-serve, the process that keeps the index of a tree current."""

import logging
import os
import shutil
import threading
import time
from contextlib import nullcontext
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.vector_store.sqlite._lock import lock_file
from ish.application.ports.indexer import Owner
from ish.application.progress import EMBED, FAILED, HELD, LEFT, READ, Progress
from ish.application.search import WARM_QUERY
from ish.interfaces import daemon, heartbeat, signals
from ish.interfaces.daemon import Keeper
from ish.interfaces.gui.trees import signature
from ish.interfaces.indexer import InProcess
from ish.interfaces.mcp.server import IshTools
from ish.settings import Settings, load_settings


class StubEmbedder:
    """Embed by length, so nothing here needs a model."""

    model_name = "stub"

    @classmethod
    def from_option(
        cls, model: str, context_tokens=None, pull=False, runtime=None
    ) -> "StubEmbedder":
        return cls()

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


def until(ready, seconds: float = 5.0) -> bool:
    """Wait for *ready* to hold, and say whether it did in time."""
    deadline = time.monotonic() + seconds
    while not ready() and time.monotonic() < deadline:
        time.sleep(0.01)
    return ready()


@pytest.fixture()
def tree(tmp_path_factory, monkeypatch) -> Path:
    """A small tree to keep current, with nothing written outside it."""
    tree = tmp_path_factory.mktemp("tree")
    (tree / "app.py").write_text("def load_config():\n    return {}\n")
    monkeypatch.chdir(tree)
    monkeypatch.setenv("ISH_NO_CACHE", "true")
    monkeypatch.setenv("ISH_GIT", "false")
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)
    return tree


@pytest.fixture()
def keeper(tree: Path):
    """A keeper that refreshes only when asked."""
    made = Keeper(
        Settings(no_cache=True, git=False, refresh_seconds=0), tree, InProcess()
    )
    yield made
    made.close()


def fake_refresh(monkeypatch, refresh) -> None:
    """Make each round plan its tree alone, and call *refresh* for the index.

    *refresh* gets the tree and, by name, what the server asked for.
    """
    asked: dict[str, bool] = {}

    def plan(self, path, **asks):
        asked.update(asks)
        return [Owner(path)]

    def visit(self, job, on_step) -> None:
        refresh(job.owner.tree, on_progress=on_step, wait=job.wait, **asked)

    monkeypatch.setattr(InProcess, "plan", plan)
    monkeypatch.setattr(InProcess, "refresh", visit)


def _quick(monkeypatch) -> None:
    """Make the keeper look for a nudge often, so a test waits for nothing."""
    monkeypatch.setattr(daemon, "NUDGE_SECONDS", 0.01)


class TestTheStatusFile:
    """Verify the file a client reads to know the server is alive."""

    def test_starting_claims_the_tree_and_a_refresh_stamps_it(
        self, keeper: Keeper, tree: Path
    ) -> None:
        keeper.start()
        status = heartbeat.read(keeper.status_path)
        assert status is not None
        assert status.tree == tree
        assert status.pid == os.getpid()
        assert status.refresh_seconds == 0.0
        assert status.refreshing is None
        assert status.last_finished is None

        keeper.refresh()
        after = heartbeat.read(keeper.status_path)
        assert after is not None
        assert after.refreshing is None
        assert after.last_finished is not None
        assert after.updated >= status.updated

    def test_the_status_says_what_the_refresh_is_doing(
        self, keeper: Keeper, tree: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(daemon, "WRITE_SECONDS", 0.0)
        seen: list[heartbeat.Status | None] = []

        def talky(root, on_progress=None, **kwargs):
            on_progress(Progress(READ, 3, 9).within(root, 1, 1))
            seen.append(heartbeat.read(keeper.status_path))
            return [root]

        fake_refresh(monkeypatch, talky)
        keeper.refresh()
        (status,) = seen
        assert status is not None
        assert status.refreshing == (
            f"Refreshing 1 of 1: {tree.name}, Reading 3 of 9 files"
        )
        # The same step as numbers, so a client reads no text for a bar.
        assert (status.stage, status.done, status.total, status.step_tree) == (
            READ,
            3,
            9,
            tree,
        )
        after = heartbeat.read(keeper.status_path)
        assert after is not None
        assert (after.stage, after.done, after.total) == (None, 0, 0)

    def test_writes_while_progress_comes_in_are_bounded(
        self, keeper: Keeper, monkeypatch
    ) -> None:
        """Embedding reports every batch, and the file is not written for each."""
        written: list[str | None] = []
        monkeypatch.setattr(
            heartbeat, "write", lambda path, status: written.append(status.refreshing)
        )

        def talky(root, on_progress=None, **kwargs):
            for done in range(0, 80, 8):
                on_progress(Progress(EMBED, done, 80))
            return [root]

        fake_refresh(monkeypatch, talky)
        keeper.refresh()
        assert written == ["starting", None]

    def test_the_beat_writes_while_nothing_changes(
        self, keeper: Keeper, monkeypatch
    ) -> None:
        """A long batch reports nothing, and the server must not read as dead."""
        monkeypatch.setattr(heartbeat, "BEAT_SECONDS", 0.01)
        keeper.start()
        first = heartbeat.read(keeper.status_path)
        assert first is not None

        def beaten() -> bool:
            status = heartbeat.read(keeper.status_path)
            return status is not None and status.updated > first.updated

        assert until(beaten)

    def test_a_status_that_cannot_be_written_is_reported(
        self, keeper: Keeper, monkeypatch, caplog
    ) -> None:
        def refused(path, status):
            raise OSError("read-only")

        monkeypatch.setattr(heartbeat, "write", refused)
        with caplog.at_level("WARNING", logger="ish"):
            keeper.write()
        assert "Cannot write the status" in caplog.text

    def test_closing_takes_the_status_away(self, keeper: Keeper) -> None:
        keeper.start()
        assert keeper.status_path.exists()
        keeper.close()
        assert not keeper.status_path.exists()


class TestAnIndexThatTheServerLeaves:
    """A client waited for a server that never wrote the index."""

    @pytest.fixture()
    def rounds(self, monkeypatch) -> list[list[Progress]]:
        """The steps of each round to come."""
        steps: list[list[Progress]] = []

        def refresh(root, on_progress=None, **_options):
            for step in steps.pop(0):
                on_progress(step)
            return []

        fake_refresh(monkeypatch, refresh)
        return steps

    def test_the_status_says_so_at_once(
        self, keeper: Keeper, tree: Path, monkeypatch
    ) -> None:
        """A round of many trees can take hours after it."""
        seen: list[heartbeat.Status | None] = []
        step = Progress(LEFT, left={tree: "why"}).within(tree, 1, 2)

        def refresh(root, on_progress=None, **_options):
            on_progress(Progress(READ))
            on_progress(step)
            seen.append(heartbeat.read(keeper.status_path))
            return []

        monkeypatch.setattr(daemon, "WRITE_SECONDS", 3600.0)
        fake_refresh(monkeypatch, refresh)
        assert keeper.refresh() is False
        (status,) = seen
        assert status is not None and status.left == {tree: "why"}

    def test_it_stays_until_a_round_refreshes_the_index(
        self, keeper: Keeper, tree: Path, rounds
    ) -> None:
        left = Progress(LEFT, left={tree: "why"}).within(tree, 1, 1)
        held = Progress(HELD).within(tree, 1, 1)
        # Another program can hold an index that is still one to leave.
        rounds.extend([[left], [held], []])
        found = []
        for _round in range(3):
            keeper.refresh()
            found.append(dict(keeper.status().left))
        assert found == [{tree: "why"}, {tree: "why"}, {}]

    def test_a_round_that_fails_forgets_nothing(
        self, keeper: Keeper, tree: Path, rounds
    ) -> None:
        rounds.append([Progress(LEFT, left={tree: "why"}).within(tree, 1, 1)])
        keeper.refresh()
        # The next round raises, because it has no steps.
        keeper.refresh()
        assert keeper.status().left == {tree: "why"}

    @pytest.mark.parametrize(("line", "code"), [(["--once"], 1), ([], 0)])
    def test_a_second_server_says_that_the_first_leaves_it(
        self, tree: Path, monkeypatch, capsys, line: list[str], code: int
    ) -> None:
        """It ended with no word, as if the first one kept the tree current."""
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        first = heartbeat.Status(
            tree=tree, pid=os.getpid() + 1, updated=time.time(), left={tree: "why."}
        )
        heartbeat.write(heartbeat.status_for(tree), first)
        assert daemon.main(line) == code
        said = capsys.readouterr().err
        assert f"ish-serve {first.pid} runs for {tree}, and leaves an index" in said
        assert "why. Stop that server, and start this one again." in said
        assert heartbeat.read(heartbeat.status_for(tree)) == first


class TestTheCycle:
    """Verify when the server refreshes."""

    def test_a_nudge_starts_a_refresh(
        self, keeper: Keeper, tree: Path, monkeypatch
    ) -> None:
        _quick(monkeypatch)
        rounds: list[int] = []
        fake_refresh(monkeypatch, lambda *a, **k: rounds.append(1) or [tree])
        thread = threading.Thread(target=keeper.serve_forever, daemon=True)
        thread.start()
        assert until(lambda: len(rounds) == 1)
        heartbeat.nudge(tree)
        assert until(lambda: len(rounds) == 2)
        assert not heartbeat.nudge_for(tree).exists()
        keeper.close()
        thread.join(5)
        assert not thread.is_alive()

    def test_a_refresh_builds_the_index(self, tree: Path, monkeypatch) -> None:
        """ish-serve is a building path, so its refresh asks to create."""
        asked: list[bool] = []
        fake_refresh(
            monkeypatch,
            lambda *a, create=False, **k: asked.append(create) or [tree],
        )
        keeper = Keeper(Settings(no_cache=True, git=False), tree, InProcess())
        try:
            keeper.refresh()
        finally:
            keeper.close()
        assert asked == [True]

    def test_a_tree_is_due_at_start_and_again_on_its_interval(
        self, tree: Path, monkeypatch
    ) -> None:
        now = [0.0]
        fake_refresh(monkeypatch, lambda *a, **k: [tree])
        keeper = Keeper(
            Settings(no_cache=True, git=False, refresh_seconds=10),
            tree,
            InProcess(),
            clock=lambda: now[0],
        )
        try:
            assert keeper.due()
            keeper.refresh()
            now[0] = 9.0
            assert not keeper.due()
            now[0] = 10.0
            assert keeper.due()
        finally:
            keeper.close()

    def test_an_interval_of_zero_waits_for_a_nudge(
        self, keeper: Keeper, tree: Path, monkeypatch
    ) -> None:
        fake_refresh(monkeypatch, lambda *a, **k: [tree])
        keeper.refresh()
        assert not keeper.due()
        heartbeat.nudge(tree)
        assert keeper.due()
        assert not keeper.due()

    def test_a_request_that_met_a_held_index_is_kept(
        self, tree: Path, monkeypatch
    ) -> None:
        """With no interval, the refresh that a person asked for was lost."""
        now = [0.0]
        held = [True]

        def passes(root, on_progress, **_options):
            on_progress(Progress(HELD if held[0] else READ))
            on_progress(Progress(READ))
            return []

        fake_refresh(monkeypatch, passes)
        keeper = Keeper(
            Settings(no_cache=True, git=False, refresh_seconds=0),
            tree,
            InProcess(),
            clock=lambda: now[0],
        )
        try:
            keeper.refresh()
            # The status names no refresh that did not happen.
            assert keeper.status().last_finished is None
            assert not keeper.due()
            now[0] = 1.0
            assert keeper.due()
            keeper.refresh()
            now[0] = 2.0
            assert not keeper.due()
            now[0] = 3.0
            assert keeper.due()
            held[0] = False
            keeper.refresh()
            assert keeper.status().last_finished is not None
            now[0] = 1e9
            assert not keeper.due()
        finally:
            keeper.close()

    def test_an_index_that_does_not_lock_is_no_finished_refresh(
        self, tree: Path, monkeypatch
    ) -> None:
        """A client read a new time of a refresh that did nothing."""
        monkeypatch.delenv("ISH_NO_CACHE")
        settings = Settings(git=False, refresh_seconds=60)
        lock = lock_file(bootstrap.catalog(settings).path_for(tree))
        now = [0.0]
        keeper = Keeper(settings, tree, InProcess(), clock=lambda: now[0])
        try:
            keeper.refresh()
            finished = keeper.status().last_finished
            assert finished is not None
            lock.unlink()
            # A directory opens for no writer, also for root.
            lock.mkdir()
            keeper.refresh()
            status = keeper.status()
            assert (status.last_finished, status.refreshing) == (finished, None)
            # It tries again on its interval, and not after a second.
            now[0] = 59.0
            assert not keeper.due()
            now[0] = 60.0
            assert keeper.due()
            lock.rmdir()
            keeper.refresh()
            again = keeper.status().last_finished
            assert again is not None and again > finished
        finally:
            keeper.close()

    def test_a_round_that_left_a_tree_out_shows_the_change_of_another(
        self, tmp_path: Path, tree: Path, monkeypatch
    ) -> None:
        """Its clients kept the old counts of each tree that it did refresh."""
        monkeypatch.delenv("ISH_NO_CACHE")
        settings = Settings(git=False)
        top = tmp_path / "top"
        held, changed = top / "held", top / "changed"
        for below in (held, changed):
            below.mkdir(parents=True)
            (below / "a.py").write_text("def first():\n    pass\n")
            assert daemon.main(["--once", str(below)]) == 0
        keeper = Keeper(settings, top, InProcess())
        tools = IshTools(settings, changed)
        try:
            assert keeper.refresh()
            before = keeper.status()
            assert "python" in tools.index_status({})
            lock = lock_file(bootstrap.catalog(settings).path_for(held))
            lock.unlink()
            lock.mkdir()
            # The count of chunks stays, so only the status shows the change.
            (changed / "a.py").unlink()
            (changed / "a.md").write_text("# First\n\nText.\n")
            assert not keeper.refresh()
            after = keeper.status()
            assert after.last_finished == before.last_finished
            assert signature(after) != signature(before)
            said = tools.index_status({})
            assert "markdown" in said and "python" not in said
        finally:
            tools.close()
            keeper.close()

    def test_a_stop_ends_the_loop(
        self, keeper: Keeper, tree: Path, monkeypatch
    ) -> None:
        _quick(monkeypatch)
        fake_refresh(monkeypatch, lambda *a, **k: [tree])
        thread = threading.Thread(target=keeper.serve_forever, daemon=True)
        thread.start()
        keeper.close()
        thread.join(5)
        assert not thread.is_alive()

    def test_a_failing_refresh_does_not_end_the_server(
        self, keeper: Keeper, monkeypatch, caplog
    ) -> None:
        def explode(*args, **kwargs):
            raise RuntimeError("disk gone")

        fake_refresh(monkeypatch, explode)
        with caplog.at_level("WARNING", logger="ish"):
            keeper.refresh()
        assert "Cannot refresh" in caplog.text
        status = heartbeat.read(keeper.status_path)
        assert status is not None
        assert status.refreshing is None

    def test_a_refresh_keeps_the_model_warm(self, keeper: Keeper, monkeypatch) -> None:
        """The clients embed their queries, so the server pays the model load."""
        warmed: list[str] = []
        monkeypatch.setattr(
            StubEmbedder,
            "embed_query",
            lambda self, text: warmed.append(text) or [1.0, 1.0],
        )
        keeper.refresh()
        assert WARM_QUERY in warmed

    def test_the_model_of_the_index_stays_warm(self, tree: Path, monkeypatch) -> None:
        """A variable of the shell names no model that an index has."""
        monkeypatch.delenv("ISH_NO_CACHE")
        (tree / "ish.toml").write_text('model = "of-the-tree"\n')
        monkeypatch.setenv("ISH_MODEL", "of-the-shell")
        built: list[str] = []

        def build(settings: Settings) -> StubEmbedder:
            built.append(settings.model)
            return StubEmbedder()

        monkeypatch.setattr(bootstrap, "build_embedder", build)
        keeper = Keeper(load_settings(start=tree), tree, InProcess())
        try:
            assert keeper.refresh()
        finally:
            keeper.close()
        assert built == ["of-the-tree", "of-the-tree"]

    def test_the_model_of_an_index_that_appears_above_is_warmed(
        self, tree: Path, monkeypatch
    ) -> None:
        """A client of the folder then embeds its query with that model."""
        from ish.interfaces.python.api import Ish

        monkeypatch.delenv("ISH_NO_CACHE")
        (tree / "ish.toml").write_text('model = "of-the-tree"\n')
        folder = tree / "sub"
        folder.mkdir()
        (folder / "ish.toml").write_text('model = "of-the-folder"\n')
        warmed: list[str] = []

        def build(settings: Settings) -> StubEmbedder:
            made = StubEmbedder()
            monkeypatch.setattr(
                made,
                "embed_query",
                lambda text: warmed.append(settings.model) or [1.0, 1.0],
            )
            return made

        monkeypatch.setattr(bootstrap, "build_embedder", build)
        keeper = Keeper(load_settings(start=folder), folder, InProcess())
        try:
            keeper.refresh()
            with Ish(tree, federate=False) as above:
                above.index()
            with Ish(folder) as own:
                own.forget_own()
            keeper.refresh()
        finally:
            keeper.close()
        assert warmed == ["of-the-folder", "of-the-tree"]

    def test_a_backend_that_cannot_warm_is_noted(
        self, keeper: Keeper, tree: Path, monkeypatch, caplog
    ) -> None:
        build = bootstrap.build_embedder

        def silent(settings):
            embedder = build(settings)

            def embed_query(_text):
                raise RuntimeError("no daemon")

            embedder.embed_query = embed_query
            return embedder

        monkeypatch.setattr(bootstrap, "build_embedder", silent)
        with caplog.at_level("INFO", logger="ish"):
            assert keeper.refresh()
        assert "Cannot warm" in caplog.text


class TestEntryPoint:
    """Verify the command line of the server."""

    def test_once_refreshes_and_leaves_nothing_behind(
        self, tree: Path, monkeypatch
    ) -> None:
        rounds: list[int] = []
        fake_refresh(monkeypatch, lambda *a, **k: rounds.append(1) or [tree])
        assert daemon.main(["--once"]) == 0
        assert rounds == [1]
        assert not heartbeat.status_for(tree).exists()

    def test_once_waits_for_another_program_and_a_round_does_not(
        self, tree: Path, monkeypatch
    ) -> None:
        """A person asked for that one refresh, and heard of no skip."""
        waits: list[bool] = []
        fake_refresh(monkeypatch, lambda *a, **k: waits.append(k["wait"]) or [])
        assert daemon.main(["--once"]) == 0
        Keeper(Settings(no_cache=True, git=False), tree, InProcess()).refresh()
        assert waits == [True, False]

    @pytest.mark.parametrize("ends", ["left out", "failed"])
    def test_once_fails_when_a_tree_is_not_refreshed(
        self, tree: Path, tmp_path: Path, monkeypatch, ends: str
    ) -> None:
        """A cron job read an exit code of 0, and the other tree still runs."""
        roots: list[Path] = []

        def refresh(root, on_progress, **_options):
            roots.append(root)
            if root != tree:
                return [root]
            if ends == "failed":
                raise RuntimeError("no lock")
            on_progress(Progress(FAILED))
            return []

        fake_refresh(monkeypatch, refresh)
        assert daemon.main(["--once", str(tree), str(tmp_path)]) == 1
        assert roots == [tree, tmp_path]
        assert daemon.main(["--once", str(tmp_path)]) == 0

    def test_a_config_nobody_can_read_stops_no_other_tree(
        self, tree: Path, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """The server ended with a traceback, and refreshed no tree at all."""
        monkeypatch.delenv("ISH_NO_CACHE")
        (tree / "ish.toml").write_text("max_chunks = = 3\n")
        (tmp_path / "one.py").write_text("def one():\n    pass\n")
        other = tmp_path.resolve()
        catalog = bootstrap.catalog(Settings())
        assert daemon.main(["--once", str(tree), str(other)]) == 1
        assert [entry.tree for entry in catalog.entries()] == [other]
        said = f"Cannot refresh {tree}: Cannot parse {tree / 'ish.toml'}: "
        assert capsys.readouterr().err.count(said) == 1

        (tree / "ish.toml").write_text("max_chunks = 3\n")
        assert daemon.main(["--once", str(tree), str(other)]) == 0
        assert {entry.tree for entry in catalog.entries()} == {tree, other}

    def test_a_tree_may_be_named(self, tree: Path, monkeypatch) -> None:
        monkeypatch.chdir(tree.parent)
        roots: list[Path] = []
        fake_refresh(
            monkeypatch,
            lambda root, **k: roots.append(root) or [root],
        )
        assert daemon.main([str(tree), "--once"]) == 0
        assert roots == [tree]

    def test_a_second_server_steps_aside(self, tree: Path, monkeypatch) -> None:
        """Two shells may start a server at once. The second one leaves."""
        rounds: list[int] = []
        fake_refresh(monkeypatch, lambda *a, **k: rounds.append(1) or [tree])
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        first = heartbeat.Status(tree=tree, pid=os.getpid() + 1, updated=time.time())
        heartbeat.write(heartbeat.status_for(tree), first)

        assert daemon.main(["--once"]) == 0
        assert rounds == []
        assert heartbeat.read(heartbeat.status_for(tree)) == first

    @pytest.mark.parametrize("dead", ["stale", "gone"])
    def test_a_dead_server_is_taken_over(self, tree: Path, monkeypatch, dead) -> None:
        rounds: list[int] = []
        fake_refresh(monkeypatch, lambda *a, **k: rounds.append(1) or [tree])
        updated = 0.0 if dead == "stale" else time.time()
        if dead == "gone":
            monkeypatch.setattr(heartbeat, "alive", lambda pid: False)
        heartbeat.write(
            heartbeat.status_for(tree),
            heartbeat.Status(tree=tree, pid=os.getpid() + 1, updated=updated),
        )
        assert daemon.main(["--once"]) == 0
        assert rounds == [1]

    def test_a_missing_tree_is_an_error(self, tree: Path, capsys) -> None:
        assert daemon.main([str(tree / "nowhere")]) == 1
        assert "is not a directory" in capsys.readouterr().err

    def test_a_missing_tree_with_an_escape_sequence(self, tree: Path, capsys) -> None:
        assert daemon.main([str(tree / "odd\x1b[2J\nname")]) == 1
        err = capsys.readouterr().err
        assert err.endswith("odd[2J name is not a directory\n")
        assert "\x1b" not in err and err.count("\n") == 1

    def test_an_interrupt_stops_the_server(self, tree: Path, monkeypatch) -> None:
        def interrupted(self) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(daemon.Ward, "serve_forever", interrupted)
        assert daemon.main([]) == 0
        assert not heartbeat.status_for(tree).exists()

    @pytest.mark.parametrize("again", [False, True])
    def test_the_end_stops_the_indexer_and_takes_the_status_away(
        self, tree: Path, monkeypatch, again: bool
    ) -> None:
        """A second ctrl+c can end the wait for the indexer."""
        stopped: list[bool] = []

        def stop(self) -> None:
            stopped.append(heartbeat.status_for(tree).exists())
            if again:
                raise KeyboardInterrupt

        monkeypatch.setattr(InProcess, "stop", stop)
        with pytest.raises(KeyboardInterrupt) if again else nullcontext():
            daemon.main(["--once"])
        assert stopped == [True]
        assert not heartbeat.status_for(tree).exists()

    def test_a_termination_signal_leaves_like_an_interrupt(self, monkeypatch) -> None:
        # The handler ignores each later SIGTERM. Keep the test process
        # as it was.
        monkeypatch.setattr(signals.signal, "signal", lambda *_args: None)
        with pytest.raises(KeyboardInterrupt):
            signals.exit_on_signal(15, None)

    def test_the_handler_is_installed_on_the_main_thread_only(
        self, tree: Path, monkeypatch
    ) -> None:
        installed: list[object] = []
        monkeypatch.setattr(
            signals.signal,
            "signal",
            lambda signum, handler: installed.append(handler),
        )
        fake_refresh(monkeypatch, lambda *a, **k: [tree])

        assert daemon.main(["--once"]) == 0
        assert installed == [signals.exit_on_signal]

        installed.clear()
        thread = threading.Thread(target=lambda: daemon.main(["--once"]))
        thread.start()
        thread.join(10)
        assert installed == []

    def test_verbose_logs_more(self, tree: Path, monkeypatch) -> None:
        quiet = logging.getLogger("ish").level
        fake_refresh(monkeypatch, lambda *a, **k: [tree])
        assert daemon.main(["-v", "--once"]) == 0
        assert logging.getLogger("ish").level < quiet


class TestSeveralTrees:
    """One server keeps several trees current, one refresh at a time.

    Two servers would wait on each other for the one slot of the
    embedding backend.
    """

    @pytest.fixture()
    def trees(self, tree: Path, tmp_path_factory) -> list[Path]:
        second = tmp_path_factory.mktemp("second")
        (second / "doc.md").write_text("# Title\n")
        return [tree, second]

    def test_each_named_tree_is_refreshed_in_turn(
        self, trees: list[Path], monkeypatch
    ) -> None:
        roots: list[Path] = []
        fake_refresh(
            monkeypatch,
            lambda root, **k: roots.append(root) or [root],
        )
        assert daemon.main([*map(str, trees), "--once"]) == 0
        assert roots == trees

    def test_serve_trees_names_them_when_the_line_does_not(
        self, trees: list[Path], monkeypatch
    ) -> None:
        roots: list[Path] = []
        monkeypatch.setenv("ISH_SERVE_TREES", ",".join(map(str, trees)))
        fake_refresh(
            monkeypatch,
            lambda root, **k: roots.append(root) or [root],
        )
        assert daemon.main(["--once"]) == 0
        assert roots == trees

    def test_a_tree_inside_another_tree_of_this_server_is_kept_once(
        self, trees: list[Path], monkeypatch, capsys
    ) -> None:
        inner = trees[0] / "inner"
        inner.mkdir()
        roots: list[Path] = []
        fake_refresh(
            monkeypatch,
            lambda root, **k: roots.append(root) or [root],
        )
        assert daemon.main([str(trees[0]), str(inner), "--once", "-v"]) == 0
        assert roots == [trees[0]]
        assert f"{inner} is kept with {trees[0]}" in capsys.readouterr().err

    def test_each_tree_of_one_repository_is_kept(
        self, trees: list[Path], monkeypatch
    ) -> None:
        """Subtrees of one repository with no index yet were left to the first."""
        common = trees[0].parent / "main" / ".git"
        monkeypatch.setattr(
            bootstrap, "repository_identity", lambda root: (common, root)
        )
        asked: list[tuple[Path, bool]] = []
        fake_refresh(
            monkeypatch,
            lambda root, **k: asked.append((root, k["checkouts"])) or [root],
        )
        assert daemon.main([*map(str, trees), "--once"]) == 0
        assert asked == [(trees[0], True), (trees[1], False)]

    def test_the_service_never_keeps_the_directory_it_starts_in(
        self, tree: Path, monkeypatch, capsys
    ) -> None:
        """A service with no tree kept the home directory, every file of the user."""
        rounds: list[Path] = []
        monkeypatch.delenv("ISH_SERVE_TREES", raising=False)
        fake_refresh(
            monkeypatch,
            lambda root, **k: rounds.append(root) or [root],
        )
        assert daemon.main(["--service", "--once"]) == 0
        assert rounds == []
        assert "serve_trees names no tree" in capsys.readouterr().err

    def test_the_service_keeps_serve_trees_alone(
        self, trees: list[Path], monkeypatch
    ) -> None:
        roots: list[Path] = []
        monkeypatch.setenv("ISH_SERVE_TREES", str(trees[1]))
        fake_refresh(
            monkeypatch,
            lambda root, **k: roots.append(root) or [root],
        )
        assert daemon.main([str(trees[0]), "--service", "--once"]) == 0
        assert roots == [trees[1]]

    def test_a_missing_tree_of_several_is_an_error(
        self, trees: list[Path], capsys
    ) -> None:
        assert daemon.main([str(trees[0]), str(trees[1] / "gone")]) == 1
        assert "gone is not a directory" in capsys.readouterr().err

    def test_a_ward_drops_a_tree_that_is_gone_and_keeps_the_rest(
        self, trees: list[Path], monkeypatch
    ) -> None:
        _quick(monkeypatch)
        roots: list[Path] = []
        fake_refresh(
            monkeypatch,
            lambda root, **k: roots.append(root) or [root],
        )
        keepers = [
            Keeper(
                Settings(no_cache=True, git=False, refresh_seconds=0), root, InProcess()
            )
            for root in trees
        ]
        for keeper in keepers:
            keeper.start()
        ward = daemon.Ward(keepers)
        thread = threading.Thread(target=ward.serve_forever, daemon=True)
        thread.start()
        try:
            assert until(lambda: len(roots) == 2)
            shutil.rmtree(trees[1])
            assert until(lambda: len(ward.keepers) == 1)
            assert not heartbeat.status_for(trees[1]).exists()
            heartbeat.nudge(trees[0])
            assert until(lambda: len(roots) == 3)
        finally:
            ward.stop()
            thread.join(5)
            for keeper in keepers:
                keeper.close()
        assert not thread.is_alive()

    def test_a_stop_during_the_turns_ends_the_loop(
        self, trees: list[Path], monkeypatch
    ) -> None:
        ward = daemon.Ward([])

        class Stopping:
            root = trees[0]

            def due(self) -> bool:
                return True

            def refresh(self) -> None:
                ward.stop()

        ward.keepers = [Stopping(), Stopping()]
        ward.serve_forever()


class TestOneServerPerRepository:
    """Verify the checkouts of one repository get one server between them.

    A worktree is a second checkout, inside the main tree or beside it.
    The server of either keeps both current, and a second server for
    any checkout of the repository leaves.
    """

    @pytest.fixture()
    def repository(self, tree: Path, monkeypatch) -> Path:
        """Make the tree a checkout of a repository, without git."""
        common = tree.parent / "main" / ".git"
        monkeypatch.setattr(
            bootstrap, "repository_identity", lambda root: (common, root)
        )
        return common

    def test_a_server_of_another_checkout_keeps_this_tree(
        self, tree: Path, repository: Path, monkeypatch
    ) -> None:
        rounds: list[int] = []
        fake_refresh(monkeypatch, lambda *a, **k: rounds.append(1) or [tree])
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        main = tree.parent / "main"
        heartbeat.write(
            heartbeat.status_for(main),
            heartbeat.Status(
                tree=main,
                pid=os.getpid() + 1,
                updated=time.time(),
                repository=repository,
                checkout=main,
            ),
        )
        assert daemon.main(["--once"]) == 0
        assert rounds == []

    def test_a_server_of_another_repository_does_not(
        self, tree: Path, repository: Path, monkeypatch
    ) -> None:
        rounds: list[int] = []
        fake_refresh(monkeypatch, lambda *a, **k: rounds.append(1) or [tree])
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        other = tree.parent / "other"
        heartbeat.write(
            heartbeat.status_for(other),
            heartbeat.Status(
                tree=other,
                pid=os.getpid() + 1,
                updated=time.time(),
                repository=other / ".git",
                checkout=other,
            ),
        )
        assert daemon.main(["--once"]) == 0
        assert rounds == [1]

    def test_the_refresh_visits_every_checkout(
        self, keeper: Keeper, monkeypatch
    ) -> None:
        asked: dict = {}

        def record(root, on_progress=None, **kwargs):
            asked.update(kwargs)
            return [root]

        fake_refresh(monkeypatch, record)
        keeper.refresh()
        assert asked == {"checkouts": True, "create": True, "wait": False}

    def test_a_server_stops_when_its_tree_is_gone(
        self, tree: Path, monkeypatch, caplog
    ) -> None:
        """A server that went on would prune the index and write for ever."""
        _quick(monkeypatch)
        monkeypatch.chdir(tree.parent)
        fake_refresh(monkeypatch, lambda *a, **k: [tree])
        keeper = Keeper(
            Settings(no_cache=True, git=False, refresh_seconds=0), tree, InProcess()
        )
        thread = threading.Thread(target=keeper.serve_forever, daemon=True)
        try:
            with caplog.at_level("WARNING", logger="ish"):
                thread.start()
                shutil.rmtree(tree)
                heartbeat.nudge(tree)
                thread.join(5)
            assert not thread.is_alive()
            assert "is gone. Stopping" in caplog.text
        finally:
            keeper.close()

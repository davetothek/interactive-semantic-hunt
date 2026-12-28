"""Test the checks of ish doctor and the Health view."""

import os
import shlex
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ish import bootstrap
from ish.application.freshness import no_daemon, no_index, old_service
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.ports.service_manager import ServiceState
from ish.interfaces import doctor, processes
from ish.interfaces import install as installs
from ish.interfaces.cli.doctor import render
from ish.interfaces.processes import Role
from ish.interfaces.python.api import Ish
from ish.settings import (
    Settings,
    load_settings,
    user_config_path,
    warn_of_unheeded,
)
from tests.index_files import listing, new_files
from tests.local_daemon import LocalDaemon


class Embedder:
    model_name = "nomic-embed-text"

    def __init__(self, fail: str = "") -> None:
        self.fail = fail

    def embed_query(self, text: str) -> list[float]:
        if self.fail:
            raise RuntimeError(self.fail)
        return [0.0]


class FakeEmbedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


class Session:
    def __init__(self, chunks: int = 3, fail: str = "", missing: str = "") -> None:
        self.settings = Settings()
        self.chunks = chunks
        self.fail = fail
        self.missing = missing

    def status(self) -> dict[str, object]:
        if self.fail:
            raise RuntimeError(self.fail)
        return {"chunks": self.chunks, "files": 1, "missing": self.missing or None}

    def unread(self) -> str | None:
        return None

    @property
    def owner(self) -> Path:
        return Path("/fw")


class Remote:
    host = "docs.example.invalid"

    def __init__(self, version: str = "") -> None:
        self.version = version

    def read(self, tool: str, arguments: dict) -> str:
        return "Index for /srv"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch) -> Path:
    """Give the user config directory and the runtime directory to the test."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    return tmp_path


class TestConfig:
    def test_no_file_uses_the_defaults(self, home: Path) -> None:
        (check,) = doctor.check_config(home)
        assert check.level == doctor.INFO

    def test_a_file_that_reads_is_ok(self, home: Path) -> None:
        path = home / "config" / "ish" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text("tui_limit = 20\n")
        (check,) = doctor.check_config(home)
        assert check.level == doctor.OK

    def test_a_key_no_option_has_is_named(self, home: Path) -> None:
        """An older ish warned about each key a newer one added, on every run."""
        path = home / "config" / "ish" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text("gui_remote = true\ntui_limit = 20\n")
        (check,) = doctor.check_config(home)
        assert check.level == doctor.WARN
        assert "gui_remote" in check.detail

    def test_a_file_that_is_not_toml_fails(self, home: Path) -> None:
        (home / "ish.toml").write_text("= x")
        checks = doctor.check_config(home)
        assert [c.level for c in checks] == [doctor.FAIL, doctor.FAIL]

    def test_a_file_in_a_folder_that_does_not_open_fails(self, home: Path) -> None:
        folder = home / ".ish"
        folder.mkdir()
        folder.chmod(0o000)
        try:
            checks = doctor.check_config(home)
        finally:
            folder.chmod(0o700)
        assert [c.level for c in checks] == [doctor.FAIL, doctor.FAIL]
        assert all("Permission denied" in c.detail for c in checks)
        assert {c.fix for c in checks} == {doctor.UNREADABLE}

    def test_a_value_an_option_cannot_hold_fails(self, home: Path) -> None:
        (home / "ish.toml").write_text("tui_limit = 'many'\n")
        checks = doctor.check_config(home)
        assert checks[-1].level == doctor.FAIL
        assert "tui_limit" in checks[-1].detail


class TestEmbedder:
    def test_an_embedder_that_answers_is_ok_with_its_time(self) -> None:
        seen: list[Settings] = []
        clock = iter([1.0, 1.25])

        def build(settings: Settings) -> Embedder:
            seen.append(settings)
            return Embedder()

        (check,) = doctor.check_embedder(Settings(), build, lambda: next(clock))
        assert check.level == doctor.OK
        assert check.detail == "nomic-embed-text answers a query in 250 ms."
        assert seen[0].ollama_pull is False

    def test_the_address_of_a_daemon_shows_no_secret(self) -> None:
        backend = Embedder()
        backend.host = "http://bob:hunter2@gpu.example:1/ollama?key=hunter2"
        (check,) = doctor.check_embedder(Settings(), lambda _s: backend, lambda: 1.0)
        assert check.detail == (
            "nomic-embed-text at http://gpu.example:1/ollama answers a query in 0 ms."
        )
        (check,) = doctor.check_language_model(
            Settings(language_model="ollama"), lambda _s: backend
        )
        assert check.detail == (
            "ollama: nomic-embed-text at http://gpu.example:1/ollama"
        )

    def test_an_embedder_that_cannot_answer_fails(self) -> None:
        (check,) = doctor.check_embedder(
            Settings(), lambda _s: Embedder("connection refused")
        )
        assert check.level == doctor.FAIL
        assert "connection refused" in check.detail


class TestExtensions:
    NAMED = Settings(extensions=("ish-wiki",))

    def test_no_package_gives_no_line(self) -> None:
        assert doctor.check_extensions(Settings()) == []

    def test_a_package_says_what_it_gives(self, packages) -> None:
        packages.install_wiki()
        (check,) = doctor.check_extensions(self.NAMED)
        assert check == doctor.Check(
            "Extensions",
            doctor.OK,
            "ish-wiki gives the language wikitext and the source kind wiki.",
        )

    def test_a_package_that_is_not_installed_warns(self, packages) -> None:
        (check,) = doctor.check_extensions(self.NAMED)
        assert check.level == doctor.WARN
        assert "'ish-wiki', which is not installed" in check.detail

    def test_a_package_that_gives_nothing_warns(self, packages) -> None:
        packages.install("ish-wiki", {"other": {"x": "x:y"}})
        (check,) = doctor.check_extensions(self.NAMED)
        assert check.level == doctor.WARN
        assert "gives no parser and no file source" in check.detail

    def test_a_part_that_does_not_load_is_named_beside_the_rest(self, packages) -> None:
        packages.install(
            "ish-wiki",
            {
                "ish.parsers": {"w": "ish_gone:x"},
                "ish.file_sources": {"wiki": "ish_gone:x", "page": "ish_gone:x"},
            },
        )
        settings = replace(self.NAMED, sources=("specs=wiki://h/hw", "here=/srv"))
        given, parser, source = doctor.check_extensions(settings)
        assert given.detail == "ish-wiki gives the source kind page."
        assert (parser.level, source.level) == (doctor.WARN, doctor.WARN)
        assert "The parser in ish-wiki (ish_gone:x) failed to load" in parser.detail
        assert "The source in ish-wiki (ish_gone:x) failed to load" in source.detail

    def test_a_missing_package_of_a_source_hides_no_line(self, packages) -> None:
        """The URL names a kind that ish does not know, because of that package."""
        packages.install_wiki()
        settings = Settings(
            extensions=("ish-gone", "ish-wiki"),
            sources=("specs=page+https://h/hw", "hb=wiki+https://h/hb"),
        )
        missing, given = doctor.check_extensions(settings)
        assert missing.level == doctor.WARN
        assert "'ish-gone', which is not installed" in missing.detail
        assert given.level == doctor.OK
        assert "ish_wiki_source" in sys.modules

    def test_what_an_earlier_package_gives_is_a_problem(self, packages) -> None:
        packages.install_wiki()
        packages.install(
            "ish-second",
            {
                "ish.parsers": {"w": "ish_wiki_parser:WikitextParser"},
                "ish.file_sources": {"wiki": "ish_wiki_source:WikiSource"},
            },
        )
        first, language, kind = doctor.check_extensions(
            Settings(extensions=("ish-wiki", "ish-second"))
        )
        assert first.level == doctor.OK
        assert (language.level, kind.level) == (doctor.WARN, doctor.WARN)
        assert language.detail == (
            "ish-second gives the language 'wikitext', which ish-wiki already "
            "gives. ish uses the first."
        )
        assert "the source kind 'wiki', which ish-wiki already gives" in kind.detail


class TestLanguageModel:
    def test_none_set_is_said(self) -> None:
        (check,) = doctor.check_language_model(Settings(language_model=""))
        assert check.level == doctor.INFO

    def test_a_model_that_builds_is_ok(self) -> None:
        class Model:
            model_name = "sonnet"

        settings = Settings(language_model="claude-cli")
        (check,) = doctor.check_language_model(settings, lambda _s: Model())
        assert check == doctor.Check("Language model", doctor.OK, "claude-cli: sonnet")

    def test_a_model_that_cannot_run_fails(self) -> None:
        def refuse(_settings: Settings) -> Any:
            raise RuntimeError("The claude-cli backend needs claude on PATH.")

        settings = Settings(language_model="claude-cli")
        (check,) = doctor.check_language_model(settings, refuse)
        assert check.level == doctor.FAIL
        assert "PATH" in check.detail


class TestIndex:
    def test_an_index_that_holds_chunks_is_ok(self) -> None:
        (check,) = doctor.check_index(Path("/fw"), Session(3))
        assert check.level == doctor.OK
        assert "3 chunks in 1 files" in check.detail

    def test_no_index_says_how_to_build_one(self) -> None:
        missing = no_index(Path("/fw"))
        (check,) = doctor.check_index(Path("/fw"), Session(0, missing=missing))
        assert check.level == doctor.WARN
        assert check.detail == missing

    def test_an_empty_index_says_it_holds_no_chunk(self) -> None:
        (check,) = doctor.check_index(Path("/fw"), Session(0))
        assert check.level == doctor.WARN
        assert check.detail == "/fw: the index holds no chunk."

    def test_an_index_that_cannot_be_read_fails(self) -> None:
        (check,) = doctor.check_index(Path("/fw"), Session(fail="locked"))
        assert check.level == doctor.FAIL

    def test_the_index_check_of_a_tree_with_no_index_writes_no_file(
        self, home: Path, tmp_path: Path, monkeypatch
    ) -> None:
        data = tmp_path / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def f():\n    pass\n")
        before = listing(data)
        with Ish(tree, settings=Settings(git=False)) as session:
            (check,) = doctor.check_index(tree, session)
        assert check.detail == no_index(tree)
        assert new_files(data, before) == set()

    def test_an_indexed_place_beside_the_tree_is_not_its_index(
        self, home: Path, tmp_path: Path, monkeypatch
    ) -> None:
        """The check said "1 chunks in 1 files" and counted the chunk of a place."""
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: FakeEmbedder())
        data = tmp_path / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        place = tmp_path / "place"
        place.mkdir()
        (place / "p.py").write_text("def penguin():\n    pass\n")
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def walrus():\n    pass\n")
        settings = Settings(git=False, sources=(f"pl={place}",))
        with Ish(place, settings=settings) as indexed:
            assert indexed.index() == 1
        before = listing(data)
        with Ish(tree, settings=settings) as session:
            (check,) = doctor.check_index(tree, session)
        assert check.level == doctor.WARN
        assert check.detail == no_index(tree)
        assert new_files(data, before) == set()


def _state(**changes: Any) -> DaemonState:
    """Return the state of a daemon of this ish, in this install."""
    made = DaemonState(
        version=doctor.version(),
        pid=42,
        prefix=Path(sys.prefix),
        started=1000.0,
        started_by="host",
        index=Path("/idx"),
        log=Path("/log/daemon.log"),
        trees=(),
    )
    return replace(made, **changes)


class TestDaemon:
    """The report names the daemon, or why none answers."""

    @staticmethod
    def said(asked: doctor.Asked) -> list[doctor.Check]:
        return doctor.check_daemon(asked, lambda: 1600.0)

    def test_one_that_runs_names_its_release_its_starter_and_its_install(self) -> None:
        (check,) = self.said(doctor.Asked(_state()))
        assert check == doctor.Check(
            "Daemon",
            doctor.OK,
            f"ish daemon {doctor.version()} runs, process 42, started 10 min ago by "
            f"another program, from {Path(sys.prefix)}. "
            f"Its log is {Path('/log/daemon.log')}",
        )

    def test_one_with_no_log_file_names_none(self) -> None:
        (check,) = self.said(doctor.Asked(_state(log=None, started_by="person")))
        assert "by a person" in check.detail and "log" not in check.detail

    @pytest.mark.parametrize(
        ("changes", "level", "fix"),
        [
            (
                {"version": "0.0.1"},
                doctor.INFO,
                "To use this one, run: ish daemon restart",
            ),
            (
                {"version": "99.0.0"},
                doctor.WARN,
                "Update this ish, or use the other one.",
            ),
            (
                {"prefix": Path("/other")},
                doctor.INFO,
                "To use this one, run: ish daemon restart",
            ),
            (
                {"prefix": Path("/other"), "started_by": "service"},
                doctor.INFO,
                "To use this one, run: ish uninstall service, and then: "
                "ish install service",
            ),
        ],
        ids=["older", "newer", "install", "service"],
    )
    def test_one_of_another_ish_names_both(self, changes, level, fix) -> None:
        state = _state(**changes)
        _runs, other = self.said(doctor.Asked(state))
        assert (other.level, other.fix) == (level, fix)
        assert f"ish {state.version} in {state.prefix}" in other.detail
        assert f"ish {doctor.version()} in {Path(sys.prefix)}" in other.detail

    def test_the_check_of_the_service_names_an_older_service(self) -> None:
        asked = doctor.Asked(_state(version="0.0.1"), old_service="0.0.1")
        assert len(self.said(asked)) == 1

    @pytest.mark.parametrize("kind", [Absence.NONE, Absence.NEVER, Absence.STOPPING])
    def test_a_normal_absence_is_no_warning(self, kind: Absence) -> None:
        absent = NoDaemon(kind)
        (check,) = self.said(doctor.Asked(absent=absent))
        assert check.level == doctor.INFO
        assert check.detail.startswith(no_daemon(absent))
        # A daemon that a program starts can end before it answers.
        by_hand = check.fix.endswith("start one in this terminal: ish daemon")
        assert by_hand is (kind is Absence.NONE)

    @pytest.mark.parametrize(
        ("kind", "fields", "log"),
        [
            (Absence.SILENT, {"pid": "42", "seconds": "2"}, True),
            (Absence.LOST, {}, True),
            (Absence.UNREACHABLE, {"obstacle": "long", "path": "/run/s"}, True),
            (Absence.UNREACHABLE, {}, True),
            (Absence.UNSTARTED, {"said": "no memory"}, False),
            (Absence.ELSEWHERE, {"index": "/a", "own": "/b"}, False),
            (Absence.NEWER, {"version": "9.0", "this": "0.1"}, False),
            (Absence.UNLIKE, {"version": "9.0", "this": "0.1"}, False),
        ],
    )
    def test_an_absence_that_needs_a_person_warns(self, kind, fields, log) -> None:
        absent = NoDaemon(kind, fields)
        (check,) = self.said(doctor.Asked(absent=absent))
        assert (check.level, check.detail) == (doctor.WARN, no_daemon(absent))
        assert (str(bootstrap.daemon_log_file()) in check.fix) is log


class TestAskDaemon:
    """The report asks one time, and starts nothing. ``NoStarter`` fails a start."""

    def test_a_daemon_that_answers(self) -> None:
        daemon = bootstrap.build_daemon()
        assert isinstance(daemon, LocalDaemon)
        daemon.runs(_state())
        daemon.old_service = "0.0.1"
        asked = doctor.ask_daemon(Settings())
        assert asked == doctor.Asked(_state(), old_service="0.0.1")
        assert daemon.watched == daemon.asked == []

    def test_each_answer_closes_the_client(self, monkeypatch) -> None:
        daemon = bootstrap.build_daemon()
        assert isinstance(daemon, LocalDaemon)
        closed: list[bool] = []
        monkeypatch.setattr(daemon, "close", lambda: closed.append(True))
        doctor.ask_daemon(Settings())
        daemon.runs(_state())
        doctor.ask_daemon(Settings())
        assert closed == [True, True]

    def test_none_runs(self) -> None:
        absent = doctor.ask_daemon(Settings()).absent
        assert absent is not None and absent.kind is Absence.NONE

    def test_none_may_start(self, monkeypatch) -> None:
        monkeypatch.setattr(bootstrap, "build_starter", REAL_STARTER)
        absent = doctor.ask_daemon(Settings(daemon="never")).absent
        assert absent is not None and absent.kind is Absence.NEVER

    def test_a_wrong_word_starts_none(self, monkeypatch) -> None:
        monkeypatch.setattr(bootstrap, "build_starter", REAL_STARTER)
        absent = doctor.ask_daemon(Settings(daemon="sometimes")).absent
        assert absent is not None and absent.kind is Absence.UNSTARTED
        assert "'sometimes'" in no_daemon(absent)

    def test_no_daemon_can_start_where_nobody_can_write(
        self, home: Path, monkeypatch
    ) -> None:
        """The report said that the next program starts one, and none could."""
        monkeypatch.setenv("XDG_DATA_HOME", str(home / "data" / "far"))
        (home / "data").mkdir()
        asked: list[object] = []

        def access(path: object, mode: int) -> bool:
            asked.append((path, mode))
            return False

        # The mode of a directory stops neither root nor Windows.
        monkeypatch.setattr(os, "access", access)
        found = doctor.ask_daemon(Settings())
        assert asked == [(home / "data", os.W_OK | os.X_OK)]
        (check,) = doctor.check_daemon(found)
        assert check.level == doctor.WARN
        assert check.detail == (
            "No ish daemon can start, because the system does not allow the use of "
            f"{home / 'data'}."
        )
        assert list((home / "data").iterdir()) == []

    def test_the_look_ends_where_the_drive_is_not_there(self, monkeypatch) -> None:
        """The look went up from a root to the same root, and never ended."""
        root = Path(Path.cwd().anchor)
        monkeypatch.setattr(bootstrap, "data_dir", lambda: root / "far" / "ish")
        seen: list[object] = []

        def exists(path: object) -> bool:
            assert path not in seen
            seen.append(path)
            return False

        with monkeypatch.context() as patched:
            patched.setattr(os.path, "exists", exists)
            patched.setattr(os, "access", lambda path, mode: False)
            closed = bootstrap.closed_to_a_daemon()
        assert closed == root

    def test_a_look_at_the_data_directory_makes_no_file(
        self, home: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
        absent = doctor.ask_daemon(Settings()).absent
        assert absent is not None and absent.kind is Absence.NONE
        assert not (home / "data").exists()

    def test_another_reason_stays(self) -> None:
        daemon = bootstrap.build_daemon()
        assert isinstance(daemon, LocalDaemon)
        daemon.absent = NoDaemon(Absence.LOST)
        assert doctor.ask_daemon(Settings(daemon="never")).absent is daemon.absent


# The fixture of every test puts another one in its place.
REAL_STARTER = bootstrap.build_starter


class TestTrees:
    """Each path of the list has a line, with what the daemon last said of it."""

    @pytest.fixture()
    def tree(self, home: Path, monkeypatch) -> Path:
        """Return a watched tree with an index of one chunk."""
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: FakeEmbedder())
        monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
        tree = home / "my tree"
        tree.mkdir()
        (tree / "ish.toml").write_text("git = false\n")
        (tree / "a.py").write_text("def f():\n    pass\n")
        monkeypatch.setenv("ISH_WATCH_TREES", str(tree))
        return tree

    @pytest.fixture()
    def indexed(self, tree: Path) -> Path:
        with Ish(tree) as session:
            assert session.index() == 1
        return tree

    @staticmethod
    def check(
        state: DaemonState | None = None, kind: Absence = Absence.NONE, **given: Any
    ) -> list[doctor.Check]:
        absent = NoDaemon(kind) if state is None else None
        asked = doctor.Asked(state, absent)
        return doctor.check_trees(asked, Settings(), **given)

    @staticmethod
    def failed(tree: Path, kind: ProblemKind, **fields: str) -> TreeState:
        return TreeState(tree, checked=None, problem=Problem(kind, fields))

    def test_no_path_gives_no_line(self, home: Path) -> None:
        assert self.check() == []

    def test_a_current_index_is_ok_with_and_without_a_daemon(
        self, indexed: Path
    ) -> None:
        for state in (None, _state(trees=(TreeState(indexed),))):
            (check,) = self.check(state)
            assert (check.area, check.level) == ("Tree", doctor.OK)
            assert check.detail.startswith(f"{indexed}  up to date, last check ")

    def test_an_old_check_is_information(self, indexed: Path) -> None:
        (check,) = self.check(clock=lambda: time.time() + 7200)
        assert check.level == doctor.INFO
        assert "last check 2 h ago" in check.detail

    @pytest.mark.parametrize(
        ("kind", "level"),
        [
            (Absence.NONE, doctor.INFO),
            (Absence.STOPPING, doctor.INFO),
            (Absence.NEVER, doctor.WARN),
            (Absence.UNSTARTED, doctor.WARN),
            (Absence.SILENT, doctor.WARN),
        ],
    )
    def test_an_old_check_with_no_daemon_says_how_to_refresh(
        self, indexed: Path, kind: Absence, level: str
    ) -> None:
        """Nothing refreshed the tree for days, and the report gave no fix."""
        (check,) = self.check(kind=kind, clock=lambda: time.time() + 7200)
        assert check.level == level
        quoted = shlex.quote(str(indexed))
        assert check.fix.endswith(f"run: ish index --here {quoted}")
        # A tree that is current needs nobody.
        (check,) = self.check(kind=kind)
        assert (check.level, check.fix) == (doctor.OK, "")

    def test_an_old_check_beside_a_daemon_needs_no_person(self, indexed: Path) -> None:
        state = _state(trees=(TreeState(indexed),))
        (check,) = self.check(state, clock=lambda: time.time() + 7200)
        assert (check.level, check.fix) == (doctor.INFO, "")

    def test_a_folder_of_several_indexes_names_the_worst_after_its_own_path(
        self, home: Path, tree: Path, monkeypatch
    ) -> None:
        """Two lines named one index, and no line named the folder."""
        parent = home / "parent"
        for name in ("bad", "good"):
            (parent / name).mkdir(parents=True)
            (parent / name / "ish.toml").write_text("git = false\n")
            (parent / name / "a.py").write_text("def f():\n    pass\n")
            with Ish(parent / name) as session:
                session.index()
        monkeypatch.setenv("ISH_WATCH_TREES", f"{parent},{parent / 'good'}")
        bad = self.failed(parent / "bad", ProblemKind.OTHER, said="boom")
        states = (bad, TreeState(parent / "good"))
        folder, good = self.check(_state(trees=states))
        assert folder.level == doctor.WARN
        assert folder.detail.startswith(f"{parent}: {parent / 'bad'}  index failed")
        assert good.level == doctor.OK
        assert good.detail.startswith(f"{parent / 'good'}  up to date")

    def test_the_paths_share_one_end(self, home: Path, monkeypatch) -> None:
        """Ten disks that are away hold the report as long as one does."""
        monkeypatch.setenv("ISH_WATCH_TREES", f"{home / 'a'},{home / 'b'}")
        times = iter([100.0, 100.0, 107.0])
        clock = SimpleNamespace(time=time.time, monotonic=lambda: next(times))
        monkeypatch.setattr(doctor, "time", clock)
        left: list[float] = []

        def no_answer(_done: object, seconds: float) -> None:
            left.append(seconds)
            raise doctor.NoAnswer(seconds)

        monkeypatch.setattr(doctor, "_answer", no_answer)
        assert len(self.check()) == 2
        assert left == [10.0, 3.0]

    def test_a_refresh_names_its_step(self, indexed: Path) -> None:
        state = TreeState(
            indexed, phase=Phase.REFRESHING, stage="embed", done=3, total=9
        )
        (check,) = self.check(_state(trees=(state,)), clock=lambda: time.time() + 7200)
        assert check.level == doctor.INFO
        assert "refreshing (Embedded 3 of 9 chunks)" in check.detail

    def test_a_path_that_is_gone_says_how_to_drop_it(
        self, home: Path, monkeypatch
    ) -> None:
        gone = home / "my tree"
        monkeypatch.setenv("ISH_WATCH_TREES", str(gone))
        (check,) = self.check()
        assert check.level == doctor.WARN
        assert check.fix.endswith(f"ish unwatch '{gone}'")

    def test_a_path_with_no_index_writes_no_file(self, tree: Path) -> None:
        """The check left an empty index of 68 KB in the data directory."""
        before = listing(tree.parent / "data")
        (check,) = self.check()
        assert (check.level, check.detail) == (doctor.INFO, no_index(tree))
        assert new_files(tree.parent / "data", before) == set()

    @pytest.mark.parametrize(
        ("kind", "warns"),
        [
            (Absence.NONE, False),
            (Absence.STOPPING, False),
            (Absence.NEVER, True),
            (Absence.UNSTARTED, True),
        ],
    )
    def test_a_path_with_no_index_warns_when_nothing_makes_one(
        self, home: Path, monkeypatch, kind: Absence, warns: bool
    ) -> None:
        """The line was information, and the command that it named failed."""
        tree = home / "my tree"
        tree.mkdir()
        monkeypatch.setenv("ISH_WATCH_TREES", str(tree))
        (check,) = self.check(kind=kind)
        if warns:
            assert (check.level, check.detail) == (
                doctor.WARN,
                f"{tree} has no index yet.",
            )
            assert check.fix.endswith(f"run: ish index --here '{tree}'")
        else:
            assert (check.level, check.detail) == (doctor.INFO, no_index(tree))
            assert check.fix == ""

    def test_an_index_in_memory_needs_no_command(self, tree: Path, monkeypatch) -> None:
        monkeypatch.setenv("ISH_NO_CACHE", "1")
        (check,) = self.check(kind=Absence.NEVER)
        assert (check.level, check.fix) == (doctor.INFO, "")

    def test_a_closed_directory_gives_no_command_that_fails(
        self, indexed: Path, monkeypatch
    ) -> None:
        """``ish index --here`` cannot write there either."""
        fields = {"obstacle": "denied", "path": "/closed"}
        asked = doctor.Asked(None, NoDaemon(Absence.UNSTARTED, fields))

        def later() -> float:
            return time.time() + 7200

        (check,) = doctor.check_trees(asked, Settings(), clock=later)
        assert (check.level, check.fix) == (doctor.WARN, "")
        empty = indexed.parent / "empty"
        empty.mkdir()
        monkeypatch.setenv("ISH_WATCH_TREES", str(empty))
        (check,) = doctor.check_trees(asked, Settings())
        assert (check.level, check.fix) == (doctor.WARN, "")

    def test_a_first_refresh_that_failed_is_named(self, tree: Path) -> None:
        state = self.failed(tree, ProblemKind.OTHER, said="boom")
        (check,) = self.check(_state(trees=(state,)))
        assert check.level == doctor.WARN
        assert "boom" in check.detail

    def test_a_watched_folder_that_does_not_open_is_not_gone(
        self, home: Path, monkeypatch
    ) -> None:
        inner = home / "closed" / "inner"
        inner.mkdir(parents=True)
        monkeypatch.setenv("ISH_WATCH_TREES", str(inner))
        inner.parent.chmod(0o000)
        try:
            (check,) = self.check()
        finally:
            inner.parent.chmod(0o700)
        assert check.level == doctor.WARN
        assert "Permission denied" in check.detail
        assert "unwatch" not in check.fix

    def test_an_index_with_no_chunk_warns(self, tree: Path) -> None:
        """A refresh of a tree to nothing reads as a success for days."""
        (tree / "a.py").unlink()
        (tree / "ish.toml").write_text("git = false\nmax_chunks = 7\n")
        (tree / "b.xyz").write_text("x")
        with Ish(tree) as session:
            assert session.index() == 0
        (check,) = self.check()
        assert check.level == doctor.WARN
        assert check.detail.endswith("The index holds no chunk.")
        assert f"ish list chunks {shlex.quote(str(tree))}" in check.fix

    @pytest.mark.parametrize(
        ("kind", "level", "fix"),
        [
            (ProblemKind.EMBEDDER, doctor.WARN, "run: ish daemon restart"),
            (ProblemKind.OTHER, doctor.WARN, "Read the log of the daemon"),
        ],
    )
    def test_the_last_problem_is_named(self, indexed, kind, level, fix) -> None:
        state = self.failed(indexed, kind, said="boom")
        (check,) = self.check(_state(trees=(state,)))
        assert check.level == level
        assert "The last refresh failed: " in check.detail and "boom" in check.detail
        assert fix in check.fix

    def test_a_problem_with_no_log_names_none(self, indexed: Path) -> None:
        state = self.failed(indexed, ProblemKind.OTHER, said="boom")
        (check,) = self.check(_state(trees=(state,), log=None))
        assert check.fix == ""

    def test_an_index_of_no_watched_path_shows_with_a_problem_alone(
        self, indexed: Path
    ) -> None:
        other = self.failed(Path("/other"), ProblemKind.OTHER, said="boom")
        states = (TreeState(indexed), other, TreeState(Path("/well")))
        mine, theirs = self.check(_state(trees=states))
        assert mine.level == doctor.OK
        assert theirs.detail.startswith(f"{Path('/other')}  ")

    def test_a_disk_that_is_away_ends_in_time(
        self, indexed: Path, home: Path, monkeypatch
    ) -> None:
        """Its line says so, and the other path keeps its own."""
        away, back = home / "away", threading.Event()
        monkeypatch.setenv("ISH_WATCH_TREES", f"{away},{indexed}")
        looks = Path.stat

        def stat(path: Path, **more: bool) -> os.stat_result:
            if path == away:
                back.wait()
            return looks(path, **more)

        monkeypatch.setattr(Path, "stat", stat)
        begun: list[Any] = []
        begin = doctor._begin

        def started(work: Any) -> Any:
            begun.append(begin(work))
            return begun[-1]

        monkeypatch.setattr(doctor, "_begin", started)
        answer = doctor._answer

        def in_turn(done: Any, seconds: float) -> Any:
            # The other path has its whole time, however slow the machine is.
            return answer(done, 0.0 if done is begun[0] else 60.0)

        monkeypatch.setattr(doctor, "_answer", in_turn)
        try:
            first, second = self.check()
        finally:
            back.set()
            begun[0].result(60)
        assert first.level == doctor.WARN
        assert first.detail == f"{away} gave no answer in 10 s."
        assert second.level == doctor.OK

    def test_a_path_that_cannot_be_read_warns(self, indexed: Path, monkeypatch) -> None:
        def refuse(*_given: object) -> None:
            raise OSError("no such device")

        monkeypatch.setattr(doctor, "_watched", refuse)
        (check,) = self.check()
        assert check.level == doctor.WARN
        assert check.detail == f"{indexed}: no such device"


SECRET = "hunter2"


class TestEnvironment:
    """An option of the environment changes no stored index, and nothing said so."""

    @staticmethod
    def said(tree: Path, environ: dict[str, str]) -> list[doctor.Check]:
        report = doctor.check_environment(tree, tree, environ)
        # The text of a terminal, and each field that the window or a program reads.
        assert SECRET not in render(report, color=False) + repr(report)
        return report

    def test_no_variable_gives_no_line(self, home: Path) -> None:
        assert self.said(home, {}) == []

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("model", SECRET),
            ("exclude", f'["{SECRET}"]'),
            ("max_chunks", "5"),
            ("git", "false"),
        ],
    )
    def test_an_option_of_an_index_names_the_file_to_set_it_in(
        self, home: Path, name: str, value: str
    ) -> None:
        (check,) = self.said(home, {f"ISH_{name.upper()}": value})
        assert check.level == doctor.WARN
        assert check.detail == (f"ISH_{name.upper()} does not change a stored index.")
        assert check.fix == f"Set {name} in {home / '.ish' / 'config.toml'}."

    def test_each_report_names_it_and_the_log_does_not_repeat_it(
        self, home: Path, caplog
    ) -> None:
        environ = {"ISH_MAX_CHUNKS": "5"}
        assert self.said(home, environ) == self.said(home, environ) != []
        given = load_settings(start=home, environ=environ)
        warn_of_unheeded(given, Settings(), home, environ=environ)
        assert "ISH_MAX_CHUNKS" not in caplog.text

    def test_a_config_file_below_the_owner_is_named(self, home: Path) -> None:
        folder = home / "folder"
        folder.mkdir()
        (folder / "ish.toml").write_text("max_chunks = 5\n")
        (check,) = doctor.check_environment(folder, home, {})
        assert str(folder / "ish.toml") in check.detail

    def test_a_source_with_a_password_shows_no_part_of_it(self, home: Path) -> None:
        url = f"svn://{SECRET}:{SECRET}@svn.example.invalid/hw?key={SECRET}"
        (check,) = self.said(home, {"ISH_SOURCES": f"hw={url}"})
        assert check.fix == f"Set sources in {user_config_path()}."

    def test_the_host_of_ollama_does_not_reach_the_daemon(self, home: Path) -> None:
        host = f"http://bob:{SECRET}@gpu.example.invalid"
        (check,) = self.said(home, {"ISH_OLLAMA_HOST": host})
        assert check.detail == "ISH_OLLAMA_HOST does not reach the ish daemon."
        assert check.fix.startswith(f"Set ollama_host in {user_config_path()}")

    def test_an_address_that_a_daemon_does_not_get_is_named(self, home: Path) -> None:
        url = f"http://bob:{SECRET}@proxy.example.invalid:3128/?key={SECRET}"
        ollama, proxies = self.said(
            home,
            {
                "OLLAMA_HOST": url,
                "https_proxy": url,
                "HTTP_PROXY": url,
                "ALL_PROXY": "http://proxy.example.invalid",
            },
        )
        assert ollama.level == doctor.WARN
        assert ollama.detail.startswith("OLLAMA_HOST is set with more than an address")
        assert ollama.fix == f"Set ollama_host in {user_config_path()}."
        assert proxies.level == doctor.INFO
        assert proxies.detail.startswith(
            "HTTP_PROXY and https_proxy are set with more than"
        )

    def test_a_host_in_the_config_file_needs_no_variable(self, home: Path) -> None:
        user_config_path().parent.mkdir(parents=True)
        user_config_path().write_text('ollama_host = "gpu.example.invalid"\n')
        assert self.said(home, {"OLLAMA_HOST": f"http://bob:{SECRET}@h"}) == []


class TestSources:
    def test_a_password_in_a_url_fails_and_is_not_shown(self, home: Path) -> None:
        url = f"svn://bob{SECRET}:{SECRET}@svn.example.invalid/hw?key={SECRET}"
        user_config_path().parent.mkdir(parents=True)
        user_config_path().write_text(f'sources = ["hw={url}"]\n')
        report = doctor.check_sources()
        (check,) = report
        assert check.level == doctor.FAIL
        assert check.detail.startswith(f"{user_config_path()}: The 'sources' option")
        assert "'hw' has a password" in check.detail
        assert SECRET not in render(report, color=False) + repr(report)

    def test_sources_that_read_give_no_line(self, home: Path) -> None:
        assert doctor.check_sources() == []

    def test_a_variable_is_not_the_config_file(self, home: Path, monkeypatch) -> None:
        """The line names the config file, so it judges that file alone."""
        url = f"svn://bob:{SECRET}@svn.example.invalid/hw"
        monkeypatch.setenv("ISH_SOURCES", f"hw={url}")
        assert doctor.check_sources() == []


class TestTheEndInTime:
    """A check that hangs held the report for good."""

    def test_a_check_with_no_answer_fails_and_the_next_one_runs(
        self, monkeypatch
    ) -> None:
        back = threading.Event()

        def hangs() -> list[doctor.Check]:
            back.wait(60)
            return []

        within = doctor.within
        monkeypatch.setattr(
            doctor,
            "within",
            lambda seconds, work: within(0.05 if work is hangs else seconds, work),
        )
        try:
            first, second = doctor.run(
                Path("/fw"),
                Session(),
                checks={"index": hangs, "x": lambda: [doctor.Check("X", "ok", "")]},
            )
        finally:
            back.set()
        assert first.detail == "The check failed: it gave no answer in 0.05 s"
        assert second.area == "X"

    def test_settings_with_no_answer_end_the_report(self, monkeypatch) -> None:
        """An index of a tree whose disk is away held the whole report."""
        back = threading.Event()

        class Away(Session):
            @property
            def settings(self) -> Settings:
                back.wait(60)
                return Settings()

            @settings.setter
            def settings(self, settings: Settings) -> None: ...

        monkeypatch.setattr(doctor, "OPEN_SECONDS", 0.05)
        try:
            (check,) = doctor.run(Path("/fw"), Away())
        finally:
            back.set()
        assert check.level == doctor.FAIL
        assert check.detail == f"{Path('/fw')}: it gave no answer in 0.05 s."
        assert "another tree with an index" in check.fix

    def test_the_timeout_of_the_work_itself_is_its_own(self) -> None:
        def refuse() -> None:
            raise TimeoutError("the socket")

        with pytest.raises(TimeoutError, match="the socket"):
            doctor.within(60, refuse)


class TestProcesses:
    """Verify the listing of the processes of ish.

    One machine held seven, from 3 to 16 days old, and nothing showed them.
    """

    @staticmethod
    def server(**changes: Any) -> processes.IshProcess:
        made = processes.IshProcess(
            pid=200,
            host="claude",
            host_pid=120,
            age=600.0,
            rss=88 * 2**20,
            cpu=4.97,
            tree=Path("/fw"),
        )
        return replace(made, **changes)

    def test_a_platform_with_no_listing_says_so(self) -> None:
        (check,) = doctor.check_processes(lambda: None)
        assert check.level == doctor.INFO
        assert "only on Linux and macOS" in check.detail

    def test_no_server_is_said(self) -> None:
        (check,) = doctor.check_processes(lambda: [])
        assert (check.level, check.detail) == (doctor.INFO, "No ish-mcp runs.")

    def test_each_server_names_its_host_its_age_and_its_memory(self) -> None:
        listed = [
            self.server(),
            self.server(pid=201, age=16 * 86400, cpu=None, tree=None),
            self.server(pid=202, http=True, host="systemd", host_pid=1),
        ]
        checks = doctor.check_processes(lambda: listed)
        assert [(c.level, c.detail) for c in checks] == [
            (
                doctor.OK,
                "ish-mcp 200 of claude, 10 min old, 88 MB, 5.0 s of CPU, in /fw",
            ),
            (doctor.OK, "ish-mcp 201 of claude, 16 d old, 88 MB"),
            (
                doctor.OK,
                "ish-mcp 202 over HTTP, 10 min old, 88 MB, 5.0 s of CPU, in /fw",
            ),
        ]

    def test_a_server_whose_host_is_gone_warns(self) -> None:
        listed = [self.server(host="systemd", host_pid=1)]
        (check,) = doctor.check_processes(lambda: listed)
        assert check.level == doctor.WARN
        assert check.detail.endswith("Its host is gone.")
        assert check.fix == "Run: kill 200"

    def test_a_host_with_no_name_is_said(self) -> None:
        listed = [self.server(host="", host_pid=999)]
        (check,) = doctor.check_processes(lambda: listed)
        assert check.detail.startswith("ish-mcp 200 of no host,")

    def test_no_server_is_said_to_refresh(self) -> None:
        """The daemon alone writes the indexes, however many servers read one."""
        listed = [self.server(), self.server(pid=201), self.server(pid=202)]
        checks = doctor.check_processes(lambda: listed)
        assert len(checks) == 3
        assert "refresh" not in repr(checks)

    def test_a_daemon_and_its_child_are_named_as_what_they_are(self) -> None:
        listed = [
            self.server(pid=300, role=Role.DAEMON, host="systemd", host_pid=1),
            self.server(pid=301, role=Role.INDEXER, host="python3", host_pid=300),
        ]
        daemon, indexer, none = doctor.check_processes(lambda: listed)
        assert daemon == doctor.Check(
            "Daemon", doctor.OK, "ish daemon 300, 10 min old, 88 MB, 5.0 s of CPU"
        )
        assert indexer == doctor.Check(
            "Daemon",
            doctor.OK,
            "indexer 301 of the ish daemon 300, 10 min old, 88 MB, 5.0 s of CPU",
        )
        assert none.detail == "No ish-mcp runs."

    def test_a_host_of_another_user_gets_no_kill(self) -> None:
        listed = [self.server(host=processes.UNKNOWN, host_pid=4242)]
        (check,) = doctor.check_processes(lambda: listed)
        assert check.level == doctor.OK
        assert check.detail.startswith("ish-mcp 200 of unknown,")
        assert "kill" not in check.fix

    def test_a_tree_that_is_not_utf8_is_shown(self, tmp_path: Path) -> None:
        """A name of surrogates broke the terminal and the window."""
        import os

        odd = Path(os.fsdecode(bytes(tmp_path) + b"/tr\xffee"))
        odd.mkdir()
        (check,) = doctor.check_processes(lambda: [self.server(tree=odd)])
        check.detail.encode("utf-8")
        assert check.detail.endswith("tr\ufffdee")


class TestRemote:
    def test_no_server_is_said(self) -> None:
        (check,) = doctor.check_remote(Settings())
        assert check.level == doctor.INFO

    def test_a_server_of_the_same_version_is_ok(self, monkeypatch) -> None:
        monkeypatch.setattr(doctor, "version", lambda: "0.17.0")
        settings = Settings(remote="https://docs.example.invalid/mcp")
        (check,) = doctor.check_remote(settings, lambda _s: Remote("0.17.0"))
        assert check.level == doctor.OK

    def test_a_server_of_another_version_warns(self, monkeypatch) -> None:
        monkeypatch.setattr(doctor, "version", lambda: "0.17.0")
        settings = Settings(remote="https://docs.example.invalid/mcp")
        (check,) = doctor.check_remote(settings, lambda _s: Remote("0.16.2"))
        assert check.level == doctor.WARN
        assert "0.16.2" in check.detail

    def test_a_server_that_does_not_answer_says_how_to_sign_in(self) -> None:
        def refuse(_settings: Settings) -> Remote:
            raise RuntimeError("401")

        settings = Settings(remote="https://docs.example.invalid/mcp")
        (check,) = doctor.check_remote(settings, refuse)
        assert check.level == doctor.FAIL
        assert "ish remote login" in check.fix

    def test_a_url_with_a_password_shows_no_part_of_it(self) -> None:
        def refuse(_settings: Settings) -> Remote:
            raise RuntimeError("401")

        url = f"https://bob:{SECRET}@docs.example.invalid/mcp?key={SECRET}"
        report = doctor.check_remote(Settings(remote=url), refuse)
        assert SECRET not in render(report, color=False) + repr(report)
        assert report[0].detail == "https://docs.example.invalid/mcp: 401"

    def test_the_client_of_the_server_is_built_from_the_settings(
        self, monkeypatch
    ) -> None:
        from ish.interfaces.python import remote

        monkeypatch.setattr(remote, "RemoteIsh", lambda settings: Remote("x"))
        settings = Settings(remote="https://docs.example.invalid/mcp")
        assert doctor._remote_session(settings).version == "x"


class TestService:
    class Manager:
        def __init__(self, state=None, fail: str = "") -> None:
            self._state = state
            self.fail = fail

        def state(self):
            if self.fail:
                raise RuntimeError(self.fail)
            return self._state

    @pytest.mark.parametrize(
        ("state", "level"),
        [
            ((True, True, True), doctor.OK),
            ((True, True, False), doctor.INFO),
            ((False, False, False), doctor.INFO),
        ],
    )
    def test_the_service_and_its_trees(self, home: Path, state, level) -> None:
        (check,) = doctor.check_service(self.Manager(ServiceState(*state)))
        assert check.level == level
        assert "watch_trees" in check.detail or check.level == doctor.INFO

    def test_a_disabled_service_says_how_to_enable_it(self, home: Path) -> None:
        (check,) = doctor.check_service(self.Manager(ServiceState(True, False, True)))
        assert check.level == doctor.WARN
        assert check.fix == "Run: ish install service"

    def test_trees_in_watch_trees_are_counted(self, home: Path, monkeypatch) -> None:
        monkeypatch.setenv("ISH_WATCH_TREES", "/a,/b")
        (check,) = doctor.check_service(self.Manager(ServiceState(True, True, True)))
        assert "2 paths in watch_trees" in check.detail

    def test_a_stopped_service_with_paths_to_keep_warns(
        self, home: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_WATCH_TREES", "/a")
        (check,) = doctor.check_service(self.Manager(ServiceState(True, True, False)))
        assert check.level == doctor.WARN
        assert check.fix == "Run: ish daemon restart"

    def test_a_service_of_an_older_ish_says_what_to_run(self, home: Path) -> None:
        manager = self.Manager(ServiceState(True, True, True))
        (check,) = doctor.check_service(manager, "0.1.0")
        assert check.level == doctor.WARN
        assert check.detail == old_service("0.1.0", doctor.version())

    def test_a_service_that_cannot_be_read_warns(self, home: Path) -> None:
        (check,) = doctor.check_service(self.Manager(fail="no systemctl"))
        assert check.level == doctor.WARN

    def test_the_manager_of_this_system_is_the_default(
        self, home: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            bootstrap,
            "build_service_manager",
            lambda: self.Manager(ServiceState(False, False, False)),
        )
        (check,) = doctor.check_service()
        assert check.level == doctor.INFO


class TestReport:
    def test_every_check_runs_in_order(self, home: Path, monkeypatch) -> None:
        monkeypatch.setattr(
            doctor, "check_embedder", lambda s: [doctor.Check("E", doctor.OK, "e")]
        )
        monkeypatch.setattr(
            doctor,
            "check_language_model",
            lambda s: [doctor.Check("L", doctor.OK, "l")],
        )
        monkeypatch.setattr(
            doctor, "check_service", lambda old: [doctor.Check("S", doctor.OK, "s")]
        )
        # The clients of the machine that runs the test are not its subject.
        monkeypatch.setattr(
            doctor, "check_clients", lambda: [doctor.Check("C", doctor.OK, "c")]
        )
        # So are the ish-mcp processes of the machine.
        monkeypatch.setattr(
            doctor, "check_processes", lambda: [doctor.Check("M", doctor.OK, "m")]
        )
        asks, asked = doctor.ask_daemon, []

        def ask(settings: Settings) -> doctor.Asked:
            asked.append(settings)
            return asks(settings)

        monkeypatch.setattr(doctor, "ask_daemon", ask)
        report = doctor.run(home, Session())
        assert len(asked) == 1
        assert [c.area for c in report] == [
            "ish",
            "Config",
            "E",
            "L",
            "Index",
            "Daemon",
            "S",
            "M",
            "C",
            "Remote",
        ]

    def test_a_check_that_breaks_fails_and_the_next_one_runs(self) -> None:
        def broken() -> list[doctor.Check]:
            raise RuntimeError("boom")

        report = doctor.run(
            Path("/fw"),
            Session(),
            checks={
                "embedder": broken,
                "x": lambda: [doctor.Check("X", doctor.OK, "")],
            },
        )
        assert report[0] == doctor.Check(
            "Embedder", doctor.FAIL, "The check failed: boom"
        )
        assert report[1].area == "X"

    def test_the_worst_level_of_a_report(self) -> None:
        def check(level: str) -> doctor.Check:
            return doctor.Check("a", level, "")

        assert doctor.worst([check(doctor.OK), check(doctor.WARN)]) == doctor.WARN
        assert doctor.worst([check(doctor.FAIL), check(doctor.INFO)]) == doctor.FAIL
        assert doctor.worst([]) == doctor.INFO

    def test_the_version_of_a_source_tree_is_unknown(self, monkeypatch) -> None:
        import importlib.metadata

        def missing(_name: str) -> str:
            raise importlib.metadata.PackageNotFoundError

        monkeypatch.setattr(importlib.metadata, "version", missing)
        assert doctor.version() == "unknown"


class Client:
    def __init__(self, name: str, state: installs.State) -> None:
        self.name = name
        self._state = state

    def state(self) -> installs.State:
        return self._state


class TestClients:
    """An update of ish left an older Neovim client, and nothing said so."""

    def test_a_copy_that_is_not_current_says_how_to_renew_it(self) -> None:
        report = doctor.check_clients(
            [
                Client("completion", installs.State(True, "/data/zsh")),
                Client("nvim", installs.State(True, "/data/nvim", current=False)),
                Client("vscode", installs.State(True, "version 0.2.0")),
                Client("emacs", installs.State(True, "/data/emacs")),
            ]
        )
        assert [(check.area, check.level) for check in report] == [
            ("Completion", doctor.OK),
            ("Neovim", doctor.WARN),
            ("VS Code", doctor.OK),
            ("emacs", doctor.OK),
        ]
        assert report[0].detail == "Installed: /data/zsh."
        assert report[1].fix == "Run: ish install nvim"
        assert report[2].detail == "Installed: version 0.2.0."

    def test_a_completion_the_shell_does_not_read_is_a_warning(self) -> None:
        """The completion read as installed in a folder that zsh never reads."""
        state = installs.State(
            True, "/data/zsh", unused="zsh does not read that folder"
        )
        (check,) = doctor.check_clients([Client("completion", state)])
        assert check.level == doctor.WARN
        assert check.detail == (
            "Installed in /data/zsh, but zsh does not read that folder."
        )
        assert check.fix == "Run: ish install completion, and do what it says"

    def test_a_client_that_is_not_installed_gives_no_line(self) -> None:
        assert doctor.check_clients([Client("nvim", installs.State(False))]) == []

    def test_the_clients_of_this_machine_are_the_default(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        monkeypatch.setenv("SHELL", "/bin/zsh")
        monkeypatch.delenv("NVIM_APPNAME", raising=False)
        # The plugin of Claude Code on this machine is not the subject.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))

        def no_program(*_words, **_options):
            raise FileNotFoundError("no zsh and no code in a test")

        # The check must start neither the zsh nor the VS Code of this machine.
        monkeypatch.setattr(installs.subprocess, "run", no_program)
        monkeypatch.setattr(installs.shutil, "which", lambda _name: None)
        assert doctor.check_clients() == []
        installs.Nvim().install()
        (check,) = doctor.check_clients()
        assert (check.area, check.level) == ("Neovim", doctor.OK)


class TestVersion:
    """The report names the version, and a newer one when it is out."""

    def test_no_update_gives_the_version_alone(self) -> None:
        asked: list[bool] = []

        def find(enabled: bool):
            asked.append(enabled)
            return None

        report = doctor.check_version(Settings(check_updates=False), find)
        assert [c.level for c in report] == [doctor.INFO]
        assert asked == [False]

    def test_a_newer_ish_warns_with_the_fix(self) -> None:
        from ish.interfaces.updates import Update

        found = Update("0.17.0", "0.18.0", ("pipx", "upgrade", "x"))
        report = doctor.check_version(Settings(), lambda _on: found)
        assert report[1] == doctor.Check(
            "ish",
            doctor.WARN,
            "ish 0.18.0 is out, and this is 0.17.0.",
            "Run: ish update",
            doctor.UPDATE,
        )

    def test_a_pinned_ish_has_no_repair(self) -> None:
        """ish update leaves a pin, so a button would do nothing."""
        from ish.interfaces.updates import Update

        found = Update("0.17.0", "0.18.0", ("uv", "tool", "x"), pinned="==0.17.0")
        assert doctor.check_version(Settings(), lambda _on: found)[1].repair == ()

    def test_an_ish_of_an_unknown_tool_has_no_repair(self) -> None:
        from ish.interfaces.updates import Update

        found = Update("0.17.0", "0.18.0")
        assert doctor.check_version(Settings(), lambda _on: found)[1].repair == ()

    def test_the_default_asks_the_update_module(self) -> None:
        # The conftest leaves PyPI silent, so no update is found.
        assert len(doctor.check_version(Settings())) == 1


class TestRepair:
    """The Health view could say what was wrong, and could not fix it."""

    def test_each_fix_of_one_command_names_its_repair(
        self, home: Path, monkeypatch
    ) -> None:
        (embedder,) = doctor.check_embedder(Settings(), lambda _s: Embedder("no"))
        (empty,) = doctor.check_index(Path("/fw"), Session(0))
        (broken,) = doctor.check_index(Path("/fw"), Session(fail="locked"))
        (disabled,) = doctor.check_service(
            TestService.Manager(ServiceState(True, False, True))
        )
        (stopped,) = doctor.check_service(
            TestService.Manager(ServiceState(True, True, False))
        )
        (old,) = doctor.check_clients(
            [Client("nvim", installs.State(True, "/data/nvim", current=False))]
        )
        assert embedder.repair == ("setup", "embedding")
        assert empty.repair == broken.repair == ("index", "/fw")
        assert disabled.repair == ("install", "service")
        assert stopped.repair == ()
        assert stopped.fix == "Run: ish watch PATH, then ish daemon restart"
        monkeypatch.setenv("ISH_WATCH_TREES", str(home))
        (stopped,) = doctor.check_service(
            TestService.Manager(ServiceState(True, True, False))
        )
        assert stopped.repair == ("daemon", "restart")
        assert old.repair == ("install", "nvim")

    def test_a_fix_that_needs_a_person_has_no_repair(self, home: Path) -> None:
        """A sign-in asks for a password, and an answer needs consent."""
        state = installs.State(True, "/data/zsh", unused="zsh does not read it")
        (unused,) = doctor.check_clients([Client("completion", state)])
        (model,) = doctor.check_language_model(Settings())
        (remote,) = doctor.check_remote(
            Settings(remote="https://ish.example.com/mcp"),
            lambda _s: (_ for _ in ()).throw(RuntimeError("401")),
        )
        assert unused.repair == model.repair == remote.repair == ()

    def test_it_runs_ish_with_this_interpreter_and_no_input(self) -> None:
        import subprocess
        import sys

        seen: list[tuple[list[str], dict]] = []

        def run(command, **options):
            seen.append((command, options))
            return subprocess.CompletedProcess(command, 0)

        assert doctor.repair(("index", "/fw"), run) is True
        command, options = seen[0]
        assert command[0] == sys.executable
        assert command[-2:] == ["index", "/fw"]
        assert options["stdin"] == subprocess.DEVNULL

    def test_a_command_that_fails_is_false(self) -> None:
        import subprocess

        assert (
            doctor.repair(("update",), lambda c, **o: subprocess.CompletedProcess(c, 1))
            is False
        )

    def test_a_command_that_cannot_start_is_false(self) -> None:
        def run(command, **options):
            raise OSError("no interpreter")

        assert doctor.repair(("update",), run) is False

    def test_the_command_runs_the_line_of_ish(self, tmp_path: Path) -> None:
        """The command is the real one, so a typo in it cannot pass."""
        assert doctor.repair(("--version",)) is True


class TestSeveralServers:
    LAB = "https://lab.example.invalid/mcp"
    DOCS = "https://docs.example.invalid/mcp"

    def test_each_server_has_a_check_that_names_it(self) -> None:
        def connect(settings: Settings) -> Remote:
            if settings.remote == self.LAB:
                raise RuntimeError("401")
            return Remote(doctor.version())

        settings = Settings(remotes=(f"lab={self.LAB}", f"docs={self.DOCS}"))
        lab, docs = doctor.check_remote(settings, connect)
        assert (lab.level, docs.level) == (doctor.FAIL, doctor.OK)
        assert lab.detail.startswith("lab: ")
        assert lab.fix == "Sign in with: ish remote login --url lab"

    def test_a_remote_that_is_no_url_is_checked_too(self) -> None:
        def refuse(_settings: Settings) -> Remote:
            raise RuntimeError("not an http or https URL")

        (check,) = doctor.check_remote(Settings(remote="lab"), refuse)
        assert check.level == doctor.FAIL

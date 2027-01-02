"""Test the window of ``ish gui`` through NiceGUI's simulated user.

The user opens the page in the same process, with no browser, and every
assertion reads the elements of a real page. A fake session keeps the
tests free of a model and a daemon.
"""

import ast
import asyncio
import contextlib
import functools
import gc
import inspect
import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Coroutine, Sequence
from contextlib import ExitStack
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
from nicegui import ui
from nicegui.elements.query import QueryElement
from nicegui.testing.user import User
from nicegui.testing.user_interaction import UserInteraction
from nicegui.testing.user_simulation import user_simulation

from ish import bootstrap
from ish.application.answer import Answer, AnswerBlock, AnswerPart
from ish.application.categories import by_language
from ish.application.division import IndexLeft
from ish.application.files import Files
from ish.application.filters import Filters, build_result_filter, parse_query
from ish.application.freshness import Heard, is_watched, no_index
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.ports.language_model import LanguageModelError
from ish.application.ports.login import LoginError, SignedIn
from ish.application.ports.service_manager import ServiceError, ServiceState
from ish.application.ports.vector_store import StoreBusy, StoreTooNew
from ish.application.preview import Whole
from ish.application.progress import EMBED, Progress
from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange
from ish.domain.match import Match
from ish.interfaces import (
    clipboard,
    doctor,
    editor,
    launcher,
    places,
    refresher,
    updates,
)
from ish.interfaces import daemon_control as control
from ish.interfaces import install as installs
from ish.interfaces import setup as setups
from ish.interfaces.copies import Opening
from ish.interfaces.gui import app, chat, daemon, home, keys, search, source_view, theme
from ish.interfaces.gui import state as gui_state
from ish.interfaces.gui import trees as trees_module
from ish.interfaces.gui.pill import Pill
from ish.interfaces.nothing import Offered, beside_results
from ish.interfaces.python.api import Ish, Reach
from ish.interfaces.python.remote import RemoteIsh
from ish.interfaces.python.session import Reread
from ish.interfaces.vocabulary import state_in_daemon, state_line
from ish.settings import WINDOW, ConfigError, Settings

HOLDS = by_language({"markdown": "doc", "python": "code"})


def chunk(symbol: str, line: int = 1, language: str = "python", **kw) -> Chunk:
    return Chunk(
        path=Path(f"/tree/src/{symbol}.py"),
        text=f"def {symbol}():\n    pass\n",
        kind="function",
        language=language,
        symbol=symbol,
        start_line=line,
        end_line=line + 1,
        **kw,
    )


class FakeSession:
    """Stand in for the Ish session, with the real filter parser."""

    def __init__(
        self,
        chunks: Sequence[Chunk] | None = None,
        *,
        stored: bool = True,
        own: bool | None = None,
        beside: bool = False,
        fail_index: str = "",
        fail_search: str = "",
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.path = self.owner = Path("/tree")
        self.files = Files()
        self._chunks = (
            list(chunks)
            if chunks is not None
            else [
                chunk("alpha"),
                chunk("beta", 5),
            ]
        )
        self._stored = stored
        # Whether an index describes the tree itself, not one below it.
        self.own = stored if own is None else own
        self.forgotten = 0
        # The chunks of the index of another tree, which has one of its own.
        self.owns: dict[Path, int] = {}
        self.count_fails = False
        # Chunks of indexes below the tree, which a search reads with its own.
        self.below_chunks = 0
        # An indexed source beside a tree with no index, which a search reads.
        self._beside = beside
        # What the session says of a folder that the index above leaves out.
        self.outside: str | None = None
        self._fail_index = fail_index
        self._fail_search = fail_search
        self.searched: list[str] = []
        self.indexed = 0
        # Set once the other program that holds the index ends, if there is one.
        self.other: threading.Event | None = None
        self.looks = 0
        self.asked: list[str] = []
        self.answer: Callable[..., Answer] | None = None
        # When the last complete check of each index of the tree ended. A refresh
        # moves that of the tree itself. None gives an old one of the tree.
        self.checked: dict[Path, float | None] | None = None
        self.listing_fails = False
        self.closed = False
        # The lines of each file that a source of a kept chat reads again.
        self.rereads: dict[Path, Reread] = {}
        # The refresh behind the views: how often it ran, the steps it
        # gives, what holds it, and why it fails.
        self.refreshed = 0
        self.refresh_steps: list[Progress] = []
        self.refresh_hold: threading.Event | None = None
        # The steps after the hold, as an embedder gives them once it answers.
        self.steps_after_hold: list[Progress] = []
        # What holds the first read of what is stored, as a slow disk does.
        self.listing_hold: threading.Event | None = None
        self.fail_refresh = ""
        # Why this ish must not write the index, as reach() and index() say it.
        self.left: str | None = None
        self._pending = 0
        self.wrote_closed = False

    refresh_waits = False

    # What the daemon said last to this session.
    heard: Heard | None = None

    def hang_up(self) -> None:
        """Hold no call of a daemon."""

    def encodings_of(self, path: Path, chunk: Chunk | None = None) -> tuple[str, ...]:
        return self.settings.encodings

    def stored(self) -> bool:
        return self._stored

    def has_own_index(self) -> bool:
        return self.own

    def own_chunks(self) -> int:
        return len(self._chunks) if self.own else 0

    def index_exists(self, path: Path) -> bool:
        return self.own if path == self.path else path in self.owns

    def index_chunks(self, path: Path) -> int:
        if self.count_fails:
            raise OSError("unable to open database file")
        return len(self._chunks) if path == self.path else self.owns.get(path, 0)

    def forget_own(self) -> dict[Path, list[Path]]:
        if not self.own:
            raise LookupError(f"No stored index describes {self.path} itself.")
        self.forgotten += 1
        self.own = self._stored = False
        return {self.path: []}

    def refresh_pending(self) -> ExitStack:
        self._pending += 1
        marked = ExitStack()
        marked.callback(self._settled)
        return marked

    def _settled(self) -> None:
        self._pending -= 1

    @property
    def refreshing(self) -> bool:
        return self._pending > 0

    def refresh(self, on_progress=None) -> int:
        self.refreshed += 1
        for step in self.refresh_steps:
            on_progress(step)
        if self.refresh_hold is not None:
            self.refresh_hold.wait(timeout=THREAD_SECONDS)
        for step in self.steps_after_hold:
            on_progress(step)
        # The refresh writes what it read: a closed store would fail here.
        self.wrote_closed = self.wrote_closed or self.closed
        if self.fail_refresh:
            raise RuntimeError(self.fail_refresh)
        if self.left is None and self.checked is None:
            self._was_checked()
        return len(self._chunks)

    def _was_checked(self) -> None:
        if self.checked is None or self.path in self.checked:
            self.checked = {**(self.checked or {}), self.path: time.time()}

    def warm(self) -> None:
        pass

    def left_out(self, found: Sequence[Chunk] = ()) -> str | None:
        return self.outside

    def index_stamp(self) -> int:
        return 0

    def outer_configs(self) -> dict[Path, object]:
        return {}

    def reach(self) -> Reach:
        missing = None if self._stored else no_index(self.path)
        return Reach(missing, missing is not None and self._beside, left=self.left)

    def chunks(self, query: str = "") -> list[Chunk]:
        if self.listing_hold is not None:
            self.listing_hold.wait(timeout=THREAD_SECONDS)
        if not (self._stored or self._beside):
            return []
        keep = build_result_filter(self.filters_of(query), HOLDS)
        return [c for c in self._chunks if keep is None or keep(c)]

    def filters_of(self, query: str = "") -> Filters:
        return parse_query(query)[1].or_else(Filters())

    def beside_results(self, query: str, *, offered: Offered) -> str | None:
        return beside_results(self.filters_of(query), offered)

    def search(self, query: str, limit: int = 5):
        if self._fail_search:
            raise RuntimeError(self._fail_search)
        text, _ = parse_query(query)
        self.searched.append(text)
        return [Match(c, 0.9) for c in self.chunks(query) if text in c.symbol][:limit]

    def index(self, on_progress=None, *, wait: bool = True) -> int:
        assert not wait, "a window ends no wait of this call"
        if self.other is not None and not self.other.is_set():
            self.looks += 1
            raise StoreBusy("Another ish writes the index.")
        self.indexed += 1
        if on_progress is not None:
            on_progress(Progress(EMBED, done=1, total=2))
        if self.left is not None:
            raise IndexLeft(self.left, self.path)
        if self._fail_index:
            raise RuntimeError(self._fail_index)
        self._stored = True
        self._was_checked()
        return len(self._chunks)

    def status(self) -> dict[str, object]:
        if not self._stored:
            return {
                "chunks": 0,
                "files": 0,
                "languages": {},
                "missing": no_index(self.path),
            }
        return {
            "chunks": len(self._chunks) + self.below_chunks,
            "files": 2,
            "languages": {"python": len(self._chunks)},
            "missing": None,
        }

    def checks(self) -> dict[Path, float | None]:
        if not self._stored:
            return {}
        old = {self.path: time.time() - 7200}
        return old if self.checked is None else self.checked

    def held(self) -> int:
        return len(self._chunks) + self.below_chunks if self._stored else 0

    def close(self) -> None:
        self.closed = True

    def entries(self, kind: str) -> list[dict]:
        return self.listing(kind)

    # Show and open a source as the session of a tree here does.
    preview = Ish.preview
    opening = Ish.opening
    whole = Ish.whole

    def listing(self, kind: str) -> list[dict[str, object]]:
        if self.listing_fails:
            raise RuntimeError("no index")
        names = {"types": ["code", "doc"], "labels": ["hwe", "sys"]}[kind]
        return [{"name": name, "chunks": 1} for name in names]

    def text_of(self, chunk: Chunk) -> str | None:
        return f"slide text of {chunk.symbol}"

    def reread(self, chunk: Chunk) -> Reread:
        gone = Reread(None, f"{chunk.path.name} is gone from the tree.")
        return self.rereads.get(chunk.path, gone)

    def complete(self, text: str) -> str:
        return "type:" if text == "ty" else text

    def candidates(self, text: str) -> list[str]:
        return ["code", "doc"] if text == "type:" else []

    # How often a read of the values of a filter ran, and what each gives.
    values_read = 0
    offers: dict[str, list[str]] = {}

    def values(self, key: str) -> list[str]:
        self.values_read += 1
        return self.offers.get(key, [])

    def prepare(self, brief: bool = False) -> None:
        pass

    def models(self) -> tuple[str, ...]:
        if getattr(self, "no_model", False):
            raise LanguageModelError("No language model is set.")
        return ("sonnet", "haiku")

    # No test keeps a chat unless it gives a store.
    place = "/tree"

    def chat_store(self):
        return None

    def title(self, turn: object) -> str:
        return getattr(self, "titled", "")

    def query_for(self, question: str, history: str, stop=None) -> str:
        return question

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def kind_of(self, chunk: Chunk) -> str:
        return "code"

    def ask(self, question: str, **kwargs: Any) -> Answer:
        self.asked.append(question)
        assert self.answer is not None
        return self.answer(question, **kwargs)


class FakeService:
    """Stand in for the manager of services of the system."""

    def __init__(self, state: ServiceState | None = None, fail: str = "") -> None:
        self._state = state or ServiceState(False, False, False)
        self.fail = fail
        self.calls: list[tuple] = []

    def state(self) -> ServiceState:
        return self._state

    def _step(self, *step) -> None:
        if self.fail:
            raise ServiceError(self.fail)
        self.calls.append(step)

    def install(self, path: str) -> None:
        self._step("install", path)
        self._state = ServiceState(True, True, True)

    def uninstall(self) -> None:
        self._step("uninstall")
        self._state = ServiceState(False, False, False)

    def start(self) -> None:
        self._step("start")

    def stop(self) -> None:
        self._step("stop")

    def restart(self) -> None:
        self._step("restart")


async def opened_all() -> None:
    """Wait until each Open of the window read its source and ran its program.

    The window reads a source on the thread of the lists, then opens it
    from the loop.
    """
    from nicegui import background_tasks

    tasks = [t for t in background_tasks.running_tasks if t.get_name() == app.OPEN_TASK]
    await asyncio.gather(*tasks)


def help_key(user: User, window: app.Window) -> None:
    """Press F1, or ``?`` outside a text field, as the page reports it."""
    layout = window.anchor.client.layout
    UserInteraction(user, {layout}, None).trigger(keys.KEYS_EVENT)


async def view_read() -> None:
    """Wait until the source view read its file and drew it."""
    from nicegui import background_tasks

    tasks = [
        t
        for t in background_tasks.running_tasks
        if t.get_name() == source_view.VIEW_TASK
    ]
    await asyncio.gather(*tasks)


class Opened:
    """Record each editor command in place of running it."""

    def __init__(self) -> None:
        self.commands: list[tuple[list[str] | None, Path]] = []
        self.folders: list[Path | None] = []

    def __call__(
        self, words: list[str] | None, file: Path, cwd: Path | None = None
    ) -> None:
        self.commands.append((words, file))
        self.folders.append(cwd)


class Ran:
    """Stand in for a program that ``editor.start`` ran: it ends as *reason* says."""

    def __init__(self, program: str = "xdg-open", reason: str = "") -> None:
        self.program = program
        self.reason = reason
        self.said = f"Opened with {program}."

    def failure(self, timeout: float = 0.0) -> str:
        return self.reason


class FakeTarget:
    """Stand in for one target of ish install."""

    def __init__(
        self, name: str, state: installs.State | None = None, fail: str = ""
    ) -> None:
        self.name = name
        self.summary = f"what {name} is"
        self._state = state or installs.State(False)
        self.fail = fail
        self.calls: list[str] = []

    def state(self) -> installs.State:
        return self._state

    def install(self) -> list[str]:
        if self.fail:
            raise installs.InstallError(self.fail)
        self.calls.append("install")
        self._state = installs.State(True, f"/home/me/{self.name}")
        return [f"Wrote /home/me/{self.name}", "  fpath=(/home/me $fpath)"]

    def uninstall(self) -> list[str]:
        self.calls.append("uninstall")
        self._state = installs.State(False)
        return [f"Removed /home/me/{self.name}"]


def simulate(
    session: FakeSession,
    test: Callable[[User, app.Window], Coroutine[Any, Any, None]],
    tmp_path: Path,
    **window: Any,
) -> None:
    """Open the window of *session* for a simulated user, and run *test*."""
    window.setdefault("state_path", tmp_path / "state" / "gui.json")
    window.setdefault("service_manager", FakeService())
    # No test reads the login file of the machine it runs on.
    window.setdefault("make_login", lambda _settings: Desk())
    # A launcher that exists, so the window asks for none.
    window.setdefault("launcher_at", lambda _tree: tmp_path)
    window.setdefault("start", Opened())
    # No test writes to the home directory of the machine it runs on.
    window.setdefault("install_targets", lambda _tree: {})
    # No test asks PyPI, or finds an update it did not set up.
    window.setdefault("find_update", lambda: None)
    # No test runs a command of ish to repair what Health found, or runs
    # the checks of the machine it runs on.
    window.setdefault("repair", lambda _words: False)
    window.setdefault("checks", lambda _path, _session: [])
    # No test reads the setup of the machine it runs on.
    window.setdefault("setup_steps", [])
    window.setdefault("load", Settings)
    # A window with no state and no config opens on Setup. A test opens
    # on the view it names, or on the default one.
    window.setdefault("first_run", False)
    built = app.Window(
        session, config_path=tmp_path / "config.toml", debounce_ms=0, **window
    )

    async def go() -> None:
        async with user_simulation(built.build) as user:
            await user.open("/")
            await test(user, built)

    asyncio.run(go())


def daemon_says(*trees: TreeState, **changes: Any) -> Any:
    """Let the daemon of the test run, and say *trees* of its indexes."""
    local: Any = bootstrap.build_daemon()
    here = Path(sys.prefix)
    state = DaemonState("1.2.3", 42, here, time.time() - 7200, "host", here, None)
    local.runs(replace(state, trees=trees, **changes))
    return local


def at_step(tree: Path, step: Progress, **state: Any) -> TreeState:
    """Return the state of *tree* while the daemon is at *step* of its refresh."""
    return TreeState(tree, Phase.REFRESHING, step.stage, step.done, step.total, **state)


async def ready(window: app.Window) -> None:
    """Wait until the index of the window is open and its first listing shows.

    `open_index()` sets `_ready` before it awaits the first listing. A test
    that searches in that gap makes the window drop the listing.
    """
    for _ in range(100):
        if window.listed:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"The index never opened: {window.status.text}")


def labels(window: app.Window) -> list[str]:
    return [m.chunk.symbol for m in window.search_view.results]


async def every_chunk(window: app.Window) -> None:
    """Search for a letter each chunk of the fake session holds in its name."""
    await ready(window)
    await window.search_view.search_now("a")


def side_of(window: app.Window) -> str:
    """Return the side the switch marks: local or server."""
    view = window.search_view
    on = [b for b in (view.local_button, view.server_button) if "ish-on" in b.classes]
    assert len(on) == 1
    return "server" if on[0] is view.server_button else "local"


async def typed(window: app.Window, query: str, *symbols: str) -> None:
    """Type *query* as a person does, and wait for the results to show *symbols*."""
    window.search_view.query.set_value(query)
    for _ in range(100):
        if labels(window) == list(symbols):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{query!r} showed {labels(window)}")


class TestStartup:
    def test_the_stored_count_shows_before_the_refresh(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see("2 chunks", marker="status")
            assert window.search_view.empty_shown
            assert labels(window) == []

        simulate(FakeSession(), test, tmp_path)

    def test_a_tree_with_no_index_says_so_and_indexes_nothing(
        self, tmp_path: Path
    ) -> None:
        """An index run took minutes at every start, until Refresh asked for it."""
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see(no_index(Path("/tree")), marker="status")
            assert session.indexed == 0
            assert labels(window) == []

        simulate(session, test, tmp_path)

    def test_a_partial_answer_shows_the_place_and_the_note(
        self, tmp_path: Path
    ) -> None:
        """The window reads the place beside a tree with no index, and says so."""
        session = FakeSession(stored=False, beside=True)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            note = no_index(Path("/tree"))
            # The tree itself holds no chunk, so the note says it all.
            await user.should_see(note, marker="status")
            assert window.status.text == note
            await window.search_view.search_now("a")
            await user.should_see(f"2 results. {note}", marker="status")
            assert labels(window)
            assert session.indexed == 0

        simulate(session, test, tmp_path)

    def test_the_index_of_a_newer_ish_shows_after_the_count(
        self, tmp_path: Path
    ) -> None:
        """Refresh reads the other indexes, so the note stays after it."""
        text = "A newer ish wrote the index of /tree/a. Update ish to read it."

        class Older(FakeSession):
            opened = False

            def chunks(self, query: str = "") -> list[Chunk]:
                self.opened = True
                return super().chunks(query)

            def reach(self) -> Reach:
                # Only an open finds a damaged index.
                return Reach(unread=text if self.opened else None)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see(f"2 chunks. {text}", marker="status")
            await window.trees_view.refresh()
            await window.search_view.search_now("a")
            await user.should_see(f"2 results. {text}", marker="status")

        simulate(Older(), test, tmp_path)

    def test_the_tree_status_names_a_tree_with_no_index(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.trees_view.show_tree_status()
            await user.should_see("0 chunks in 0 files")
            await user.should_see(no_index(Path("/tree")), marker="tree")

        simulate(session, test, tmp_path)

    def test_an_empty_index_says_it_holds_no_chunk(self, tmp_path: Path) -> None:
        session = FakeSession(chunks=[])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see("The index holds no chunk yet.", marker="status")
            assert session.indexed == 0

        simulate(session, test, tmp_path)

    def test_a_folder_that_the_index_above_leaves_out(self, tmp_path: Path) -> None:
        """Another folder of the tree can fill the index, and none of this one."""
        session = FakeSession(chunks=[])
        session.outside = "The index of /tree holds nothing of /tree/gen."

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see(session.outside, marker="status")
            user.find(marker="query").type("bet")
            await user.should_see(f"0 results. {session.outside}", marker="status")
            session.outside = "It still holds nothing."
            await window.trees_view.refresh()
            assert window.note == "It still holds nothing."
            session.outside = None
            await window.trees_view.refresh()
            assert window.note is None

        simulate(session, test, tmp_path)

    def test_an_index_that_cannot_be_read_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()

        def broken(query: str = "") -> list[Chunk]:
            raise RuntimeError("disk full")

        session.chunks = broken

        async def test(user: User, window: app.Window) -> None:
            await user.should_see("Cannot read the index: disk full")

        simulate(session, test, tmp_path)

    def test_a_refresh_that_fails_says_why(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.trees_view.refresh()
            await user.should_see("Error building the index: disk full")

        simulate(FakeSession(fail_index="disk full"), test, tmp_path)

    def test_the_trees_view_shows_what_the_index_holds(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see("2 chunks in 2 files", marker="tree")
            await user.should_see("python 2")

        simulate(session, test, tmp_path)


class TestSearch:
    def test_typing_shows_the_ranked_results(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="query").type("bet")
            await user.should_see("1 result", marker="status")
            assert labels(window) == ["beta"]
            row = window.search_view._rows[0].content
            assert '<span class="ish-kind">function</span>' in row
            assert '<span class="ish-sym">beta</span>' in row
            assert '<span class="ish-lines">5-6</span>' in row
            assert 'aria-label="Score 0.90" style="--ish-fill: 90%"' in row
            assert "bet" in session.searched
            assert session.indexed == 0

        simulate(session, test, tmp_path)

    def test_a_query_of_filters_alone_lists_what_they_allow(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession([chunk("alpha"), chunk("guide", language="markdown")])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("type:doc")
            assert labels(window) == ["guide"]
            await user.should_see("1 of 1 chunks", marker="status")

        simulate(session, test, tmp_path)

    def test_a_search_before_the_refresh_reads_what_is_stored(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window._ready = False
            await typed(window, "bet", "beta")
            assert "bet" in session.searched

        simulate(session, test, tmp_path)

    def test_nothing_found_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("zzz")
            await user.should_see("No results for zzz.", marker="no-results")
            assert window.search_view.title.text == ""
            assert not window.search_view.head.visible

        simulate(FakeSession(), test, tmp_path)

    def test_a_half_typed_filter_is_no_error(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            before = labels(window)
            await window.search_view.search_now("under:/*")
            assert "failed" not in window.status.text
            assert labels(window) == before

        simulate(FakeSession(), test, tmp_path)

    def test_a_search_that_fails_says_why(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("alpha")
            await user.should_see("The search failed: no daemon", marker="status")

        session = FakeSession(fail_search="no daemon")
        simulate(session, test, tmp_path)

    def test_only_the_newest_query_shows(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.search_view.debounce = 0.05
            first = asyncio.create_task(window.search_view.search("alp"))
            await asyncio.sleep(0)
            await window.search_view.search("bet")
            await first
            assert labels(window) == ["beta"]
            assert "alp" not in session.searched

        simulate(session, test, tmp_path)

    def test_a_query_before_the_index_opens_waits_for_it(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False, fail_index="not yet")

        async def test(user: User, window: app.Window) -> None:
            await window.search_view.search_now("alp")
            assert session.searched == []
            assert window.search_view.results == []

        simulate(session, test, tmp_path)

    def test_a_replaced_query_is_dropped_on_the_thread(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.search_view._generation = 5
            assert window.search_view._find_if_current(4, "alp", True) is None

        simulate(FakeSession(), test, tmp_path)

    def test_a_result_that_lands_after_a_newer_query_is_dropped(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        held = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            real = session.search

            def slow(query: str, limit: int = 5):
                held.wait(2)
                return real(query, limit)

            await window.search_view.search_now("a")
            session.search = slow
            late = asyncio.create_task(window.search_view.search_now("alp"))
            await asyncio.sleep(0.05)
            window.search_view._generation += 1
            held.set()
            await late
            assert labels(window) == ["alpha", "beta"]

        simulate(session, test, tmp_path)

    def test_tab_finishes_a_filter_word_and_names_the_choices(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="query").type("ty").trigger("keydown", {"complete": True})
            assert window.search_view.query.value == "type:"
            await user.should_see("code  doc")
            # With nothing to finish and no choice, Tab moves the focus on.
            sent: list[str] = []
            window.search_view.query.client.run_javascript = (
                lambda code, *args, **kwargs: sent.append(code)
            )
            window.search_view.query.set_value("lang:zzz")
            with user:
                window.search_view.complete()
            assert window.search_view.query.value == "lang:zzz"
            assert sent[-1] == search.NEXT_CONTROL_SCRIPT

        simulate(FakeSession(), test, tmp_path)


class TestPreview:
    def test_the_first_result_shows_highlighted_with_its_lines(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            assert view.crumb.text == "src  /  alpha.py"
            assert view.title.text == "alpha"
            assert view.meta.text == "function · lines 1–2"
            assert 'class="ish-code"' in window.search_view.preview.content
            assert ">alpha<" in window.search_view.preview.content

        simulate(FakeSession(), test, tmp_path)

    def test_the_arrows_move_the_mark(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="query").trigger("keydown.down")
            assert window.search_view.selected == 1
            assert window.search_view.title.text == "beta"
            user.find(marker="query").trigger("keydown.down")
            assert window.search_view.selected == 1
            user.find(marker="query").trigger("keydown.up")
            assert window.search_view.selected == 0
            window.search_view.select(9)
            assert window.search_view.selected == 0

        simulate(FakeSession(), test, tmp_path)

    def test_no_results_move_nothing(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.search_view.move(1)
            assert window.search_view.selected == -1

        simulate(FakeSession(stored=False, fail_index="x"), test, tmp_path)

    def test_a_slide_shows_the_text_its_parser_gives(self, tmp_path: Path) -> None:
        slide = replace(chunk("deck"), place=SlideRange(3, 3))

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("deck")
            assert window.search_view.meta.text == "function · #slide=3"
            assert ">deck</span>" in window.search_view.preview.content
            assert ">slide</span>" in window.search_view.preview.content

        simulate(FakeSession([slide]), test, tmp_path)

    def test_asciidoc_is_highlighted_as_markdown(self) -> None:
        """Pygments has no AsciiDoc lexer, so a spec showed as plain text."""
        html = app.code_html("Set `WDT_CTRL` to *one*.", "asciidoc", 1)
        assert '<span class="sb">`WDT_CTRL`</span>' in html

    def test_a_source_links_nowhere_so_no_click_leaves_the_window(self) -> None:
        from ish.interfaces import conversation

        assert conversation._no_link(chunk("alpha")) == ""

    def test_a_marked_line_is_no_hit_on_its_own(self) -> None:
        html = app.code_html("a = 1\nb = 2\nc = 3\n", "python", 1, [2])
        assert html.count('class="ish-mark"') == 1
        assert '<span class="ish-mark"><span class="linenos">2' in html
        assert "ish-lit" not in html

    def test_a_hit_sits_inside_the_mark_of_its_line(self) -> None:
        html = app.code_html("a = 1\nb = 2\nc = 3\n", "python", 1, [1, 2, 3], [2])
        assert html.count('class="ish-mark"') == 3
        assert html.count('class="ish-lit"') == 1
        assert (
            '<span class="ish-mark"><span class="ish-lit"><span class="linenos">2'
            in html
        )

    def test_each_line_of_a_result_is_marked_and_the_query_picks_the_hits(self) -> None:
        html = app.marked_code("one\nrank here\nthree\n", "text", 5, "rank")
        assert html.count('class="ish-mark"') == 3
        assert html.count('class="ish-lit"') == 1
        assert '<span class="ish-lit"><span class="linenos">6</span>' in html

    def test_a_result_with_no_query_is_marked_with_no_hit(self) -> None:
        html = app.marked_code("one\ntwo\n", "text", 5)
        assert html.count('class="ish-mark"') == 2
        assert "ish-lit" not in html

    def test_a_marked_text_stays_escaped(self) -> None:
        html = app.marked_code("<b>x</b>\n", "text", 1, "x")
        assert "<b>" not in html
        assert "&lt;b&gt;" in html

    def test_a_language_pygments_does_not_know_shows_as_text(self) -> None:
        html = app.code_html("<b>", "no-such-language", 4)
        assert "&lt;b&gt;" in html
        assert "4" in html


class TestEditor:
    def test_a_slow_read_runs_off_the_loop_of_the_window(self, tmp_path: Path) -> None:
        """Open of a source of a server held the loop while the server read it.

        The read of a whole file is a call to a server, which can take
        seconds. The window reads on the thread of the lists, and says so.
        """
        from ish.interfaces.copies import OPENING

        opened = Opened()
        go = threading.Event()
        threads: list[str] = []
        session = FakeSession()

        def opening(found: Chunk, sent: str | None = None):
            threads.append(threading.current_thread().name)
            go.wait(5)
            return Ish.opening(session, found, sent)  # type: ignore[arg-type]

        session.opening = opening  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(chunk("beta"))
            # The click returned while the read waits, and the window draws.
            assert opened.commands == []
            await user.should_see(OPENING)
            go.set()
            await opened_all()
            assert threads == ["ish-gui-filters"]
            assert opened.commands == [
                (["xdg-open", "/tree/src/beta.py"], Path("/tree/src/beta.py"))
            ]

        simulate(session, test, tmp_path, start=opened)

    def test_a_read_that_fails_says_why_and_opens_nothing(self, tmp_path: Path) -> None:
        opened = Opened()
        session = FakeSession()

        def opening(found: Chunk, sent: str | None = None):
            raise OSError("the server went away")

        session.opening = opening  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(chunk("beta"))
            await opened_all()
            await user.should_see("Cannot open the source: the server went away")
            assert opened.commands == []

        simulate(session, test, tmp_path, start=opened)

    def test_a_program_that_fails_soon_after_its_start_says_why(
        self, tmp_path: Path
    ) -> None:
        """Only "Reading the source to open it..." showed when xdg-open ended with 4."""
        reason = "xdg-open ended with code 4. Reason: no display. " + editor.EDITOR_HINT

        def start(_words, _file, _cwd=None) -> Ran:
            return Ran(reason=reason)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(chunk("beta"))
            await opened_all()
            await user.should_see("xdg-open ended with code 4. Reason: no display.")
            await user.should_see("foot nvim +{line} {file}")

        simulate(FakeSession(), test, tmp_path, start=start)

    def test_an_open_that_works_says_what_opened_and_with_what(
        self, tmp_path: Path
    ) -> None:
        """The program exited 0 for an editor no terminal showed, and the last
        words of the window were "Reading the source to open it..."."""

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(chunk("beta"))
            await opened_all()
            await user.should_see("Opened beta.py with xdg-open.")

        simulate(FakeSession(), test, tmp_path)

    def test_an_open_names_the_program_of_the_editor_setting(
        self, tmp_path: Path
    ) -> None:
        def start(_words, _file, _cwd=None) -> Ran:
            return Ran()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(chunk("beta"))
            await opened_all()
            await user.should_see("Opened beta.py with hx.")

        settings = replace(Settings(), editor="hx {file}:{line}")
        simulate(FakeSession(settings=settings), test, tmp_path, start=start)

    def test_the_wait_for_a_program_runs_on_a_daemon_thread_of_its_own(
        self, tmp_path: Path
    ) -> None:
        """A pool thread made a quit wait for the program to settle."""
        threads: list[threading.Thread] = []
        go = threading.Event()

        class Slow(Ran):
            def failure(self, timeout: float = 0.0) -> str:
                threads.append(threading.current_thread())
                go.wait(5)
                return ""

        def start(_words, _file, _cwd=None) -> Ran:
            return Slow()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(chunk("beta"))
                window.open_in_editor(chunk("alpha"))
            for _ in range(100):
                if len(threads) == 2:
                    break
                await asyncio.sleep(0.02)
            # Both waits run at once: neither waits for the other.
            assert len(threads) == 2
            assert all(t.daemon for t in threads)
            assert all(t.name == "ish-gui-open-wait" for t in threads)
            go.set()
            await opened_all()

        simulate(FakeSession(), test, tmp_path, start=start)

    def test_a_start_that_raises_anything_says_so(self, tmp_path: Path) -> None:
        """An error that is no EditorError ended the task, and nobody read it."""

        def start(_words, _file, _cwd=None) -> None:
            raise ValueError("embedded null byte")

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(chunk("beta"))
            await opened_all()
            await user.should_see("Cannot open the source: embedded null byte")

        simulate(FakeSession(), test, tmp_path, start=start)

    def test_a_card_the_panel_drew_again_still_opens_its_source(
        self, tmp_path: Path
    ) -> None:
        """The slot of a deleted card still shows the notices of its Open."""
        opened, go = Opened(), threading.Event()
        found = Opening(Path("/tree/src/beta.py"), 3)

        def where() -> Opening:
            go.wait(5)
            return found

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                with ui.column() as card:
                    window.open_from(chunk("beta"), where)
                card.clear()
                card.delete()
            go.set()
            await opened_all()
            assert opened.commands == [
                (["xdg-open", "/tree/src/beta.py"], Path("/tree/src/beta.py"))
            ]

        simulate(FakeSession(), test, tmp_path, start=opened)

    def test_enter_opens_the_marked_result_at_its_line(self, tmp_path: Path) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="query").trigger("keydown.down")
            user.find(marker="query").trigger("keydown.enter")
            await opened_all()
            assert opened.commands == [
                (["xdg-open", "/tree/src/beta.py"], Path("/tree/src/beta.py"))
            ]

        simulate(FakeSession(), test, tmp_path, start=opened)

    def test_an_editor_starts_in_the_folder_of_the_tree(self, tmp_path: Path) -> None:
        """A Neovim the launcher started sat in home, so each click opened another."""
        opened = Opened()
        session = FakeSession([replace(chunk("alpha"), path=tmp_path / "a.py")])
        session.path = tmp_path

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.search_view.open_selected()
                window.open_in_editor(chunk("beta"))
            await opened_all()
            assert opened.folders == [tmp_path, Path("/tree/src")]

        simulate(session, test, tmp_path, start=opened)

    def test_a_click_on_the_marked_result_shows_its_file_in_the_window(
        self, tmp_path: Path
    ) -> None:
        opened = Opened()
        settings = replace(Settings(), editor="code -g {file}:{line}")

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="result-1").click()
            assert window.search_view.selected == 1
            assert window.source_view.dialog is None
            user.find(marker="result-1").click()
            await view_read()
            assert window.source_view.dialog.value
            # The window starts no program for a click.
            assert opened.commands == []

        simulate(FakeSession(settings=settings), test, tmp_path, start=opened)

    def test_a_second_open_of_a_source_that_still_reads_starts_no_second_editor(
        self, tmp_path: Path
    ) -> None:
        """Each Open of the marked result started an editor while the read ran."""
        opened, go = Opened(), threading.Event()
        session = FakeSession(
            settings=replace(Settings(), editor="code -g {file}:{line}")
        )
        here = session.opening

        def opening(chunk: Chunk, sent: str | None = None):
            go.wait(5)
            return here(chunk, sent)

        session.opening = opening  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="result-1").click()
            with user:
                for _ in range(3):
                    window.search_view.open_selected()
            go.set()
            await opened_all()
            assert [words for words, _ in opened.commands] == [
                ["code", "-g", "/tree/src/beta.py:5"]
            ]
            with user:
                window.search_view.open_selected()
            await opened_all()
            assert len(opened.commands) == 2

        simulate(session, test, tmp_path, start=opened)

    def test_the_button_opens_the_marked_result(self, tmp_path: Path) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Open in editor").click()
            await opened_all()
            assert len(opened.commands) == 1

        simulate(FakeSession(), test, tmp_path, start=opened)

    def test_an_editor_that_cannot_run_says_why(self, tmp_path: Path) -> None:
        def fail(_words, _file, _cwd=None) -> None:
            raise editor.EditorError("Cannot run hx")

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.search_view.open_selected()
            await user.should_see("Cannot run hx")

        simulate(FakeSession(), test, tmp_path, start=fail)

    def test_an_office_file_opens_in_its_own_program(self, tmp_path: Path) -> None:
        """A deck went to the editor at a line, as a zip it cannot read."""
        opened = Opened()
        deck = replace(
            chunk("plan"), path=tmp_path / "plan.pptx", place=SlideRange(3, 3)
        )

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            with user:
                window.open_in_editor(deck)
            await opened_all()
            assert opened.commands == [
                (["xdg-open", str(tmp_path / "plan.pptx")], tmp_path / "plan.pptx")
            ]
            await opened_all()
            assert opened.folders == [tmp_path]

        settings = replace(Settings(), editor="nvim-at {file}:{line}")
        simulate(FakeSession(settings=settings), test, tmp_path, start=opened)

    def test_an_office_file_that_cannot_open_says_why(self, tmp_path: Path) -> None:
        deck = replace(chunk("plan"), place=SlideRange(3, 3))

        def fail(_words, _file, _cwd=None) -> None:
            raise editor.EditorError("Cannot run xdg-open")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.open_in_editor(deck)
            await user.should_see("Cannot run xdg-open")

        simulate(FakeSession(), test, tmp_path, start=fail)

    def test_nothing_marked_opens_nothing(self, tmp_path: Path) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.search_view.open_selected()
            window.search_view.copy_path()
            await opened_all()
            assert opened.commands == []

        simulate(
            FakeSession(stored=False, fail_index="x"), test, tmp_path, start=opened
        )

    def test_copy_path_copies_the_path_and_line(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Copy path").click()
            await user.should_see("Copied")

        simulate(FakeSession(), test, tmp_path)


def marked_place(window: app.Window) -> str:
    """Return the marked result of Search as ``path:line``."""
    view = window.search_view
    chunk = view.results[view.selected].chunk
    return f"{chunk.path}:{chunk.start_line}"


class TestCopyInTheWindowNeverUsesThePage:
    """A desktop window copies from Python, never through ``navigator.clipboard``.

    In a Qt window of pywebview, the Clipboard API of the page asks for a
    permission. The handler of pywebview raises in a slot of PyQt6, and
    PyQt6 ends the process of the window.
    """

    def test_copy_path_in_a_window_goes_to_the_system_clipboard(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        system: list[str] = []
        page: list[str] = []
        monkeypatch.setattr(clipboard, "copy", system.append)
        monkeypatch.setattr(ui.clipboard, "write", page.append)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Copy path").click()
            await user.should_see("Copied")
            assert system == [marked_place(window)]
            assert page == []

        simulate(FakeSession(), test, tmp_path, native=True)

    def test_copy_path_in_a_browser_goes_through_the_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        system: list[str] = []
        page: list[str] = []
        monkeypatch.setattr(clipboard, "copy", system.append)
        monkeypatch.setattr(ui.clipboard, "write", page.append)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Copy path").click()
            await user.should_see("Copied")
            assert page == [marked_place(window)]
            assert system == []

        simulate(FakeSession(), test, tmp_path, native=False)

    def test_a_failed_copy_says_why_and_the_window_goes_on(
        self, tmp_path: Path
    ) -> None:
        tries: list[str] = []

        def fail(text: str) -> None:
            tries.append(text)
            raise clipboard.ClipboardError("xclip exited with status 1.")

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Copy path").click()
            await user.should_see("Could not copy: xclip exited with status 1.")
            user.find("Copy path").click()
            await until(lambda: len(tries) == 2, "The second copy never ran.")
            assert tries == [marked_place(window)] * 2

        simulate(FakeSession(), test, tmp_path, native=True, copy_text=fail)

    def test_a_command_that_hangs_never_holds_the_window(self, tmp_path: Path) -> None:
        release = threading.Event()
        copied: list[str] = []

        def slow(text: str) -> None:
            assert release.wait(5)
            copied.append(text)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Copy path").click()
            with user:
                ui.notify("The window answers.")
            await user.should_see("The window answers.")
            assert copied == []
            release.set()
            await user.should_see("Copied")
            assert copied == [marked_place(window)]

        simulate(FakeSession(), test, tmp_path, native=True, copy_text=slow)


# The calls that copy through the Clipboard API of the page.
PAGE_COPY = ("ui.code(", "ui.clipboard", "navigator.clipboard")


def page_copies(source: str) -> list[tuple[int, str]]:
    """Return each line of *source* that copies through the page.

    It leaves out the lines of ``_page_copy``.
    """
    allowed: set[int] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == "_page_copy":
            allowed.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return [
        (number, line.strip())
        for number, line in enumerate(source.splitlines(), 1)
        if number not in allowed and any(call in line for call in PAGE_COPY)
    ]


class TestNoModuleOfTheWindowCopiesThroughThePage:
    """Only ``_page_copy`` of the window copies through the page.

    The walk of the elements of a window sees what one test built. It
    misses a dialog built later, and a call of ``run_javascript``.
    """

    def test_no_module_of_the_gui_copies_through_the_page(self) -> None:
        folder = Path(app.__file__).parent
        found = {
            module.name: page_copies(module.read_text(encoding="utf-8"))
            for module in sorted(folder.glob("*.py"))
        }
        assert {name: lines for name, lines in found.items() if lines} == {}
        assert "app.py" in found

    def test_the_check_finds_a_copy_outside_page_copy(self) -> None:
        source = (
            "def _page_copy(text):\n"
            "    ui.clipboard.write(text)\n"
            "\n"
            "def dialog():\n"
            "    ui.code('pipx upgrade x')\n"
            "    run_javascript('navigator.clipboard.writeText(1)')\n"
        )
        assert [number for number, _line in page_copies(source)] == [5, 6]


def no_command(_text: str) -> None:
    """Raise as ``clipboard.copy`` raises on a desktop with no clipboard command."""
    raise clipboard.NoCommand(clipboard.missing({"WAYLAND_DISPLAY": "wayland-1"}))


class TestAGtkWindowOnX11MayCopyThroughItsPage:
    """With no clipboard command, only a GTK window on X11 copies through its page.

    The page of a GTK window on X11 copied with no fault. The page of a
    Qt window ends the window, and so did a GTK window on Sway.
    """

    @pytest.mark.parametrize(
        ("environ", "allowed"),
        [
            ({"PYWEBVIEW_GUI": "gtk", "DISPLAY": ":0"}, True),
            ({"PYWEBVIEW_GUI": "gtk", "WAYLAND_DISPLAY": "wayland-1"}, False),
            ({"PYWEBVIEW_GUI": "qt", "DISPLAY": ":0"}, False),
            ({"DISPLAY": ":0"}, False),
        ],
    )
    def test_which_window_may_copy_through_its_page(
        self, environ: dict[str, str], allowed: bool
    ) -> None:
        assert app.page_may_copy(environ) is allowed

    def test_gtk_on_x11_with_no_command_copies_through_the_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PYWEBVIEW_GUI", "gtk")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        page: list[str] = []
        monkeypatch.setattr(ui.clipboard, "write", page.append)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Copy path").click()
            await user.should_see("Copied")
            assert page == [marked_place(window)]

        simulate(FakeSession(), test, tmp_path, native=True, copy_text=no_command)

    @pytest.mark.parametrize("toolkit", ["gtk", "qt"])
    def test_a_window_on_wayland_with_no_command_names_wl_copy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toolkit: str
    ) -> None:
        monkeypatch.setenv("PYWEBVIEW_GUI", toolkit)
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
        page: list[str] = []
        monkeypatch.setattr(ui.clipboard, "write", page.append)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find("Copy path").click()
            await user.should_see("Could not copy: No clipboard command was found.")
            await user.should_see("Install wl-copy (wl-clipboard).")
            assert page == []

        simulate(FakeSession(), test, tmp_path, native=True, copy_text=no_command)


def answered(sources: Sequence[Chunk], blocks: Sequence[AnswerBlock] = ()):
    """Return an ask that answers from *sources*, streaming *blocks*."""

    def ask(question: str, **kwargs: Any) -> Answer:
        on_block = kwargs.get("on_block")
        for block in blocks:
            if on_block is not None:
                on_block(block)
        parts = tuple(p for b in blocks for p in b.parts) or (
            AnswerPart("The watchdog resets the chip.", (sources[0],)),
        )
        return Answer(
            parts=parts,
            covered=True,
            sources=tuple(sources),
            blocks=tuple(blocks),
        )

    return ask


def replies(user: User) -> list[str]:
    """Return the HTML of each reply the Chat view shows, oldest first."""
    return [e.content for e in user.find(marker="reply").elements]


async def answered_once(window: app.Window) -> None:
    """Wait until the Chat view shows its first turn."""
    for _ in range(100):
        if window.chat_view.turns:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("No turn showed.")


class TestChat:
    def test_a_question_shows_the_answer_and_its_sources(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = answered([chunk("alpha")])
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="question").type("what resets?")
            user.find(marker="send").click()
            await answered_once(window)
            assert "The watchdog resets the chip." in replies(user)[0]
            await user.should_see("src/alpha.py:1-2", marker="source")
            await user.should_see("Cited 1", marker="cited-count")
            assert session.asked
            assert window.chat_view.source_preview is None
            user.find(marker="source").click()
            assert ">alpha</span>" in window.chat_view.source_preview.content
            user.find(marker="open-source").click()
            await opened_all()
            assert opened.commands[0][1] == Path("/tree/src/alpha.py")

        simulate(session, test, tmp_path, start=opened)

    def test_a_partial_answer_shows_the_note(self, tmp_path: Path) -> None:
        """The chat answered from a place beside a tree with no index, silently."""
        session = FakeSession(stored=False, beside=True)
        session.answer = answered([chunk("alpha")])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.chat_view.question.set_value("what resets?")
            await window.chat_view.ask()
            reply = replies(user)[0]
            assert "The watchdog resets the chip." in reply
            note = chat.reply_html(f"> {no_index(Path('/tree'))}").strip()
            assert reply.rstrip().endswith(note)

        simulate(session, test, tmp_path)

    def test_a_tree_that_reaches_nothing_asks_no_model(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)
        session.answer = answered([chunk("alpha")])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.chat_view.question.set_value("what resets?")
            await window.chat_view.ask()
            assert replies(user) == [chat.reply_html(no_index(Path("/tree")))]
            assert session.asked == []

        simulate(session, test, tmp_path)

    def test_a_name_with_underscores_keeps_them(self, tmp_path: Path) -> None:
        """A register such as IR_ISATR_AHT showed with its middle in italics."""
        session = FakeSession()

        def registers(question: str, **_kwargs: Any) -> Answer:
            part = AnswerPart("IR_ISATR_AHT_SATU holds the limit.", (chunk("alpha"),))
            return Answer(parts=(part,), covered=True, sources=(chunk("alpha"),))

        session.answer = registers

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("which register?")
            await window.chat_view.ask()
            html = replies(user)[0]
            assert "IR_ISATR_AHT_SATU" in html
            assert "<em>" not in html

        simulate(session, test, tmp_path)

    def test_a_streamed_answer_shows_each_block(self, tmp_path: Path) -> None:
        session = FakeSession()
        source = chunk("alpha")
        block = AnswerBlock(
            kind="prose",
            heading="Reset",
            parts=(AnswerPart("Streamed first.", (source,)),),
        )
        session.answer = answered([source], [block])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.chat_view.question.set_value("what resets?")
            await window.chat_view.ask()
            await user.should_see("Streamed first.")
            assert (
                window.chat_view.conversation._stream is not None
                and window.chat_view.conversation._stream.shown
            )

        simulate(session, test, tmp_path)

    def test_the_chat_follows_a_growing_reply(self, tmp_path: Path) -> None:
        """The chat stayed where it was while a reply grew below the screen."""
        session = FakeSession()
        source = chunk("alpha")
        block = AnswerBlock(kind="prose", parts=(AnswerPart("Streamed.", (source,)),))
        session.answer = answered([source], [block])
        scripts: list[str] = []

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.messages.client.run_javascript = (  # type: ignore[method-assign]
                lambda code, **_kw: scripts.append(code)
            )
            window.chat_view.question.set_value("why?")
            await window.chat_view.ask()
            target = f"getHtmlElement({window.chat_view.messages.id})"
            for _ in range(50):
                follows = [code for code in scripts if target in code]
                if len(follows) >= 3:
                    break
                await asyncio.sleep(0.02)
            # The question goes to the end. A growing reply shows from that
            # question, while the box remembers that the person is there.
            asked = [e.id for e in user.find(marker="asked").elements]
            assert "if (!(true ||" in follows[0]
            assert all("if (!(false ||" in code for code in follows[1:])
            assert all(f"getHtmlElement({asked[0]})" in code for code in follows[1:])
            assert all('e.dataset.ishFollow === "yes"' in code for code in follows)

        simulate(session, test, tmp_path)

    def test_an_empty_question_asks_nothing(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await window.chat_view.ask()
            assert session.asked == []

        simulate(session, test, tmp_path)

    def test_no_language_model_names_the_setting(self, tmp_path: Path) -> None:
        session = FakeSession()

        def refuse(_question: str, **_kwargs: Any) -> Answer:
            raise LanguageModelError("No language model is set.")

        session.answer = refuse

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("why?")
            await window.chat_view.ask()
            await user.should_see("allowed_language_models")

        simulate(session, test, tmp_path)

    def test_a_question_that_fails_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()

        def fail(_question: str, **_kwargs: Any) -> Answer:
            raise RuntimeError("timeout")

        session.answer = fail

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("why?")
            await window.chat_view.ask()
            await user.should_see("The question failed: timeout")

        simulate(session, test, tmp_path)

    def test_a_new_chat_forgets_the_history(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = answered([chunk("alpha")])

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.chat_view.new_chat()
            window.chat_view.question.set_value("first?")
            await window.chat_view.ask()
            assert (
                window.chat_view.conversation is not None
                and window.chat_view.conversation.chat.last is not None
            )
            with user:
                window.chat_view.select_source(window.chat_view.turns[0].number, 0)
            assert window.chat_view.source_preview is not None
            user.find(marker="new-chat").click()
            assert window.chat_view.conversation.chat.last is None
            await user.should_not_see("first?")
            await user.should_not_see(marker="source")
            assert window.chat_view.source_preview is None
            assert window.chat_view.turns == []

        simulate(session, test, tmp_path)

    def test_a_kept_chat_shows_and_goes_on(self, tmp_path: Path) -> None:
        from ish.adapters.chat_store import ChatFolder

        session = FakeSession()
        session.answer = answered([chunk("alpha")])
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("first?")
            await window.chat_view.ask()
            # The chat just asked lists at once, marked as the one shown.
            await user.should_see("first?", marker="kept-chat")
            await user.should_see("Today")
            row = user.find(marker="kept-chat").elements.pop()
            assert "ish-on" in row.classes
            with user:
                window.chat_view.new_chat()
            assert "ish-on" not in user.find(marker="kept-chat").elements.pop().classes
            user.find(marker="kept-chat").click()
            await user.should_see("first?", marker="asked")
            assert window.chat_view.conversation.chat.id == store.chats()[0].id
            assert 'data-ish-n="1"' in replies(user)[0]
            await user.should_see("src/alpha.py:1-2", marker="source")

        simulate(session, test, tmp_path)

    def test_no_kept_chat_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.chat_view.show_chats()
            await user.should_see("No chat of this tree is kept.")

        simulate(FakeSession(), test, tmp_path)


async def sent(window: app.Window, line: str) -> None:
    """Send *line* from the field of the Chat view, as Enter sends it."""
    window.chat_view.question.set_value(line)
    await window.chat_view.ask()


class TestChatSteering:
    """/retry, /edit, /model, and the filter commands, in the Chat view."""

    @staticmethod
    def _session() -> tuple[FakeSession, list[dict]]:
        session = FakeSession()
        given: list[dict] = []
        answer = answered([chunk("alpha")])

        def ask(question: str, **kwargs: Any) -> Answer:
            given.append(kwargs)
            return answer(question, **kwargs)

        session.answer = ask
        return session, given

    def test_retry_takes_the_place_of_the_last_turn(self, tmp_path: Path) -> None:
        session, _given = self._session()

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            await sent(window, "/retry")
            assert session.asked == ["what resets?", "what resets?"]
            assert len([r for r in replies(user) if "chip" in r]) == 1
            assert len(user.find(marker="source").elements) == 1
            assert len(window.chat_view.conversation.chat.turns) == 1

        simulate(session, test, tmp_path)

    def test_retry_after_a_failed_answer_shows_a_new_turn(self, tmp_path: Path) -> None:
        """The view replaced the turn before a failed answer, and lost it."""
        session, _given = self._session()
        answer = session.answer
        failures = [None, RuntimeError("The server is down."), RuntimeError("Again.")]

        def ask(question: str, **kwargs: Any) -> Answer:
            failure = failures.pop(0) if failures else None
            if failure is not None:
                raise failure
            assert answer is not None
            return answer(question, **kwargs)

        session.answer = ask

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            await sent(window, "why does it reset?")
            await sent(window, "/retry")
            assert [r for r in replies(user) if "The question failed: Again." in r]
            await sent(window, "/retry")
            assert not [r for r in replies(user) if "The question failed" in r]
            turns = window.chat_view.conversation.chat.turns
            assert [t.question for t in turns] == ["what resets?", "why does it reset?"]
            assert len([r for r in replies(user) if "chip" in r]) == 2

        simulate(session, test, tmp_path)

    def test_retry_before_an_answer_says_so(self, tmp_path: Path) -> None:
        session, _given = self._session()

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "/retry")
            await user.should_see("There is no answer yet. Ask a question first.")
            assert session.asked == []

        simulate(session, test, tmp_path)

    def test_edit_puts_the_question_in_the_field_and_replaces_the_turn(
        self, tmp_path: Path
    ) -> None:
        session, _given = self._session()

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            with user:
                await sent(window, "/edit")
            assert view.question.value == "what resets?"
            assert view.editing
            await sent(window, "why does it reset?")
            assert not view.editing
            assert [t.question for t in view.conversation.chat.turns] == [
                "why does it reset?"
            ]
            await user.should_not_see("what resets?")

        simulate(session, test, tmp_path)

    def test_esc_or_an_empty_line_cancels_an_edit(self, tmp_path: Path) -> None:
        session, _given = self._session()

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            with user:
                await sent(window, "/edit")
                view.cancel_edit()
                assert (view.editing, view.question.value) == (False, "")
                await sent(window, "/edit")
                await sent(window, "")
                assert not view.editing
                # Esc with no edit under way changes nothing.
                view.cancel_edit()
            assert session.asked == ["what resets?"]

        simulate(session, test, tmp_path)

    def test_edit_before_an_answer_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                await sent(window, "/edit")
            assert not window.chat_view.editing

        simulate(FakeSession(), test, tmp_path)

    def test_model_chooses_the_model_of_the_next_questions(
        self, tmp_path: Path
    ) -> None:
        session, given = self._session()

        async def test(user: User, window: app.Window) -> None:
            with user:
                await sent(window, "/model")
                await sent(window, "/model haiku")
                await sent(window, "/model opus")
            await sent(window, "what resets?")
            assert given[0]["reading"].model == "haiku"

        simulate(session, test, tmp_path)

    def test_model_with_no_model_set_warns(self, tmp_path: Path) -> None:
        session, _given = self._session()
        session.no_model = True

        async def test(user: User, window: app.Window) -> None:
            with user:
                await sent(window, "/model")
            assert window.chat_view.conversation.chat.model == ""

        simulate(session, test, tmp_path)

    def test_a_filter_command_sets_the_filters_of_the_window(
        self, tmp_path: Path
    ) -> None:
        session, given = self._session()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await sent(window, "/type doc")
                await sent(window, "/under src/")
                await sent(window, "/under *")
                await sent(window, "/later")
            assert window.types == ["doc"]
            await user.should_see("Filters: type:doc under:src/", marker="chat-filters")
            await sent(window, "what resets?")
            assert (given[0]["type"], given[0]["under"]) == (("doc",), "src/")
            with user:
                await sent(window, "/type")
            assert window.types == []
            await user.should_see("Filters: under:src/", marker="chat-filters")
            assert session.asked == ["what resets?"]

        simulate(session, test, tmp_path)

    def test_each_reply_shows_what_it_took(self, tmp_path: Path) -> None:
        session, _given = self._session()

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            await user.should_see("0.0 s · read 1 chunk", marker="usage")

        simulate(session, test, tmp_path)

    def test_a_kept_chat_goes_on_with_the_model_and_the_filters(
        self, tmp_path: Path
    ) -> None:
        """A kept chat went on without the path that /under had set."""
        from ish.adapters.chat_store import ChatFolder

        session, given = self._session()
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await sent(window, "/model haiku")
                await sent(window, "/type doc")
                await sent(window, "/label hwe")
                await sent(window, "/under src/")
            await sent(window, "first?")
            with user:
                window.chat_view.resume(store.chats()[0])
            await sent(window, "and?")
            last = given[-1]
            assert last["reading"].model == "haiku"
            assert (last["type"], last["label"], last["under"]) == (
                ("doc",),
                ("hwe",),
                "src/",
            )

        simulate(session, test, tmp_path)

    def test_retry_drops_every_reply_of_the_turn_it_replaces(
        self, tmp_path: Path
    ) -> None:
        """A failed retry left its question and its error beside the new turn."""
        session, _given = self._session()
        answer = session.answer
        failures = [None, RuntimeError("The server is down."), None]

        def ask(question: str, **kwargs: Any) -> Answer:
            failure = failures.pop(0)
            if failure is not None:
                raise failure
            assert answer is not None
            return answer(question, **kwargs)

        session.answer = ask

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            await sent(window, "/retry")
            assert [r for r in replies(user) if "server is down." in r]
            await sent(window, "/retry")
            assert not [r for r in replies(user) if "The question failed" in r]
            assert len([r for r in replies(user) if "chip" in r]) == 1
            assert len(user.find(marker="source").elements) == 1

        simulate(session, test, tmp_path)


class FakeRemote:
    """Stand in for RemoteIsh: a server that finds by symbol."""

    host = "docs.example.invalid"

    def __init__(self, chunks: Sequence[Chunk] | None = None) -> None:
        self.settings = Settings(remote="https://docs.example.invalid/mcp")
        self.files = Files()
        self._chunks = list(chunks) if chunks is not None else [chunk("remote")]
        self.found: list[tuple[str, int]] = []
        self.asked: list[str] = []
        self.links: dict[Chunk, str] = {}
        self.also: str | None = None
        # The whole text of each file, as the read_file tool gives it.
        self.wholes: dict[Path, str] = {}

    def _whole(self, chunk: Chunk) -> Whole:
        if chunk.path in self.wholes:
            return Whole(self.wholes[chunk.path])
        return Whole(None, "The server runs ish 0.22.1, which has no read_file tool.")

    def also_searched(self, query: str) -> str | None:
        """Return what the test says that a wordbook added."""
        return self.also

    def find(self, query: str, limit: int | None = None) -> list[Match]:
        self.found.append((query, limit or 0))
        return [Match(c, 0.8) for c in self._chunks if query in c.symbol]

    def text_of(self, chunk: Chunk) -> str | None:
        return f"server text of {chunk.symbol}" if chunk.symbol == "remote" else None

    def link(self, chunk: Chunk) -> str:
        return self.links.get(chunk, "")

    def read(self, tool: str, arguments: dict) -> str:
        return "Index for the server"

    def entries(self, kind: str) -> list[dict]:
        return json.loads(self.listing(kind))["entries"]

    # Show and open a source as the session of a server does.
    preview = RemoteIsh.preview
    opening = RemoteIsh.opening
    whole = RemoteIsh.whole
    _sent = RemoteIsh._sent

    def listing(self, kind: str) -> str:
        # The shape the list tool of a server answers with.
        names = {"types": ["spec"], "labels": ["specs"]}[kind]
        entries = [{"name": name, "chunks": 3} for name in names]
        return json.dumps({"kind": kind, "entries": entries})

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def prepare(self, brief: bool = False) -> None:
        pass

    # No test keeps a chat unless it gives a store.
    place = "/tree"

    def chat_store(self):
        return None

    def reach(self) -> Reach:
        return getattr(self, "reached", Reach())

    def title(self, turn: object) -> str:
        return getattr(self, "titled", "")

    def query_for(self, question: str, history: str, stop=None) -> str:
        return question

    def ask(self, question: str, **kwargs: Any) -> Answer:
        self.asked.append(question)
        return answered(self._chunks)(question, **kwargs)


def with_server() -> FakeSession:
    return FakeSession(settings=Settings(remote="https://docs.example.invalid/mcp"))


class TestRemote:
    def test_the_status_bar_names_the_tree_until_remote_is_pressed(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await user.should_see("/tree", marker="place")

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_remote_searches_the_server_and_keeps_the_choice(
        self, tmp_path: Path
    ) -> None:
        server = FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert side_of(window) == "local"
            assert "ish-remote" not in window_body(user).classes
            await user.should_see("docs.example.invalid", marker="side-server")
            user.find(marker="side-server").click()
            await user.should_see("docs.example.invalid", marker="place")
            assert gui_state.load(tmp_path / "state" / "gui.json").remote is True
            # The side shows in the accent of the server, and so does a mark.
            assert side_of(window) == "server"
            assert window.search_view.server_button.props["aria-pressed"] == "true"
            assert "ish-remote" in window_body(user).classes
            assert not (tmp_path / "config.toml").exists()
            await typed(window, "rem", "remote")
            assert server.found[-1] == ("rem", window.limit)
            await user.should_see("1 result")
            assert (
                "server text of remote"
                in window.search_view.preview.content.replace(
                    '</span> <span class="n">', " "
                )
                .replace('<span class="n">', "")
                .replace("</span>", "")
            )
            user.find(marker="side-local").click()
            await user.should_see("/tree", marker="place")
            assert gui_state.load(tmp_path / "state" / "gui.json").remote is False
            assert side_of(window) == "local"
            assert "ish-remote" not in window_body(user).classes

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_the_window_opens_on_the_side_it_closed_on(self, tmp_path: Path) -> None:
        gui_state.save(tmp_path / "state" / "gui.json", gui_state.State(remote=True))

        async def test(user: User, window: app.Window) -> None:
            await user.should_see("docs.example.invalid", marker="place")
            await user.should_see("Type to search", marker="preview")

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_no_server_named_says_where_to_name_it(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await user.should_see("Server", marker="side-server")
            user.find(marker="side-server").click()
            await user.should_see("Name the server first")
            assert not window.remote_on

        simulate(FakeSession(), test, tmp_path, connect=FakeRemote)

    def test_a_server_that_cannot_be_reached_says_why(self, tmp_path: Path) -> None:
        def refuse() -> FakeRemote:
            raise ChunkSourceError("The URL of the server is not an http or https URL.")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await user.should_see("not an http or https URL")
            assert not window.remote_on

        simulate(with_server(), test, tmp_path, connect=refuse)

    @pytest.mark.parametrize(
        "failure",
        [
            "The server did not answer: refused",
            "The server refused your login. Run: ish remote login",
        ],
    )
    def test_a_client_that_cannot_be_built_again_reads_this_machine(
        self, failure: str, tmp_path: Path
    ) -> None:
        session = with_server()
        clients: list[Any] = [FakeRemote()]

        def connect() -> FakeRemote:
            if not clients:
                raise ChunkSourceError(failure)
            return clients.pop()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            opened: list[int] = []
            window.trees_view.sign_in = lambda: opened.append(1)
            with user:
                window.set_remote(not window.remote_on)
            assert window.remote_on
            with user:
                window.forget_remote()
                window.set_remote(True)
            await user.should_see(f"The window reads this machine. {failure}")
            assert not window.remote_on
            assert window.remote is None
            assert side_of(window) == "local"
            assert window.place.text != "docs.example.invalid"
            assert window.state.remote
            assert opened == ([1] if "ish remote login" in failure else [])
            await typed(window, "bet", "beta")
            assert "bet" in session.searched

        simulate(session, test, tmp_path, connect=connect)

    def test_a_state_that_cannot_be_written_keeps_the_choice_for_this_run(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "blocked").write_text("a file, not a folder")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await user.should_see("Cannot remember the window")
            assert window.remote_on

        simulate(
            with_server(),
            test,
            tmp_path,
            connect=FakeRemote,
            state_path=tmp_path / "blocked" / "gui.json",
        )

    def test_a_result_of_the_server_opens_its_text_from_a_copy(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The link of the server opened a browser, which got a 401."""
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        opened = Opened()
        settings = replace(
            Settings(), editor="code -g {file}:{line}", remote="https://x.invalid/mcp"
        )

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await typed(window, "rem", "remote")
            with user:
                window.search_view.open_selected()
            await opened_all()
            ((words, file),) = opened.commands
            assert words[:2] == ["code", "-g"]
            assert Path(file).read_text() == "server text of remote"
            assert words[2] == f"{file}:1"

        simulate(
            FakeSession(settings=settings),
            test,
            tmp_path,
            start=opened,
            connect=FakeRemote,
        )

    def test_a_result_of_the_server_opens_its_whole_file_at_its_line(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A result of the server opened as the text of its chunk alone."""
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        opened = Opened()
        settings = replace(
            Settings(), editor="code -g {file}:{line}", remote="https://x.invalid/mcp"
        )
        found = replace(chunk("remote", line=7), path=Path("src/remote.py"))
        server = FakeRemote([found])
        server.wholes[found.path] = "import os\n\n\ndef remote():\n    pass\n"

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await typed(window, "rem", "remote")
            with user:
                window.search_view.open_selected()
            await opened_all()
            ((words, file),) = opened.commands
            assert Path(file).read_text() == server.wholes[found.path]
            assert words[2] == f"{file}:7"

        simulate(
            FakeSession(settings=settings),
            test,
            tmp_path,
            start=opened,
            connect=lambda: server,
        )

    def test_a_server_that_gives_no_whole_file_opens_the_chunk_with_a_note(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await typed(window, "rem", "remote")
            with user:
                window.search_view.open_selected()
            await opened_all()
            await user.should_see("Only lines 1-2 of remote.py open.")
            ((_words, file),) = opened.commands
            assert Path(file).read_text() == "server text of remote"

        simulate(
            FakeSession(settings=with_server().settings),
            test,
            tmp_path,
            start=opened,
            connect=FakeRemote,
        )

    def test_an_office_file_of_the_server_opens_as_text(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        opened = Opened()
        deck = replace(chunk("remote"), path=Path("plan.pptx"), place=SlideRange(2, 2))
        server = FakeRemote([deck])

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await typed(window, "rem", "remote")
            with user:
                window.search_view.open_selected()
            await opened_all()
            ((words, file),) = opened.commands
            assert Path(file).name.startswith("plan-1-2-")
            assert Path(file).suffix == ".txt"
            assert Path(file).read_text() == "server text of remote"

        simulate(with_server(), test, tmp_path, start=opened, connect=lambda: server)

    def test_a_result_the_server_sent_no_text_for_opens_no_page(
        self, tmp_path: Path
    ) -> None:
        """The page of the server asked a browser for a token, and gave 401."""
        opened = Opened()
        server = FakeRemote([replace(chunk("bare"), text="")])
        server.links[server._chunks[0]] = "https://docs.example.invalid/tree/r.py"

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await typed(window, "bar", "bare")
            with user:
                window.search_view.open_selected()
            await user.should_see("sent no text of this source")
            await opened_all()
            assert opened.commands == []

        simulate(with_server(), test, tmp_path, start=opened, connect=lambda: server)

    def test_a_chunk_the_server_sent_no_text_for_says_so(self, tmp_path: Path) -> None:
        bare = replace(chunk("other"), text="")
        server = FakeRemote([bare])

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await typed(window, "oth", "other")
            assert ">sent</span>" in window.search_view.preview.content

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_a_source_of_an_earlier_answer_keeps_its_text(self, tmp_path: Path) -> None:
        """A server keeps the texts of the last answer, and the sidebar lost them."""
        server = FakeRemote()
        session = with_server()

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            window.chat_view.question.set_value("first?")
            await window.chat_view.ask()
            first = server._chunks[0]
            server.text_of = lambda chunk: None
            with user:
                window.chat_view.select_source(window.chat_view.turns[0].number, 0)
            assert ">server</span>" in window.chat_view.source_preview.content
            with user:
                window.open_in_editor(first)
            await user.should_not_see("no link")

        simulate(session, test, tmp_path, connect=lambda: server)

    def test_the_chat_asks_the_server_and_starts_again(self, tmp_path: Path) -> None:
        server = FakeRemote()
        session = with_server()
        session.answer = answered([chunk("alpha")])

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("local?")
            await window.chat_view.ask()
            assert session.asked
            with user:
                window.set_remote(not window.remote_on)
            await user.should_not_see("local?")
            window.chat_view.question.set_value("remote?")
            await window.chat_view.ask()
            assert server.asked

        simulate(session, test, tmp_path, connect=lambda: server)

    def test_trees_shows_the_status_the_server_writes(self, tmp_path: Path) -> None:
        server = FakeRemote()
        server.read = lambda tool, arguments: f"Index for /srv/specs ({tool})"

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(not window.remote_on)
            await user.should_see("Index for /srv/specs (index_status)", retries=20)
            await user.should_see("On the server", marker="fresh-label", retries=20)
            user.find(marker="tree-refresh").click()
            await user.should_see("Index for /srv/specs (index_status)")
            with user:
                window.set_remote(not window.remote_on)
            await user.should_see("2 chunks in 2 files", retries=20)

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_a_server_that_does_not_answer_says_so(self, tmp_path: Path) -> None:
        server = FakeRemote()

        def refuse(tool: str, arguments: dict) -> str:
            raise RuntimeError("connection refused")

        server.read = refuse

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await user.should_see(
                "The server did not answer: connection refused", retries=20
            )

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_the_window_builds_the_client_of_the_server_from_its_settings(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.interfaces.python import remote

        made: list[Settings] = []
        monkeypatch.setattr(
            remote, "RemoteIsh", lambda settings: made.append(settings) or FakeRemote()
        )
        session = with_server()
        window = app.Window(session, config_path=tmp_path / "c.toml")
        assert isinstance(window._connect(), FakeRemote)
        assert made == [session.settings]


class TestFilters:
    def test_the_tree_offers_its_types_and_labels(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            for _ in range(50):
                if window._filter_fields[0][1].options:
                    break
                await asyncio.sleep(0.02)
            options = {f"{n}:{tuple(f.options)}" for n, f in window._filter_fields}
            assert options == {"types:('code', 'doc')", "labels:('hwe', 'sys')"}

        simulate(FakeSession(), test, tmp_path)

    def test_a_type_narrows_the_search_in_every_view(self, tmp_path: Path) -> None:
        session = FakeSession([chunk("alpha"), chunk("guide", language="markdown")])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window._filter_fields[0][1].set_value(["doc"])
            await typed(window, "", "guide")
            assert window.types == ["doc"]
            assert window.search_view.chip_words() == [("type:doc", "types")]
            assert window.filter_words() == "type:doc"
            window.labels = ["hwe", "sys"]
            assert window.filter_words() == "type:doc label:hwe,sys"

        simulate(session, test, tmp_path)

    def test_the_chat_asks_with_the_filters(self, tmp_path: Path) -> None:
        session = FakeSession()
        seen: list[dict] = []

        def ask(question: str, **kwargs: Any) -> Answer:
            seen.append(kwargs)
            return answered([chunk("alpha")])(question, **kwargs)

        session.answer = ask

        async def test(user: User, window: app.Window) -> None:
            window.types, window.labels = ["doc"], ["hwe"]
            window.chat_view.question.set_value("why?")
            await window.chat_view.ask()
            assert seen[0]["type"] == ("doc",)
            assert seen[0]["label"] == ("hwe",)

        simulate(session, test, tmp_path)

    def test_each_side_keeps_its_own_filters(self, tmp_path: Path) -> None:
        """Switching to the server and back lost the filters of this machine."""
        server = FakeRemote()
        state = tmp_path / "state" / "gui.json"

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.types, window.labels = ["doc"], ["hwe"]
            with user:
                window.set_remote(not window.remote_on)
            assert (window.types, window.labels) == ([], [])
            window.types = ["spec"]
            with user:
                window.set_remote(not window.remote_on)
            assert (window.types, window.labels) == (["doc"], ["hwe"])
            saved = gui_state.load(state)
            assert (saved.types, saved.labels) == (["doc"], ["hwe"])
            assert saved.remote_types == ["spec"]
            with user:
                window.set_remote(not window.remote_on)
            saved = gui_state.load(state)
            assert saved.types == ["doc"] and saved.remote_types == ["spec"]

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_a_chosen_value_the_tree_does_not_list_stays(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.types = ["gone"]
            await window.load_filters()
            assert window.types == ["gone"]
            assert tuple(window._filter_fields[0][1].options) == (
                "code",
                "doc",
                "gone",
            )

        simulate(FakeSession(), test, tmp_path)

    def test_opening_a_picker_fetches_the_names_again(self, tmp_path: Path) -> None:
        session = FakeSession()
        calls: list[str] = []
        real = session.listing

        def counted(kind: str):
            calls.append(kind)
            return real(kind)

        session.listing = counted

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            for _ in range(50):
                if len(calls) >= 2:
                    break
                await asyncio.sleep(0.02)
            before = len(calls)
            user.find(marker="chat-labels").trigger("popup-show")
            for _ in range(50):
                if len(calls) > before:
                    break
                await asyncio.sleep(0.02)
            assert len(calls) == before + 2

        simulate(session, test, tmp_path)

    def test_a_fetch_runs_once_at_a_time(self, tmp_path: Path) -> None:
        held = threading.Event()
        session = FakeSession()
        calls: list[str] = []
        real = session.listing

        def slow(kind: str):
            calls.append(kind)
            held.wait(2)
            return real(kind)

        session.listing = slow

        async def test(user: User, window: app.Window) -> None:
            await asyncio.sleep(0.05)
            await window.load_filters()
            held.set()
            for _ in range(50):
                if not window._listing:
                    break
                await asyncio.sleep(0.02)
            assert calls == ["types", "labels"]

        simulate(session, test, tmp_path)

    def test_the_labels_of_a_server_are_offered(self, tmp_path: Path) -> None:
        """The GUI read the reply of the list tool as a bare list, and showed none."""
        server = FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await window.load_filters()
            labels = next(f for n, f in window._filter_fields if n == "labels")
            assert tuple(labels.options) == ("specs",)

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_a_listing_that_fails_offers_nothing(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.listing_fails = True

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.load_filters()
            assert window._filter_fields[0][1].options == []

        simulate(session, test, tmp_path)


class TestChooseTree:
    """The person chooses the tree of this machine the window searches."""

    def opener(self, made: list[Path]):
        def open_session(tree: Path) -> FakeSession:
            made.append(tree)
            session = FakeSession([chunk("other")])
            session.path = tree
            return session

        return open_session

    def test_a_typed_folder_opens_and_the_old_session_closes(
        self, tmp_path: Path
    ) -> None:
        tree = tmp_path / "fw"
        tree.mkdir()
        made: list[Path] = []
        first = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="tree-path").type(str(tree)).trigger("keydown.enter")
            for _ in range(100):
                if window._ready and window.session.path == tree:
                    break
                await asyncio.sleep(0.02)
            assert made == [tree]
            assert first.closed
            await typed(window, "oth", "other")
            assert window.trees[:2] == [str(tree), "/tree"]
            assert gui_state.load(tmp_path / "state" / "gui.json").trees[0] == str(tree)
            await user.should_see("tree", marker="recent-tree")

        simulate(first, test, tmp_path, open_session=self.opener(made))

    def test_a_recent_tree_opens_in_one_click(self, tmp_path: Path) -> None:
        tree = tmp_path / "specs"
        tree.mkdir()
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(tree)])
        )
        made: list[Path] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="recent-tree").click()
            for _ in range(100):
                if made:
                    break
                await asyncio.sleep(0.02)
            assert made == [tree]

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(made))

    def test_a_typed_path_with_no_such_user_says_so(self, tmp_path: Path) -> None:
        """The error of such a path went to the log, and Open did nothing."""

        async def test(user: User, window: app.Window) -> None:
            window.trees_view.tree_path.set_value("~no-such-user/x")
            with user:
                await window.trees_view._open_typed()
            await user.should_see("Cannot read ~no-such-user/x")

        simulate(FakeSession(), test, tmp_path)

    def test_what_is_no_folder_says_so(self, tmp_path: Path) -> None:
        made: list[Path] = []

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.open_tree(tmp_path / "gone")
            await user.should_see("is no folder")
            window.trees_view.tree_path.set_value("  ")
            with user:
                await window.trees_view._open_typed()
            assert made == []

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(made))

    def test_the_tree_open_now_opens_nothing(self, tmp_path: Path) -> None:
        made: list[Path] = []
        session = FakeSession()
        session.path = tmp_path

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.open_tree(tmp_path)
            assert made == []

        simulate(session, test, tmp_path, open_session=self.opener(made))

    def test_the_tree_open_now_in_the_menu_of_the_server_reads_this_machine(
        self, tmp_path: Path
    ) -> None:
        """On the server, the menu of the place offered the open tree for nothing."""
        session = FakeSession(settings=with_server().settings)
        session.path = tmp_path

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            user.find(marker="place-tree").click()
            for _ in range(100):
                if not window.remote_on:
                    break
                await asyncio.sleep(0.02)
            assert not window.remote_on
            assert window.session is session

        simulate(session, test, tmp_path, connect=FakeRemote)

    def test_a_tree_that_cannot_open_says_why(self, tmp_path: Path) -> None:
        def refuse(tree: Path) -> FakeSession:
            raise RuntimeError("locked")

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.open_tree(tmp_path)
            await user.should_see("Cannot open")

        simulate(FakeSession(), test, tmp_path, open_session=refuse)

    def test_opening_a_tree_of_this_machine_leaves_the_server(
        self, tmp_path: Path
    ) -> None:
        made: list[Path] = []

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
                await window.open_tree(tmp_path)
            assert not window.remote_on

        simulate(
            with_server(),
            test,
            tmp_path,
            connect=FakeRemote,
            open_session=self.opener(made),
        )

    def test_the_folder_picker_of_the_system_opens_a_tree(self, tmp_path: Path) -> None:
        made: list[Path] = []
        answers = [tmp_path, None]

        async def choose(start: Path) -> Path | None:
            return answers.pop(0)

        async def test(user: User, window: app.Window) -> None:
            user.find(marker="browse").click()
            for _ in range(100):
                if made:
                    break
                await asyncio.sleep(0.02)
            assert made == [tmp_path]
            with user:
                await window.trees_view.browse()
            assert made == [tmp_path]

        simulate(
            FakeSession(),
            test,
            tmp_path,
            open_session=self.opener(made),
            choose_folder=choose,
            native=True,
        )

    def test_the_menu_of_the_status_bar_opens_a_tree(self, tmp_path: Path) -> None:
        tree = tmp_path / "specs"
        tree.mkdir()
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(tree)])
        )
        made: list[Path] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="place-tree").click()
            for _ in range(100):
                if made:
                    break
                await asyncio.sleep(0.02)
            assert made == [tree]
            user.find(marker="place-path").click()
            assert window.tabs.value == "trees"

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(made))

    def test_the_menu_offers_the_picker_in_a_window(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await user.should_see(marker="place-browse")

        simulate(FakeSession(), test, tmp_path, native=True)

    def test_a_tree_of_the_home_directory_is_written_short(self, monkeypatch) -> None:
        monkeypatch.setattr(app.Path, "home", lambda: Path("/home/me"))
        assert home.short_path(Path("/home/me")) == "~"
        assert home.short_path(Path("/home/me/src/fw")) == "~/src/fw"
        assert home.short_path(Path("/srv/specs")) == "/srv/specs"

    def test_a_tab_of_a_browser_has_no_picker_button(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await user.should_not_see(marker="browse")

        simulate(FakeSession(), test, tmp_path)


class TestAChangeResetsWhatItMust:
    """A change of side resets the chat alone. A new tree resets more."""

    def test_a_change_of_side_keeps_the_results_and_the_typed_path(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await typed(window, "a", "alpha", "beta")
            window.trees_view.tree_path.set_value("/tmp/tree")
            with user:
                window.set_remote(not window.remote_on)
            assert window.remote_on
            assert labels(window) == ["alpha", "beta"]
            assert window.trees_view.tree_path.value == "/tmp/tree"

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_a_new_tree_clears_the_results_and_the_typed_path(
        self, tmp_path: Path
    ) -> None:
        def open_session(tree: Path) -> FakeSession:
            session = FakeSession(stored=False)
            session.path = tree
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await typed(window, "a", "alpha", "beta")
            window.trees_view.tree_path.set_value("/tmp/tree")
            with user:
                await window.open_tree(tmp_path)
            assert labels(window) == []
            assert window.trees_view.tree_path.value == ""

        simulate(FakeSession(), test, tmp_path, open_session=open_session)


class TestSteps:
    """The reply said Searching... until the answer came, however long it took."""

    def test_the_reply_shows_what_the_model_does(self, tmp_path: Path) -> None:
        session = FakeSession()
        held = threading.Event()

        def ask(question: str, **kwargs: Any) -> Answer:
            kwargs["on_step"]("Choosing 10 of 50 chunks")
            held.wait(2)
            return answered([chunk("alpha")])(question, **kwargs)

        session.answer = ask

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("why?")
            asking = asyncio.create_task(window.chat_view.ask())
            # The step shows with its time, and the time in all moves.
            await user.should_see("Choosing 10 of 50 chunks ·", retries=50)
            await user.should_see("s in all")
            held.set()
            await asking
            await user.should_not_see("Choosing 10 of 50 chunks ·")
            await user.should_not_see("s in all")

        simulate(session, test, tmp_path)

    def test_a_step_after_the_first_block_leaves_the_answer(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        source = chunk("alpha")
        block = AnswerBlock(
            kind="prose", parts=(AnswerPart("Streamed first.", (source,)),)
        )

        def ask(question: str, **kwargs: Any) -> Answer:
            kwargs["on_block"](block)
            kwargs["on_step"]("Checking the claims")
            return answered([source], [block])(question)

        session.answer = ask

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("why?")
            await window.chat_view.ask()
            await user.should_see("Streamed first.")
            await user.should_not_see("Checking the claims...")

        simulate(session, test, tmp_path)


class TestTrees:
    def test_refresh_brings_the_index_up_to_date(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            # The window starts a refresh of its own, and a second one waits for it.
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            assert session.indexed == 0
            user.find(marker="tree-refresh").click()
            await until(lambda: session.indexed == 1, "Never done.", THREAD_SECONDS)
            await user.should_see("2 chunks", marker="status", retries=20)

        simulate(session, test, tmp_path)

    def test_a_refresh_that_fails_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            session._fail_index = "no space"
            await window.trees_view.refresh()
            await user.should_see("Error building the index: no space")

        simulate(session, test, tmp_path)


def field_of(name: str):
    return next(f for f in fields(Settings) if f.name == name)


class TestTheme:
    def test_the_toggle_goes_to_the_next_mode_and_keeps_it(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            user.find(marker="theme").click()
            assert window.mode == "dark"
            assert window._dark.value is True
            assert (tmp_path / "config.toml").read_text() == 'gui_theme = "dark"\n'
            user.find(marker="theme").click()
            assert window._dark.value is False
            assert window.settings_view._widgets["gui_theme"].value == "light"
            assert (tmp_path / "config.toml").read_text() == 'gui_theme = "light"\n'

        simulate(FakeSession(), test, tmp_path)

    def test_a_config_file_that_is_not_toml_is_not_written(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "config.toml").write_text("= x", encoding="utf-8")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.cycle_mode()
            await user.should_see("Cannot read")
            assert window.mode == "dark"

        simulate(FakeSession(), test, tmp_path)


class TestDesktopDark:
    def test_system_mode_shows_the_mode_of_the_desktop(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            assert window._dark.value is True
            with user:
                window.save_mode("light")
                window.save_mode("system")
            assert window._dark.value is True

        simulate(FakeSession(), test, tmp_path, desktop_dark=True)


class TestSchemes:
    def test_the_window_shows_the_scheme_and_code_style_it_was_given(
        self, tmp_path: Path
    ) -> None:
        settings = replace(Settings(), gui_scheme="nord", gui_code_style="monokai")

        async def test(user: User, window: app.Window) -> None:
            body = window_body(user)
            assert "ish-scheme-nord" in body.classes
            assert "ish-style-monokai" in body.classes
            assert window.settings_view._widgets["gui_scheme"].value == "nord"

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_a_scheme_changes_at_once_and_is_kept(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.settings_view._widgets["gui_scheme"].set_value("solarized")
            body = window_body(user)
            assert "ish-scheme-solarized" in body.classes
            assert "ish-scheme-gruvbox" not in body.classes
            assert 'gui_scheme = "solarized"' in (tmp_path / "config.toml").read_text()
            user.find(marker="reset-gui_scheme").click()
            assert "ish-scheme-ish" in window_body(user).classes

        simulate(FakeSession(), test, tmp_path)

    def test_each_scheme_shows_a_swatch_of_its_colors(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            field = window.settings_view._widgets["gui_scheme"]
            assert field.options == list(theme.SCHEMES)
            assert field.options[0] == "ish"
            for slot in ("option", "selected-item"):
                template = field.slots[slot].template
                for classes in theme.swatches().values():
                    assert f'"{classes}"' in template

        simulate(FakeSession(), test, tmp_path)

    def test_every_button_and_notification_takes_the_colors_of_roles(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            buttons = [b for b in user.find(ui.button).elements if b.text]
            assert buttons
            for button in buttons:
                assert button.props["text-color"] == theme.BUTTON_TEXT
            with user as client:
                assert theme.NOTIFY_SCRIPT in client.body_html

        simulate(FakeSession(), test, tmp_path)

    def test_a_code_style_changes_at_once_and_is_added_once(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            field = window.settings_view._widgets["gui_code_style"]
            assert "" in field.options and "dracula" in field.options
            field.set_value("dracula")
            field.set_value("zenburn")
            field.set_value("dracula")
            body = window_body(user)
            assert "ish-style-dracula" in body.classes
            assert "ish-style-zenburn" not in body.classes
            with user as client:
                assert client._head_html.count(style_sheet("dracula")) == 1
                assert client._head_html.count(style_sheet("zenburn")) == 1
            user.find(marker="reset-gui_code_style").click()
            assert "ish-style-dracula" not in window_body(user).classes

        simulate(FakeSession(), test, tmp_path)

    def test_a_code_style_pygments_lacks_changes_nothing(self, tmp_path: Path) -> None:
        settings = replace(Settings(), gui_code_style="no-such-style")

        async def test(user: User, window: app.Window) -> None:
            assert not any(
                c.startswith("ish-style-") for c in window_body(user).classes
            )
            with user as client:
                assert "ish-style-" not in client._head_html

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_each_page_load_gets_the_colors_of_the_code_style(
        self, tmp_path: Path
    ) -> None:
        """A reload, a second tab, or a check that the server was ready dropped them.

        The window remembered the styles that it added for itself, not
        for each page. The second page got the class of the style and
        none of its colors.
        """
        settings = replace(Settings(), gui_code_style="monokai")

        async def test(user: User, window: app.Window) -> None:
            with user as first:
                pass
            await user.open("/")
            with user as second:
                pass
            assert first is not second
            for client in (first, second):
                assert client._head_html.count(style_sheet("monokai")) == 1
            assert "ish-style-monokai" in window_body(user).classes

        simulate(FakeSession(settings=settings), test, tmp_path)


def style_sheet(style: str) -> str:
    """Return a rule that the stylesheet of code style *style* alone holds."""
    selector = "." + ".".join([theme.style_class(style)] * 3)
    return f"{selector} .{theme.CODE_CLASS} .k {{"


class Body:
    """The classes the window gives the body of the page."""

    def __init__(self, classes: list[str]) -> None:
        self.classes = classes


def window_body(user: User) -> Body:
    """Return the classes of the body, as the query of the page holds them."""
    with user as client:
        element = next(
            e
            for e in client.elements.values()
            if isinstance(e, QueryElement) and e.props["selector"] == "body"
        )
    return Body(element.props["classes"])


class TestThePageFillsTheWindow:
    def test_no_gap_stands_above_the_places(self, tmp_path: Path) -> None:
        """The empty anchor took the gap of the page, a strip of 16 px at the top."""

        async def test(user: User, window: app.Window) -> None:
            with user as client:
                content = [
                    e.props["classes"]
                    for e in client.elements.values()
                    if isinstance(e, QueryElement)
                    and e.props["selector"] == ".nicegui-content"
                ]
            assert [set(classes) for classes in content] == [{"p-0", "gap-0"}]

        simulate(FakeSession(), test, tmp_path)


class TestViewsAndSidebar:
    """What the window last showed is state, and the config file keeps none of it."""

    def path(self, tmp_path: Path) -> Path:
        return tmp_path / "state" / "gui.json"

    def test_the_window_opens_on_the_view_it_closed_on(self, tmp_path: Path) -> None:
        gui_state.save(self.path(tmp_path), gui_state.State(view="chat"))

        async def test(user: User, window: app.Window) -> None:
            assert window.tabs.value == "chat"

        simulate(FakeSession(), test, tmp_path)

    def test_a_view_the_config_names_wins_over_the_last(self, tmp_path: Path) -> None:
        gui_state.save(self.path(tmp_path), gui_state.State(view="chat"))
        settings = replace(Settings(), gui_view="trees")

        async def test(user: User, window: app.Window) -> None:
            assert window.tabs.value == "trees"

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_an_unknown_view_opens_search(self, tmp_path: Path) -> None:
        gui_state.save(self.path(tmp_path), gui_state.State(view="graphs"))

        async def test(user: User, window: app.Window) -> None:
            assert window.tabs.value == "search"

        simulate(FakeSession(), test, tmp_path)

    def test_a_view_the_person_opens_is_remembered(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            assert gui_state.load(self.path(tmp_path)).view == "trees"
            assert not (tmp_path / "config.toml").exists()

        simulate(FakeSession(), test, tmp_path)

    def test_the_sidebar_hides_shows_and_is_remembered(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            user.find(marker="sidebar").click()
            assert not window.rail.visible
            assert gui_state.load(self.path(tmp_path)).sidebar is False
            user.find(marker="sidebar").click()
            assert window.rail.visible

        simulate(FakeSession(), test, tmp_path)

    def test_a_hidden_sidebar_stays_hidden(self, tmp_path: Path) -> None:
        gui_state.save(self.path(tmp_path), gui_state.State(sidebar=False))

        async def test(user: User, window: app.Window) -> None:
            assert not window.rail.visible

        simulate(FakeSession(), test, tmp_path)

    def test_the_filters_are_remembered(self, tmp_path: Path) -> None:
        gui_state.save(
            self.path(tmp_path), gui_state.State(types=["doc"], labels=["hwe"])
        )

        async def test(user: User, window: app.Window) -> None:
            assert window.types == ["doc"]
            assert window.labels == ["hwe"]
            field = window._filter_fields[0][1]
            with user:
                field.set_options(["code", "doc"])
                field.set_value(["code"])
            for _ in range(50):
                if gui_state.load(self.path(tmp_path)).types == ["code"]:
                    return
                await asyncio.sleep(0.02)
            raise AssertionError("The filter was not remembered.")

        simulate(FakeSession(), test, tmp_path)


class TestSetup:
    """The targets of ish install, in the window."""

    @staticmethod
    def targets(*found: FakeTarget) -> Callable[[Path], dict[str, FakeTarget]]:
        return lambda _tree: {target.name: target for target in found}

    def test_the_view_lists_each_target_with_its_state(self, tmp_path: Path) -> None:
        completion = FakeTarget("completion")
        nvim = FakeTarget("nvim", installs.State(True, "/data/nvim"))
        old = FakeTarget("service", installs.State(True, "stopped", current=False))
        asked: list[Path] = []

        def targets(tree: Path) -> dict[str, FakeTarget]:
            asked.append(tree)
            return {t.name: t for t in (completion, nvim, old)}

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("setup")
            await user.should_see("not installed", marker="setup-state-completion")
            await user.should_see("installed, /data/nvim", marker="setup-state-nvim")
            await user.should_see("what nvim is")
            # What is not installed can be installed, and the rest removed.
            await user.should_see("Install", marker="setup-install-completion")
            await user.should_not_see(marker="setup-remove-completion")
            await user.should_not_see(marker="setup-install-nvim")
            await user.should_see("Remove", marker="setup-remove-nvim")
            # A copy that is not the one ish ships can be written again.
            await user.should_see("Update", marker="setup-install-service")
            await user.should_see("Remove", marker="setup-remove-service")
            assert asked[-1] == window.session.path

        simulate(FakeSession(), test, tmp_path, install_targets=targets)

    def test_a_target_the_system_does_not_use_offers_the_fix(
        self, tmp_path: Path
    ) -> None:
        """The completion read as installed in a folder that zsh never reads."""
        unused = installs.State(True, "/data/zsh", unused="zsh does not read it")
        completion = FakeTarget("completion", unused)

        async def test(user: User, window: app.Window) -> None:
            await window.setup_view.show_setup()
            await user.should_see(
                "installed, /data/zsh, but zsh does not read it",
                marker="setup-state-completion",
            )
            await user.should_see("Install again", marker="setup-install-completion")
            await user.should_see("Remove", marker="setup-remove-completion")

        simulate(
            FakeSession(), test, tmp_path, install_targets=self.targets(completion)
        )

    def test_install_runs_the_target_and_shows_what_it_said(
        self, tmp_path: Path
    ) -> None:
        completion = FakeTarget("completion")

        async def test(user: User, window: app.Window) -> None:
            await window.setup_view.show_setup()
            with user:
                user.find(marker="setup-install-completion").click()
            await user.should_see(
                "installed, /home/me/completion", marker="setup-state-completion"
            )
            await user.should_see(
                "fpath=(/home/me $fpath)", marker="setup-said-completion"
            )
            assert completion.calls == ["install"]
            with user:
                user.find(marker="setup-remove-completion").click()
            await user.should_see("not installed", marker="setup-state-completion")
            await user.should_see(
                "Removed /home/me/completion", marker="setup-said-completion"
            )
            assert completion.calls == ["install", "uninstall"]

        simulate(
            FakeSession(), test, tmp_path, install_targets=self.targets(completion)
        )

    def test_the_service_shows_as_the_start_at_login(self, tmp_path: Path) -> None:
        service = FakeTarget("service")

        async def test(user: User, window: app.Window) -> None:
            await window.setup_view.show_setup()
            await user.should_see(marker="setup-install-service")
            await user.should_see("Start at login")
            shown = [each.text for each in user.find(ui.label).elements]
            assert "service" not in shown

        simulate(FakeSession(), test, tmp_path, install_targets=self.targets(service))

    def test_with_no_home_directory_a_path_shows_whole(self, monkeypatch) -> None:
        def nowhere() -> Path:
            raise RuntimeError("no home directory")

        monkeypatch.setattr(Path, "home", nowhere)
        assert home.tilde("The index of /srv/one") == "The index of /srv/one"

    def test_a_path_of_the_home_directory_shows_from_the_tilde(
        self, tmp_path: Path
    ) -> None:
        place = Path.home() / ".local" / "share" / "nvim"
        nvim = FakeTarget("nvim", installs.State(True, str(place)))

        async def test(user: User, window: app.Window) -> None:
            window.setup_view._setup_said["nvim"] = [f"Wrote {place}/ish.lua"]
            await window.setup_view.show_setup()
            await user.should_see(
                "installed, ~/.local/share/nvim", marker="setup-state-nvim"
            )
            await user.should_see(
                "Wrote ~/.local/share/nvim/ish.lua", marker="setup-said-nvim"
            )

        simulate(FakeSession(), test, tmp_path, install_targets=self.targets(nvim))

    def test_a_first_window_lists_the_targets(self, tmp_path: Path) -> None:
        nvim = FakeTarget("nvim")

        async def test(user: User, window: app.Window) -> None:
            assert window.tabs.value == "setup"
            await user.should_see("not installed", marker="setup-state-nvim")

        simulate(
            FakeSession(),
            test,
            tmp_path,
            install_targets=self.targets(nvim),
            first_run=True,
        )

    def test_a_target_that_refuses_says_why(self, tmp_path: Path) -> None:
        service = FakeTarget("service", fail="no systemd")

        async def test(user: User, window: app.Window) -> None:
            await window.setup_view.show_setup()
            window.setup_view._setup_said["service"] = ["what an earlier step said"]
            with user:
                await window.setup_view.setup_action(service)
            await user.should_see("no systemd")
            await user.should_see("not installed", marker="setup-state-service")
            await user.should_not_see(marker="setup-said-service")

        simulate(FakeSession(), test, tmp_path, install_targets=self.targets(service))

    def test_the_targets_of_ish_install_are_the_default(self, tmp_path: Path) -> None:
        window = app.Window(
            FakeSession(),
            config_path=tmp_path / "config.toml",
            state_path=tmp_path / "gui.json",
            service_manager=FakeService(),
        )
        assert window.setup_view._targets is installs.targets


class TestDaemonCard:
    """The card asks the daemon, and its buttons do what the commands do."""

    @pytest.fixture()
    def home(self, tmp_path: Path, monkeypatch) -> Path:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("PATH", "/usr/bin")
        (tmp_path / "fw").mkdir()
        return tmp_path

    @pytest.fixture()
    def calls(self, monkeypatch) -> list[str]:
        """Record each function of ``ish daemon`` that a button calls."""
        made: list[str] = []
        for action, (work, doing) in list(daemon.ACTIONS.items()):

            def act(say, action=action) -> None:
                made.append(action)
                say(f"Did the {action}.")

            assert work.__module__ == control.__name__
            monkeypatch.setitem(daemon.ACTIONS, action, (act, doing))
        return made

    async def shown(self, user: User, window: app.Window) -> daemon.DaemonCard:
        window.tabs.set_value("trees")
        card = window.trees_view.daemon
        with user:
            await card.ask()
            await card.show()
        return card

    def offered(self, card: daemon.DaemonCard) -> set[str]:
        return {action for action, each in card._buttons.items() if each.visible}

    def test_a_daemon_that_runs_says_which_one(self, home: Path) -> None:
        daemon_says(started_by="service")
        bootstrap.build_watch_list().add(home / "fw")

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert card.title.text == "ish daemon is running"
            assert card.detail.text == (
                "ish 1.2.3, started 2 h ago by the service of the user · Watches 1 tree"
            )
            assert not card.problem.visible
            assert self.offered(card) == {"stop", "restart"}
            assert "process 42" in card.about.text
            assert "ish-level-ok" in card.dot.classes

        simulate(FakeSession(), test, home)

    def test_another_install_and_the_last_problem_show(self, home: Path) -> None:
        problem = Problem(ProblemKind.DISK, {"said": "no space left"})
        failed = TreeState(home / "fw", problem=problem)
        daemon_says(TreeState(home), failed, prefix=home / "other")

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert f"Runs from {home / 'other'}" in card.detail.text
            assert card.problem.visible
            assert card.problem.text.startswith("fw: ")
            assert "no space left" in card.problem.text
            assert "ish-level-warn" in card.dot.classes

        simulate(FakeSession(), test, home)

    def test_a_service_of_an_older_ish_says_what_to_run(self, home: Path) -> None:
        daemon_says().old_service = "0.1.0"

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert card.problem.text.startswith("The service starts ish 0.1.0")

        simulate(FakeSession(), test, home)

    def test_with_no_daemon_the_card_offers_a_start(self, home: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert card.title.text == "No ish daemon runs"
            assert card.detail.text == (
                "The next search or Refresh starts one · Watches 0 trees"
            )
            assert self.offered(card) == {"start"}

        simulate(FakeSession(), test, home)

    @pytest.mark.parametrize(
        ("kind", "fields", "said"),
        [
            (Absence.SILENT, {"pid": 7, "seconds": 5}, "it gave no answer in 5 s"),
            (Absence.LOST, {"pid": 7}, "closed the connection with no answer"),
            (Absence.NEWER, {"version": "9.0.0", "this": "1"}, "runs ish 9.0.0"),
            (Absence.UNLIKE, {"version": "0.1", "this": "1"}, "runs ish 0.1"),
        ],
        ids=["silent", "dead", "newer", "older"],
    )
    def test_a_daemon_that_the_window_cannot_use_shows_as_such(
        self, home: Path, kind: Absence, fields: dict[str, Any], said: str
    ) -> None:
        local: Any = bootstrap.build_daemon()
        local.absent = NoDaemon(kind, fields)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            card = await self.shown(user, window)
            assert card.title.text == "This window cannot use the ish daemon"
            assert said in card.problem.text
            assert self.offered(card) == {"stop", "restart"}
            window.tabs.set_value("search")
            await window.search_view.search_now("alpha")
            assert labels(window) == ["alpha"]

        simulate(FakeSession(), test, home)

    def test_a_silent_daemon_holds_no_loop(self, home: Path) -> None:
        """The call runs on a thread of its own, so Search and the lists go on."""
        asked, answers = threading.Event(), threading.Event()
        local: Any = daemon_says()

        def status(trees: Sequence[Path] | None = None) -> DaemonState:
            asked.set()
            assert answers.wait(THREAD_SECONDS)
            raise NoDaemon(Absence.SILENT, {"pid": 7, "seconds": 5})

        local.status = status

        async def test(user: User, window: app.Window) -> None:
            await until(asked.is_set, "never asked", THREAD_SECONDS)
            card = window.trees_view.daemon
            try:
                await ready(window)
                await window.search_view.search_now("alpha")
                assert labels(window) == ["alpha"]
                await card.show()
                assert card.title.text == "Asking the ish daemon..."
            finally:
                answers.set()
            await until(lambda: "cannot use" in card.title.text, "no answer", 20.0)

        simulate(FakeSession(), test, home)

    @pytest.mark.parametrize("action", ["start", "stop", "restart"])
    def test_a_button_calls_the_function_of_its_command(
        self, home: Path, calls: list[str], action: str
    ) -> None:
        if action != "start":
            daemon_says()

        async def test(user: User, window: app.Window) -> None:
            await self.shown(user, window)
            user.find(marker=f"daemon-{action}").click()
            await user.should_see(f"Did the {action}.", retries=100)
            assert calls == [action]
            if action == "stop":
                await user.should_see(daemon.STARTS_AGAIN)
            else:
                await user.should_not_see(daemon.STARTS_AGAIN, retries=1)

        simulate(FakeSession(), test, home)

    def test_a_second_click_does_nothing_while_the_first_one_works(
        self, home: Path, monkeypatch
    ) -> None:
        daemon_says()
        begun, ends = threading.Event(), threading.Event()
        made: list[int] = []

        def stop(say) -> None:
            made.append(1)
            begun.set()
            ends.wait(THREAD_SECONDS)

        monkeypatch.setitem(daemon.ACTIONS, "stop", (stop, "Stopping it..."))

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            with user:
                first = asyncio.create_task(card.act("stop"))
                await until(begun.is_set, "never began", THREAD_SECONDS)
                await card.act("stop")
                # A tick during the stop keeps what the card does.
                await card.ask()
            assert card.title.text == "Stopping it..."
            assert not any(each.enabled for each in card._buttons.values())
            ends.set()
            await first
            assert made == [1]
            assert all(each.enabled for each in card._buttons.values())

        simulate(FakeSession(), test, home)

    def test_a_stop_that_fails_says_why(self, home: Path, monkeypatch) -> None:
        daemon_says()

        def stop(say) -> None:
            raise control.CannotStop("It still runs.")

        monkeypatch.setitem(daemon.ACTIONS, "stop", (stop, "Stopping it..."))

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            with user:
                await card.act("stop")
            await user.should_see("It still runs.")
            await user.should_not_see(daemon.STARTS_AGAIN, retries=1)
            assert card.title.text == "ish daemon is running"

        simulate(FakeSession(), test, home)

    def test_the_login_switch_installs_and_removes_the_service(
        self, home: Path
    ) -> None:
        manager = FakeService()
        bootstrap.build_watch_list().add(home / "fw")

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert (card.login.value, card.login.text) == (False, "Start at login")
            user.find(marker="daemon-login").click()
            await user.should_see("Installed. The service starts now", retries=100)
            assert manager.calls == [("install", "/usr/bin")]
            await until(lambda: card._at_login, "never read again")
            assert card.login.value
            user.find(marker="daemon-login").click()
            await user.should_see("Removed the service.", retries=100)
            assert manager.calls[1:] == [("uninstall",)]

        simulate(FakeSession(), test, home, service_manager=manager)

    def test_a_disabled_service_does_not_start_at_login(self, home: Path) -> None:
        """Install stayed off for a disabled unit, which never started at login."""
        manager = FakeService(ServiceState(True, False, True))
        bootstrap.build_watch_list().add(home / "fw")

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert not card.login.value
            with user:
                await card.at_login(True)
            assert manager.calls == [("install", "/usr/bin")]
            assert card.login.value

        simulate(FakeSession(), test, home, service_manager=manager)

    def test_a_refused_install_puts_the_switch_back(self, home: Path) -> None:
        manager = FakeService(fail="no systemd")

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            user.find(marker="daemon-login").click()
            await user.should_see("no systemd", retries=100)
            await until(lambda: not card.login.value, "the switch stayed on")
            assert manager.calls == []

        simulate(FakeSession(), test, home, service_manager=manager)

    def test_a_long_reason_beside_the_switch_wraps_in_the_card(
        self, home: Path
    ) -> None:
        """A path in it ran over the card beside this one."""

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert "ish-wrap-switch" in card.login.classes

        simulate(FakeSession(), test, home)
        sheet = theme.css()
        assert ".q-toggle.ish-wrap-switch { max-width: 100%; }" in sheet
        assert (
            ".q-toggle.ish-wrap-switch .q-toggle__label "
            "{ overflow-wrap: anywhere; min-width: 0; }"
        ) in sheet

    def test_a_service_that_cannot_be_read_says_so(self, home: Path) -> None:
        class Broken(FakeService):
            def state(self) -> ServiceState:
                raise RuntimeError("no systemctl")

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            assert card.login.text == (
                "Start at login: cannot read the service: no systemctl"
            )
            assert not card.login.enabled

        simulate(FakeSession(), test, home, service_manager=Broken())

    def test_a_list_that_cannot_be_read_says_so(self, home: Path, monkeypatch) -> None:
        def broken() -> list[Path]:
            raise ConfigError("line 3 is no TOML")

        async def test(user: User, window: app.Window) -> None:
            monkeypatch.setattr(control, "watched", broken)
            card = await self.shown(user, window)
            assert "line 3 is no TOML" in card.login.text
            assert not card.login.enabled

        simulate(FakeSession(), test, home)

    def test_manage_lists_what_the_daemon_watches(self, home: Path) -> None:
        watched = home / "fw"
        behind = TreeState(watched, Phase.WAITING, behind=(home / "one",))
        daemon_says(behind)
        for name in ("gone", "other", "fw"):
            (home / name).mkdir(exist_ok=True)
            bootstrap.build_watch_list().add(home / name)
        (home / "gone").rmdir()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            card = window.trees_view.daemon
            user.find(marker="daemon-manage").click()
            await until(lambda: card.dialog.value, "the dialog never opened")
            await until(lambda: len(card.watched) == 3, "the list was never read")
            await user.should_see(places.GONE, marker="watched-state")
            await user.should_see(
                "No word of the ish daemon about this folder", marker="watched-state"
            )
            said = state_line(behind, state_in_daemon(behind), time.time())
            await user.should_see(said, marker="watched-state")

        simulate(FakeSession(), test, home)

    def test_trees_are_added_refreshed_and_removed(self, home: Path) -> None:
        session = FakeSession()
        session.path = home / "fw"
        local = daemon_says()
        lock = bootstrap.build_daemon_lock()
        assert lock.take()

        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            await user.should_see("No tree yet")
            user.find(marker="watch-this").click()
            # The daemon reads the list again by itself.
            await user.should_see(control.TAKES_IT, retries=100)
            assert control.watched() == [home / "fw"]
            assert local.stopped == []
            await until(lambda: card.watched == [home / "fw"], "never listed")
            before = session.indexed
            user.find(marker="watched-refresh").click()
            await until(lambda: session.indexed > before, "never refreshed")
            user.find(marker="watched-remove").click()
            await until(lambda: not control.watched(), "never removed")

        simulate(session, test, home)
        lock.free()

    @pytest.mark.parametrize("running", [False, True])
    def test_a_new_path_starts_a_daemon_when_none_runs(
        self, home: Path, calls: list[str], running: bool
    ) -> None:
        lock = bootstrap.build_daemon_lock()
        assert not running or lock.take()
        expected = [] if running else ["start"]

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.trees_view.watch(home / "fw", True)
                assert calls == expected
                await window.trees_view.watch(home / "fw", False)
                await window.trees_view.watch(home / "gone", True)
            assert control.watched() == []
            # A path that goes needs no daemon, and neither does one refused.
            assert calls == expected

        simulate(FakeSession(), test, home)
        lock.free()

    def test_a_daemon_that_does_not_start_says_why(
        self, home: Path, monkeypatch
    ) -> None:
        def start(say) -> None:
            raise NoDaemon(Absence.UNSTARTED, {"said": "no systemd"})

        monkeypatch.setitem(daemon.ACTIONS, "start", (start, "Starting it..."))

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.trees_view.watch(home / "fw", True)
            await user.should_see("no systemd")
            assert control.watched() == [home / "fw"]

        simulate(FakeSession(), test, home)

    @pytest.mark.parametrize(
        ("folder", "said"), [("fw", control.TAKES_IT), ("gone", "is no folder")]
    )
    def test_a_change_from_a_row_that_a_tick_deletes_is_told(
        self, home: Path, folder: str, said: str
    ) -> None:
        lock = bootstrap.build_daemon_lock()
        assert lock.take()

        async def test(user: User, window: app.Window) -> None:
            with user:
                row = ui.row()
                slot = row.default_slot
                row.delete()
                # A slot holds its element with a weak reference.
                del row
                gc.collect()
                with slot:
                    card = window.trees_view.daemon
                    await card.change_watched(add=[str(home / folder)])
            await user.should_see(said)

        simulate(FakeSession(), test, home)
        lock.free()

    def test_a_typed_folder_is_added_and_a_wrong_one_refused(
        self, home: Path, calls: list[str]
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            card = await self.shown(user, window)
            card.watch_path.set_value(str(home / "gone"))
            with user:
                await card._watch_typed()
            await user.should_see("is no folder")
            card.watch_path.set_value("  ")
            with user:
                await card._watch_typed()
            card.watch_path.set_value(str(home / "fw"))
            with user:
                await card._watch_typed()
            assert control.watched() == [home / "fw"]

        simulate(FakeSession(), test, home)

    def test_the_picker_adds_a_tree(self, home: Path, calls: list[str]) -> None:
        answers = [home / "fw", None]

        async def choose(start: Path) -> Path | None:
            return answers.pop(0)

        async def test(user: User, window: app.Window) -> None:
            await self.shown(user, window)
            user.find(marker="watch-browse").click()
            await until(lambda: bool(control.watched()), "never added")
            assert control.watched() == [home / "fw"]
            with user:
                await window.trees_view.daemon._watch_browse()

        simulate(FakeSession(), test, home, choose_folder=choose, native=True)

    def test_the_view_reads_the_service_again_while_it_shows(self, home: Path) -> None:
        reads: list[int] = []

        class Counted(FakeService):
            def state(self) -> ServiceState:
                reads.append(1)
                return super().state()

        async def test(user: User, window: app.Window) -> None:
            await window.trees_view.tick()
            assert reads == []
            window.tabs.set_value("trees")
            before = len(reads)
            await window.trees_view.tick()
            assert len(reads) > before

        simulate(FakeSession(), test, home, service_manager=Counted())

    def test_the_manager_of_this_system_is_the_default(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_service_manager", lambda: "the manager")
        window = app.Window(FakeSession(), config_path=tmp_path / "c.toml")
        assert window.trees_view.daemon._service._manager() == "the manager"


class Desk:
    """Stand in for the sign-in of a server, as ish remote login uses it."""

    host = "docs.example.invalid"

    def __init__(
        self,
        methods: Sequence[str] = ("ldap",),
        problem: str = "",
        refuse: str = "",
        kept: bool = True,
        signed: SignedIn | None = None,
        unreadable: bool = False,
    ) -> None:
        self._signed = signed
        self._unreadable = unreadable
        self._methods = list(methods)
        self._problem = problem
        self._refuse = refuse
        self._kept = kept
        self.tries: list[tuple[str, str, str]] = []
        self.signed_out = False

    def methods(self) -> list[str]:
        return self._methods

    def password_problem(self) -> str:
        return self._problem

    def sign_in(self, method: str, user: str, password: str) -> SignedIn:
        self.tries.append((method, user, password))
        if self._refuse:
            raise LoginError(self._refuse)
        return SignedIn(user, 2_000_000_000.0)

    def sign_out(self) -> bool:
        self.signed_out = True
        self._signed = None
        return self._kept

    def signed_in(self) -> SignedIn | None:
        if self._unreadable:
            raise LoginError("The token file is not JSON.")
        if self.tries and not self._refuse:
            return SignedIn(self.tries[-1][1], 2_000_000_000.0)
        return self._signed


async def until_seen(user: User, marker: str) -> None:
    """Wait for an element of a dialog that fills on a thread."""
    for _ in range(100):
        try:
            await user.should_see(marker=marker, retries=1)
            return
        except AssertionError:
            await asyncio.sleep(0.02)
    raise AssertionError(f"{marker} never showed.")


class TestSignIn:
    """The window could reach a server, and sign in to none."""

    def test_signing_in_keeps_no_password_and_reads_the_server(
        self, tmp_path: Path
    ) -> None:
        desk = Desk()
        made: list[int] = []

        def connect() -> FakeRemote:
            made.append(1)
            return FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.trees_view.sign_in()
            await until_seen(user, "sign-in-user")
            await user.should_see("Sign in to docs.example.invalid")
            # One method needs no choice, so its field stays hidden.
            await user.should_not_see(marker="sign-in-method")
            user.find(marker="sign-in-user").type("dave")
            user.find(marker="sign-in-password").type("secret")
            user.find(marker="sign-in-go").click()
            for _ in range(100):
                if window.remote_on:
                    break
                await asyncio.sleep(0.02)
            assert desk.tries == [("ldap", "dave", "secret")]
            assert window_field(user, "sign-in-password").value == ""
            assert window.remote_on and made == [1]
            await user.should_see("Signed in to docs.example.invalid as dave.")

        simulate(
            with_server(), test, tmp_path, make_login=lambda _s: desk, connect=connect
        )

    def test_a_refused_password_says_why_and_is_not_kept(self, tmp_path: Path) -> None:
        desk = Desk(refuse="The directory refused the password.")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.trees_view.sign_in()
            await until_seen(user, "sign-in-user")
            user.find(marker="sign-in-user").type("dave")
            user.find(marker="sign-in-password").type("wrong")
            user.find(marker="sign-in-password").trigger("keydown.enter")
            for _ in range(100):
                if desk.tries:
                    break
                await asyncio.sleep(0.02)
            await user.should_see("The directory refused the password.", retries=20)
            assert window_field(user, "sign-in-password").value == ""
            assert not window.remote_on

        simulate(with_server(), test, tmp_path, make_login=lambda _s: desk)

    def test_an_empty_field_asks_for_both(self, tmp_path: Path) -> None:
        desk = Desk(methods=("ldap", "token"))

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.trees_view.sign_in()
            await until_seen(user, "sign-in-user")
            assert window_field(user, "sign-in-method").visible
            user.find(marker="sign-in-go").click()
            await user.should_see("Give a user name and a password.", retries=20)
            assert desk.tries == []

        simulate(with_server(), test, tmp_path, make_login=lambda _s: desk)

    @pytest.mark.parametrize(
        ("desk", "said"),
        [
            (Desk(methods=()), "offers no sign-in"),
            (
                Desk(problem="No password goes over http."),
                "No password goes over http.",
            ),
        ],
    )
    def test_no_form_when_the_server_takes_no_password(
        self, tmp_path: Path, desk: Desk, said: str
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                window.trees_view.sign_in()
            for _ in range(100):
                try:
                    await user.should_see(said, retries=1)
                    break
                except AssertionError:
                    await asyncio.sleep(0.02)
            await user.should_not_see(marker="sign-in-password")

        simulate(with_server(), test, tmp_path, make_login=lambda _s: desk)

    def test_a_server_that_cannot_be_reached_says_so(self, tmp_path: Path) -> None:
        def refuse(_settings: Any) -> Desk:
            raise RuntimeError("connection refused")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.trees_view.sign_in()
            for _ in range(100):
                try:
                    await user.should_see("Cannot reach the server", retries=1)
                    return
                except AssertionError:
                    await asyncio.sleep(0.02)
            raise AssertionError("no message")

        simulate(with_server(), test, tmp_path, make_login=refuse)

    def test_remote_with_no_login_opens_the_sign_in(self, tmp_path: Path) -> None:
        def unsigned() -> FakeRemote:
            raise ChunkSourceError("Set ISH_MCP_TOKEN, or run: ish remote login")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.set_remote(not window.remote_on)
            await until_seen(user, "sign-in-title")
            assert not window.remote_on

        simulate(
            with_server(),
            test,
            tmp_path,
            connect=unsigned,
            make_login=lambda _s: Desk(),
        )

    def test_an_expired_login_in_a_search_or_a_question_opens_it(
        self, tmp_path: Path
    ) -> None:
        server = FakeRemote()

        def expired(*_a: Any, **_k: Any) -> Any:
            raise ChunkSourceError(
                "The server refused your login. Run: ish remote login"
            )

        server.find = expired
        server.ask = expired
        opened: list[int] = []

        async def test(user: User, window: app.Window) -> None:
            window.trees_view.sign_in = lambda: opened.append(1)
            with user:
                window.set_remote(not window.remote_on)
            # Let the search that switching starts end, so this one runs.
            await asyncio.sleep(0.2)
            await window.search_view.search_now("rem")
            window.chat_view.question.set_value("why?")
            await window.chat_view.ask()
            assert len(opened) == 2

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_trees_signs_in_and_out(self, tmp_path: Path) -> None:
        desk = Desk(signed=SignedIn("dave", 2_000_000_000.0))

        async def test(user: User, window: app.Window) -> None:
            await window.trees_view.show_server()
            await user.should_see("Signed in to docs.example.invalid as dave until")
            user.find(marker="server-sign-in").click()
            await until_seen(user, "sign-in-title")
            with user:
                window.set_remote(not window.remote_on)
            assert window.remote_on
            user.find(marker="server-sign-out").click()
            for _ in range(100):
                if desk.signed_out:
                    break
                await asyncio.sleep(0.02)
            await user.should_see("Signed out of docs.example.invalid.", retries=20)
            assert not window.remote_on
            await window.trees_view.show_server()
            await user.should_see("Not signed in to docs.example.invalid.")

        simulate(
            with_server(),
            test,
            tmp_path,
            make_login=lambda _s: desk,
            connect=FakeRemote,
        )

    def test_a_login_that_cannot_be_read_says_why(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await window.trees_view.show_server()
            await user.should_see("Cannot read the login: The token file is not JSON.")

        simulate(
            with_server(), test, tmp_path, make_login=lambda _s: Desk(unreadable=True)
        )

    def test_sign_out_with_no_token_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.trees_view.sign_out()
            await user.should_see(
                "No login token of docs.example.invalid is kept here."
            )

        simulate(with_server(), test, tmp_path, make_login=lambda _s: Desk(kept=False))

    def test_sign_out_that_fails_says_why(self, tmp_path: Path) -> None:
        def refuse(_settings: Any) -> Desk:
            raise RuntimeError("no file")

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.trees_view.sign_out()
            await user.should_see("Cannot sign out: no file")

        simulate(with_server(), test, tmp_path, make_login=refuse)

    def test_no_server_named_shows_no_sign_in(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await window.trees_view.show_server()
            await user.should_see("No server is set.")
            await user.should_not_see(marker="server-sign-in")

        simulate(FakeSession(), test, tmp_path)

    def test_the_sign_in_of_the_settings_is_the_default(self, monkeypatch) -> None:
        from ish import bootstrap

        monkeypatch.setattr(
            bootstrap, "build_login", lambda settings: ("desk", settings)
        )
        assert app._login_desk("settings") == ("desk", "settings")
        assert app.needs_login(RuntimeError("run: ish remote login"))
        assert not app.needs_login(RuntimeError("timeout"))


def window_field(user: User, marker: str) -> Any:
    """Return the one element with *marker*."""
    (element,) = user.find(marker=marker).elements
    return element


class TestLauncher:
    """A package cannot add a launcher as it installs, so the window asks once."""

    def test_the_window_asks_once_and_adds_it(self, tmp_path: Path) -> None:
        made: list[Path] = []

        async def test(user: User, window: app.Window) -> None:
            await window_ready_for_offer(user)
            user.find(marker="launcher-add").click()
            assert made == [Path("/tree")]
            await user.should_see("Added to the menu: /menu/ish.desktop")
            saved = gui_state.load(tmp_path / "state" / "gui.json")
            assert saved.launcher_offered is True

        simulate(
            FakeSession(),
            test,
            tmp_path,
            launcher_at=lambda _tree: tmp_path / "none",
            make_launcher=lambda tree: made.append(tree) or Path("/menu/ish.desktop"),
        )

    def test_not_now_is_remembered(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await window_ready_for_offer(user)
            user.find(marker="launcher-later").click()
            assert gui_state.load(tmp_path / "state" / "gui.json").launcher_offered
            with user:
                window.offer_launcher()

        simulate(
            FakeSession(), test, tmp_path, launcher_at=lambda _t: tmp_path / "none"
        )

    def test_a_launcher_that_exists_is_not_offered(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                window.offer_launcher()
            await user.should_not_see(marker="launcher-add")

        simulate(FakeSession(), test, tmp_path)

    def test_settings_adds_it_and_a_refusal_says_why(self, tmp_path: Path) -> None:
        def refuse(tree: Path) -> Path:
            raise launcher.LauncherError("access denied")

        async def test(user: User, window: app.Window) -> None:
            user.find(marker="add-launcher").click()
            await user.should_see("Cannot add the launcher: access denied")

        simulate(FakeSession(), test, tmp_path, make_launcher=refuse)

    def test_the_launcher_of_this_system_is_the_default(self, tmp_path: Path) -> None:
        window = app.Window(FakeSession(), config_path=tmp_path / "c.toml")
        assert window._make_launcher is launcher.install_for
        assert window._launcher_at is launcher.placed


async def window_ready_for_offer(user: User) -> None:
    """Wait for the one-time question of the launcher."""
    for _ in range(100):
        try:
            await user.should_see(marker="launcher-add", retries=1)
            return
        except AssertionError:
            await asyncio.sleep(0.02)
    raise AssertionError("The window did not ask to add a launcher.")


class TestHealth:
    def test_opening_health_runs_the_checks_once(self, tmp_path: Path) -> None:
        runs: list[Path] = []

        def checks(path: Path, session: Any) -> list[doctor.Check]:
            runs.append(path)
            return [
                doctor.Check("Embedder", doctor.FAIL, "refused", "Start Ollama."),
                doctor.Check("Config", doctor.OK, "reads", "never shown"),
            ]

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("refused", marker="health-fail", retries=50)
            await user.should_see("Start Ollama.")
            await user.should_not_see("never shown")
            window.tabs.set_value("search")
            window.tabs.set_value("trees")
            assert runs == [Path("/tree")]
            user.find(marker="check-health").click()
            for _ in range(50):
                if len(runs) == 2:
                    break
                await asyncio.sleep(0.02)
            assert len(runs) == 2

        simulate(FakeSession(), test, tmp_path, checks=checks)


class TestRepair:
    """Health said how to fix a finding, and had no way to do it."""

    @staticmethod
    def checks(repair: tuple[str, ...]):
        runs: list[int] = []

        def checks(path: Path, session: Any) -> list[doctor.Check]:
            runs.append(1)
            level = doctor.OK if len(runs) > 1 else doctor.WARN
            return [doctor.Check("Index", level, "no index", "Run it.", repair)]

        return checks, runs

    def test_a_repair_runs_its_command_and_checks_again(self, tmp_path: Path) -> None:
        checks, runs = self.checks(("index", "/tree"))
        ran: list[tuple[str, ...]] = []

        def repair(words) -> bool:
            ran.append(tuple(words))
            return True

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("ish index /tree", retries=50)
            user.find(marker="health-repair").click()
            await user.should_see("Done: ish index /tree", retries=50)
            for _ in range(50):
                if len(runs) == 2:
                    break
                await asyncio.sleep(0.02)
            assert ran == [("index", "/tree")]
            assert len(runs) == 2
            await user.should_see(marker="health-ok", retries=50)
            await user.should_not_see(marker="health-repair")

        simulate(FakeSession(), test, tmp_path, checks=checks, repair=repair)

    def test_a_repair_that_fails_says_so(self, tmp_path: Path) -> None:
        checks, _runs = self.checks(("daemon", "restart"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("ish daemon restart", retries=50)
            user.find(marker="health-repair").click()
            await user.should_see("ish daemon restart failed", retries=50)

        simulate(
            FakeSession(), test, tmp_path, checks=checks, repair=lambda words: False
        )

    def test_a_repair_that_raises_says_so(self, tmp_path: Path) -> None:
        checks, _runs = self.checks(("daemon", "restart"))

        def repair(words) -> bool:
            raise RuntimeError("gone")

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("ish daemon restart", retries=50)
            user.find(marker="health-repair").click()
            await user.should_see("ish daemon restart failed", retries=50)

        simulate(FakeSession(), test, tmp_path, checks=checks, repair=repair)

    def test_an_update_asks_to_open_the_window_again(self, tmp_path: Path) -> None:
        checks, _runs = self.checks(doctor.UPDATE)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("ish update", retries=50)
            user.find(marker="health-repair").click()
            await user.should_see("Close the window and open it again", retries=50)
            assert not window.update_button.visible

        simulate(
            FakeSession(), test, tmp_path, checks=checks, repair=lambda words: True
        )

    def test_the_repair_of_doctor_is_the_default(self, tmp_path: Path) -> None:
        window = app.Window(FakeSession(), config_path=tmp_path / "c.toml")
        assert window.trees_view.health._repair is doctor.repair


class TestSettings:
    def test_the_options_of_the_window_come_first_and_open(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            sections = list(window.settings_view._sections)
            assert sections[0] == WINDOW
            box, names = window.settings_view._sections[WINDOW]
            assert box.value is True
            assert "gui_scheme" in names
            assert window.settings_view._sections[sections[1]][0].value is False

        simulate(FakeSession(), test, tmp_path)

    def path(self, tmp_path: Path) -> Path:
        return tmp_path / "config.toml"

    def test_a_text_field_writes_its_option_on_enter(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            field = user.find(marker="setting-tui_limit")
            field.clear().type("30").trigger("keydown.enter")
            assert self.path(tmp_path).read_text() == "tui_limit = 30\n"
            await user.should_see("Saved tui_limit. It applies when the tree")

        simulate(FakeSession(), test, tmp_path)

    def test_leaving_a_field_unchanged_writes_nothing(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            user.find(marker="setting-tui_limit").trigger("blur")
            assert not self.path(tmp_path).exists()

        simulate(FakeSession(), test, tmp_path)

    def test_a_list_is_written_as_its_items(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                window.settings_view.save_text(field_of("ignore"), ".git, build ,")
            assert self.path(tmp_path).read_text() == 'ignore = [".git", "build"]\n'

        simulate(FakeSession(), test, tmp_path)

    def test_a_credit_keeps_its_commas_and_a_line_is_one_entry(
        self, tmp_path: Path
    ) -> None:
        """The form cut a credit at each comma, and so dropped its license."""
        credit = "wiki=Example Wiki, CC BY 4.0, https://example.com/license"
        session = FakeSession()
        session.settings = replace(session.settings, source_credit=(credit,))

        async def test(user: User, window: app.Window) -> None:
            field = window.settings_view._widgets["source_credit"]
            assert field.value == credit
            typed = user.find(marker="setting-source_credit")
            typed.type("\nnotes=The team")
            # Enter starts the next line, so the field saves when it loses focus.
            typed.trigger("keydown.enter")
            assert not self.path(tmp_path).exists()
            typed.trigger("blur")
            written = tomllib.loads(self.path(tmp_path).read_text())
            assert written == {"source_credit": [credit, "notes=The team"]}

        simulate(session, test, tmp_path)

    def test_the_editor_applies_at_once(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                window.settings_view.save_text(field_of("editor"), "vscode")
            assert window.editor == "vscode"
            await user.should_see("Saved editor.")

        simulate(FakeSession(), test, tmp_path)

    def test_a_value_the_option_cannot_hold_says_why(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                window.settings_view.save_text(field_of("tui_limit"), "many")
            await user.should_see("invalid value")
            assert not self.path(tmp_path).exists()

        simulate(FakeSession(), test, tmp_path)

    def test_a_switch_and_a_choice_write_their_option(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            switches = [f for f in fields(Settings) if isinstance(f.default, bool)]
            name = switches[0].name
            with user:
                window.settings_view._widgets[name].set_value(not switches[0].default)
            window.settings_view._widgets["format"].set_value("grep")
            text = self.path(tmp_path).read_text()
            assert f"{name} = {str(not switches[0].default).lower()}\n" in text
            assert 'format = "grep"\n' in text
            with user:
                window.settings_view._widgets["gui_theme"].set_value("light")
            assert window.mode == "light"

        simulate(FakeSession(), test, tmp_path)

    def test_reset_removes_the_option_and_shows_the_default(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                window.settings_view.save_text(field_of("tui_limit"), "30")
                window.settings_view.save_text(field_of("editor"), "vscode")
                window.save_mode("dark")
            user.find(marker="reset-tui_limit").click()
            user.find(marker="reset-editor").click()
            user.find(marker="reset-gui_theme").click()
            assert self.path(tmp_path).read_text() == ""
            assert window.settings_view._widgets["tui_limit"].value == "50"
            assert window.editor == ""
            assert window.mode == "system"
            await user.should_see("tui_limit uses its default.")

        simulate(FakeSession(), test, tmp_path)

    def test_reset_of_a_file_that_is_not_toml_says_why(self, tmp_path: Path) -> None:
        self.path(tmp_path).write_text("= x", encoding="utf-8")

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.settings_view.reset(field_of("tui_limit"))
            await user.should_see("Cannot read")

        simulate(FakeSession(), test, tmp_path)

    def test_a_setting_of_the_tree_is_named(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(
            app.config,
            "overridden_by",
            lambda _start, name: (
                Path("/tree/ish.toml") if name == "tui_limit" else None
            ),
        )

        async def test(user: User, window: app.Window) -> None:
            await user.should_see("/tree/ish.toml sets this, over your config file.")

        simulate(FakeSession(), test, tmp_path)

    def test_the_tree_of_the_index_sets_what_the_index_holds(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The view named the file of the folder, which decides no index."""
        asked: dict[str, Path] = {}
        monkeypatch.setattr(
            app.config, "overridden_by", lambda start, name: asked.update({name: start})
        )
        session = FakeSession()
        session.path = Path("/tree/sub")

        async def test(user: User, window: app.Window) -> None:
            assert asked["model"] == Path("/tree")
            assert asked["tui_limit"] == Path("/tree/sub")

        simulate(session, test, tmp_path)

    def test_the_filter_shows_the_settings_that_match(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            user.find(marker="find-setting").type("tui_l")
            assert window.settings_view._setting_rows["tui_limit"].visible
            assert not window.settings_view._setting_rows["editor"].visible
            box, _names = window.settings_view._sections["interactive picker (-i)"]
            assert box.value is True
            user.find(marker="find-setting").clear()
            assert window.settings_view._setting_rows["editor"].visible

        simulate(FakeSession(), test, tmp_path)


class TestDefaults:
    def test_a_tree_opens_with_the_settings_of_its_files(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.interfaces.python import api

        monkeypatch.setattr(api, "Ish", lambda tree: ("session of", tree))
        assert app._open_session(tmp_path) == ("session of", tmp_path)

    def test_no_native_window_has_no_picker(self, monkeypatch) -> None:
        from nicegui import app as nicegui_app

        monkeypatch.setattr(nicegui_app.native, "main_window", None)
        assert asyncio.run(app._system_folder(Path("/"))) is None

    @pytest.mark.parametrize(
        ("answer", "chosen"), [(("/fw",), Path("/fw")), (None, None)]
    )
    def test_the_picker_of_the_window_gives_the_folder(
        self, monkeypatch, answer, chosen
    ) -> None:
        from nicegui import app as nicegui_app

        seen: list[tuple] = []

        class Picker:
            async def create_file_dialog(self, kind, directory=""):
                seen.append((kind, directory))
                return answer

        class FileDialog:
            FOLDER = 20

        # pywebview comes with a window extra, which the suite runs without.
        monkeypatch.setitem(
            sys.modules, "webview", SimpleNamespace(FileDialog=FileDialog)
        )
        monkeypatch.setattr(nicegui_app.native, "main_window", Picker())
        assert asyncio.run(app._system_folder(Path("/src"))) == chosen
        assert seen[0][0] == 20
        assert seen[0][1] == "/src"


class TestRun:
    @pytest.fixture(autouse=True)
    def _served(self, monkeypatch) -> None:
        """Give each start the app of a new process."""
        from nicegui import app as served

        monkeypatch.setattr(served, "user_middleware", [])
        monkeypatch.setattr(served, "middleware_stack", None)

    def test_the_server_refuses_the_page_of_another_site(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Another page in the browser could read the window and click in it."""
        from nicegui import app as served
        from nicegui import native

        monkeypatch.setattr(app.ui, "run", lambda root, **kw: None)
        monkeypatch.setattr(native, "find_open_port", lambda: 8123)
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=False)
        socket = "/_nicegui_ws/socket.io/"

        async def status(path: str, host: str, site: str = "none") -> int:
            sent: list[Any] = []

            async def send(message: Any) -> None:
                sent.append(message)

            async def receive() -> dict:
                return {"type": "http.request", "body": b"", "more_body": False}

            scope = {
                "type": "http",
                "method": "GET",
                "path": path,
                "raw_path": path.encode(),
                "root_path": "",
                "query_string": b"EIO=4&transport=polling",
                "headers": [
                    (b"host", host.encode()),
                    (b"sec-fetch-site", site.encode()),
                ],
                "server": ("127.0.0.1", 8123),
                "client": ("127.0.0.1", 50000),
                "scheme": "http",
                "http_version": "1.1",
            }
            await served(scope, receive, send)
            return sent[0]["status"]

        assert asyncio.run(status(socket, "127.0.0.1:8123")) == 200
        assert asyncio.run(status(socket, "other.example:8123")) == 403
        assert asyncio.run(status("/", "other.example:8123")) == 403
        assert asyncio.run(status("/", "127.0.0.1:8123", "cross-site")) == 403

    def test_the_window_listens_on_the_loopback_address(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        seen: list[dict] = []
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: seen.append(kw))
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=True)
        assert seen[0]["host"] == "127.0.0.1"
        assert seen[0]["native"] is True
        assert seen[0]["favicon"] == app.ICON
        assert seen[0]["title"] == "ish — tree"
        assert seen[0]["window_size"] == (1280, 800)

    def test_system_mode_takes_what_the_desktop_prefers(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        seen: list[dict] = []
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: seen.append(kw))
        monkeypatch.setattr(app.theme, "desktop_prefers_dark", lambda: True)
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=True)
        assert seen[0]["dark"] is True

    def test_a_browser_tab_takes_no_window_size(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        seen: list[dict] = []
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: seen.append(kw))
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=False)
        assert seen[0]["window_size"] is None

    def test_the_window_takes_a_free_port(self, tmp_path: Path, monkeypatch) -> None:
        """A second window, or any program on port 8080, made the window fail."""
        from nicegui import native

        seen: list[dict] = []
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: seen.append(kw))
        monkeypatch.setattr(native, "find_open_port", lambda: 8123)
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=False)
        assert seen[0]["port"] == 8123

    def test_the_window_takes_the_port_it_is_given(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        seen: list[dict] = []
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: seen.append(kw))
        app.run(FakeSession(), config_path=tmp_path / "c", native=False, port=8456)
        assert seen[0]["port"] == 8456

    @pytest.mark.parametrize(
        ("native", "said"),
        [
            (False, "The window is at http://127.0.0.1:8456. Press ctrl+c to stop it."),
            (True, ""),
        ],
    )
    def test_a_tab_says_where_it_is_once_the_server_listens(
        self, tmp_path: Path, monkeypatch, capsys, native: bool, said: str
    ) -> None:
        """A person whose browser did not open could not find the window.

        Run the hooks of the start as NiceGUI does, before the server
        listens, and then let the server listen. NiceGUI 3.8 awaits only a
        hook that is a coroutine function, so this start does the same.
        """
        from nicegui import app as served
        from nicegui.server import Server

        hooks: list = []
        server = SimpleNamespace(started=False)
        monkeypatch.setattr(Server, "instance", server, raising=False)
        monkeypatch.setattr(served, "on_startup", hooks.append)

        async def serve() -> None:
            started = [(hook, hook()) for hook in hooks]
            waits = [
                asyncio.ensure_future(result)
                for hook, result in started
                if inspect.iscoroutinefunction(hook)
            ]
            for _ in range(3):
                await asyncio.sleep(0)
            assert capsys.readouterr().err == ""
            server.started = True
            await asyncio.gather(*waits)

        monkeypatch.setattr(app.ui, "run", lambda root, **kw: asyncio.run(serve()))
        app.run(FakeSession(), config_path=tmp_path / "c", native=native, port=8456)
        assert capsys.readouterr().err.splitlines() == ([said] if said else [])

    def test_the_window_closes_when_the_server_stops(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A stopped ish gui left its window behind, empty."""
        import inspect

        from nicegui import app as served

        hooks: list = []
        closed: list[str] = []
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: None)
        monkeypatch.setattr(served, "on_shutdown", hooks.append)
        monkeypatch.setattr(
            app, "close_windows", lambda children=None: closed.append("closed")
        )
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=True)
        (hook,) = hooks
        # NiceGUI hands a hook of one parameter the app, which the hook
        # took for its list of processes, and failed.
        assert len(inspect.signature(hook).parameters) == 0
        hook()
        assert closed == ["closed"]

    @pytest.mark.parametrize("presses", [1, 2])
    def test_ctrl_c_writes_no_traceback(
        self, tmp_path: Path, monkeypatch, caplog, presses: int
    ) -> None:
        """A second ctrl+c wrote the traceback of a cancelled task of the server."""
        from nicegui import native
        from nicegui.server import Server
        from starlette.applications import Starlette

        def serve(_root, **options) -> None:
            where = {name: options[name] for name in ("host", "port")}
            # The records go to the log of the test, as no config takes them.
            server = uvicorn.Server(
                uvicorn.Config(Starlette(), lifespan="on", log_config=None, **where)
            )
            monkeypatch.setattr(Server, "instance", server, raising=False)
            started = server.startup

            async def interrupted(sockets=None) -> None:
                await started(sockets)
                for _ in range(presses):
                    signal.raise_signal(signal.SIGINT)

            monkeypatch.setattr(server, "startup", interrupted)
            server.run()

        monkeypatch.setattr(app.ui, "run", serve)
        port = native.find_open_port()
        caplog.set_level(logging.INFO, "uvicorn.error")
        with pytest.raises(KeyboardInterrupt):
            app.run(FakeSession(), config_path=tmp_path / "c", native=False, port=port)
        assert "Started server process" in caplog.text
        assert "Traceback" not in caplog.text

    def test_an_error_of_a_server_that_runs_still_shows(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        from nicegui.server import Server

        server = SimpleNamespace(force_exit=False)
        monkeypatch.setattr(Server, "instance", server, raising=False)
        errors = logging.getLogger("uvicorn.error")

        def fail(_root, **_options) -> None:
            errors.error("a request failed")
            server.force_exit = True
            errors.error("a task was cancelled")

        monkeypatch.setattr(app.ui, "run", fail)
        app.run(FakeSession(), config_path=tmp_path / "c", native=False, port=8456)
        errors.error("after the window")
        said = [r.getMessage() for r in caplog.records if r.name == errors.name]
        assert said == ["a request failed", "after the window"]

    @pytest.mark.parametrize("native", [True, False])
    def test_a_child_process_runs_no_module_of_the_tree(
        self, tmp_path: Path, native: bool
    ) -> None:
        """The process of the window ran a module of the tree it opened in."""
        tree = tmp_path / "tree"
        tree.mkdir()
        marker = tmp_path / "marker"
        (tree / "multiprocessing.py").write_text(f"open({str(marker)!r}, 'w')\n")
        script = tmp_path / "start.py"
        script.write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "from nicegui.run import SPAWN_CONTEXT\n"
            "from ish.interfaces.gui import app\n"
            "def started(root, **options):\n"
            "    child = SPAWN_CONTEXT.Process(target=os.getpid)\n"
            "    child.start()\n"
            "    child.join()\n"
            "    sys.exit(child.exitcode)\n"
            "if __name__ == '__main__':\n"
            "    app.ui.run = started\n"
            "    app.Window = lambda *a, **k: SimpleNamespace(\n"
            "        build=None, mode='light', desktop_dark=False\n"
            "    )\n"
            "    session = SimpleNamespace(path=Path('tree'))\n"
            f"    app.run(session, config_path=Path('c.toml'), native={native})\n"
        )
        environ = {k: v for k, v in os.environ.items() if k != "PYTHONSAFEPATH"}
        done = subprocess.run(
            [sys.executable, str(script)],
            cwd=tree,
            env=environ,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert (done.returncode, marker.exists()) == (0, False), done.stderr

    def test_a_program_the_window_starts_later_sees_no_change(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A terminal that the window opens runs Python the way of the user."""
        from nicegui import app as served

        monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
        hooks: list = []
        seen: list[str | None] = []

        def ran(root, **options) -> None:
            seen.append(os.environ.get("PYTHONSAFEPATH"))
            hooks[0]()
            seen.append(os.environ.get("PYTHONSAFEPATH"))

        monkeypatch.setattr(app.ui, "run", ran)
        monkeypatch.setattr(served, "on_startup", hooks.append)
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=True)
        assert seen == ["1", None]

    def test_a_window_that_cannot_start_leaves_no_change(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        def refuse(root, **options) -> None:
            raise OSError("no port")

        monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
        monkeypatch.setattr(app.ui, "run", refuse)
        with pytest.raises(OSError, match="no port"):
            app.run(FakeSession(), config_path=tmp_path / "c.toml", native=True)
        assert "PYTHONSAFEPATH" not in os.environ

    def test_the_safe_path_of_the_user_stays(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("PYTHONSAFEPATH", "yes")
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: None)
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=True)
        assert os.environ["PYTHONSAFEPATH"] == "yes"

    def test_closing_stops_each_child_process(self) -> None:
        class Child:
            def __init__(self) -> None:
                self.steps: list[str] = []

            def terminate(self) -> None:
                self.steps.append("terminate")

            def join(self, timeout: float) -> None:
                self.steps.append(f"join {timeout}")

        children = [Child(), Child()]
        app.close_windows(lambda: children)
        assert [child.steps for child in children] == [["terminate", "join 2"]] * 2

    def test_closing_reads_the_processes_of_this_one_by_default(
        self, monkeypatch
    ) -> None:
        asked: list[str] = []
        monkeypatch.setattr(
            app.multiprocessing, "active_children", lambda: asked.append("asked") or []
        )
        app.close_windows()
        assert asked == ["asked"]


class TestUpdate:
    """The window names a newer ish, and updates it only when asked."""

    FOUND = updates.Update("0.17.0", "0.18.0", ("pipx", "upgrade", "x"))

    @staticmethod
    async def offered(user: User, window: app.Window) -> None:
        for _ in range(100):
            if window.update is not None:
                break
            await asyncio.sleep(0.02)
        assert window.update_button.visible

    def test_a_newer_ish_shows_the_button_and_runs_on_update(self, tmp_path) -> None:
        applied: list = []

        async def test(user: User, window: app.Window) -> None:
            await self.offered(user, window)
            assert window.update_button.text == "ish 0.18.0"
            user.find(marker="update").click()
            await user.should_see("pipx upgrade x")
            user.find(marker="update-run").click()
            for _ in range(100):
                if applied:
                    break
                await asyncio.sleep(0.02)
            await user.should_see("Updated to ish 0.18.0")
            assert applied == [self.FOUND]
            assert not window.update_button.visible

        simulate(
            FakeSession(),
            test,
            tmp_path,
            find_update=lambda: self.FOUND,
            apply_update=lambda found: applied.append(found) or True,
        )

    def test_not_now_runs_nothing(self, tmp_path) -> None:
        def never(_found):
            raise AssertionError("updated")

        async def test(user: User, window: app.Window) -> None:
            await self.offered(user, window)
            user.find(marker="update").click()
            user.find(marker="update-later").click()
            dialogs = user.find(ui.dialog).elements
            assert dialogs and not any(d.value for d in dialogs)

        simulate(
            FakeSession(),
            test,
            tmp_path,
            find_update=lambda: self.FOUND,
            apply_update=never,
        )

    def test_a_failed_update_names_the_command(self, tmp_path) -> None:
        def broken(_found):
            raise OSError("no pipx")

        async def test(user: User, window: app.Window) -> None:
            await self.offered(user, window)
            with user:
                await window.run_update()
            await user.should_see("The update failed. Run it by hand: pipx upgrade x")
            assert window.update_button.visible

        simulate(
            FakeSession(),
            test,
            tmp_path,
            find_update=lambda: self.FOUND,
            apply_update=broken,
        )

    def test_a_tool_it_cannot_name_gets_no_update_button(self, tmp_path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await self.offered(user, window)
            user.find(marker="update").click()
            await user.should_see("Update it the way you installed it.")
            await user.should_not_see(marker="update-run")

        simulate(
            FakeSession(),
            test,
            tmp_path,
            find_update=lambda: updates.Update("0.17.0", "0.18.0"),
        )

    def test_no_update_or_a_failed_question_shows_nothing(self, tmp_path) -> None:
        def broken():
            raise OSError("no network")

        async def test(user: User, window: app.Window) -> None:
            await asyncio.sleep(0.1)
            assert not window.update_button.visible
            assert window.update is None
            with user:
                window.offer_update()
                await window.run_update()
            await window.look_for_update()

        simulate(FakeSession(), test, tmp_path, find_update=broken)

    @pytest.mark.parametrize("done", [True, False])
    def test_what_the_update_says_of_the_daemon_shows(
        self, tmp_path, monkeypatch, done: bool
    ) -> None:
        """The button calls the function of ``ish update``, which ends the daemon."""

        def apply(found, *, say, warn) -> bool:
            assert found is self.FOUND
            say("Asked for a start of the ish daemon.")
            warn("The update goes on with the ish daemon as it is.")
            return done

        monkeypatch.setattr(updates, "apply", apply)

        async def test(user: User, window: app.Window) -> None:
            await self.offered(user, window)
            with user:
                await window.run_update()
            await user.should_see("Asked for a start of the ish daemon.")
            await user.should_see("The update goes on with the ish daemon as it is.")
            await user.should_see("Updated to ish" if done else "The update failed.")

        simulate(FakeSession(), test, tmp_path, find_update=lambda: self.FOUND)

    def test_the_default_asks_the_update_module(self, tmp_path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await window.look_for_update()
            # The conftest leaves PyPI silent.
            assert window.update is None

        simulate(FakeSession(), test, tmp_path, find_update=None)


class TestSetupSteps:
    """The Setup view takes the steps of ish setup, above the targets."""

    @staticmethod
    def steps(written: list) -> list[setups.Step]:
        held: dict[str, str] = {}

        def apply(s, c, typed):
            if c.value == "boom":
                raise ValueError("no way")
            held["remote"] = typed
            written.append((c.value, typed))
            return [f"remote = {typed}"]

        return [
            setups.Step(
                "server",
                "Server",
                "Does your team keep a tree on a server?",
                lambda s: setups.Standing(bool(held), "done" if held else "No server."),
                lambda s: [
                    setups.Choice(setups.TYPED, "Name a server", "the URL", True),
                    setups.Choice("boom", "Break"),
                ],
                apply,
                typed_label="URL",
            ),
            setups.Step(
                "broken",
                "Broken",
                "?",
                lambda s: (_ for _ in ()).throw(OSError("down")),
                lambda s: [],
                lambda s, c, t: [],
            ),
        ]

    def test_a_step_is_applied_and_shown_done(self, tmp_path: Path) -> None:
        written: list = []

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.setup_view.show_setup()
            await user.should_see("No server.")
            await user.should_see("The check failed: down")
            user.find(marker="step-typed-server").type("https://ish.example.com/mcp")
            user.find(marker="step-apply-server").click()
            for _ in range(100):
                if written:
                    break
                await asyncio.sleep(0.02)
            assert written == [(setups.TYPED, "https://ish.example.com/mcp")]
            await user.should_see("remote = https://ish.example.com/mcp")
            await user.should_not_see(marker="step-apply-server")

        simulate(FakeSession(), test, tmp_path, setup_steps=self.steps(written))

    def test_a_refused_choice_says_why(self, tmp_path: Path) -> None:
        steps = self.steps([])
        offer = steps[0].offer
        steps[0].offer = lambda s: [
            setups.Choice(c.value, c.label, c.note, c.value == "boom") for c in offer(s)
        ]

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.setup_view.show_setup()
            user.find(marker="step-apply-server").click()
            await user.should_see("Not done: no way")

        simulate(FakeSession(), test, tmp_path, setup_steps=steps)

    def test_a_first_window_opens_on_setup(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            assert window.tabs.value == "setup"
            assert not window.rail.visible

        simulate(FakeSession(), test, tmp_path, first_run=None)

    def test_the_defaults_read_the_real_steps(self, tmp_path: Path) -> None:
        window = app.Window(
            FakeSession(),
            config_path=tmp_path / "config.toml",
            state_path=tmp_path / "gui.json",
        )
        assert [s.name for s in window.setup_view._steps] == [
            "embedding",
            "answers",
            "server",
        ]
        assert window.setup_view._load().remote == ""


async def until(check: Callable[[], bool], what: str, seconds: float = 2.0) -> None:
    """Wait for *check* to hold, or fail with *what* after *seconds*.

    A test that waits on a thread gives more time, so a slow runner does
    not fail it.
    """
    for _ in range(round(seconds / 0.02)):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(what)


# How long a test of the refresh behind the window waits for its thread.
THREAD_SECONDS = 20.0


class TestRail:
    """The window showed seven views as icons of equal weight."""

    def path(self, tmp_path: Path) -> Path:
        return tmp_path / "state" / "gui.json"

    def test_the_rail_holds_three_labelled_places(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            tabs = window.tabs.default_slot.children
            assert [(t.props["name"], t.props["label"]) for t in tabs] == [
                ("search", "Search"),
                ("chat", "Chat"),
                ("trees", "Trees"),
            ]
            # The theme button and the gear sit in the rail, not the footer.
            assert window.toggle.parent_slot.parent is window.rail
            assert window.gear.parent_slot.parent is window.rail

        simulate(FakeSession(), test, tmp_path)

    def test_the_gear_opens_settings_and_marks_it(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            user.find(marker="settings").click()
            assert window.tabs.value == "settings"
            assert "ish-active" in window.gear.classes
            assert gui_state.load(self.path(tmp_path)).view == "settings"
            user.find(marker="view-chat").click()
            assert window.tabs.value == "chat"
            assert "ish-active" not in window.gear.classes

        simulate(FakeSession(), test, tmp_path)

    @pytest.mark.parametrize(
        ("saved", "opens"),
        [("service", "trees"), ("health", "trees"), ("setup", "settings")],
    )
    def test_a_view_that_is_gone_opens_where_it_went(
        self, tmp_path: Path, saved: str, opens: str
    ) -> None:
        gui_state.save(self.path(tmp_path), gui_state.State(view=saved))

        async def test(user: User, window: app.Window) -> None:
            assert window.tabs.value == opens
            assert window.rail.visible

        simulate(FakeSession(), test, tmp_path)

    def test_a_config_that_names_a_view_that_is_gone_opens_trees(
        self, tmp_path: Path
    ) -> None:
        settings = replace(Settings(), gui_view="health")

        async def test(user: User, window: app.Window) -> None:
            assert window.tabs.value == "trees"

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_settings_show_a_view_that_is_gone_as_where_it_went(
        self, tmp_path: Path
    ) -> None:
        settings = replace(Settings(), gui_view="service")

        async def test(user: User, window: app.Window) -> None:
            assert window.settings_view._widgets["gui_view"].value == "trees"

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_each_button_with_no_text_has_a_name(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            assert window.gear.props["aria-label"] == "Settings"
            assert window.toggle.props["aria-label"] == "Theme"
            (more,) = user.find(marker="tree-menu").elements
            assert more.props["aria-label"] == "More for tree"
            (keep,) = user.find(marker="watch").elements
            assert keep.props["aria-label"] == "Watch tree"

        simulate(FakeSession(), test, tmp_path)

    def test_a_long_path_keeps_the_name_of_the_tree(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.path = Path("/srv/" + "a-very-long-folder/" * 4 + "core-of-the-tree")

        async def test(user: User, window: app.Window) -> None:
            shown = window.place.text
            assert shown.startswith("…") and shown.endswith("/core-of-the-tree")
            assert len(shown) <= app.PLACE_CELLS

        simulate(session, test, tmp_path)

    def test_settings_offer_no_view_that_is_gone(self) -> None:
        from ish.settings import choices_of

        assert choices_of("gui_view") == ("last", *app.NAMES, "settings")


class TestSetupFlow:
    """Setup was a view of the rail, and now shows on its own."""

    def test_settings_reaches_setup_and_done_goes_back(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            user.find(marker="settings").click()
            user.find(marker="run-setup").click()
            assert window.tabs.value == "setup"
            assert not window.rail.visible
            user.find(marker="setup-done").click()
            assert window.tabs.value == "settings"
            assert window.rail.visible

        simulate(FakeSession(), test, tmp_path)

    def test_done_at_the_first_start_opens_the_view_and_is_kept(
        self, tmp_path: Path
    ) -> None:
        state = tmp_path / "state" / "gui.json"

        async def test(user: User, window: app.Window) -> None:
            assert not state.exists()
            # No tree is set up yet, so the status line hides.
            assert not window.footer.value
            user.find(marker="setup-done").click()
            assert window.tabs.value == "search"
            assert window.rail.visible
            assert window.footer.value
            assert gui_state.load(state).view == "search"

        simulate(FakeSession(), test, tmp_path, first_run=True)

    def test_the_first_setup_offers_no_launcher_over_it(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                window.offer_launcher()
            assert not window._launcher_offered
            await user.should_not_see(marker="launcher-add")

        simulate(
            FakeSession(),
            test,
            tmp_path,
            first_run=True,
            launcher_at=lambda _tree: tmp_path / "none.desktop",
        )

    def test_change_of_the_embedder_opens_setup(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            user.find(marker="embedder-change").click()
            assert window.tabs.value == "setup"
            user.find(marker="setup-done").click()
            assert window.tabs.value == "trees"

        simulate(FakeSession(), test, tmp_path)


class TestFreshPill:
    """The status line shows how fresh the open tree is, and opens Trees."""

    def test_a_tree_checked_just_now_is_up_to_date_and_the_pill_opens_trees(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.checked = {Path("/tree"): time.time() - 100}

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see("Up to date", marker="fresh-label")
            user.find(marker="fresh-pill").click()
            assert window.tabs.value == "trees"
            await user.should_see("2 chunks · 2 min ago")

        simulate(session, test, tmp_path)

    def test_a_tree_with_no_index_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see("No index", marker="fresh-label")
            await user.should_see(marker="build-index")

        simulate(FakeSession(stored=False), test, tmp_path)

    def test_an_index_run_shows_its_step(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            loop = asyncio.get_running_loop()
            report = window.trees_view._progress(loop, Path("/tree"))
            report(Progress(EMBED, done=1, total=2))
            await asyncio.sleep(0.05)
            # The pill shows the step at the next tick.
            await window.trees_view.tick()
            await user.should_see("Embedding 1 of 2", marker="fresh-label")
            await user.should_see("Embedded 1 of 2 chunks...", marker="status")

        simulate(FakeSession(), test, tmp_path)


class TestHealthCards:
    """The Health view became the Embedder and Health cards of Trees."""

    def test_an_embedder_that_answers_and_the_count_of_what_to_fix(
        self, tmp_path: Path
    ) -> None:
        def checks(path: Path, session: Any) -> list[doctor.Check]:
            return [
                doctor.Check("Embedder", doctor.OK, "nomic answers in 9 ms."),
                doctor.Check("Neovim", doctor.WARN, "The client is old.", "x", ()),
                doctor.Check("Index", doctor.FAIL, "no index", "Run it.", ("index",)),
            ]

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("2 things to fix", marker="health-title", retries=50)
            await user.should_see("ollama answers", marker="embedder-title")
            await user.should_see("nomic answers in 9 ms.", marker="embedder-detail")
            # The worst finding comes first, with its fix.
            await user.should_see("no index", marker="health-detail")
            await user.should_see("ish index", marker="health-fix")
            health = window.trees_view.health
            assert not health.dialog.value
            user.find(marker="all-checks").click()
            assert health.dialog.value

        simulate(FakeSession(), test, tmp_path, checks=checks)

    def test_an_embedder_that_does_not_answer_and_nothing_to_fix(
        self, tmp_path: Path
    ) -> None:
        def checks(path: Path, session: Any) -> list[doctor.Check]:
            return [doctor.Check("Embedder", doctor.INFO, "refused")]

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("Nothing to fix", marker="health-title", retries=50)
            await user.should_see("ollama does not answer", marker="embedder-title")
            await user.should_see("Every check passes.", marker="health-detail")
            await user.should_not_see(marker="health-fix")
            # An empty row takes a gap, and moves All checks from the edge.
            assert not window.trees_view.health.first_fix.visible

        simulate(FakeSession(), test, tmp_path, checks=checks)

    def test_one_thing_to_fix_with_no_command_offers_the_list(
        self, tmp_path: Path
    ) -> None:
        def checks(path: Path, session: Any) -> list[doctor.Check]:
            return [doctor.Check("Remote", doctor.FAIL, "refused", "Sign in.")]

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("trees")
            await user.should_see("1 thing to fix", marker="health-title", retries=50)
            await user.should_not_see(marker="health-fix")
            await user.should_see("Not checked yet.", marker="embedder-detail")

        simulate(FakeSession(), test, tmp_path, checks=checks)


class TestTreeRows:
    """Trees lists each tree of this machine, how fresh it is, and its Watch."""

    @pytest.fixture()
    def trees(self, tmp_path: Path) -> dict[str, Path]:
        found = {}
        for name in ("kept", "embedding", "empty", "broken"):
            found[name] = tmp_path / name
            found[name].mkdir()
        return found

    def opener(self, trees: dict[str, Path], made: list[FakeSession]):
        def open_session(tree: Path) -> FakeSession:
            if tree == trees["broken"]:
                raise RuntimeError("locked")
            session = FakeSession(stored=tree != trees["empty"])
            session.path = tree
            if any(before.indexed for before in made if before.path == tree):
                session.checked = {tree: time.time()}
            made.append(session)
            return session

        return open_session

    def saved(self, tmp_path: Path, trees: dict[str, Path]) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(t) for t in trees.values()]),
        )

    def test_each_tree_shows_how_fresh_it_is(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        self.saved(tmp_path, trees)
        daemon_says(at_step(trees["embedding"], Progress(EMBED, 312, 488)))
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await user.should_see("Embedding 312 of 488", retries=50)
            await user.should_see("No index")
            await user.should_see("Cannot read")
            await user.should_see("locked")
            # The open tree, whose refresh the window finished, is up to date.
            await user.should_see("Up to date")
            await user.should_see("2 chunks")
            await user.should_see("5 trees", marker="tree-count")
            (bar,) = user.find(marker="progress").elements
            assert bar.props["value"] == pytest.approx(312 / 488)
            # Each session a read opened is closed again.
            assert made and all(s.closed for s in made)

        simulate(
            FakeSession(),
            test,
            tmp_path,
            open_session=self.opener(trees, made),
        )

    def test_build_the_index_of_another_tree(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(trees["empty"])]),
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await until(lambda: bool(made), "the tree was never read")
            user.find(marker="build-index").click()
            await until(
                lambda: any(s.indexed for s in made), "the index was never built"
            )
            await user.should_see("Ready", marker="status", retries=50)
            assert all(s.closed for s in made)

        simulate(
            FakeSession(),
            test,
            tmp_path,
            open_session=self.opener(trees, made),
        )

    def test_a_tree_that_a_build_just_finished_is_up_to_date(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(trees["kept"])]),
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await until(lambda: bool(made), "the tree was never read")
            view = window.trees_view
            before = view._shown(trees["kept"])
            assert before.label == "Indexed"
            with user:
                await view.build_index(trees["kept"])
            after = view._shown(trees["kept"])
            assert after.label == "Up to date"
            assert after.detail == "2 chunks · 0 s ago"

        first = FakeSession()
        first.owns[trees["kept"]] = 2
        simulate(
            first,
            test,
            tmp_path,
            open_session=self.opener(trees, made),
        )

    def test_a_refresh_of_the_open_tree_ends_up_to_date_and_a_failure_ends_it(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            path = window.session.path
            await view.refresh()
            assert view._shown(path).label == "Up to date"
            session._fail_index = "disk full"
            problem = Problem(ProblemKind.DISK, {"said": "disk full"})
            daemon_says(TreeState(path, problem=problem))
            await view.refresh()
            await view.tick()
            assert view._shown(path).label == "Index failed"

        simulate(session, test, tmp_path)

    def test_a_row_whose_index_ish_must_not_write_says_so(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        def newer(tree: Path) -> FakeSession:
            session = FakeSession()
            session.path, session.left = tree, "A newer ish divided the files."
            problem = Problem(ProblemKind.LEFT, {"said": session.left})
            daemon_says(TreeState(tree, problem=problem))
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            with user:
                await view.build_index(trees["kept"])
            assert window.status.text == "A newer ish divided the files."
            assert view._shown(trees["kept"]).label == "Left as it is"
            await view.tick()
            assert view._shown(trees["kept"]).label == "Left as it is"

        simulate(FakeSession(), test, tmp_path, open_session=newer)

    def test_a_build_that_fails_says_why(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        def broken(tree: Path) -> FakeSession:
            session = FakeSession(fail_index="disk full")
            session.path = tree
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.build_index(trees["empty"])
            await user.should_see(
                "Error building the index of empty: disk full", marker="status"
            )

        simulate(FakeSession(), test, tmp_path, open_session=broken)

    def test_the_switch_watches_a_tree(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(trees["kept"])]),
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await until(lambda: bool(made), "the tree was never read")
            await asyncio.sleep(0.05)
            # The open tree comes first, and the other tree after it.
            switches = sorted(user.find(marker="watch").elements, key=lambda e: e.id)
            assert [s.value for s in switches] == [False, False]
            with user:
                await window.trees_view.watch(trees["kept"], True)
            assert control.watched() == [trees["kept"]]
            switches = sorted(user.find(marker="watch").elements, key=lambda e: e.id)
            assert [s.value for s in switches] == [False, True]
            assert window.settings_view._texts["watch_trees"] == str(trees["kept"])
            with user:
                await window.trees_view.watch(trees["kept"], False)
            assert control.watched() == []

        simulate(
            FakeSession(),
            test,
            tmp_path,
            open_session=self.opener(trees, made),
        )

    def test_the_menu_opens_a_tree(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(trees["kept"])]),
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: bool(user.find(marker="tree-open").elements), "no menu item"
            )
            user.find(marker="tree-open").click()
            await until(
                lambda: window.session.path == trees["kept"], "the tree never opened"
            )

        simulate(
            FakeSession(),
            test,
            tmp_path,
            open_session=self.opener(trees, made),
        )

    def test_the_menu_of_a_row_stays_while_the_age_changes(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        """A row drawn again at each tick closed its menu within two seconds."""
        tree = trees["kept"]
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(tree)])
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: not window.session.refreshing, "Never ended.", THREAD_SECONDS
            )
            view = window.trees_view
            both = (window.session.path, tree)
            await view.show_trees()
            await view.show_tree_status()

            async def tick(age: float, **state: Any) -> None:
                checked = time.time() - age
                daemon_says(*(TreeState(t, checked=checked, **state) for t in both))
                await view.tick()

            def menus() -> list[int]:
                found = user.find(marker="tree-refresh").elements
                return sorted(each.id for each in found)

            await tick(3000)
            opened = menus()
            assert len(opened) == 2
            for minutes in (40, 30):
                await tick(minutes * 60)
                # The text of each row changes in the same row.
                await user.should_see(f"{minutes} min ago", retries=1)
                for each in both:
                    assert view._details[each].text == home.tilde(
                        view._shown(each).detail
                    )
            assert menus() == opened
            # A person can watch the tree in a terminal in the same two seconds.
            view.daemon.watched = [tree]
            await tick(1200)
            assert len(set(menus()) - set(opened)) == 1
            switches = user.find(marker="watch").elements
            assert sorted(switch.value for switch in switches) == [False, True]
            opened = menus()
            # Another label is another row.
            await tick(5)
            assert set(menus()).isdisjoint(opened)
            assert {view._shown(each).label for each in both} == {"Up to date"}

        first = FakeSession()
        first.checked = {first.path: None}
        first.owns[tree] = 2

        def open_session(path: Path) -> FakeSession:
            session = self.opener(trees, made)(path)
            session.checked = {path: None}
            return session

        simulate(first, test, tmp_path, open_session=open_session)

    def test_a_first_build_that_failed_can_start_again(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        tree = trees["empty"]
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(tree)])
        )
        problem = Problem(ProblemKind.DISK, {"said": "disk full"})
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await view.show_trees()
            # The button says all of a tree with no index.
            await user.should_see(marker="build-index")
            assert tree not in view._details
            daemon_says(TreeState(tree, problem=problem))
            await view.tick()
            await user.should_see(marker="fresh-detail", content="disk full")
            await user.should_see(marker="build-index")

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(trees, made))

    def test_an_index_in_memory_shows_no_time(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        """The daemon writes no such index, so a tick changes nothing."""
        tree = trees["kept"]
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(tree)])
        )
        daemon_says(TreeState(tree, Phase.WAITING))
        made: list[FakeSession] = []

        def open_session(path: Path) -> FakeSession:
            session = FakeSession()
            session.path, session.checked = path, {}
            made.append(session)
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await view.show_trees()
            opened = len(made)
            for checked in (None, time.time()):
                daemon_says(TreeState(tree, checked=checked))
                await view.tick()
                shown = view._shown(tree)
                assert (shown.label, shown.detail) == ("Up to date", "2 chunks")
            assert len(made) == opened

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_a_refresh_that_starts_and_ends_while_trees_shows(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        """A tree up to date showed no refresh of its server until Trees opened."""
        tree, old = trees["kept"], time.time() - 7200
        before = daemon_says(TreeState(tree, checked=old))
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(tree)])
        )
        made: list[FakeSession] = []

        def open_session(path: Path) -> FakeSession:
            session = FakeSession()
            session.path = path
            session.checked = {path: before.state.trees[0].checked}
            made.append(session)
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await view.show_trees()
            assert view._shown(tree).label == "Indexed"
            opened = len(made)
            # The tick asks the daemon, and opens no session.
            await view.tick()
            assert len(made) == opened
            daemon_says(TreeState(tree, Phase.REFRESHING, "refresh", checked=old))
            await view.tick()
            await user.should_see("Refreshing", marker="fresh")
            daemon_says(at_step(tree, Progress(EMBED, 3, 9), checked=old))
            await view.tick()
            await user.should_see("Embedding 3 of 9", marker="fresh")
            assert len(made) == opened
            # A round that changed no chunk moves the time of the check alone.
            daemon_says(TreeState(tree, checked=time.time()))
            await view.tick()
            assert len(made) == opened
            assert view._shown(tree).detail == "2 chunks · 0 s ago"
            # One that changed the index changes what it holds: read it.
            daemon_says(TreeState(tree, checked=time.time(), chunks_changed=4))
            await view.tick()
            assert len(made) == opened + 1
            await user.should_see("Up to date", marker="fresh")
            await user.should_not_see("Embedding 3 of 9")
            await view.tick()
            assert len(made) == opened + 1

        first = FakeSession()
        first.owns[tree] = 2
        simulate(first, test, tmp_path, open_session=open_session)

    def test_a_folder_that_is_gone_can_be_forgotten(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        gone = tmp_path / "gone"
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(gone)])
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            window.tabs.set_value("trees")
            await view.show_trees()
            await user.should_see("Folder is gone", marker="fresh")
            # The gone tree offers no build and no refresh, only to forget it.
            await user.should_not_see(marker="build-index")
            assert len(user.find(marker="tree-refresh").elements) == 1
            # The open tree has its switch, and the gone folder none.
            assert len(user.find(marker="watch").elements) == 1
            assert made == []
            # Each row offers to remove its tree, the open one too.
            assert len(user.find(marker="tree-forget").elements) == 2
            with user:
                await view.remove_tree(gone)
            assert (
                str(gone) not in gui_state.load(tmp_path / "state" / "gui.json").trees
            )
            await user.should_not_see("Folder is gone")

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(trees, made))

    def test_a_folder_that_is_gone_shows_at_the_tick(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(trees["empty"])]),
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await view.show_trees()
            await user.should_see("No index", marker="fresh")
            trees["empty"].rmdir()
            await view.tick()
            await user.should_see("Folder is gone", marker="fresh")
            trees["empty"].mkdir()
            await view.tick()
            await user.should_not_see("Folder is gone")
            await user.should_see("No index", marker="fresh")
            # A folder gone at the read is read again when it comes back.
            trees["empty"].rmdir()
            await view.show_trees()
            await user.should_see("Folder is gone", marker="fresh")
            trees["empty"].mkdir()
            opened = len(made)
            await view.tick()
            assert len(made) == opened + 1
            await user.should_see("No index", marker="fresh")

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(trees, made))

    def test_a_folder_that_does_not_open_is_not_gone(self, tmp_path: Path) -> None:
        inner = tmp_path / "closed" / "inner"
        inner.mkdir(parents=True)
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(inner)])
        )

        def open_session(path: Path) -> FakeSession:
            raise ConfigError("Cannot read the config")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            for look in (view.show_trees, view.tick):
                await look()
                assert not view._reads[inner].gone
                assert view._reads[inner].unread == "Cannot read the config"

        inner.parent.chmod(0o000)
        try:
            simulate(FakeSession(), test, tmp_path, open_session=open_session)
        finally:
            inner.parent.chmod(0o700)

    def test_a_tree_that_cannot_be_read_waits_for_trees_to_show_again(
        self, tmp_path: Path, trees: dict[str, Path]
    ) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(trees["broken"])]),
        )
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await view.show_trees()
            await user.should_see("Cannot read", marker="fresh")
            await view.tick()
            await user.should_see("Cannot read", marker="fresh")

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(trees, made))


class TestTheStatusLineFollowsTheDaemon:
    """The pill of the status line moved only when Trees opened again."""

    def test_the_pill_follows_a_refresh_while_search_shows(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.checked = {Path("/tree"): time.time() - 60}
        statuses: list[int] = []
        counted = session.status

        def status() -> dict[str, object]:
            statuses.append(1)
            return counted()

        session.status = status

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert window.tabs.value == "search"
            await until(lambda: len(statuses) == 2, "the status was never read")
            await user.should_see("Up to date", marker="fresh-label")
            read = len(statuses)
            daemon_says(at_step(Path("/tree"), Progress(EMBED, 1, 2)))
            await window.trees_view.tick()
            await user.should_see("Embedding 1 of 2", marker="fresh-label")
            assert len(statuses) == read
            # The refresh ends, so the window reads the count again.
            ended = TreeState(Path("/tree"), checked=time.time(), chunks_changed=1)
            daemon_says(ended)
            await window.trees_view.tick()
            await until(lambda: len(statuses) > read, "the count was never read")
            await user.should_see("Up to date", marker="fresh-label")

        simulate(session, test, tmp_path)

    def test_the_pill_of_a_folder_in_an_index_follows_its_server(
        self, tmp_path: Path
    ) -> None:
        """Probe SUB: the open folder inside an indexed tree said Up to date."""
        session = FakeSession()
        session.path = Path("/tree/sub")
        holder = Path("/tree")
        session.checked = {holder: time.time() - 60}
        statuses: list[int] = []
        counted = session.status

        def status() -> dict[str, object]:
            statuses.append(1)
            return counted()

        session.status = status

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: len(statuses) == 2, "the status was never read")
            await user.should_see("Up to date", marker="fresh-label")
            read = len(statuses)
            daemon_says(at_step(holder, Progress(EMBED, 1, 2)))
            await window.trees_view.tick()
            await user.should_see("Refreshing tree", marker="fresh-label")
            assert len(statuses) == read
            daemon_says(TreeState(holder, checked=time.time(), chunks_changed=1))
            await window.trees_view.tick()
            await until(lambda: len(statuses) > read, "the count was never read")
            await user.should_see("Up to date", marker="fresh-label")

        simulate(session, test, tmp_path)

    def test_the_pill_of_a_server_side_stays_while_ticks_run(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(not window.remote_on)
            await user.should_see("On the server", marker="fresh-label", retries=20)
            await window.trees_view.tick()
            await user.should_see("On the server", marker="fresh-label")

        simulate(with_server(), test, tmp_path, connect=FakeRemote)


class TestTheWindowRefreshesBehindItsViews:
    """The window refreshes the open tree on a thread, and no question waits.

    The first question of Chat refreshed a stale tree on its way, which
    took minutes after an upgrade that read every file again.
    """

    def test_a_question_during_the_refresh_reads_what_is_stored(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from ish import bootstrap
        from tests.integration.cli.test_cli_ask import FakeEmbedder, FakeModel

        tree = tmp_path / "tree"
        (tree / "docs").mkdir(parents=True)
        (tree / "docs" / "boot.md").write_text(
            "# Watchdog\n\nThe watchdog resets the board.\n"
        )
        held = threading.Event()
        held.set()

        class Held(FakeEmbedder):
            def embed_documents(self, texts):
                held.wait(timeout=30)
                return super().embed_documents(texts)

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Held())
        monkeypatch.setattr(
            bootstrap, "build_language_model", lambda settings, **_: FakeModel()
        )
        settings = Settings(cache_dir=str(tmp_path / "idx"), git=False)
        with Ish(tree, settings=settings) as first:
            first.index()
        # A new file makes the index stale, and its refresh embeds.
        (tree / "docs" / "timer.md").write_text("# Timer\n\nThe timer counts.\n")
        held.clear()
        session = Ish(tree, settings=settings)
        refreshes: list[Path] = []
        real = Ish.refresh

        def counted(self: Ish, *args: Any, **named: Any) -> int:
            refreshes.append(self.path)
            return real(self, *args, **named)

        monkeypatch.setattr(Ish, "refresh", counted)

        # The refresh is held at this step, so the text stays the same. A reply
        # gives another text until the daemon says its step, so wait for this one.
        said = (
            f"The ish daemon refreshes the index of {tree.resolve()}: embedding 1 "
            "chunks (0 reused). This result comes from the index as it is now."
        )

        def daemon_said_it() -> bool:
            fresh = session.freshness()
            return fresh is not None and fresh.text == said

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                daemon_said_it, "The daemon never said its step.", THREAD_SECONDS
            )
            assert session.refreshing
            window.chat_view.question.set_value("what does the watchdog do")
            await window.chat_view.ask()
            reply = replies(user)[0]
            assert "The watchdog resets the board" in reply
            note = chat.reply_html(f"> {said}").strip()
            assert reply.rstrip().endswith(note)
            # The question did not wait: the refresh is still held.
            assert session.refreshing
            held.set()
            await until(
                lambda: not session.refreshing,
                "The refresh never ended.",
                THREAD_SECONDS,
            )

        try:
            simulate(session, test, tmp_path)  # type: ignore[arg-type]
        finally:
            held.set()
            session.close()
        assert refreshes == [tree.resolve()]

    def test_the_status_line_shows_each_step(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.refresh_steps = [Progress(EMBED, done=1, total=2)]
        session.refresh_hold = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: window.status.text == "Embedded 1 of 2 chunks...",
                f"No step showed: {window.status.text}",
                THREAD_SECONDS,
            )
            session.refresh_hold.set()
            # The end of the refresh shows the results again, and their count.
            await until(
                lambda: "Embedded" not in window.status.text,
                "Step stayed.",
                THREAD_SECONDS,
            )
            assert session.refreshed == 1

        try:
            simulate(session, test, tmp_path)
        finally:
            session.refresh_hold.set()

    @pytest.mark.parametrize("asked", [False, True], ids=["opened", "refresh"])
    def test_an_index_that_ish_must_not_write_is_no_failure(
        self, tmp_path: Path, asked: bool
    ) -> None:
        """The window said that the refresh failed, and the index answers."""
        session = FakeSession()
        session.left = "A newer ish divided the files of /tree."

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: session.left in window.status.text,
                f"No reason showed: {window.status.text}",
                THREAD_SECONDS,
            )
            if asked:
                with user:
                    await window.trees_view.refresh()
                assert window.status.text == session.left
                await window.trees_view.tick()
            await user.should_see(marker="fresh-label", content="Left as it is")
            assert "2 chunks" in window.status.text or asked

            # A refresh that this ish may do again ends that state.
            session.left = None
            with user:
                await window.trees_view.refresh()
            await user.should_see(marker="fresh-label", content="Up to date")

        simulate(session, test, tmp_path)

    def test_refresh_during_the_refresh_starts_no_second(self, tmp_path: Path) -> None:
        from ish.interfaces.gui.trees import REFRESHING_NOW

        session = FakeSession()
        session.refresh_hold = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: session.refreshing, "No refresh started.", THREAD_SECONDS
            )
            await window.trees_view.refresh()
            assert window.status.text == REFRESHING_NOW
            assert session.indexed == 0
            session.refresh_hold.set()
            await until(
                lambda: not session.refreshing,
                "The refresh never ended.",
                THREAD_SECONDS,
            )

        try:
            simulate(session, test, tmp_path)
        finally:
            session.refresh_hold.set()

    def test_a_failed_refresh_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.fail_refresh = "disk full"

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: (
                    window.status.text == "The refresh of the index failed: disk full"
                ),
                f"No failure showed: {window.status.text}",
                THREAD_SECONDS,
            )

        simulate(session, test, tmp_path)

    @pytest.mark.parametrize("left", [None, "A newer ish divided the files."])
    def test_a_model_that_fails_to_load_says_so_apart(
        self, tmp_path: Path, left: str | None
    ) -> None:
        session = FakeSession()
        session.left = left
        session.refresh_steps = [Progress(EMBED, done=1, total=2)]

        def no_model() -> None:
            raise RuntimeError("no daemon")

        session.warm = no_model  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: window.status.text == "Could not load the model: no daemon",
                f"No failure of the model showed: {window.status.text}",
                THREAD_SECONDS,
            )
            label = "Up to date" if left is None else "Left as it is"
            await user.should_see(marker="fresh-label", content=label)

        simulate(session, test, tmp_path)

    def test_a_tree_with_no_index_builds_nothing(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: session.refreshed, "No refresh ran.", THREAD_SECONDS)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            assert session.indexed == 0
            assert window.status.text == no_index(Path("/tree"))

        simulate(session, test, tmp_path)

    def test_the_mark_comes_before_the_first_read(self, tmp_path: Path) -> None:
        """A Refresh or a question while the window read the index refreshed twice."""
        from ish.interfaces.gui.trees import REFRESHING_NOW

        session = FakeSession()
        session.answer = answered([chunk("alpha")])
        session.listing_hold = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await until(lambda: session.refreshing, "No mark.", THREAD_SECONDS)
            assert not window.listed
            await window.trees_view.refresh()
            assert window.status.text == REFRESHING_NOW
            window.chat_view.question.set_value("what resets?")
            await window.chat_view.ask()
            assert session.asked == ["what resets?"]
            assert session.refreshed == 0
            session.listing_hold.set()
            await ready(window)
            await until(lambda: session.refreshed, "No refresh ran.", THREAD_SECONDS)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            assert (session.refreshed, session.indexed) == (1, 0)

        try:
            simulate(session, test, tmp_path)
        finally:
            session.listing_hold.set()

    def test_a_second_stop_waits_for_nothing(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.trees_view.stop_refresh()
            # The refresh ended, and the window holds no refresh to stop.
            await window.trees_view.stop_refresh()
            assert not session.refreshing

        simulate(session, test, tmp_path)

    def test_a_switch_stops_the_refresh_of_the_tree_left(self, tmp_path: Path) -> None:
        """The refresh of the tree left failed on its closed store.

        The refresh of the next tree waited behind it, with its mark set.
        """
        tree = tmp_path / "fw"
        tree.mkdir()
        first = FakeSession()
        first.refresh_hold = threading.Event()
        # The step after the hold is where the refresh sees the stop.
        first.steps_after_hold = [Progress(EMBED, done=2, total=2)]
        made: list[FakeSession] = []

        def open_session(path: Path) -> FakeSession:
            session = FakeSession([chunk("other")])
            session.path = path
            made.append(session)
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: first.refreshing, "No refresh started.", THREAD_SECONDS)
            user.find(marker="tree-path").type(str(tree)).trigger("keydown.enter")
            await until(lambda: made, "No session opened.", THREAD_SECONDS)
            first.refresh_hold.set()
            await until(
                lambda: window.session.path == tree, "No tree opened.", THREAD_SECONDS
            )
            assert first.closed
            assert not first.refreshing
            await until(
                lambda: made[0].refreshed == 1, "No new refresh.", THREAD_SECONDS
            )
            assert "failed" not in window.status.text

        try:
            simulate(first, test, tmp_path, open_session=open_session)
        finally:
            first.refresh_hold.set()

    @staticmethod
    def _switching(tmp_path: Path, *names: str):
        """Return the trees *names*, the first session held, and what opens each."""
        trees = []
        for name in names:
            tree = tmp_path / name
            tree.mkdir()
            trees.append(tree.resolve())
        first = FakeSession()
        first.refresh_hold = threading.Event()
        first.steps_after_hold = [Progress(EMBED, done=2, total=2)]
        made: list[FakeSession] = []

        def open_session(path: Path) -> FakeSession:
            session = FakeSession([chunk("other")])
            session.path = path
            session.steps_after_hold = [Progress(EMBED, done=1, total=1)]
            made.append(session)
            return session

        return trees, first, made, open_session

    def test_a_second_switch_waits_and_the_last_tree_wins(self, tmp_path: Path) -> None:
        """A second switch during the wait closed a session under its refresh.

        The window then showed the tree asked for first, and kept a
        session open that it no longer showed.
        """
        (b, c), first, made, open_session = self._switching(tmp_path, "b", "c")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: first.refreshing, "No refresh started.", THREAD_SECONDS)

            async def switch(tree: Path) -> None:
                with user:
                    await window.open_tree(tree)

            to_b = asyncio.create_task(switch(b))
            await until(
                lambda: window.status.text == "Stopping the refresh of tree...",
                f"No word of the wait: {window.status.text}",
                THREAD_SECONDS,
            )
            to_c = asyncio.create_task(switch(c))
            await asyncio.sleep(0)
            first.refresh_hold.set()
            await asyncio.gather(to_b, to_c)
            assert window.session.path == c
            assert window.session is made[-1]
            await until(
                lambda: not window.session.refreshing, "Never ended.", THREAD_SECONDS
            )
            left = [first, *made[:-1]]
            assert all(session.closed for session in left)
            assert not any(s.wrote_closed for s in [first, *made])

        try:
            simulate(first, test, tmp_path, open_session=open_session)
        finally:
            first.refresh_hold.set()

    def test_a_switch_that_a_later_one_replaced_opens_nothing(
        self, tmp_path: Path
    ) -> None:
        (b, c), first, made, open_session = self._switching(tmp_path, "b", "c")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: first.refreshing, "No refresh started.", THREAD_SECONDS)

            async def switch(tree: Path) -> None:
                with user:
                    await window.open_tree(tree)

            tasks = [asyncio.create_task(switch(b))]
            await until(lambda: made, "No session of b opened.", THREAD_SECONDS)
            tasks += [asyncio.create_task(switch(c)), asyncio.create_task(switch(b))]
            await asyncio.sleep(0)
            first.refresh_hold.set()
            await asyncio.gather(*tasks)
            # The switch to c waited, and a later one asked for b again.
            assert [session.path for session in made] == [b]
            assert window.session is made[0]
            assert first.closed

        try:
            simulate(first, test, tmp_path, open_session=open_session)
        finally:
            first.refresh_hold.set()


class TestRemoveATree:
    """Trees removes a tree from its list, and deletes the index of one tree alone."""

    HOME = Path("/tree")

    def state_of(self, tmp_path: Path) -> gui_state.State:
        return gui_state.load(tmp_path / "state" / "gui.json")

    def below(self) -> FakeSession:
        """A folder with no index of its own and an indexed tree below it."""
        return FakeSession(stored=True, own=False)

    def test_a_folder_with_no_index_of_its_own_is_not_remembered(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            # The row shows while the tree is open, and the state omits it.
            await user.should_see("open", marker="tree-row")
            assert window.trees == []
            window.toggle_sidebar()
            assert self.state_of(tmp_path).trees == []
            await user.should_see("chunks of other trees", marker="fresh")
            # The open tree has no index of its own to delete.
            await user.should_not_see(marker="tree-delete")

        simulate(self.below(), test, tmp_path)

    def test_an_entry_of_an_earlier_version_is_removed_for_good(
        self, tmp_path: Path
    ) -> None:
        """An earlier window wrote the folder, and a restart wrote it again."""
        session = self.below()
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(self.HOME)])
        )

        async def first(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            assert window.trees == [str(self.HOME)]
            user.find(marker="tree-forget").click()
            await until(lambda: window.trees == [], "the tree stayed in the list")
            await user.should_see("stays open until you open another tree", retries=50)
            assert self.state_of(tmp_path).trees == []
            # The row stays, marked open, and no tree opened behind the person.
            await user.should_see("open", marker="tree-row")
            assert window.session is session

        simulate(session, first, tmp_path)
        assert session.forgotten == 0

        async def restart(user: User, window: app.Window) -> None:
            await ready(window)
            window.toggle_sidebar()
            assert window.trees == []
            assert self.state_of(tmp_path).trees == []

        simulate(self.below(), restart, tmp_path)

    def test_the_notice_of_a_remove_stands_outside_the_row(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A tick draws the row again, and its menu goes before the click acts."""
        from nicegui import ui

        session = self.below()
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(self.HOME)])
        )
        seen: list[object] = []
        real = ui.notify

        def spy(*arguments, **options):
            seen.append(ui.context.slot.parent)
            return real(*arguments, **options)

        monkeypatch.setattr(ui, "notify", spy)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            view = window.trees_view
            await view.show_trees()
            item = user.find(marker="tree-forget").elements.pop()
            with item:
                await view.remove_tree(self.HOME)
            assert window.trees == []
            assert seen == [view._dialogs]

        simulate(session, test, tmp_path)

    def test_the_index_below_stays_when_the_parent_is_removed(
        self, tmp_path: Path
    ) -> None:
        session = self.below()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.remove_tree(self.HOME)
            # Nothing may delete an index, whatever a person removes.
            assert session.forgotten == 0
            assert session.stored()

        simulate(session, test, tmp_path)

    def test_a_tree_with_an_index_of_its_own_is_remembered(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert window.trees == [str(self.HOME)]

        simulate(FakeSession(), test, tmp_path)

    def test_building_an_index_remembers_the_tree(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            assert window.trees == []
            user.find(marker="build-index").click()
            await until(lambda: window.trees == [str(self.HOME)], "never remembered")
            assert self.state_of(tmp_path).trees == [str(self.HOME)]
            # A second build of a remembered tree changes nothing.
            with user:
                await window.trees_view.refresh()
            assert window.trees == [str(self.HOME)]

        simulate(session, test, tmp_path)

    def test_a_tree_built_in_the_list_is_remembered(self, tmp_path: Path) -> None:
        other = tmp_path / "other"
        other.mkdir()
        made: list[FakeSession] = []

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession(stored=False)
            session.path = tree
            made.append(session)
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.build_index(other)
            assert str(other) in window.trees
            assert sum(s.indexed for s in made) == 1

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_a_tree_with_no_chunk_is_not_remembered_by_a_build(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession([], stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.refresh()
            assert window.trees == []

        simulate(session, test, tmp_path)

    def test_no_launcher_is_offered_for_a_folder_with_no_index_of_its_own(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.offer_launcher()
            await user.should_not_see(marker="launcher-add")
            assert not window._launcher_offered

        simulate(self.below(), test, tmp_path, launcher_at=lambda _t: tmp_path / "none")

    def test_the_index_of_the_open_tree_goes_after_the_person_confirms(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            user.find(marker="tree-delete").click()
            await user.should_see("Delete the index of tree?")
            await user.should_see("2 chunks")
            user.find(marker="index-cancel").click()
            assert session.forgotten == 0
            user.find(marker="tree-delete").click()
            user.find(marker="index-confirm").click()
            await until(lambda: session.forgotten == 1, "the index never went")
            await user.should_see("No index", marker="fresh")
            # The tree stays open, and nothing builds the index again.
            assert window.session is session
            assert session.indexed == 0
            assert not window.trees_view._reads[Path("/tree")].own

        simulate(session, test, tmp_path)

    def test_the_refresh_of_the_open_tree_stops_before_the_index_goes(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        order: list[str] = []
        real_forget = session.forget_own
        session.forget_own = lambda: order.append("forget") or real_forget()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            real = view.stop_refresh

            async def stop(*tree: Path) -> None:
                order.append("stop")
                await real(*tree)

            view.stop_refresh = stop
            with user:
                await view.delete_index(Path("/tree"))
            assert order == ["stop", "forget"]

        simulate(session, test, tmp_path)

    @pytest.fixture()
    def indexed(self, tmp_path: Path, monkeypatch) -> Path:
        """A tree with an index of its own, in the directories of the test."""
        from tests.paused_refresh import StubEmbedder

        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: StubEmbedder()
        )
        tree = tmp_path / "proj"
        tree.mkdir()
        (tree / "a.py").write_text("def alpha():\n    return 1\n")
        with Ish(tree) as first:
            first.index()
        return tree

    @pytest.mark.parametrize("opened", [True, False], ids=["open", "row"])
    @pytest.mark.parametrize("why", ["watched", "held"])
    def test_an_index_that_must_stay_refuses_the_delete(
        self, tmp_path: Path, indexed: Path, why: str, opened: bool
    ) -> None:
        """Delete says what ``ish --forget`` says."""
        from ish.adapters.vector_store.sqlite import writing

        file = bootstrap.catalog(Settings()).path_for(indexed)
        held: Any = contextlib.nullcontext()
        said = is_watched(indexed)
        if why == "watched":
            bootstrap.build_watch_list().add(indexed)
        else:
            held = writing(file, indexed)
            said = "Cannot delete the index of proj: "
        session: Any = Ish(indexed) if opened else FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            with user, held:
                await window.trees_view.delete_index(indexed)
            await user.should_see(said)
            assert file.exists()
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)

        try:
            simulate(session, test, tmp_path, open_session=Ish)
        finally:
            session.close()

    def test_a_failed_delete_says_why(self, tmp_path: Path) -> None:
        session = FakeSession(stored=True, own=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.delete_index(Path("/tree"))
            await user.should_see("No stored index describes /tree itself.")

        simulate(session, test, tmp_path)

    def test_the_index_of_another_tree_goes_through_a_session_of_its_own(
        self, tmp_path: Path
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()
        made: list[FakeSession] = []

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession()
            session.path = tree
            made.append(session)
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.delete_index(other)
            assert sum(s.forgotten for s in made if s.path == other) == 1
            assert all(s.closed for s in made)
            assert window.session.forgotten == 0

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_a_tree_that_watch_trees_names_stops_being_kept_when_removed(
        self, tmp_path: Path
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession()
            session.path = tree
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            with user:
                await window.trees_view.watch(other, True)
            assert control.watched() == [other]
            with user:
                await window.trees_view.remove_tree(other)
            assert control.watched() == []
            assert str(other) not in window.trees

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_the_dialog_of_another_tree_names_its_chunks(self, tmp_path: Path) -> None:
        other = tmp_path / "other"
        other.mkdir()
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(other)])
        )

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession()
            session.path = tree
            return session

        first = FakeSession()
        first.owns[other] = 2

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            view = window.trees_view
            with user:
                await view.ask_delete(other)
            await user.should_see("Delete the index of other?")
            await user.should_see("2 chunks")

        simulate(first, test, tmp_path, open_session=open_session)

    def test_the_dialog_names_the_chunks_of_the_index_that_goes(
        self, tmp_path: Path
    ) -> None:
        """A search reads the trees below too, and their chunks do not go."""
        session = FakeSession()
        session.below_chunks = 5

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.ask_delete(Path("/tree"))
            await user.should_see("2 chunks", marker="index-dialog")
            dialog = user.find(marker="index-dialog").elements.pop()
            texts = [getattr(e, "text", "") for e in dialog.descendants()]
            assert "7 chunks" not in texts

        simulate(session, test, tmp_path)

    def test_a_switch_during_the_delete_of_the_open_tree_waits_for_it(
        self, tmp_path: Path
    ) -> None:
        """The delete of the open tree used to run on the session of the next tree."""
        other = tmp_path / "other"
        other.mkdir()
        made: list[FakeSession] = []
        first = FakeSession()

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession()
            session.path = tree
            made.append(session)
            opened.set()
            return session

        opened = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            loop = asyncio.get_running_loop()
            reached, release = asyncio.Event(), asyncio.Event()
            real, calls = view.stop_refresh, []

            async def stop(*tree: Path) -> None:
                calls.append(1)
                if len(calls) == 1:
                    reached.set()
                    await release.wait()
                await real(*tree)

            view.stop_refresh = stop

            async def delete() -> None:
                with user:
                    await view.delete_index(Path("/tree"))

            async def switch() -> None:
                with user:
                    await window.open_tree(other)

            deleting = asyncio.ensure_future(delete())
            await reached.wait()
            switching = asyncio.ensure_future(switch())
            # A switch that nothing holds opens the session of the next tree.
            await loop.run_in_executor(None, opened.wait, 0.5)
            release.set()
            await asyncio.gather(deleting, switching)
            assert first.forgotten == 1
            assert [s.forgotten for s in made] == [0]
            assert window.session.path == other

        simulate(first, test, tmp_path, open_session=open_session)

    def test_a_delete_during_the_switch_to_its_tree_uses_the_session_that_opens(
        self, tmp_path: Path
    ) -> None:
        """The tree was not open when the delete began, and is open when it ends."""
        other = tmp_path / "other"
        other.mkdir()
        made: list[FakeSession] = []
        started, gate = threading.Event(), threading.Event()

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession()
            session.path = tree
            made.append(session)
            if len(made) == 1:
                started.set()
                gate.wait(THREAD_SECONDS)
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            loop = asyncio.get_running_loop()
            asked = asyncio.Event()
            real = window.indexer.submit

            def submit(running_loop, function, *arguments):
                if function.__name__ == "forget":
                    asked.set()
                return real(running_loop, function, *arguments)

            window.indexer.submit = submit

            async def switch() -> None:
                with user:
                    await window.open_tree(other)

            async def delete() -> None:
                with user:
                    await window.trees_view.delete_index(other)

            switching = asyncio.ensure_future(switch())
            await loop.run_in_executor(None, started.wait, THREAD_SECONDS)
            deleting = asyncio.ensure_future(delete())
            # A delete that nothing holds asks about the tree at once.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asked.wait(), 0.5)
            gate.set()
            await asyncio.gather(switching, deleting)
            assert window.session is made[0]
            assert [s.forgotten for s in made] == [1]
            assert not made[0].closed

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_a_dialog_that_cannot_read_its_index_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.count_fails = True

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.ask_delete(Path("/tree"))
            await user.should_see("Cannot count the chunks of this index")
            # The index can still go.
            user.find(marker="index-confirm").click()
            await until(lambda: session.forgotten == 1, "the index never went")

        simulate(session, test, tmp_path)

    def test_a_folder_that_is_gone_still_offers_to_delete_its_index(
        self, tmp_path: Path
    ) -> None:
        """The index file is there, so the window can reach it."""
        gone = tmp_path / "gone"
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(gone)])
        )
        session = FakeSession()
        session.owns[gone] = 4

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            await user.should_see("Folder is gone", marker="fresh")
            # The open tree has an index, and so does the folder that is gone.
            assert len(user.find(marker="tree-delete").elements) == 2
            await user.should_not_see(marker="open-button", retries=1)

        simulate(session, test, tmp_path)

    def test_the_dialog_and_the_delete_name_one_folder(self, tmp_path: Path) -> None:
        """A link that leads elsewhere at the click deletes nothing."""
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        link = tmp_path / "link"
        link.symlink_to(first)
        made: list[FakeSession] = []

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession()
            session.path = tree.resolve()
            made.append(session)
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.ask_delete(link)
            await user.should_see(str(first), marker="index-dialog")
            link.unlink()
            link.symlink_to(second)
            user.find(marker="index-confirm").click()
            await user.should_see("leads to another folder now")
            assert [s.forgotten for s in made] == []

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_a_remove_that_cannot_stop_the_server_says_why_and_keeps_the_row(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()

        def refuse():
            raise ConfigError("The config directory is read-only.")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            with user:
                await window.trees_view.watch(other, True)
            assert control.watched() == [other]
            with monkeypatch.context() as patch, user:
                patch.setattr(bootstrap, "build_watch_list", refuse)
                await window.trees_view.remove_tree(other)
            await user.should_see("The config directory is read-only.")
            await user.should_see(f"{other.name} stays in the list")
            await user.should_not_see(f"Removed {other.name} from the list.")
            assert control.watched() == [other]

        simulate(FakeSession(), test, tmp_path, open_session=lambda _t: FakeSession())

    def test_a_daemon_that_runs_takes_no_row_back(self, tmp_path: Path) -> None:
        """The notice asked for a stop of the daemon, which reads the list itself."""
        other = tmp_path / "other"
        other.mkdir()
        lock = bootstrap.build_daemon_lock()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            view = window.trees_view
            assert lock.take()
            daemon_says(TreeState(other, checked=time.time()))
            with user:
                await view.watch(other, True)
            await user.should_see(control.TAKES_IT)
            with user:
                await view.remove_tree(other)
            await user.should_see("Removed other from the list.")
            assert control.watched() == []
            await view.show_trees()
            assert other not in view._listed

        simulate(FakeSession(), test, tmp_path, open_session=lambda _t: FakeSession())
        lock.free()

    def test_each_failure_of_a_delete_shows(self, tmp_path: Path) -> None:
        import sqlite3

        session = FakeSession()

        def broken() -> dict:
            raise sqlite3.DatabaseError("file is not a database")

        session.forget_own = broken

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.delete_index(Path("/tree"))
            await user.should_see("Cannot delete the index of tree: file is not")
            # The window reads the tree again, and the refresh runs again.
            assert not window.trees_view._behind[Path("/tree")][0].stopped

        simulate(session, test, tmp_path)

    def test_a_second_click_on_delete_deletes_once(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.ask_delete(Path("/tree"))
            confirm = user.find(marker="index-confirm")
            confirm.click()
            confirm.click()
            await until(lambda: session.forgotten == 1, "the index never went")
            await asyncio.sleep(0.2)
            assert session.forgotten == 1
            await user.should_not_see("Cannot delete")

        simulate(session, test, tmp_path)

    def test_a_delete_behind_a_busy_indexer_says_so(self, tmp_path: Path) -> None:
        session = FakeSession()
        hold = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            loop = asyncio.get_running_loop()
            seen: list[str] = []

            async def watch() -> None:
                while not hold.is_set():
                    seen.append(window.status.text)
                    await asyncio.sleep(0.01)

            watching = asyncio.ensure_future(watch())
            busy = asyncio.ensure_future(
                window.indexer.submit(loop, hold.wait, THREAD_SECONDS)
            )
            threading.Timer(0.3, hold.set).start()
            with user:
                await window.trees_view.delete_index(Path("/tree"))
            await busy
            await watching
            assert "Deleting the index of tree..." in seen
            assert session.forgotten == 1

        simulate(session, test, tmp_path)

    def test_a_delete_refuses_a_session_of_another_tree(self, tmp_path: Path) -> None:
        """A session that reads another tree than the one the person confirmed."""
        other = FakeSession()
        other.path = tmp_path / "elsewhere"

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                await window.trees_view.delete_index(tmp_path)
            await user.should_see(f"The window no longer reads {tmp_path}.")
            assert other.forgotten == 0

        simulate(FakeSession(), test, tmp_path, open_session=lambda _tree: other)


class TestARefreshBesideAnotherProgram:
    """Refresh waited for the other program on the thread that opens a tree.

    A first index of a large tree runs for hours. The window opened no other
    tree and read no status for that time, and nothing ended the wait.
    """

    WAITS = "Waiting for another ish program..."

    @pytest.fixture(autouse=True)
    def quick(self, monkeypatch) -> None:
        monkeypatch.setattr(refresher, "LOOK_SECONDS", 0.01)

    @pytest.fixture()
    def other(self):
        """Hold every index of a test until it is set."""
        ends = threading.Event()
        yield ends
        ends.set()

    @pytest.fixture()
    def row(self, tmp_path: Path) -> Path:
        tree = tmp_path / "row"
        tree.mkdir()
        return tree

    @staticmethod
    def opener(made: list[FakeSession], other: threading.Event, **options: Any):
        def open_session(path: Path) -> FakeSession:
            session = FakeSession(**options)
            session.path = path
            session.other = other
            if any(before.indexed for before in made if before.path == path):
                session.checked = {path: time.time()}
            made.append(session)
            return session

        return open_session

    @staticmethod
    async def waits(window: app.Window, tree: Path) -> None:
        """Wait until the window shows that the Refresh of *tree* waits."""
        building = window.trees_view._building
        await until(
            lambda: tree in building and building[tree].label == "Waiting",
            f"No wait showed: {window.status.text}",
            THREAD_SECONDS,
        )

    def test_the_window_opens_another_tree_during_the_wait(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Over real indexes: the test holds the lock as another program does."""
        from ish import bootstrap
        from ish.adapters.vector_store.sqlite import writing
        from tests.paused_refresh import StubEmbedder

        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: StubEmbedder()
        )
        settings = Settings(cache_dir=str(tmp_path / "idx"), git=False)
        trees = [tmp_path / "one", tmp_path / "two"]
        for tree in trees:
            tree.mkdir()
            (tree / "a.py").write_text("def alpha():\n    return 1\n")
            with Ish(tree, settings=settings) as built:
                built.index()
        one, two = trees
        session = Ish(one, settings=settings)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(
                lambda: not session.refreshing, "The refresh never ended.", 20.0
            )
            with writing(bootstrap.catalog(settings).path_for(one), one):
                with user:
                    await asyncio.wait_for(window.trees_view.refresh(), THREAD_SECONDS)
                await self.waits(window, one)
                assert window.status.text == self.WAITS
                with user:
                    await asyncio.wait_for(window.open_tree(two), THREAD_SECONDS)
                assert window.session.path == two
                assert not session.refreshing
                assert one not in window.trees_view._behind

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda tree: Ish(tree, settings=settings),
            )
        finally:
            session.close()

    @pytest.mark.parametrize("opened", [True, False], ids=["open", "row"])
    def test_an_index_that_the_other_program_divided_is_no_failure(
        self, tmp_path: Path, row: Path, other: threading.Event, opened: bool
    ) -> None:
        """A newer ish holds the index while it divides the files again."""
        text = "A newer ish divided the files."
        session = FakeSession()
        session.other = other if opened else None
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            view = window.trees_view
            tree = session.path if opened else row
            with user:
                build = asyncio.create_task(view.build_index(tree))
            await self.waits(window, tree)
            (session if opened else made[-1]).left = text
            problem = Problem(ProblemKind.LEFT, {"said": text})
            daemon_says(TreeState(tree, problem=problem))
            other.set()
            await build
            await until(
                lambda: view._shown(tree).label == "Left as it is",
                f"The row says {view._shown(tree).label}: {window.status.text}",
                THREAD_SECONDS,
            )
            assert text in window.status.text
            assert "failed" not in window.status.text
            assert "Error" not in window.status.text

        open_session = self.opener(made, other)
        simulate(session, test, tmp_path, open_session=open_session)

    @pytest.fixture()
    def pair(self, tmp_path: Path, monkeypatch) -> tuple[Settings, list[Path]]:
        """Two indexed trees, and the settings that name the directory of both."""
        from ish import bootstrap
        from tests.paused_refresh import StubEmbedder

        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: StubEmbedder()
        )
        settings = Settings(cache_dir=str(tmp_path / "idx"), git=False)
        trees = [tmp_path / "one", tmp_path / "two"]
        for path in trees:
            path.mkdir()
            (path / "a.py").write_text("def alpha():\n    return 1\n")
            with Ish(path, settings=settings) as built:
                built.index()
        return settings, trees

    @staticmethod
    def new_tables(file: Path) -> None:
        """Give the index in *file* tables that only a newer ish reads."""
        db = sqlite3.connect(file)
        with db:
            db.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
        db.close()

    @pytest.mark.parametrize("shown", ["open", "plain", "row", "start"])
    def test_an_index_that_the_other_program_gave_new_tables_is_not_up_to_date(
        self, tmp_path: Path, pair: tuple[Settings, list[Path]], shown: str
    ) -> None:
        """The window said "failed" and "Up to date" of an index nobody here reads."""
        from ish import bootstrap
        from ish.adapters.vector_store.sqlite import writing

        settings, trees = pair
        tree = trees[shown == "row"]
        file = bootstrap.catalog(settings).path_for(tree)
        text = str(StoreTooNew(tree))
        new_tables = functools.partial(self.new_tables, file)

        if shown == "start":
            new_tables()
        session = Ish(trees[0], settings=settings)

        async def test(user: User, window: app.Window) -> None:
            if shown != "start":
                await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", 20.0)
            view = window.trees_view

            async def says_so() -> None:
                await until(
                    lambda: (
                        window.status.text == text
                        and view._shown(tree).label == "Cannot read"
                    ),
                    f"{view._shown(tree)}: {window.status.text}",
                    20.0,
                )
                await view.tick()
                assert view._shown(tree).label == "Cannot read"
                assert view._shown(tree).detail == text
                if shown != "row":
                    await user.should_see(marker="fresh-label", content="Cannot read")

            if shown == "plain":
                # No program holds the index, so this Refresh waits for none.
                new_tables()
                with user:
                    await view.refresh()
            elif shown != "start":
                with writing(file, tree):
                    with user:
                        click = asyncio.create_task(view.build_index(tree))
                    await self.waits(window, tree)
                    new_tables()
                await click
            await says_so()
            # A plain Refresh meets the same index.
            window.status.set_text("")
            with user:
                await view.build_index(tree)
            await says_so()
            # The person deletes the index, and Refresh builds one.
            with Ish(tree, settings=settings) as other:
                other.forget()
            with user:
                await view.build_index(tree)
            assert view._shown(tree).label == "Up to date"

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=settings),
            )
        finally:
            session.close()

    @pytest.mark.parametrize("opened", [True, False], ids=["open", "row"])
    def test_with_no_daemon_it_names_the_command_of_a_terminal(
        self, tmp_path: Path, pair: tuple[Settings, list[Path]], opened: bool
    ) -> None:
        """Refresh and Build go to the daemon, also from the window."""
        from ish import bootstrap
        from ish.application.ports.daemon import Absence, NoDaemon

        settings, trees = pair
        tree = trees[0 if opened else 1]
        session = Ish(trees[0], settings=settings)
        local: Any = bootstrap.build_daemon(settings)
        local.absent = NoDaemon(Absence.NEVER)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", 20.0)
            with user:
                await window.trees_view.build_index(tree)
            assert window.status.text.endswith(
                f"To index in this process, run: ish index --here {tree}"
            )

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=settings),
            )
        finally:
            session.close()

    @pytest.mark.parametrize("built", [True, False], ids=["built", "deleted"])
    @pytest.mark.parametrize("seen", [True, False], ids=["read", "start"])
    def test_a_tick_shows_an_index_that_this_ish_can_read_again(
        self,
        tmp_path: Path,
        pair: tuple[Settings, list[Path]],
        monkeypatch,
        seen: bool,
        built: bool,
    ) -> None:
        """The window said "Cannot read" until somebody clicked Refresh."""
        from ish import bootstrap

        settings, (tree, _other) = pair
        file = bootstrap.catalog(settings).path_for(tree)
        if not seen:
            self.new_tables(file)
        session = Ish(tree, settings=settings)

        async def test(user: User, window: app.Window) -> None:
            view = window.trees_view

            async def shows(label: str) -> None:
                await until(
                    lambda: view._shown(tree).label == label,
                    f"{view._shown(tree)}: {window.status.text}",
                    20.0,
                )

            if seen:
                await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", 20.0)
            if seen:
                self.new_tables(file)
                with user:
                    await view.refresh()
            await shows("Cannot read")
            # A tick with no change opens no index.
            with monkeypatch.context() as closed:
                closed.setattr(session, "status", None)
                await view.tick()
            assert view._shown(tree).label == "Cannot read"
            (tree / "b.py").write_text("def beta():\n    return 2\n")
            with Ish(tree, settings=settings) as other:
                other.forget()
                if built:
                    other.index()
            await view.tick()
            await shows("Up to date" if built else "No index")
            if built:
                await until(
                    lambda: "2 chunks" in window.status.text, window.status.text, 20.0
                )
            else:
                assert "no index" in window.status.text

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=settings),
            )
        finally:
            session.close()

    def answered_by_others(
        self,
        tmp_path: Path,
        session: Ish,
        settings: Settings,
        tree: Path,
        label: str,
        after: str,
    ) -> None:
        """Repair the index of *tree* behind a window that other indexes answer.

        The pill shows *label* before the repair, and *after* with it.
        """
        text = str(StoreTooNew(tree))

        async def test(user: User, window: app.Window) -> None:
            await until(lambda: window.listed and not session.refreshing, "", 20.0)
            view = window.trees_view

            async def shows(chunks: str, label: str) -> None:
                await until(
                    lambda: (
                        window.status.text == chunks
                        and view._shown(session.path).label == label
                    ),
                    f"{view._shown(session.path)}: {window.status.text}",
                    20.0,
                )

            await shows(f"1 chunks. {text}", label)
            # The menu of the row offers to delete its own index alone.
            assert view._reads[session.path].own is session.has_own_index()
            window.search_view.query.value = "alpha"
            await shows(f"1 result. {text}", label)
            # A person can be in a chat about the other index.
            conversation = window.chat_view.conversation = object()
            # An index of another tree says nothing new of this one.
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            with Ish(elsewhere, settings=replace(settings, sources=())) as other:
                other.index()
            window.status.set_text("mine")
            await view.tick()
            await shows("mine", label)

            with Ish(tree, settings=settings) as other:
                other.forget()
                other.index()
            await view.tick()
            await shows("2 results", after)
            assert view._unread is None
            assert window.chat_view.conversation is conversation
            window.chat_view.conversation = None

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=settings),
            )
        finally:
            session.close()

    def test_an_unreadable_index_below_the_tree_shows_once_it_is_repaired(
        self, tmp_path: Path, pair: tuple[Settings, list[Path]]
    ) -> None:
        """The window named the index for as long as it was open."""
        from ish import bootstrap

        settings, (tree, other) = pair
        folder = tmp_path / "folder"
        folder.mkdir()
        for path in (tree, other):
            path.rename(folder / path.name)
            with Ish(folder / path.name, settings=settings) as built:
                built.index()
        tree = folder / tree.name
        self.new_tables(bootstrap.catalog(settings).path_for(tree))
        session = Ish(folder, settings=settings)
        self.answered_by_others(
            tmp_path, session, settings, tree, "Up to date", "Up to date"
        )

    @pytest.fixture()
    def with_source(self, pair: tuple[Settings, list[Path]]) -> Settings:
        """Settings with the second tree as a source, and the first index newer."""
        from ish import bootstrap
        from tests.config_files import of_the_user

        settings, (tree, other) = pair
        self.new_tables(bootstrap.catalog(settings).path_for(tree))
        return of_the_user(replace(settings, sources=(f"other={other}",)))

    def test_the_chunks_of_a_source_are_not_those_of_an_unreadable_index(
        self, tmp_path: Path, pair: tuple[Settings, list[Path]], with_source: Settings
    ) -> None:
        """The window said "Up to date" with the count of the source."""
        tree = pair[1][0]
        session = Ish(tree, settings=with_source)
        self.answered_by_others(
            tmp_path, session, with_source, tree, "Cannot read", "Up to date"
        )

    def test_a_repair_during_the_refresh_of_the_window_ends_the_note(
        self, tmp_path: Path, pair: tuple[Settings, list[Path]], monkeypatch
    ) -> None:
        """The window named the index for good, and told a person to delete it."""
        from ish import bootstrap
        from tests.config_files import of_the_user
        from tests.paused_refresh import StubEmbedder

        settings, (tree, other) = pair
        self.new_tables(bootstrap.catalog(settings).path_for(other))
        settings = of_the_user(replace(settings, sources=(f"other={other}",)))
        (tree / "late.py").write_text("def late():\n    return 2\n")
        embeds, goes_on = threading.Event(), threading.Event()

        class Waits(StubEmbedder):
            def embed_documents(self, texts, *args, **kwargs):
                if any("late" in text for text in texts):
                    embeds.set()
                    assert goes_on.wait(20)
                return super().embed_documents(texts, *args, **kwargs)

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Waits())
        session = Ish(tree, settings=settings)

        async def test(user: User, window: app.Window) -> None:
            view, text = window.trees_view, str(StoreTooNew(other))
            await until(
                lambda: embeds.is_set() and view._unread is not None, "refresh", 20.0
            )
            assert text in (window.note or "")
            with Ish(other, settings=replace(settings, sources=())) as built:
                built.forget()
                built.index()
            goes_on.set()
            await until(lambda: not session.refreshing, "end", 20.0)
            await until(
                lambda: window.status.text == "3 chunks", window.status.text, 20.0
            )
            assert window.note is None

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=settings),
            )
        finally:
            goes_on.set()
            session.close()

    def test_the_end_of_a_refresh_keeps_the_text_of_a_newer_one(
        self, tmp_path: Path, pair: tuple[Settings, list[Path]], monkeypatch
    ) -> None:
        """The older one searched again, and wrote "The search failed" over it."""
        from ish import bootstrap
        from tests.paused_refresh import StubEmbedder

        settings, (tree, _other) = pair
        (tree / "late.py").write_text("def late():\n    return 2\n")
        file = bootstrap.catalog(settings).path_for(tree)
        session = Ish(tree, settings=settings)
        ended, goes_on = asyncio.Event(), threading.Event()

        class Waits(StubEmbedder):
            def embed_documents(self, texts, *args, **kwargs):
                assert goes_on.wait(20)
                return super().embed_documents(texts, *args, **kwargs)

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Waits())

        async def test(user: User, window: app.Window) -> None:
            view = window.trees_view
            read = view._note

            async def note(left: str | None = None) -> str | None:
                self.new_tables(file)
                await view.refresh()
                asyncio.get_running_loop().call_soon(ended.set)
                return "another note"

            view._note = note  # type: ignore[method-assign]
            goes_on.set()
            await asyncio.wait_for(ended.wait(), 20)
            view._note = read  # type: ignore[method-assign]
            await window.search_view._searcher.submit(
                asyncio.get_running_loop(), lambda: None
            )
            await asyncio.sleep(0)
            assert window.status.text == str(StoreTooNew(tree))
            assert window.note != "another note"

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=settings),
            )
        finally:
            goes_on.set()
            session.close()

    def test_a_row_does_not_count_the_chunks_of_a_source(
        self, tmp_path: Path, pair: tuple[Settings, list[Path]], with_source: Settings
    ) -> None:
        tree = pair[1][0]

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            view._reads.update(view._read_trees([tree], None))
            shown = view._shown(tree)
            assert (shown.label, shown.detail, view._reads[tree].own) == (
                "Cannot read",
                str(StoreTooNew(tree)),
                True,
            )

        with contextlib.closing(FakeSession()) as session:
            session.owns[tree] = 1
            simulate(
                session,
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=with_source),
            )

    @pytest.mark.parametrize("shown", ["open", "plain", "row"])
    def test_a_repaired_index_is_not_left_as_it_is(
        self,
        tmp_path: Path,
        pair: tuple[Settings, list[Path]],
        monkeypatch,
        shown: str,
    ) -> None:
        """An index that nobody here could read is no index that ish leaves."""
        from ish import bootstrap
        from ish.adapters.vector_store.sqlite import writing

        settings, trees = pair
        tree = trees[shown == "row"]
        file = bootstrap.catalog(settings).path_for(tree)
        session = Ish(trees[0], settings=settings)

        def fails(on_progress: object = None) -> int:
            raise OSError("no daemon")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", 20.0)
            view = window.trees_view
            window.trees = [str(path) for path in trees]

            async def shows(label: str) -> None:
                await until(
                    lambda: view._shown(tree).label == label,
                    f"{view._shown(tree)}: {window.status.text}",
                    20.0,
                )

            if shown == "open":
                with writing(file, tree):
                    with user:
                        click = asyncio.create_task(view.build_index(tree))
                    await self.waits(window, tree)
                    self.new_tables(file)
                await click
            else:
                self.new_tables(file)
                with user:
                    await view.build_index(tree)
            await shows("Cannot read")
            with Ish(tree, settings=settings) as other:
                other.forget()
                other.index()
            # The refresh of the window fails, so it says nothing of the index.
            monkeypatch.setattr(session, "refresh", fails)
            said: list[str] = []
            show = view._show

            def noted(of: Path) -> None:
                said.append(view._shown(of).label)
                show(of)

            monkeypatch.setattr(view, "_show", noted)
            with user:
                await view.show_trees()
            await view.tick()
            await until(lambda: not session.refreshing, "Never ended.", 20.0)
            # The other program checked the index just now.
            await shows("Up to date")
            assert "Left as it is" not in said

        try:
            simulate(
                session,  # type: ignore[arg-type]
                test,
                tmp_path,
                open_session=lambda path: Ish(path, settings=settings),
            )
        finally:
            session.close()

    def test_a_tick_leaves_the_index_to_the_refresh_that_runs(
        self, tmp_path: Path
    ) -> None:
        """The end of that refresh shows the index."""
        from ish.interfaces.gui.trees import Unread

        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            view = window.trees_view
            view._status, view._unread = {}, Unread(1, "why", answers=False)
            with session.refresh_pending():
                await view.tick()
            assert view._status == {}
            await view.tick()
            assert view._status

        simulate(session, test, tmp_path)

    def test_the_open_tree_refreshes_when_the_other_program_ends(
        self, tmp_path: Path, other: threading.Event
    ) -> None:
        """The tree has no index, so the end of the wait builds one."""
        session = FakeSession(stored=False)
        session.other = other

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            with user:
                await window.trees_view.refresh()
            await self.waits(window, session.path)
            assert session.indexed == 0
            other.set()
            await until(
                lambda: window.trees == [str(session.path)],
                "The tree was never built.",
                THREAD_SECONDS,
            )
            assert session.indexed == 1
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)

        simulate(session, test, tmp_path)

    def test_a_row_waits_and_leaves_the_window_in_use(
        self, tmp_path: Path, row: Path, other: threading.Event
    ) -> None:
        from ish.interfaces.gui.trees import REFRESHING_NOW

        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            with user:
                click = asyncio.create_task(view.build_index(row))
            await self.waits(window, row)
            # The thread that opens a tree is free.
            loop = asyncio.get_running_loop()
            free = window.indexer.submit(loop, lambda: "free")
            assert await asyncio.wait_for(free, THREAD_SECONDS) == "free"
            # The wait says so once, and leaves the line to what comes next.
            window.status.set_text("A text of another action")
            looks = made[-1].looks
            await until(
                lambda: made[-1].looks > looks + 2, "No more looks.", THREAD_SECONDS
            )
            assert window.status.text == "A text of another action"
            opened = len(made)
            with user:
                await asyncio.wait_for(view.build_index(row), THREAD_SECONDS)
            assert window.status.text == REFRESHING_NOW
            assert len(made) == opened
            other.set()
            await asyncio.wait_for(click, THREAD_SECONDS)
            assert sum(s.indexed for s in made) == 1
            assert all(s.closed for s in made)
            assert window.status.text == "Ready"
            assert view._shown(row).label == "Up to date"
            assert str(row) in window.trees

        opener = self.opener(made, other)
        simulate(FakeSession(), test, tmp_path, open_session=opener)

    @pytest.mark.parametrize("line", [WAITS, "A text of another action"])
    @pytest.mark.parametrize("end", ["open_tree", "remove_tree", "delete_index"])
    def test_the_wait_of_a_row_ends_with_what_the_person_does(
        self, tmp_path: Path, row: Path, other: threading.Event, end: str, line: str
    ) -> None:
        """A wait that went on built the index that the person deleted.

        The status line said for good that the window stops the refresh.
        """
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            with user:
                click = asyncio.create_task(view.build_index(row))
            await self.waits(window, row)
            waiting = made[-1]
            window.status.set_text(line)
            act = getattr(window if end == "open_tree" else view, end)
            with user:
                await asyncio.wait_for(act(row), THREAD_SECONDS)
            await asyncio.wait_for(click, THREAD_SECONDS)
            assert waiting.closed
            other.set()
            assert waiting.indexed == 0
            assert row not in view._indexing
            if end == "open_tree":
                assert "Stopping" not in window.status.text
            else:
                assert window.status.text == ("Ready" if line == self.WAITS else line)

        opener = self.opener(made, other)
        simulate(FakeSession(), test, tmp_path, open_session=opener)

    def test_a_refresh_of_a_row_that_fails_after_the_wait_says_why(
        self, tmp_path: Path, row: Path, other: threading.Event
    ) -> None:
        made: list[FakeSession] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                click = asyncio.create_task(window.trees_view.build_index(row))
            await self.waits(window, row)
            other.set()
            await asyncio.wait_for(click, THREAD_SECONDS)
            assert window.status.text == ("Error building the index of row: disk full")
            assert all(s.closed for s in made)

        opener = self.opener(made, other, fail_index="disk full")
        simulate(FakeSession(), test, tmp_path, open_session=opener)


def watching(window: app.Window) -> list[object]:
    """Record the element whose slot holds each start of a refresh behind the window."""
    where: list[object] = []
    real = window.trees_view.refresh_behind

    def spy():
        where.append(ui.context.slot.parent)
        return real()

    window.trees_view.refresh_behind = spy
    return where


class TestAnOpenButtonOnEachRow:
    """A row of a tree that is not open offers Open, and the click answers."""

    def opener(self, made: list[Path]):
        def open_session(tree: Path) -> FakeSession:
            if tree.name == "broken":
                raise RuntimeError("locked")
            made.append(tree)
            session = FakeSession([chunk("other")])
            session.path = tree
            return session

        return open_session

    def other(self, tmp_path: Path, name: str = "other") -> Path:
        tree = tmp_path / name
        tree.mkdir()
        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(tree)])
        )
        return tree

    def clicking(self, tmp_path: Path, marker: str, label: str) -> None:
        """Click the real control *marker*, and check that the window is whole after.

        The window must say it is ready, show what the new tree holds, and
        search the new tree. A switch that stops at "Opening the index..."
        passes a check of the path of the session alone.
        """
        other = self.other(tmp_path)
        made: list[Path] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            if label:
                labels_ = [
                    e.props["aria-label"] for e in user.find(marker=marker).elements
                ]
                assert labels_ == [label]
            where = watching(window)
            user.find(marker=marker).click()
            await until(lambda: window.session.path == other, "never opened")
            await until(lambda: window._ready and window.listed, "never listed")
            assert window._ready
            assert not window.status.text.startswith("Opening")
            # The switch draws in the slot of the anchor, which no redraw of
            # the row deletes. A slot of the row itself can go with the row.
            assert where == [window.anchor]
            await typed(window, "oth", "other")
            # The pill moves to the new tree, which has no button now.
            await window.trees_view.show_trees()
            await user.should_not_see(marker="open-button", retries=1)

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(made))

    def test_the_button_opens_the_tree(self, tmp_path: Path) -> None:
        self.clicking(tmp_path, "open-button", "Open the tree other")

    def test_the_name_opens_the_tree(self, tmp_path: Path) -> None:
        self.clicking(tmp_path, "recent-tree", "Open other")

    def test_the_menu_opens_the_tree(self, tmp_path: Path) -> None:
        self.clicking(tmp_path, "tree-open", "")

    def test_the_delete_of_the_open_tree_during_its_refresh_leaves_a_whole_window(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        hold = session.refresh_hold = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            assert session.refreshing
            user.find(marker="tree-delete").click()
            await user.should_see("Delete the index of tree?")
            where = watching(window)
            user.find(marker="index-confirm").click()
            threading.Timer(0.3, hold.set).start()
            await until(lambda: session.forgotten == 1, "the index never went")
            await until(lambda: window._ready and window.listed, "never listed")
            assert not window.status.text.startswith("Opening")
            await user.should_see("No index", marker="fresh")
            assert window.session is session
            assert where == [window.anchor]

        simulate(session, test, tmp_path)

    def test_the_open_row_has_no_button(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            await user.should_see("open", marker="tree-row")
            await user.should_not_see(marker="open-button", retries=1)

        simulate(FakeSession(), test, tmp_path)

    def test_a_folder_that_is_gone_has_no_button(self, tmp_path: Path) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(tmp_path / "gone")]),
        )

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("trees")
            await window.trees_view.show_trees()
            await user.should_see("Folder is gone", marker="fresh")
            await user.should_not_see(marker="open-button", retries=1)

        simulate(FakeSession(), test, tmp_path)

    def test_the_status_line_says_opening_while_the_indexer_is_busy(
        self, tmp_path: Path
    ) -> None:
        other = self.other(tmp_path)
        made: list[Path] = []
        hold = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            loop = asyncio.get_running_loop()
            seen: list[str] = []

            async def watch() -> None:
                while not hold.is_set():
                    seen.append(window.status.text)
                    await asyncio.sleep(0.01)

            watching = asyncio.ensure_future(watch())
            busy = asyncio.ensure_future(
                window.indexer.submit(loop, hold.wait, THREAD_SECONDS)
            )
            # The thread of the indexer stays busy for a moment.
            threading.Timer(0.3, hold.set).start()
            with user:
                await window.open_tree(other)
            await busy
            await watching
            # The session of the new tree waited behind the busy thread.
            assert "Opening other..." in seen
            assert made == [other]
            assert window.session.path == other
            assert window.status.text != "Opening other..."

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(made))

    def test_a_switch_that_fails_shows_the_text_from_before(
        self, tmp_path: Path
    ) -> None:
        broken = tmp_path / "broken"
        broken.mkdir()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            before = window.status.text
            with user:
                await window.open_tree(broken)
            assert window.status.text == before
            assert window.session.path == Path("/tree")

        simulate(FakeSession(), test, tmp_path, open_session=self.opener([]))

    def test_a_later_switch_replaces_the_text_of_an_earlier_one(
        self, tmp_path: Path
    ) -> None:
        first = tmp_path / "first"
        second = tmp_path / "second"
        first.mkdir()
        second.mkdir()
        made: list[Path] = []

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            async with window.switching:
                one = asyncio.ensure_future(window.open_tree(first))
                await asyncio.sleep(0.02)
                two = asyncio.ensure_future(window.open_tree(second))
                await asyncio.sleep(0.02)
                assert window.status.text == "Opening second..."
            # The earlier switch gives way, and leaves the later text.
            await one
            two.cancel()
            assert window.status.text == "Opening second..."
            assert first not in made

        simulate(FakeSession(), test, tmp_path, open_session=self.opener(made))

    def test_the_tree_that_is_open_already_says_nothing_new(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.path = tmp_path

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            before = window.status.text
            with user:
                await window.open_tree(tmp_path)
            assert window.status.text == before

        simulate(session, test, tmp_path)


LAB = "https://lab.example.invalid/mcp"
DOCS = "https://docs.example.invalid/mcp"


def with_servers(**given: Any) -> FakeSession:
    """Return a session whose config names two servers."""
    remotes = (f"lab={LAB}", f"docs={DOCS}")
    return FakeSession(settings=Settings(remotes=remotes, **given))


class TestSeveralServers:
    """The person chooses one of several servers, and the window keeps the choice."""

    def test_the_side_with_no_server_chosen_asks_for_one(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            assert not window.remote_on
            await user.should_see("Several servers are set. Name one of: lab, docs.")
            await user.should_see("lab", marker="place-server")
            with user:
                window.choose_server(DOCS)
            assert window.server_settings.remote == DOCS
            assert not window.remote_on
            assert window.search_view.server_button.text == "docs"
            window.choose_server(DOCS)

        simulate(with_servers(), test, tmp_path, connect=FakeRemote)

    def test_a_change_of_server_drops_the_filters_of_the_first(
        self, tmp_path: Path
    ) -> None:
        saved = tmp_path / "state" / "gui.json"

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True, server=LAB)
            assert window.remote_on
            await user.should_see("lab", marker="place")
            window.labels = ["hwe"]
            with user:
                window.choose_server(DOCS)
            assert window.remote_on
            assert window.labels == []
            await user.should_see("docs", marker="place")
            assert gui_state.load(saved).server == DOCS
            with user:
                window._show_places()
            shown = user.find(marker="place-server").elements
            assert len(shown) == 1

        simulate(with_servers(), test, tmp_path, connect=FakeRemote)

    def test_the_card_of_the_server_signs_in_to_the_one_chosen(
        self, tmp_path: Path
    ) -> None:
        asked: list[str] = []

        def login(settings: Settings) -> Desk:
            asked.append(settings.remote)
            return Desk()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await view.show_server()
            assert view.server_state.text == "Several servers are set. Choose one."
            assert asked == []
            with user:
                view.server_choice.set_value(LAB)
            await until(lambda: asked == [LAB], "no login was read")
            assert window.server == LAB
            with user:
                view.server_choice.set_value(None)
            assert window.server == LAB
            with user:
                view.sign_in()
            await until_seen(user, "sign-in-user")
            # The dialog shows where the password goes, not the name alone.
            await user.should_see("Sign in to lab (lab.example.invalid)")

        simulate(with_servers(), test, tmp_path, make_login=login)

    def test_a_server_that_the_config_lost_is_not_read(self, tmp_path: Path) -> None:
        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(server="https://gone.example.invalid/mcp"),
        )

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert window.server_settings.remote == ""

        simulate(with_servers(), test, tmp_path)


class TestTheStatusLineOfAnotherView:
    """Chat showed what Search had found, and named the server a third time."""

    def test_only_search_shows_what_it_found(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: window.status.text == "2 chunks", "no count")
            with user:
                window.tabs.set_value("chat")
            assert window.status.text == ""
            window.show_found("5 results")
            assert window.status.text == ""
            with user:
                window.tabs.set_value("search")
            await until(lambda: window.status.text != "", "no text came back")
            window.status.set_text("Reading 3 of 9")
            with user:
                window.tabs.set_value("chat")
            assert window.status.text == "Reading 3 of 9"
            with user:
                window.tabs.set_value("search")
            assert window.status.text == "Reading 3 of 9"

        simulate(FakeSession(), test, tmp_path)


class TestTheWindowUsesTheDaemon:
    """The window follows the daemon, and is no reason for a round by itself."""

    @pytest.fixture()
    def trees(self, tmp_path: Path, monkeypatch) -> list[Path]:
        """Two indexed trees, in the directories of the test."""
        from tests.paused_refresh import StubEmbedder

        monkeypatch.setattr(
            bootstrap, "build_embedder", lambda settings: StubEmbedder()
        )
        made = [tmp_path / "one", tmp_path / "two"]
        for tree in made:
            tree.mkdir()
            (tree / "a.py").write_text("def alpha():\n    return 1\n")
            with Ish(tree) as first:
                first.index()
        return made

    @staticmethod
    def checked(tree: Path, ended: float) -> None:
        """Record *ended* as the end of the last complete check of *tree*."""
        from ish.adapters.vector_store.sqlite._checked import write_checked

        write_checked(bootstrap.catalog(Settings()).path_for(tree), ended)

    def test_a_silent_window_causes_no_round(
        self, tmp_path: Path, trees: list[Path]
    ) -> None:
        """The opening is a use, which ends after ten minutes. A tick is none."""
        from tests.unit.application.test_keeping import Kept
        from tests.unit.application.test_keeping_calls import indexed

        kept, minutes = Kept(), 11
        self.checked(trees[0], time.time() - 3 * 3600)
        kept.indexer.plans[trees[0]] = indexed(trees[0])
        local = daemon_says()
        empty, asked = local.state, []

        def status(of: Sequence[Path] | None = None) -> DaemonState:
            asked.append(of)
            return replace(empty, trees=tuple(kept.keeping.states()))

        local.status = status
        session: Any = Ish(trees[0])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            kept.keeping.use([trees[0]])
            window.tabs.set_value("trees")
            calls, before = (len(local.watched), len(local.asked)), len(asked)
            rounds: list[list[Path]] = []
            ticks = round(minutes * 60 / trees_module.TICK_SECONDS)
            for _tick in range(ticks):
                await window.trees_view.tick()
                rounds.append(kept.after(trees_module.TICK_SECONDS))
            assert len(asked) - before >= ticks
            assert (len(local.watched), len(local.asked)) == calls
            # The use of the opening gives rounds, and none comes after its end.
            assert any(rounds)
            assert not any(rounds[-round(60 / trees_module.TICK_SECONDS) :])
            # The daemon still knows the index, and does nothing for it.
            (state,) = kept.keeping.states()
            assert (state.tree, state.phase) == (trees[0], Phase.IDLE)
            assert window.trees_view._shown(trees[0]).detail == "1 chunks · 3 h ago"

        try:
            simulate(session, test, tmp_path)
        finally:
            session.close()

    def test_a_refresh_that_no_daemon_did_shows_at_a_tick(
        self, tmp_path: Path, trees: list[Path]
    ) -> None:
        """A person ran ``ish index --here``, and the row stayed as it was."""
        local: Any = bootstrap.build_daemon()
        local.absent = NoDaemon(Absence.NEVER)
        for tree in trees:
            self.checked(tree, time.time() - 3 * 3600)
        opened: list[Path] = []

        def open_session(tree: Path) -> Any:
            opened.append(tree)
            return Ish(tree)

        gui_state.save(
            tmp_path / "state" / "gui.json",
            gui_state.State(trees=[str(tree) for tree in trees]),
        )
        session: Any = Ish(trees[0])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            await until(lambda: bool(view._status), "Never read.", THREAD_SECONDS)
            await view.show_trees()
            opened.clear()

            async def says(label: str, held: str) -> None:
                def rows() -> list[Pill]:
                    return [view._shown(tree) for tree in trees]

                await view.tick()
                await until(
                    lambda: all(r.label == label and held in r.detail for r in rows()),
                    f"{rows()}",
                    THREAD_SECONDS,
                )

            await says("Indexed", "1 chunks · 3 h ago")
            assert opened == []
            for tree in trees:
                (tree / "b.py").write_text("def beta():\n    return 2\n")
                with Ish(tree) as other:
                    other.index(here=True)
                # The mark counts whole seconds, and the opening is in this one.
                self.checked(tree, time.time() + 2)
            await says("Up to date", "2 chunks")
            assert opened == [trees[1]]
            # A tick after that finds nothing new.
            await says("Up to date", "2 chunks")
            assert opened == [trees[1]]
            for tree in trees:
                with Ish(tree) as other:
                    other.forget()
            await says("No index", "")

        try:
            simulate(session, test, tmp_path, open_session=open_session)
        finally:
            session.close()

    def test_an_index_of_a_tree_around_the_open_one_shows_at_a_tick(
        self, tmp_path: Path, trees: list[Path]
    ) -> None:
        """The window offered to build an index that the tree already read."""
        around, local = trees[0], daemon_says()
        with Ish(around) as other:
            other.forget()
        inside = around / "new"
        inside.mkdir()
        (inside / "b.py").write_text("def beta():\n    return 2\n")
        local.absent = NoDaemon(Absence.NEVER)
        session: Any = Ish(inside)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            await until(lambda: bool(view._status), "Never read.", THREAD_SECONDS)

            async def says(label: str) -> None:
                await view.tick()
                await until(
                    lambda: view._shown(inside).label == label,
                    f"{view._shown(inside)}",
                    THREAD_SECONDS,
                )

            await says("No index")
            with Ish(around) as other:
                other.index(here=True)
            self.checked(around, time.time() + 2)
            await says("Up to date")
            with Ish(around) as other:
                other.forget()
            await says("No index")

        try:
            simulate(session, test, tmp_path)
        finally:
            session.close()

    def test_a_round_that_changed_nothing_opens_no_session(
        self, tmp_path: Path, trees: list[Path]
    ) -> None:
        """The daemon checks a watched tree every 30 s, and writes the time of it."""
        one, two = trees
        opened: list[Path] = []

        def open_session(tree: Path) -> Any:
            opened.append(tree)
            return Ish(tree)

        gui_state.save(
            tmp_path / "state" / "gui.json", gui_state.State(trees=[str(two)])
        )
        session: Any = Ish(one)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.trees_view
            await view.show_trees()
            opened.clear()
            later = float(int(time.time()) + 30)
            self.checked(two, later)
            daemon_says(TreeState(two, checked=later + 0.5))
            await view.tick()
            assert opened == []
            self.checked(two, later + 30)
            await view.tick()
            assert opened == [two]

        try:
            simulate(session, test, tmp_path, open_session=open_session)
        finally:
            session.close()

    def test_the_interval_of_the_daemon_decides_what_is_old(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession(settings=Settings(refresh_seconds=600.0))
        session.checked = {session.path: time.time() - 300}
        daemon_says()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.trees_view.show_tree_status()
            await user.should_see("Up to date", marker="fresh-label")

        simulate(session, test, tmp_path)

    def test_leaving_a_tree_ends_the_following_and_not_the_run(
        self, tmp_path: Path, trees: list[Path]
    ) -> None:
        one, two = trees
        local = daemon_says()
        follows, left = threading.Event(), threading.Event()
        ended: list[object] = []

        def index(of: Sequence[Path], **_options: Any) -> list[TreeState]:
            follows.set()
            assert left.wait(THREAD_SECONDS), "The window still follows."
            raise NoDaemon(Absence.CLOSED)

        local.index, local.close = index, left.set
        local.says[one] = TreeState(one, Phase.REFRESHING, EMBED, 1, 2)
        local.runs()
        local.unwatch = ended.append
        session: Any = Ish(one)

        async def test(user: User, window: app.Window) -> None:
            await until(follows.is_set, "Never followed.", THREAD_SECONDS)
            await ready(window)
            with user:
                await asyncio.wait_for(window.open_tree(two), THREAD_SECONDS)
            assert left.is_set()
            assert window.session.path == two
            # Another program can use the index, so nothing ends its round.
            assert (ended, local.stopped) == ([], [])

        try:
            simulate(session, test, tmp_path, open_session=Ish)
        finally:
            left.set()
            session.close()

    @pytest.mark.parametrize("opened", [True, False], ids=["open", "row"])
    @pytest.mark.parametrize(
        "end",
        [None, NoDaemon(Absence.CLOSED), StoreBusy(Path("/tree"))],
        ids=["done", "closed", "busy"],
    )
    def test_a_refresh_that_runs_holds_no_other_tree(
        self, tmp_path: Path, end: Exception | None, opened: bool
    ) -> None:
        """A run takes hours, and the window opened no other tree meanwhile."""
        row, other = tmp_path / "row", tmp_path / "other"
        row.mkdir()
        other.mkdir()
        runs, left = threading.Event(), threading.Event()
        ended: list[bool] = []

        class Follows(FakeSession):
            def index(self, on_progress=None, **_options: Any) -> int:
                runs.set()
                # An error here goes to the window, so keep what the wait gave.
                ended.append(left.wait(THREAD_SECONDS))
                if end is not None:
                    raise end
                return 2

            def hang_up(self) -> None:
                if runs.is_set():
                    left.set()

        first = Follows() if opened else FakeSession()

        def open_session(path: Path) -> FakeSession:
            session = Follows() if path == row else FakeSession()
            session.path = path
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not first.refreshing, "Never ended.", THREAD_SECONDS)
            view = window.trees_view
            tree = first.path if opened else row
            window.forget_tree(tree)
            with user:
                run = asyncio.create_task(view.build_index(tree))
                await until(runs.is_set, "Never ran.", THREAD_SECONDS)
                # A second click starts no second run.
                await asyncio.wait_for(view.build_index(tree), THREAD_SECONDS)
                assert window.status.text == trees_module.REFRESHING_NOW
                await asyncio.wait_for(window.open_tree(other), THREAD_SECONDS)
                assert window.session.path == other
                # A row that the window does not leave goes on.
                assert left.is_set() is opened
                await view.stop_refresh(tree)
                await asyncio.wait_for(run, THREAD_SECONDS)
            assert ended == [True], "The window still followed at the end."
            assert "Error" not in window.status.text
            assert tree not in view._indexing
            # A tree that nobody follows comes back to no list.
            assert str(tree) not in window.trees

        try:
            simulate(first, test, tmp_path, open_session=open_session)
        finally:
            left.set()

    @pytest.mark.parametrize("leaves", [False, True], ids=["stays", "leaves"])
    def test_the_reason_of_a_refresh_shows_after_a_search_that_ends_late(
        self, tmp_path: Path, leaves: bool
    ) -> None:
        """A slow search wrote its failure over the reason of the Refresh."""
        first, other = FakeSession(), FakeSession()
        first.left, other.path = "A newer ish divided the files.", tmp_path

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not first.refreshing, "Never ended.", THREAD_SECONDS)
            view = window.trees_view
            asks = view.daemon.ask

            async def ask() -> None:
                view.daemon.ask = asks  # type: ignore[method-assign]
                await asks()
                if leaves:
                    await window.open_tree(tmp_path)
                window.show_found("The search failed.")

            view.daemon.ask = ask  # type: ignore[method-assign]
            with user:
                await view.refresh()
            said = "The search failed." if leaves else first.left
            assert window.status.text == said

        simulate(first, test, tmp_path, open_session=lambda _path: other)

    def test_a_read_of_a_tree_that_the_window_left_shows_nothing(
        self, tmp_path: Path
    ) -> None:
        reads, go_on = threading.Event(), threading.Event()
        go_on.set()

        class Slow(FakeSession):
            def has_own_index(self) -> bool:
                reads.set()
                assert go_on.wait(THREAD_SECONDS)
                return super().has_own_index()

        first, other = Slow(), FakeSession()
        other.path = tmp_path

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not first.refreshing, "Never ended.", THREAD_SECONDS)
            view = window.trees_view
            await view.show_tree_status()
            shown = view._reads[first.path]
            reads.clear()
            go_on.clear()
            with user:
                read = asyncio.create_task(view.show_tree_status())
                await until(reads.is_set, "Never read.", THREAD_SECONDS)
                window.session = other
                go_on.set()
                await asyncio.wait_for(read, THREAD_SECONDS)
            assert view._reads[first.path] is shown
            assert other.path not in view._reads
            window.session = first

        try:
            simulate(first, test, tmp_path)
        finally:
            go_on.set()

    def test_no_text_of_the_window_names_an_old_command(self) -> None:
        folder = Path(app.__file__).parent
        texts = {
            (path.name, node.value)
            for path in folder.glob("*.py")
            for node in ast.walk(ast.parse(path.read_text("utf-8")))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        old = re.compile(r"ish[ -]serve\b|ish service|Keep current")
        assert not [each for each in texts if old.search(each[1])]

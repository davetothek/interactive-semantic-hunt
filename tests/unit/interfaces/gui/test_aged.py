"""Test that the window says how old the index of its tree is."""

import subprocess
from pathlib import Path

import pytest
from nicegui.testing import User

from ish import bootstrap
from ish.application.freshness import State
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.interfaces.gui import app
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.aged import (
    Case,
    arrange,
    daemon_of_the_test,
    each_text,
    indexed,
    old_tree,
    write,
)
from tests.config_files import of_the_user
from tests.unit.interfaces.gui.test_app import THREAD_SECONDS, ready, simulate, until

__all__ = ["old_tree"]


def test_a_refresh_that_no_daemon_did_is_no_success(
    old_tree: Path, tmp_path: Path
) -> None:
    """The last check is seconds old, and an edit came after it."""
    write(old_tree, "second")
    daemon_of_the_test().absent = NoDaemon(Absence.NEVER)
    session = Ish(old_tree)

    async def test(user: User, window: app.Window) -> None:
        await ready(window)
        await until(
            lambda: "No ish daemon runs" in window.status.text,
            f"The status says {window.status.text}",
            THREAD_SECONDS,
        )
        assert window.trees_view._shown(old_tree).label != "Up to date"

    try:
        simulate(session, test, tmp_path)  # type: ignore[arg-type]
    finally:
        session.close()


@pytest.mark.parametrize("kind", [ProblemKind.LEFT, ProblemKind.SOURCE])
def test_a_source_that_stays_old_leaves_the_row_of_the_tree(
    old_tree: Path, tmp_path: Path, kind: ProblemKind
) -> None:
    """The row is about the tree, and the note names the source."""
    source = indexed(tmp_path / "source", "one")
    of_the_user(Settings(sources=(f"beside={source}",)))
    problem = Problem(kind, {"said": "It went wrong."})
    daemon_of_the_test().says[source] = TreeState(source, problem=problem)
    session = Ish(old_tree)

    async def test(user: User, window: app.Window) -> None:
        await ready(window)
        await until(
            lambda: "It went wrong." in window.status.text,
            f"The status says {window.status.text}",
            THREAD_SECONDS,
        )
        await until(
            lambda: window.trees_view._shown(old_tree).label == "Up to date",
            f"The row says {window.trees_view._shown(old_tree)}",
            THREAD_SECONDS,
        )

    try:
        simulate(session, test, tmp_path)  # type: ignore[arg-type]
    finally:
        session.close()


@pytest.mark.parametrize("opened", ["src", "lib"])
def test_the_row_of_a_submodule_follows_the_options_of_the_root(
    old_tree: Path, tmp_path: Path, opened: str
) -> None:
    """The row said "No index" beside a search of the same folder with results."""
    lib = old_tree / "lib"
    write(old_tree / "src", "second")
    write(lib, "third")
    for tree in (old_tree, lib):
        subprocess.run(["git", "-C", str(tree), "init", "-q"], check=True)
    config = old_tree / ".ish" / "config.toml"
    config.parent.mkdir()

    def index(options: str) -> None:
        config.write_text(options)
        with Ish(old_tree) as root:
            root.index()

    index("")
    bootstrap.build_watch_list().add(lib)
    session = Ish(old_tree / opened)

    async def test(user: User, window: app.Window) -> None:
        view = window.trees_view

        async def shows(label: str) -> None:
            await view.tick()
            await until(
                lambda: view._shown(lib).label == label,
                f"{view._shown(lib)}: {window.status.text}",
                THREAD_SECONDS,
            )

        await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
        with user:
            await view.show_trees()
        await shows("No index")
        index("git = false\n")
        await shows("Up to date")
        index("")
        await shows("No index")

    try:
        simulate(session, test, tmp_path)  # type: ignore[arg-type]
    finally:
        session.close()


@each_text
def test_each_text_shows(old_tree: Path, tmp_path: Path, case: Case) -> None:
    text = arrange(case, old_tree)
    session = Ish(old_tree)

    async def test(user: User, window: app.Window) -> None:
        await ready(window)
        await until(
            lambda: text in window.status.text,
            f"The status says {window.status.text}",
            THREAD_SECONDS,
        )
        view = window.trees_view
        fresh = session.freshness()
        # A service of an older ish is no fault of an index that is current.
        current = fresh is not None and fresh.state is State.CURRENT
        assert (view._shown(old_tree).label == "Up to date") is current
        # A search keeps the text beside its count.
        await window.search_again()
        assert text in window.status.text

    try:
        simulate(session, test, tmp_path)  # type: ignore[arg-type]
    finally:
        session.close()

"""Test that the picker and the chat of a terminal say how old an index is."""

import asyncio
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    StateCallback,
    TreeState,
)
from ish.interfaces.python.api import Ish
from ish.interfaces.refresher import Refresher
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from tests.aged import (
    Case,
    age,
    arrange,
    daemon_of_the_test,
    each_text,
    old_tree,
    write,
)
from tests.unit.interfaces.tui.fakes import _until

__all__ = ["old_tree"]


def said(app: IshApp | ChatApp) -> str:
    """Return the text of each notice that the app shows."""
    return "\n".join(str(notice.message) for notice in app._notifications)


def chat(ish: Ish) -> ChatApp:
    """Return the chat as ``ish chat`` opens it."""
    return ChatApp(ish, refresher=Refresher(ish))


@each_text
@pytest.mark.parametrize("kind", ["picker", "chat"])
def test_each_text_shows(old_tree: Path, case: Case, kind: str) -> None:
    text = arrange(case, old_tree)

    async def body() -> None:
        with Ish(old_tree) as ish:
            app = IshApp(ish, old_tree) if kind == "picker" else chat(ish)
            async with app.run_test():
                await _until(lambda: text in said(app))
                assert "up to date" not in said(app)

    asyncio.run(body())


@pytest.mark.parametrize("kind", ["picker", "chat"])
def test_a_refresh_that_no_daemon_did_is_no_success(old_tree: Path, kind: str) -> None:
    """The last check is seconds old, and an edit came after it."""
    write(old_tree, "second")
    daemon_of_the_test().absent = NoDaemon(Absence.NEVER)

    async def body() -> None:
        with Ish(old_tree) as ish:
            app = IshApp(ish, old_tree) if kind == "picker" else chat(ish)
            async with app.run_test():
                await _until(lambda: "No ish daemon runs" in said(app))
                assert "up to date" not in said(app)
                assert "up to date" not in str(app.query_one("#status").render())

    asyncio.run(body())


def test_the_picker_shows_the_stored_results_and_then_the_new_ones(
    old_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    age(old_tree)
    write(old_tree, "second")
    daemon = daemon_of_the_test()
    begin, real = threading.Event(), daemon.index

    def index(
        trees: Sequence[Path], *, on_state: StateCallback, **named: bool
    ) -> list[TreeState]:
        assert begin.wait(10)
        return real(trees, on_state=on_state, **named)

    monkeypatch.setattr(daemon, "index", index)

    async def body() -> None:
        with Ish(old_tree) as ish:
            app = IshApp(ish, old_tree)

            def names() -> list[str | None]:
                return [chunk.symbol for chunk, _ in app._current_results]

            async with app.run_test():
                await _until(lambda: names() == ["first"])
                begin.set()
                await _until(lambda: sorted(map(str, names())) == ["first", "second"])
                await _until(lambda: app._index_ready)
                assert said(app) == ""

    asyncio.run(body())
    assert daemon.asked == [[old_tree]]


def test_a_picker_that_closes_ends_no_run_and_waits_for_nothing(
    old_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = daemon_of_the_test()
    follows, closed = threading.Event(), threading.Event()

    def index(*_given: object, **_named: object) -> list[TreeState]:
        follows.set()
        assert closed.wait(10)
        return []

    monkeypatch.setattr(daemon, "index", index)
    monkeypatch.setattr(daemon, "close", closed.set)
    monkeypatch.setattr(
        daemon, "unwatch", lambda _trees: pytest.fail("It ends the use of all.")
    )

    async def body() -> None:
        with Ish(old_tree) as ish:
            app = IshApp(ish, old_tree)
            async with app.run_test():
                await _until(follows.is_set)
                app.exit()

    asyncio.run(body())
    assert closed.is_set()

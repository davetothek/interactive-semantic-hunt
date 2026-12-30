"""Test the open of a result whose original is a web page in the terminal apps."""

import asyncio
from collections.abc import Coroutine
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

import pytest
from textual.widgets import OptionList, Static

from ish.domain.chunk import Chunk
from ish.interfaces.copies import OPENING, Opening, opening
from ish.interfaces.editor import NO_DESKTOP
from ish.interfaces.python.session import Reread
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.source import SourcePane
from tests.unit.interfaces.tui.fakes import (
    WATCHDOG,
    Editor,
    FakeSession,
    Session,
    _ready,
    _until,
    ask,
    chunk,
    open_marked,
)
from tests.unit.interfaces.tui.test_credit import rows

PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345"
DESKTOP = {"DISPLAY": ":0", "EDITOR": "vi"}
OVER_SSH = {"SSH_CONNECTION": "192.0.2.1 1 192.0.2.2 22", "EDITOR": "vi"}
ALPHA = chunk("alpha")
# The text that ish read of the page, and how a preview draws it.
TEXT = "# Watchdog\n\nIt resets the board.\n"
DRAWN = ["1  # Watchdog", "2", "3  It resets the board."]


@pytest.fixture(autouse=True)
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


def keys_text(app: IshApp | ChatApp) -> str:
    return str(app.query_one("#keys", Static).content)


class WikiSession(FakeSession):
    """A tree with a page of a wiki, and a file that is its own original."""

    def __init__(self, page: Chunk = ALPHA) -> None:
        file = Chunk(Path("src/other.py"), "", "function", "python", "beta", 5, 6)
        super().__init__(chunks=[page, file])
        self.pages = {page.path: PAGE}

    def opening(self, chunk: Chunk, sent: str | None = None) -> Opening:
        return opening(chunk, remote=True, documents=(), page=self.page_of(chunk))


class WikiChat(Session):
    """A session of a chat whose one source is a page of a wiki."""

    pages: ClassVar = {WATCHDOG.path: PAGE}

    def opening(self, chunk: Chunk, sent: str | None = None) -> Opening:
        return opening(chunk, remote=True, documents=(), page=self.page_of(chunk))


class Apart:
    """Record what the window starts apart from its terminal."""

    def __init__(self) -> None:
        self.started: list[tuple[list[str] | None, object]] = []

    def __call__(self, words: list[str] | None, target: Any) -> None:
        self.started.append((words, target))


def picker(environ: dict[str, str], editor: Editor, apart: Apart) -> IshApp:
    return IshApp(
        WikiSession(),
        Path("."),
        opens=True,
        environ=environ,
        run=editor,
        leave=nullcontext,
        open_default=apart,
    )


async def opened(app: IshApp) -> None:
    await app.workers.wait_for_complete([w for w in app.workers if w.group == "open"])


class TestThePicker:
    def test_enter_opens_the_page_in_the_browser(self) -> None:
        """No text browser starts in the terminal of the picker."""
        editor, apart = Editor(), Apart()
        app = picker(DESKTOP, editor, apart)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await opened(app)

        run(body())
        assert apart.started == [(["xdg-open", PAGE], PAGE)]
        assert editor.calls == []

    def test_a_terminal_over_ssh_shows_the_address(self) -> None:
        editor, apart = Editor(), Apart()
        app = picker(OVER_SSH, editor, apart)

        async def body() -> list[str]:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await opened(app)
                return [str(n.message) for n in app._notifications]

        assert run(body()) == [OPENING, f"{NO_DESKTOP} {PAGE}"]
        assert apart.started == [] and editor.calls == []

    def test_the_key_bar_says_when_enter_opens_a_page(self) -> None:
        app = picker(DESKTOP, Editor(), Apart())

        async def body() -> list[str]:
            async with app.run_test(size=(120, 24)) as pilot:
                await _ready(app, pilot)
                bars = [keys_text(app)]
                await pilot.press("down")
                bars.append(keys_text(app))
                await pilot.press("up")
                bars.append(keys_text(app))
                app._populate_results([], show_scores=True, query="none")
                bars.append(keys_text(app))
                return bars

        page, file, again, none = run(body())
        assert page.startswith("↵ open page  ^y copy")
        assert file.startswith("↵ open  ^y copy")
        assert again == page
        assert none == file

    def test_the_preview_shows_the_text_that_ish_read(self, tmp_path: Path) -> None:
        file = tmp_path / "boot.md"
        file.write_text(TEXT)
        page = replace(WATCHDOG, path=file)
        session = WikiSession(page)
        app = IshApp(session, tmp_path)

        async def body() -> list[str]:
            async with app.run_test(size=(120, 40)) as pilot:
                await _ready(app, pilot)
                await _until(lambda: app.opens_page)
                return rows(app.query_one("#preview-pane", SourcePane))

        assert run(body())[:3] == DRAWN


class TestTheChat:
    def test_the_marked_source_opens_as_a_page(self) -> None:
        editor, apart = Editor(), Apart()
        app = ChatApp(
            WikiChat(),
            environ=DESKTOP,
            run=editor,
            leave=nullcontext,
            open_default=apart,
        )

        async def body() -> str:
            async with app.run_test(size=(120, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                sources = app.query_one("#sources", OptionList)
                sources.highlighted = 1
                sources.focus()
                await pilot.pause()
                await open_marked(app)
                return keys_text(app)

        assert "↵ open page" in run(body())
        assert apart.started == [(["xdg-open", PAGE], PAGE)]
        assert editor.calls == []

    @pytest.mark.parametrize("remote", [True, False])
    def test_the_preview_shows_the_text_that_ish_read(
        self, tmp_path: Path, monkeypatch, remote: bool
    ) -> None:
        """A server sent the text, or a source here gives it."""
        session = WikiChat()
        session.remote = remote
        session.texts = {WATCHDOG: TEXT}
        (tmp_path / "docs").mkdir()
        (tmp_path / WATCHDOG.path).write_text(TEXT)
        monkeypatch.chdir(tmp_path)

        async def body() -> list[str]:
            async with ChatApp(session).run_test(size=(120, 40)) as pilot:
                app = pilot.app
                assert isinstance(app, ChatApp)
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await _until(lambda: app.opens_page)
                return rows(app.query_one("#preview", SourcePane))

        assert run(body())[:3] == DRAWN

    def test_a_source_of_a_kept_chat_that_did_not_read_opens_no_page(self) -> None:
        """A kept chat is a file anyone may write, so a path of it opens nothing."""
        app = ChatApp(WikiChat())

        async def body() -> bool:
            async with app.run_test(size=(120, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await _until(lambda: app.opens_page)
                app._kept[WATCHDOG] = None
                app.session.rereads = {WATCHDOG.path: Reread(None, "It is gone.")}
                app.show_source(WATCHDOG)
                await _until(lambda: app._kept[WATCHDOG] is not None)
                return app.opens_page

        assert run(body()) is False

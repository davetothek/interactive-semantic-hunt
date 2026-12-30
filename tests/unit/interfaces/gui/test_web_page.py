"""Test the open of a source whose original is a web page in ``ish gui``."""

from collections.abc import Collection
from pathlib import Path

import pytest
from nicegui.testing.user import User

from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.interfaces.copies import Opening, opening
from ish.interfaces.editor import NO_DESKTOP
from ish.interfaces.gui import app, source_view
from ish.interfaces.gui.chat import open_cited_label
from ish.interfaces.gui.home import OPEN_IN_EDITOR, OPEN_PAGE
from ish.interfaces.python.session import Reread
from tests.unit.interfaces.gui.test_app import (
    FakeSession,
    Opened,
    chunk,
    every_chunk,
    opened_all,
    simulate,
    view_read,
)
from tests.unit.interfaces.gui.test_chat import citing, sent

PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345"
ALPHA = chunk("alpha").path


@pytest.fixture(autouse=True)
def desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", ":0")


class WikiSession(FakeSession):
    """A tree where the file of ``alpha`` is the text of a page of a wiki."""

    def __init__(self, documents: Collection[str] = ()) -> None:
        super().__init__()
        self.pages = {ALPHA: PAGE}
        self.documents = documents

    def opening(self, chunk: Chunk, sent: str | None = None) -> Opening:
        return opening(
            chunk, remote=False, documents=self.documents, page=self.page_of(chunk)
        )


def text_of(user: User, marker: str) -> str:
    (element,) = user.find(marker=marker).elements
    return element.text


class TestSearch:
    def test_the_button_opens_the_page_in_the_browser(self, tmp_path: Path) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            assert text_of(user, "open-in-editor") == OPEN_PAGE
            user.find(marker="open-in-editor").click()
            await opened_all()
            await user.should_see(f"Opened {PAGE} in the browser.")
            with user:
                window.search_view.select(1)
            assert text_of(user, "open-in-editor") == OPEN_IN_EDITOR

        simulate(WikiSession(), test, tmp_path, start=opened)
        assert opened.commands == [(["xdg-open", PAGE], PAGE)]

    def test_a_window_with_no_desktop_shows_the_address(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("DISPLAY")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="open-in-editor").click()
            await opened_all()
            await user.should_see(f"{NO_DESKTOP} {PAGE}")

        simulate(WikiSession(), test, tmp_path, start=opened)
        assert opened.commands == []


class TestTheSourceView:
    @pytest.mark.parametrize(
        ("whole", "note"),
        [
            (Whole("x = 1\ny = 2\n"), ""),
            (
                Whole("x = 1\n" * 5000),
                f"Showing lines 1-2000 of 5000. {source_view.PAGE_NOTE}",
            ),
            (
                Whole(None, "It is a document.", document=True),
                f"{source_view.NOT_TEXT} {source_view.PAGE_NOTE}",
            ),
        ],
    )
    def test_it_shows_the_text_that_ish_read_and_opens_the_page(
        self, tmp_path: Path, whole: Whole, note: str
    ) -> None:
        session = WikiSession()
        session.whole = lambda _chunk: whole  # type: ignore[method-assign]
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            assert text_of(user, "view-edit") == OPEN_PAGE
            await view_read()
            assert text_of(user, "view-edit") == OPEN_PAGE
            assert text_of(user, "view-note") == note
            user.find(marker="view-edit").click()
            await opened_all()

        simulate(session, test, tmp_path, start=opened)
        assert opened.commands == [(["xdg-open", PAGE], PAGE)]


class TestChat:
    def test_the_card_and_the_cited_open_the_page(self, tmp_path: Path) -> None:
        session = WikiSession()
        session.answer = citing(chunk("alpha"), chunk("beta"))
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            assert text_of(user, "open-cited") == "Open the 2 cited"
            view = window.chat_view
            with user:
                view.select_source(view.turns[0].number, 0)
            assert text_of(user, "open-source") == OPEN_PAGE
            user.find(marker="open-source").click()
            await opened_all()
            with user:
                view.select_source(view.turns[0].number, 1)
            assert text_of(user, "open-source") == OPEN_IN_EDITOR
            user.find(marker="open-cited").click()
            await opened_all()

        simulate(session, test, tmp_path, start=opened)
        assert [target for _words, target in opened.commands] == [
            PAGE,
            PAGE,
            chunk("beta").path,
        ]

    def test_a_source_of_a_kept_chat_opens_the_page(self, tmp_path: Path) -> None:
        source = StoredSource(str(ALPHA), 1, 2, "alpha")
        turn = StoredTurn("one", "# one\n\nIt.", "It.", (source,))
        session = WikiSession()
        session.rereads = {ALPHA: Reread("the text\n")}
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(StoredChat("c1", "/tree", 1.0, 2.0, (turn,)))
                view.select_source(view.turns[0].number, 0)
            await user.should_see(marker="source-preview")
            assert text_of(user, "open-source") == OPEN_PAGE
            user.find(marker="open-source").click()
            await opened_all()

        simulate(session, test, tmp_path, start=opened)
        assert opened.commands == [(["xdg-open", PAGE], PAGE)]

    @pytest.mark.parametrize(
        ("pages", "label"),
        [
            ([False, False], "Open the 2 cited in the editor"),
            ([True, True, True], "Open the 3 cited in the browser"),
            ([True, False], "Open the 2 cited"),
        ],
    )
    def test_the_label_of_the_cited_names_where_they_open(
        self, pages: list[bool], label: str
    ) -> None:
        assert open_cited_label(pages) == label

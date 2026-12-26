"""Test the credit of a source in the views of ``ish gui``.

The preview of Search, the source view, and the sources of an answer each
show it once, as a text. A source with none shows no such line.
"""

from pathlib import Path

import pytest
from nicegui.testing.user import User

from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.application.preview import Whole
from ish.interfaces.gui import app
from ish.interfaces.python.session import Reread
from tests.unit.interfaces.gui.test_app import (
    FakeSession,
    chunk,
    every_chunk,
    simulate,
    view_read,
)
from tests.unit.interfaces.gui.test_chat import citing, sent

# A text that a page must not read as HTML or as Markdown.
CREDIT = "Example <b>Wiki</b> *CC BY 4.0*"
LINE = f"Credit: {CREDIT}"
ALPHA = chunk("alpha").path


def credited(credit: str = CREDIT) -> FakeSession:
    session = FakeSession()
    session.credits = {ALPHA: credit}
    return session


def texts(user: User, marker: str) -> list[str]:
    """Return the text of each element of *marker* that shows."""
    try:
        found = user.find(marker=marker).elements
    except AssertionError:
        return []
    return [e.text for e in found]


class TestSearch:
    def test_the_preview_ends_with_the_credit_of_the_marked_result(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            assert texts(user, "credit") == [LINE]
            with user:
                view.select(1)
            assert texts(user, "credit") == []
            with user:
                view.select(0)
                view._show_preview(None)
            assert not view.credit.visible

        simulate(credited(), test, tmp_path)


class TestTheSourceView:
    def _run(self, session: FakeSession, tmp_path: Path, monkeypatch, body) -> None:
        copied: list[str] = []
        monkeypatch.setattr(
            app.Window, "copy", lambda _window, text, _done: copied.append(text)
        )
        session.whole = lambda _chunk: Whole("x = 1\ny = 2\nz = 3\n")  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            user.find(marker="view-copy").click()
            body(user, copied)

        simulate(session, test, tmp_path)

    def test_it_shows_the_credit_and_copy_lines_takes_it_along(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def body(user: User, copied: list[str]) -> None:
            assert texts(user, "view-credit") == [LINE]
            assert copied == [f"x = 1\ny = 2\n\n{LINE}\n"]

        self._run(credited(), tmp_path, monkeypatch, body)

    def test_a_source_with_none_shows_and_copies_the_lines_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def body(user: User, copied: list[str]) -> None:
            assert texts(user, "view-credit") == []
            assert copied == ["x = 1\ny = 2\n"]

        self._run(credited(""), tmp_path, monkeypatch, body)


class TestChat:
    def test_the_sources_of_an_answer_end_with_each_credit_once(
        self, tmp_path: Path
    ) -> None:
        session = credited()
        session.answer = citing(chunk("alpha"), chunk("beta", 5))

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            assert texts(user, "credit") == [LINE]
            # The reply leaves its list out, and Copy gives it.
            assert LINE not in window.chat_view.turns[0].reply.content
            assert window.chat_view.turns[0].answer.endswith(LINE)

        simulate(session, test, tmp_path)

    def test_a_kept_chat_shows_the_credit_that_it_kept(self, tmp_path: Path) -> None:
        text = f"# q\n\nIt [^1].\n\n## Sources\n\n[^1]: a.md:1-2\n\n{LINE}"
        source = StoredSource("/tree/a.md", 1, 2, "a")
        turn = StoredTurn("q", text, "It.", (source,))

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.chat_view.resume(StoredChat("c1", "/tree", 1.0, 2.0, (turn,)))
            assert texts(user, "credit") == [LINE]

        simulate(FakeSession(), test, tmp_path)

    def test_a_text_read_again_brings_a_credit_that_the_chat_did_not_keep(
        self, tmp_path: Path
    ) -> None:
        """A person can set a credit after the chat was kept."""
        source = StoredSource(str(ALPHA), 1, 2, "alpha")
        turns = tuple(
            StoredTurn(q, f"# {q}\n\nIt.", "It.", (source,)) for q in ("one", "two")
        )
        session = credited()
        session.rereads = {ALPHA: Reread("the text\n")}

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(StoredChat("c1", "/tree", 1.0, 2.0, turns))
            assert texts(user, "credit") == []
            for shown in view.turns:
                with user:
                    view.select_source(shown.number, 0)
                await user.should_see(marker="source-preview")
                assert texts(user, "credit") == [LINE]

        simulate(session, test, tmp_path)

"""Test the credit of a source in the preview of the picker and in the chat.

A credit is one dim line that stays in view at the end of the preview, and
one dim line below the sources of a reply. A source with none shows the
windows as they are without the option.
"""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest
from rich.segment import Segment
from textual import events
from textual.geometry import Offset
from textual.pilot import Pilot
from textual.selection import Selection
from textual.widgets import OptionList

from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.domain.chunk import Chunk
from ish.interfaces.places import Carried
from ish.interfaces.python.session import Reread
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.source import CREDIT_ROWS, SourcePane
from tests.unit.interfaces.tui.fakes import (
    WATCHDOG,
    FakeSession,
    Session,
    _ready,
    _until,
    ask,
    listed,
)

CREDIT = "Example Wiki, CC BY 4.0, https://example.com/license"


def rows(pane: SourcePane) -> list[str]:
    """Return each row of the pane as Textual draws it, with no space at its end."""
    return [pane.render_line(y).text.rstrip() for y in range(pane.size.height)]


def parts(pane: SourcePane, row: int) -> list[Segment]:
    return [s for s in pane.render_line(row) if s.text.strip()]


def page(tmp_path: Path, count: int) -> Chunk:
    """Return a chunk of a page of *count* lines."""
    file = tmp_path / "page.md"
    file.write_text("".join(f"line {n}\n" for n in range(1, count + 1)))
    return Chunk(file, "", "section", "markdown", "Page", 1, 1)


def picker(
    tmp_path: Path, credit: str, end: int = 1, count: int = 200
) -> tuple[IshApp, Path]:
    """Return the picker on a page of *count* lines, with a result to line *end*."""
    chunk = replace(page(tmp_path, count), end_line=end)
    session = FakeSession([chunk])
    session.credits = {chunk.path: credit}
    return IshApp(session, tmp_path), chunk.path


class TestThePreviewOfThePicker:
    def _drawn(self, tmp_path: Path, credit: str, *keys: str) -> list[str]:
        app, _path = picker(tmp_path, credit)
        drawn: list[str] = []

        async def body() -> None:
            async with app.run_test(size=(140, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press(*keys)
                await pilot.pause()
                pane = app.query_one("#preview-pane", SourcePane)
                drawn.extend(rows(pane))
                if credit:
                    (part,) = parts(pane, pane.size.height - 1)
                    assert part.style is not None and part.style.dim

        asyncio.run(body())
        return drawn

    def test_the_last_row_holds_the_credit_and_the_other_rows_stay(
        self, tmp_path: Path
    ) -> None:
        plain = self._drawn(tmp_path, "")
        shown = self._drawn(tmp_path, CREDIT)
        assert not any("Credit" in row for row in plain)
        assert shown == [*plain[:-1], f"Credit: {CREDIT}"]

    def test_it_stays_in_view_when_the_view_moves(self, tmp_path: Path) -> None:
        moved = self._drawn(tmp_path, CREDIT, "alt+j")
        assert not moved[0].endswith("line 1")
        assert moved[-1] == f"Credit: {CREDIT}"

    def test_a_long_credit_takes_a_few_rows_and_ends_cut(self, tmp_path: Path) -> None:
        shown = self._drawn(tmp_path, "word " * 100)
        first = next(n for n, row in enumerate(shown) if row.startswith("Credit: "))
        assert len(shown) - first == CREDIT_ROWS
        assert shown[-1].endswith("…")

    def _copied(
        self, tmp_path: Path, start: tuple[int, int], end: tuple[int, int]
    ) -> tuple[str | None, int]:
        """Drag between two cells, with rows from the end of the pane.

        Return the copied text, and the number of the line above the credit.
        """
        app, _path = picker(tmp_path, CREDIT, end=200)
        found: list[tuple[str | None, int]] = []

        async def body() -> None:
            async with app.run_test(size=(140, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.pause()
                pane = app.query_one("#preview-pane", SourcePane)
                left, top = pane.gutter.left, pane.gutter.top + pane.size.height
                await pilot.mouse_down(pane, offset=(start[0] + left, start[1] + top))
                await pilot.hover(pane, offset=(end[0] + left, end[1] + top))
                await pilot.mouse_up(pane, offset=(end[0] + left, end[1] + top))
                await pilot.pause()
                found.append((app.screen.get_selected_text(), pane.size.height - 1))

        asyncio.run(body())
        return found[0]

    def test_a_drag_on_to_the_credit_ends_at_the_line_above_it(
        self, tmp_path: Path
    ) -> None:
        """A drag copied the line of the file that the credit hides."""
        text, last = self._copied(tmp_path, (5, -3), (20, -1))
        assert text == f"line {last - 1}\nline {last}"

    def test_a_drag_from_the_credit_starts_at_the_line_above_it(
        self, tmp_path: Path
    ) -> None:
        text, last = self._copied(tmp_path, (20, -1), (5, -3))
        assert text == f"line {last - 1}\nline {last}"

    def test_a_drag_in_the_credit_copies_no_line_of_the_file(
        self, tmp_path: Path
    ) -> None:
        text, _last = self._copied(tmp_path, (5, -1), (20, -1))
        assert not text

    def test_a_selection_past_the_pane_ends_above_the_credit(
        self, tmp_path: Path
    ) -> None:
        app, _path = picker(tmp_path, CREDIT, end=200)

        async def body() -> None:
            async with app.run_test(size=(140, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.pause()
                pane = app.query_one("#preview-pane", SourcePane)
                last = pane.size.height - 1
                found = pane.get_selection(Selection(Offset(0, last - 1), None))
                assert found == (f"line {last}", "\n")

        asyncio.run(body())


async def seen_with(pilot: Pilot, pane: SourcePane, move: str) -> list[str]:
    """Move the view down until it stays, and return each row it showed."""
    seen, last = [], None
    while rows(pane) != last:
        last = rows(pane)
        seen.extend(last)
        if move == "wheel":
            await pilot._post_mouse_events([events.MouseScrollDown], pane)
        else:
            await pilot.press(move)
        await pilot.pause()
    return seen


class TestTheRowsThatShowText:
    """The credit covers rows of the pane, and hides no line for good."""

    LONG = "word " * 100

    @pytest.mark.parametrize("credit", [CREDIT, LONG], ids=["one row", "cut"])
    def test_the_wheel_ends_with_the_last_line_above_the_credit(
        self, tmp_path: Path, credit: str
    ) -> None:
        app, _path = picker(tmp_path, credit, end=40, count=40)

        async def body() -> None:
            async with app.run_test(size=(140, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.pause()
                pane = app.query_one("#preview-pane", SourcePane)
                await seen_with(pilot, pane, "wheel")
                above = pane.size.height - (1 if credit == CREDIT else CREDIT_ROWS)
                shown = rows(pane)
                assert shown[above - 1].endswith("line 40")
                assert shown[above].startswith("Credit: ")

        asyncio.run(body())

    @pytest.mark.parametrize(("move", "above"), [("wheel", 3), ("alt+j", 1)])
    def test_a_low_pane_shows_each_line_on_the_way_to_the_end(
        self, tmp_path: Path, move: str, above: int
    ) -> None:
        """Half of the pane was a step past the few rows above the credit."""
        app, _path = picker(tmp_path, self.LONG, end=40, count=40)

        async def body() -> None:
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane", SourcePane)
                pane.styles.height = CREDIT_ROWS + above + 2
                await _until(lambda: pane.size.height == CREDIT_ROWS + above)
                seen = await seen_with(pilot, pane, move)
                missed = [
                    n
                    for n in range(1, 41)
                    if not any(row.endswith(f"line {n}") for row in seen)
                ]
                assert missed == []

        asyncio.run(body())

    @pytest.mark.parametrize("height", [2, 3, 4])
    def test_a_low_pane_keeps_a_row_for_the_text(
        self, tmp_path: Path, height: int
    ) -> None:
        app, _path = picker(tmp_path, self.LONG, end=200)

        async def body() -> None:
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane", SourcePane)
                pane.styles.height = height + 2
                await _until(lambda: pane.size.height == height)
                shown = rows(pane)
                credit = [row for row in shown if "word" in row]
                assert len(credit) == min(CREDIT_ROWS, height - 1)
                assert shown[-len(credit)].startswith("Credit: ")
                assert shown[-1].endswith("…")
                assert "line " in shown[0]

        asyncio.run(body())

    def test_a_pane_of_one_row_shows_the_text(self, tmp_path: Path) -> None:
        app, _path = picker(tmp_path, CREDIT, end=200)

        async def body() -> None:
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane", SourcePane)
                pane.styles.height = 3
                await _until(lambda: pane.size.height == 1)
                assert [row.split()[-1] for row in rows(pane)] == ["1"]

        asyncio.run(body())

    @pytest.mark.parametrize("line", [100, 199, 200])
    @pytest.mark.parametrize("height", [24, 16, 14, 11])
    def test_the_first_line_of_a_result_shows_when_the_preview_opens(
        self, tmp_path: Path, line: int, height: int
    ) -> None:
        """Three lines of the file above it filled the rows above the credit."""
        chunk = replace(page(tmp_path, 200), start_line=line, end_line=200)
        session = FakeSession([chunk])
        session.credits = {chunk.path: self.LONG}
        app = IshApp(session, tmp_path)

        async def body() -> None:
            async with app.run_test(size=(80, height)) as pilot:
                await _ready(app, pilot)
                await pilot.pause()
                pane = app.query_one("#preview-pane", SourcePane)
                assert any(row.endswith(f"line {line}") for row in rows(pane))

        asyncio.run(body())

    def test_a_hidden_preview_opens_on_the_result(self, tmp_path: Path) -> None:
        """A hidden pane has no height, so the place waits for one.

        A view that the person moved stays where it is.
        """
        chunk = replace(page(tmp_path, 200), start_line=100, end_line=200)
        session = FakeSession([chunk])
        session.credits = {chunk.path: self.LONG}
        app = IshApp(session, tmp_path, carried=Carried(preview=False))

        async def body() -> None:
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane", SourcePane)
                assert pane.size.height == 0
                pane.styles.height = CREDIT_ROWS + 3
                await pilot.press("alt+p")
                await _until(lambda: pane.size.height == CREDIT_ROWS + 1)
                await _until(lambda: rows(pane)[0].endswith("line 100"))
                await pilot.press("alt+k")
                moved = rows(pane)[0]
                assert moved.endswith("line 99")
                await pilot.press("ctrl+t")
                pane.styles.height = CREDIT_ROWS + 4
                await _until(lambda: pane.size.height == CREDIT_ROWS + 2)
                assert rows(pane)[0] == moved

        asyncio.run(body())


class TestTheChat:
    def _session(self) -> Session:
        session = Session()
        session.credits = {WATCHDOG.path: CREDIT}
        return session

    def test_a_reply_ends_its_sources_with_the_credit(self) -> None:
        app = ChatApp(self._session())

        async def body() -> None:
            async with app.run_test(size=(140, 40)) as pilot:
                await ask(app, pilot, "first", 1)
                await ask(app, pilot, "second", 2)
                assert listed(app) == [
                    "first",
                    "[1] Watchdog docs/boot.md:1-3 doc",
                    f"Credit: {CREDIT}",
                    "second",
                    "[1] Watchdog docs/boot.md:1-3 doc",
                    f"Credit: {CREDIT}",
                ]
                # The keys of the list step over the line, as over a question.
                sources = app.query_one("#sources", OptionList)
                assert sources.highlighted == 4
                app.action_file(-1)
                assert sources.highlighted == 1
                app.action_aside(1)
                assert sources.highlighted == 4
                pane = app.query_one("#preview", SourcePane)
                assert rows(pane)[-1] == f"Credit: {CREDIT}"
                # yy copies the reply as the store keeps it.
                assert app._answer.endswith(f"\n\nCredit: {CREDIT}")
                # A retry takes the line of the turn that it replaces.
                await ask(app, pilot, "/retry", 2)
                assert listed(app).count(f"Credit: {CREDIT}") == 2

        asyncio.run(body())

    def test_a_kept_chat_shows_the_credit_that_it_kept(self) -> None:
        """A kept chat asks no server and no package for the credit of a reply."""
        session = self._session()
        text = f"# why?\n\nIt resets [^1].\n\n## Sources\n\n[^1]: a\n\nCredit: {CREDIT}"
        source = StoredSource("/tree/a.md", 1, 1, "A")
        turn = StoredTurn("why?", text, "It resets.", (source,))
        session.rereads[Path("/tree/a.md")] = Reread("line\n", path=Path("/tree/a.md"))
        app = ChatApp(session)

        async def body() -> None:
            async with app.run_test(size=(140, 40)):
                await app.go_on(StoredChat("c1", "/tree", 1.0, 2.0, (turn,)))
                assert listed(app)[-1] == f"Credit: {CREDIT}"
                pane = app.query_one("#preview", SourcePane)
                await _until(lambda: rows(pane)[0].endswith("line"))
                assert not any("Credit" in row for row in rows(pane))

        asyncio.run(body())

    def test_a_kept_source_shows_the_credit_only_with_its_text(self) -> None:
        """No text shows for a source that does not read, so no credit does."""
        session = self._session()
        gone, held = Path("/tree/gone.md"), Path("/tree/a.md")
        session.credits = {gone: CREDIT, held: CREDIT}
        session.rereads[held] = Reread("line\n", path=held)
        sources = (
            StoredSource(str(gone), 1, 1, "Gone"),
            StoredSource(str(held), 1, 1, "A"),
        )
        turn = StoredTurn("why?", "# why?\n\nIt resets.", "It resets.", sources)
        app = ChatApp(session)

        async def body() -> None:
            async with app.run_test(size=(140, 40)):
                await app.go_on(StoredChat("c1", "/tree", 1.0, 2.0, (turn,)))
                pane = app.query_one("#preview", SourcePane)
                listing = app.query_one("#sources", OptionList)
                await _until(lambda: "is gone" in rows(pane)[0])
                assert not any("Credit" in row for row in rows(pane))
                listing.highlighted = 2
                await _until(lambda: rows(pane)[0].endswith("line"))
                assert rows(pane)[-1] == f"Credit: {CREDIT}"
                # A source that is read again has no text to show yet.
                (chunk,) = (c for c in app._kept if c.path == held)
                app._kept[chunk] = None
                app._reading.add(chunk)
                app.show_source(chunk)
                assert not any("Credit" in row for row in rows(pane))

        asyncio.run(body())

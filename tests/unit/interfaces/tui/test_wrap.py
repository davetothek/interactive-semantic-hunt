"""Test how a long line of a document wraps in the preview of the picker and the chat.

A document can hold a paragraph on one line. A row of the screen is then no
line of the file, so these tests count rows: the numbers, the marks, the view, and the
selection.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from rich.cells import cell_len
from textual import events
from textual.css.styles import Styles
from textual.geometry import Offset
from textual.pilot import Pilot
from textual.selection import SELECT_ALL, Selection
from textual.style import Style
from textual.visual import RenderOptions
from textual.widgets import Input

from ish.interfaces.results import WRAP_COLUMNS
from ish.interfaces.tui import source as source_module
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.source import Source, SourcePane, row_starts
from tests.unit.interfaces.tui.fakes import (
    WATCHDOG,
    FakeSession,
    Session,
    _ready,
    _until,
    ask,
    chunk,
)

MANUAL = (
    "# Chuck\n\nTurn the lathe off and wait until the spindle stands still.\nOil it.\n"
)
# The manual at 24 cells: a number, a gap of two cells, and 21 cells of text.
ROWS = [
    "1  # Chuck",
    "2",
    "3  Turn the lathe off",
    "   and wait until the",
    "   spindle stands still.",
    "4  Oil it.",
]


def document(
    code: str = MANUAL, first: int = 1, marked: range = range(0), **options
) -> Source:
    return Source(code, "markdown", "gruvbox-dark", first, marked, wrap=True, **options)


def between(start: tuple[int, int], end: tuple[int, int]) -> Selection:
    return Selection(Offset(*start), Offset(*end))


def plain(shown: Source, width: int) -> list[str]:
    """Return each row in view, with no space at its end."""
    return [row.rstrip() for row in shown.plain(width)]


def drawn(shown: Source, width: int, height: int | None = None) -> list[str]:
    """Return each row of *shown* as Textual draws it, with no space at its end."""
    options = RenderOptions(lambda _style: Style(), Styles())
    strips = shown.render_strips(width, height, Style(), options)
    return [strip.text.rstrip() for strip in strips]


def pieces(text: str, width: int) -> list[str]:
    """Return *text* divided where its rows start."""
    starts = row_starts(text, width)
    return [
        text[start:end]
        for start, end in zip(starts, [*starts[1:], len(text)], strict=True)
    ]


class TestWhereARowStarts:
    @pytest.mark.parametrize(
        ("text", "width", "expected"),
        [
            pytest.param("", 5, [""], id="an-empty-line"),
            pytest.param("one two", 7, ["one two"], id="a-line-that-fits"),
            pytest.param("one two", 6, ["one ", "two"], id="at-a-space"),
            pytest.param("one two  ", 7, ["one two  "], id="spaces-hang"),
            pytest.param("  one two", 5, ["  one ", "two"], id="an-indent-stays"),
            pytest.param("abcdefgh", 3, ["abc", "def", "gh"], id="a-long-word"),
            pytest.param("a bcdef g", 3, ["a ", "bcd", "ef ", "g"], id="then-a-word"),
            pytest.param("abcd ef", 2, ["ab", "cd ", "ef"], id="a-word-that-fills"),
            pytest.param("日本語", 5, ["日本", "語"], id="wide-characters"),
            pytest.param("日本 語", 4, ["日本 ", "語"], id="wide-words"),
            pytest.param("日本", 1, ["日", "本"], id="wider-than-the-row"),
            pytest.param("e\u0301e\u0301e", 2, ["e\u0301e\u0301", "e"], id="accents"),
            pytest.param(
                "5\u00a0mm hex", 6, ["5\u00a0mm ", "hex"], id="no-break-space"
            ),
            pytest.param("a 5\u00a0mm", 4, ["a ", "5\u00a0mm"], id="held-together"),
        ],
    )
    def test_at_the_start_of_a_word(
        self, text: str, width: int, expected: list[str]
    ) -> None:
        assert pieces(text, width) == expected

    @pytest.mark.parametrize("width", [1, 2, 3, 7, 20, 100])
    def test_no_character_is_lost_and_no_row_is_too_wide(self, width: int) -> None:
        text = "Hold the chuck, 日本語 and\u00a0turn https://workshop.example/cam  now "
        rows = pieces(text, width)
        assert "".join(rows) == text
        assert all(rows)
        widest = max(2, width) if width == 1 else width
        assert all(cell_len(row.rstrip(" ")) <= widest for row in rows)


class TestTheRowsOfADocument:
    def test_a_long_line_wraps_beside_its_number(self) -> None:
        assert plain(document(), 24) == ROWS

    def test_a_line_of_code_ends_in_an_ellipsis(self) -> None:
        shown = Source(MANUAL, "python", "gruvbox-dark", 1, range(0))
        assert plain(shown, 24)[2] == "3  Turn the lathe off a…"
        assert len(plain(shown, 24)) == 4

    def test_the_rows_of_a_draw_are_those_of_the_text(self) -> None:
        assert drawn(document(), 24) == ROWS
        assert drawn(document(), 24, 4) == ROWS[:4]

    def test_the_text_is_at_most_100_cells_wide(self) -> None:
        shown = document("word " * 60)
        assert WRAP_COLUMNS == 100
        for width in (103, 104, 200):
            assert [len(row) for row in shown.plain(width)] == [103, 103, 103]

    def test_the_height_is_the_count_of_the_rows(self) -> None:
        assert document().get_height({}, 24) == 6
        assert document(top=2).stepped(1, 24).get_height({}, 24) == 3
        assert document().get_height({}, 80) == 4

    def test_the_numbers_keep_one_column(self) -> None:
        shown = document("one two\nthree four\n", first=99)
        assert plain(shown, 11) == [" 99  one", "     two", "100  three", "     four"]

    def test_a_tab_fills_its_cells(self) -> None:
        assert plain(document("a\tbolt and\tnut\n"), 14) == [
            "1  a   bolt",
            "   and    nut",
        ]

    def test_a_wide_character_wraps_by_its_cells(self) -> None:
        assert plain(document("日本語日本語\n"), 8) == ["1  日本", "   語日", "   本語"]

    def test_a_word_wider_than_the_pane_goes_on_below(self) -> None:
        shown = document("- workshop.example\n")
        assert plain(shown, 11) == ["1  -", "   workshop", "   .example"]

    @pytest.mark.parametrize("width", [0, 1, 2, 3])
    def test_a_pane_with_no_room_for_text_keeps_a_row_for_each_line(
        self, width: int
    ) -> None:
        rows = plain(document(), width)
        assert len(rows) == 4
        assert all(len(row) <= width for row in rows)

    def test_a_pane_with_one_cell_of_text_shows_each_character(self) -> None:
        assert plain(document("ab c\n日\n"), 4) == ["1  a", "   b", "   c", "2  …"]


def style_of(shown: Source, row: int, width: int = 24) -> str:
    """Return the style of the number of *row*, or of the gap in its place."""
    return str(list(shown._rows_of(width))[row].spans[0].style)


class TestTheMarks:
    """A number is bold in a line of the result, and in the accent for a hit."""

    def test_a_mark_is_on_the_number_of_the_line_alone(self) -> None:
        shown = document(marked=range(3, 5), lit={3})
        assert shown.lit_lines() == [3]
        assert style_of(shown, 1) == "$line-number"
        assert style_of(shown, 2) == "bold $line-number-hit"
        assert style_of(shown, 5) == "bold $text"

    def test_a_mark_adds_no_character(self) -> None:
        assert plain(document(marked=range(3, 5), lit={3}), 24) == ROWS

    def test_each_row_keeps_the_colors_of_the_line(self) -> None:
        shown = document("Hold the **heavy chuck** now\n")
        bold = [
            [
                row.plain[span.start : span.end]
                for span in row.spans
                if getattr(span.style, "bold", False)
            ]
            for row in shown._rows_of(14)
        ]
        assert ["".join(parts).strip() for parts in bold] == ["", "**heavy", "chuck**"]

    @pytest.mark.parametrize("width", [8, 14, 30])
    def test_the_rows_hold_the_styles_of_the_line(self, width: int) -> None:
        shown = document("Hold *the* **heavy chuck** with `both` hands, [see](a.md)\n")
        (line,) = shown._lines
        starts = row_starts(line.plain, width - 3)
        for part, row in enumerate(line.divide(starts[1:])):
            text = shown._text((0, part), width)
            assert text.plain == row.plain[: len(text.plain)]
            assert [tuple(span) for span in text.spans] == [
                (span.start, min(span.end, len(text.plain)), span.style)
                for span in row.spans
                if span.start < len(text.plain)
            ]


class TestTheView:
    """The view moves by rows of the screen, and starts inside a line."""

    def test_a_step_down_moves_one_row(self) -> None:
        for step in range(6):
            assert plain(document().stepped(step, 24), 24) == ROWS[step:]

    def test_a_step_up_comes_back(self) -> None:
        low = document().stepped(5, 24)
        for step in range(6):
            assert plain(low.stepped(-step, 24), 24) == ROWS[5 - step :]

    def test_a_step_stops_at_each_end(self) -> None:
        assert plain(document().stepped(99, 24), 24) == ROWS[-1:]
        assert plain(document().stepped(-1, 24), 24) == ROWS
        long = document("one two three four\n").stepped(99, 9)
        assert plain(long, 9) == ["   four"]

    def test_the_wheel_stops_when_the_last_row_shows(self) -> None:
        shown = document()
        assert plain(shown.turned(1, 4, 24), 24) == ROWS[1:]
        assert plain(shown.turned(9, 4, 24), 24) == ROWS[2:]
        assert plain(shown.turned(3, 9, 24), 24) == ROWS
        assert plain(shown.turned(-3, 4, 24), 24) == ROWS

    def test_the_wheel_keeps_a_view_that_the_keys_moved_further_down(self) -> None:
        low = document().stepped(5, 24)
        assert plain(low.turned(3, 4, 24), 24) == ROWS[5:]
        assert plain(low.turned(-1, 4, 24), 24) == ROWS[4:]

    def test_a_view_starts_with_the_same_words_at_another_width(self) -> None:
        shown = document().stepped(4, 24)
        assert plain(shown, 24)[0] == "   spindle stands still."
        assert plain(shown, 40)[0].endswith("spindle stands still.")
        assert plain(shown, 12)[0] == "   spindle"
        assert plain(shown, 24)[0] == "   spindle stands still."

    def test_the_result_shows_when_long_lines_stand_above_it(self) -> None:
        above = "Read this page before you use the lathe. " * 5
        code = f"{above}\n{above}\n{above}\n## Chuck\n{above}\n{above}\n"
        shown = document(code, marked=range(4, 6)).opened(8, 40)
        rows = plain(shown, 40)[:8]
        # The lines above the result take a quarter of the pane.
        assert rows[2] == "4  ## Chuck"
        assert rows[3].startswith("5  Read this page")

    def test_a_text_that_fits_opens_at_its_first_line(self) -> None:
        shown = document("a\nb\nc\nd\ne\n", marked=range(4, 5))
        assert shown.opened(5, 40).start == (0, 0)
        assert shown.opened(4, 40).start == (1, 0)

    def test_a_line_of_code_opens_with_all_the_lines_above_it(self) -> None:
        code = "a = 1\n" * 20
        shown = Source(code, "python", "gruvbox-dark", 1, range(4, 20))
        assert shown.opened(4, 40).start == (0, 0)
        assert shown.opened(3, 40).start == (1, 0)

    def test_a_text_with_no_mark_opens_at_its_first_line(self) -> None:
        assert document().opened(2, 24).start == (0, 0)


class TestTheTextOfASelection:
    """A copy gives the text of the file: no number, and no line break of a wrap."""

    TEXT = "Turn the lathe off and wait until the spindle stands still."

    def test_the_whole_text(self) -> None:
        assert document().text_of(SELECT_ALL, 24) == MANUAL.rstrip("\n")

    @pytest.mark.parametrize(
        ("start", "end", "text"),
        [
            pytest.param((3, 2), (7, 2), "Turn", id="in-the-first-row"),
            pytest.param((3, 3), (6, 3), "and", id="in-the-second-row"),
            pytest.param((17, 2), (6, 3), " off and", id="over-a-wrap"),
            pytest.param((0, 3), (6, 3), "and", id="from-the-gap-of-the-number"),
            pytest.param((8, 2), (2, 3), "the lathe off ", id="to-the-gap"),
            pytest.param((8, 2), (40, 2), "the lathe off ", id="right-of-a-row"),
            pytest.param((40, 2), (6, 3), "and", id="from-the-right-of-a-row"),
            pytest.param((11, 4), (10, 5), "stands still.\nOil it.", id="two-lines"),
            pytest.param((4, 0), (3, 2), " Chuck\n\n", id="an-empty-line"),
            pytest.param((3, 5), (3, 9), "Oil it.", id="below-the-text"),
            pytest.param((3, 8), (3, 9), "", id="all-below-the-text"),
        ],
    )
    def test_the_text_under_the_cells(
        self, start: tuple[int, int], end: tuple[int, int], text: str
    ) -> None:
        assert document().text_of(between(start, end), 24) == text

    def test_a_row_above_the_view_is_below_zero(self) -> None:
        shown = document().stepped(4, 24)
        assert shown.text_of(between((3, -1), (10, 0)), 24) == (
            "and wait until the spindle"
        )

    def test_a_row_above_the_text_starts_at_the_text(self) -> None:
        assert document().text_of(between((5, -3), (4, 0)), 24) == "#"

    def test_a_long_word_keeps_its_characters(self) -> None:
        shown = document("abcdefgh\n")
        assert plain(shown, 6) == ["1  abc", "   def", "   gh"]
        assert shown.text_of(between((5, 0), (4, 1)), 6) == "cd"
        assert shown.text_of(between((3, 0), (9, 0)), 6) == "abc"

    def test_a_tab_stays_a_tab(self) -> None:
        shown = document("a\tbolt and\tnut\n")
        assert shown.text_of(SELECT_ALL, 14) == "a\tbolt and\tnut"
        assert shown.text_of(between((3, 1), (13, 1)), 14) == "and\tnut"

    def test_a_wide_character_is_one_character(self) -> None:
        shown = document("日本語日本語\n")
        assert shown.text_of(between((4, 0), (4, 1)), 8) == "本語"

    @pytest.mark.parametrize(("old", "new"), [(24, 40), (24, 12), (12, 24), (24, 3)])
    @pytest.mark.parametrize("ends", [((8, 2), (6, 4)), ((3, 3), (99, 3))])
    def test_it_stays_on_its_text_at_another_width(
        self, ends: tuple[tuple[int, int], tuple[int, int]], old: int, new: int
    ) -> None:
        shown = document()
        selection = between(*ends)
        text = shown.text_of(selection, old)
        kept = shown.refit(selection, old, new)
        assert shown.text_of(kept, new) == text
        assert shown.text_of(shown.refit(kept, new, old), old) == text

    @pytest.mark.parametrize(
        ("line", "ends", "new", "text"),
        [
            ("Turn the lathe off and wait", (0, 14), 17, "Turn the lathe"),
            ("Turn\toff", (4, 11), 8, "\toff"),
        ],
    )
    def test_the_space_at_a_wrap_stays_as_it_was_selected(
        self, line: str, ends: tuple[int, int], new: int, text: str
    ) -> None:
        shown = document(f"{line}\n")
        margin = 3
        selection = between((ends[0] + margin, 0), (ends[1] + margin, 0))
        assert shown.text_of(selection, 40) == text
        kept = shown.refit(selection, 40, new)
        assert shown.text_of(kept, new) == text
        assert shown.text_of(shown.refit(kept, new, 40), 40) == text

    def test_an_end_with_no_place_keeps_none(self) -> None:
        start = Selection(Offset(3, 3), None)
        assert document().refit(start, 24, 80) == Selection(Offset(22, 2), None)
        end = Selection(None, Offset(6, 3))
        assert document().refit(end, 24, 80) == Selection(None, Offset(25, 2))

    def test_a_move_counts_rows(self) -> None:
        low = document().stepped(5, 24)
        assert document().moved(low, 24) == 5
        assert low.moved(document(), 24) == -5
        assert document().moved(document().stepped(3, 24), 24) == 3


class TestALongDocumentDrawsTheRowsInView:
    def test_a_draw_wraps_no_line_below_the_view(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wrapped: list[str] = []

        def counted(text: str, width: int) -> Sequence[int]:
            wrapped.append(text)
            return row_starts(text, width)

        monkeypatch.setattr(source_module, "row_starts", counted)
        line = "Turn the lathe off and wait until the spindle stands still."
        shown = document(f"{line}\n" * 5000)
        assert len(drawn(shown, 24, 8)) == 8
        # A number of four digits leaves 18 cells, so each line takes four rows.
        assert len(wrapped) == 2
        # The same rows again, and the rows of a step, wrap no line twice.
        drawn(shown, 24, 8)
        drawn(shown.stepped(3, 24), 24, 8)
        assert len(wrapped) == 3
        # A new width wraps the lines in view again.
        drawn(shown, 30, 8)
        assert len(wrapped) == 6

    def test_a_line_of_code_below_the_view_is_not_drawn(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown = Source("a = 1\n" * 5000, "python", "gruvbox-dark", 1, range(0))
        cut: list[int] = []
        line = Source._line

        def counted(self, number: int, *rest, **options):
            cut.append(number)
            return line(self, number, *rest, **options)

        monkeypatch.setattr(Source, "_line", counted)
        assert len(drawn(shown, 24, 8)) == 8
        assert cut == list(range(1, 9))


# A page of a manual whose paragraphs each stand on one line.
PARAGRAPH = (
    "Put a board across the ways, so that a chuck that falls does not damage them. "
    "Hold the chuck with one hand and open the cam locks a quarter of a turn. "
    "Lift the chuck off the spindle nose and clean both faces with a dry cloth."
)


@dataclass
class Window:
    """A window that shows one source."""

    app: IshApp | ChatApp
    pilot: Pilot
    pane: SourcePane

    @property
    def shown(self) -> Source:
        assert isinstance(self.pane.content, Source)
        return self.pane.content

    def rows(self) -> list[str]:
        """Return each row of the pane as Textual draws it."""
        return [
            self.pane.render_line(y).text.rstrip() for y in range(self.pane.size.height)
        ]

    async def drag(self, start: tuple[int, int], end: tuple[int, int]) -> str | None:
        """Drag from one cell of the text to another, and return the selected text."""
        left, top = self.pane.gutter.left, self.pane.gutter.top
        await self.pilot.mouse_down(self.pane, offset=(start[0] + left, start[1] + top))
        last = (end[0] + left, end[1] + top)
        await self.pilot.hover(self.pane, offset=last)
        await self.pilot.mouse_up(self.pane, offset=last)
        await self.pilot.pause()
        return self.app.screen.get_selected_text()

    async def width(self, columns: int) -> None:
        """Give the pane *columns* cells of text."""
        self.pane.styles.width = columns + self.pane.gutter.width
        await _until(lambda: self.pane.size.width == columns)
        await self.pilot.pause()


def page(folder: Path, count: int = 6, name: str = "lathe.md") -> Path:
    path = folder / name
    path.write_text(f"## Chuck\n\n{f'{PARAGRAPH}{chr(10)}' * count}", encoding="utf-8")
    return path


@asynccontextmanager
async def picker(
    path: Path,
    first: int = 1,
    last: int = 3,
    size: tuple[int, int] = (80, 30),
    **fields,
) -> AsyncIterator[Window]:
    """Open the picker on the lines *first* to *last* of the file at *path*."""
    found = replace(
        chunk("chuck", "markdown"),
        path=path,
        text="",
        start_line=first,
        end_line=last,
        **fields,
    )
    app = IshApp(FakeSession([found, replace(found, symbol="other")]), path.parent)
    async with app.run_test(size=size) as pilot:
        await _ready(app, pilot)
        await pilot.pause()
        yield Window(app, pilot, app.query_one("#preview-pane", SourcePane))


@asynccontextmanager
async def chat(path: Path, width: int, **fields) -> AsyncIterator[Window]:
    """Open the chat with one answer, and show its source."""
    app = ChatApp(Session(replace(WATCHDOG, path=path, **fields)))
    async with app.run_test(size=(width, 40)) as pilot:
        await ask(app, pilot, "how do I lift it?", 1)
        if width < 120:
            await pilot.press("ctrl+s")
        await pilot.pause()
        yield Window(app, pilot, app.query_one("#preview", SourcePane))


class TestTheWindows:
    def test_the_picker_wraps_a_document(self, tmp_path: Path) -> None:
        async def body():
            async with picker(page(tmp_path)) as window:
                rows = window.rows()
                assert not any("…" in row for row in rows)
                assert rows[2].startswith("3  Put a board across the ways")
                assert rows[3].startswith("   ") and rows[3][3] != " "
                assert " ".join(row[3:] for row in rows[2:6]).startswith(PARAGRAPH)

        asyncio.run(body())

    def test_the_picker_cuts_a_line_of_code(self, tmp_path: Path) -> None:
        async def body():
            path = page(tmp_path, name="lathe.py")
            async with picker(path, language="python") as window:
                assert window.rows()[2].endswith("…")

        asyncio.run(body())

    @pytest.mark.parametrize("width", [90, 140])
    @pytest.mark.parametrize("wraps", [True, False])
    def test_the_chat_asks_the_same_rule(
        self, tmp_path: Path, width: int, wraps: bool
    ) -> None:
        async def body():
            language = "markdown" if wraps else "python"
            async with chat(page(tmp_path), width, language=language) as window:
                assert ("…" not in window.rows()[2]) is wraps

        kind = Session.kind_of
        Session.kind_of = lambda _self, _chunk: "test"  # type: ignore[method-assign]
        try:
            asyncio.run(body())
        finally:
            Session.kind_of = kind  # type: ignore[method-assign]

    def test_the_keys_and_the_wheel_move_rows(self, tmp_path: Path) -> None:
        async def body():
            async with picker(page(tmp_path), last=8) as window:
                before = window.rows()
                half = len(before) // 2
                await window.pilot.press("alt+j")
                await window.pilot.pause()
                assert window.rows()[: len(before) - half] == before[half:]
                await window.pilot.press("alt+k")
                await window.pilot._post_mouse_events(
                    [events.MouseScrollDown], window.pane
                )
                await window.pilot.pause()
                assert window.rows()[: len(before) - 3] == before[3:]
                for _ in range(20):
                    await window.pilot._post_mouse_events(
                        [events.MouseScrollDown], window.pane
                    )
                await window.pilot.pause()
                assert (
                    window.rows()[-1] == window.shown.plain(window.pane.size.width)[-1]
                )

        asyncio.run(body())

    def test_a_view_inside_a_line_stays_with_a_new_theme(self, tmp_path: Path) -> None:
        async def body():
            async with picker(page(tmp_path), last=8) as window:
                await window.pilot._post_mouse_events(
                    [events.MouseScrollDown], window.pane
                )
                await window.pilot.pause()
                before = window.rows()
                assert before[0].startswith("   ")
                await window.pilot.press("ctrl+t")
                await window.pilot.pause()
                assert window.rows() == before
                # Another result starts at its first line.
                window.app.query_one(Input).value = "other"
                await _until(lambda: window.rows()[0].startswith("1"))

        asyncio.run(body())

    def test_the_result_is_in_view_when_the_pane_gets_narrow(
        self, tmp_path: Path
    ) -> None:
        async def body():
            async with picker(page(tmp_path, 9), first=6, last=8) as window:
                for columns in (76, 30, 12, 60):
                    await window.width(columns)
                    assert any(row.startswith(" 6  ") for row in window.rows())

        asyncio.run(body())

    def test_a_drag_over_a_wrap_copies_the_text_of_the_file(
        self, tmp_path: Path
    ) -> None:
        async def body():
            async with picker(page(tmp_path)) as window:
                await window.width(40)
                rows = window.rows()
                taken = await window.drag((7, 2), (8, 4))
                # The words of the rows, with the space of each wrap.
                assert taken == f"{rows[2][7:]} {rows[3][3:]} {rows[4][3:9]}"
                assert taken in PARAGRAPH

        asyncio.run(body())

    def test_a_selection_stays_on_its_text_after_a_resize_and_a_step(
        self, tmp_path: Path
    ) -> None:
        async def body():
            async with picker(page(tmp_path)) as window:
                await window.width(40)
                taken = await window.drag((7, 2), (8, 4))
                for columns in (60, 24, 3, 40):
                    await window.width(columns)
                    assert window.app.screen.get_selected_text() == taken
                await window.pilot.press("alt+j")
                await window.pilot.pause()
                assert window.app.screen.get_selected_text() == taken

        asyncio.run(body())

    @pytest.mark.parametrize("name", ["lathe.md", "lathe.py"])
    def test_a_copy_of_a_hidden_preview_gives_the_selected_text(
        self, tmp_path: Path, name: str
    ) -> None:
        async def run() -> None:
            async with picker(page(tmp_path, name=name)) as window:
                taken = await window.drag((7, 2), (8, 4))
                assert taken
                for _press in range(2):
                    await window.pilot.press("alt+p")
                    assert window.app.screen.get_selected_text() == taken
                    await window.pilot.pause()
                    assert window.app.screen.get_selected_text() == taken

        asyncio.run(run())

    @pytest.mark.parametrize("name", ["lathe.md", "lathe.py"])
    def test_a_selection_past_the_pane_stays_on_its_text(
        self, tmp_path: Path, name: str
    ) -> None:
        """A selection with no end reaches the end of the view, at each width."""

        async def body():
            language = "markdown" if name.endswith("md") else "python"
            path = page(tmp_path, 40, name=name)
            async with picker(path, last=30, language=language) as window:
                await window.width(40)
                window.app.screen.selections = {
                    window.pane: Selection(Offset(8, 2), None)
                }
                taken = window.app.screen.get_selected_text()
                assert taken is not None and taken.startswith("a board")
                for columns in (24, 60, 40):
                    await window.width(columns)
                    assert window.app.screen.get_selected_text() == taken

        asyncio.run(body())

    def test_the_highlight_covers_the_selected_cells(self, tmp_path: Path) -> None:
        async def body():
            async with picker(page(tmp_path)) as window:
                await window.width(40)

                def backs() -> list[list[str]]:
                    return [
                        [
                            str(part.style.bgcolor)
                            for part in window.pane.render_line(row)
                            if part.style is not None
                            for _cell in range(part.cell_length)
                        ]
                        for row in range(2, 6)
                    ]

                before = backs()
                await window.drag((7, 2), (8, 4))
                changed = [
                    [
                        x
                        for x, pair in enumerate(zip(*rows, strict=False))
                        if len({*pair}) > 1
                    ]
                    for rows in zip(before, backs(), strict=True)
                ]
                rows = window.rows()
                # The space at a wrap is selected too when it has a cell.
                assert changed[0][:1] == [7] and changed[0][-1] >= len(rows[2]) - 1
                assert changed[1][0] == 3 and changed[1][-1] >= len(rows[3]) - 1
                assert changed[2] == list(range(3, 9))
                assert changed[3] == []

        asyncio.run(body())

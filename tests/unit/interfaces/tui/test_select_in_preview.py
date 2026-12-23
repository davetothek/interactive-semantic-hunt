"""Test the selection of a part of the source preview, in the picker and the chat.

Each line of the source is a content of its own, which counts its rows
from 0. ``TestASelectionTakesTheTextUnderTheMouse`` pins that a drag marks
and gives the text under the mouse, and not the same columns of every line.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from textual.geometry import Offset
from textual.pilot import Pilot
from textual.selection import SELECT_ALL, Selection
from textual.theme import BUILTIN_THEMES
from textual.widget import Widget

from ish.interfaces.palettes import contrast
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.source import Source, SourcePane
from ish.interfaces.tui.theme import THEMES
from tests.unit.interfaces.tui.fakes import (
    WATCHDOG,
    FakeSession,
    Session,
    _ready,
    ask,
    chunk,
)

# The cells left of the text and the rows above it: the border and the padding.
FRAME = (2, 1)
CODE = 'def one():\n\treturn 1\n\nx = "日本語" + y\nlast = 1\n'


def run(coro):
    """Run one async body. The suite has no asyncio plugin."""
    return asyncio.run(coro)


def between(start: tuple[int, int], end: tuple[int, int]) -> Selection:
    return Selection(Offset(*start), Offset(*end))


@dataclass
class Window:
    """A window that shows one source, and what it copied."""

    app: IshApp | ChatApp
    pilot: Pilot
    pane: SourcePane
    copied: list[str] = field(default_factory=list)

    async def drag(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
        to: Widget | None = None,
    ) -> str | None:
        """Drag from one cell of the text to another, and return the selected text.

        With *to*, the drag ends on the cell *end* of that widget.
        """
        left, top = FRAME
        first = (start[0] + left, start[1] + top)
        last = (end[0] + left, end[1] + top) if to is None else end
        target = self.pane if to is None else to
        await self.pilot.mouse_down(self.pane, offset=first)
        await self.pilot.hover(target, offset=last)
        await self.pilot.mouse_up(target, offset=last)
        await self.pilot.pause()
        return self.app.screen.get_selected_text()

    async def press(self, *keys: str) -> str | None:
        await self.pilot.press(*keys)
        await self.pilot.pause()
        return self.app.screen.get_selected_text()

    def colors(self, row: int) -> list[tuple[str, str]]:
        """Return the color and the background of each cell of the text at *row*."""
        cells: list[tuple[str, str]] = []
        for part in self.pane.render_line(row):
            assert part.style is not None
            color, background = part.style.color, part.style.bgcolor
            pair = (color.name if color else "", background.name if background else "")
            cells += [pair] * part.cell_length
        return cells


@asynccontextmanager
async def picker(
    folder: Path, code: str = CODE, *, end: int = 5
) -> AsyncIterator[Window]:
    """Open the picker on a file of *code*, with a result to line *end*."""
    path = folder / "a.py"
    path.write_text(code, encoding="utf-8")
    found = replace(chunk("one"), path=path, text="", start_line=1, end_line=end)
    app = IshApp(FakeSession([found]), Path("."))
    async with app.run_test(size=(80, 30)) as pilot:
        await _ready(app, pilot)
        await pilot.pause()
        window = Window(app, pilot, app.query_one("#preview-pane", SourcePane))
        app.copy_to_clipboard = window.copied.append  # type: ignore[method-assign]
        yield window


@asynccontextmanager
async def chat(folder: Path, width: int) -> AsyncIterator[Window]:
    """Open the chat with one answer, and show its source."""
    path = folder / "boot.md"
    path.write_text("# Watchdog\n\nIt resets the board.\n", encoding="utf-8")
    app = ChatApp(Session(replace(WATCHDOG, path=path)))
    async with app.run_test(size=(width, 40)) as pilot:
        await ask(app, pilot, "what resets?", 1)
        if width < 120:
            await pilot.press("ctrl+s")
        await pilot.pause()
        window = Window(app, pilot, app.query_one("#preview", SourcePane))
        app.copy_to_clipboard = window.copied.append  # type: ignore[method-assign]
        yield window


class TestASelectionTakesTheTextUnderTheMouse:
    """A drag marks the cells from its start to its end, and no others."""

    def test_the_rows_between_the_ends_are_marked(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path, "aaaa\nbbbb\ncccc\ndddd\n", end=1) as window:
                before = [window.colors(row) for row in range(4)]
                text = await window.drag((5, 1), (4, 2))
                after = [window.colors(row) for row in range(4)]
                changed = [
                    [
                        x
                        for x, pair in enumerate(zip(*rows, strict=True))
                        if len({*pair}) > 1
                    ]
                    for rows in zip(before, after, strict=True)
                ]
                return text, changed

        text, changed = run(body())
        # The text starts in column 3, after the number and its gap.
        assert text == "bb\ncc"
        assert changed == [[], [5, 6], [3, 4], []]

    @pytest.mark.parametrize(
        ("start", "end", "text"),
        [
            pytest.param((3, 0), (5, 0), "def", id="forward"),
            pytest.param((5, 0), (3, 0), "def", id="backward"),
            pytest.param((7, 0), (4, 1), "one():\n\t", id="over-two-lines"),
            pytest.param((0, 0), (0, 1), "def one():", id="in-the-numbers"),
            pytest.param((5, 1), (12, 1), "\treturn", id="from-inside-a-tab"),
            pytest.param((8, 3), (12, 3), "日本語", id="wide-characters"),
            pytest.param((30, 0), (40, 1), "\n\treturn 1", id="right-of-the-text"),
        ],
    )
    def test_the_text_is_that_of_the_file(
        self, tmp_path: Path, start: tuple[int, int], end: tuple[int, int], text: str
    ) -> None:
        async def body():
            async with picker(tmp_path) as window:
                return await window.drag(start, end)

        assert run(body()) == text

    def test_a_double_click_selects_the_whole_text(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                await window.pilot.double_click(window.pane, offset=(8, 1))
                await window.pilot.pause()
                return window.app.screen.get_selected_text()

        assert run(body()) == CODE.rstrip("\n")

    def test_a_click_ends_the_selection(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                await window.drag((3, 0), (5, 0))
                await window.pilot.click(window.pane, offset=(8, 1))
                await window.pilot.pause()
                return dict(window.app.screen.selections)

        assert run(body()) == {}


class TestCtrlCCopiesTheSelection:
    def test_the_picker_copies_and_stays_open(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                await window.drag((3, 0), (5, 0))
                await window.press("ctrl+c")
                return window.copied, window.app.is_running

        assert run(body()) == (["def"], True)

    def test_the_picker_quits_with_no_selection(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                await window.pilot.press("ctrl+c")
                await window.pilot.pause()
                return window.copied, window.app.is_running

        assert run(body()) == ([], False)

    @pytest.mark.parametrize("width", [90, 140])
    def test_the_chat_copies_and_keeps_the_question(
        self, tmp_path: Path, width: int
    ) -> None:
        async def body():
            async with chat(tmp_path, width) as window:
                await window.drag((6, 2), (11, 2))
                await window.press("ctrl+c")
                focused = window.app.focused
                assert focused is not None
                return window.copied, window.app.is_running, focused.id

        assert run(body()) == (["resets"], True, "question")


class TestADragStaysInThePreview:
    """A drag that leaves the preview takes no text of the window around it."""

    @pytest.mark.parametrize("width", [90, 140])
    @pytest.mark.parametrize(
        ("target", "text"),
        [
            ("#keys", "resets the board."),
            ("#question", "resets the board."),
            ("#sources", "# Watchdog\n\nIt "),
            ("#messages", "# Watchdog\n\nIt "),
            ("#status", "# Watchdog\n\nIt "),
        ],
    )
    def test_in_the_chat(
        self, tmp_path: Path, width: int, target: str, text: str
    ) -> None:
        async def body():
            async with chat(tmp_path, width) as window:
                to = window.app.query_one(target)
                taken = await window.drag((6, 2), (1, 0), to)
                return taken, list(window.app.screen.selections) == [window.pane]

        assert run(body()) == (text, True)

    def test_in_the_picker(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                below = await window.drag(
                    (3, 4), (20, 0), window.app.query_one("#keys")
                )
                above = await window.drag(
                    (6, 0), (0, 0), window.app.query_one("#results-list")
                )
                return below, above

        assert run(body()) == ("last = 1", "def")

    def test_the_mouse_is_free_after_the_drag(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                await window.pilot.mouse_down(window.pane, offset=(5, 1))
                during = window.app.mouse_captured is window.pane
                await window.pilot.mouse_up("#keys", offset=(5, 0))
                await window.pilot.pause()
                return during, window.app.mouse_captured

        assert run(body()) == (True, None)


class TestASelectionStaysOnItsText:
    def test_while_the_view_moves(self, tmp_path: Path) -> None:
        code = "".join(f"line_{n} = {n}\n" for n in range(1, 101))

        async def body():
            async with picker(tmp_path, code, end=90) as window:
                taken = await window.drag((4, 2), (9, 3))
                moved = await window.press("alt+j")
                assert isinstance(window.pane.content, Source)
                top = window.pane.content.top
                return taken, moved, top, await window.press("alt+k")

        taken, moved, top, back = run(body())
        # The first line of the selection is above the view, so no row shows it.
        assert top > 3
        assert taken == moved == back == "line_3 = 3\nline_4"

    def test_an_end_outside_the_pane_stays_too(self, tmp_path: Path) -> None:
        code = "".join(f"line_{n} = {n}\n" for n in range(1, 101))

        async def body():
            async with picker(tmp_path, code, end=90) as window:
                keys = window.app.query_one("#keys")
                results = window.app.query_one("#results-list")
                below = await window.drag((4, 2), (1, 0), keys)
                below_moved = await window.press("alt+j")
                await window.press("alt+k")
                above = await window.drag((10, 2), (1, 0), results)
                return below, below_moved, above, await window.press("alt+j")

        below, below_moved, above, above_moved = run(body())
        assert below is not None
        assert below.startswith("line_3 = 3\nline_4 = 4\n")
        assert below_moved == below
        assert above == above_moved == "line_1 = 1\nline_2 = 2\nline_3"

    def test_another_text_ends_it(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                await window.drag((3, 0), (5, 0))
                window.pane.update("No results found.")
                await window.pilot.pause()
                return dict(window.app.screen.selections)

        assert run(body()) == {}

    def test_a_message_in_the_pane_is_selectable(self, tmp_path: Path) -> None:
        async def body():
            async with picker(tmp_path) as window:
                window.pane.update("No results found.")
                await window.pilot.pause()
                taken = await window.drag((3, 0), (9, 0))
                window.pane.update("Another message.")
                return taken, dict(window.app.screen.selections)

        assert run(body()) == ("results", {})


class TestTheSelectedTextReads:
    """A color of code can vanish on a tint, so a selected text has one color."""

    @pytest.mark.parametrize("line", [0, 1], ids=["marked", "plain"])
    def test_in_every_theme(self, tmp_path: Path, line: int) -> None:
        names = [*BUILTIN_THEMES, *(theme.name for theme in THEMES)]

        async def body():
            pairs: dict[str, set[tuple[str, str]]] = {}
            async with picker(tmp_path, "def f(a): 1  # b\n" * 2, end=1) as window:
                for name in names:
                    window.app.theme = name
                    await window.pilot.pause()
                    assert await window.drag((3, line), (18, line)) is not None
                    pairs[name] = {*window.colors(line)[3:19]}
            return pairs

        pairs = run(body())
        assert {name: len(found) for name, found in pairs.items()} == dict.fromkeys(
            names, 1
        )
        for theme in THEMES:
            [(color, background)] = pairs[theme.name]
            assert contrast(color, background) >= 4.5, theme.name


class TestTheTextOfASelection:
    """The text of the file under the cells of a view, without a window."""

    @staticmethod
    def source(code: str = CODE, first: int = 1, top: int = 0) -> Source:
        return Source(code, "python", "gruvbox-dark", first, range(0), top=top)

    @pytest.mark.parametrize(
        ("code", "text"),
        [
            pytest.param("", "", id="empty"),
            pytest.param("a\n", "a", id="one-line"),
            pytest.param("\n\na\n\n", "\n\na\n", id="blank-lines"),
            pytest.param("a b\nc", "a b\nc", id="a-line-separator"),
        ],
    )
    def test_the_whole_text(self, code: str, text: str) -> None:
        assert self.source(code).text_of(SELECT_ALL, 40) == text

    @pytest.mark.parametrize(
        ("end", "text"),
        [
            pytest.param(11, "abcdefgh", id="before-the-ellipsis"),
            pytest.param(12, "abcdefghijklmnop", id="with-the-ellipsis"),
        ],
    )
    def test_the_ellipsis_stands_for_the_rest_of_the_line(
        self, end: int, text: str
    ) -> None:
        shown = self.source("abcdefghijklmnop\n")
        assert shown.plain(12) == ["1  abcdefgh…"]
        assert shown.text_of(between((3, 0), (end, 0)), 12) == text

    def test_a_number_of_two_digits_moves_the_text(self) -> None:
        shown = self.source("ab\ncd\n", first=9)
        assert shown.text_of(between((5, 1), (6, 1)), 40) == "d"

    def test_a_line_above_the_view_has_a_row_below_zero(self) -> None:
        shown = self.source("ab\ncd\nef\n", top=2)
        assert shown.text_of(between((4, -1), (4, 0)), 40) == "d\ne"

    def test_only_the_same_text_moves(self) -> None:
        shown = self.source(top=1)
        assert shown.moved(self.source(top=3)) == 2
        assert shown.moved(self.source("other\n")) is None
        assert shown.moved(self.source(first=2)) is None
        assert shown.moved("a message") is None

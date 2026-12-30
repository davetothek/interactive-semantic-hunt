"""The source view of the window: a whole file, with the lines of a result marked.

Search and Chat share it. A click on a result, or on a source of an
answer, opens the view in a dialog over the window. Escape closes it,
and the keys of the view behind it work again.

The view shows the whole text of the file that the session reads, so it
shows what Open would open. A file of a tree on a server reads from the
server, which can take seconds, so the read runs off the loop of the
window and the view says that it reads. The text starts at the first
line of the result. A line of a document wraps beside its number, and a
line of code scrolls sideways. The numbers of the lines of the result stay bold, and
those of the hits keep the accent color. The view copies a text as soon
as the mouse selects it, and says so. The copy holds no line number.

A long file shows a bounded part around the result, and the view says
so. A document that is not text, such as a PDF, shows the text of the
result, and a button opens the document in its own program. A file that
does not read shows the lines of the result and the reason.

The text of a file reaches the page only as HTML that Pygments escapes.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from nicegui import background_tasks, ui

from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.domain.text import lines_of, split_lines
from ish.interfaces.format import (
    credit_lines,
    display_path,
    symbol_of,
    with_credits,
)
from ish.interfaces.gui.home import OPEN_IN_EDITOR, OPEN_PAGE, Home
from ish.interfaces.gui.keys import tip
from ish.interfaces.gui.theme import CODE_PANE
from ish.interfaces.plain import plain
from ish.interfaces.results import lines_of as lines_label
from ish.interfaces.results import marks_of, whole_marks
from ish.interfaces.vocabulary import copied

log = logging.getLogger("ish.gui")

# The name of the task that reads a file for the view.
VIEW_TASK = "ish-gui-view"

# The most lines of a file that the view draws. Pygments takes about
# 0.1 s and the page about 60 ms for 1,000 lines, and ten times that for
# 10,000 lines, which the window shows as a freeze.
MAX_LINES = 2000

# The lines above the result that the view keeps, so the result sits near
# the top of a window and its context shows.
CONTEXT_LINES = 200

# The most characters of a line that the view draws, and of all the
# lines together. A minified file holds a few lines of megabytes.
MAX_LINE_CHARS = 2000
MAX_CHARS = 200_000

# What the view says while it reads.
READING = "Reading the file..."

# What the view says of a document that is not text.
NOT_TEXT = "This document is not text, so the view shows the text of the result."
DOCUMENT_NOTE = f"{NOT_TEXT} Open the document in its own program to read all of it."

# What the view says of a source whose original is a web page, when it does
# not show all of its text.
PAGE_NOTE = "Open the page to read all of it."

# The lines of the file that show above the first marked line, so a
# reader sees that the file goes on above it.
LINES_ABOVE = 3

# What Copy lines copies, what the mouse selected, and the notice of each.
LINES, SELECTION = "the lines.", "the selection."
COPIED, COPIED_SELECTION = copied(LINES), copied(SELECTION)

# Give the text that a drag or a double click selects to the window. The
# drag starts in the box of the code, and the button can go up outside it.
# The delay lets the page end the selection first, so a click that clears
# one gives no text. A press on a scroll bar selects nothing.
SELECT_SCRIPT = """(event) => {
  const box = event.currentTarget;
  if (event.button !== 0) return;
  if (event.target === box &&
      (event.offsetX >= box.clientWidth || event.offsetY >= box.clientHeight)) return;
  document.addEventListener("mouseup", () => setTimeout(() => {
    const chosen = window.getSelection();
    const text = chosen ? chosen.toString() : "";
    if (text.trim() && box.contains(chosen.anchorNode)) emit(text);
  }), {once: true, capture: true});
}"""

# Scroll the first marked line to the top of the box that holds the code,
# with ``LINES_ABOVE`` lines of the file above it when the file has them.
# A paragraph that wraps is high, so they take a quarter of the box at most.
# The delay lets the page draw the new text first.
SCROLL_SCRIPT = """
setTimeout(() => {
  const box = getHtmlElement(ID);
  const line = box && box.querySelector(".ish-mark");
  if (line) {
    const above = Math.min(ABOVE * line.offsetHeight, box.clientHeight / 4);
    box.scrollTop = Math.max(0, line.offsetTop - box.offsetTop - above);
  }
}, 60);
"""


@dataclass(frozen=True, slots=True)
class Part:
    """The lines of a file that the view draws.

    *text* holds lines *first* to *last* of *total* lines. *cut* is True
    when the view cut the end of a line that was too long.
    """

    text: str
    first: int
    last: int
    total: int
    cut: bool = False


def part_of(text: str, first: int, last: int) -> Part:
    """Return the part of *text* to draw for a result on lines *first* to *last*.

    Keep the whole text when it is within the bounds. Otherwise keep at
    most ``MAX_LINES`` lines, from ``CONTEXT_LINES`` above the result, and
    at most ``MAX_CHARS`` characters. Cut each line at ``MAX_LINE_CHARS``.
    """
    if not text:
        return Part("", 1, 0, 0)
    # One pass at the speed of C, so a text of megabytes costs no list.
    total = text.count("\n") + (0 if text.endswith("\n") else 1)
    first = min(max(first, 1), total)
    start = 1 if total <= MAX_LINES else max(1, first - CONTEXT_LINES)
    end = min(total, start + MAX_LINES - 1)
    lines = split_lines(lines_of(text, start, end) or "")
    kept = []
    cut = False
    for line in lines:
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + "…\n"
            cut = True
        kept.append(line)
    size = sum(map(len, kept))
    # Lines above the result go first, then lines after the part.
    while size > MAX_CHARS and start < first:
        size -= len(kept.pop(0))
        start += 1
    while size > MAX_CHARS and len(kept) > 1:
        size -= len(kept.pop())
    return Part("".join(kept), start, start + len(kept) - 1, total, cut)


def part_note(part: Part, *, page: bool = False) -> str:
    """Return what the view says when it shows a part of the file, or nothing.

    *page* says that the original of the file is a web page.
    """
    if part.first == 1 and part.last == part.total and not part.cut:
        return ""
    note = f"Showing lines {part.first}-{part.last} of {part.total}."
    if part.cut:
        note += " The view cuts a long line."
    rest = PAGE_NOTE if page else "Open the file in the editor to read all of it."
    return f"{note} {rest}"


class SourceView:
    """Show one source in a dialog, and read its file off the loop of the window."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self.dialog: Any = None
        self._chunk: Chunk | None = None

    @property
    def shown(self) -> bool:
        """Return True while the view shows a source."""
        dialog = self.dialog
        return dialog is not None and dialog.value and not dialog.is_deleted

    def copy_path(self) -> None:
        """Copy the place of the source that the view shows."""
        if self._chunk is not None:
            self.home.copy_place(self._chunk)

    def show(
        self,
        chunk: Chunk,
        *,
        whole: Callable[[], Whole],
        text: Callable[[], str],
        edit: Callable[[], None],
        query: str = "",
        source: Callable[[str], bool] | None = None,
    ) -> None:
        """Open the view of *chunk*, and read its file.

        *whole* reads the whole file, and *text* gives the text of the
        result, which shows when the file cannot. *edit* opens the source
        in the editor, in its own program for a document, or in the browser
        for a web page. *source* says
        whether the text of the result is a source or a message in place
        of one. The number of each line of the result that holds a word of
        *query* shows in the accent color. A view that shows already stays
        as it is, so a second click changes nothing.
        """
        if self.shown:
            return
        self._chunk = chunk
        home = self.home
        session = home.session
        shown = display_path(chunk.path, session.path, session.files)
        name = symbol_of(chunk)
        # A document names its section in the font of text, as Search does.
        look = "ish-title ish-title-doc" if home.wraps(chunk) else "ish-title"
        with (
            ui.dialog().props("maximized") as dialog,
            ui.card().classes("ish-view w-full h-full no-wrap gap-0").mark("view"),
        ):
            with ui.row().classes("w-full items-center no-wrap gap-3 ish-view-head"):
                with ui.column().classes("gap-0 min-w-0 grow"):
                    ui.label(str(shown)).classes("ish-crumb ish-line").mark("view-path")
                    with ui.row().classes("w-full items-baseline no-wrap gap-3"):
                        title = ui.label(name).classes(f"{look} ish-view-title")
                        title.props["title"] = name
                        title.mark("view-title")
                        ui.label(f"lines {lines_label(chunk)}").classes(
                            "ish-muted text-xs shrink-0"
                        ).mark("view-lines")
                page = home.source.page_of(chunk)
                button = ui.button(
                    OPEN_PAGE if page else OPEN_IN_EDITOR, on_click=edit
                ).props("outline no-caps")
                button.classes("shrink-0").mark("view-edit")
                lines = [""]
                copy = ui.button(
                    "Copy lines", on_click=lambda: home.copy(lines[0], LINES)
                )
                copy.props("outline no-caps").classes("shrink-0").mark("view-copy")
                copy.disable()
                close = ui.button(icon="close", on_click=dialog.close)
                close.props("flat round dense").classes("shrink-0").mark("view-close")
                tip(close, "Close", "Esc")
            with ui.row().classes("w-full items-center no-wrap gap-2 ish-view-note"):
                spinner = ui.spinner(size="sm")
                note = ui.label(READING).classes("ish-muted text-xs").mark("view-note")
            code = ui.html("").classes(f"w-full grow ish-view-code {CODE_PANE}")
            code.mark("view-code")
            credit = ui.label("").classes("ish-muted text-xs ish-credit")
            credit.mark("view-credit")
            credit.set_visibility(False)
            # A paste can end in a terminal, so clean the text.
            code.on(
                "mousedown",
                lambda event: home.copy(plain(str(event.args)), SELECTION),
                js_handler=SELECT_SCRIPT,
            )
        dialog.on("hide", dialog.delete)
        self.dialog = dialog
        dialog.open()
        background_tasks.create(
            self._read(
                chunk,
                whole,
                text,
                (button, copy, lines),
                spinner,
                (note, credit),
                code,
                query,
                source,
            ),
            name=VIEW_TASK,
        )

    async def _read(
        self,
        chunk: Chunk,
        whole: Callable[[], Whole],
        text: Callable[[], str],
        buttons: tuple[Any, Any, list[str]],
        spinner: Any,
        labels: tuple[Any, Any],
        code: Any,
        query: str,
        source: Callable[[str], bool] | None,
    ) -> None:
        """Read the file and color it on the thread of the lists, then draw it.

        *buttons* are the button that opens the source, the button that
        copies the lines, and the one-item list that holds their text.
        *labels* are the note above the text and the credit below it.
        The cut and the coloring are work for the thread that reads, so
        the loop of the window only sets the finished HTML.
        """
        button, copy, lines = buttons
        marked_html = partial(self.home.marked_html, wrap=self.home.wraps(chunk))
        note, credit = labels
        credit_of = self.home.source.credit_of
        page_of = self.home.source.page_of
        credits: list[str] = []

        def read() -> Drawn:
            found = whole()
            said = "" if found.text is not None else text()
            # Ask after the read, which gives the credit of a server too.
            credits.extend(credit_lines([chunk.path], credit_of))
            page = bool(page_of(chunk))
            return draw(chunk, found, said, marked_html, query, source, page=page)

        try:
            drawn = await self.home.read(read)
        except Exception as exc:
            log.warning("Cannot read the source: %s", exc)
            drawn = draw(
                chunk,
                Whole(None, f"Cannot read the source: {exc}"),
                "",
                marked_html,
                query,
                source,
            )
        # The person closed the view while the file read.
        if code.is_deleted:
            return
        spinner.set_visibility(False)
        if drawn.page:
            button.set_text(OPEN_PAGE)
        elif drawn.document:
            button.set_text("Open the document")
        note.set_text(drawn.note)
        lines[0] = with_credits(drawn.lines, credits)
        credit.set_text(" ".join(credits))
        credit.set_visibility(bool(credits and drawn.lines))
        if drawn.lines:
            copy.enable()
        code.set_content(drawn.html)
        script = SCROLL_SCRIPT.replace("ID", str(code.id))
        code.client.run_javascript(script.replace("ABOVE", str(LINES_ABOVE)))


@dataclass(frozen=True, slots=True)
class Drawn:
    """What the view shows: the HTML, the note, and the text that Copy lines gives."""

    html: str
    note: str
    lines: str
    document: bool = False
    page: bool = False


def draw(
    chunk: Chunk,
    found: Whole,
    said: str,
    marked_html: Callable[..., str],
    query: str = "",
    source: Callable[[str], bool] | None = None,
    *,
    page: bool = False,
) -> Drawn:
    """Return what the view shows of *chunk*, from the file *found* or the text *said*.

    This work is linear in the part that shows, so it runs on a thread
    and never on the loop of the window. *said* is the text of the result,
    which shows when the file does not read. The text to copy is the text
    of the marked lines, with no control character, because a paste can
    end in a terminal. *page* says that the original is a web page.
    """
    if found.text is not None:
        part = part_of(found.text, chunk.start_line, chunk.end_line)
        marked = [
            n - part.first + 1
            for n in range(chunk.start_line, chunk.end_line + 1)
            if part.first <= n <= part.last
        ]
        lines, lit = marks_of(part.text, 1, marked, query)
        html = marked_html(part.text, chunk.language, part.first, lines, sorted(lit))
        shown = split_lines(part.text)
        copied = "".join(shown[n - 1] for n in marked)
        return Drawn(html, part_note(part, page=page), plain(copied), page=page)
    if source is not None and not source(said):
        # The text is a message in place of the source: no mark, and nothing to copy.
        html = marked_html(said, chunk.language, chunk.start_line, [], [])
        return Drawn(html, found.reason, "", found.document, page)
    if found.document:
        note = f"{NOT_TEXT} {PAGE_NOTE}" if page else DOCUMENT_NOTE
    else:
        note = f"{found.reason} Lines {lines_label(chunk)} show."
    # The text of the result is the whole result, so each line carries the mark.
    lines, lit = whole_marks(said, 1, query)
    html = marked_html(said, chunk.language, chunk.start_line, lines, sorted(lit))
    return Drawn(html, note, plain(said), found.document, page)

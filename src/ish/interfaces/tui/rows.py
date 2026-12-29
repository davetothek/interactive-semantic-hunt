"""The lines of the result list of the picker, laid out at the width they get.

A line holds the kind of a result, its name, where it is, and a short
score bar. The list draws a line at the width of the terminal, so a line
is a Visual that lays itself out when it is drawn. A part that does not
fit ends in ``…``, and a line never wraps. Each layout takes the control
characters out of the texts it gets, because a name and a path come from
a tree or a server, and the list draws a character as it is.
"""

from collections.abc import Callable, Mapping
from pathlib import Path

from textual.content import Content
from textual.css.styles import RulesMap
from textual.strip import Strip
from textual.style import Style
from textual.visual import RenderOptions, Visual

from ish.interfaces.format import cell_width, cut_left
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.results import tag_of
from ish.interfaces.tui.theme import NO_TEXT

# The cells of the kind column in every style but `none`, so the names
# start in one column.
KIND_WIDTH = 3

# The cells of the score bar, and the glyph of each cell.
SCORE_CELLS = 5
SCORE_GLYPH = "━"

# The mark of the cells of the score bar that the score does not fill.
# They show the length of the bar and hold no text, so the highlighted
# row keeps their faint color.
TRACK = Style.from_meta({NO_TEXT: True})

# The style of the quiet parts of a row: the kind, the place, the lines,
# and the score. Dim fades the color of the row itself. The highlighted
# row draws them in a color that ``theme.readable()`` checks.
QUIET = "dim"

# The cells a name keeps before a row gives up its lines and its score.
NAME_CELLS = 8

# The fewest cells a place shows: an ellipsis, a folder mark, and a
# character of the name of the file.
PLACE_CELLS = 3

# The cells of the lines of a result in a group, such as `1043-1100`.
LINES_WIDTH = 9

KIND_STYLES = ("text", "nerd", "none")


def kind_tag(kind: str, style: str, overrides: Mapping[str, str]) -> str:
    """Return the kind column of a result of *kind*, in *style*.

    ``tag_of()`` decides the tag. The column is ``KIND_WIDTH`` cells
    wide, so a longer tag is cut. `none` gives no column.
    """
    tag = plain_line(tag_of(kind, style, overrides))
    if not tag:
        return ""
    return Content(tag).truncate(KIND_WIDTH, pad=True).plain


def score_bar(score: float) -> Content:
    """Return a bar of ``SCORE_CELLS`` cells, filled in the share of *score*."""
    filled = round(max(0.0, min(1.0, score)) * SCORE_CELLS)
    return Content.assemble(
        (SCORE_GLYPH * filled, QUIET),
        (SCORE_GLYPH * (SCORE_CELLS - filled), "$border-blurred"),
    ).stylize(TRACK, filled, SCORE_CELLS)


def fit(content: Content, width: int) -> Content:
    """Return *content* in exactly *width* cells: cut with ``…``, or padded."""
    if width <= 0:
        return Content("")
    return content.truncate(width, ellipsis=True, pad=True)


def _kind(tag: str) -> list[Content]:
    """Return the kind column and the space after it, or nothing for no tag."""
    return [Content.styled(tag, QUIET), Content(" ")] if tag else []


def result_line(
    tag: str, name: str, where: str, score: float | None, name_width: int
) -> Callable[[int], Content]:
    """Return the layout of one result of the flat list.

    The line starts with one blank cell, where the list draws the bar of
    the highlighted row. The name column takes *name_width* cells, and
    at most two fifths of the line. The place takes the rest, and the
    score bar sits at the right end.
    """
    name, where = plain_line(name), plain_line(where)

    def lay(width: int) -> Content:
        head = [Content(" "), *_kind(tag)]
        tail = [Content(" "), score_bar(score)] if score is not None else []
        rest = width - sum(p.cell_length for p in head + tail)
        if rest < NAME_CELLS:
            # A narrow list keeps the name before the score.
            rest += sum(p.cell_length for p in tail)
            tail = []
        named = min(name_width, max(NAME_CELLS, rest * 2 // 5), rest)
        place = rest - named - 2
        if place < PLACE_CELLS:
            # A place of a cell or two shows only an ellipsis. The name
            # takes those cells instead.
            named, place = rest, 0
        body = [fit(Content(name), named)]
        if place:
            shown = Content.styled(cut_left(where, place), QUIET)
            body += [Content("  "), fit(shown, place)]
        return fit(Content.assemble(*head, *body, *tail), width)

    return lay


def group_item(
    tag: str, name: str, lines: str, score: float | None
) -> Callable[[int], Content]:
    """Return the layout of one result under the heading of its file."""
    name, lines = plain_line(name), plain_line(lines)

    def lay(width: int) -> Content:
        head = [Content(" "), *_kind(tag)]
        parts = [[Content(" "), fit(Content.styled(lines, QUIET), LINES_WIDTH)]]
        if score is not None:
            parts.append([Content(" "), score_bar(score)])
        tail = [p for part in parts for p in part]
        rest = width - sum(p.cell_length for p in head + tail)
        # A narrow list gives up the score, then the lines, before the name.
        while parts and rest < min(NAME_CELLS, cell_width(name)):
            rest += sum(p.cell_length for p in parts.pop())
            tail = [p for part in parts for p in part]
        return fit(Content.assemble(*head, fit(Content(name), rest), *tail), width)

    return lay


def group_heading(shown: Path, count: int) -> Callable[[int], Content]:
    """Return the layout of the heading of a file: its folder, its name, its count."""
    folder = "" if str(shown.parent) == "." else plain_line(f"{shown.parent}/")
    file = plain_line(shown.name)

    def lay(width: int) -> Content:
        right = Content.styled(f" {count}", "$text-muted")
        room = width - right.cell_length
        if room < 1:
            # The heading is never wider than the row.
            return fit(right, width)
        # Cut the folder from the left, so the name of the file shows.
        name = cut_left(file, room)
        left = Content.assemble(
            (cut_left(folder, room - cell_width(name)), "$text-muted"),
            (name, "bold $foreground"),
        )
        return Content.assemble(fit(left, room), right)

    return lay


def source_line(
    number: int | None, name: str, where: str, kind: str, name_width: int
) -> Callable[[int], Content]:
    """Return the layout of one source of a reply in the list of the chat.

    The line starts with one blank cell for the bar of the highlighted
    row, then the number the reply cites, the name, and the place. A source
    that the reply does not cite has no number. What
    the source holds, such as code or doc, sits at the right end. The
    name column takes *name_width* cells, and at most two fifths of the
    line.
    """
    name, where, kind = plain_line(name), plain_line(where), plain_line(kind)

    def lay(width: int) -> Content:
        head = [Content(" ")]
        if number is not None:
            head += [Content.styled(f"[{number}]", "bold $accent"), Content(" ")]
        tail = [Content(" "), Content.styled(kind, QUIET)] if kind else []
        rest = width - sum(p.cell_length for p in head + tail)
        if rest < NAME_CELLS:
            rest += sum(p.cell_length for p in tail)
            tail = []
        named = min(name_width, max(NAME_CELLS, rest * 2 // 5), rest)
        place = rest - named - 2
        if place < PLACE_CELLS:
            named, place = rest, 0
        body = [fit(Content(name), named)]
        if place:
            shown = Content.styled(cut_left(where, place), QUIET)
            body += [Content("  "), fit(shown, place)]
        return fit(Content.assemble(*head, *body, *tail), width)

    return lay


def command_line(label: str, detail: str) -> Callable[[int], Content]:
    """Return the layout of one line of the list of the commands of the chat.

    The line starts with one blank cell for the bar of the highlighted
    row, then the command or the value in the accent, then what it does.
    """
    label, detail = plain_line(label), plain_line(detail)

    def lay(width: int) -> Content:
        line = Content.assemble(" ", (label, "bold $accent"))
        if detail:
            line = Content.assemble(line, "  ", (detail, "$text-muted"))
        return fit(line, width)

    return lay


def question_heading(question: str) -> Callable[[int], Content]:
    """Return the layout of a question above its sources in the list of the chat."""
    question = plain_line(question)

    def lay(width: int) -> Content:
        return fit(Content.styled(question, "bold $text-muted"), width)

    return lay


def sources_heading(text: str) -> Callable[[int], Content]:
    """Return the layout of a heading above a part of the sources of a reply."""

    def lay(width: int) -> Content:
        return fit(Content.styled(text, "bold $foreground"), width)

    return lay


def credit_line(credit: str) -> Callable[[int], Content]:
    """Return a line of the list that gives *credit*, dim, below the sources."""

    def lay(width: int) -> Content:
        return fit(Content.styled(credit, QUIET), width)

    return lay


def reason(text: str, step: str = "", *, failed: bool = False) -> Content:
    """Return what an empty box says: *text*, then the next *step* in a quiet color.

    A box wraps the text at its width. With *failed*, the text has the color of
    an error.
    """
    said = Content.styled(plain(text), "$error" if failed else "$foreground")
    if not step:
        return said
    return Content.assemble(said, "\n\n", (plain(step), "$text-muted"))


def spread(left: Content, right: Content, width: int) -> Content:
    """Return *left* and *right* at the two ends of *width* cells.

    Cut *left* with ``…`` when both do not fit, and keep *right* whole
    while it fits alone.
    """
    room = width - right.cell_length
    if room < 1:
        return fit(right, width)
    return Content.assemble(fit(left, room), right)


class Row(Visual):
    """One line of the list, laid out by *lay* at the width it is drawn at."""

    def __init__(self, lay: Callable[[int], Content]) -> None:
        self.lay = lay

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        return self.lay(width).render_strips(width, height, style, options)

    def get_optimal_width(self, rules: RulesMap, container_width: int) -> int:
        return container_width

    def get_height(self, rules: RulesMap, width: int) -> int:
        return 1

    def plain(self, width: int) -> str:
        """Return the text of the line at *width* cells, without its styles."""
        return self.lay(width).plain

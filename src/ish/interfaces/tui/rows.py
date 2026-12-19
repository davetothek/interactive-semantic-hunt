"""The lines of the result list of the picker, laid out at the width they get.

A line holds the kind of a result, its name, where it is, and a short
score bar. The list draws a line at the width of the terminal, so a line
is a Visual that lays itself out when it is drawn. A part that does not
fit ends in ``…``, and a line never wraps.
"""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from textual.content import Content
from textual.css.styles import RulesMap
from textual.strip import Strip
from textual.style import Style
from textual.visual import RenderOptions, Visual

from ish.domain.chunk import Chunk
from ish.interfaces.format import cell_width, cut_left

# The cells of the kind column in every style but `none`, so the names
# start in one column.
KIND_WIDTH = 3

# The cells of the score bar, and the glyph of each cell.
SCORE_CELLS = 5
SCORE_GLYPH = "━"

# The style of the quiet parts of a row: the kind, the place, the lines,
# and the score. Dim fades the color of the row itself, so the parts
# stay legible on the highlighted row of every theme, an ANSI one too.
QUIET = "dim"

# The cells a name keeps before a row gives up its lines and its score.
NAME_CELLS = 8

# The fewest cells a place shows: an ellipsis, a folder mark, and a
# character of the name of the file.
PLACE_CELLS = 3

# The cells of the lines of a result in a group, such as `1043-1100`.
LINES_WIDTH = 9

KIND_STYLES = ("text", "nerd", "none")

# The short tag of each kind in the `text` style. Another kind shows
# its first three letters.
TEXT_TAGS = {
    "function": "fn",
    "async_function": "fn",
    "method": "mth",
    "async_method": "mth",
    "class": "cls",
    "struct": "cls",
    "union": "cls",
    "interface": "cls",
    "enum": "enm",
    "module": "mod",
    "namespace": "mod",
    "package": "mod",
    "section": "sec",
    "page": "sec",
    "paragraph": "sec",
    "table": "tbl",
    "sheet": "tbl",
    "slide": "sld",
    "document": "doc",
    "file": "doc",
    "program": "prg",
    "property": "prp",
    "declaration": "dcl",
}

# The codicons of Nerd Fonts for the `nerd` style: the symbol icons that
# VS Code and lspkind show. Each sits at its codicon code point. A
# section and a document take the book, as the outline of VS Code shows
# a Markdown heading.
_METHOD = "\uea8c"  # symbol-method
_CLASS = "\ueb5b"  # symbol-class
_STRUCT = "\uea91"  # symbol-structure
_INTERFACE = "\ueb61"  # symbol-interface
_ENUM = "\uea95"  # symbol-enum
_NAMESPACE = "\uea8b"  # symbol-namespace
_BOOK = "\ueaa4"  # book
_ARRAY = "\uea8a"  # symbol-array
_FILE = "\ueb60"  # symbol-file
_PROPERTY = "\ueb65"  # symbol-property
_MISC = "\ueb63"  # symbol-misc

NERD_ICONS = {
    "function": _METHOD,
    "async_function": _METHOD,
    "method": _METHOD,
    "async_method": _METHOD,
    "class": _CLASS,
    "struct": _STRUCT,
    "union": _STRUCT,
    "interface": _INTERFACE,
    "enum": _ENUM,
    "module": _NAMESPACE,
    "namespace": _NAMESPACE,
    "package": _NAMESPACE,
    "program": _NAMESPACE,
    "property": _PROPERTY,
    "section": _BOOK,
    "page": _BOOK,
    "paragraph": _BOOK,
    "table": _ARRAY,
    "sheet": _ARRAY,
    "slide": _FILE,
    "document": _BOOK,
    "file": _FILE,
}


def kind_overrides(entries: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """Return the tag of each kind that *entries* set, and each entry that is wrong.

    An entry is ``kind=tag``. An entry with no ``=``, no kind, or no tag
    is wrong.
    """
    tags: dict[str, str] = {}
    wrong: list[str] = []
    for entry in entries:
        kind, equals, tag = entry.partition("=")
        if not equals or not kind.strip() or not tag.strip():
            wrong.append(entry)
            continue
        tags[kind.strip()] = tag.strip()
    return tags, wrong


def kind_tag(kind: str, style: str, overrides: Mapping[str, str]) -> str:
    """Return the kind column of a result of *kind*, in *style*.

    An override wins in every style but `none`. The column is
    ``KIND_WIDTH`` cells wide, so a longer tag is cut. `none` gives no
    column.
    """
    if style == "none":
        return ""
    if kind in overrides:
        tag = overrides[kind]
    elif style == "nerd":
        tag = NERD_ICONS.get(kind, _MISC)
    else:
        tag = TEXT_TAGS.get(kind, kind[:KIND_WIDTH])
    return Content(tag).truncate(KIND_WIDTH, pad=True).plain


def score_bar(score: float) -> Content:
    """Return a bar of ``SCORE_CELLS`` cells, filled in the share of *score*."""
    filled = round(max(0.0, min(1.0, score)) * SCORE_CELLS)
    return Content.assemble(
        (SCORE_GLYPH * filled, QUIET),
        (SCORE_GLYPH * (SCORE_CELLS - filled), "$border-blurred"),
    )


def fit(content: Content, width: int) -> Content:
    """Return *content* in exactly *width* cells: cut with ``…``, or padded."""
    if width <= 0:
        return Content("")
    return content.truncate(width, ellipsis=True, pad=True)


def first_line(chunk: Chunk) -> str:
    """Return where *chunk* starts, as it follows the path: ``:69``."""
    if chunk.place is not None:
        return chunk.location.render()
    return f":{chunk.start_line}"


def lines_of(chunk: Chunk) -> str:
    """Return the lines of *chunk* without the path: ``69-84``."""
    if chunk.place is not None:
        return chunk.location.render()
    return f"{chunk.start_line}-{chunk.end_line}"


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
    folder = "" if str(shown.parent) == "." else f"{shown.parent}/"

    def lay(width: int) -> Content:
        right = Content.styled(f" {count}", "$text-muted")
        room = width - right.cell_length
        if room < 1:
            # The heading is never wider than the row.
            return fit(right, width)
        # Cut the folder from the left, so the name of the file shows.
        name = cut_left(shown.name, room)
        left = Content.assemble(
            (cut_left(folder, room - cell_width(name)), "$text-muted"),
            (name, "bold $foreground"),
        )
        return Content.assemble(fit(left, room), right)

    return lay


def source_line(
    number: int, name: str, where: str, kind: str, name_width: int
) -> Callable[[int], Content]:
    """Return the layout of one source of a reply in the list of the chat.

    The line starts with one blank cell for the bar of the highlighted
    row, then the number the reply cites, the name, and the place. What
    the source holds, such as code or doc, sits at the right end. The
    name column takes *name_width* cells, and at most two fifths of the
    line.
    """

    def lay(width: int) -> Content:
        head = [
            Content(" "),
            Content.styled(f"[{number}]", "bold $accent"),
            Content(" "),
        ]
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


def question_heading(question: str) -> Callable[[int], Content]:
    """Return the layout of a question above its sources in the list of the chat."""

    def lay(width: int) -> Content:
        return fit(Content.styled(question, "bold $text-muted"), width)

    return lay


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

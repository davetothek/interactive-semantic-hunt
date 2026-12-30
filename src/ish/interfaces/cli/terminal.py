"""Show an answer on a terminal: rendered on request, and the grey beside it.

An answer is Markdown, and a terminal gets it as a pipe does, so a copy
from the terminal is the text. With ``render``, a terminal shows the
tables, lists, quotes, and links that the markup stands for. ``compact``
draws an answer of ``ish ask`` in 80 columns, with one line for each
file of its sources. ``rendered`` draws a reply of a chat.

Rich draws the answer. Import Rich inside the functions that draw, so a
search and a plain answer never load it.
"""

import functools
import io
import logging
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence

from ish.domain.text import fenced_lines
from ish.interfaces import terminal_replies
from ish.interfaces.format import (
    CREDIT,
    WIDTH,
    SourceLine,
    SourceList,
    cell_width,
    mark_citations,
)

log = logging.getLogger(__name__)

GREY = "\033[90m"
RESET = "\033[0m"

MAX_WIDTH = 120
"""The widest a rendered answer gets. A longer line of prose is hard to read."""

# The parser of Rich refuses a link to a file, and a local answer links
# each source to its file. So a file link is rendered under a scheme the
# parser accepts, and takes its own scheme back in the text.
_FILE = "file://"
_STAND_IN = "ish-file://"

# A source of an answer: a footnote definition, or an item of a numbered
# list of sources, that holds one link. The link can have a title.
_SOURCE = re.compile(
    r"^(?:\[\^(\d+)\]:|(\d+)\.) (\[[^\n]+\]\((\S+)(?: \"[^\"\n]*\")?\))$"
)

# A character that Markdown can read as a mark. A backslash before any of
# them gives the character itself.
_MARKUP = re.compile(r"[!-/:-@\[-`{-~]")

# Spaces in a style at the end of a line, which Rich adds to fill the
# width. A copied line would keep them.
_PADDING = re.compile(r"(?:\x1b\[[0-9;]*m *\x1b\[0m)+$| +(?=\x1b\[0m$)")

DEFAULT_THEME = "quiet"
"""The theme of a rendered answer when the settings name none."""

# The themes of a rendered answer: Rich styles of the Markdown, and the
# Pygments theme of a code block. A style without a background follows
# the terminal palette, so it reads on a light and a dark terminal.
# Every theme gives inline code a style of its own, because the default
# of Rich paints a black background, which is a stain on a light terminal.
# The plain themes use dim, not grey, because a chat shows its sources in
# grey, and they must stand out from the answer. ``ish.accent`` is the
# color of the question and of each citation in the compact form.
THEMES: dict[str, tuple[dict[str, str], str]] = {
    "quiet": (
        {
            "markdown.h1": "bold",
            "markdown.h2": "bold",
            "markdown.h3": "bold",
            "markdown.h4": "bold italic",
            "markdown.code": "cyan",
            "markdown.block_quote": "italic dim",
            "markdown.item.bullet": "dim",
            "markdown.item.number": "dim",
            "markdown.table.border": "dim",
            "markdown.table.header": "bold",
            "markdown.hr": "dim",
            "markdown.link": "blue",
            "markdown.link_url": "dim",
            "ish.accent": "blue",
        },
        "ansi_dark",
    ),
    "accent": (
        {
            "markdown.h1": "bold blue",
            "markdown.h2": "bold blue",
            "markdown.h3": "bold",
            "markdown.h4": "italic",
            "markdown.code": "yellow",
            "markdown.block_quote": "italic dim",
            "markdown.item.bullet": "blue",
            "markdown.item.number": "blue",
            "markdown.table.border": "dim",
            "markdown.table.header": "bold blue",
            "markdown.hr": "dim",
            "markdown.link": "underline blue",
            "markdown.link_url": "dim",
            "ish.accent": "blue",
        },
        "ansi_dark",
    ),
    # Fixed colors on a dark ground, near the dark style of glow.
    "glow": (
        {
            "markdown.h1": "bold #FFFDF5 on #5A56E0",
            "markdown.h2": "bold #39A9FF",
            "markdown.h3": "bold #39A9FF",
            "markdown.h4": "bold #39A9FF",
            "markdown.code": "#FF5F87 on #303030",
            "markdown.block_quote": "italic #A8A8A8",
            "markdown.item.bullet": "#5A56E0",
            "markdown.item.number": "#5A56E0",
            "markdown.table.border": "#585858",
            "markdown.table.header": "bold #39A9FF",
            "markdown.hr": "#585858",
            "markdown.link": "#00AF87",
            "markdown.link_url": "underline #585858",
            "ish.accent": "#00AF87",
        },
        "github-dark",
    ),
    # The styles of Rich itself.
    "rich": ({"markdown.code": "bold cyan", "ish.accent": "blue"}, "ansi_dark"),
}

# The theme of the sources, when they stand back in grey.
_QUIET = dict.fromkeys(
    ("markdown.item.number", "markdown.link", "markdown.link_url"), "bright_black"
)

COMPACT = "compact"
"""List the sources of a compact answer with one line for each file."""
FULL = "full"
"""List the sources of a compact answer as ``rendered`` lists them."""

# A heading of Markdown: its level and its text.
_HEADING = re.compile(r"^(#{1,6}) (.+)$")

# The grey of a detail beside the answer, as Rich names it.
_GREY = "bright_black"
# The thin rule after a heading.
_RULE = "─"
# The mark before the question.
_PROMPT = "❯ "
# What stands for the text that a line leaves out.
_CUT = "…"
# Stands for a blank line of code while Rich draws it. A private-use
# character never appears in an answer that Rich would draw as text.
_BLANK_CODE = "\ue000"
# The mark with the styles that Rich puts around it.
_MARK = re.compile(rf"(?:\x1b\[[0-9;]*m)*{_BLANK_CODE}(?:\x1b\[[0-9;]*m)*")
# The tip after the footer, which goes first when the footer is too wide.
_TIP = "  --timing for the table"

# A part of the footer that is no model name: the chunks read, or the cost.
_FACT = re.compile(r"read \d+ chunks?$|(?:< )?\$|\d+ pinned")

# The word for several sources of one type in one file.
_PLURALS = {"code": "definitions", "doc": "sections", "test": "tests"}


def grey(text: str) -> str:
    """Return *text* in grey, for a line beside the answer."""
    return f"{GREY}{text}{RESET}"


def rendered(
    markdown: str,
    *,
    width: int,
    color: bool,
    grey_sources: bool = False,
    theme: str = DEFAULT_THEME,
) -> str:
    """Return *markdown* as a terminal shows it, *width* columns wide.

    With *color*, style the text in the named *theme* and make each link
    open with a click.
    Without it, keep the layout alone and print each URL beside its label.
    With *color* and *grey_sources*, show each source in grey, so the
    answer stands out from them.
    """
    lines = _prepared(markdown, color)
    if not (color and grey_sources):
        return _drawn("\n".join(line for line, _ in lines), width, color, theme)
    # Draw each run of sources apart from the text around it. Markdown
    # puts a blank line between two blocks, so a run starts and ends one.
    runs: list[tuple[list[str], bool]] = []
    for line, source in lines:
        if runs and runs[-1][1] == source:
            runs[-1][0].append(line)
        else:
            runs.append(([line], source))
    drawn = [
        _drawn("\n".join(run).strip("\n"), width, color, theme, quiet=source).strip(
            "\n"
        )
        for run, source in runs
        if "".join(run).strip()
    ]
    return "\n\n".join(drawn)


def compact(
    markdown: str,
    *,
    width: int,
    color: bool,
    theme: str = DEFAULT_THEME,
    links: Mapping[int, str] | None = None,
    sources: SourceList | None = None,
) -> str:
    """Return *markdown*, an answer or a piece of it, in its compact form.

    Keep to ``WIDTH`` columns, also on a wider terminal, and count a
    column as one cell of the terminal. Show the question after ``❯``,
    and each heading with a thin rule to the edge. With *color*, link
    each citation to its source in the accent of *theme*: the URL of its
    number in *links* or *sources*, or in a list of sources that the
    Markdown holds. End with *sources*, one line for each file, under a
    heading that counts them. Without *sources*, draw a list of sources
    in the Markdown as ``rendered`` does.
    """
    width = min(width, WIDTH)
    lines = markdown.split("\n")
    given = {s.number: s.url for s in (sources.lines if sources else ()) if s.url}
    given |= links or {}
    urls = {str(n): url for n, url in given.items()} | _urls(lines)
    accent = _theme(theme)[0].get("ish.accent", "blue")
    # Rich draws the label of a link that opens with a click in the style
    # of its URL, so both styles take the accent.
    styles = dict.fromkeys(
        ("markdown.link", "markdown.link_url"), f"underline {accent}"
    )
    out: list[str] = []
    for kind, piece in _pieces(lines):
        if kind == "question":
            out += _question(piece[0], width, color, theme)
        elif kind == "heading":
            level, text = piece
            out += _ruled(text, f"markdown.h{len(level)}", width, color, theme)
        else:
            drawn = _markdown(piece, width, color, theme, urls, styles)
            # Keep the blank lines around a run, which part it from the
            # piece before and after it.
            out += [""] if piece[0] == "" else []
            out += drawn.split("\n") if drawn else []
            out += [""] if piece[-1] == "" else []
    if sources and sources.lines:
        out += ["", *_source_lines(sources, width, color, theme)]
    while out and out[0] == "":
        out.pop(0)
    return "\n".join(_unmarked(_single_blanks(out)))


def fitted_footer(line: str, width: int) -> str:
    """Return the footer *line* with its tip in *width* cells, at most ``WIDTH``.

    Leave the tip out first, and then the model name when that makes the
    line fit. Cut the line at the edge last.
    """
    width = min(width, WIDTH)
    if cell_width(line + _TIP) <= width:
        return line + _TIP
    if cell_width(line) <= width:
        return line
    parts = line.split(" · ")
    if len(parts) > 2 and not _FACT.match(parts[1]):
        del parts[1]
        if cell_width(" · ".join(parts)) <= width:
            return " · ".join(parts)
    return fitted_line(line, width)


def fitted_line(line: str, width: int) -> str:
    """Return *line* cut at the edge of *width* cells, at most ``WIDTH``."""
    width = min(width, WIDTH)
    if cell_width(line) <= width:
        return line
    return _first_cells(line, width - 1) + _CUT


def _markdown(
    lines: Sequence[str],
    width: int,
    color: bool,
    theme: str,
    urls: Mapping[str, str],
    styles: Mapping[str, str],
) -> str:
    """Return the Markdown *lines* drawn by Rich, each citation linked by *urls*."""
    prepared = [line for line, _ in _prepared("\n".join(lines), color, urls)]
    # Rich keeps a line of code that holds a mark, so a blank line of code
    # survives the collapse of blank lines in ``compact()``.
    prepared = [
        _BLANK_CODE if code and not line else line
        for line, code in zip(prepared, fenced_lines("\n".join(prepared)), strict=True)
    ]
    # Rich starts a list with a blank line, and the compact form sets the
    # blank lines itself.
    return _drawn("\n".join(prepared), width, color, theme, styles=styles).strip("\n")


def _pieces(lines: Sequence[str]) -> Iterator[tuple[str, list[str]]]:
    """Yield each piece of an answer that the compact form draws in its own way.

    A piece is the question, a heading with its level, or a run of
    Markdown between them. The blank line after a heading goes, so the
    text sits right under its rule. A line of a fenced block is no
    heading.
    """
    fenced = fenced_lines("\n".join(lines))
    run: list[str] = []
    at = 0
    while at < len(lines):
        heading = None if fenced[at] else _HEADING.match(lines[at])
        if heading is None:
            run.append(lines[at])
            at += 1
            continue
        if run:
            yield "markdown", run
            run = []
        at += 1
        if at < len(lines) and lines[at] == "":
            at += 1
        level, text = heading.groups()
        if level == "#":
            yield "question", [text]
            # The question keeps a blank line below it.
            run.append("")
        else:
            yield "heading", [level, text]
    if run:
        yield "markdown", run


def _unmarked(lines: list[str]) -> list[str]:
    """Return *lines* with each mark of a blank line of code taken out."""
    return [
        _MARK.sub("", line).rstrip() if _BLANK_CODE in line else line for line in lines
    ]


def _single_blanks(lines: list[str]) -> list[str]:
    """Return *lines* with no two blank lines in a row."""
    kept: list[str] = []
    for line in lines:
        if not (line == "" and kept and kept[-1] == ""):
            kept.append(line)
    return kept


def _question(question: str, width: int, color: bool, theme: str) -> list[str]:
    """Return the lines of *question* after ``❯``, in bold and the accent."""
    rows = _wrapped(question, width - cell_width(_PROMPT))
    indent = " " * cell_width(_PROMPT)
    shown = [_PROMPT + rows[0], *(indent + row for row in rows[1:])]
    return [_line([(row, "bold ish.accent", "")], width, color, theme) for row in shown]


def _ruled(text: str, style: str, width: int, color: bool, theme: str) -> list[str]:
    """Return the heading *text* in *style*, and a thin rule to the edge.

    Wrap a heading wider than *width*, and rule its last line.
    """
    rows = _wrapped(text, width)
    lines = [_line([(row, style, "")], width, color, theme) for row in rows[:-1]]
    rule = width - cell_width(rows[-1]) - 1
    parts = [(rows[-1], style, "")]
    if rule > 1:
        parts.append((" " + _RULE * rule, "markdown.hr", ""))
    return [*lines, _line(parts, width, color, theme)]


def _source_lines(
    sources: SourceList, width: int, color: bool, theme: str
) -> list[str]:
    """Return *sources* as one line for each file, under a heading.

    The heading counts the sources, their files, and their types. A line
    gives the numbers of the sources of its file, the file at the first
    line of its first source, their symbols, and the type at the edge. End
    with the credit of the sources, in grey.
    """
    files: dict[str, list[SourceLine]] = {}
    kinds: dict[str, int] = {}
    for source in sources.lines:
        files.setdefault(source.path, []).append(source)
        if source.kind:
            kinds[source.kind] = kinds.get(source.kind, 0) + 1
    count = len(sources.lines)
    many = "file" if len(files) == 1 else "files"
    told = (
        f"Sources · {count} cited from {len(files)} {many}"
        if sources.cited
        else f"Closest sources · {count} from {len(files)} {many}"
    )
    if kinds:
        told += ": " + ", ".join(f"{n} {kind}" for kind, n in kinds.items())
    labels = {
        path: _numbers([s.number for s in group]) for path, group in files.items()
    }
    column = max(map(len, labels.values()))
    lines = _ruled(told, "markdown.h2", width, color, theme)
    for path, group in files.items():
        parts = _row(group, labels[path].ljust(column), width)
        lines.append(_line(parts, width, color, theme))
    for credit in sources.credits:
        rows = _wrapped(credit, width)
        lines += [_line([(row, _GREY, "")], width, color, theme) for row in rows]
    return lines


def _row(
    group: Sequence[SourceLine], label: str, width: int
) -> list[tuple[str, str, str]]:
    """Return the parts of the line of one file, in *width* cells.

    Leave out the type when the file name does not fit beside it, cut a
    long path in its middle, and count the symbols or leave them out
    when they do not fit.
    """
    first = group[0]
    kind = first.kind
    left = cell_width(label) + 1
    room = width - left - (cell_width(kind) + 2 if kind else 0)
    if kind and room < cell_width(first.path.rpartition("/")[2] + first.where):
        kind = ""
        room = width - left
    place = _cut(first.path, first.where, room)
    used = left + cell_width(place)
    symbols = _symbols(group, width - used - 2 - (cell_width(kind) + 2 if kind else 0))
    middle = f"  {symbols}" if symbols else ""
    gap = width - used - cell_width(middle) - cell_width(kind)
    return [
        (label, "ish.accent", ""),
        (" ", "", ""),
        (place, "underline", first.url),
        (middle, "", ""),
        (" " * gap + kind if kind else "", _GREY, ""),
    ]


def _cut(path: str, where: str, room: int) -> str:
    """Return *path* and *where* in *room* cells, cut in the middle of the path.

    Keep the file name and the place in it, and as much of the start of
    the path as fits.
    """
    whole = path + where
    if cell_width(whole) <= room:
        return whole
    head, slash, name = path.rpartition("/")
    tail = slash + name + where
    if head and cell_width(tail) + 2 <= room:
        return _first_cells(head, room - cell_width(tail) - 1) + _CUT + tail
    return _CUT + _last_cells(name + where, room - 1)


def _numbers(numbers: Sequence[int]) -> str:
    """Return *numbers* in brackets, with a run of numbers as its ends: ``[1,3-5]``."""
    spans: list[list[int]] = []
    for number in sorted(numbers):
        if spans and number == spans[-1][1] + 1:
            spans[-1][1] = number
        else:
            spans.append([number, number])
    return "[" + ",".join(f"{a}-{b}" if a != b else f"{a}" for a, b in spans) + "]"


def _symbols(group: Sequence[SourceLine], room: int) -> str:
    """Return the symbols of the sources of one file, in *room* cells.

    Join the symbols. When they do not fit, count the sources, or leave
    the symbols out.
    """
    joined = " · ".join(dict.fromkeys(s.symbol for s in group if s.symbol))
    if cell_width(joined) <= room:
        return joined
    counted = f"{len(group)} {_PLURALS.get(group[0].kind, 'chunks')}"
    return counted if len(group) > 1 and cell_width(counted) <= room else ""


def _first_cells(text: str, size: int) -> str:
    """Return the start of *text* that fits in *size* cells."""
    kept = ""
    for char in text:
        if cell_width(kept + char) > size:
            break
        kept += char
    return kept


def _last_cells(text: str, size: int) -> str:
    """Return the end of *text* that fits in *size* cells."""
    kept = ""
    for char in reversed(text):
        if cell_width(char + kept) > size:
            break
        kept = char + kept
    return kept


def _wrapped(text: str, width: int) -> list[str]:
    """Return *text* wrapped to *width* cells, with a long word folded."""
    from rich.console import Console
    from rich.text import Text

    console = Console(file=io.StringIO(), width=width)
    rows = Text(text).wrap(console, width, overflow="fold")
    return [row.plain.rstrip() for row in rows]


def _line(
    parts: Sequence[tuple[str, str, str]], width: int, color: bool, theme: str
) -> str:
    """Return one line of *parts*, each a text, its style names, and its link.

    Link a part only with *color*, as a rendered answer does.
    """
    from rich.style import Style
    from rich.text import Text

    out = io.StringIO()
    console = _console(out, width, color, theme, {})
    line = Text()
    for words, names, url in parts:
        style = sum((console.get_style(name) for name in names.split()), Style())
        line.append(words, style + Style(link=url) if url and color else style)
    console.print(line, soft_wrap=True)
    return _trimmed(out.getvalue())


def _theme(name: str) -> tuple[dict[str, str], str]:
    """Return the styles and the code theme of the theme *name*.

    Report a name no theme answers to, and use the default theme.
    """
    if name in THEMES:
        return THEMES[name]
    _warn_unknown(name)
    return THEMES[DEFAULT_THEME]


@functools.cache
def _warn_unknown(name: str) -> None:
    """Report the unknown theme *name* once, not once for each block."""
    log.warning(
        "There is no render theme named %s. Use one of: %s",
        name,
        ", ".join(THEMES),
    )


def _drawn(
    markdown: str,
    width: int,
    color: bool,
    theme: str,
    *,
    quiet: bool = False,
    styles: Mapping[str, str] | None = None,
) -> str:
    """Return *markdown* drawn by Rich in *theme*, in grey when *quiet*.

    *styles* replace the styles of the theme with the same names.
    """
    from rich.markdown import Markdown

    out = io.StringIO()
    console = _console(
        out, width, color, theme, {**(_QUIET if quiet else {}), **(styles or {})}
    )
    code_theme = _theme(theme)[1]
    text = markdown.replace(f"]({_FILE}", f"]({_STAND_IN}")
    console.print(
        Markdown(text, hyperlinks=color, code_theme=code_theme),
        style="bright_black" if quiet else "",
    )
    shown = out.getvalue().replace(_STAND_IN, _FILE)
    return _trimmed(shown)


def _console(
    out: io.StringIO,
    width: int,
    color: bool,
    theme: str,
    styles: Mapping[str, str],
):
    """Return a Rich console that draws on *out* in *theme*, with *styles* on top."""
    from rich.console import Console
    from rich.theme import Theme

    return Console(
        file=out,
        width=width,
        force_terminal=True,
        color_system="auto" if color else None,
        no_color=not color,
        highlight=False,
        theme=Theme({**_theme(theme)[0], **styles}),
    )


def _trimmed(shown: str) -> str:
    """Return the text a console drew, with no padding at the end of a line."""
    lines = shown.rstrip("\n").split("\n")
    return "\n".join(_PADDING.sub("", line).rstrip() for line in lines)


def _prepared(
    markdown: str, linked: bool, urls: Mapping[str, str] | None = None
) -> list[tuple[str, bool]]:
    """Return the lines of *markdown* in a form that Rich reads.

    Rich knows no footnote. It reads a definition as the target of a link
    and the lines below it as code. So write each source as an item of a
    numbered list, with its details on lines of their own, and each marker
    as its number in brackets. When *linked*, the number opens the source:
    the URL of its number in *urls*, or else in the sources *markdown* lists.
    Keep each line of a fenced block as it is. A credit below the sources
    is no Markdown, so escape each mark in it. Pair each line with True
    when it belongs to a source.
    """
    lines = markdown.split("\n")
    urls = _urls(lines) if urls is None else urls
    fenced = fenced_lines(markdown)

    def marker(cited: int) -> str:
        number = str(cited)
        if linked and number in urls:
            return f"[\\[{number}\\]]({urls[number]})"
        return f"\\[{number}\\]"

    out: list[tuple[str, bool]] = []
    in_source = listed = False
    for line, code in zip(lines, fenced, strict=True):
        if code:
            in_source = False
            out.append((line, False))
            continue
        source = _SOURCE.match(line)
        if source:
            out.append((f"{source[1] or source[2]}. {source[3]}", True))
            in_source = listed = True
        elif in_source and line.startswith(" ") and line.strip():
            # A backslash ends the line above, so each detail keeps a line.
            out[-1] = (f"{out[-1][0]}\\", True)
            out.append((f"   {line.strip()}", True))
        elif listed and line.startswith(CREDIT):
            in_source = False
            out.append((_MARKUP.sub(r"\\\g<0>", line), True))
        else:
            in_source = False
            out.append((mark_citations(line, marker), False))
    return out


def _urls(lines: Sequence[str]) -> dict[str, str]:
    """Return the URL of each source that *lines* list, by its number.

    A line of a fenced block lists no source.
    """
    fenced = fenced_lines("\n".join(lines))
    found = [
        source
        for line, code in zip(lines, fenced, strict=True)
        if not code and (source := _SOURCE.match(line))
    ]
    return {source[1] or source[2]: source[4] for source in found}


# The themes of ish, which paint a background of their own. A picker takes
# one when the terminal says whether it is light or dark.
OWN_LIGHT_THEME = "ish-paper"
OWN_DARK_THEME = "ish-ink"

# The themes of Textual that paint with the colors of the terminal. They
# read on every background, so a picker takes one when light or dark is a
# guess, or when the terminal cannot show the colors of ish.
LIGHT_THEME = "ansi-light"
DARK_THEME = "ansi-dark"

# How long a terminal may take to say its background, in seconds. One
# that does not answer costs this once, at the start of a picker.
ASK_SECONDS = 0.1

# The reply of a terminal to OSC 11: its background as rgb:R/G/B, with one
# to four hex digits a color.
_BACKGROUND = re.compile(
    r"rgb:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})"
)


def tui_theme(
    named: str,
    *,
    environ: Mapping[str, str] | None = None,
    ask: Callable[[], str | None] | None = None,
) -> str:
    """Return the theme of a picker or a chat: the one *named*, or one for the terminal.

    With no name, ask the terminal for its background. When it answers, take
    the light or the dark theme of ish. Keep to the colors of the terminal
    when it does not answer, and when ``shows_palette()`` is False.
    """
    if named:
        return named
    environ = os.environ if environ is None else environ
    reply = (ask or background_reply)()
    light = is_light(environ=environ, ask=lambda: reply)
    if _BACKGROUND.search(reply or "") and shows_palette(environ):
        return OWN_LIGHT_THEME if light else OWN_DARK_THEME
    return LIGHT_THEME if light else DARK_THEME


def shows_palette(environ: Mapping[str, str]) -> bool:
    """Return True when Textual draws a palette of 256 colors or more.

    Textual reads the colors of the terminal from *environ* through Rich, so
    ask Rich too. TEXTUAL_COLOR_SYSTEM names them in place of the terminal.
    Textual drops every color when NO_COLOR is set, even when its value is
    empty.
    """
    from rich.console import Console

    if "NO_COLOR" in environ:
        return False
    named = environ.get("TEXTUAL_COLOR_SYSTEM", "auto")
    if named != "auto":
        return named in ("256", "truecolor")
    console = Console(force_terminal=True, legacy_windows=False, _environ=environ)
    return console.color_system in ("256", "truecolor")


def is_light(
    *,
    environ: Mapping[str, str] | None = None,
    ask: Callable[[], str | None] | None = None,
) -> bool:
    """Return True when the terminal draws on a light background.

    Ask the terminal with OSC 11, which most terminals answer at once. A
    terminal that does not answer may set COLORFGBG, whose last number is
    the color of the background, 7 or 15 for a light one. With neither,
    take a dark one, which most terminals have.
    """
    environ = os.environ if environ is None else environ
    reply = (ask or background_reply)()
    found = _BACKGROUND.search(reply or "")
    if found is not None:
        red, green, blue = (
            int(part, 16) / (16 ** len(part) - 1) for part in found.groups()
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue > 0.5
    *_rest, background = (environ.get("COLORFGBG") or ";").split(";")
    return background.strip() in ("7", "15")


def background_reply(tty: str = "/dev/tty", seconds: float = ASK_SECONDS) -> str | None:
    """Ask the terminal at *tty* for its background, and return what it said.

    Return None where no terminal answers in *seconds*, and on a system
    with no termios. A reply that started gets more time for its rest.

    The keys of a person arrive where the reply does. Keep them for the
    window that opens next, which takes them with ``take_typed()``.
    """
    try:
        import select
        import termios
        import tty as ttys
    except ImportError:
        return None
    try:
        handle = os.open(tty, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return None
    try:
        before = termios.tcgetattr(handle)
    except termios.error:
        os.close(handle)
        return None
    read = b""
    try:
        # TCSANOW keeps the keys that wait. TCSAFLUSH, the default, drops them.
        ttys.setcbreak(handle, termios.TCSANOW)
        os.write(handle, terminal_replies.ASK_BACKGROUND)
        until = time.monotonic() + seconds
        while terminal_replies.split(_text(read))[0] is None:
            left = max(until - time.monotonic(), 0)
            if not select.select([handle], [], [], left)[0]:
                break
            read += os.read(handle, 1024)
            if terminal_replies.is_unfinished(_text(read)):
                until = time.monotonic() + terminal_replies.REST_SECONDS
    finally:
        termios.tcsetattr(handle, termios.TCSADRAIN, before)
        os.close(handle)
    reply, typed = terminal_replies.split(_text(read))
    # This mode reads the Enter key as a line feed, and a window reads a return.
    terminal_replies.keep_typed(typed.replace("\n", "\r"))
    return reply


def _text(read: bytes) -> str:
    """Return the text of what a terminal sent."""
    return read.decode("utf-8", "replace")

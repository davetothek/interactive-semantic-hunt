"""The colors of the ``ish`` scheme, which the GUI and the TUI share.

Paper is the light mode and Ink the dark mode. The window of ``ish gui``
draws them as its scheme ``ish``, and the picker and the chat of the
terminal as the Textual themes ``ish-paper`` and ``ish-ink``. Each
front end reads its colors here, by role, so the two never drift apart.
``contrast()`` gives the ratio that both front ends hold a text to.
``keeps()`` decides for both whether a part of a selected row keeps its
color or takes the text color of the row.
``raised()`` gives the nearest color that reads on a ground, and
``code_colors()`` uses it for each color of a code style.

This module imports the standard library and Pygments alone, so either
front end can read it without the other.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pygments.style import Style
from pygments.token import (
    Comment,
    Error,
    Keyword,
    Name,
    Number,
    String,
    Text,
    Token,
)

# The contrast that a text reaches against its background, as WCAG AA
# asks of a normal text.
READABLE = 4.5

# The contrast that a color of a code style reaches, as WCAG AA asks of a part
# of the screen. A style mutes a comment on purpose, so ask for no more.
VISIBLE = 3.0

# How far ``raised()`` moves a color in one step, in hundredths of the way.
_STEP = 5

# A color as Pygments keeps it, with a ``#`` or with none.
_HEX = re.compile(r"#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")

# How far a line number is from the text color to the ground, in hundredths.
_MUTED = 45


class PaperStyle(Style):
    """The code colors of the light mode of the ``ish`` scheme."""

    name = "ish-paper"
    background_color = "#ffffff"
    line_number_color = "#6f6b64"
    styles = {
        Token: "#1d1c1a",
        Text: "#1d1c1a",
        Comment: "italic #646c75",
        Keyword: "#8250df",
        Keyword.Constant: "#0550ae",
        Name.Function: "#953800",
        Name.Class: "#953800",
        Name.Decorator: "#953800",
        Name.Builtin: "#0550ae",
        String: "#0a3069",
        Number: "#0550ae",
        Error: "#b42318",
    }


class InkStyle(Style):
    """The code colors of the dark mode of the ``ish`` scheme."""

    name = "ish-ink"
    background_color = "#1a1a19"
    line_number_color = "#8a857c"
    styles = {
        Token: "#e6e3dc",
        Text: "#e6e3dc",
        Comment: "italic #969fa9",
        Keyword: "#c9a0ff",
        Keyword.Constant: "#79c0ff",
        Name.Function: "#ffa657",
        Name.Class: "#ffa657",
        Name.Decorator: "#ffa657",
        Name.Builtin: "#79c0ff",
        String: "#9ecbff",
        Number: "#79c0ff",
        Error: "#ff7b72",
    }


@dataclass(frozen=True, slots=True)
class Palette:
    """The colors of one mode, by role, and the Pygments style of its code.

    ``primary`` is the accent of this machine, and ``secondary`` the
    accent of a server. A role that ends in ``_tint`` is the soft
    background of its color: behind a selected row, a pill, a
    notification, or a focus ring. Each color reads on its tint at 3:1,
    as an icon needs. A text on the tint of an accent keeps the accent
    only where ``keeps()`` allows it. ``test_theme.TestContrast`` holds
    every pair the window shows.
    ``syntax`` names a Pygments style, or is the class of one.
    """

    # The page, and a pane on it: a card, a menu, the footer.
    background: str
    panel: str
    # The inside of an input field.
    field: str
    # The line around a pane or a field, and the softer line between rows.
    border: str
    divider: str
    # The background of a pill: a filter, a kind, a status.
    chip: str
    text: str
    muted: str
    primary: str
    primary_tint: str
    secondary: str
    secondary_tint: str
    accent: str
    # The colors of a status, and the background of its pill or notification.
    positive: str
    positive_tint: str
    negative: str
    negative_tint: str
    warning: str
    warning_tint: str
    # The shadow under a menu, a card, or a dialog, as a CSS color.
    lift: str
    syntax: str | type[Style]


# Paper: warm off-white surfaces, near-black text, an orange accent for
# this machine and a teal one for a server.
PAPER = Palette(
    background="#f7f6f3",
    panel="#ffffff",
    field="#ffffff",
    border="#e6e3dd",
    divider="#eeebe5",
    chip="#f1efea",
    text="#1d1c1a",
    muted="#64605a",
    primary="#b4460a",
    primary_tint="#fceee4",
    secondary="#0b6e7f",
    secondary_tint="#e2f1f3",
    accent="#8250df",
    positive="#257a3a",
    positive_tint="#e8f3ea",
    negative="#b42318",
    negative_tint="#f8e9e8",
    warning="#956400",
    warning_tint="#f5f0e6",
    lift="rgba(29, 28, 26, 0.14)",
    syntax=PaperStyle,
)

# Ink: the dark mode of Paper.
INK = Palette(
    background="#121212",
    panel="#1a1a19",
    field="#222220",
    border="#2c2b29",
    divider="#252422",
    chip="#2a2927",
    text="#eceae4",
    muted="#a09b91",
    primary="#f0894a",
    primary_tint="#35241a",
    secondary="#4fb8c9",
    secondary_tint="#14302f",
    accent="#c9a0ff",
    positive="#5cc27a",
    positive_tint="#1b2e21",
    negative="#ff7b72",
    negative_tint="#432b29",
    warning="#d29922",
    warning_tint="#3b311b",
    lift="rgba(0, 0, 0, 0.45)",
    syntax=InkStyle,
)


def contrast(foreground: str, background: str) -> float:
    """Return the contrast ratio of two colors ``#rrggbb``, as WCAG 2 defines it."""
    lighter, darker = sorted(
        (_luminance(foreground), _luminance(background)), reverse=True
    )
    return (lighter + 0.05) / (darker + 0.05)


def keeps(color: str, background: str, fallback: str | None) -> bool:
    """Return whether a text in *color* keeps that color on *background*.

    A selected or highlighted row draws a part in its own color when the
    color reaches ``READABLE``. Else the part takes *fallback*, the color
    of a text that the surface pairs with *background*. Some surfaces
    pair a fallback below ``READABLE``, and there a color that reads at
    least as well stays. A fallback of None has no value to measure, such
    as a color of the terminal, so it counts as the best contrast.
    """
    need = READABLE
    if fallback is not None:
        need = min(need, contrast(fallback, background))
    return contrast(color, background) >= need


def readable(color: str, background: str, fallback: str) -> str:
    """Return the color of a text in *color* on *background*, as ``keeps()`` decides."""
    return color if keeps(color, background, fallback) else fallback


def raised(color: str, *grounds: str, need: float = READABLE) -> str:
    """Return *color*, or the nearest color that reaches *need* on each of *grounds*.

    Move the color toward black or white, the one that reads better on all of
    *grounds*, and stop at the first step that reads.
    """

    def worst(shown: str) -> float:
        return min(contrast(shown, ground) for ground in grounds)

    end = max(("#000000", "#ffffff"), key=worst)
    steps = (_mixed(color, end, part) for part in range(0, 100, _STEP))
    return next((shown for shown in steps if worst(shown) >= need), end)


def muted(text: str, *grounds: str) -> str:
    """Return the color of a line number beside a text in *text* on *grounds*."""
    return raised(_mixed(text, grounds[0], _MUTED), *grounds)


def _mixed(color: str, other: str, part: int) -> str:
    """Return *color* with *part* hundredths of the way to *other*."""
    pairs = zip(_channels(color), _channels(other), strict=True)
    return "#" + "".join(f"{round(a + (b - a) * part / 100):02x}" for a, b in pairs)


@dataclass(frozen=True, slots=True)
class CodeColors:
    """The colors of code on its ground: a Pygments style, and what goes beside it.

    *style* holds the colors of the tokens. *text* is the color of a token with
    none of its own and of the number of a marked line. *number* is the color of
    each other line number.
    """

    style: type[Style]
    text: str
    number: str


def measured(color: str) -> bool:
    """Return True when *color* names its red, green, and blue in hex digits.

    A style may also name a color of CSS or of a terminal, which has no value here.
    """
    return _HEX.fullmatch(color) is not None


def code_colors(style: type[Style], *grounds: str, text: str = "") -> CodeColors:
    """Return the colors of *style* as they read on each of *grounds*.

    With no ground, take the background of *style* itself. A token with a
    background of its own reads on that one. A style that names no color for a
    text gets *text*, or the one of Paper or of Ink. A color that ``measured()``
    does not know stays as it is, and each ground must be one that it knows.
    A line number is the text color, muted, because some styles name one that
    is stronger than their text.
    """
    grounds = grounds or (_full(style.background_color),)
    named = style.style_for_token(Token)["color"]
    own = text or max((PAPER.text, INK.text), key=lambda c: contrast(c, grounds[0]))
    text = raised(_full(named) if measured(named or "") else own, *grounds)
    fitted = {token: _fitted(look, grounds) for token, look in style}
    fitted[Token] = f"noinherit {text}"
    shown = type(style.__name__, (Style,), {"styles": fitted})
    shown.background_color = _full(style.background_color)
    return CodeColors(shown, text, muted(text, *grounds))


def _fitted(look: Mapping[str, Any], grounds: tuple[str, ...]) -> str:
    """Return *look*, how a style draws a token, with a color that reads."""
    words = ["noinherit", *(k for k in ("bold", "italic", "underline") if look[k])]
    known = True
    if look["bgcolor"]:
        known = measured(look["bgcolor"])
        grounds = (_full(look["bgcolor"]),)
        words.append(f"bg:{grounds[0]}")
    if look["border"]:
        words.append(f"border:{_full(look['border'])}")
    if look["color"]:
        color = _full(look["color"])
        known = known and measured(color)
        words.append(raised(color, *grounds, need=VISIBLE) if known else color)
    return " ".join(words)


def _full(color: str) -> str:
    """Return *color* of Pygments, such as ``fff`` or ``#FFF``, as ``#rrggbb``.

    A color that ``measured()`` does not know stays as it is.
    """
    if not measured(color):
        return color
    digits = color.lstrip("#").lower()
    return "#" + ("".join(d * 2 for d in digits) if len(digits) == 3 else digits)


def _channels(color: str) -> list[int]:
    """Return the red, the green, and the blue of a color ``#rrggbb``."""
    return [int(color[start : start + 2], 16) for start in (1, 3, 5)]


def _luminance(color: str) -> float:
    """Return the relative luminance of a color ``#rrggbb``."""
    channels = []
    for channel in _channels(color):
        value = channel / 255
        linear = value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        channels.append(linear)
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue

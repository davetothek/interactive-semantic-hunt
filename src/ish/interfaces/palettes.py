"""The colors of the ``ish`` scheme, which the GUI and the TUI share.

Paper is the light mode and Ink the dark mode. The window of ``ish gui``
draws them as its scheme ``ish``, and the picker and the chat of the
terminal as the Textual themes ``ish-paper`` and ``ish-ink``. Each
front end reads its colors here, by role, so the two never drift apart.
``contrast()`` gives the ratio that both front ends hold a text to.
``keeps()`` decides for both whether a part of a selected row keeps its
color or takes the text color of the row.

This module imports the standard library and Pygments alone, so either
front end can read it without the other.
"""

from dataclasses import dataclass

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


class PaperStyle(Style):
    """The code colors of the light mode of the ``ish`` scheme."""

    name = "ish-paper"
    background_color = "#ffffff"
    highlight_color = "#fff3cc"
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
    highlight_color = "#3a3220"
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
    # The background of a highlighted line of code.
    highlight: str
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
    highlight="#fff3cc",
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
    highlight="#3a3220",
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


def _luminance(color: str) -> float:
    """Return the relative luminance of a color ``#rrggbb``."""
    channels = []
    for start in (1, 3, 5):
        value = int(color[start : start + 2], 16) / 255
        linear = value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        channels.append(linear)
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue

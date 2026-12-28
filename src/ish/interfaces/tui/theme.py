"""The themes the picker and the chat of the TUI share.

Both apps step through the same themes, and read source in the same
Pygments colors, so a person sees one look in both. Two themes are
ish's own, ``ish-paper`` and ``ish-ink``. They take the palettes of the
GUI scheme ``ish`` from ``ish.interfaces.palettes``. The ANSI themes of
Textual stay, because they paint with the colors of the terminal.
``readable()`` gives each part of the highlighted row of a list a color
that reads on the highlight, in every theme, and ``ReadableList`` draws
its highlighted row through it.
"""

from collections.abc import Mapping
from pathlib import Path

from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from rich.syntax import PygmentsSyntaxTheme, SyntaxTheme
from textual.app import App
from textual.filter import dim_color
from textual.strip import Strip
from textual.theme import Theme
from textual.widgets import OptionList

from ish.interfaces.palettes import INK, PAPER, Palette, keeps, muted, raised
from ish.settings import set_above_the_user

# The Pygments themes the preview reads the source in. A Textual theme
# says whether the terminal is dark, not which colors Pygments knows,
# so the pair is named here.
DARK_SYNTAX = "gruvbox-dark"
LIGHT_SYNTAX = "gruvbox-light"

# The option that keeps the theme.
OPTION = "tui_theme"

# The key of the meta of a part that holds no text, such as the track
# of a score bar. The highlighted row keeps the color of such a part.
NO_TEXT = "no_text"


def readable(style: Style, cursor: Style) -> Style:
    """Return *style* as the highlighted row of a list draws it.

    *cursor* is the style of the highlighted row. ``keeps()`` of
    ``ish.interfaces.palettes`` decides whether a color stays on the
    background of the row. Else the color gives way to the foreground of
    *cursor*. The GUI follows the same rule. A terminal dims a color by
    a factor of its own. So replace dim with the color that Textual
    gives it, and check that color. A color of the terminal, as an ANSI
    theme gives, has no value to check. Draw it in the foreground of
    *cursor*.
    """
    background = style.bgcolor or cursor.bgcolor
    color = style.color or cursor.color
    if background is not None and color is not None:
        if background.triplet is not None and color.triplet is not None:
            shown = dim_color(background, color) if style.dim else color
            behind = background.get_truecolor().hex
            if keeps(shown.get_truecolor().hex, behind, _hex(cursor.color)):
                return style + Style(color=shown, dim=False)
    return style + Style(color=cursor.color, dim=False)


def _hex(color: Color | None) -> str | None:
    """Return *color* as ``#rrggbb``, or None for a color of the terminal."""
    if color is None or color.triplet is None:
        return None
    return color.triplet.hex


class ReadableList(OptionList):
    """An option list whose highlighted row reads on the highlight.

    Draw each part of the highlighted row in the color that
    ``readable()`` gives. A part whose meta holds ``NO_TEXT`` keeps its
    color. A row that is not highlighted keeps its colors.
    """

    def render_line(self, y: int) -> Strip:
        line = super().render_line(y)
        # Every row of these lists is one line high.
        if self.highlighted is None or self.scroll_offset.y + y != self.highlighted:
            return line
        cursor = self.get_component_rich_style("option-list--option-highlighted")
        return Strip(
            [
                segment
                if segment.style is None or segment.style.meta.get(NO_TEXT)
                else Segment(segment.text, readable(segment.style, cursor))
                for segment in self.highlighted_parts(line)
            ]
        )

    def highlighted_parts(self, line: Strip) -> list[Segment]:
        """Return the parts of the highlighted *line*, before the rule colors them."""
        return list(line)


def _theme(name: str, palette: Palette, *, dark: bool) -> Theme:
    """Return the Textual theme *name*, in the colors of *palette*.

    Set the variables the picker and the chat read by name, so each
    widget draws in the role the palette gives it: a muted text, a
    marked line, the selected row, and a border without focus.
    """
    p = palette
    syntax = p.syntax
    faint = getattr(syntax, "line_number_color", p.muted)
    return Theme(
        name=name,
        primary=p.primary,
        secondary=p.secondary,
        accent=p.primary,
        foreground=p.text,
        background=p.background,
        surface=p.background,
        panel=p.chip,
        success=p.positive,
        warning=p.warning,
        error=p.negative,
        dark=dark,
        variables={
            "text-muted": p.muted,
            "text-disabled": faint,
            "border": p.primary,
            "border-blurred": p.border,
            "block-cursor-background": p.primary_tint,
            "block-cursor-foreground": p.text,
            "block-cursor-text-style": "bold",
            "block-cursor-blurred-background": p.primary_tint,
            "block-cursor-blurred-foreground": p.text,
            "block-hover-background": p.chip,
            "input-cursor-background": p.primary,
            "input-cursor-foreground": p.background,
            "input-selection-background": p.primary_tint,
            "scrollbar": p.border,
            "scrollbar-hover": p.primary,
            "scrollbar-active": p.primary,
            "scrollbar-background": p.background,
            "scrollbar-background-hover": p.background,
            "scrollbar-background-active": p.background,
            "scrollbar-corner-color": p.background,
            "footer-key-foreground": p.primary,
        },
    )


# The Textual themes of ish, and the palette of each.
_PALETTES = {"ish-paper": (PAPER, False), "ish-ink": (INK, True)}

THEMES = tuple(
    _theme(name, palette, dark=dark) for name, (palette, dark) in _PALETTES.items()
)
"""The Textual themes of ish, which every app of the TUI registers."""


def register_themes(app: App) -> None:
    """Make the themes of ish available to *app*, beside those of Textual."""
    for theme in THEMES:
        app.register_theme(theme)


def syntax_theme(app: App) -> str | SyntaxTheme:
    """Return the Pygments theme that pairs with the active theme of *app*.

    A theme of ish reads source in the code colors of its palette. Any
    other theme reads it in Gruvbox, dark or light as the theme is. A
    dark code block under a light theme reads as a pane that failed to
    draw.
    """
    own = _PALETTES.get(app.theme)
    if own is not None:
        return PygmentsSyntaxTheme(own[0].syntax)
    return DARK_SYNTAX if app.current_theme.dark else LIGHT_SYNTAX


def number_colors(variables: Mapping[str, str]) -> dict[str, str]:
    """Return the variables of the line numbers of the preview, from those of a theme.

    ``line-number`` stands back from the text, and ``line-number-hit`` is the
    accent, moved until it reads on the background. The colors of the terminal
    have no value to measure, so they stay as the theme names them.
    """
    ground, text, accent = (
        variables[name] for name in ("background", "foreground", "accent")
    )
    if not (ground.startswith("#") and text.startswith("#")):
        return {"line-number": variables["text-disabled"], "line-number-hit": accent}
    return {
        "line-number": muted(text.lower(), ground.lower()),
        "line-number-hit": raised(accent.lower(), ground.lower()),
    }


class ThemeKeeper:
    """Keep the theme a person chose in an app, for the next start.

    Write it once, as the app ends, and only when it changed. A person
    steps through many themes to find one, and one write for each step
    would rewrite the file of the user each time. The config of the
    tree at *tree* is the one the app loaded. When a source above the
    file of the user sets the theme, write nothing, and name the source
    at the first step.
    """

    def __init__(
        self,
        app: App,
        tree: Path,
        *,
        named: str | Path | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.app = app
        self.tree = tree
        self.named = named
        self.environ = environ
        self.first: str | None = None
        self._told = False

    def start(self) -> None:
        """Remember the theme the app starts in."""
        self.first = self.app.theme

    def step(self) -> None:
        """Draw the app in the next registered theme, and name it."""
        app = self.app
        names = sorted(app.available_themes)
        app.theme = names[(names.index(app.theme) + 1) % len(names)]
        app.notify(f"Theme: {app.theme}")
        setter = self._setter()
        if setter is not None and not self._told:
            self._told = True
            app.notify(
                f"{setter} sets {OPTION}, so the next start takes that theme.",
                severity="warning",
            )

    def _setter(self) -> str | None:
        """Return the source that sets the theme over the file of the user."""
        return set_above_the_user(
            OPTION, start=self.tree, named=self.named, environ=self.environ
        )

    def keep(self) -> str:
        """Write the theme to the file of the user, when it changed.

        Return why the theme could not be kept, or nothing. The app is
        ending, and Textual holds stderr while it runs, so the caller
        writes the reason after the app has left the screen.

        Import the writer here. It loads tomlkit, which a picker must not
        pay for at the start.
        """
        theme = self.app.theme
        if self.first is None or theme == self.first or self._setter() is not None:
            return ""
        from ish import config_file
        from ish.settings import ConfigError, user_config_path

        try:
            config_file.write(user_config_path(), OPTION, theme)
        except (ConfigError, OSError) as exc:
            return f"Cannot keep the theme {theme}: {exc}"
        return ""

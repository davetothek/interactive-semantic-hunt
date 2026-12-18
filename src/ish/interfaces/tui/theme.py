"""The themes the picker and the chat of the TUI share.

Both apps step through the same themes, and read source in the same
Pygments colors, so a person sees one look in both. Two themes are
ish's own, ``ish-paper`` and ``ish-ink``. They take the palettes of the
GUI scheme ``ish`` from ``ish.interfaces.palettes``. The ANSI themes of
Textual stay, because they paint with the colors of the terminal.
"""

from collections.abc import Mapping
from pathlib import Path

from rich.syntax import PygmentsSyntaxTheme, SyntaxTheme
from textual.app import App
from textual.theme import Theme

from ish.interfaces.palettes import INK, PAPER, Palette
from ish.settings import set_above_the_user

# The Pygments themes the preview reads the source in. A Textual theme
# says whether the terminal is dark, not which colors Pygments knows,
# so the pair is named here.
DARK_SYNTAX = "gruvbox-dark"
LIGHT_SYNTAX = "gruvbox-light"

# The option that keeps the theme.
OPTION = "tui_theme"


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
            "warning-muted": p.highlight,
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
        from ish.interfaces import config_file
        from ish.settings import ConfigError, user_config_path

        try:
            config_file.write(user_config_path(), OPTION, theme)
        except (ConfigError, OSError) as exc:
            return f"Cannot keep the theme {theme}: {exc}"
        return ""

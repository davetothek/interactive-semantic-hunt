"""The themes the picker and the chat of the TUI share.

Both apps step through the same themes, and read source in the same
Pygments colors, so a person sees one look in both.
"""

from textual.app import App

# The Pygments themes the preview reads the source in. A Textual theme
# says whether the terminal is dark, not which colors Pygments knows,
# so the pair is named here.
DARK_SYNTAX = "gruvbox-dark"
LIGHT_SYNTAX = "gruvbox-light"


def syntax_theme(app: App) -> str:
    """Return the Pygments theme that pairs with the active theme of *app*.

    A dark code block under a light theme reads as a pane that
    failed to draw.
    """
    return DARK_SYNTAX if app.current_theme.dark else LIGHT_SYNTAX


def next_theme(app: App) -> None:
    """Draw *app* in the next registered theme, and name it."""
    names = sorted(app.available_themes)
    app.theme = names[(names.index(app.theme) + 1) % len(names)]
    app.notify(f"Theme: {app.theme}")

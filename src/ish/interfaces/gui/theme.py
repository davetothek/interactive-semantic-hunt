"""The color schemes of the GUI, each in a dark and a light mode, and their code.

Every color of the window is here. A view names a role, such as
``--ish-muted``, and never a color, so the two modes stay one theme.
Quasar marks the body ``body--dark`` or ``body--light``, the window
marks it ``ish-scheme-NAME``, and the CSS keys each scheme and mode on
those classes. A change of mode, by the person or by the
operating system, then needs no new style.
"""

import configparser
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from pathlib import Path

from pygments.formatters.html import HtmlFormatter
from pygments.styles import get_all_styles

MODES = ("system", "dark", "light")

# The Material icon that shows each mode on the toggle.
ICONS = {"system": "brightness_auto", "dark": "dark_mode", "light": "light_mode"}

# The class of a block of highlighted code, which the syntax colors key on.
CODE_CLASS = "ish-code"


@dataclass(frozen=True, slots=True)
class Palette:
    """The colors of one mode, by role, and the Pygments style of its code."""

    background: str
    panel: str
    border: str
    text: str
    muted: str
    primary: str
    secondary: str
    accent: str
    positive: str
    negative: str
    warning: str
    syntax: str


DARK = Palette(
    background="#1d2021",
    panel="#282828",
    border="#3c3836",
    text="#ebdbb2",
    muted="#a89984",
    primary="#fabd2f",
    secondary="#83a598",
    accent="#d3869b",
    positive="#b8bb26",
    negative="#fb4934",
    warning="#fe8019",
    syntax="gruvbox-dark",
)

LIGHT = Palette(
    background="#f9f5d7",
    panel="#fbf1c7",
    border="#d5c4a1",
    text="#3c3836",
    muted="#7c6f64",
    primary="#b57614",
    secondary="#076678",
    accent="#8f3f71",
    positive="#79740e",
    negative="#9d0006",
    warning="#af3a03",
    syntax="gruvbox-light",
)

SOLARIZED_DARK = Palette(
    background="#002b36",
    panel="#073642",
    border="#586e75",
    text="#93a1a1",
    muted="#839496",
    primary="#b58900",
    secondary="#268bd2",
    accent="#d33682",
    positive="#859900",
    negative="#dc322f",
    warning="#cb4b16",
    syntax="solarized-dark",
)

SOLARIZED_LIGHT = Palette(
    background="#fdf6e3",
    panel="#eee8d5",
    border="#93a1a1",
    text="#586e75",
    muted="#839496",
    primary="#b58900",
    secondary="#268bd2",
    accent="#d33682",
    positive="#859900",
    negative="#dc322f",
    warning="#cb4b16",
    syntax="solarized-light",
)

NORD_DARK = Palette(
    background="#2e3440",
    panel="#3b4252",
    border="#4c566a",
    text="#eceff4",
    muted="#7b88a1",
    primary="#88c0d0",
    secondary="#81a1c1",
    accent="#b48ead",
    positive="#a3be8c",
    negative="#bf616a",
    warning="#d08770",
    syntax="nord",
)

NORD_LIGHT = Palette(
    background="#eceff4",
    panel="#e5e9f0",
    border="#d8dee9",
    text="#2e3440",
    muted="#4c566a",
    primary="#5e81ac",
    secondary="#81a1c1",
    accent="#b48ead",
    positive="#a3be8c",
    negative="#bf616a",
    warning="#d08770",
    syntax="friendly",
)

CATPPUCCIN_DARK = Palette(
    background="#1e1e2e",
    panel="#313244",
    border="#45475a",
    text="#cdd6f4",
    muted="#a6adc8",
    primary="#cba6f7",
    secondary="#89b4fa",
    accent="#f5c2e7",
    positive="#a6e3a1",
    negative="#f38ba8",
    warning="#fab387",
    syntax="one-dark",
)

CATPPUCCIN_LIGHT = Palette(
    background="#eff1f5",
    panel="#e6e9ef",
    border="#ccd0da",
    text="#4c4f69",
    muted="#6c6f85",
    primary="#8839ef",
    secondary="#1e66f5",
    accent="#ea76cb",
    positive="#40a02b",
    negative="#d20f39",
    warning="#fe640b",
    syntax="tango",
)

# Each scheme, with its dark and its light palette. ``gui_scheme`` names
# one, and Gruvbox is the default.
SCHEMES = {
    "gruvbox": (DARK, LIGHT),
    "solarized": (SOLARIZED_DARK, SOLARIZED_LIGHT),
    "nord": (NORD_DARK, NORD_LIGHT),
    "catppuccin": (CATPPUCCIN_DARK, CATPPUCCIN_LIGHT),
}

# Every Pygments style, which ``gui_code_style`` may name.
CODE_STYLES = tuple(sorted(get_all_styles()))

# The roles Quasar draws its own components in.
_QUASAR = ("primary", "secondary", "accent", "positive", "negative", "warning")


def next_mode(mode: str) -> str:
    """Return the mode after *mode*, in the order of ``MODES``."""
    index = MODES.index(mode) if mode in MODES else -1
    return MODES[(index + 1) % len(MODES)]


def dark_of(mode: str, system: bool | None = None) -> bool | None:
    """Return the value of a NiceGUI dark mode for *mode*.

    For ``system``, return *system*, the mode the desktop prefers, when
    it is known. None leaves the choice to the webview, which follows
    the operating system. An unknown mode is ``system`` too, because the
    theme is the one thing a window can always show.
    """
    return {"dark": True, "light": False}.get(mode, system)


def desktop_prefers_dark(
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> bool | None:
    """Return True when a Linux desktop prefers dark, False for light, None if unsure.

    A webview reads the preference through xdg-desktop-portal, which a
    window manager such as sway often does not run. Read what the
    desktop says instead: ``GTK_THEME``, then the color scheme of
    gsettings, then the GTK settings file. Return None elsewhere, where
    the webview reads the operating system itself.
    """
    if not platform.startswith("linux"):
        return None
    environ = os.environ if environ is None else environ
    variant = environ.get("GTK_THEME", "").rpartition(":")[2].lower()
    if variant in ("dark", "light"):
        return variant == "dark"
    scheme = _gsettings("color-scheme", run)
    if scheme in ("prefer-dark", "prefer-light"):
        return scheme == "prefer-dark"
    home = environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    for version in ("gtk-4.0", "gtk-3.0"):
        settings = _gtk_settings(Path(home) / version / "settings.ini")
        if settings.get("gtk-application-prefer-dark-theme", "").lower() in (
            "1",
            "true",
        ):
            return True
        if "dark" in settings.get("gtk-theme-name", "").lower():
            return True
    return None


def _gsettings(key: str, run: Callable[..., subprocess.CompletedProcess]) -> str:
    """Return a value of the GNOME interface settings, or nothing."""
    try:
        done = run(
            ["gsettings", "get", "org.gnome.desktop.interface", key],
            capture_output=True,
            text=True,
            timeout=1,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip().strip("'") if done.returncode == 0 else ""


def _gtk_settings(path: Path) -> dict[str, str]:
    """Return the keys of a GTK settings file, or nothing when it cannot be read."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding="utf-8")
    except (OSError, configparser.Error):
        return {}
    return dict(parser["Settings"]) if parser.has_section("Settings") else {}


def scheme_class(name: str) -> str:
    """Return the class of the body that shows scheme *name*.

    An unknown name shows Gruvbox, because a window always shows a theme.
    """
    return f"ish-scheme-{name if name in SCHEMES else 'gruvbox'}"


def style_class(name: str) -> str:
    """Return the class of the body that shows code in Pygments style *name*."""
    return f"ish-style-{name}"


def css() -> str:
    """Return the style sheet of every scheme in both modes."""
    parts = []
    for name, (dark, light) in SCHEMES.items():
        parts.append(_mode(f".{scheme_class(name)}.body--dark", dark))
        parts.append(_mode(f".{scheme_class(name)}.body--light", light))
    return "\n".join([*parts, _BASE])


def code_css(style: str) -> str:
    """Return the code colors of Pygments style *style*, over those of the scheme.

    The selector repeats the class, so it outweighs the selector of a
    scheme, which names two classes of the body.
    """
    selector = "." + ".".join([style_class(style)] * 3)
    return HtmlFormatter(style=style).get_style_defs(f"{selector} .{CODE_CLASS}")


def _mode(selector: str, palette: Palette) -> str:
    """Return the variables and the code colors of one mode."""
    roles = [
        f"--ish-{f.name}: {getattr(palette, f.name)};"
        for f in fields(palette)
        if f.name != "syntax"
    ]
    quasar = [f"--q-{name}: {getattr(palette, name)};" for name in _QUASAR]
    # Quasar draws a dark page and a dark card in its own dark gray.
    quasar += [f"--q-dark: {palette.panel};", f"--q-dark-page: {palette.background};"]
    code = HtmlFormatter(style=palette.syntax).get_style_defs(
        f"{selector} .{CODE_CLASS}"
    )
    return f"{selector} {{ {' '.join(roles + quasar)} }}\n{code}"


# The page never scrolls. Each pane scrolls inside itself, so a small
# window shows no scroll bar around the whole window.
_BASE = f"""
html, body {{ height: 100%; overflow: hidden; }}
body {{ background: var(--ish-background); color: var(--ish-text); }}
.q-footer {{ height: 40px; }}
.ish-main {{ height: calc(100dvh - 40px); }}
.ish-main .q-tab-panels, .ish-main .q-tab-panel {{ height: 100%; }}
.ish-view {{
  display: flex; flex-direction: column; overflow: hidden; min-height: 0;
}}
.ish-view .q-splitter {{ flex: 1 1 auto; min-height: 0; }}
.q-splitter__panel {{ overflow: auto; min-height: 0; min-width: 0; }}
.ish-chat {{ min-height: 0; overflow-x: hidden; }}
/* The list of sources sits on top, as tall as it is up to 40 %, and
   the text of a source fills the rest just below it. Each scrolls
   alone, so showing a source moves nothing. */
.ish-sidebar {{ overflow: hidden; }}
.ish-source-box {{ flex: 0 0 auto; max-height: 40%; overflow-y: auto; }}
.ish-source-list {{ overflow-x: hidden; }}
.ish-source-preview {{ flex: 1 1 0; min-height: 0; overflow-y: auto; }}
/* Quasar scrolls a splitter half both ways in rules of its own. The
   tail of a chat bubble reaches past its edge, which gave a scroll bar
   across the bottom, so the halves scroll down only. */
.ish-view .q-splitter__before, .ish-view .q-splitter__after,
.ish-view .q-splitter__panel, .ish-main .q-tab-panel {{
  overflow-x: hidden !important;
}}
.ish-setting + .ish-setting {{ border-top: 1px solid var(--ish-border); }}
.ish-level-ok {{ color: var(--ish-positive); }}
.ish-level-warn {{ color: var(--ish-warning); }}
.ish-level-fail {{ color: var(--ish-negative); }}
.ish-level-info {{ color: var(--ish-muted); }}
/* A flex child is as wide as its widest content unless it may shrink.
   A wide table or a long line then pushes the whole window, so every
   pane may shrink, text wraps, and a table scrolls in its own box. */
.ish-main > *, .ish-main .q-tab-panels, .ish-main .q-tab-panel,
.ish-view, .ish-view * {{ min-width: 0; }}
/* The icon bar of the views never shrinks, however wide a view is. */
.ish-main > .q-tabs {{ flex: 0 0 auto; min-width: max-content !important; }}
.q-message, .q-message-text, .q-message-text-content {{
  max-width: 100%; min-width: 0;
}}
.ish-answer {{ max-width: 100%; overflow-wrap: anywhere; line-height: 1.5; }}
/* A table wraps its cells to the width of the reply and never scrolls. */
.ish-answer table {{ width: 100%; table-layout: auto; }}
.ish-answer td, .ish-answer th {{ overflow-wrap: anywhere; vertical-align: top; }}
/* Tailwind resets lists, headings, and paragraphs. An answer needs them. */
.ish-answer p {{ margin: 0.4em 0; }}
.ish-answer ul {{ list-style: disc; padding-left: 1.5em; margin: 0.4em 0; }}
.ish-answer ol {{ list-style: decimal; padding-left: 1.5em; margin: 0.4em 0; }}
.ish-answer li {{ margin: 0.15em 0; }}
.ish-answer li > ul, .ish-answer li > ol {{ margin: 0.1em 0; }}
.ish-answer blockquote {{
  border-left: 3px solid var(--ish-border); padding-left: 0.8em;
  color: var(--ish-muted); margin: 0.4em 0;
}}
.ish-answer hr {{
  border: 0; border-top: 1px solid var(--ish-border); margin: 0.6em 0;
}}
.ish-answer strong {{ font-weight: 600; }}
.ish-answer em {{ font-style: italic; }}
.ish-panel {{ background: var(--ish-panel); border: 1px solid var(--ish-border); }}
.ish-muted {{ color: var(--ish-muted); }}
.ish-said {{ font-family: monospace; white-space: pre-wrap; overflow-wrap: anywhere; }}
.ish-hit {{ color: var(--ish-warning); }}
.ish-selected {{ background: var(--ish-border); }}
.{CODE_CLASS} {{ background: var(--ish-panel); font-family: monospace; }}
.{CODE_CLASS} {{ max-width: 100%; }}
.{CODE_CLASS} pre {{
  margin: 0; white-space: pre-wrap; overflow-wrap: anywhere;
  font-family: monospace;
}}
.ish-line {{
  display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  max-width: 100%;
}}
.ish-source {{ min-height: 0; padding: 1px 4px; }}
.{CODE_CLASS} .linenos {{ color: var(--ish-muted); padding-right: 1em; }}
.q-tab--active {{ color: var(--ish-primary); }}
.q-message-text {{ color: var(--ish-panel); }}
.q-message-text--sent {{ color: var(--ish-border); }}
.q-message-text-content {{ color: var(--ish-text); }}
.q-message-name {{ color: var(--ish-muted); }}
.ish-answer table {{ border-collapse: collapse; margin: 0.5em 0; }}
.ish-answer th, .ish-answer td {{
  border: 1px solid var(--ish-border); padding: 2px 8px; text-align: left;
}}
.ish-answer th {{ background: var(--ish-background); }}
.ish-answer td:first-child {{ font-family: monospace; }}
.ish-answer code {{
  font-family: monospace; background: var(--ish-background); padding: 0 3px;
}}
.ish-answer pre {{
  background: var(--ish-background); padding: 6px;
  white-space: pre-wrap; overflow-wrap: anywhere;
}}
.ish-answer h1 {{ font-size: 1.3em; font-weight: 600; margin: 0.7em 0 0.3em; }}
.ish-answer h2 {{ font-size: 1.15em; font-weight: 600; margin: 0.7em 0 0.3em; }}
.ish-answer h3, .ish-answer h4 {{
  font-size: 1em; font-weight: 600; margin: 0.6em 0 0.2em;
}}
.ish-answer a {{ color: var(--ish-secondary); }}
"""

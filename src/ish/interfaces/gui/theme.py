"""The color schemes of the GUI, each in a dark and a light mode, and their code.

Every color of the window is here. A view names a role, such as
``--ish-muted``, and never a color, so the two modes stay one theme.
Quasar marks the body ``body--dark`` or ``body--light``, the window
marks it ``ish-scheme-NAME``, and the CSS keys each scheme and mode on
those classes. A change of mode, by the person or by the
operating system, then needs no new style.

The base style sheet gives the Quasar components one look in every
scheme: flat, rounded, thin lines, labels in sentence case, and no
ripple. It names roles alone, so a scheme changes only its palette.
"""

import configparser
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from pathlib import Path

from pygments.formatters.html import HtmlFormatter
from pygments.style import Style
from pygments.styles import get_all_styles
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

MODES = ("system", "dark", "light")

# The Material icon that shows each mode on the toggle.
ICONS = {"system": "brightness_auto", "dark": "dark_mode", "light": "light_mode"}

# The class of a block of highlighted code, which the syntax colors key on.
CODE_CLASS = "ish-code"

# The fonts of the window: Inter and JetBrains Mono where they are
# installed, else the fonts of the system. The window loads no font file,
# so it works offline.
TEXT_FONT = '"Inter", system-ui, "Segoe UI", Roboto, sans-serif'
CODE_FONT = '"JetBrains Mono", ui-monospace, "SF Mono", Menlo, Consolas, monospace'


class PaperStyle(Style):
    """The code colors of the light mode of the ``ish`` scheme."""

    name = "ish-paper"
    background_color = "#ffffff"
    highlight_color = "#fff3cc"
    line_number_color = "#6f6b64"
    styles = {
        Token: "#1d1c1a",
        Text: "#1d1c1a",
        Comment: "italic #6e7781",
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
        Comment: "italic #8b949e",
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
    notification, or a focus ring. Each color reads on its tint, and
    ``test_theme.TestContrast`` holds every pair the window shows.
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

DARK = Palette(
    background="#1d2021",
    panel="#282828",
    field="#32302f",
    border="#3c3836",
    divider="#32302f",
    chip="#363332",
    text="#ebdbb2",
    muted="#a89984",
    primary="#fe8019",
    primary_tint="#3e2d1c",
    secondary="#83a598",
    secondary_tint="#2a3431",
    accent="#d3869b",
    positive="#b8bb26",
    positive_tint="#32361e",
    negative="#fc7565",
    negative_tint="#4e2e2a",
    warning="#fabd2f",
    warning_tint="#4e4329",
    highlight="#363332",
    lift="rgba(0, 0, 0, 0.45)",
    syntax="gruvbox-dark",
)

LIGHT = Palette(
    background="#f2e5bc",
    panel="#f9f5d7",
    field="#fbf1c7",
    border="#d5c4a1",
    divider="#e3d3ad",
    chip="#ebdbb2",
    text="#282828",
    muted="#5d5550",
    primary="#af3a03",
    primary_tint="#f6ddbf",
    secondary="#076678",
    secondary_tint="#dce7e0",
    accent="#8f3f71",
    positive="#6a660c",
    positive_tint="#e6e3b9",
    negative="#9d0006",
    negative_tint="#f0dcc2",
    warning="#8d5c10",
    warning_tint="#f2e8c4",
    highlight="#f4e1a6",
    lift="rgba(0, 0, 0, 0.14)",
    syntax="gruvbox-light",
)

SOLARIZED_DARK = Palette(
    background="#002b36",
    panel="#073642",
    field="#0e3b47",
    border="#2f5662",
    divider="#16424d",
    chip="#113e4a",
    text="#eee8d5",
    muted="#97a5a5",
    primary="#bc9417",
    primary_tint="#163e3c",
    secondary="#4b9fda",
    secondary_tint="#0a3e4f",
    accent="#d33682",
    positive="#a5b442",
    positive_tint="#1e4836",
    negative="#e97c7a",
    negative_tint="#2d353f",
    warning="#de8c6a",
    warning_tint="#2a3a3a",
    highlight="#183e3c",
    lift="rgba(0, 0, 0, 0.45)",
    syntax="solarized-dark",
)

SOLARIZED_LIGHT = Palette(
    background="#fdf6e3",
    panel="#eee8d5",
    field="#fdf6e3",
    border="#d3cbb7",
    divider="#e2dcc9",
    chip="#e6e0cb",
    text="#073642",
    muted="#52676f",
    primary="#846400",
    primary_tint="#f4e9c8",
    secondary="#1e6ca4",
    secondary_tint="#e3e9e1",
    accent="#d33682",
    positive="#606e00",
    positive_tint="#efebc8",
    negative="#b42927",
    negative_tint="#ecd6c4",
    warning="#a83e12",
    warning_tint="#ebd8c2",
    highlight="#ece0b9",
    lift="rgba(0, 0, 0, 0.14)",
    syntax="solarized-light",
)

NORD_DARK = Palette(
    background="#2e3440",
    panel="#3b4252",
    field="#424959",
    border="#4c566a",
    divider="#474d5c",
    chip="#434a59",
    text="#eceff4",
    muted="#bbc2d0",
    primary="#88c0d0",
    primary_tint="#424e5e",
    secondary="#96b1cc",
    secondary_tint="#424a5c",
    accent="#b48ead",
    positive="#bfd2ae",
    positive_tint="#4e585c",
    negative="#dfb0b4",
    negative_tint="#534856",
    warning="#e4b9ac",
    warning_tint="#564e57",
    highlight="#4c5058",
    lift="rgba(0, 0, 0, 0.45)",
    syntax="nord",
)

NORD_LIGHT = Palette(
    background="#eceff4",
    panel="#e5e9f0",
    field="#f5f7fa",
    border="#d8dee9",
    divider="#d7dbe2",
    chip="#dadde4",
    text="#2e3440",
    muted="#4c566a",
    primary="#4e6b8f",
    primary_tint="#d5dde8",
    secondary="#556a7f",
    secondary_tint="#d9e0ea",
    accent="#b48ead",
    positive="#5b6a4e",
    positive_tint="#dde4e4",
    negative="#934b52",
    negative_tint="#e1dbe3",
    warning="#875849",
    warning_tint="#e3dfe3",
    highlight="#e6e2d7",
    lift="rgba(0, 0, 0, 0.14)",
    syntax="friendly",
)

CATPPUCCIN_DARK = Palette(
    background="#1e1e2e",
    panel="#313244",
    field="#393a4b",
    border="#45475a",
    divider="#3d3e4f",
    chip="#404152",
    text="#cdd6f4",
    muted="#aab1cb",
    primary="#cba6f7",
    primary_tint="#433f58",
    secondary="#89b4fa",
    secondary_tint="#3c415a",
    accent="#f5c2e7",
    positive="#a6e3a1",
    positive_tint="#465255",
    negative="#f59eb6",
    negative_tint="#544256",
    warning="#fab387",
    warning_tint="#554950",
    highlight="#45444e",
    lift="rgba(0, 0, 0, 0.45)",
    syntax="one-dark",
)

CATPPUCCIN_LIGHT = Palette(
    background="#eff1f5",
    panel="#e6e9ef",
    field="#eff1f5",
    border="#ccd0da",
    divider="#d8dbe1",
    chip="#dadde3",
    text="#4c4f69",
    muted="#5c5f77",
    primary="#8738ed",
    primary_tint="#ddd8ef",
    secondary="#1c5fe4",
    secondary_tint="#d2dbf0",
    accent="#ea76cb",
    positive="#2c6e1e",
    positive_tint="#d2e0d7",
    negative="#bb0d33",
    negative_tint="#e4d3dd",
    warning="#a84207",
    warning_tint="#e8dcd8",
    highlight="#e5d9cb",
    lift="rgba(0, 0, 0, 0.14)",
    syntax="tango",
)

# Each scheme, with its dark and its light palette. ``gui_scheme`` names
# one, and ``ish`` is the default and the first a person sees.
SCHEMES = {
    "ish": (INK, PAPER),
    "gruvbox": (DARK, LIGHT),
    "solarized": (SOLARIZED_DARK, SOLARIZED_LIGHT),
    "nord": (NORD_DARK, NORD_LIGHT),
    "catppuccin": (CATPPUCCIN_DARK, CATPPUCCIN_LIGHT),
}

# The scheme a window shows when it is given no scheme it knows.
DEFAULT_SCHEME = "ish"

# Every Pygments style, which ``gui_code_style`` may name.
CODE_STYLES = tuple(sorted(get_all_styles()))

# The brand colors Quasar draws its own components in, and the role of
# each. Info has no role of its own, so it takes the accent of a server.
_QUASAR = {
    "primary": "primary",
    "secondary": "secondary",
    "accent": "accent",
    "positive": "positive",
    "negative": "negative",
    "warning": "warning",
    "info": "secondary",
}

# The text color of every button, as the Quasar ``text-color`` prop
# names it. Quasar then gives a filled button no ``text-white``, and the
# style sheet colors the text of each kind of button from a role.
BUTTON_TEXT = "ish-button"
BUTTON_PROPS = f"text-color={BUTTON_TEXT}"

# Each type of notification sits on the tint of its status, in the text
# color, with an icon in the status color. Quasar colors a notification
# with the classes ``bg-NAME`` and ``text-NAME``, and the role classes of
# the style sheet answer to those names. A module script runs after the
# deferred script of Quasar.
_NOTIFY_TYPES = {
    "positive": ("check_circle", "positive"),
    "negative": ("error", "negative"),
    "warning": ("warning", "warning"),
    "info": ("info", "secondary"),
}
NOTIFY_SCRIPT = (
    '<script type="module">\n'
    'Quasar.Notify.setDefaults({color: "ish-text", textColor: "ish-panel"});\n'
    + "".join(
        f'Quasar.Notify.registerType("{kind}", {{icon: "{icon}", '
        f'color: "ish-{status}-tint", textColor: "ish-text", '
        f'iconColor: "ish-{status}"}});\n'
        for kind, (icon, status) in _NOTIFY_TYPES.items()
    )
    + 'Quasar.Notify.registerType("ongoing", {group: false, timeout: 0, '
    'spinner: true, color: "ish-chip", textColor: "ish-text"});\n'
    "</script>"
)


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

    An unknown name shows the default scheme, because a window always
    shows a theme.
    """
    return f"ish-scheme-{name if name in SCHEMES else DEFAULT_SCHEME}"


def style_class(name: str) -> str:
    """Return the class of the body that shows code in Pygments style *name*."""
    return f"ish-style-{name}"


# The class of the small preview of a scheme, beside its name in a list.
SWATCH_CLASS = "ish-swatch"


def swatch_class(name: str) -> str:
    """Return the class that colors the preview of scheme *name*."""
    return f"{SWATCH_CLASS}-{name}"


def swatches() -> dict[str, str]:
    """Return the classes of the preview of each scheme, by its name."""
    return {name: f"{SWATCH_CLASS} {swatch_class(name)}" for name in SCHEMES}


# The roles a color class may name. The shadow is no color of a text.
_COLORS = tuple(f.name for f in fields(Palette) if f.name not in ("lift", "syntax"))


def css() -> str:
    """Return the style sheet of every scheme in both modes."""
    parts = []
    for name, (dark, light) in SCHEMES.items():
        parts.append(_mode(f".{scheme_class(name)}.body--dark", dark, dark=True))
        parts.append(_mode(f".{scheme_class(name)}.body--light", light, dark=False))
        parts.append(_swatch(name, dark, light))
    # A Quasar color prop, such as color=ish-chip, names a role.
    for role in _COLORS:
        name = f"ish-{role.replace('_', '-')}"
        parts.append(f".text-{name} {{ color: var(--{name}); }}")
        parts.append(f".bg-{name} {{ background: var(--{name}); }}")
    return "\n".join([*parts, _BASE])


def code_css(style: str) -> str:
    """Return the code colors of Pygments style *style*, over those of the scheme.

    The selector repeats the class, so it outweighs the selector of a
    scheme, which names two classes of the body.
    """
    selector = "." + ".".join([style_class(style)] * 3)
    return HtmlFormatter(style=style).get_style_defs(f"{selector} .{CODE_CLASS}")


def contrast(foreground: str, background: str) -> float:
    """Return the contrast ratio of two colors ``#rrggbb``, as WCAG 2 defines it."""
    lighter, darker = sorted(
        (_luminance(foreground), _luminance(background)), reverse=True
    )
    return (lighter + 0.05) / (darker + 0.05)


def _luminance(color: str) -> float:
    """Return the relative luminance of a color ``#rrggbb``."""
    channels = []
    for start in (1, 3, 5):
        value = int(color[start : start + 2], 16) / 255
        linear = value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        channels.append(linear)
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _swatch(name: str, dark: Palette, light: Palette) -> str:
    """Return the preview of scheme *name*: its light page and accent, then its dark."""
    stops = (
        f"{light.background} 0 30%, {light.primary} 30% 50%, "
        f"{dark.background} 50% 80%, {dark.primary} 80% 100%"
    )
    return f".{swatch_class(name)} {{ background: linear-gradient(90deg, {stops}); }}"


def _mode(selector: str, palette: Palette, *, dark: bool) -> str:
    """Return the variables and the code colors of one mode."""
    roles = [
        f"--ish-{f.name.replace('_', '-')}: {getattr(palette, f.name)};"
        for f in fields(palette)
        if f.name != "syntax"
    ]
    # Quasar writes its own brand colors into the style of the body,
    # which outweighs a class unless the class marks them important.
    quasar = [
        f"--q-{name}: {getattr(palette, role)} !important;"
        for name, role in _QUASAR.items()
    ]
    # Quasar draws a dark page and a dark card in its own dark gray. The
    # light mode keeps that gray, because the class text-dark names it.
    if dark:
        quasar += [
            f"--q-dark: {palette.panel} !important;",
            f"--q-dark-page: {palette.background} !important;",
        ]
    code = HtmlFormatter(style=palette.syntax).get_style_defs(
        f"{selector} .{CODE_CLASS}"
    )
    # The code of a scheme sits on its pane, as text does, and a
    # highlighted line takes the highlight of the palette.
    pane = (
        f"{selector} .{CODE_CLASS} {{ background: transparent; }}\n"
        f"{selector} .{CODE_CLASS} .hll {{ background-color: var(--ish-highlight); }}"
    )
    return f"{selector} {{ {' '.join(roles + quasar)} }}\n{code}\n{pane}"


# The page never scrolls. Each pane scrolls inside itself, so a small
# window shows no scroll bar around the whole window.
_LAYOUT = f"""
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
.ish-setting + .ish-setting {{ border-top: 1px solid var(--ish-divider); }}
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
.ish-said {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
.ish-hit {{ color: var(--ish-warning); }}
.{CODE_CLASS} {{ background: var(--ish-panel); max-width: 100%; }}
.{CODE_CLASS} pre {{ margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }}
.ish-line {{
  display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  max-width: 100%;
}}
.ish-source {{ min-height: 0; padding: 1px 4px; }}
.{CODE_CLASS} .linenos {{ color: var(--ish-muted); padding-right: 1em; }}
.ish-answer table {{ border-collapse: collapse; margin: 0.5em 0; }}
.ish-answer th, .ish-answer td {{
  border: 1px solid var(--ish-border); padding: 2px 8px; text-align: left;
}}
.ish-answer th {{ background: var(--ish-background); }}
.ish-answer td:first-child {{ font-family: {CODE_FONT}; }}
.ish-answer code {{
  background: var(--ish-chip); padding: 0 4px; border-radius: 4px;
}}
.ish-answer pre {{
  background: var(--ish-background); padding: 8px; border-radius: 8px;
  white-space: pre-wrap; overflow-wrap: anywhere;
}}
.ish-answer h1 {{ font-size: 1.3em; font-weight: 600; margin: 0.7em 0 0.3em; }}
.ish-answer h2 {{ font-size: 1.15em; font-weight: 600; margin: 0.7em 0 0.3em; }}
.ish-answer h3, .ish-answer h4 {{
  font-size: 1em; font-weight: 600; margin: 0.6em 0 0.2em;
}}
.ish-answer a {{ color: var(--ish-secondary); }}
"""

# The look of the Quasar components the views use. A rule that starts
# with ``body`` outweighs a rule of Quasar for the dark mode, which
# names one class more than the rule it changes.
_COMPONENTS = f"""
/* Text in the font of the system, and code in its monospace font. */
html body {{ font-family: {TEXT_FONT}; -webkit-font-smoothing: antialiased; }}
body button, body input, body textarea, body .q-field__native {{
  font-family: inherit;
}}
body .font-mono, body code, body pre, body kbd, .ish-said, .{CODE_CLASS},
.{CODE_CLASS} pre {{ font-family: {CODE_FONT}; }}

/* Quasar paints a tab panel white, and a dark one gray. */
body .q-tab-panels {{ background: transparent; }}

/* Buttons: flat, rounded, in sentence case, with no ripple. */
.q-btn {{ text-transform: none; letter-spacing: normal; font-weight: 500; }}
.q-btn:not(.q-btn--round) {{ border-radius: 8px; }}
.q-btn:before {{ box-shadow: none !important; }}
.q-ripple {{ display: none !important; }}
/* Every button gets the Quasar prop text-color={BUTTON_TEXT}, so its
   text takes this class and no class of Quasar. A flat or an outlined
   button shows its text in the text color. */
.text-{BUTTON_TEXT} {{ color: var(--ish-text); }}
body .q-btn--outline {{ background: var(--ish-panel); }}
.q-btn--outline:before {{ border-color: var(--ish-border); }}
.q-btn--outline:hover:before {{ border-color: var(--ish-muted); }}
/* The one filled button of a row is dark on a light page, and light on
   a dark one. Quasar marks bg-primary important, so the button sets the
   variable that bg-primary reads. */
body .q-btn.bg-primary {{ --q-primary: var(--ish-text); }}
.q-btn.bg-primary.text-{BUTTON_TEXT} {{ color: var(--ish-panel); }}
/* The side the window reads: this machine, or a server. */
.q-btn.ish-local {{ color: var(--ish-primary); }}
.q-btn.ish-server {{ color: var(--ish-secondary); }}

/* A visible ring for the keyboard: the accent, and its tint around it. */
.q-btn:focus-visible, .q-tab:focus-visible, .q-item:focus-visible,
.q-toggle:focus-visible {{
  outline: 2px solid var(--ish-primary); outline-offset: 1px;
  box-shadow: 0 0 0 5px var(--ish-primary-tint);
}}

/* Input fields: a thin line, the field color, and the ring when focused. */
.q-field--outlined .q-field__control {{
  border-radius: 10px; background: var(--ish-field);
}}
body .q-field--outlined .q-field__control:before {{
  border: 1px solid var(--ish-border);
}}
body .q-field--outlined .q-field__control:hover:before {{
  border-color: var(--ish-muted);
}}
body .q-field--outlined.q-field--highlighted .q-field__control:after {{
  border: 1px solid var(--ish-primary);
  box-shadow: 0 0 0 3px var(--ish-primary-tint);
}}
body .q-field__native, body .q-field__input {{ color: var(--ish-text); }}
body .q-field__label, body .q-field__marginal {{ color: var(--ish-muted); }}
body .q-field--highlighted .q-field__label {{ color: var(--ish-primary); }}
body .q-field__native::placeholder, body .q-field__input::placeholder {{
  color: var(--ish-muted); opacity: 1;
}}

/* Pills: the chips of a filter, and a status. */
body .q-chip {{
  background: var(--ish-chip); color: var(--ish-text); border-radius: 999px;
}}
.ish-pill {{
  display: inline-flex; align-items: center; gap: 6px; padding: 2px 10px;
  border-radius: 999px; background: var(--ish-chip);
}}
.ish-pill.ish-level-ok {{ background: var(--ish-positive-tint); }}
.ish-pill.ish-level-warn {{ background: var(--ish-warning-tint); }}
.ish-pill.ish-level-fail {{ background: var(--ish-negative-tint); }}
.{SWATCH_CLASS} {{
  display: inline-block; width: 32px; height: 14px; border-radius: 999px;
  border: 1px solid var(--ish-border); vertical-align: middle;
}}

/* Menus, cards, and dialogs: the pane color, a line, and a soft shadow. */
body .q-menu {{
  background: var(--ish-panel); color: var(--ish-text);
  border: 1px solid var(--ish-border); border-radius: 10px;
  box-shadow: 0 8px 24px var(--ish-lift);
}}
body .q-card {{
  background: var(--ish-panel); color: var(--ish-text);
  border: 1px solid var(--ish-border); border-radius: 12px;
  box-shadow: 0 16px 40px var(--ish-lift);
}}
.q-expansion-item.ish-panel {{ border-radius: 12px; overflow: hidden; }}
.q-notification {{
  border-radius: 10px; border: 1px solid var(--ish-border);
  box-shadow: 0 8px 24px var(--ish-lift);
}}
body .q-tooltip {{
  background: var(--ish-text); color: var(--ish-panel);
  border-radius: 6px; font-size: 12px; padding: 4px 8px;
}}

/* Rows: rounded, and a soft tint behind the one marked. */
.q-item {{ border-radius: 8px; }}
.ish-selected {{
  background: var(--ish-primary-tint);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--ish-primary) 35%, transparent);
}}
.ish-remote .ish-selected {{
  background: var(--ish-secondary-tint);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--ish-secondary) 35%, transparent);
}}

/* The icon bar of the views: a tinted square marks the view shown. */
.ish-main > .q-tabs {{ padding: 8px 6px; }}
.ish-main > .q-tabs .q-tab {{
  border-radius: 10px; min-height: 44px; margin: 2px 0; color: var(--ish-muted);
}}
.q-tab__indicator {{ display: none; }}
body .q-tab--active {{
  color: var(--ish-primary); background: var(--ish-primary-tint);
}}

/* Thin lines between panes and rows. */
body .q-splitter__separator {{ background: var(--ish-border); }}
body .q-separator {{ background: var(--ish-divider); }}
body .q-footer {{
  background: var(--ish-panel); color: var(--ish-text);
  border: 0; border-top: 1px solid var(--ish-border);
}}

/* Chat bubbles: a question on a chip, an answer on the pane. */
.q-message-text {{ color: var(--ish-panel); border-radius: 12px; }}
.q-message-text--sent {{ color: var(--ish-chip); }}
.q-message-text-content {{ color: var(--ish-text); }}
.q-message-name {{ color: var(--ish-muted); }}
"""

_BASE = _LAYOUT + _COMPONENTS

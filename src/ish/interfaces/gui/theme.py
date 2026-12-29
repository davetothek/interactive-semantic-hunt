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
from dataclasses import fields
from pathlib import Path

from pygments.formatters.html import HtmlFormatter
from pygments.style import Style
from pygments.styles import get_all_styles, get_style_by_name

from ish import programs
from ish.interfaces.palettes import (
    INK,
    PAPER,
    Palette,
    code_colors,
    contrast,
    measured,
    raised,
    readable,
)
from ish.interfaces.results import WRAP_COLUMNS

MODES = ("system", "dark", "light")

# The Material icon that shows each mode on the toggle.
ICONS = {"system": "brightness_auto", "dark": "dark_mode", "light": "light_mode"}

# The class of a block of highlighted code, which the syntax colors key on.
CODE_CLASS = "ish-code"

# The class of a block of code whose long lines wrap, each beside its number.
WRAP_CLASS = "ish-wrap"

# The class of a pane that scrolls a block of code, which the block fills.
CODE_PANE = "ish-code-pane"

# The fonts of the window: Inter and JetBrains Mono where they are
# installed, else the fonts of the system. The window loads no font file,
# so it works offline.
TEXT_FONT = '"Inter", system-ui, "Segoe UI", Roboto, sans-serif'
CODE_FONT = '"JetBrains Mono", ui-monospace, "SF Mono", Menlo, Consolas, monospace'

# Gruvbox. The dark mode draws the page and each pane in the hard
# background, and a line divides them.
DARK = Palette(
    background="#1d2021",
    panel="#1d2021",
    field="#282828",
    border="#3c3836",
    divider="#32302f",
    chip="#32302f",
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
    primary_tint="#133633",
    secondary="#4b9fda",
    secondary_tint="#0a3e4f",
    accent="#d33682",
    positive="#a5b442",
    positive_tint="#1e4836",
    negative="#e97c7a",
    negative_tint="#2d353f",
    warning="#de8c6a",
    warning_tint="#2a3a3a",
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
    primary_tint="#3c4956",
    secondary="#96b1cc",
    secondary_tint="#424a5c",
    accent="#b48ead",
    positive="#bfd2ae",
    positive_tint="#4e585c",
    negative="#dfb0b4",
    negative_tint="#534856",
    warning="#e4b9ac",
    warning_tint="#564e57",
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
    primary="#486284",
    primary_tint="#d8dee7",
    secondary="#556a7f",
    secondary_tint="#d9e0ea",
    accent="#b48ead",
    positive="#5b6a4e",
    positive_tint="#dde4e4",
    negative="#934b52",
    negative_tint="#e1dbe3",
    warning="#875849",
    warning_tint="#e3dfe3",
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
    primary_tint="#ebeaf5",
    secondary="#1c5fe4",
    secondary_tint="#d2dbf0",
    accent="#ea76cb",
    positive="#2c6e1e",
    positive_tint="#d2e0d7",
    negative="#bb0d33",
    negative_tint="#e4d3dd",
    warning="#a84207",
    warning_tint="#e8dcd8",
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
    run: Callable[..., subprocess.CompletedProcess] = programs.run,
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

# The accents of the window: this machine, and a server.
ACCENTS = ("primary", "secondary")

# The surfaces that a highlight puts behind a text in an accent, by the
# name in the role --ish-ACCENT-on-NAME. Each gives the role of its
# color. A tint is the tint of the accent itself.
HIGHLIGHTS = {"tint": "{accent}_tint", "field": "field", "chip": "chip"}


def surface_role(accent: str, highlight: str) -> str:
    """Return the role of the color of *highlight* behind a text in *accent*."""
    return HIGHLIGHTS[highlight].format(accent=accent)


def on(palette: Palette, accent: str, surface: str) -> str:
    """Return the color of a text in *accent* on the role *surface*.

    The selected line of the ``/`` list, a citation, a pill, and the
    label of a focused field draw an accent on a highlight. Keep the
    accent where ``keeps()`` of ``ish.interfaces.palettes`` allows it,
    else draw the text of the palette, as the TUI does. The style sheet
    gives the color of each name of ``HIGHLIGHTS`` as a role.
    """
    return readable(getattr(palette, accent), getattr(palette, surface), palette.text)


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

    The style brings its own background, which stays the same in both modes
    of the window. So its line numbers take their colors from the style, and
    never from the mode. The number of a line that holds a word of the query is
    in the primary color of the scheme, from the mode that reads better there.

    The selector repeats the class, so it outweighs the selector of a
    scheme, which names two classes of the body.
    """
    body = "." + ".".join([style_class(style)] * 3)
    selector = f"{body} .{CODE_CLASS}"
    chosen = get_style_by_name(style)
    if not measured(chosen.background_color):
        # A style of a plugin can name its background in words. Draw it as it is.
        return _code_rules(chosen, selector)
    colors = code_colors(chosen)
    ground = colors.style.background_color
    rules = [
        _code_rules(colors.style, selector),
        f"{selector} {{ color: {colors.text}; }}",
        f"{selector} pre {{ background: transparent; }}",
        f"{selector} .linenos {{ color: {colors.number}; }}",
        f"{selector} .ish-mark .linenos {{ color: {colors.text}; }}",
    ]
    for name, palettes in SCHEMES.items():
        primary = max(
            (palette.primary for palette in palettes),
            key=lambda color: contrast(color, ground),
        )
        rules.append(
            f"{body}.{scheme_class(name)} .{CODE_CLASS} .ish-lit .linenos "
            f"{{ color: {raised(primary, ground)}; }}"
        )
    return "\n".join(rules)


def _code_rules(style: type[Style], selector: str) -> str:
    """Return the background and the token colors of Pygments style *style*.

    Each rule names *selector*. Pygments also writes rules for ``pre``
    and the line numbers with no selector. Such a rule reaches all code
    on the page, and the style added last wins. Leave them out, so the
    line numbers of every scheme take the rule of the base CSS alone. Also
    leave out the rule of ``.hll``, because no line of code has a background.
    """
    formatter = HtmlFormatter(style=style)
    rules = [
        *formatter.get_background_style_defs(selector),
        *formatter.get_token_style_defs(selector),
    ]
    return "\n".join(rule for rule in rules if not rule.startswith(f"{selector} .hll"))


def _swatch(name: str, dark: Palette, light: Palette) -> str:
    """Return the preview of scheme *name*: its light page and accent, then its dark."""
    stops = (
        f"{light.background} 0 30%, {light.primary} 30% 50%, "
        f"{dark.background} 50% 80%, {dark.primary} 80% 100%"
    )
    return f".{swatch_class(name)} {{ background: linear-gradient(90deg, {stops}); }}"


def raised_on_page(palette: Palette) -> str:
    """Return the color of what stands raised on the page: the row of the open chat.

    It is the color of a pane. A scheme can draw the page and a pane in one
    color. The color of a field then keeps the edge.
    """
    return _apart(palette.panel, palette.background, palette)


def inset_in_pane(palette: Palette) -> str:
    """Return the color of what lies inset in a pane: a block of code in an answer.

    It is the color of the page, or the color of a field where the page and
    a pane share one color.
    """
    return _apart(palette.background, palette.panel, palette)


def _apart(surface: str, ground: str, palette: Palette) -> str:
    """Return *surface*, or the color of a field when it is the color of *ground*."""
    return surface if surface != ground else palette.field


def _mode(selector: str, palette: Palette, *, dark: bool) -> str:
    """Return the variables and the code colors of one mode."""
    roles = [
        f"--ish-{f.name.replace('_', '-')}: {getattr(palette, f.name)};"
        for f in fields(palette)
        if f.name != "syntax"
    ]
    roles += [
        f"--ish-{accent}-on-{name}: {on(palette, accent, surface_role(accent, name))};"
        for accent in ACCENTS
        for name in HIGHLIGHTS
    ]
    inset = inset_in_pane(palette)
    roles += [f"--ish-raised: {raised_on_page(palette)};", f"--ish-inset: {inset};"]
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
    # The code of a scheme sits on its pane, as text does. The pane of a
    # preview is a panel, and a block in an answer is inset in its pane.
    syntax = palette.syntax
    style = get_style_by_name(syntax) if isinstance(syntax, str) else syntax
    grounds = (palette.panel, inset)
    fitted = code_colors(style, *grounds, text=palette.text).style
    code = _code_rules(fitted, f"{selector} .{CODE_CLASS}")
    pane = f"{selector} .{CODE_CLASS} {{ background: transparent; }}"
    return f"{selector} {{ {' '.join(roles + quasar)} }}\n{code}\n{pane}"


# The height of the status line, in pixels.
FOOTER_PX = 40

# The height of the title of the chat with its line, in pixels.
CHAT_HEAD_PX = 59

# The page never scrolls. Each pane scrolls inside itself, so a small
# window shows no scroll bar around the whole window.
_LAYOUT = f"""
html, body {{ height: 100%; overflow: hidden; }}
body {{ background: var(--ish-background); color: var(--ish-text); }}
.q-footer {{ height: {FOOTER_PX}px; }}
.ish-main {{ height: calc(100dvh - {FOOTER_PX}px); }}
/* A notice shows above the status line, so each key stays in view. */
.q-notifications__list--bottom {{ bottom: {FOOTER_PX}px; }}
/* In Chat the question and its Stop button are there, so a notice shows below
   the title of the chat. The page holds the open view alone. */
body:has(.ish-chat-main) .q-notifications__list--bottom {{
  top: {CHAT_HEAD_PX}px; bottom: auto;
}}
/* A notice holds no control, so a click goes to what lies under it. A person
   can mark the text of an error or of a warning, to copy it. */
.q-notification:not(.bg-ish-negative-tint, .bg-ish-warning-tint) {{
  pointer-events: none;
}}
.ish-main .q-tab-panels, .ish-main .q-tab-panel {{ height: 100%; }}
.ish-view {{
  display: flex; flex-direction: column; overflow: hidden; min-height: 0;
}}
.ish-view .q-splitter {{ flex: 1 1 auto; min-height: 0; }}
.q-splitter__panel {{ overflow: auto; min-height: 0; min-width: 0; }}
.ish-chat {{ min-height: 0; overflow-x: hidden; }}
/* What an empty chat says stands in the middle of it. */
.ish-hello {{ margin: auto; max-width: 40rem; text-align: center; }}
.ish-hello .ish-offer {{ align-items: center; }}
/* Quasar scrolls a splitter half both ways in rules of its own. A half
   and a tab panel scroll down only, so a child that reaches past the
   edge gives no scroll bar across the bottom. */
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
/* The rail of the places never shrinks, however wide a view is. */
.ish-main > .ish-rail {{ flex: 0 0 auto; min-width: max-content !important; }}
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
.ish-credit {{ padding: 6px 16px; flex: 0 0 auto; overflow-wrap: anywhere; }}
.ish-said {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
.ish-hit {{ color: var(--ish-warning); }}
.{CODE_CLASS} {{ background: var(--ish-panel); max-width: 100%; }}
.{CODE_CLASS} pre {{ margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }}
.ish-line {{
  display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  max-width: 100%;
}}
.{CODE_CLASS} .linenos {{
  color: var(--ish-muted); padding-left: 0; padding-right: 1em;
}}
/* The number of a line of the result is bold, in the color of the text.
   The number of a line that also holds a word of the query is in the
   primary color, which reads at 4.5:1 on the panel and on the page in
   each scheme. No line has a background of its own. */
.{CODE_CLASS} .ish-mark {{ display: block; }}
.{CODE_CLASS} .ish-mark .linenos {{ color: var(--ish-text); font-weight: 700; }}
.{CODE_CLASS} .ish-lit .linenos {{ color: var(--ish-primary); }}
/* Code reads at the line height that Pygments gives it. */
pre {{ line-height: 125%; }}
/* A pane of source that scrolls: the preview of Search and a source
   card of Chat. A long line of code scrolls sideways and never wraps
   under the line numbers. A copy holds no line number. The block of
   code grows to the longest line and to the height of the pane, so the
   background of a code style and each marked line cover all that
   scrolls. */
.{CODE_PANE} {{ display: flex; flex-direction: column; }}
.{CODE_PANE} > .{CODE_CLASS} {{
  flex: 1 0 auto; width: max-content; min-width: 100%; max-width: none;
}}
.{CODE_PANE} .{CODE_CLASS} pre {{ white-space: pre; }}
.{CODE_PANE} .{CODE_CLASS} .linenos {{
  user-select: none; -webkit-user-select: none;
}}
/* A document in such a pane. Each line of the file wraps to the right of
   its number, at a width that a person reads with ease. The number takes
   the gutter of the pane, and the rows below it start after the gutter.
   A number wider than the gutter stays on one row. */
.{CODE_PANE} {{ --ish-gutter: 4.5em; }}
.{CODE_PANE} > .{CODE_CLASS}.{WRAP_CLASS} {{ width: auto; }}
.{CODE_PANE} .{CODE_CLASS}.{WRAP_CLASS} pre {{ white-space: pre-wrap; }}
.{WRAP_CLASS} .ish-row {{
  display: block; padding-left: var(--ish-gutter);
  text-indent: calc(-1 * var(--ish-gutter));
  max-width: calc({WRAP_COLUMNS}ch + var(--ish-gutter));
}}
.{CODE_CLASS}.{WRAP_CLASS} .linenos {{
  display: inline-block; box-sizing: border-box; width: var(--ish-gutter);
  text-align: right; text-indent: 0; white-space: pre;
}}
.ish-answer table {{ border-collapse: collapse; margin: 0.5em 0; }}
.ish-answer th, .ish-answer td {{
  border: 1px solid var(--ish-border); padding: 2px 8px; text-align: left;
}}
.ish-answer th {{ background: var(--ish-inset); }}
.ish-answer td:first-child {{ font-family: {CODE_FONT}; }}
.ish-answer code {{
  background: var(--ish-chip); padding: 0 4px; border-radius: 4px;
}}
.ish-answer pre {{
  background: var(--ish-inset); padding: 8px; border-radius: 8px;
  white-space: pre-wrap; overflow-wrap: anywhere;
}}
.ish-answer .{CODE_CLASS} {{ border-radius: 8px; }}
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
/* Quasar gives each element with aria-controls the cursor of a button. The
   query and the question name their list with it, and both are fields. */
input[aria-controls], textarea[aria-controls] {{ cursor: text; }}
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
/* Quasar leaves no room beside the text of a dense button, and a border then
   touches it. */
body .q-btn--outline.q-btn--dense {{ padding: 2px 10px; }}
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
body .q-field--highlighted .q-field__label {{ color: var(--ish-primary-on-field); }}
body .q-field__native::placeholder, body .q-field__input::placeholder {{
  color: var(--ish-muted); opacity: 1;
}}

/* Cards: the panes at the top of the Trees view, and its lists. */
.ish-card {{
  background: var(--ish-panel); border: 1px solid var(--ish-border);
  border-radius: 12px; padding: 16px 18px;
}}
.ish-caps {{
  font-size: 12px; font-weight: 600; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--ish-muted);
}}
.ish-card.ish-list {{ padding: 0; }}
.ish-tree-row {{ border-top: 1px solid var(--ish-divider); }}
.ish-tree-row .q-toggle__inner--truthy {{ color: var(--ish-text); }}
.ish-fresh {{ width: 260px; max-width: 100%; flex: 0 1 auto; }}
@media (min-width: 1100px) {{ .ish-fresh {{ width: 380px; }} }}
/* One width in each row, so the pills of the rows stand below each other. */
.ish-tree-actions {{ min-width: 13.5rem; }}
/* A card that has no room for its text goes to the next line. */
.ish-cards > .ish-card {{ min-width: 15rem; }}
.ish-tree-main {{ flex: 1 1 14rem; }}
/* The name of a tree: a button the keyboard reaches, in the size of a title. */
.q-btn.ish-tree-name, .ish-tree-name {{
  font-size: 1.125rem; font-weight: 600; padding: 0; min-height: 0;
}}
.q-btn.ish-tree-name .q-btn__content {{ flex-wrap: nowrap; }}
/* A long text wraps anywhere, and a long label of a button or a switch wraps
   in its card. */
.ish-wrap {{ overflow-wrap: anywhere; min-width: 0; }}
.q-toggle.ish-wrap-switch {{ max-width: 100%; }}
.q-toggle.ish-wrap-switch .q-toggle__label {{ overflow-wrap: anywhere; min-width: 0; }}
.q-btn.ish-wrap-button {{ max-width: 100%; }}
.q-btn.ish-wrap-button .q-btn__content {{
  flex-wrap: nowrap; text-align: left; overflow-wrap: anywhere; min-width: 0;
}}
.q-btn.ish-wrap-button .q-btn__content .block {{ white-space: normal; }}
/* At most three lines, cut with an ellipsis. */
.ish-clamp {{
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical;
  overflow: hidden; overflow-wrap: anywhere;
}}
/* The path of the open tree in the status line keeps room for its name. */
.q-btn.ish-place {{ min-width: 8rem; max-width: 40%; }}
.q-btn.ish-place .q-btn__content {{ flex-wrap: nowrap; white-space: nowrap; }}
/* An icon reads at 3:1, so it keeps its accent on the tint. A text on
   a highlight takes the role ACCENT-on-NAME of that highlight. */
.ish-server-icon {{
  color: var(--ish-secondary); background: var(--ish-secondary-tint);
  border-radius: 10px; padding: 10px;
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
/* The text of a status pill keeps the text color, and its dot the level. */
.ish-pill .ish-pill-text {{ color: var(--ish-text); }}
.ish-pill.ish-open {{
  background: var(--ish-primary-tint); color: var(--ish-primary-on-tint);
}}
.q-btn.ish-pill {{ border-radius: 999px; min-height: 0; }}
.q-btn.ish-pill .q-btn__content {{ gap: 6px; flex-wrap: nowrap; }}
.ish-dot {{ font-size: 10px; }}
.q-linear-progress.ish-progress {{ color: var(--ish-warning) !important; }}
.ish-progress .q-linear-progress__track {{
  background: var(--ish-divider); opacity: 1;
}}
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

/* The rail of the places: a tinted square marks the place shown, and
   the gear while Settings shows. */
.ish-rail {{
  background: var(--ish-panel); border-right: 1px solid var(--ish-border);
  padding: 12px 8px; gap: 4px;
}}
.ish-logo {{
  display: flex; align-items: center; justify-content: center;
  width: 40px; height: 40px; margin-bottom: 12px; border-radius: 10px;
  background: var(--ish-text); color: var(--ish-panel); font-weight: 700;
}}
.ish-rail .q-tab {{
  border-radius: 10px; min-height: 56px; margin: 2px 0; padding: 6px 10px;
  color: var(--ish-muted);
}}
.ish-rail .q-tab__label {{ font-size: 12px; font-weight: 500; }}
.ish-rail .q-btn {{ color: var(--ish-muted); }}
.ish-rail .q-btn.ish-active {{
  color: var(--ish-primary-on-tint); background: var(--ish-primary-tint);
}}
.q-tab__indicator {{ display: none; }}
body .q-tab--active {{
  color: var(--ish-primary-on-tint); background: var(--ish-primary-tint);
}}

/* Thin lines between panes and rows. */
body .q-splitter__separator {{ background: var(--ish-border); }}
body .q-separator {{ background: var(--ish-divider); }}
body .q-footer {{
  background: var(--ish-panel); color: var(--ish-text);
  border: 0; border-top: 1px solid var(--ish-border);
}}

/* Search: the query and the switch of the side on the pane, the list on
   the page, and the preview on the pane. */
.ish-search-view {{ min-height: 0; }}
.ish-search-head {{
  background: var(--ish-panel); border-bottom: 1px solid var(--ish-border);
  padding: 12px 20px; gap: 12px;
}}
body .ish-query.q-field--outlined .q-field__control {{
  border-radius: 12px; min-height: 46px;
}}
body .ish-query.q-field--outlined .q-field__control:before {{
  border: 1px solid var(--ish-primary);
}}
body .ish-query.q-field--outlined.q-field--highlighted .q-field__control:after {{
  box-shadow: 0 0 0 4px var(--ish-primary-tint);
}}
body.ish-remote .ish-query.q-field--outlined .q-field__control:before,
body.ish-remote .ish-query.q-field--outlined.q-field--highlighted
  .q-field__control:after {{
  border-color: var(--ish-secondary);
}}
body.ish-remote .ish-query.q-field--outlined.q-field--highlighted
  .q-field__control:after {{
  box-shadow: 0 0 0 4px var(--ish-secondary-tint);
}}
.ish-query .q-field__native {{ font-size: 15px; }}
.ish-chip {{
  padding: 1px 2px 1px 8px; border-radius: 7px; background: var(--ish-chip);
  color: var(--ish-text); font-family: {CODE_FONT}; font-size: 12px;
  white-space: nowrap;
}}
.ish-chip .q-btn {{ color: var(--ish-muted); }}
.ish-kbd {{
  display: inline-block; font-family: {CODE_FONT}; font-size: 11px;
  line-height: 16px; padding: 0 5px; border: 1px solid var(--ish-border);
  border-bottom-width: 2px; border-radius: 5px; color: var(--ish-muted);
  background: var(--ish-field); white-space: nowrap;
}}
.q-btn .ish-kbd {{ margin-left: 8px; }}
.q-btn.bg-primary .ish-kbd {{
  background: transparent; color: var(--ish-panel);
  border-color: color-mix(in srgb, var(--ish-panel) 45%, transparent);
}}
/* The switch of the side: the side read sits raised on the pane, in its
   accent. An accent on the field color reads below 4.5:1 in some schemes. */
.ish-side {{
  background: var(--ish-chip); border-radius: 11px; padding: 3px; gap: 2px;
}}
.ish-side .q-btn {{
  color: var(--ish-text); border-radius: 8px; min-height: 38px; padding: 0 12px;
}}
.ish-side .q-btn.ish-on {{
  background: var(--ish-panel); font-weight: 600;
  box-shadow: 0 1px 2px var(--ish-lift);
}}
.ish-side .q-btn.ish-on.ish-side-local {{ color: var(--ish-primary); }}
.ish-side .q-btn.ish-on.ish-side-server {{ color: var(--ish-secondary); }}
/* The list of results, and the facets of its types above it. */
/* Each half holds a box that scrolls, so a half itself never scrolls. */
.ish-search-split > .q-splitter__panel {{ overflow: hidden !important; }}
.ish-search-split .q-splitter__before {{ background: var(--ish-background); }}
.ish-search-split .q-splitter__after {{ background: var(--ish-panel); }}
.ish-search-split.ish-no-preview .q-splitter__before {{ width: 100% !important; }}
.ish-search-split.ish-no-preview .q-splitter__after,
.ish-search-split.ish-no-preview .q-splitter__separator {{ display: none; }}
.ish-facets {{
  padding: 10px 16px; gap: 6px; border-bottom: 1px solid var(--ish-divider);
}}
.q-btn.ish-facet {{
  border-radius: 999px; border: 1px solid var(--ish-border);
  background: var(--ish-field); min-height: 26px; padding: 0 10px;
  font-size: 12px; font-weight: 500;
}}
.q-btn.ish-facet.ish-on {{
  background: var(--ish-text); border-color: var(--ish-text);
  color: var(--ish-panel);
}}
.ish-results {{
  flex: 1 1 0; min-height: 0; overflow-y: auto; padding: 4px 0 12px;
}}
.ish-facets {{ flex: 0 0 auto; }}
.ish-group {{
  align-self: stretch;
  display: flex; align-items: baseline; gap: 6px; padding: 10px 16px 4px;
  font-family: {CODE_FONT}; font-size: 12px; min-width: 0;
}}
.ish-group .ish-file-icon {{
  font-size: 14px; color: var(--ish-muted); align-self: center;
}}
/* The folder gives way first, then the name of the file, and the count
   always shows. */
.ish-group .ish-folder {{
  color: var(--ish-muted); white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; min-width: 0; flex: 0 1000 auto;
}}
.ish-group .ish-file {{
  color: var(--ish-text); font-weight: 600; white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; min-width: 0; flex: 0 1 auto;
}}
.ish-group .ish-count {{
  margin-left: auto; padding-left: 8px; font-family: {TEXT_FONT}; font-size: 11px;
  color: var(--ish-muted); white-space: nowrap; flex: none;
}}
.ish-result {{
  align-self: stretch;
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto auto;
  align-items: center; gap: 10px; margin: 1px 8px; padding: 6px 10px 6px 28px;
  border-radius: 9px; cursor: pointer; outline: none;
}}
.ish-result:hover {{ background: var(--ish-chip); }}
.ish-result:focus-visible {{
  outline: 2px solid var(--ish-primary); outline-offset: 1px;
}}
.ish-remote .ish-result:focus-visible {{ outline-color: var(--ish-secondary); }}
.ish-result .ish-kind {{
  font-family: {CODE_FONT}; font-size: 10.5px; padding: 2px 6px;
  border-radius: 5px; background: var(--ish-chip); color: var(--ish-muted);
  white-space: nowrap;
}}
.ish-result.ish-selected .ish-kind {{ background: var(--ish-field); }}
.ish-result .ish-sym {{
  font-family: {CODE_FONT}; font-size: 13px; font-weight: 500;
  color: var(--ish-text); white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis;
}}
.ish-result .ish-lines {{
  font-family: {CODE_FONT}; font-size: 11.5px; color: var(--ish-muted);
  white-space: nowrap;
}}
/* A short bar of the score: filled in the muted color, and in the
   accent of the side on the marked row. */
.ish-score {{
  display: block; width: 38px; height: 4px; border-radius: 2px;
  background: linear-gradient(90deg, var(--ish-muted) var(--ish-fill),
    var(--ish-border) 0);
}}
.ish-selected .ish-score {{
  background: linear-gradient(90deg, var(--ish-primary) var(--ish-fill),
    var(--ish-border) 0);
}}
.ish-remote .ish-selected .ish-score {{
  background: linear-gradient(90deg, var(--ish-secondary) var(--ish-fill),
    var(--ish-border) 0);
}}
/* The empty query: the queries searched last, and the trees. */
.ish-empty {{ padding: 16px; }}
.q-btn.ish-recent {{ width: 100%; justify-content: flex-start; }}
.q-btn.ish-recent .q-btn__content {{
  flex-wrap: nowrap; gap: 10px; min-width: 0; text-align: left;
}}
/* The preview: a breadcrumb, the name, the buttons, then the source. */
.ish-preview-head {{
  padding: 14px 24px 12px; gap: 12px; border-bottom: 1px solid var(--ish-divider);
}}
.ish-preview-name {{ flex: 1 1 0; min-width: 0; overflow: hidden; }}
.ish-preview-name .ish-title {{ flex: 0 1 auto; }}
.ish-preview-name .ish-meta {{ flex: 0 0 auto; white-space: nowrap; }}
.ish-hint {{ padding: 24px; }}
.q-btn.ish-recent .ish-pill {{ white-space: nowrap; }}
.ish-crumb {{ font-family: {CODE_FONT}; font-size: 12px; color: var(--ish-muted); }}
.ish-title {{
  font-family: {CODE_FONT}; font-size: 20px; font-weight: 600;
  letter-spacing: -0.01em;
}}
.ish-title.ish-title-doc {{ font-family: {TEXT_FONT}; }}
.ish-preview-code {{ overflow: auto; min-height: 0; }}
.ish-preview-code {{ --ish-gutter: 56px; }}
.ish-preview-code > .ish-hint {{ margin-top: 10px; }}
.ish-preview-code .{CODE_CLASS} pre {{
  line-height: 22px; font-size: 13px; padding: 10px 0;
}}
.ish-preview-code .{CODE_CLASS} .linenos {{
  display: inline-block; width: var(--ish-gutter); text-align: right;
  padding-right: 18px;
}}
/* The keys of a view at the right of the status line. Each entry is a button.
   The page drops the entries that have no room, with FIT_SCRIPT. */
.ish-keybar {{ gap: 2px; flex: 0 0 auto; }}
.ish-keybar [data-ish-dropped] {{ display: none; }}
.ish-key-held {{ visibility: hidden; }}
.q-btn.ish-key-entry {{
  font-size: 12px; font-weight: 400; min-height: 24px; padding: 0 6px;
  border-radius: 6px; color: var(--ish-muted);
}}
.ish-key-entry .q-btn__content {{ gap: 5px; flex-wrap: nowrap; }}
.ish-key {{ font-family: {CODE_FONT}; font-weight: 700; color: var(--ish-primary); }}
.ish-remote .ish-key {{ color: var(--ish-secondary); }}
.q-btn.ish-key-entry:is(:hover, :focus-visible) {{
  background: var(--ish-chip); color: var(--ish-text);
}}
.ish-key-entry:is(:hover, :focus-visible) .ish-key {{
  color: var(--ish-primary-on-chip);
}}
.ish-remote .ish-key-entry:is(:hover, :focus-visible) .ish-key {{
  color: var(--ish-secondary-on-chip);
}}
/* The card of the keys. A long one scrolls between its title and its note. */
body .q-card.ish-keys {{
  width: min(440px, calc(100vw - 48px)); max-width: none;
  max-height: calc(100vh - 48px); gap: 12px; padding: 16px 20px;
  border-radius: 16px; flex-wrap: nowrap;
}}
body .q-card.ish-keys.ish-keys-wide {{ width: min(920px, calc(100vw - 48px)); }}
.ish-keys-title {{ font-size: 16px; font-weight: 600; }}
.ish-key-groups {{ width: 100%; min-height: 0; overflow: auto; column-gap: 36px; }}
.ish-keys-wide .ish-key-groups {{ columns: 380px 2; }}
.ish-key-group {{ padding-bottom: 14px; break-inside: avoid; }}
.ish-key-group.ish-key-long {{ break-inside: auto; }}
.ish-key-group .ish-caps {{ break-after: avoid; }}
.ish-key-rows {{
  display: grid; grid-template-columns: 116px 1fr; gap: 6px 12px;
  align-items: baseline; padding-top: 6px; font-size: 13px;
}}
.ish-keys:not(.ish-keys-wide) .ish-key-rows {{ grid-template-columns: 72px 1fr; }}
.ish-key-rows > * {{ break-inside: avoid; }}
.q-btn.ish-search-all {{ font-size: 12px; color: var(--ish-primary); }}
.ish-remote .q-btn.ish-search-all {{ color: var(--ish-secondary); }}

/* The command palette: a field, the actions by group, and the keys. It
   sits near the top, as wide as a line of a list reads well. */
body .q-card.ish-palette {{
  width: min(640px, calc(100vw - 32px)); max-width: none; padding: 0; gap: 0;
  border-radius: 16px; overflow: hidden; align-self: flex-start;
  margin-top: 10vh;
}}
.ish-palette-head {{
  height: 58px; padding: 0 18px; gap: 12px;
  border-bottom: 1px solid var(--ish-divider);
}}
.ish-palette-field .q-field__native {{ font-size: 17px; }}
.q-btn.ish-palette-close {{ min-height: 0; padding: 0 6px; font-weight: 400; }}
.ish-palette-list {{
  max-height: min(470px, 60vh); overflow-y: auto; padding: 8px; flex: none;
}}
.ish-palette-group {{ padding: 10px 12px 6px; font-size: 11px; }}
/* A column of NiceGUI lines its children up at the start. A line spans
   the list, and cuts a long text rather than widen it. */
.ish-palette-row {{
  align-self: stretch; min-width: 0;
  display: flex; align-items: center; gap: 12px; padding: 10px 12px;
  border-radius: 10px; cursor: pointer;
}}
.ish-palette-row:hover {{ background: var(--ish-chip); }}
.ish-palette-row.ish-selected:hover {{ background: var(--ish-primary-tint); }}
.ish-remote .ish-palette-row.ish-selected:hover {{
  background: var(--ish-secondary-tint);
}}
.ish-palette-icon {{
  width: 30px; height: 30px; border-radius: 8px; flex: none;
  display: flex; align-items: center; justify-content: center;
  background: var(--ish-chip); color: var(--ish-muted);
}}
.ish-palette-icon .material-icons {{ font-size: 18px; }}
.ish-selected .ish-palette-icon {{
  background: var(--ish-panel); color: var(--ish-primary);
}}
.ish-remote .ish-selected .ish-palette-icon {{ color: var(--ish-secondary); }}
.ish-palette-icon.ish-palette-server,
.ish-selected .ish-palette-icon.ish-palette-server {{
  background: var(--ish-secondary-tint); color: var(--ish-secondary);
}}
.ish-palette-text {{ flex: 1 1 auto; min-width: 0; }}
.ish-palette-title, .ish-palette-detail {{
  display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}}
.ish-palette-title {{ font-size: 14px; color: var(--ish-text); }}
.ish-palette-title.ish-palette-name {{ font-weight: 500; }}
.ish-palette-title.ish-palette-code {{ font-family: {CODE_FONT}; font-size: 13px; }}
.ish-palette-title b {{ font-weight: 700; }}
.ish-palette-detail {{ font-size: 12px; color: var(--ish-muted); }}
.ish-palette-enter {{ display: none; }}
.ish-selected .ish-palette-enter {{ display: inline-block; }}
.ish-palette-foot {{
  padding: 10px 16px; gap: 6px; font-size: 12px; color: var(--ish-muted);
  background: var(--ish-background); border-top: 1px solid var(--ish-divider);
}}
.ish-palette-hint b {{ color: var(--ish-text); }}

/* Chat: the kept chats on the page, the chat on the pane, and the
   sources of an answer on the page. */
.ish-chat-view {{ position: relative; }}
.ish-chat-view.ish-resizing {{ cursor: col-resize; user-select: none; }}
.ish-chats {{
  width: var(--ish-chats-w, 240px); flex: 0 1 var(--ish-chats-w, 240px);
  min-width: 0; padding: 14px 10px;
  gap: 4px; background: var(--ish-background);
  border-right: 1px solid var(--ish-border); overflow-y: auto; overflow-x: hidden;
}}
.q-btn.ish-new-chat {{
  width: 100%; min-height: 40px; margin-bottom: 12px; font-weight: 600;
}}
.q-btn.ish-new-chat .q-btn__content {{ flex-wrap: nowrap; width: 100%; gap: 8px; }}
.ish-day {{ padding: 8px 10px 4px; }}
.q-btn.ish-chat-row {{ width: 100%; padding: 8px 10px; border-radius: 9px; }}
.q-btn.ish-chat-row .q-btn__content {{
  flex-wrap: nowrap; min-width: 0; width: 100%; text-align: left;
}}
.q-btn.ish-chat-row.ish-on {{
  background: var(--ish-raised); box-shadow: 0 1px 2px var(--ish-lift);
}}
.ish-chat-item {{ position: relative; width: 100%; }}
.ish-chat-item .q-btn.ish-chat-row {{ padding-right: 34px; }}
.q-btn.ish-chat-more {{
  position: absolute; top: 50%; right: 4px; transform: translateY(-50%);
  color: var(--ish-muted); opacity: 0;
}}
.ish-chat-item:hover .q-btn.ish-chat-more,
.ish-chat-item:focus-within .q-btn.ish-chat-more,
.q-btn.ish-chat-more[aria-expanded="true"] {{ opacity: 1; }}
.ish-chat-pin {{ font-size: 14px; color: var(--ish-primary); flex: none; }}
body .q-btn.bg-primary.ish-danger {{ --q-primary: var(--ish-negative); }}
.ish-chat-name {{ font-size: 13px; font-weight: 500; }}
.ish-chat-row.ish-on .ish-chat-name {{ font-weight: 600; }}
.ish-chat-main {{ flex: 1 1 0; min-width: 280px; background: var(--ish-panel); }}
/* The separator of a side panel: a wide target on the edge of the panel,
   and one line of the border color that the pointer and the focus color. */
.ish-resizer {{
  position: relative; flex: none; align-self: stretch; width: 9px;
  margin: 0 -4px; z-index: 2;
  cursor: col-resize; touch-action: none; outline: none;
}}
.ish-resizer::after {{
  content: ""; position: absolute; top: 0; bottom: 0; left: 4px; width: 1px;
  background: var(--ish-border);
}}
.ish-resizer:hover::after, .ish-resizer.ish-dragging::after,
.ish-resizer:focus-visible::after {{
  left: 3px; width: 3px; background: var(--ish-primary);
}}
.ish-chat-head {{
  padding: 12px 28px; gap: 10px; border-bottom: 1px solid var(--ish-divider);
  min-height: 56px;
}}
.ish-chat-title {{ font-size: 16px; font-weight: 600; }}
.ish-pill.ish-side-local {{
  background: var(--ish-primary-tint); color: var(--ish-primary-on-tint);
  font-size: 12px;
}}
.ish-pill.ish-side-server {{
  background: var(--ish-secondary-tint); color: var(--ish-secondary-on-tint);
  font-size: 12px;
}}
.ish-chat {{ padding: 24px 28px 12px; gap: 22px; }}
.ish-asked {{
  align-self: flex-end; max-width: 78%; padding: 10px 15px;
  border-radius: 16px 16px 4px 16px; background: var(--ish-chip);
  white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.55;
}}
.ish-reply {{ max-width: 760px; }}
.ish-reply .ish-answer {{ font-size: 15px; line-height: 1.7; }}
.ish-reply .ish-answer :is(h1, h2, h3, h4) {{ line-height: 1.3; }}
.ish-answer pre code {{ background: transparent; padding: 0; }}
.ish-answer .{CODE_CLASS} pre {{ background: var(--ish-inset); }}
.ish-link {{ color: var(--ish-secondary); }}
/* A citation: a small chip in the accent. Hover and the keyboard show
   its source in the tip, above it. */
.ish-cite {{
  position: relative; display: inline-flex; align-items: center;
  justify-content: center; min-width: 20px; height: 20px; padding: 0 5px;
  margin: 0 1px; border: 0; border-radius: 6px; vertical-align: 1px;
  background: var(--ish-primary-tint); color: var(--ish-primary-on-tint);
  font: 600 11.5px/1 {TEXT_FONT}; cursor: pointer;
}}
span.ish-cite {{ cursor: default; }}
button.ish-cite:hover, .ish-cite.ish-on {{
  background: var(--ish-primary); color: var(--ish-panel);
}}
.ish-remote .ish-cite {{
  background: var(--ish-secondary-tint); color: var(--ish-secondary-on-tint);
}}
.ish-remote button.ish-cite:hover, .ish-remote .ish-cite.ish-on {{
  background: var(--ish-secondary); color: var(--ish-panel);
}}
.ish-cite:focus-visible {{
  outline: 2px solid var(--ish-primary); outline-offset: 1px;
}}
/* The tip of a chip is fixed to the window, so it never widens a box
   that scrolls. A long path wraps inside the column of the chat. */
.ish-cite-tip {{
  display: none; position: fixed; z-index: 3000; width: max-content;
  max-width: 420px; padding: 4px 8px; border-radius: 6px;
  white-space: normal; overflow-wrap: anywhere;
  background: var(--ish-text); color: var(--ish-panel);
  font: 400 12px/1.4 {CODE_FONT}; pointer-events: none;
  box-shadow: 0 6px 18px var(--ish-lift);
}}
.ish-cite-tip.ish-shown {{ display: block; }}
.ish-actions {{ gap: 8px; margin-top: 6px; flex-wrap: wrap; }}
.ish-actions .q-btn {{ min-height: 32px; font-size: 12.5px; }}
.ish-usage {{ white-space: pre; padding-left: 4px; }}
/* The question: a box in the accent of the side, as the query of Search. */
.ish-composer-box {{ padding: 10px 28px 18px; }}
.ish-composer {{
  max-width: 820px; border: 1px solid var(--ish-primary); border-radius: 14px;
  box-shadow: 0 0 0 4px var(--ish-primary-tint); background: var(--ish-field);
  padding: 6px 10px 8px 14px;
}}
.ish-remote .ish-composer {{
  border-color: var(--ish-secondary);
  box-shadow: 0 0 0 4px var(--ish-secondary-tint);
}}
.ish-composer .q-field--borderless .q-field__native {{
  font-size: 15px; line-height: 1.5;
}}
.ish-composer-filters {{ width: 300px; flex: 0 1 300px; }}
/* The question has two sizes, and a longer text scrolls inside each. The
   small field grows with its text up to 8 lines. The large field has one
   height with any text: about 40 % of the window, and less in a low window.
   --ish-chat-room is what the chat and the parts around the field keep. */
.ish-composer-box {{
  --ish-chat-room: 420px;
  --ish-question-large: max(52px, min(40vh, 100vh - var(--ish-chat-room)));
  --ish-question-small: min(203px, var(--ish-question-large));
}}
.ish-composer-box.ish-vim {{ --ish-chat-room: 450px; }}
.ish-composer-box .ish-question textarea {{
  max-height: var(--ish-question-small); overflow-y: auto !important;
}}
.ish-composer-box.ish-large .ish-question textarea {{
  height: var(--ish-question-large) !important; max-height: none; resize: none;
}}
/* The list of the commands takes its room from the large field: the height
   of the list, its margin, and the gap of the box. In a low window the list
   shrinks, so the chat stays readable and the box stays in the view. */
.ish-composer-box.ish-large .ish-slash {{ max-height: 160px; }}
.ish-composer-box.ish-large:not(.ish-vim[data-ish-mode=normal]):has(
  .ish-slash:not(.hidden)) .ish-question textarea {{
  height: max(52px, var(--ish-question-large) - 192px) !important;
}}
.ish-chat-main:has(.ish-slash:not(.hidden)) .ish-chat {{
  flex: 1 1 0; min-height: 88px;
}}
.ish-chat-main:has(.ish-slash:not(.hidden)) .ish-composer-box {{ min-height: 0; }}
.ish-chat-main:has(.ish-slash:not(.hidden)) .ish-composer-box > * {{ flex: none; }}
.ish-chat-main:has(.ish-slash:not(.hidden)) .ish-composer-box > .ish-slash {{
  flex: 0 1 auto;
}}
.ish-send-hint {{ flex: 0 1 auto; min-width: 0; }}
@media (max-width: 1400px) {{ .ish-send-hint {{ display: none; }} }}
.q-btn.ish-send {{ width: 36px; height: 36px; border-radius: 10px; }}
/* The keymap vim: the mode above the question, the prompt before it, and
   the keys below it. The normal mode draws its cursor as a selection of
   one character, and on an empty field as a block at its start. */
.ish-vim-modes, .ish-vim-keys {{ display: none; }}
.ish-composer-box.ish-vim .ish-vim-modes {{
  display: flex; max-width: 820px; justify-content: flex-end; padding: 0 4px 4px;
  font-family: {CODE_FONT}; font-size: 12px;
}}
.ish-composer-box.ish-vim .ish-vim-keys {{
  display: flex; max-width: 820px; gap: 16px; padding: 10px 4px 0;
  color: var(--ish-muted); font-size: 12px;
}}
.ish-vim-keys b {{ font-family: {CODE_FONT}; color: var(--ish-primary); }}
.ish-remote .ish-vim-keys b {{ color: var(--ish-secondary); }}
.ish-composer-box.ish-vim .ish-send-hint {{ display: none; }}
.ish-vim-modes .ish-vim-insert {{ color: var(--ish-muted); }}
.ish-vim-modes .ish-vim-normal {{ color: var(--ish-warning); font-weight: 600; }}
.ish-composer-box.ish-vim:not([data-ish-mode=normal]) .ish-vim-normal,
.ish-composer-box.ish-vim[data-ish-mode=normal] .ish-vim-insert,
.ish-composer-box.ish-vim[data-ish-mode=normal] .ish-slash {{ display: none; }}
.ish-vim .ish-question::before {{
  content: "❯"; align-self: flex-start; margin-right: 10px;
  font-size: 15px; font-weight: 700; line-height: 40px;
  color: var(--ish-primary-on-field);
  margin-top: 9px;
}}
.ish-vim[data-ish-mode=normal] .ish-question::before {{ content: "❮"; }}
.ish-remote .ish-vim .ish-question::before {{
  color: var(--ish-secondary-on-field);
}}
.ish-vim[data-ish-mode=normal] textarea::selection {{
  background: var(--ish-primary); color: var(--ish-field);
}}
.ish-vim[data-ish-mode=normal] textarea:placeholder-shown {{
  caret-color: transparent;
}}
.ish-vim[data-ish-mode=normal]
  .q-field__control-container:has(textarea:placeholder-shown)::before {{
  content: ""; position: absolute; left: 0; top: 20px; width: 0.55em;
  height: 20px; font-size: 15px; background: var(--ish-primary); opacity: 0.55;
}}
.ish-remote .ish-vim[data-ish-mode=normal] textarea::selection {{
  background: var(--ish-secondary);
}}
/* The commands of a chat, over the question while it starts with "/". */
.ish-slash {{
  max-width: 820px; max-height: 280px; overflow-y: auto; margin-bottom: 8px;
  padding: 6px; border: 1px solid var(--ish-border); border-radius: 12px;
  background: var(--ish-panel); box-shadow: 0 8px 24px var(--ish-lift);
}}
.ish-slash-row {{
  display: flex; align-items: baseline; gap: 12px; padding: 6px 10px;
  border-radius: 8px; cursor: pointer; min-width: 0; align-self: stretch;
}}
.ish-slash-row:hover {{ background: var(--ish-chip); }}
.ish-slash-row.ish-selected {{ background: var(--ish-primary-tint); }}
.ish-remote .ish-slash-row.ish-selected {{ background: var(--ish-secondary-tint); }}
.ish-slash-name {{
  flex: none; font-family: {CODE_FONT}; font-size: 13px; font-weight: 600;
  color: var(--ish-primary); white-space: nowrap;
}}
.ish-remote .ish-slash-name {{ color: var(--ish-secondary); }}
/* A line under the mouse draws its name on the chip, and the selected
   line on the tint, so the name takes the color of a text on each. The
   selected line comes last, so it wins under the mouse. */
.ish-slash-row:hover .ish-slash-name {{ color: var(--ish-primary-on-chip); }}
.ish-remote .ish-slash-row:hover .ish-slash-name {{
  color: var(--ish-secondary-on-chip);
}}
.ish-slash-row.ish-selected .ish-slash-name {{ color: var(--ish-primary-on-tint); }}
.ish-remote .ish-slash-row.ish-selected .ish-slash-name {{
  color: var(--ish-secondary-on-tint);
}}
.ish-slash-detail {{
  flex: 1 1 auto; min-width: 0; font-size: 12.5px; color: var(--ish-muted);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}}
/* "Ask about this" shows below a text selected in an answer. */
.q-btn.ish-quote-ask {{
  display: none; position: fixed; z-index: 3000;
  box-shadow: 0 8px 24px var(--ish-lift);
}}
.q-btn.ish-quote-ask.ish-shown {{ display: inline-flex; }}
/* The sources of one answer: a card for each, cited first. */
.ish-sources {{
  width: var(--ish-sources-w, 340px); flex: 0 1 var(--ish-sources-w, 340px);
  min-width: 0;
  background: var(--ish-background); border-left: 1px solid var(--ish-border);
}}
.ish-sources-head {{
  padding: 12px 16px; gap: 6px; border-bottom: 1px solid var(--ish-divider);
  min-height: 56px;
}}
.ish-sources-title {{ font-weight: 600; margin-right: 6px; }}
.ish-source-cards {{
  flex: 1 1 0; min-height: 0; overflow-y: auto; padding: 12px; gap: 10px;
}}
.ish-source-cards > * {{ align-self: stretch; max-width: 100%; }}
.q-item.ish-source-card {{
  background: var(--ish-panel); border-radius: 12px; padding: 10px 12px;
  box-shadow: 0 0 0 1px var(--ish-border); min-height: 0; flex: 0 0 auto;
}}
.q-item.ish-source-card.ish-selected {{
  background: var(--ish-panel);
  box-shadow: 0 0 0 1.5px var(--ish-primary), 0 6px 18px var(--ish-lift);
}}
.ish-remote .q-item.ish-source-card.ish-selected {{
  box-shadow: 0 0 0 1.5px var(--ish-secondary), 0 6px 18px var(--ish-lift);
}}
.ish-cite-badge {{
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 20px; height: 20px; padding: 0 5px; border-radius: 6px;
  background: var(--ish-primary-tint); color: var(--ish-primary-on-tint);
  font-size: 11.5px; font-weight: 600; flex: none;
}}
.ish-selected .ish-cite-badge {{
  background: var(--ish-primary); color: var(--ish-panel);
}}
.ish-source-name {{
  font-family: {CODE_FONT}; font-size: 13px; font-weight: 600; flex: 0 1 auto;
}}
.ish-source-name.ish-source-doc {{ font-family: {TEXT_FONT}; }}
.ish-source-path {{
  font-family: {CODE_FONT}; font-size: 11.5px; color: var(--ish-muted);
}}
.ish-new {{
  font-size: 10.5px; font-weight: 600; padding: 1px 7px; border-radius: 999px;
  background: var(--ish-positive-tint); color: var(--ish-positive);
}}
.ish-kept-note {{ color: var(--ish-muted); }}
.ish-kept-note.ish-changed {{
  color: var(--ish-warning); background: var(--ish-warning-tint);
  padding: 2px 6px; border-radius: 6px;
}}
.ish-kept-gone {{ color: var(--ish-negative); }}
/* The source view: a dialog over the window. The numbers stay out of a
   selection, so a copy holds the code alone. */
.ish-view {{ background: var(--ish-panel); color: var(--ish-text); }}
.ish-view-head {{ padding: 12px 16px; border-bottom: 1px solid var(--ish-border); }}
.ish-view-note {{ padding: 6px 16px; min-height: 28px; }}
/* A long heading takes two rows at most, and never the room of a button. */
.ish-view-title {{
  flex: 0 1 auto; min-width: 0; overflow: hidden; overflow-wrap: anywhere;
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2;
}}
.ish-view-code {{ overflow: auto; min-height: 0; flex: 1 1 0; }}
.ish-view-code {{ --ish-gutter: 64px; }}
.ish-view-code .{CODE_CLASS} pre {{
  line-height: 22px; font-size: 13px; padding: 4px 0 24px; user-select: text;
}}
.ish-view-code .{CODE_CLASS} .linenos {{
  display: inline-block; width: var(--ish-gutter); text-align: right;
  padding-right: 18px;
  user-select: none; -webkit-user-select: none;
}}
.ish-source-code {{
  max-height: 320px; overflow: auto; border-radius: 8px; margin-top: 6px;
  background: var(--ish-background); font-size: 12px;
}}
.ish-source-code .{CODE_CLASS} pre {{ padding: 8px 0; line-height: 1.6; }}
"""

_BASE = _LAYOUT + _COMPONENTS

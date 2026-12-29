"""Test the color schemes of the GUI, and the look of its components."""

import re
import subprocess
from dataclasses import fields
from pathlib import Path

import pytest
from pygments.style import Style
from pygments.styles import get_style_by_name
from pygments.token import Comment, Token

from ish.interfaces.gui import theme
from ish.interfaces.palettes import READABLE, VISIBLE, code_colors, contrast


class TestModes:
    def test_the_toggle_goes_system_dark_light_and_round(self) -> None:
        assert theme.next_mode("system") == "dark"
        assert theme.next_mode("dark") == "light"
        assert theme.next_mode("light") == "system"

    def test_an_unknown_mode_goes_to_the_first(self) -> None:
        assert theme.next_mode("sepia") == "system"

    def test_system_and_an_unknown_mode_follow_the_operating_system(self) -> None:
        assert theme.dark_of("system") is None
        assert theme.dark_of("sepia") is None
        assert theme.dark_of("dark") is True
        assert theme.dark_of("light") is False

    def test_every_mode_has_an_icon(self) -> None:
        assert set(theme.ICONS) == set(theme.MODES)


class TestStyleSheet:
    def test_each_mode_keys_on_the_class_quasar_gives_the_body(self) -> None:
        sheet = theme.css()
        assert ".ish-scheme-gruvbox.body--dark { --ish-background: #1d2021;" in sheet
        assert ".ish-scheme-gruvbox.body--light { --ish-background: #f2e5bc;" in sheet
        assert ".ish-scheme-ish.body--light { --ish-background: #f7f6f3;" in sheet
        assert ".ish-scheme-ish.body--dark { --ish-background: #121212;" in sheet

    def test_quasar_draws_its_components_in_the_colors_of_the_mode(self) -> None:
        sheet = theme.css()
        assert f"--q-primary: {theme.DARK.primary} !important;" in sheet
        assert f"--q-primary: {theme.PAPER.primary} !important;" in sheet

    def test_code_takes_the_gruvbox_style_of_its_mode(self) -> None:
        sheet = theme.css()
        assert f".ish-scheme-gruvbox.body--dark .{theme.CODE_CLASS} .k" in sheet
        assert f".ish-scheme-nord.body--light .{theme.CODE_CLASS} .k" in sheet

    def test_wide_content_wraps_and_never_widens_the_window(self) -> None:
        """A wide table of an answer pushed the whole window to the right."""
        sheet = theme.css()
        assert ".ish-view * { min-width: 0; }" in sheet
        assert ".ish-answer table { width: 100%; table-layout: auto; }" in sheet
        assert "overflow-x: auto" not in sheet
        assert "overflow-x: hidden !important;" in sheet

    def test_the_rail_never_shrinks(self) -> None:
        """In chat, wide content squeezed the icon bar of the views."""
        sheet = theme.css()
        assert ".ish-main > .ish-rail { flex: 0 0 auto;" in sheet
        assert "white-space: pre-wrap; overflow-wrap: anywhere;" in sheet

    def test_every_scheme_has_both_modes_and_a_code_style_pygments_knows(
        self,
    ) -> None:
        for dark, light in theme.SCHEMES.values():
            for palette in (dark, light):
                syntax = palette.syntax
                assert (
                    syntax in theme.CODE_STYLES
                    if isinstance(syntax, str)
                    else issubclass(syntax, Style)
                )

    def test_the_settings_offer_every_scheme(self) -> None:
        from ish.settings import choices_of

        assert choices_of("gui_scheme") == tuple(theme.SCHEMES)

    def test_an_unknown_scheme_shows_the_default(self) -> None:
        assert theme.scheme_class("sepia") == "ish-scheme-ish"

    def test_a_code_style_outweighs_the_code_of_the_scheme(self) -> None:
        sheet = theme.code_css("monokai")
        selector = ".ish-style-monokai.ish-style-monokai.ish-style-monokai"
        assert f"{selector} .{theme.CODE_CLASS} .k" in sheet

    def test_an_answer_has_the_lists_tailwind_resets(self) -> None:
        sheet = theme.css()
        assert ".ish-answer ul { list-style: disc;" in sheet
        assert ".ish-answer ol { list-style: decimal;" in sheet

    def test_a_palette_names_no_syntax_variable(self) -> None:
        assert "--ish-syntax" not in theme.css()


def gsettings(out: str = "", code: int = 0, error: Exception | None = None):
    def run(words, **_kwargs):
        if error is not None:
            raise error
        return subprocess.CompletedProcess(words, code, out, "")

    return run


def settings_ini(home: Path, version: str, text: str) -> None:
    (home / version).mkdir(parents=True, exist_ok=True)
    (home / version / "settings.ini").write_text(text, encoding="utf-8")


class TestDesktopPrefersDark:
    """Sway runs no portal, so a webview cannot tell what the desktop prefers."""

    def test_another_system_leaves_it_to_the_webview(self) -> None:
        assert theme.desktop_prefers_dark("darwin", {}) is None

    @pytest.mark.parametrize(
        ("value", "dark"), [("Adwaita:dark", True), ("Adwaita:light", False)]
    )
    def test_gtk_theme_says_it_first(self, value: str, dark: bool) -> None:
        run = gsettings("'prefer-light'" if dark else "'prefer-dark'")
        assert theme.desktop_prefers_dark("linux", {"GTK_THEME": value}, run) is dark

    @pytest.mark.parametrize(
        ("out", "dark"), [("'prefer-dark'\n", True), ("'prefer-light'\n", False)]
    )
    def test_the_color_scheme_of_gsettings(self, out: str, dark: bool) -> None:
        assert theme.desktop_prefers_dark("linux", {}, gsettings(out)) is dark

    def test_the_gtk_settings_file_asks_for_dark(self, tmp_path: Path) -> None:
        settings_ini(
            tmp_path, "gtk-3.0", "[Settings]\ngtk-application-prefer-dark-theme=1\n"
        )
        environ = {"XDG_CONFIG_HOME": str(tmp_path)}
        assert theme.desktop_prefers_dark("linux", environ, gsettings("'default'"))

    def test_a_dark_gtk_theme_is_dark(self, tmp_path: Path) -> None:
        settings_ini(tmp_path, "gtk-4.0", "[Settings]\ngtk-theme-name=Gruvbox-Dark\n")
        environ = {"XDG_CONFIG_HOME": str(tmp_path)}
        assert theme.desktop_prefers_dark("linux", environ, gsettings(code=1))

    @pytest.mark.parametrize(
        "run",
        [
            gsettings(error=OSError("none")),
            gsettings(error=subprocess.TimeoutExpired("g", 1)),
        ],
    )
    def test_nothing_said_leaves_it_to_the_webview(self, tmp_path: Path, run) -> None:
        settings_ini(tmp_path, "gtk-3.0", "[Settings]\ngtk-theme-name=Adwaita\n")
        settings_ini(tmp_path, "gtk-4.0", "not a settings file")
        environ = {"XDG_CONFIG_HOME": str(tmp_path)}
        assert theme.desktop_prefers_dark("linux", environ, run) is None

    def test_the_home_config_and_the_process_environment_are_the_default(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.delenv("GTK_THEME", raising=False)
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setattr(theme.Path, "home", lambda: tmp_path)
        settings_ini(
            tmp_path / ".config", "gtk-3.0", "[Settings]\ngtk-theme-name=X-Dark\n"
        )
        assert theme.desktop_prefers_dark("linux", run=gsettings(code=1))

    def test_system_takes_what_the_desktop_prefers(self) -> None:
        assert theme.dark_of("system", True) is True
        assert theme.dark_of("dark", False) is True


PALETTES = [
    pytest.param(palette, id=f"{name}-{mode}")
    for name, pair in theme.SCHEMES.items()
    for mode, palette in zip(("dark", "light"), pair, strict=True)
]

# What the window draws on what, and the contrast each pair needs: 4.5:1
# for text, 3:1 for an icon.
READS = [
    *(
        pytest.param(role, surface, 4.5, id=f"{role}-on-{surface}")
        for role in ("text", "muted")
        for surface in (
            "background",
            "panel",
            "field",
            "chip",
            "primary_tint",
            "secondary_tint",
        )
    ),
    # A status label on the page, on a pane, and in its pill.
    *(
        pytest.param(status, surface, 4.5, id=f"{status}-on-{surface}")
        for status in ("positive", "negative", "warning")
        for surface in ("background", "panel", f"{status}_tint")
    ),
    # The text of a notification of each status.
    *(
        pytest.param("text", f"{status}_tint", 4.5, id=f"notify-{status}")
        for status in ("positive", "negative", "warning")
    ),
    # A filled button, a tooltip, and a plain notification.
    pytest.param("panel", "text", 4.5, id="filled-button"),
    # The option chosen in a list, and the button of this machine.
    pytest.param("primary", "panel", 4.5, id="primary-on-panel"),
    pytest.param("primary", "background", 4.5, id="primary-on-background"),
    # The accent of this machine reads on its tint in every scheme, so a
    # text on that tint keeps the accent.
    pytest.param("primary", "primary_tint", 4.5, id="primary-on-primary-tint"),
    # A link of an answer, and the button of a server.
    pytest.param("secondary", "panel", 4.5, id="secondary-on-panel"),
    pytest.param("secondary", "background", 4.5, id="secondary-on-background"),
    # The icon of a server on its tint. A text on that tint takes on().
    pytest.param("secondary", "secondary_tint", 3.0, id="server-icon-on-tint"),
]

TEXT, ICON = 4.5, 3.0

# Each rule of the style sheet that colors a text or an icon in an
# accent, or in a role ACCENT-on-NAME. Each entry gives each surface
# behind the rule and the contrast it needs. A new rule in an accent
# fails the test until it is listed here with its surfaces.
ACCENT_RULES: dict[str, tuple[tuple[str, ...], float]] = {
    # The class of a Quasar color prop. No view passes one of an accent.
    ".text-ish-primary": (("panel",), TEXT),
    ".text-ish-secondary": (("panel",), TEXT),
    # A link of an answer, on the pane of the chat.
    ".ish-answer a": (("panel",), TEXT),
    ".ish-link": (("panel",), TEXT),
    # The side button of the status line, and a button on a card of Trees.
    ".q-btn.ish-local": (("panel",), TEXT),
    ".q-btn.ish-server": (("panel",), TEXT),
    # The label of a focused field, outlined on the field or plain on a pane.
    "body .q-field--highlighted .q-field__label": (("field", "panel"), TEXT),
    # The icon of a server, and of an action of the palette on a server.
    ".ish-server-icon": (("secondary_tint",), ICON),
    (
        ".ish-palette-icon.ish-palette-server, "
        ".ish-selected .ish-palette-icon.ish-palette-server"
    ): (("secondary_tint",), ICON),
    # The pills, the place shown on the rail, and the active tab.
    ".ish-pill.ish-open": (("primary_tint",), TEXT),
    ".ish-pill.ish-side-local": (("primary_tint",), TEXT),
    ".ish-pill.ish-side-server": (("secondary_tint",), TEXT),
    ".ish-rail .q-btn.ish-active": (("primary_tint",), TEXT),
    "body .q-tab--active": (("primary_tint",), TEXT),
    # The side read, raised on the pane of the switch.
    ".ish-side .q-btn.ish-on.ish-side-local": (("panel",), TEXT),
    ".ish-side .q-btn.ish-on.ish-side-server": (("panel",), TEXT),
    # A key of the bar, on the status line and on the chip under the mouse.
    ".ish-key": (("panel",), TEXT),
    ".ish-remote .ish-key": (("panel",), TEXT),
    ".ish-key-entry:is(:hover, :focus-visible) .ish-key": (("chip",), TEXT),
    ".ish-remote .ish-key-entry:is(:hover, :focus-visible) .ish-key": (
        ("chip",),
        TEXT,
    ),
    # "Search all" below the facets, on the page of the results.
    ".q-btn.ish-search-all": (("background",), TEXT),
    ".ish-remote .q-btn.ish-search-all": (("background",), TEXT),
    # The icon of the selected action of the palette, on the pane.
    ".ish-selected .ish-palette-icon": (("panel",), ICON),
    ".ish-remote .ish-selected .ish-palette-icon": (("panel",), ICON),
    # The pin of a kept chat, on the page, and on the row of the open chat.
    ".ish-chat-pin": (("background", "panel"), ICON),
    # The number of a line of a result that holds a word of the query, on
    # the pane of the preview and on the page behind a source card.
    ".ish-code .ish-lit .linenos": (("panel", "background"), TEXT),
    # A citation, and the number of a source.
    ".ish-cite": (("primary_tint",), TEXT),
    ".ish-remote .ish-cite": (("secondary_tint",), TEXT),
    ".ish-cite-badge": (("primary_tint",), TEXT),
    # The name of a command of the / list. It sits plain on the pane, on
    # the chip under the mouse, and on the tint of the selected line.
    ".ish-slash-name": (("panel",), TEXT),
    ".ish-remote .ish-slash-name": (("panel",), TEXT),
    ".ish-slash-row:hover .ish-slash-name": (("chip",), TEXT),
    ".ish-remote .ish-slash-row:hover .ish-slash-name": (("chip",), TEXT),
    ".ish-slash-row.ish-selected .ish-slash-name": (("primary_tint",), TEXT),
    ".ish-remote .ish-slash-row.ish-selected .ish-slash-name": (
        ("secondary_tint",),
        TEXT,
    ),
    # The keys of each mode of Vim below the question, on the pane of the
    # chat, and the prompt before the question, in its field.
    ".ish-vim-keys b": (("panel",), TEXT),
    ".ish-remote .ish-vim-keys b": (("panel",), TEXT),
    ".ish-vim .ish-question::before": (("field",), TEXT),
    ".ish-remote .ish-vim .ish-question::before": (("field",), TEXT),
}

# A color property in an accent, or in a role of a text on a highlight,
# with any spacing. A border color or a background is no color property.
ACCENT_COLOR = re.compile(
    r"(?<![-\w])color\s*:\s*var\(\s*--ish-"
    r"(primary|secondary)(?:-on-(tint|field|chip))?\s*\)"
)


class TestContrast:
    """Every text and icon the window draws reads on its surface."""

    def test_the_ratio_follows_wcag(self) -> None:
        assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
        assert contrast("#ffffff", "#000000") == pytest.approx(21.0)
        assert contrast("#777777", "#777777") == pytest.approx(1.0)
        assert contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)

    @pytest.mark.parametrize("palette", PALETTES)
    @pytest.mark.parametrize(("role", "surface", "need"), READS)
    def test_each_role_reads_on_its_surface(
        self, palette: theme.Palette, role: str, surface: str, need: float
    ) -> None:
        ratio = contrast(getattr(palette, role), getattr(palette, surface))
        assert ratio >= need, f"{role} on {surface}: {ratio:.2f}"

    @pytest.mark.parametrize("palette", PALETTES)
    @pytest.mark.parametrize("accent", theme.ACCENTS)
    @pytest.mark.parametrize("highlight", theme.HIGHLIGHTS)
    def test_a_text_in_an_accent_reads_on_each_highlight(
        self, palette: theme.Palette, accent: str, highlight: str
    ) -> None:
        surface = theme.surface_role(accent, highlight)
        shown = theme.on(palette, accent, surface)
        ratio = contrast(shown, getattr(palette, surface))
        assert ratio >= 4.5, f"{accent} text on {surface}: {ratio:.2f}"

    def test_paper_positive_is_darker_than_the_mockup_to_read_on_its_tint(
        self,
    ) -> None:
        tint = theme.PAPER.positive_tint
        assert contrast("#2f8f46", tint) < 4.5
        assert contrast(theme.PAPER.positive, tint) >= 4.5


def rules(sheet: str) -> list[tuple[str, str]]:
    """Return each rule of *sheet* as its selector and its body, with no comment."""
    plain = re.sub(r"/\*.*?\*/", "", sheet, flags=re.DOTALL)
    return [
        (" ".join(selector.split()), body)
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", plain)
    ]


def test_a_notice_shows_above_the_status_line_and_takes_no_click() -> None:
    """It lay over the keys, so a click on a key did nothing and took the focus."""
    of = dict(rules(theme.css()))
    height = re.search(r"height: (\d+px)", of[".q-footer"])
    assert height is not None
    assert f"bottom: {height[1]};" in of[".q-notifications__list--bottom"]
    # A person can mark the text of an error, to copy it.
    [passes] = [name for name in of if name.startswith(".q-notification:not(")]
    assert passes == (
        ".q-notification:not(.bg-ish-negative-tint, .bg-ish-warning-tint)"
    )
    assert "pointer-events: none;" in of[passes]


def test_a_notice_leaves_the_question_of_chat_in_view() -> None:
    """It lies below the title, so Send and Stop stay in reach while it shows."""
    of = dict(rules(theme.css()))
    place = of["body:has(.ish-chat-main) .q-notifications__list--bottom"]
    assert "bottom: auto;" in place
    assert f"top: {theme.CHAT_HEAD_PX}px;" in place


def test_an_entry_that_waits_keeps_its_room() -> None:
    of = dict(rules(theme.css()))
    assert "visibility: hidden;" in of[".ish-key-held"]


def accent_rules(sheet: str) -> dict[str, tuple[str, str | None]]:
    """Return each rule of *sheet* that colors in an accent, with its role.

    The role is the accent and the name of its highlight, or None for
    the accent itself.
    """
    found = {}
    for selector, body in rules(sheet):
        for accent, highlight in ACCENT_COLOR.findall(body):
            found[selector] = (accent, highlight or None)
    return found


def drawn(palette: theme.Palette, accent: str, highlight: str | None) -> str:
    """Return the color that the role of *accent* on *highlight* gives."""
    if highlight is None:
        return getattr(palette, accent)
    return theme.on(palette, accent, theme.surface_role(accent, highlight))


class TestAPageAndAPaneOfOneColor:
    """What stands on the page or in a pane shows when the two share a color.

    Gruvbox dark draws both in its hard background. The row of the open
    chat takes the color of a pane and lies on the page. A block of code in
    an answer takes the color of the page and lies in a pane. In one color,
    neither has an edge.
    """

    def test_gruvbox_dark_draws_the_page_and_the_panes_in_the_hard_background(
        self,
    ) -> None:
        assert theme.DARK.background == theme.DARK.panel == "#1d2021"

    @pytest.mark.parametrize("palette", PALETTES)
    def test_the_open_chat_stands_out_from_the_page(
        self, palette: theme.Palette
    ) -> None:
        assert theme.raised_on_page(palette) != palette.background

    @pytest.mark.parametrize("palette", PALETTES)
    def test_a_block_of_code_stands_out_from_its_pane(
        self, palette: theme.Palette
    ) -> None:
        assert theme.inset_in_pane(palette) != palette.panel

    @pytest.mark.parametrize(
        "palette", [p for p in PALETTES if p.values[0] is not theme.DARK]
    )
    def test_a_scheme_with_two_colors_keeps_them(self, palette: theme.Palette) -> None:
        assert theme.raised_on_page(palette) == palette.panel
        assert theme.inset_in_pane(palette) == palette.background

    @pytest.mark.parametrize("palette", PALETTES)
    def test_the_accent_and_the_texts_read_on_both(
        self, palette: theme.Palette
    ) -> None:
        for surface in (theme.raised_on_page(palette), theme.inset_in_pane(palette)):
            assert contrast(palette.text, surface) >= TEXT
            assert contrast(palette.muted, surface) >= TEXT
            assert contrast(palette.primary, surface) >= ICON

    def test_the_sheet_draws_both(self) -> None:
        sheet = theme.css()
        dark = sheet.split(".ish-scheme-gruvbox.body--dark {", 1)[1].split("}", 1)[0]
        assert f"--ish-raised: {theme.DARK.field};" in dark
        assert f"--ish-inset: {theme.DARK.field};" in dark
        drawn_by = dict(rules(sheet))
        row = drawn_by[".q-btn.ish-chat-row.ish-on"]
        assert "background: var(--ish-raised);" in row
        for block in (
            ".ish-answer pre",
            ".ish-answer th",
            f".ish-answer .{theme.CODE_CLASS} pre",
        ):
            assert "background: var(--ish-inset);" in drawn_by[block]


class TestEveryAccentReadsOnItsSurface:
    """Each text and icon in an accent reads on each surface behind it.

    The selected command of the / list of a server drew ``secondary`` on
    ``secondary_tint``: 3.98:1 to 4.21:1 in four modes, where a text
    needs 4.5:1. ``ACCENT_RULES`` names the surfaces of every such rule.
    It found two more faults. The label of a focused field read at
    4.26:1 on ``field`` in solarized dark. The name of a command under
    the mouse read at 4.00:1 to 4.46:1 on ``chip`` in seven modes.
    """

    def test_every_rule_in_an_accent_is_listed_with_its_surfaces(self) -> None:
        found = set(accent_rules(theme.css()))
        assert found - set(ACCENT_RULES) == set(), "an accent rule with no surface"
        assert set(ACCENT_RULES) - found == set(), "a listed rule is gone"

    @pytest.mark.parametrize("palette", PALETTES)
    def test_each_listed_rule_reads_on_each_surface(
        self, palette: theme.Palette
    ) -> None:
        faded = []
        for selector, (accent, highlight) in accent_rules(theme.css()).items():
            surfaces, need = ACCENT_RULES[selector]
            color = drawn(palette, accent, highlight)
            for surface in surfaces:
                ratio = contrast(color, getattr(palette, surface))
                if ratio < need:
                    faded.append(f"{selector} on {surface}: {ratio:.2f}")
        assert faded == []

    @pytest.mark.parametrize(
        ("palette", "accent", "surface"),
        [
            (theme.SOLARIZED_DARK, "secondary", "secondary_tint"),
            (theme.NORD_DARK, "secondary", "secondary_tint"),
            (theme.NORD_LIGHT, "secondary", "secondary_tint"),
            (theme.CATPPUCCIN_LIGHT, "secondary", "secondary_tint"),
            (theme.SOLARIZED_DARK, "primary", "field"),
            (theme.SOLARIZED_DARK, "primary", "chip"),
            (theme.NORD_DARK, "secondary", "chip"),
        ],
    )
    def test_an_accent_that_fades_gives_way_to_the_text(
        self, palette: theme.Palette, accent: str, surface: str
    ) -> None:
        assert contrast(getattr(palette, accent), getattr(palette, surface)) < 4.5
        assert theme.on(palette, accent, surface) == palette.text

    def test_an_accent_that_reads_keeps_its_color(self) -> None:
        for palette in (theme.INK, theme.PAPER):
            for accent in theme.ACCENTS:
                surface = theme.surface_role(accent, "tint")
                assert theme.on(palette, accent, surface) == getattr(palette, accent)

    def test_each_mode_gives_the_color_of_a_text_on_each_highlight(self) -> None:
        sheet = theme.css()
        solarized = sheet.split(".ish-scheme-solarized.body--dark {", 1)[1]
        mode = solarized.split("}", 1)[0]
        text, primary = theme.SOLARIZED_DARK.text, theme.SOLARIZED_DARK.primary
        assert f"--ish-secondary-on-tint: {text};" in mode
        assert f"--ish-primary-on-tint: {primary};" in mode
        assert f"--ish-primary-on-field: {text};" in mode
        assert f"--ish-primary-on-chip: {text};" in mode

    def test_the_command_takes_the_role_of_its_highlight(self) -> None:
        roles = accent_rules(theme.css())
        name = ".ish-slash-name"
        assert roles[f".ish-slash-row.ish-selected {name}"] == ("primary", "tint")
        assert roles[f".ish-remote .ish-slash-row.ish-selected {name}"] == (
            "secondary",
            "tint",
        )
        assert roles[f".ish-slash-row:hover {name}"] == ("primary", "chip")
        # A line with no highlight keeps the accent on the pane.
        assert roles[f".ish-remote {name}"] == ("secondary", None)

    def test_the_label_of_a_focused_field_takes_the_role_of_the_field(self) -> None:
        label = "body .q-field--highlighted .q-field__label"
        assert accent_rules(theme.css())[label] == ("primary", "field")


class TestTheIshScheme:
    def test_it_is_the_default_and_the_first_choice(self) -> None:
        from ish.settings import Settings, choices_of

        assert Settings().gui_scheme == "ish"
        assert choices_of("gui_scheme")[0] == "ish"
        assert theme.DEFAULT_SCHEME == "ish"

    def test_a_light_desktop_gets_paper_and_a_dark_one_ink(self) -> None:
        from ish.settings import Settings

        dark, light = theme.SCHEMES[Settings().gui_scheme]
        assert theme.dark_of(Settings().gui_theme, False) is False
        assert light is theme.PAPER
        assert theme.dark_of(Settings().gui_theme, True) is True
        assert dark is theme.INK

    def test_its_code_takes_the_colors_of_paper_and_ink(self) -> None:
        sheet = theme.css()
        light = f".ish-scheme-ish.body--light .{theme.CODE_CLASS}"
        dark = f".ish-scheme-ish.body--dark .{theme.CODE_CLASS}"
        assert f"{light} .k {{ color: #8250DF }}" in sheet
        assert f"{dark} .k {{ color: #C9A0FF }}" in sheet

    def test_code_of_a_scheme_sits_on_its_pane(self) -> None:
        sheet = theme.css()
        selector = f".ish-scheme-ish.body--light .{theme.CODE_CLASS}"
        assert f"{selector} {{ background: transparent; }}" in sheet
        assert f"{selector} .hll" not in sheet
        assert "--ish-highlight" not in sheet


def mode_block(sheet: str, name: str, mode: str) -> str:
    """Return the variables of scheme *name* in *mode*, as the sheet sets them."""
    block = sheet.split(f".{theme.scheme_class(name)}.body--{mode} {{")[1]
    return block.split("}", 1)[0]


class TestRoles:
    def test_every_role_is_a_variable_of_every_mode(self) -> None:
        sheet = theme.css()
        roles = [f.name for f in fields(theme.Palette) if f.name != "syntax"]
        for name in theme.SCHEMES:
            for mode in ("dark", "light"):
                block = mode_block(sheet, name, mode)
                for role in roles:
                    assert f"--ish-{role.replace('_', '-')}: " in block

    def test_a_light_mode_keeps_the_dark_gray_of_quasar(self) -> None:
        """The class text-dark reads --q-dark, so it stays dark on a light page."""
        sheet = theme.css()
        for name in theme.SCHEMES:
            assert "--q-dark:" not in mode_block(sheet, name, "light")
            assert "--q-dark:" in mode_block(sheet, name, "dark")

    def test_info_takes_a_color_of_the_palette(self) -> None:
        sheet = theme.css()
        block = mode_block(sheet, "ish", "light")
        assert f"--q-info: {theme.PAPER.secondary} !important;" in block

    def test_each_color_a_notification_names_is_a_role_class(self) -> None:
        sheet = theme.css()
        names = re.findall(r'[cC]olor: "([\w-]+)"', theme.NOTIFY_SCRIPT)
        assert names
        for name in names:
            role = name.removeprefix("ish-").replace("-", "_")
            assert role in {f.name for f in fields(theme.Palette)}
            assert f".bg-{name} {{" in sheet or f".text-{name} {{" in sheet

    def test_every_type_of_notification_has_its_own_colors(self) -> None:
        for kind in ("positive", "negative", "warning", "info", "ongoing"):
            assert f'registerType("{kind}"' in theme.NOTIFY_SCRIPT
        assert "setDefaults" in theme.NOTIFY_SCRIPT

    def test_a_view_names_no_color(self) -> None:
        """Every color is a role of theme.py, so a scheme changes every view."""
        folder = Path(theme.__file__).parent
        for source in folder.rglob("*.py"):
            if source.name != "theme.py":
                assert colors_in(source.read_text()) == [], source.name

    @pytest.mark.parametrize(
        "text",
        [
            '.style("color: #fff")',
            '.style("background: hsl(0 0% 0%)")',
            '.style("border: 1px solid black")',
            '.props("color=red")',
            '.props("text-color=white")',
            '.classes("text-red-5")',
            '.classes("bg-primary")',
            'shade = "#aabbcc"',
            '.style("color: rgb(0, 0, 0)")',
        ],
    )
    def test_the_search_for_a_color_finds_one(self, text: str) -> None:
        assert colors_in(text)

    @pytest.mark.parametrize(
        "text",
        [
            'ui.link("Add", "#add")',
            '.style("max-width: 40%")',
            '.classes("text-lg ish-muted")',
            '.props("header-class=text-lg")',
            "# A comment that says red.",
        ],
    )
    def test_the_search_for_a_color_leaves_other_text(self, text: str) -> None:
        assert colors_in(text) == []

    def test_each_scheme_has_a_swatch_of_its_colors(self) -> None:
        sheet = theme.css()
        assert (
            ".ish-swatch-ish { background: linear-gradient(90deg, #f7f6f3 0 30%, "
            "#b4460a 30% 50%, #121212 50% 80%, #f0894a 80% 100%); }"
        ) in sheet
        for name, classes in theme.swatches().items():
            assert classes.split() == [theme.SWATCH_CLASS, theme.swatch_class(name)]
            assert f".{theme.swatch_class(name)} {{" in sheet


# The names of colors that a class of Quasar or Tailwind, or a style, may hold.
COLOR_NAMES = (
    "red|pink|purple|deep-purple|indigo|blue|light-blue|cyan|teal|green|"
    "light-green|lime|yellow|amber|orange|deep-orange|brown|grey|gray|"
    "blue-grey|white|black|primary|secondary|accent|positive|negative|"
    "warning|info|dark|slate|zinc|neutral|stone|emerald|sky|violet|fuchsia|"
    "rose|navy|maroon|olive|silver|gold|magenta|crimson|coral|salmon|beige"
)
COLOR_PATTERNS = (
    # A hex color where CSS or a prop holds one, or a string that is one.
    re.compile(r"[:,(=]\s*#[0-9a-fA-F]{3,8}\b"),
    re.compile(r"[\"']#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})[\"']"),
    re.compile(r"\b(?:rgba?|hsla?)\("),
    re.compile(r"\b(?:text-)?color="),
    re.compile(rf"\b(?:text|bg)-(?:{COLOR_NAMES})(?:-\d+)?\b"),
)
STYLE = re.compile(r"\.style\(\s*([\"'])(.*?)\1")
NAMED = re.compile(rf"\b(?:{COLOR_NAMES})\b")


def colors_in(text: str) -> list[str]:
    """Return each color that *text* names outside a role."""
    found = [m.group(0) for pattern in COLOR_PATTERNS for m in pattern.finditer(text)]
    for style in STYLE.finditer(text):
        found += NAMED.findall(style.group(2))
    return found


class TestComponents:
    def test_a_field_that_names_its_list_keeps_the_text_cursor(self) -> None:
        # Quasar draws each element with aria-controls as a button.
        selector = "input[aria-controls], textarea[aria-controls]"
        assert (selector, " cursor: text; ") in rules(theme.css())

    def test_labels_keep_their_case_and_nothing_ripples(self) -> None:
        sheet = theme.css()
        assert ".q-btn { text-transform: none;" in sheet
        assert ".q-ripple { display: none !important; }" in sheet
        assert ".q-btn:before { box-shadow: none !important; }" in sheet

    def test_the_keyboard_sees_a_ring_on_each_control(self) -> None:
        ring = theme.css().split(".q-btn:focus-visible", 1)[1].split("}", 1)[0]
        assert ".q-toggle:focus-visible" in ring
        assert "outline: 2px solid var(--ish-primary);" in ring
        assert "box-shadow: 0 0 0 5px var(--ish-primary-tint);" in ring

    def test_a_focused_field_shows_the_accent_and_its_tint(self) -> None:
        focused = theme.css().split(".q-field--highlighted .q-field__control:after", 1)
        rule = focused[1].split("}", 1)[0]
        assert "border: 1px solid var(--ish-primary);" in rule
        assert "box-shadow: 0 0 0 3px var(--ish-primary-tint);" in rule

    def test_the_fonts_prefer_inter_and_jetbrains_mono(self) -> None:
        """The window works offline, so it loads no font file."""
        assert theme.TEXT_FONT.startswith('"Inter", system-ui, ')
        assert theme.CODE_FONT.startswith('"JetBrains Mono", ui-monospace, ')
        sheet = theme.css()
        assert "@font-face" not in sheet
        assert "url(" not in sheet

    def test_a_button_takes_its_text_color_from_a_role(self) -> None:
        """No layer of NiceGUI and no class of Quasar colors the text of a button."""
        sheet = theme.css()
        assert theme.BUTTON_PROPS == f"text-color={theme.BUTTON_TEXT}"
        assert f".text-{theme.BUTTON_TEXT} {{ color: var(--ish-text); }}" in sheet
        assert (
            f".q-btn.bg-primary.text-{theme.BUTTON_TEXT} {{ color: var(--ish-panel); }}"
        ) in sheet
        assert "@layer" not in sheet

    def test_a_tab_panel_shows_the_page_color(self) -> None:
        """Quasar paints a tab panel white unless the sheet says otherwise."""
        assert "body .q-tab-panels { background: transparent; }" in theme.css()

    def test_a_marked_row_takes_the_tint_of_its_side(self) -> None:
        sheet = theme.css()
        assert ".ish-selected {\n  background: var(--ish-primary-tint);" in sheet
        assert (
            ".ish-remote .ish-selected {\n  background: var(--ish-secondary-tint);"
        ) in sheet

    def test_search_marks_the_side_in_its_accent_on_the_pane(self) -> None:
        """The pairs primary-on-panel and secondary-on-panel hold the contrast."""
        sheet = theme.css()
        on = ".ish-side .q-btn.ish-on"
        assert f"{on} {{\n  background: var(--ish-panel);" in sheet
        assert f"{on}.ish-side-local {{ color: var(--ish-primary); }}" in sheet
        assert f"{on}.ish-side-server {{ color: var(--ish-secondary); }}" in sheet
        assert "body.ish-remote .ish-query.q-field--outlined" in sheet
        # The score bar of the marked row fills in the accent of its side.
        fill = "background: linear-gradient(90deg, var(--ish-"
        assert f".ish-selected .ish-score {{\n  {fill}primary)" in sheet
        assert f".ish-remote .ish-selected .ish-score {{\n  {fill}secondary)" in sheet

    def test_a_hidden_preview_gives_the_list_the_width(self) -> None:
        sheet = theme.css()
        hidden = ".ish-search-split.ish-no-preview .q-splitter__before"
        assert f"{hidden} {{ width: 100% !important; }}" in sheet

    def test_a_long_file_name_never_covers_its_count(self) -> None:
        sheet = theme.css()
        assert "text-overflow: ellipsis; min-width: 0; flex: 0 1 auto;" in sheet
        assert "color: var(--ish-muted); white-space: nowrap; flex: none;" in sheet

    def test_a_long_line_of_the_preview_scrolls_and_never_wraps(self) -> None:
        sheet = theme.css()
        assert ".ish-code-pane .ish-code pre { white-space: pre; }" in sheet
        assert ".ish-preview-code { overflow: auto;" in sheet


class TestTheCodeOfAPaneCoversAllThatScrolls:
    """The background of a code style stopped short in the preview and the cards.

    The block of code was as wide as the pane and as tall as its lines.
    A line longer than the pane scrolled past the end of the background,
    and a short source left the rest of a tall pane in the page color.
    """

    def test_the_block_grows_to_its_longest_line_and_to_the_pane(self) -> None:
        sheet = theme.css()
        pane = f".{theme.CODE_PANE}"
        assert f"{pane} {{ display: flex; flex-direction: column; }}" in sheet
        assert (
            f"{pane} > .{theme.CODE_CLASS} {{\n"
            "  flex: 1 0 auto; width: max-content; min-width: 100%; max-width: none;\n"
            "}"
        ) in sheet

    def test_the_padding_of_the_preview_is_inside_the_block(self) -> None:
        sheet = theme.css()
        assert ".ish-preview-code { overflow: auto; min-height: 0; }" in sheet
        assert "line-height: 22px; font-size: 13px; padding: 10px 0;" in sheet

    def test_every_marked_line_spans_the_block(self) -> None:
        assert f"\n.{theme.CODE_CLASS} .ish-mark {{ display: block; }}" in theme.css()

    def test_a_marked_line_has_no_background(self) -> None:
        sheet = theme.css()
        start = sheet.index(f".{theme.CODE_CLASS} .ish-mark {{")
        rules = sheet[start : sheet.index("/* Code reads at the line height", start)]
        assert "background:" not in rules
        assert "background-color" not in rules

    def test_a_bold_number_is_a_line_of_the_result(self) -> None:
        rule = (
            f"\n.{theme.CODE_CLASS} .ish-mark .linenos "
            "{ color: var(--ish-text); font-weight: 700; }"
        )
        assert rule in theme.css()

    def test_the_accent_of_a_number_is_a_hit(self) -> None:
        """The two rules weigh the same, so the one of the hit comes last."""
        sheet = theme.css()
        hit = (
            f"\n.{theme.CODE_CLASS} .ish-lit .linenos {{ color: var(--ish-primary); }}"
        )
        assert hit in sheet
        assert sheet.index(hit) > sheet.index(
            f"\n.{theme.CODE_CLASS} .ish-mark .linenos"
        )


class TestNoCodeStyleWritesARuleForAllCode:
    """The line numbers took the background of the code style added last.

    Pygments writes the rules of ``span.linenos`` with no selector. Each
    scheme and each code style added its own, and the last one reached
    every block of code, so a style such as dracula painted a box behind
    each line number of every scheme.
    """

    @staticmethod
    def _unscoped(sheet: str) -> list[str]:
        return [
            line
            for line in sheet.splitlines()
            if line.startswith(("span.linenos", "td.linenos"))
        ]

    def test_the_style_sheet_and_a_code_style_scope_every_rule(self) -> None:
        assert self._unscoped(theme.css()) == []
        sheet = theme.code_css("dracula")
        assert self._unscoped(sheet) == []
        selector = ".ish-style-dracula.ish-style-dracula.ish-style-dracula"
        assert all(line.startswith(selector) for line in sheet.splitlines())

    def test_the_line_numbers_keep_their_color_and_room(self) -> None:
        assert (
            f".{theme.CODE_CLASS} .linenos {{\n"
            "  color: var(--ish-muted); padding-left: 0; padding-right: 1em;\n}"
        ) in theme.css()

    def test_a_row_the_keyboard_reaches_shows_a_ring(self) -> None:
        sheet = theme.css()
        assert (
            ".ish-result:focus-visible {{\n  outline: 2px solid".replace("{{", "{")
            in sheet
        )

    def test_a_status_pill_sits_on_the_tint_of_its_status(self) -> None:
        sheet = theme.css()
        for level, status in (
            ("ok", "positive"),
            ("warn", "warning"),
            ("fail", "negative"),
        ):
            rule = f"background: var(--ish-{status}-tint); }}"
            assert f".ish-pill.ish-level-{level} {{ {rule}" in sheet

    def test_every_shadow_is_the_lift_of_the_palette(self) -> None:
        sheet = theme.css()
        assert "box-shadow: 0 16px 40px var(--ish-lift);" in sheet
        shaded = [line for line in sheet.splitlines() if "rgba(" in line]
        assert shaded
        assert all("--ish-lift: rgba(" in line for line in shaded)


class TestTheChatSeparators:
    """A separator of Chat had no height, so a mouse could not take it.

    The view is a row whose items start at the top, so each separator
    stretches to the height of the row, and a panel may shrink below its
    least width in a window too narrow for all three.
    """

    @staticmethod
    def _rule(sheet: str, selector: str) -> str:
        start = sheet.index(f"\n{selector} {{")
        return sheet[start : sheet.index("}", start)]

    def test_the_separator_stretches_to_the_height_of_the_row(self) -> None:
        assert "align-self: stretch" in self._rule(theme.css(), ".ish-resizer")

    def test_a_panel_may_shrink_in_a_narrow_window(self) -> None:
        sheet = theme.css()
        assert "min-width: 0" in self._rule(sheet, ".ish-chats")
        assert "min-width: 0" in self._rule(sheet, ".ish-sources")
        assert "min-width: 280px" in self._rule(sheet, ".ish-chat-main")


class TestTheNumbersOfACodeStyle:
    """A marked number of github-dark was black on black in a light window.

    The style brings its ground, and the number took its color from the mode.
    """

    @staticmethod
    def _color(sheet: str, selector: str) -> str:
        found = re.search(
            rf"(?m)^{re.escape(selector)} \{{ color: (#\w{{6}}); \}}$", sheet
        )
        assert found is not None, selector
        return found.group(1)

    @pytest.mark.parametrize("name", theme.CODE_STYLES)
    def test_each_number_reads_in_every_scheme_and_mode(self, name: str) -> None:
        sheet = theme.code_css(name)
        body = f".{theme.style_class(name)}" * 3
        code = f".{theme.CODE_CLASS}"
        ground = code_colors(get_style_by_name(name)).style.background_color
        shown = [
            self._color(sheet, f"{body} {code}{part}")
            for part in ("", " .linenos", " .ish-mark .linenos")
        ] + [
            self._color(
                sheet, f"{body}.{theme.scheme_class(s)} {code} .ish-lit .linenos"
            )
            for s in theme.SCHEMES
        ]
        assert all(contrast(color, ground) >= READABLE for color in shown)

    @pytest.mark.parametrize("name", ["nord", "vim"])
    def test_a_faint_comment_shows_on_the_ground_of_its_style(self, name: str) -> None:
        given = get_style_by_name(name)
        ground = given.background_color
        assert contrast(f"#{given.style_for_token(Comment)['color']}", ground) < VISIBLE
        rule = re.search(r"(?m)\.c \{ color: (#\w{6})", theme.code_css(name))
        assert rule is not None
        assert contrast(rule.group(1).lower(), ground) >= VISIBLE

    @pytest.mark.parametrize("ground", ["white", "ansiblack", ""])
    def test_a_style_with_a_ground_in_words_shows_as_it_is(
        self, ground: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A style of a plugin can name its ground so, and the window must open."""

        class Worded(Style):
            background_color = ground
            styles = {Comment: "#898989"}

        monkeypatch.setattr(theme, "get_style_by_name", lambda _name: Worded)
        sheet = theme.code_css("worded")
        assert ".c { color: #898989 }" in sheet
        assert ".linenos" not in sheet

    @pytest.mark.parametrize("name", sorted(theme.SCHEMES))
    def test_plain_code_of_a_scheme_has_the_text_color_of_the_scheme(
        self, name: str
    ) -> None:
        for mode, palette in zip(("dark", "light"), theme.SCHEMES[name], strict=True):
            syntax = palette.syntax
            style = get_style_by_name(syntax) if isinstance(syntax, str) else syntax
            if style.style_for_token(Token)["color"]:
                continue
            selector = f".{theme.scheme_class(name)}.body--{mode} .{theme.CODE_CLASS}"
            rule = f"{re.escape(selector)} \\{{.*color: {palette.text}"
            assert re.search(rf"(?mi)^{rule}", theme.css())

    def test_a_block_in_an_answer_takes_the_ground_of_the_style(self) -> None:
        body = ".ish-style-github-dark" * 3
        rule = f"{body} .{theme.CODE_CLASS} pre {{ background: transparent; }}"
        assert rule in theme.code_css("github-dark").splitlines()

    @pytest.mark.parametrize("name", sorted(theme.SCHEMES))
    def test_each_token_of_a_scheme_shows_on_the_panel_and_the_page(
        self, name: str
    ) -> None:
        sheet = theme.css()
        for mode, palette in zip(("dark", "light"), theme.SCHEMES[name], strict=True):
            selector = f".{theme.scheme_class(name)}.body--{mode} .{theme.CODE_CLASS} ."
            rules = [r for r in sheet.splitlines() if r.startswith(selector)]
            assert rules
            for rule in rules:
                color = re.search(r"[{ ]color: (#\w{6})", rule)
                if color is None or "background-color" in rule:
                    continue
                inset = theme.inset_in_pane(palette)
                for ground in (palette.panel, palette.background, inset):
                    assert contrast(color.group(1).lower(), ground) >= VISIBLE, rule

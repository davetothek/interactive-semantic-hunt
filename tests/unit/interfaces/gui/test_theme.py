"""Test the color schemes of the GUI, and the look of its components."""

import re
import subprocess
from dataclasses import fields
from pathlib import Path

import pytest
from pygments.style import Style

from ish.interfaces.gui import theme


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

    def test_the_icon_bar_never_shrinks(self) -> None:
        """In chat, wide content squeezed the icon bar of the views."""
        sheet = theme.css()
        assert ".ish-main > .q-tabs { flex: 0 0 auto;" in sheet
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


class TestContrast:
    """Text must read on every surface of every scheme, in both modes."""

    def test_the_ratio_follows_wcag(self) -> None:
        assert theme.contrast("#000000", "#ffffff") == pytest.approx(21.0)
        assert theme.contrast("#ffffff", "#000000") == pytest.approx(21.0)
        assert theme.contrast("#777777", "#777777") == pytest.approx(1.0)

    @pytest.mark.parametrize("palette", PALETTES)
    @pytest.mark.parametrize("role", ["text", "muted"])
    @pytest.mark.parametrize("surface", ["background", "panel"])
    def test_text_and_muted_text_reach_4_5_to_1(
        self, palette: theme.Palette, role: str, surface: str
    ) -> None:
        ratio = theme.contrast(getattr(palette, role), getattr(palette, surface))
        assert ratio >= 4.5, f"{role} on {surface}: {ratio:.2f}"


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
        assert f"{selector} .hll {{ background-color: var(--ish-highlight); }}" in sheet


class TestRoles:
    def test_every_role_is_a_variable_of_every_mode(self) -> None:
        sheet = theme.css()
        roles = [f.name for f in fields(theme.Palette) if f.name != "syntax"]
        for name in theme.SCHEMES:
            for mode in ("dark", "light"):
                block = sheet.split(f".{theme.scheme_class(name)}.body--{mode} {{")[1]
                block = block.split("}", 1)[0]
                for role in roles:
                    assert f"--ish-{role.replace('_', '-')}: #" in block

    def test_a_view_names_no_color(self) -> None:
        """Every color is a role of theme.py, so a scheme changes every view."""
        folder = Path(theme.__file__).parent
        color = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\(")
        for source in folder.glob("*.py"):
            if source.name != "theme.py":
                assert not color.search(source.read_text()), source.name

    def test_each_scheme_has_a_swatch_of_its_colors(self) -> None:
        sheet = theme.css()
        assert theme.swatch_class("ish") == "ish-swatch-ish"
        assert (
            ".ish-swatch-ish { background: linear-gradient(90deg, #f7f6f3 0 30%, "
            "#b4460a 30% 50%, #121212 50% 80%, #f0894a 80% 100%); }"
        ) in sheet
        for name in theme.SCHEMES:
            assert f".{theme.swatch_class(name)} {{" in sheet


class TestComponents:
    def test_labels_keep_their_case_and_nothing_ripples(self) -> None:
        sheet = theme.css()
        assert ".q-btn { text-transform: none;" in sheet
        assert ".q-ripple { display: none !important; }" in sheet
        assert ".q-btn:before { box-shadow: none !important; }" in sheet

    def test_the_keyboard_sees_a_ring_in_the_accent(self) -> None:
        sheet = theme.css()
        assert ".q-btn:focus-visible" in sheet
        assert "outline: 2px solid var(--ish-primary);" in sheet
        assert "box-shadow: 0 0 0 3px var(--ish-primary-tint);" in sheet

    def test_the_fonts_are_fonts_of_the_system(self) -> None:
        """The window works offline, so it loads no font file."""
        assert theme.TEXT_FONT.startswith("system-ui, ")
        assert '"Inter"' in theme.TEXT_FONT
        assert theme.CODE_FONT.startswith("ui-monospace, ")
        assert '"JetBrains Mono"' in theme.CODE_FONT
        sheet = theme.css()
        assert "@font-face" not in sheet
        assert "url(" not in sheet

    def test_a_button_takes_its_color_through_the_variable_of_quasar(self) -> None:
        """Quasar keeps text-primary important in a layer, so a plain rule lost."""
        sheet = theme.css()
        assert "body .q-btn--flat.text-primary {\n  --q-primary: var(--ish-text);" in (
            sheet
        )
        assert "body .q-btn.ish-local { --q-primary: var(--ish-primary); }" in sheet
        assert "body .q-btn.ish-server { --q-primary: var(--ish-secondary); }" in sheet
        assert "@layer theme {" in sheet

    def test_a_tab_panel_shows_the_page_and_not_white(self) -> None:
        """Quasar painted every view white over the page of a light scheme."""
        assert "body .q-tab-panels { background: transparent; }" in theme.css()

    def test_a_marked_row_takes_the_tint_of_its_side(self) -> None:
        sheet = theme.css()
        assert ".ish-selected {\n  background: var(--ish-primary-tint);" in sheet
        assert (
            ".ish-remote .ish-selected {\n  background: var(--ish-secondary-tint);"
        ) in sheet

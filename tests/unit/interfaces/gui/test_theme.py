"""Test the Gruvbox theme of the GUI."""

import subprocess
from pathlib import Path

import pytest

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
        assert ".ish-scheme-gruvbox.body--light { --ish-background: #f9f5d7;" in sheet

    def test_quasar_draws_its_components_in_the_colors_of_the_mode(self) -> None:
        sheet = theme.css()
        assert f"--q-primary: {theme.DARK.primary};" in sheet
        assert f"--q-primary: {theme.LIGHT.primary};" in sheet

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
            assert dark.syntax in theme.CODE_STYLES
            assert light.syntax in theme.CODE_STYLES

    def test_the_settings_offer_every_scheme(self) -> None:
        from ish.settings import choices_of

        assert choices_of("gui_scheme") == tuple(theme.SCHEMES)

    def test_an_unknown_scheme_shows_gruvbox(self) -> None:
        assert theme.scheme_class("sepia") == "ish-scheme-gruvbox"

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

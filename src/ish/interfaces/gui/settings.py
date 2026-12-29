"""The Settings view of the window: a form built from ``Settings``.

A change goes through ``gui/config.py``, which writes one key to the
config file of the user and keeps the rest of the file. The window
applies the options of ``LIVE`` at once.
"""

import json
from dataclasses import Field
from typing import Any

from nicegui import ui

from ish.interfaces.gui import config, theme
from ish.interfaces.gui.home import GONE, Home
from ish.interfaces.gui.keys import tip
from ish.settings import KEYMAPS, KEYS, SECTIONS, WINDOW, ConfigError

# Options the window applies at once. Every other option applies when
# the window opens the tree again.
LIVE = (
    "gui_theme",
    "gui_scheme",
    "gui_code_style",
    "gui_chat_list",
    "gui_chat_sources",
    "keymap",
    "gui_keymap",
    "editor",
)

# The title of a section of the view, where its name in the help of the
# command line does not read well alone.
TITLES = {KEYS: "Keys", WINDOW: "Window"}

# The choices of an option whose values the settings cannot list.
# A mapping names each value in the list, such as the empty keymap.
_OVERRIDE = {"": "as keymap says", **{name: name for name in KEYMAPS}}
CHOICES = {
    "gui_code_style": ["", *theme.CODE_STYLES],
    "tui_keymap": _OVERRIDE,
    "gui_keymap": _OVERRIDE,
}

# A scheme shows a swatch of its colors before its name, in the list and
# in the field. The theme names the classes of each swatch and colors it.
_SWATCH = f"<span :class='{json.dumps(theme.swatches())}[props.opt.label]'></span>"
SCHEME_OPTION = (
    '<q-item v-bind="props.itemProps">'
    f'<q-item-section side style="min-width: 0">{_SWATCH}</q-item-section>'
    "<q-item-section>{{ props.opt.label }}</q-item-section>"
    "</q-item>"
)
SCHEME_SELECTED = (
    f'<span class="row items-center no-wrap q-gutter-x-sm">{_SWATCH}'
    "<span>{{ props.opt.label }}</span></span>"
)


class SettingsView:
    """Show each option the person can edit, and write each change."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self.forget_fields()
        self._texts: dict[str, str] = {}
        self._quiet = False

    def forget(self, *, tree: bool) -> None:
        """Keep the view as it is. It shows the config of the user."""

    def forget_fields(self) -> None:
        """Forget the fields of a page before, so a new page shows a value in none."""
        self._widgets: dict[str, Any] = {}

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        with ui.column().classes("w-full max-w-4xl mx-auto gap-3"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Settings").classes("text-xl grow")
                self.settings_filter = (
                    ui.input(
                        placeholder="Find a setting...", on_change=self._filter_settings
                    )
                    .props("outlined dense clearable")
                    .classes("w-64")
                    .mark("find-setting")
                )
            ui.label(f"Each change is written to {self.home.config_path}").classes(
                "ish-muted text-sm"
            )
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label(
                    "Choose the model of search, the model of answers, and a "
                    "server again, and install what works beside ish."
                ).classes("grow ish-muted text-sm")
                ui.button(
                    "Run the setup again", icon="tune", on_click=self.home.open_setup
                ).props("no-caps outline").mark("run-setup")
            self._texts = {}
            # Set while the window shows a value itself, such as a default
            # after a reset, so the change it makes is not written back.
            self._quiet = False
            self._setting_rows: dict[str, Any] = {}
            self._sections: dict[str, Any] = {}
            editable = config.editable()
            # The options of the window come first: they change what the
            # person sees at once.
            for section in (WINDOW, *(s for s in SECTIONS if s != WINDOW)):
                members = [f for f in editable if f.metadata["section"] == section]
                box = (
                    ui.expansion(
                        TITLES.get(section, section.capitalize()),
                        value=section == WINDOW,
                    )
                    .classes("w-full ish-panel rounded")
                    .props("header-class=text-weight-medium")
                )
                with box:
                    if section == WINDOW:
                        with ui.row().classes("w-full items-center no-wrap py-2"):
                            ui.label(
                                "Put a launcher of this tree in the application "
                                "menu of the system."
                            ).classes("grow ish-muted text-sm")
                            ui.button(
                                "Add to the menu",
                                icon="add_to_home_screen",
                                on_click=self.home.add_launcher,
                            ).props("no-caps outline").mark("add-launcher")
                    for f in members:
                        self._setting_row(f)
                self._sections[section] = (box, [f.name for f in members])

    def _setting_row(self, f: Field) -> None:
        session = self.home.session
        current = getattr(session.settings, f.name)
        if f.name == "gui_view":
            # A view that no place has shows as the view it opens.
            current = GONE.get(current, current)
        choices = CHOICES.get(f.name) or f.metadata["cli"].get("choices")
        with ui.row().classes(
            "w-full items-start no-wrap gap-4 py-2 ish-setting"
        ) as row:
            with ui.column().classes("grow gap-0 min-w-0"):
                ui.label(f.name).classes("font-mono")
                ui.label(f.metadata["help"]).classes("ish-muted text-sm")
                # The files of the owner decide what an index holds.
                decides = f.metadata["scope"] == "index"
                start = session.owner if decides else session.path
                over = config.overridden_by(start, f.name)
                if over is not None:
                    ui.label(f"{over} sets this, over your config file.").classes(
                        "ish-hit text-sm"
                    )
            with ui.row().classes("items-center no-wrap shrink-0"):
                if isinstance(f.default, bool):
                    self._widgets[f.name] = ui.switch(
                        value=current, on_change=lambda e, f=f: self.save(f, e.value)
                    ).mark(f"setting-{f.name}")
                elif choices:
                    self._widgets[f.name] = (
                        ui.select(
                            choices if isinstance(choices, dict) else list(choices),
                            value=current if current in choices else None,
                            on_change=lambda e, f=f: self.save(f, e.value),
                        )
                        .props("dense outlined")
                        .classes("w-56")
                        .mark(f"setting-{f.name}")
                    )
                    if f.name == "gui_scheme":
                        self._widgets[f.name].add_slot("option", SCHEME_OPTION)
                        self._widgets[f.name].add_slot("selected-item", SCHEME_SELECTED)
                else:
                    self._texts[f.name] = config.shown(f, current)
                    lines = config.has_lines(f)
                    made = ui.textarea if lines else ui.input
                    field = (
                        made(value=self._texts[f.name])
                        .props("dense outlined" + (" autogrow" if lines else ""))
                        .classes("w-56")
                        .mark(f"setting-{f.name}")
                    )
                    # Enter starts the next entry in a field of several lines.
                    if not lines:
                        field.on(
                            "keydown.enter",
                            lambda _e, f=f, w=field: self.save_text(f, w.value),
                        )
                    field.on(
                        "blur", lambda _e, f=f, w=field: self.save_text(f, w.value)
                    )
                    self._widgets[f.name] = field
                reset = ui.button(
                    icon="restart_alt", on_click=lambda f=f: self.reset(f)
                )
                reset.props("flat dense round").mark(f"reset-{f.name}")
                tip(reset, "Use the default", name=f"Use the default of {f.name}")
        self._setting_rows[f.name] = row

    def show_value(self, name: str, value: Any) -> None:
        """Show *value* in the field of option *name*, and write nothing.

        The window shows a scheme before the view holds a field.
        """
        if name not in self._widgets:
            return
        quiet, self._quiet = self._quiet, True
        try:
            self._widgets[name].set_value(value)
        finally:
            self._quiet = quiet

    def show_option(self, name: str, value: Any) -> None:
        """Show *value* of option *name* as the config file holds it, and write nothing.

        A text field keeps that text as the one written last, so leaving
        the field writes nothing back.
        """
        if name in self._texts:
            field = next(f for f in config.editable() if f.name == name)
            value = config.shown(field, value)
            self._texts[name] = value
        self.show_value(name, value)

    def save_text(self, f: Field, text: str) -> None:
        """Write the text of a field, when it differs from what the field held.

        A field loses focus each time the person moves on, and a write
        then would put every default the person passed into the file.
        """
        if text != self._texts.get(f.name):
            self._texts[f.name] = text
            self.save(f, text)

    def save(self, f: Field, value: Any) -> None:
        """Write option *f* with *value*, and apply it when the window can."""
        home = self.home
        if self._quiet:
            return
        if isinstance(f.default, tuple) and isinstance(value, str):
            value = config.items(f, value)
        if f.name == "gui_theme":
            home.save_mode(str(value))
            return
        try:
            held = config.write(home.config_path, f.name, value)
        except ConfigError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return
        if f.name == "gui_scheme":
            home.show_scheme(held)
        elif f.name == "gui_code_style":
            home.show_code_style(held)
        elif f.name in ("gui_chat_list", "gui_chat_sources"):
            home.show_chat_panel(f.name, bool(held))
        elif f.name in ("keymap", "gui_keymap"):
            home.show_keymap(f.name, held)
        elif f.name in LIVE:
            setattr(home, f.name, held)
        if f.name in LIVE:
            ui.notify(f"Saved {f.name}.")
        else:
            ui.notify(f"Saved {f.name}. It applies when the tree opens again.")

    def reset(self, f: Field) -> None:
        """Remove option *f* from the config file, so its default applies."""
        home = self.home
        try:
            config.remove(home.config_path, f.name)
        except ConfigError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return
        if f.name in self._texts:
            self._texts[f.name] = config.shown(f, f.default)
            self.show_value(f.name, self._texts[f.name])
        else:
            self.show_value(f.name, f.default)
        if f.name == "gui_theme":
            home.show_mode(str(f.default))
        elif f.name == "gui_scheme":
            home.show_scheme(str(f.default))
        elif f.name == "gui_code_style":
            home.show_code_style(str(f.default))
        elif f.name in ("keymap", "gui_keymap"):
            home.show_keymap(f.name, str(f.default))
        elif f.name in LIVE:
            setattr(home, f.name, f.default)
        ui.notify(f"{f.name} uses its default.")

    def _filter_settings(self, event: Any) -> None:
        """Show only the settings whose name holds the text of the filter."""
        text = (event.value or "").strip().lower()
        for name, row in self._setting_rows.items():
            row.set_visibility(not text or text in name)
        for box, names in self._sections.values():
            box.set_value(bool(text) and any(text in n for n in names))

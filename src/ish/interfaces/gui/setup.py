"""The Setup flow of the window: the steps of ish setup, and the targets of ish install.

The flow shows on its own at the first start, and Settings opens it
again. The steps come from ``interfaces/setup.py`` and the targets from
``interfaces/install.py``. The flow adds no step and no target.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from nicegui import ui

from ish.interfaces import doctor
from ish.interfaces import install as installs
from ish.interfaces import setup as setups
from ish.interfaces.gui.home import Home, reveal, tilde

# The icon of a target of the view, by whether it is installed and
# whether it is current and in use.
SETUP_ICONS = {
    (True, True): "check_circle",
    (True, False): "update",
    (False, True): "radio_button_unchecked",
    (False, False): "radio_button_unchecked",
}

# What the view calls a target whose name says it only on a command line.
TITLES = {"service": "Start at login"}


class SetupView:
    """Take the steps of ish setup, and install what works beside ish."""

    def __init__(
        self,
        home: Home,
        *,
        install_targets: Callable[[Path], Mapping[str, Any]],
        setup_steps: Sequence[Any],
        load: Callable[[], Any],
    ) -> None:
        self.home = home
        # The targets of ish install, for the tree the window shows.
        self._targets = install_targets
        # What the last install or removal of each target said.
        self._setup_said: dict[str, list[str]] = {}
        # The steps of ish setup, which write to the config of the user,
        # and the settings they read, read again after each step.
        self._steps = list(setup_steps)
        self._load = load
        # The step that the next show brings into view, or "".
        self.wanted = ""
        # The row of each step that the flow shows, by its name.
        self._step_rows: dict[str, Any] = {}

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        with ui.column().classes("w-full max-w-4xl mx-auto gap-2 p-4"):
            with ui.row().classes("w-full items-start no-wrap"):
                with ui.column().classes("grow gap-0"):
                    ui.label("Set up ish").classes("text-3xl font-semibold")
                    ui.label(
                        "Search, answers, and a server, as ish setup asks them, "
                        "then what works beside ish, as ish install sets it up. "
                        "Each step can wait: Settings opens this again."
                    ).classes("ish-muted")
                ui.button("Done", on_click=self.home.close_setup).props(
                    "no-caps unelevated"
                ).mark("setup-done")
            self.setup_list = ui.column().classes("w-full gap-1").mark("setup")

    def forget(self, *, tree: bool) -> None:
        """Keep the view as it is. Its next show reads the targets of the tree."""

    def _read_setup(self) -> list[tuple[Any, Any]]:
        """Return each target of ish install with its state."""
        found = self._targets(self.home.session.path)
        return [(target, target.state()) for target in found.values()]

    def _read_steps(self) -> list[tuple[Any, Any, list[Any], Any]]:
        """Return each step of ish setup, how it stands, and what it offers."""
        settings = self._load()
        read = []
        for step in self._steps:
            try:
                stood = step.stand(settings)
            except Exception as exc:
                stood = setups.Standing(False, f"The check failed: {exc}")
            read.append((step, stood, step.offer(settings), settings))
        return read

    async def show_setup(self) -> None:
        """List the steps of ish setup, then each target of ish install."""
        loop = asyncio.get_running_loop()
        steps = await self.home.lister.submit(loop, self._read_steps)
        read = await self.home.lister.submit(loop, self._read_setup)
        self.setup_list.clear()
        self._step_rows = {}
        with self.setup_list:
            for step, stood, choices, settings in steps:
                self._step_row(step, stood, choices, settings)
            ui.separator()
            for target, state in read:
                self._setup_row(target, state)
        if row := self._step_rows.get(self.wanted):
            reveal(row)
        self.wanted = ""

    def _step_row(
        self, step: Any, stood: Any, choices: list[Any], settings: Any
    ) -> None:
        name = step.name
        with ui.row().classes("w-full items-start no-wrap gap-3 ish-setting") as row:
            self._step_rows[name] = row
            ui.icon(SETUP_ICONS[True, stood.done]).classes(
                f"ish-level-{doctor.OK if stood.done else doctor.WARN} text-xl"
            )
            with ui.column().classes("grow gap-1 min-w-0"):
                ui.label(step.title).classes("font-medium")
                ui.label(stood.detail).classes("text-sm").mark(f"step-state-{name}")
                said = self._setup_said.get(f"step:{name}")
                if said:
                    ui.label("\n".join(said)).classes("text-sm ish-said").mark(
                        f"step-said-{name}"
                    )
                if stood.done:
                    return
                ui.label(step.prompt).classes("ish-muted text-sm")
                options = {c.value: c.label for c in choices}
                first = next((c.value for c in choices if c.recommended), None)
                picked = (
                    ui.radio(options, value=first)
                    .props("dense")
                    .mark(f"step-choice-{name}")
                )
                notes = {c.value: c.note for c in choices}
                note = ui.label(notes.get(first or "", "")).classes("ish-muted text-sm")
                picked.on_value_change(lambda e: note.set_text(notes.get(e.value, "")))
                typed = (
                    ui.input(placeholder=step.typed_label)
                    .props("outlined dense")
                    .classes("w-96")
                    .mark(f"step-typed-{name}")
                )
                typed.bind_visibility_from(
                    picked, "value", backward=lambda v: v == setups.TYPED
                )

                async def take() -> None:
                    chosen = next((c for c in choices if c.value == picked.value), None)
                    if chosen is not None:
                        await self.take_step(step, chosen, typed.value or "", settings)

                ui.button("Apply", on_click=take).props("no-caps").mark(
                    f"step-apply-{name}"
                )

    async def take_step(
        self, step: Any, chosen: Any, typed: str, settings: Any
    ) -> None:
        """Apply *chosen* for *step*, and show the steps again.

        A model that the step sets answers the next question of this window.
        """
        loop = asyncio.get_running_loop()
        try:
            said = await self.home.lister.submit(
                loop, step.apply, settings, chosen, typed
            )
        except Exception as exc:
            # The list outlives the button, which a redraw may remove.
            with self.setup_list:
                ui.notify(f"Not done: {exc}", type="negative", multi_line=True)
            return
        self._setup_said[f"step:{step.name}"] = said
        if step.name == setups.ANSWERS:
            self.home.use_model(await self.home.lister.submit(loop, self._load))
        await self.show_setup()

    def _setup_row(self, target: Any, state: Any) -> None:
        name = target.name
        with ui.row().classes("w-full items-start no-wrap gap-3 ish-setting"):
            ui.icon(SETUP_ICONS[state.installed, state.settled]).classes(
                f"ish-level-{doctor.OK if state.settled else doctor.INFO} text-xl"
            )
            with ui.column().classes("grow gap-0 min-w-0"):
                ui.label(TITLES.get(name, name)).classes("font-medium")
                ui.label(target.summary).classes("ish-muted text-sm")
                ui.label(tilde(state.said())).classes("text-sm").mark(
                    f"setup-state-{name}"
                )
                said = self._setup_said.get(name)
                if said:
                    # The lines hold a path or a command to copy as it is.
                    ui.label(tilde("\n".join(said))).classes("text-sm ish-said").mark(
                        f"setup-said-{name}"
                    )
            if not state.settled:
                # An install of what the system does not use says the fix.
                label = "Install"
                if state.installed:
                    label = "Install again" if state.current else "Update"
                ui.button(label, on_click=lambda t=target: self.setup_action(t)).props(
                    "no-caps"
                ).mark(f"setup-install-{name}")
            if state.installed:
                ui.button(
                    "Remove",
                    on_click=lambda t=target: self.setup_action(t, remove=True),
                ).props("no-caps outline").mark(f"setup-remove-{name}")

    async def setup_action(self, target: Any, *, remove: bool = False) -> None:
        """Install *target*, or remove it, and show what the step said."""
        loop = asyncio.get_running_loop()
        step = target.uninstall if remove else target.install
        try:
            self._setup_said[target.name] = await self.home.lister.submit(loop, step)
        except installs.InstallError as exc:
            self._setup_said.pop(target.name, None)
            ui.notify(str(exc), type="negative", multi_line=True)
        await self.show_setup()

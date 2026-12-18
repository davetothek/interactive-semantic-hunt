"""The Service view of the window: ish serve as a service of the user.

The view installs, starts, and stops the service, and changes the trees
of ``serve_trees``, through ``interfaces/service.py``.
"""

import asyncio
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from nicegui import ui

from ish.interfaces import doctor, heartbeat
from ish.interfaces import service as services
from ish.interfaces.gui.home import Home, short_path
from ish.settings import ConfigError

# The buttons of the view, in the order they show.
SERVICE_ACTIONS = ("install", "uninstall", "start", "stop", "restart")

# How often the view reads the service again while it shows.
SERVICE_SECONDS = 3.0


class ServiceView:
    """Manage the service, and the trees it keeps current."""

    def __init__(
        self,
        home: Home,
        *,
        service_manager: Any,
        choose_folder: Callable[[Path], Any],
    ) -> None:
        self.home = home
        self._services = service_manager
        self._choose_folder = choose_folder

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        self._service_buttons: dict[str, Any] = {}
        with ui.column().classes("w-full max-w-4xl mx-auto gap-3"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Service").classes("text-xl grow")
                self.service_state = ui.label("").mark("service-state")
            ui.label(
                "ish serve keeps the trees below current, and starts at login "
                "as a service of the user."
            ).classes("ish-muted text-sm")
            with ui.row().classes("gap-2"):
                for action in SERVICE_ACTIONS:
                    self._service_buttons[action] = (
                        ui.button(
                            action.capitalize(),
                            on_click=lambda a=action: self.service_action(a),
                        )
                        .props("no-caps outline")
                        .mark(f"service-{action}")
                    )
            ui.label("Trees it keeps current").classes("text-lg")
            self.served_list = ui.column().classes("w-full gap-0").mark("served")
            with ui.row().classes("w-full items-center no-wrap"):
                self.serve_path = (
                    ui.input(placeholder="A folder to keep current")
                    .props("outlined dense")
                    .classes("grow")
                    .mark("serve-path")
                )
                self.serve_path.on("keydown.enter", self._serve_typed)
                ui.button("Add", on_click=self._serve_typed).props("no-caps").mark(
                    "serve-add"
                )
                ui.button(
                    "Add this tree",
                    on_click=lambda: self.change_served(
                        add=[str(self.home.session.path)]
                    ),
                ).props("no-caps outline").mark("serve-this")
                if self.home.native:
                    ui.button(
                        "Browse...", icon="folder_open", on_click=self._serve_browse
                    ).props("no-caps outline").mark("serve-browse")
        # Keep the view current while it shows: a refresh moves on its own.
        ui.timer(SERVICE_SECONDS, self._service_tick)

    def forget(self, *, tree: bool) -> None:
        """Keep the view as it is. It shows the service, not the tree."""

    async def _service_tick(self) -> None:
        """Show the service again while its view shows."""
        if self.home.tabs.value == "service":
            await self.show_service()

    def _read_service(self) -> tuple[Any, list[Path], list[Any]]:
        """Return the state of the service, its trees, and what keeps each."""
        trees = services.served()
        return self._services.state(), trees, services.kept(trees)

    async def show_service(self) -> None:
        """Show the state of the service, and each tree with what keeps it."""
        loop = asyncio.get_running_loop()
        try:
            state, trees, kept = await self.home.lister.submit(loop, self._read_service)
        except Exception as exc:
            self.service_state.set_text(f"Cannot read the service: {exc}")
            return
        if state.running:
            said, level = "Installed, running", doctor.OK
        elif state.installed:
            said, level = "Installed, stopped", doctor.WARN
        else:
            said, level = "Not installed", doctor.INFO
        if state.installed and not state.enabled:
            said, level = f"{said}, does not start at login", doctor.WARN
        self.service_state.set_text(said)
        self.service_state.classes(replace=f"ish-pill ish-level-{level} font-medium")
        allowed = {
            # A service with no tree would have nothing to keep. Install
            # enables a service that someone disabled, too.
            "install": not state.enabled and bool(trees),
            "uninstall": state.installed,
            "start": state.installed and not state.running,
            "stop": state.running,
            "restart": state.running,
        }
        for action, button in self._service_buttons.items():
            button.set_enabled(allowed[action])
        now = time.time()
        self.served_list.clear()
        with self.served_list:
            if not trees:
                ui.label("No tree yet. Add one below.").classes("ish-muted")
            for item in kept:
                named = item.tree in trees
                with ui.row().classes(
                    "w-full items-center no-wrap gap-2 py-1 ish-setting"
                ):
                    with ui.column().classes("grow gap-0 min-w-0"):
                        ui.label(short_path(item.tree)).classes("font-mono ish-line")
                        doing = services.describe(item, now).split("  ", 1)[1]
                        if not named:
                            doing += ", started outside the service"
                        ui.label(doing).classes("ish-muted text-sm").mark(
                            "served-state"
                        )
                    ui.button(
                        icon="refresh",
                        on_click=lambda t=item.tree: self.refresh_served(t),
                    ).props("flat dense round").tooltip("Refresh now").mark(
                        "served-refresh"
                    )
                    if named:
                        ui.button(
                            icon="delete",
                            on_click=lambda t=item.tree: self.change_served(
                                remove=[str(t)]
                            ),
                        ).props("flat dense round").tooltip(
                            "Stop keeping it current"
                        ).mark("served-remove")

    async def service_action(self, action: str) -> None:
        """Install, uninstall, start, stop, or restart the service."""
        loop = asyncio.get_running_loop()
        method = getattr(self._services, action)
        arguments = [os.environ.get("PATH", "")] if action == "install" else []
        try:
            await self.home.lister.submit(loop, method, *arguments)
        except services.ServiceError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
        await self.show_service()

    async def change_served(
        self, add: Sequence[str] = (), remove: Sequence[str] = ()
    ) -> None:
        """Add or remove trees of serve_trees, and start a running service again."""
        loop = asyncio.get_running_loop()

        def change() -> None:
            services.change_trees(add, remove)
            if self._services.state().installed:
                self._services.restart()

        try:
            await self.home.lister.submit(loop, change)
        except (ConfigError, services.ServiceError) as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
        self.serve_path.set_value("")
        await self.show_service()

    async def _serve_typed(self) -> None:
        """Keep the folder the person typed current."""
        typed = (self.serve_path.value or "").strip()
        if typed:
            await self.change_served(add=[typed])

    async def _serve_browse(self) -> None:
        """Keep a folder current that the person chose in the folder picker."""
        chosen = await self._choose_folder(self.home.session.path)
        if chosen is not None:
            await self.change_served(add=[str(chosen)])

    async def refresh_served(self, tree: Path) -> None:
        """Ask the server of *tree* to refresh it now."""
        heartbeat.nudge(tree)
        ui.notify(f"Asked {short_path(tree)} to refresh.")
        await self.show_service()

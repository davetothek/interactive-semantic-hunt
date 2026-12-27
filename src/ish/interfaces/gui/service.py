"""The Service card of the Trees view: ish daemon as a service of the user.

The card shows whether the service runs and offers the next step. Its
dialog installs, starts, and stops the service through the
``ServiceManager`` of ``bootstrap``. It changes the paths of
``watch_trees`` through the ``WatchList`` of ``bootstrap``.
"""

import asyncio
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from nicegui import ui

from ish import bootstrap
from ish.application.ports.service_manager import ServiceError
from ish.interfaces import doctor, heartbeat
from ish.interfaces import service as services
from ish.interfaces.format import cut_left
from ish.interfaces.gui.home import Home
from ish.interfaces.places import short_path
from ish.settings import ConfigError

# The buttons of the dialog, in the order they show.
SERVICE_ACTIONS = ("install", "uninstall", "start", "stop", "restart")

# The cells of a path in the dialog: the end of the path, with its tree name.
PATH_CELLS = 56


class ServiceCard:
    """Show the service in a card, and manage it and its trees in a dialog."""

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
        # The paths of watch_trees, and each tree with the live server
        # that keeps it, as the last read found them.
        self.served: list[Path] = []
        self.kept: list[services.Kept] = []
        # Whether the service is installed and does not run.
        self.stopped = False

    def build(self) -> None:
        """Add the card to the page, and the dialog it opens."""
        with ui.column().classes("ish-card grow basis-0 gap-2").mark("service-card"):
            ui.label("Service").classes("ish-caps")
            with ui.row().classes("items-center no-wrap gap-2"):
                self.dot = ui.icon("circle").classes("ish-dot ish-level-info")
                self.title = (
                    ui.label("Reading the service...")
                    .classes("text-lg font-medium")
                    .mark("service-title")
                )
            self.detail = ui.label("").classes("ish-muted").mark("service-detail")
            with ui.row().classes("gap-2"):
                # The next step the service needs: install, start, or restart.
                self.next_button = (
                    ui.button("Restart", on_click=self._next_step)
                    .props("no-caps outline")
                    .mark("service-next")
                )
                ui.button("Manage", on_click=self.manage).props("no-caps outline").mark(
                    "service-manage"
                )
        self._next_action = "restart"
        self._build_dialog()

    def _build_dialog(self) -> None:
        self._service_buttons: dict[str, Any] = {}
        with ui.dialog() as self.dialog, ui.card().classes("w-[44rem] max-w-full"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Service").classes("text-xl grow")
                self.service_state = ui.label("").mark("service-state")
            ui.label(
                "ish daemon keeps the trees below current, and starts at login "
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
            with ui.row().classes("w-full justify-end"):
                ui.button("Close", on_click=self.dialog.close).props("flat no-caps")

    async def manage(self) -> None:
        """Open the dialog of the service, with what the service does now."""
        self.dialog.open()
        await self.show_service()

    async def _next_step(self) -> None:
        await self.service_action(self._next_action)

    def _read_service(self) -> tuple[Any, list[Path], list[Any]]:
        """Return the state of the service, its trees, and what keeps each."""
        trees = services.watched()
        return self._services.state(), trees, services.kept(trees)

    async def show_service(self) -> None:
        """Show the state of the service, and each tree with what keeps it."""
        loop = asyncio.get_running_loop()
        try:
            state, trees, kept = await self.home.lister.submit(loop, self._read_service)
        except Exception as exc:
            said = f"Cannot read the service: {exc}"
            self.service_state.set_text(said)
            self.title.set_text("The service cannot be read")
            self.detail.set_text(said)
            self._show_level(doctor.FAIL)
            return
        self.served, self.kept = trees, kept
        self.stopped = state.installed and not state.running
        self._show_card(state, trees)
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
            "start": self.stopped,
            "stop": state.running,
            "restart": state.running,
        }
        for action, button in self._service_buttons.items():
            button.set_enabled(allowed[action])
        self._show_served(trees, kept)

    def _show_card(self, state: Any, trees: list[Path]) -> None:
        """Say in the card whether ish daemon runs, and offer the next step."""
        count = len(trees)
        keeps = f"Keeps {count} tree{'' if count == 1 else 's'} current"
        if state.running:
            title, level, action = "ish daemon is running", doctor.OK, "restart"
        elif state.installed:
            title, level, action = "ish daemon is stopped", doctor.WARN, "start"
        else:
            title, level, action = "ish daemon is not installed", doctor.INFO, "install"
        if state.installed and not state.enabled:
            # Install enables a service that someone disabled.
            level, action = doctor.WARN, "install"
            at_login = "does not start at login"
        elif state.installed:
            at_login = "runs at login"
        else:
            at_login = "install it to start at login"
        self.title.set_text(title)
        self.detail.set_text(f"{keeps} · {at_login}")
        self._show_level(level)
        self._next_action = action
        self.next_button.set_text(action.capitalize())
        self.next_button.set_enabled(action != "install" or bool(trees))

    def _show_level(self, level: str) -> None:
        self.dot.classes(replace=f"ish-dot ish-level-{level}")

    def _show_served(self, trees: list[Path], kept: list[Any]) -> None:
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
                        ui.label(cut_left(short_path(item.tree), PATH_CELLS)).classes(
                            "font-mono ish-line"
                        ).tooltip(str(item.tree))
                        doing = services.describe(item, now)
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
        except ServiceError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
        await self.show_service()

    async def change_served(
        self, add: Sequence[str] = (), remove: Sequence[str] = ()
    ) -> bool:
        """Add or remove paths of watch_trees, and say when the daemon takes them.

        Start a stopped service for a new path, when no other daemon runs.
        Return False when the change failed, after a notice that says why.
        Settings then shows the list the file holds, so a later edit there
        writes no list from before.
        """
        loop = asyncio.get_running_loop()

        def change() -> tuple[list[Path], bool]:
            watch_list = bootstrap.build_watch_list()
            for tree in add:
                watch_list.add(Path(tree))
            for tree in remove:
                watch_list.remove(Path(tree))
            return watch_list.trees(), services.daemon_runs()

        # A tick can delete the row of the click meanwhile, and a notice needs an
        # element that stays.
        with self.home.anchor:
            try:
                trees, runs = await self.home.lister.submit(loop, change)
            except (ConfigError, OSError, RuntimeError) as exc:
                # A "~" of a user that this machine does not know is a RuntimeError.
                ui.notify(str(exc), type="negative", multi_line=True)
                changed = runs = False
            else:
                self.home.show_option("watch_trees", tuple(str(t) for t in trees))
                if runs:
                    ui.notify(services.TAKES_IT)
                changed = True
            self.serve_path.set_value("")
            await self.show_service()
            if changed and add and not runs and self.stopped:
                # A daemon with an empty list ends after a time with no use.
                await self.service_action("start")
        return changed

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

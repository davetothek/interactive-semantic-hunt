"""The Health view of the window: the checks of ish doctor.

The view renders the report of ``interfaces/doctor.py``, and runs the
command that fixes a finding on a thread of its own.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui

from ish.interfaces import doctor
from ish.interfaces.gui.home import Home
from ish.interfaces.worker import DaemonWorker

log = logging.getLogger("ish.gui")

# The icon of each level of a check.
HEALTH_ICONS = {
    doctor.OK: "check_circle",
    doctor.WARN: "warning",
    doctor.FAIL: "error",
    doctor.INFO: "info",
}


class HealthView:
    """Show the checks of ish doctor, and run the fix of a finding."""

    def __init__(
        self,
        home: Home,
        *,
        checks: Callable[[Path, Any], list[Any]],
        repair: Callable[[Sequence[str]], bool],
    ) -> None:
        self.home = home
        self._checked = False
        self._doctor = checks
        # The command that fixes a finding, on a thread of its own,
        # because an index or an update takes minutes.
        self._repair = repair
        self._repairer = DaemonWorker("ish-gui-repair")

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        with ui.column().classes("w-full max-w-4xl mx-auto gap-2"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Health").classes("text-xl grow")
                ui.button(
                    "Check again", icon="refresh", on_click=self.check_health
                ).props("no-caps").mark("check-health")
            self.health = ui.column().classes("w-full gap-1").mark("health")
        self._checked = False

    def forget(self, *, tree: bool) -> None:
        """Keep the view as it is. Its next check reads the tree open then."""

    def opened(self) -> None:
        """Run the checks the first time the view shows."""
        if not self._checked:
            background_tasks.create(self.check_health())

    async def check_health(self) -> None:
        """Run the checks of ``ish doctor`` behind the window, and show them."""
        self._checked = True
        self.health.clear()
        with self.health:
            ui.label("Checking...").classes("ish-muted")
        loop = asyncio.get_running_loop()
        session = self.home.session
        report = await self.home.lister.submit(
            loop, self._doctor, session.path, session
        )
        self.health.clear()
        with self.health:
            for check in report:
                with ui.row().classes("w-full items-start no-wrap gap-3 ish-setting"):
                    ui.icon(HEALTH_ICONS[check.level]).classes(
                        f"ish-level-{check.level} text-xl"
                    )
                    with ui.column().classes("grow gap-0 min-w-0"):
                        ui.label(check.area).classes("font-medium")
                        ui.label(check.detail).classes("text-sm").mark(
                            f"health-{check.level}"
                        )
                        if check.fix and check.level != doctor.OK:
                            ui.label(check.fix).classes("ish-muted text-sm")
                    if check.repair and check.level != doctor.OK:
                        ui.button(
                            "ish " + " ".join(check.repair),
                            icon="build",
                            on_click=lambda c=check: self.run_repair(c),
                        ).props("no-caps outline dense").classes("shrink-0").mark(
                            "health-repair"
                        )

    async def run_repair(self, check: doctor.Check) -> None:
        """Run the command that fixes *check*, then check again.

        An update replaces the code this window runs, so after one the
        window asks to be opened again.
        """
        line = "ish " + " ".join(check.repair)
        ui.notify(f"Running: {line}")
        loop = asyncio.get_running_loop()
        try:
            done = await self._repairer.submit(loop, self._repair, check.repair)
        except Exception as exc:
            done = False
            log.warning("%s failed: %s", line, exc)
        if not done:
            ui.notify(
                f"{line} failed. Run it in a terminal to see why.",
                type="negative",
                multi_line=True,
            )
        elif check.repair == doctor.UPDATE:
            self.home.update_button.set_visibility(False)
            ui.notify(
                "Updated ish. Close the window and open it again.",
                type="positive",
                multi_line=True,
            )
        else:
            ui.notify(f"Done: {line}", type="positive")
        await self.check_health()

"""The Embedder and Health cards of the Trees view: the checks of ish doctor.

Both cards render one report of ``interfaces/doctor.py``. The Embedder
card shows the check of the embedding backend. The Health card counts
what to fix, offers the fix of the worst finding, and lists every check
in a dialog. The command that fixes a finding runs on a thread of its
own.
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

# The levels of a finding that the person must fix.
PROBLEMS = (doctor.FAIL, doctor.WARN)


def problems(report: Sequence[doctor.Check]) -> list[doctor.Check]:
    """Return the findings to fix, the worst first, each in the order of the report."""
    return sorted(
        (c for c in report if c.level in PROBLEMS),
        key=lambda c: PROBLEMS.index(c.level),
    )


def counted(found: Sequence[doctor.Check]) -> str:
    """Return how many things to fix, as the Health card says it."""
    if not found:
        return "Nothing to fix"
    return f"{len(found)} thing{'' if len(found) == 1 else 's'} to fix"


class HealthCard:
    """Show the embedder and the health of ish, and run the fix of a finding."""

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
        # The checks ask a backend and a server, which can take seconds,
        # so they wait behind no listing of the window.
        self._checker = DaemonWorker("ish-gui-checks")
        # The command that fixes a finding, on a thread of its own,
        # because an index or an update takes minutes.
        self._repair = repair
        self._repairer = DaemonWorker("ish-gui-repair")

    def build_embedder(self) -> None:
        """Add the Embedder card to the page."""
        with ui.column().classes("ish-card grow basis-0 gap-2").mark("embedder-card"):
            ui.label("Embedder").classes("ish-caps")
            with ui.row().classes("items-center no-wrap gap-2"):
                self.embedder_dot = ui.icon("circle").classes("ish-dot ish-level-info")
                self.embedder_title = (
                    ui.label(self.home.session.settings.embedder)
                    .classes("text-lg font-medium")
                    .mark("embedder-title")
                )
            self.embedder_detail = (
                ui.label("Not checked yet.")
                .classes("ish-muted")
                .mark("embedder-detail")
            )
            with ui.row().classes("gap-2"):
                # The Search step of the setup chooses the embedding model.
                ui.button("Change", on_click=self.home.open_setup).props(
                    "no-caps outline"
                ).mark("embedder-change")

    def build(self) -> None:
        """Add the Health card to the page, and the dialog of every check."""
        with ui.column().classes("ish-card grow basis-0 gap-2").mark("health-card"):
            ui.label("Health").classes("ish-caps")
            with ui.row().classes("items-center no-wrap gap-2"):
                self.health_dot = ui.icon("circle").classes("ish-dot ish-level-info")
                self.health_title = (
                    ui.label("Not checked yet")
                    .classes("text-lg font-medium")
                    .mark("health-title")
                )
            # At most three lines, and the whole text on hover.
            with (
                ui.label("")
                .classes("ish-muted ish-clamp")
                .mark("health-detail") as self.health_detail
            ):
                ui.tooltip().bind_text_from(self.health_detail, "text")
            with ui.row().classes("gap-2 w-full min-w-0"):
                self.first_fix = ui.row().classes("gap-2 min-w-0 max-w-full")
                ui.button("All checks", on_click=self.all_checks).props(
                    "no-caps outline"
                ).mark("all-checks")
        with ui.dialog() as self.dialog, ui.card().classes("w-[44rem] max-w-full"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Health").classes("text-xl grow")
                ui.button(
                    "Check again", icon="refresh", on_click=self.check_health
                ).props("no-caps").mark("check-health")
            self.health = ui.column().classes("w-full gap-1").mark("health")
            with ui.row().classes("w-full justify-end"):
                ui.button("Close", on_click=self.dialog.close).props("flat no-caps")
        self._checked = False

    def opened(self) -> None:
        """Run the checks the first time the Trees view shows."""
        if not self._checked:
            background_tasks.create(self.check_health())

    def all_checks(self) -> None:
        """Open the dialog that lists every check."""
        self.dialog.open()

    async def check_health(self) -> None:
        """Run the checks of ``ish doctor`` behind the window, and show them."""
        self._checked = True
        self.health.clear()
        with self.health:
            ui.label("Checking...").classes("ish-muted")
        self.health_title.set_text("Checking...")
        loop = asyncio.get_running_loop()
        session = self.home.session
        report = await self._checker.submit(loop, self._doctor, session.path, session)
        self._show_embedder(report)
        self._show_summary(report)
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
                        self._repair_button(check, "health-repair")

    def _repair_button(self, check: doctor.Check, marker: str) -> None:
        ui.button(
            "ish " + " ".join(check.repair),
            icon="build",
            on_click=lambda c=check: self.run_repair(c),
        ).props("no-caps outline dense").classes("ish-wrap-button").mark(marker)

    def _show_embedder(self, report: Sequence[doctor.Check]) -> None:
        """Say in the Embedder card whether the backend answers, and what it runs."""
        found = next((c for c in report if c.area == doctor.EMBEDDER), None)
        backend = self.home.session.settings.embedder
        if found is None:
            return
        answers = found.level == doctor.OK
        self.embedder_title.set_text(
            f"{backend} answers" if answers else f"{backend} does not answer"
        )
        self.embedder_detail.set_text(found.detail)
        self.embedder_dot.classes(replace=f"ish-dot ish-level-{found.level}")

    def _show_summary(self, report: Sequence[doctor.Check]) -> None:
        """Count what to fix, and offer the fix of the worst finding."""
        found = problems(report)
        self.health_title.set_text(counted(found))
        level = found[0].level if found else doctor.OK
        self.health_dot.classes(replace=f"ish-dot ish-level-{level}")
        self.first_fix.clear()
        self.first_fix.set_visibility(bool(found and found[0].repair))
        if not found:
            self.health_detail.set_text("Every check passes.")
            return
        first = found[0]
        self.health_detail.set_text(first.detail)
        if first.repair:
            with self.first_fix:
                self._repair_button(first, "health-fix")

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

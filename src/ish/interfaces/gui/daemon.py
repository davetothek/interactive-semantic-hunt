"""The Daemon card of the Trees view: the program that keeps the indexes current.

The card asks the daemon of the user what it does, and never starts one for that. Its
buttons act through ``daemon_control``, as ``ish daemon`` does. The switch of the login
goes through the target of ``ish install service``. The dialog changes the paths of
``watch_trees`` through the ``WatchList`` of ``bootstrap``, as ``ish watch`` does.

Each call runs on a thread, so a daemon that does not answer never holds the window.
"""

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from nicegui import ui

from ish import bootstrap
from ish.application.freshness import Heard, ago, no_daemon, old_service
from ish.application.ports.daemon import Absence, DaemonState, NoDaemon
from ish.application.problems import text_of
from ish.interfaces import daemon_control as control
from ish.interfaces import doctor, places
from ish.interfaces import install as installs
from ish.interfaces import service as services
from ish.interfaces.format import cut_left
from ish.interfaces.gui.home import Home, labelled, tilde
from ish.interfaces.installed import version
from ish.interfaces.places import short_path
from ish.interfaces.vocabulary import starter_words, state_in_daemon, state_line
from ish.interfaces.worker import DaemonWorker, in_thread
from ish.settings import ConfigError

# The cells of a path in the dialog: the end of the path, with its tree name.
PATH_CELLS = 56

# What each button of the card does, and what the card says meanwhile.
ACTIONS: dict[str, tuple[Callable[[control.Say], None], str]] = {
    "start": (control.start_daemon, "Starting the ish daemon..."),
    "stop": (control.stop_daemon, "Stopping the ish daemon..."),
    "restart": (control.restart_daemon, "Restarting the ish daemon..."),
}

STARTS_AGAIN = (
    'The next search or Refresh starts it again, unless the option daemon is "never".'
)
"""What a stop says. A stop is no switch."""


class DaemonCard:
    """Show the daemon in a card, start and stop it, and choose what it watches."""

    def __init__(
        self,
        home: Home,
        *,
        service_manager: Any,
        choose_folder: Callable[[Path], Any],
        build_index: Callable[[Path], Awaitable[None]],
    ) -> None:
        self.home = home
        self._service = installs.Service(service_manager)
        self._choose_folder = choose_folder
        self._build_index = build_index
        # The window keeps the version that the disk holds as it starts.
        self._daemon = bootstrap.build_daemon()
        # A daemon that does not answer holds this thread for seconds.
        self._asker = DaemonWorker("ish-gui-daemon")
        # What it said last, and the daemon that said so, or None.
        self.heard: Heard | None = None
        self.state: DaemonState | None = None
        # The paths of watch_trees, as the last read found them.
        self.watched: list[Path] = []
        self._at_login = False
        # Whether a button of the card starts or ends the daemon now.
        self._acts = False

    def build(self) -> None:
        """Add the card to the page, and the dialog it opens."""
        with ui.column().classes("ish-card grow basis-0 gap-2").mark("daemon-card"):
            ui.label("Daemon").classes("ish-caps")
            with ui.row().classes("items-center no-wrap gap-2"):
                self.dot = ui.icon("circle").classes("ish-dot ish-level-info")
                self.title = (
                    ui.label("Asking the ish daemon...")
                    .classes("text-lg font-medium")
                    .mark("daemon-title")
                )
            self.detail = (
                ui.label("").classes("ish-muted ish-wrap").mark("daemon-detail")
            )
            # At most six lines, and the whole text on hover.
            with (
                ui.label("")
                .classes("text-sm ish-clamp")
                .style("-webkit-line-clamp: 6")
                .mark("daemon-problem")
            ) as self.problem:
                ui.tooltip().bind_text_from(self.problem, "text")
            self.login = (
                ui.switch("Start at login", on_change=lambda e: self.at_login(e.value))
                .props("dense")
                .mark("daemon-login")
            )
            with ui.row().classes("gap-2"):
                self._buttons = {
                    action: ui.button(
                        action.capitalize(), on_click=lambda a=action: self.act(a)
                    )
                    .props("no-caps outline")
                    .mark(f"daemon-{action}")
                    for action in ACTIONS
                }
                ui.button("Manage", on_click=self.manage).props("no-caps outline").mark(
                    "daemon-manage"
                )
        self._build_dialog()
        self._show_card()

    def _build_dialog(self) -> None:
        with ui.dialog() as self.dialog, ui.card().classes("w-[44rem] max-w-full"):
            ui.label("Daemon").classes("text-xl")
            ui.label(
                "The ish daemon keeps the trees below current, and each other index "
                "while a program uses it."
            ).classes("ish-muted text-sm")
            self.about = (
                ui.label("")
                .classes("font-mono text-sm whitespace-pre-wrap ish-wrap")
                .mark("daemon-about")
            )
            ui.label("Trees it watches").classes("text-lg")
            self.watched_list = ui.column().classes("w-full gap-0").mark("watched")
            with ui.row().classes("w-full items-center no-wrap"):
                self.watch_path = (
                    ui.input(placeholder="A folder to watch")
                    .props("outlined dense")
                    .classes("grow")
                    .mark("watch-path")
                )
                self.watch_path.on("keydown.enter", self._watch_typed)
                ui.button("Add", on_click=self._watch_typed).props("no-caps").mark(
                    "watch-add"
                )
                ui.button(
                    "Add this tree",
                    on_click=lambda: self.change_watched(
                        add=[str(self.home.session.path)]
                    ),
                ).props("no-caps outline").mark("watch-this")
                if self.home.native:
                    ui.button(
                        "Browse...", icon="folder_open", on_click=self._watch_browse
                    ).props("no-caps outline").mark("watch-browse")
            with ui.row().classes("w-full justify-end"):
                ui.button("Close", on_click=self.dialog.close).props("flat no-caps")

    # ------------------------------------------------------------------
    # What the daemon says
    # ------------------------------------------------------------------

    async def ask(self) -> None:
        """Ask the daemon what it does with each index that it knows.

        The call is no use of an index, so it starts no round and no daemon.
        """
        loop = asyncio.get_running_loop()
        self.heard, self.state = await self._asker.submit(loop, self._ask)
        self._show_card()

    def _ask(self) -> tuple[Heard, DaemonState | None]:
        try:
            state = self._daemon.status()
        except NoDaemon as exc:
            return Heard(time.time(), absent=exc), None
        old = self._daemon.old_service
        service = None if old is None else old_service(old, version())
        states = {each.tree: each for each in state.trees}
        return Heard(time.time(), states, service=service), state

    async def show(self) -> None:
        """Read the list of trees and the service of the login, and show each."""
        loop = asyncio.get_running_loop()
        try:
            self.watched, login = await self.home.lister.submit(loop, self._read)
        except Exception as exc:
            self.login.set_text(f"Cannot read the list of trees: {exc}")
            self.login.disable()
            return
        # An unreadable service says why in its detail.
        why = "" if login.installed else login.detail
        self._at_login = login.installed and login.current
        self.login.set_value(self._at_login)
        self.login.set_text(f"Start at login: {why}" if why else "Start at login")
        self.login.set_enabled(not why)
        self._show_card()
        self._show_watched()

    def _read(self) -> tuple[list[Path], installs.State]:
        return services.watched(), self._service.state()

    def _show_card(self) -> None:
        """Say whether a daemon runs, which one, and what stopped its last work."""
        heard, state = self.heard, self.state
        if heard is None or self._acts:
            return
        problem = heard.service or ""
        if state is not None:
            title, level = "ish daemon is running", doctor.OK
            failed = next((each for each in state.trees if each.problem), None)
            if failed is not None and failed.problem is not None:
                problem = f"{failed.tree.name}: {text_of(failed.problem)}"
            if problem:
                level = doctor.WARN
            starter = starter_words(state.started_by)
            age = ago(max(0.0, heard.at - state.started))
            facts = [f"ish {state.version}, started {age} ago by {starter}"]
            if state.prefix != Path(sys.prefix):
                facts.append(f"Runs from {short_path(state.prefix)}")
        elif heard.absent is not None and heard.absent.kind is Absence.NONE:
            title, level = no_daemon(heard.absent).rstrip("."), doctor.INFO
            facts = ["The next search or Refresh starts one"]
        else:
            assert heard.absent is not None
            title, level = "This window cannot use the ish daemon", doctor.FAIL
            problem, facts = no_daemon(heard.absent), []
        count = len(self.watched)
        facts.append(f"Watches {count} tree{'' if count == 1 else 's'}")
        self.title.set_text(title)
        self.detail.set_text(" · ".join(facts))
        self.problem.set_text(tilde(problem))
        self.problem.set_visibility(bool(problem))
        self._show_level(level)
        runs = heard.absent is None or heard.absent.kind is not Absence.NONE
        self._buttons["start"].set_visibility(not runs)
        self._buttons["restart"].set_visibility(runs)
        self._buttons["stop"].set_visibility(runs)
        self.about.set_text(
            tilde("\n".join(control.about_lines(state, heard.at)))
            if state is not None
            else problem or title
        )

    def _show_level(self, level: str) -> None:
        self.dot.classes(replace=f"ish-dot ish-level-{level}")

    def _show_watched(self) -> None:
        self.watched_list.clear()
        with self.watched_list:
            if not self.watched:
                ui.label("No tree yet. Add one below.").classes("ish-muted")
            for tree in self.watched:
                self._watched_row(tree)

    def _watched_row(self, tree: Path) -> None:
        with ui.row().classes("w-full items-center no-wrap gap-2 py-1 ish-setting"):
            with ui.column().classes("grow gap-0 min-w-0"):
                ui.label(cut_left(short_path(tree), PATH_CELLS)).classes(
                    "font-mono ish-line"
                ).tooltip(str(tree))
                ui.label(tilde(self._said_of(tree))).classes("ish-muted text-sm").mark(
                    "watched-state"
                )
            refresh = ui.button(
                icon="refresh", on_click=lambda: self._build_index(tree)
            ).props("flat dense round")
            labelled(refresh, f"Refresh {tree.name}").tooltip("Refresh now").mark(
                "watched-refresh"
            )
            remove = ui.button(
                icon="delete", on_click=lambda: self.change_watched(remove=[str(tree)])
            ).props("flat dense round")
            labelled(remove, f"Stop watching {tree.name}").tooltip(
                "Stop watching it"
            ).mark("watched-remove")

    def _said_of(self, tree: Path) -> str:
        """Return what the daemon said last of the index of *tree*."""
        if not tree.is_dir():
            return places.GONE
        state = None if self.heard is None else self.heard.states.get(tree)
        if state is None:
            return "No word of the ish daemon about this folder"
        return state_line(state, state_in_daemon(state), time.time())

    # ------------------------------------------------------------------
    # What a person changes
    # ------------------------------------------------------------------

    async def manage(self) -> None:
        """Open the dialog of the daemon, with what it does now."""
        self.dialog.open()
        await self.ask()
        await self.show()

    async def act(self, action: str) -> None:
        """Start, stop, or restart the daemon, and say what came of it."""
        if self._acts:
            return
        work, doing = ACTIONS[action]
        loop = asyncio.get_running_loop()
        said: list[str] = []
        self._acts = True
        self.title.set_text(doing)
        for button in self._buttons.values():
            button.disable()
        try:
            await in_thread(loop, work, said.append, name="ish-gui-act")
        except control.FAILURES as exc:
            self._say(control.reason_of(exc), type="negative")
        else:
            if action == "stop":
                said.append(STARTS_AGAIN)
            for line in said:
                self._say(line)
        finally:
            self._acts = False
            for button in self._buttons.values():
                button.enable()
        await self.ask()
        await self.show()

    async def at_login(self, on: bool) -> None:
        """Install the service that starts the daemon at login, or remove it."""
        if on == self._at_login:
            # The card shows what the system says. No person moved the switch.
            return
        loop = asyncio.get_running_loop()
        change = self._service.install if on else self._service.uninstall
        try:
            said = await self.home.lister.submit(loop, change)
        except (installs.InstallError, OSError) as exc:
            self._say(str(exc), type="negative")
        else:
            self._say(" ".join(said))
        await self.ask()
        await self.show()

    async def change_watched(
        self, add: Sequence[str] = (), remove: Sequence[str] = ()
    ) -> bool:
        """Add or remove paths of watch_trees, and say when the daemon takes them.

        Start a daemon for a new path when none runs. Return False when the change
        failed, after a notice that says why. Settings then shows the list the file
        holds, so a later edit there writes no other list.
        """
        loop = asyncio.get_running_loop()

        def change() -> tuple[list[Path], bool]:
            watch_list = bootstrap.build_watch_list()
            for tree in add:
                watch_list.add(Path(tree))
            for tree in remove:
                watch_list.remove(Path(tree))
            return watch_list.trees(), services.daemon_runs()

        try:
            trees, runs = await self.home.lister.submit(loop, change)
        except (ConfigError, OSError, RuntimeError) as exc:
            # A "~" of a user that this machine does not know is a RuntimeError.
            self._say(str(exc), type="negative")
            changed = runs = False
        else:
            self.home.show_option("watch_trees", tuple(str(t) for t in trees))
            if runs:
                self._say(services.TAKES_IT)
            changed = True
        self.watch_path.set_value("")
        await self.show()
        if changed and add and not runs:
            await self.act("start")
        return changed

    def _say(self, text: str, **options: Any) -> None:
        """Show *text* as a notice, in an element that no tick deletes."""
        with self.home.anchor:
            ui.notify(text, multi_line=True, **options)

    async def _watch_typed(self) -> None:
        """Watch the folder that the person typed."""
        typed = (self.watch_path.value or "").strip()
        if typed:
            await self.change_watched(add=[typed])

    async def _watch_browse(self) -> None:
        """Watch a folder that the person chose in the folder picker."""
        chosen = await self._choose_folder(self.home.session.path)
        if chosen is not None:
            await self.change_watched(add=[str(chosen)])

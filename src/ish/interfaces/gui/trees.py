"""The Trees view of the window: the trees of this machine, the server, and the cards.

Three cards sit at the top: the service, the embedder, and the health
of ish. Below them, each tree of this machine shows how fresh its index
is, and whether ``ish serve`` keeps it current. A last row signs this
machine in to the server that ``remote`` names.
"""

import asyncio
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui

from ish.application.progress import Progress
from ish.interfaces import doctor, heartbeat
from ish.interfaces.gui.health import HealthCard
from ish.interfaces.gui.home import Home, short_path
from ish.interfaces.gui.service import ServiceCard
from ish.interfaces.service import ago
from ish.interfaces.worker import DaemonWorker

# How often the view reads the service and the trees again while it shows.
SERVICE_SECONDS = 3.0

# A step of an index run that counts, as ``Progress`` writes it.
_COUNTED = re.compile(r"(Embedded|Reading) (\d+) of (\d+)")

# The name a pill gives each counted step.
_DOING = {"Embedded": "Embedding", "Reading": "Reading"}


@dataclass(frozen=True, slots=True)
class Fresh:
    """How fresh the index of one tree is, as its pill shows it.

    *level* is a level of ``doctor``, which colors the pill. *done* and
    *total* fill the bar of a refresh, and *missing* marks a tree with no
    index, which a row offers to build.
    """

    level: str
    label: str
    detail: str = ""
    done: int = 0
    total: int = 0
    missing: bool = False

    @property
    def share(self) -> float | None:
        """Return how much of the refresh is done, or None when nothing counts."""
        return self.done / self.total if self.total else None


# What a pill says before the window reads the tree.
UNREAD = Fresh(doctor.INFO, "Reading...")


def stepping(text: str) -> Fresh:
    """Return the freshness of a tree while a refresh runs at step *text*."""
    found = _COUNTED.findall(text)
    if not found:
        return Fresh(doctor.WARN, "Refreshing", text)
    verb, done, total = found[-1]
    label = f"{_DOING[verb]} {done} of {total}"
    return Fresh(doctor.WARN, label, text, int(done), int(total))


def freshness(
    chunks: int,
    keepers: heartbeat.Keepers,
    now: float,
    missing: str | None = None,
) -> Fresh:
    """Return how fresh an index of *chunks* is, and who keeps it current.

    A live server that refreshes the tree gives its step. A tree with no
    chunk has no index yet. A tree that servers keep is up to date, and
    any other tree is brought up to date by the next search of it.
    """
    servers = [s for s in keepers.servers.values() if s is not None]
    doing = next((s.refreshing for s in servers if s.refreshing), None)
    if doing:
        return stepping(doing)
    if not chunks:
        return Fresh(doctor.INFO, "No index yet", missing or "", missing=True)
    held = f"{chunks:,} chunks"
    if servers and not keepers.unkept:
        finished = [s.last_finished for s in servers if s.last_finished]
        if finished:
            held += f" · {ago(now - max(finished))} ago"
        return Fresh(doctor.OK, "Up to date", held)
    return Fresh(doctor.OK, "Indexed", f"{held} · a search refreshes it")


def listed(
    recent: Sequence[str], served: Sequence[Path], live: Sequence[Path]
) -> list[Path]:
    """Return the trees of this machine once each: the recent, the kept, the served."""
    trees: list[Path] = []
    for tree in [*(Path(t) for t in recent), *served, *live]:
        if tree not in trees:
            trees.append(tree)
    return trees


def pill(fresh: Fresh) -> None:
    """Add the pill of *fresh*: a dot of its level, and its label."""
    with ui.row().classes(
        f"ish-pill ish-level-{fresh.level} items-center no-wrap gap-2 font-medium"
    ):
        ui.icon("circle").classes(f"ish-dot ish-level-{fresh.level}")
        ui.label(fresh.label).classes("ish-pill-text").mark("fresh")


class TreesView:
    """Show the trees of this machine and the server, with the cards above them."""

    def __init__(
        self,
        home: Home,
        *,
        make_login: Callable[[Any], Any],
        choose_folder: Callable[[Path], Any],
        open_session: Callable[[Path], Any],
        service_manager: Any,
        checks: Callable[[Path, Any], list[Any]],
        repair: Callable[[Sequence[str]], bool],
    ) -> None:
        self.home = home
        self._make_login = make_login
        self._choose_folder = choose_folder
        self._open_session = open_session
        self.service = ServiceCard(
            home, service_manager=service_manager, choose_folder=choose_folder
        )
        self.health = HealthCard(home, checks=checks, repair=repair)
        # The trees of this machine are read on a thread of their own,
        # because each opens its index.
        self._reader = DaemonWorker("ish-gui-trees")
        # The status of the open tree, and the freshness of every tree.
        self._status: dict[str, Any] = {}
        self._keepers: heartbeat.Keepers | None = None
        self._fresh: dict[Path, Fresh] = {}
        self._building: dict[Path, Fresh] = {}
        # The trees the rows show, in their order.
        self._listed: list[Path] = []

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        with ui.column().classes("w-full max-w-6xl mx-auto gap-4 p-4"):
            with ui.row().classes("w-full items-start no-wrap"):
                with ui.column().classes("grow gap-0"):
                    ui.label("Trees").classes("text-3xl font-semibold")
                    ui.label(
                        "What ish keeps searchable on this machine, "
                        "and how fresh it is."
                    ).classes("ish-muted")
                ui.button("Add a tree", icon="add", on_click=self.add_tree).props(
                    "no-caps unelevated"
                ).mark("add-tree")
            with ui.row().classes("w-full no-wrap gap-4 items-stretch"):
                self.service.build()
                self.health.build_embedder()
                self.health.build()
            with ui.column().classes("w-full ish-card ish-list gap-0"):
                with ui.row().classes("w-full items-baseline gap-3 px-5 py-4"):
                    ui.label("This machine").classes("text-lg font-semibold")
                    self.count = ui.label("").classes("ish-muted").mark("tree-count")
                self.rows = ui.column().classes("w-full gap-0").mark("trees")
            with (
                ui.row()
                .classes("w-full ish-card items-center no-wrap gap-4")
                .mark("server")
            ):
                ui.icon("dns").classes("text-2xl ish-server-icon")
                with ui.column().classes("grow gap-0 min-w-0"):
                    ui.label("Team server").classes("text-lg font-semibold")
                    self.server_state = (
                        ui.label("").classes("ish-muted").mark("server-state")
                    )
                    self.server_status = (
                        ui.column().classes("w-full gap-0").mark("server-tree")
                    )
                self.server_buttons = ui.row().classes("gap-2 shrink-0")
                with self.server_buttons:
                    ui.button("Sign in", icon="login", on_click=self.sign_in).props(
                        "no-caps outline"
                    ).mark("server-sign-in")
                    ui.button("Sign out", icon="logout", on_click=self.sign_out).props(
                        "no-caps outline"
                    ).mark("server-sign-out")
        self._build_add_dialog()
        self.render_rows()
        # Keep the view current while it shows: a refresh moves on its own.
        ui.timer(SERVICE_SECONDS, self._tick)

    def _build_add_dialog(self) -> None:
        with ui.dialog() as self.add_dialog, ui.card().classes("w-[40rem] max-w-full"):
            ui.label("Add a tree").classes("text-xl")
            ui.label(
                "Open a folder of this machine, and search it from now on."
            ).classes("ish-muted text-sm")
            with ui.row().classes("w-full items-center no-wrap"):
                self.tree_path = (
                    ui.input(placeholder="A folder on this machine")
                    .props("outlined dense autofocus")
                    .classes("grow")
                    .mark("tree-path")
                )
                self.tree_path.on("keydown.enter", self._open_typed)
                if self.home.native:
                    ui.button(
                        "Browse...", icon="folder_open", on_click=self.browse
                    ).props("no-caps outline").mark("browse")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=self.add_dialog.close).props(
                    "flat no-caps"
                )
                ui.button("Open", on_click=self._open_typed).props("no-caps").mark(
                    "open-tree"
                )

    def add_tree(self) -> None:
        """Ask for the folder of a tree to open."""
        self.add_dialog.open()
        self.tree_path.run_method("focus")

    def opened(self) -> None:
        """Read the cards and the trees again, as the view shows."""
        self.health.opened()
        background_tasks.create(self.show_trees())

    async def _tick(self) -> None:
        """Read the service again while the view shows, and a tree that refreshes."""
        if self.home.tabs.value != "trees":
            return
        moving = any(f.share is not None for f in self._fresh.values())
        if moving or self._building:
            await self.show_trees()
        else:
            await self.service.show_service()

    # ------------------------------------------------------------------
    # The trees of this machine
    # ------------------------------------------------------------------

    async def show_trees(self) -> None:
        """Read how fresh each tree of this machine is, and show each one."""
        await self.service.show_service()
        trees = listed(
            self.home.trees,
            self.service.served,
            [k.tree for k in self.service.kept],
        )
        home = self.home
        others = [t for t in trees if t != home.session.path]
        loop = asyncio.get_running_loop()
        read = await self._reader.submit(loop, self._read_trees, others)
        self._fresh.update(read)
        if self._status and not home.remote_on:
            # A server that keeps the open tree moves on its own, so its
            # keepers are read again. The count stays until a refresh.
            keepers = await self._reader.submit(loop, home.session.keepers)
            self._show_open(keepers)
        self._listed = trees
        self.render_rows()

    def _read_trees(self, trees: Sequence[Path]) -> dict[Path, Fresh]:
        """Return how fresh the index of each of *trees* is, read and closed again."""
        now = time.time()
        found: dict[Path, Fresh] = {}
        for tree in trees:
            try:
                session = self._open_session(tree)
                try:
                    found[tree] = freshness(session.held(), session.keepers(), now)
                finally:
                    session.close()
            except Exception as exc:
                found[tree] = Fresh(doctor.FAIL, "Cannot read", str(exc))
        return found

    def render_rows(self) -> None:
        """Show one row for each tree: its name, freshness, and whether it is kept."""
        path = self.home.session.path
        trees = listed([str(path), *self.home.trees], self._listed, [])
        served = set(self.service.served)
        self.count.set_text(f"{len(trees)} tree{'' if len(trees) == 1 else 's'}")
        self.rows.clear()
        with self.rows:
            for tree in trees:
                fresh = self._building.get(tree) or self._fresh.get(tree, UNREAD)
                self._row(tree, fresh, kept=tree in served, open_now=tree == path)

    def _row(self, tree: Path, fresh: Fresh, *, kept: bool, open_now: bool) -> None:
        with (
            ui.row()
            .classes("w-full items-center no-wrap gap-4 px-5 py-4 ish-tree-row")
            .mark("tree-row")
        ):
            with ui.column().classes("grow gap-0 min-w-0"):
                with ui.row().classes("items-center no-wrap gap-2"):
                    name = ui.label(tree.name or str(tree)).classes(
                        "text-lg font-semibold ish-line"
                    )
                    if open_now:
                        ui.label("open").classes("ish-pill ish-open text-sm")
                    else:
                        name.classes("cursor-pointer").mark("recent-tree")
                        name.on("click", lambda t=tree: self.home.open_tree(t))
                ui.label(short_path(tree)).classes(
                    "font-mono text-sm ish-muted ish-line"
                )
                if open_now:
                    self._open_status()
            with ui.column().classes("ish-fresh gap-1").mark("fresh-cell"):
                pill(fresh)
                if fresh.share is not None:
                    # The theme colors the bar and its track from roles.
                    ui.linear_progress(
                        value=fresh.share, show_value=False, size="6px"
                    ).props("rounded").classes("ish-progress").mark("progress")
                if fresh.missing:
                    ui.button(
                        "Build the index", on_click=lambda t=tree: self.build_index(t)
                    ).props("no-caps outline dense").classes("ish-local").mark(
                        "build-index"
                    )
                elif fresh.detail:
                    ui.label(fresh.detail).classes("ish-muted text-sm")
            ui.switch(
                "Kept current" if kept else "Not kept",
                value=kept,
                on_change=lambda e, t=tree: self.keep(t, e.value),
            ).classes("shrink-0").mark("keep")
            with (
                ui.button(icon="more_horiz")
                .props("flat dense round")
                .tooltip("More")
                .mark("tree-menu")
            ):
                with ui.menu():
                    if not open_now:
                        ui.menu_item(
                            "Open", on_click=lambda t=tree: self.home.open_tree(t)
                        ).mark("tree-open")
                    ui.menu_item(
                        "Refresh", on_click=lambda t=tree: self.build_index(t)
                    ).mark("tree-refresh")

    def _open_status(self) -> None:
        """Add what the index of the open tree holds, and who keeps it current."""
        status, keepers = self._status, self._keepers
        if not status or keepers is None:
            return
        with ui.column().classes("gap-0 pt-1").mark("tree"):
            ui.label(f"{status['chunks']} chunks in {status['files']} files").classes(
                "text-sm"
            )
            languages = status.get("languages") or {}
            if languages:
                ui.label(
                    "  ".join(f"{name} {count}" for name, count in languages.items())
                ).classes("ish-muted text-sm")
            if not keepers.unkept:
                ui.label("ish-serve keeps this index current.").classes(
                    "ish-muted text-sm"
                )
            elif keepers.kept:
                ui.label(
                    f"ish-serve keeps {len(keepers.kept)} of "
                    f"{len(keepers.servers)} indexes current."
                ).classes("ish-muted text-sm")
            if status.get("missing"):
                ui.label(str(status["missing"])).classes("ish-muted text-sm")

    async def keep(self, tree: Path, on: bool) -> None:
        """Keep *tree* current with ish serve, or stop keeping it."""
        if on:
            await self.service.change_served(add=[str(tree)])
        else:
            await self.service.change_served(remove=[str(tree)])
        self.render_rows()

    # ------------------------------------------------------------------
    # The index
    # ------------------------------------------------------------------

    def _progress(
        self, loop: asyncio.AbstractEventLoop, tree: Path
    ) -> Callable[[Progress], None]:
        """Return a callback that shows each step of an index run of *tree*."""

        def shown(step: Progress) -> None:
            self.home.status.set_text(f"{step}...")
            self._building[tree] = stepping(str(step))
            if tree == self.home.session.path:
                self.home.show_fresh(self._building[tree])

        def report(step: Progress) -> None:
            loop.call_soon_threadsafe(shown, step)

        return report

    async def build_index(self, tree: Path) -> None:
        """Build or refresh the index of *tree*, as the Refresh of the window does.

        The open tree goes through its own session. Another tree opens a
        session of its own for the run, and closes it after.
        """
        home = self.home
        if tree == home.session.path:
            await self.refresh()
            return
        loop = asyncio.get_running_loop()
        report = self._progress(loop, tree)

        def run() -> None:
            session = self._open_session(tree)
            try:
                session.index(report)
            finally:
                session.close()

        try:
            await home.indexer.submit(loop, run)
        except Exception as exc:
            home.status.set_text(f"Error building the index of {tree.name}: {exc}")
        else:
            home.status.set_text("Ready")
        finally:
            self._building.pop(tree, None)
        await self.show_trees()

    async def refresh(self) -> None:
        """Bring the index of the open tree up to date again, and show what it holds.

        The index of a server is the server's to refresh, so on the
        server this reads its status again and changes nothing.
        """
        home = self.home
        if not home.remote_on:
            loop = asyncio.get_running_loop()
            path = home.session.path
            try:
                await home.indexer.submit(
                    loop, home.session.index, self._progress(loop, path)
                )
            except Exception as exc:
                home.status.set_text(f"Error building the index: {exc}")
                return
            finally:
                self._building.pop(path, None)
            home.note = None
            home.status.set_text("Ready")
            await home.search_again()
        await self.show_tree_status()

    async def show_tree_status(self) -> None:
        """Show what the index holds, and who keeps it current.

        On the server, show the status the server writes of its tree.
        """
        home = self.home
        loop = asyncio.get_running_loop()
        remote = home.remote if home.remote_on else None
        if remote is not None:
            try:
                text = await home.indexer.submit(loop, remote.read, "index_status", {})
            except Exception as exc:
                text = f"The server did not answer: {exc}"
            self.server_status.clear()
            with self.server_status:
                ui.label(text).classes("font-mono whitespace-pre ish-muted text-sm")
            home.show_fresh(Fresh(doctor.INFO, f"On {remote.host}", text))
            return
        self.server_status.clear()
        status = await home.indexer.submit(loop, home.session.status)
        keepers = await home.indexer.submit(loop, home.session.keepers)
        self._status = status
        self._show_open(keepers)
        self.render_rows()

    def _show_open(self, keepers: heartbeat.Keepers) -> None:
        """Keep how fresh the open tree is, and show it in the status line."""
        home, status = self.home, self._status
        self._keepers = keepers
        missing = status.get("missing")
        fresh = freshness(
            int(status["chunks"]),
            keepers,
            time.time(),
            None if missing is None else str(missing),
        )
        self._fresh[home.session.path] = fresh
        home.show_fresh(self._building.get(home.session.path, fresh))

    # ------------------------------------------------------------------
    # Sign-in
    # ------------------------------------------------------------------

    async def show_server(self) -> None:
        """Say in the Trees view whether this machine is signed in to the server."""
        settings = self.home.session.settings
        if not settings.remote:
            self.server_state.set_text(
                "No server is set. Name one with remote in Settings."
            )
            self.server_buttons.set_visibility(False)
            return
        loop = asyncio.get_running_loop()

        def read() -> tuple[str, Any]:
            desk = self._make_login(self.home.session.settings)
            return desk.host, desk.signed_in()

        try:
            host, signed = await self.home.lister.submit(loop, read)
        except Exception as exc:
            self.server_state.set_text(f"Cannot read the login: {exc}")
            return
        if signed is None:
            self.server_state.set_text(f"Not signed in to {host}.")
        else:
            until = time.strftime("%Y-%m-%d %H:%M", time.localtime(signed.expires))
            self.server_state.set_text(
                f"Signed in to {host} as {signed.user} until {until}."
            )

    def sign_in(self) -> None:
        """Sign in to the server that ``remote`` names, as ``ish remote login`` does.

        Ask for a password only once the server takes one: it offers a
        method, and ``password_problem`` allows it. Keep no password: the
        field is cleared after each try. The login token goes where
        ``ish remote login`` keeps it.
        """
        with ui.dialog() as dialog, ui.card().classes("w-96"):
            title = ui.label("Sign in").classes("text-lg").mark("sign-in-title")
            said = (
                ui.label("Asking the server...")
                .classes("ish-muted")
                .mark("sign-in-said")
            )
            form = ui.column().classes("w-full gap-2")
        dialog.open()
        background_tasks.create(self._fill_sign_in(dialog, title, said, form))

    async def _fill_sign_in(
        self, dialog: Any, title: Any, said: Any, form: Any
    ) -> None:
        """Ask the server how a user signs in, and show the form it allows."""
        home = self.home
        loop = asyncio.get_running_loop()

        def ask() -> tuple[Any, list[str], str]:
            desk = self._make_login(home.session.settings)
            return desk, desk.methods(), desk.password_problem()

        try:
            desk, methods, problem = await home.lister.submit(loop, ask)
        except Exception as exc:
            said.set_text(f"Cannot reach the server: {exc}")
            return
        title.set_text(f"Sign in to {desk.host}")
        if not methods:
            said.set_text(
                f"{desk.host} offers no sign-in. Ask its operator for a token, "
                "and set ISH_MCP_TOKEN."
            )
            return
        if problem:
            said.set_text(problem)
            return
        said.set_text("")
        with form:
            method = (
                ui.select(methods, value=methods[0], label="Method")
                .props("dense outlined")
                .classes("w-full")
                .mark("sign-in-method")
            )
            method.set_visibility(len(methods) > 1)
            user = (
                ui.input("User name")
                .props("dense outlined autofocus")
                .classes("w-full")
                .mark("sign-in-user")
            )
            password = (
                ui.input("Password", password=True, password_toggle_button=True)
                .props("dense outlined")
                .classes("w-full")
                .mark("sign-in-password")
            )
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props("flat no-caps")
                go = ui.button("Sign in").props("no-caps").mark("sign-in-go")

        async def submit() -> None:
            name = (user.value or "").strip()
            secret = password.value or ""
            # The password lives in the field until this call alone.
            password.set_value("")
            if not name or not secret:
                said.set_text("Give a user name and a password.")
                return
            go.disable()
            try:
                signed = await home.lister.submit(
                    loop, desk.sign_in, method.value, name, secret
                )
            except Exception as exc:
                said.set_text(str(exc))
                return
            finally:
                del secret
                go.enable()
            dialog.close()
            ui.notify(f"Signed in to {desk.host} as {signed.user}.")
            background_tasks.create(self.show_server())
            home.forget_remote()
            home.set_remote(True)

        go.on_click(submit)
        password.on("keydown.enter", submit)

    async def sign_out(self) -> None:
        """Delete the login token of the server, and read this machine again."""
        home = self.home
        loop = asyncio.get_running_loop()

        def out() -> tuple[str, bool]:
            desk = self._make_login(home.session.settings)
            return desk.host, desk.sign_out()

        try:
            host, removed = await home.lister.submit(loop, out)
        except Exception as exc:
            ui.notify(f"Cannot sign out: {exc}", type="negative", multi_line=True)
            return
        home.forget_remote()
        if home.remote_on:
            home.set_remote(False)
        background_tasks.create(self.show_server())
        if removed:
            ui.notify(f"Signed out of {host}.")
        else:
            ui.notify(f"No login token of {host} is kept here.")

    # ------------------------------------------------------------------
    # Open a tree
    # ------------------------------------------------------------------

    def forget(self, *, tree: bool) -> None:
        """For a new *tree*, clear the path field and read the trees again."""
        if tree:
            self.tree_path.set_value("")
            self._status, self._keepers = {}, None
            self.render_rows()

    async def _open_typed(self) -> None:
        """Open the tree whose path the person typed."""
        typed = (self.tree_path.value or "").strip()
        if typed:
            self.add_dialog.close()
            await self.home.open_tree(Path(typed).expanduser())

    async def browse(self) -> None:
        """Choose a tree with the folder picker of the system, and open it."""
        chosen = await self._choose_folder(self.home.session.path)
        if chosen is not None:
            self.add_dialog.close()
            await self.home.open_tree(chosen)

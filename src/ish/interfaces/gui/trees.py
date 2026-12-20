"""The Trees view of the window: the trees of this machine, the server, and the cards.

Three cards sit at the top: the service, the embedder, and the health
of ish. Below them, each tree of this machine shows how fresh its index
is, and whether ``ish serve`` keeps it current. A last row signs this
machine in to the server that ``remote`` names.

When the window opens a tree, the index of the tree refreshes on a
thread, through the ``Refresher`` that the picker and the chats use. The
status line and the pill show each step, as for Refresh.

The window reads the status files of the servers on every tick, Trees
shown or not, so the pill of the status line follows a refresh of a
server. A tick opens no session. It opens one for a tree only when the
server of the tree finished a refresh, which changes what the index
holds.
"""

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui

from ish.application.progress import DISCOVER, EMBED, READ, READY, Progress
from ish.interfaces import doctor, heartbeat
from ish.interfaces.conversation import model_failed, refresh_failed
from ish.interfaces.format import cut_left
from ish.interfaces.gui.health import HealthCard
from ish.interfaces.gui.home import Home, short_path
from ish.interfaces.gui.service import ServiceCard
from ish.interfaces.refresher import Refresher
from ish.interfaces.service import ago
from ish.interfaces.worker import DaemonWorker

# How often the window reads the status files of the servers. A tick
# reads files of a few hundred bytes, so it runs while any view shows.
TICK_SECONDS = 2.0

# What Refresh says while the refresh that the window started runs.
REFRESHING_NOW = "The index of this tree refreshes now."

# The cells of a path in a row: the end of the path, with its tree name.
PATH_CELLS = 64

# What a pill says for each stage of an index run.
DOING = {
    DISCOVER: "Looking for files",
    READ: "Reading",
    EMBED: "Embedding",
    READY: "Finishing",
}

# The stages that count, so a pill shows a bar.
COUNTED = (READ, EMBED)


@dataclass(frozen=True, slots=True)
class Fresh:
    """How fresh the index of one tree is, as its pill shows it.

    *level* is a level of ``doctor``, which colors the pill. *done* and
    *total* fill the bar of a refresh. *moving* marks a refresh that
    runs, with a count or without one. *missing* marks a tree with no
    index, which a row offers to build. *gone* marks a tree whose folder
    is gone, which a row offers to forget.
    """

    level: str
    label: str
    detail: str = ""
    done: int = 0
    total: int = 0
    moving: bool = False
    missing: bool = False
    gone: bool = False

    @property
    def share(self) -> float | None:
        """Return how much of the refresh is done, or None when nothing counts."""
        return self.done / self.total if self.total else None


# What a pill says before the window reads the tree.
UNREAD = Fresh(doctor.INFO, "Reading...")


def stepping(stage: str | None, done: int, total: int, text: str) -> Fresh:
    """Return the freshness of a tree while a refresh is at *stage*.

    A stage that counts shows *done* of *total* and a bar. Any other
    step, such as the start of a refresh, still moves.
    """
    doing = DOING.get(stage or "", "Refreshing")
    if stage in COUNTED and total:
        label = f"{doing} {done:,} of {total:,}"
        return Fresh(doctor.WARN, label, text, done, total, moving=True)
    return Fresh(doctor.WARN, doing, text, moving=True)


def from_progress(step: Progress) -> Fresh:
    """Return the freshness of a tree that the window indexes, at *step*."""
    return stepping(step.stage, step.done, step.total, str(step))


def serving(tree: Path, status: heartbeat.Status) -> Fresh:
    """Return the freshness of *tree* while a server refreshes an index of it.

    A count and a bar show only while the step reads *tree* itself. A
    step of another tree, such as the tree that holds *tree* or a tree
    below it, names that tree and shows no bar. A status of an older
    server holds no numbers, so it shows its text and no bar.
    """
    text = status.refreshing or ""
    target = status.step_tree or status.tree
    if target != tree:
        return Fresh(doctor.WARN, f"Refreshing {target.name}", text, moving=True)
    return stepping(status.stage, status.done, status.total, text)


def servers_of(tree: Path, keepers: heartbeat.Keepers) -> list[heartbeat.Status | None]:
    """Return the servers that keep the index a search of *tree* reads.

    The index of *tree* itself, when it has one. Else every index that
    ``keepers()`` names for it: the index of a tree that holds it, or
    the indexes of the trees below it.
    """
    if tree in keepers.servers:
        return [keepers.servers[tree]]
    return list(keepers.servers.values())


def seen_of(tree: Path, keepers: heartbeat.Keepers) -> tuple:
    """Return what of the servers of *tree* changes what its index holds."""
    return tuple(signature(s) for s in servers_of(tree, keepers))


def moving(tree: Path, keepers: heartbeat.Keepers) -> bool:
    """Return True while a server of *tree* refreshes."""
    return any(
        s is not None and s.refreshing is not None for s in servers_of(tree, keepers)
    )


def freshness(
    tree: Path,
    chunks: int,
    keepers: heartbeat.Keepers,
    now: float,
    *,
    missing: str | None = None,
    served: bool = False,
) -> Fresh:
    """Return how fresh the index of *tree* with *chunks* is, and who keeps it.

    Only the server that keeps *tree* itself tells that it refreshes. A
    tree with no chunk has no index yet. A tree that servers keep is up
    to date. The window brings any other tree up to date when it opens
    it, and a tree that ``serve_trees`` names says that no server runs
    for it.
    """
    for status in servers_of(tree, keepers):
        if status is not None and status.refreshing is not None:
            return serving(tree, status)
    if not chunks:
        return Fresh(doctor.INFO, "No index yet", missing or "", missing=True)
    held = f"{chunks:,} chunks"
    servers = [s for s in keepers.servers.values() if s is not None]
    if servers and not keepers.unkept:
        finished = [s.last_finished for s in servers if s.last_finished]
        if finished:
            held += f" · {ago(now - max(finished))} ago"
        return Fresh(doctor.OK, "Up to date", held)
    if served:
        return Fresh(doctor.OK, "Indexed", f"{held} · ish serve does not run")
    return Fresh(
        doctor.OK, "Indexed", f"{held} · the window refreshes it when it opens the tree"
    )


# What a pill says of a tree whose folder is gone.
GONE = Fresh(doctor.FAIL, "Folder is gone", "No folder is at this path now.", gone=True)


def listed(
    recent: Sequence[str], served: Sequence[Path], live: Sequence[Path]
) -> list[Path]:
    """Return the trees of this machine once each: the recent, the kept, the served."""
    trees: list[Path] = []
    for tree in [*(Path(t) for t in recent), *served, *live]:
        if tree not in trees:
            trees.append(tree)
    return trees


def signature(status: heartbeat.Status | None) -> tuple | None:
    """Return what of a server changes what the index of its tree holds."""
    if status is None:
        return None
    return (status.pid, status.refreshing is None, status.last_finished)


def pill(fresh: Fresh) -> None:
    """Add the pill of *fresh*: a dot of its level, and its label."""
    with ui.row().classes(
        f"ish-pill ish-level-{fresh.level} items-center no-wrap gap-2 font-medium"
    ):
        ui.icon("circle").classes(f"ish-dot ish-level-{fresh.level}")
        ui.label(fresh.label).classes("ish-pill-text").mark("fresh")


@dataclass(frozen=True, slots=True)
class Read:
    """What a read of one tree found: its freshness, its count, and its servers.

    *keepers* pairs each index that ``keepers()`` names for the tree with
    the tree of the server that keeps it, or None, which a tick looks for
    among the status files. *seen* is the signature of those servers.
    """

    fresh: Fresh
    chunks: int = 0
    keepers: tuple[tuple[Path, Path | None], ...] = ()
    seen: tuple = ()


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
        # The refresh of the open tree when the window opens it, on a
        # thread of its own, so a read of the status never waits for it.
        self._refresher = DaemonWorker("ish-gui-refresh")
        # The refresh of the open tree, and the event of its end.
        self._behind: tuple[Refresher, asyncio.Event] | None = None
        # The trees of this machine are read on a thread of their own,
        # because each opens its index.
        self._reader = DaemonWorker("ish-gui-trees")
        # The status of the open tree, and the freshness of every tree.
        self._status: dict[str, Any] = {}
        self._keepers: heartbeat.Keepers | None = None
        self._fresh: dict[Path, Fresh] = {}
        self._building: dict[Path, Fresh] = {}
        # What the last read of each other tree found.
        self._reads: dict[Path, Read] = {}
        # The trees the rows show, in their order, and the box of each row.
        self._listed: list[Path] = []
        self._boxes: dict[Path, Any] = {}
        # What each row shows, so a tick draws only a row that changed.
        self._drawn: dict[Path, Fresh] = {}
        # Whether a read of the open tree waits, so ticks start no second.
        self._rereading = False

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

    # ------------------------------------------------------------------
    # The tick
    # ------------------------------------------------------------------

    async def tick(self) -> None:
        """Read the status files of the servers, and show each tree that changed.

        Open a session only for a tree whose server finished a refresh,
        or stopped. While Trees shows, read the service again too.
        """
        home = self.home
        loop = asyncio.get_running_loop()
        keepers, servers = await self._reader.submit(loop, self._read_servers)
        if keepers is not None:
            self._tick_open(keepers)
        again: list[Path] = []
        now = time.time()
        served = set(self.service.served)
        for tree, (kept, there) in servers.items():
            read = self._reads.get(tree)
            if not there:
                self._set_fresh(tree, GONE)
                continue
            if read is None or read.fresh.gone:
                again.append(tree)
                continue
            if read.fresh.level == doctor.FAIL:
                # A tree that cannot be read waits for the next show of Trees.
                continue
            if seen_of(tree, kept) != read.seen and not moving(tree, kept):
                again.append(tree)
                continue
            fresh = freshness(tree, read.chunks, kept, now, served=tree in served)
            self._set_fresh(tree, fresh)
        for tree in list(self._building):
            self._redraw(tree)
        if again:
            await self._read_again(again)
        if home.tabs.value == "trees":
            await self.service.show_service()

    def _read_servers(
        self,
    ) -> tuple[heartbeat.Keepers | None, dict[Path, tuple[heartbeat.Keepers, bool]]]:
        """Return the keepers of the open tree, and of each other tree.

        Read the status files alone. An index of a tree is kept by the
        server that kept it at the last read, or by a server of its own
        path. Say of each tree whether its folder is there.
        """
        home = self.home
        keepers = None
        if self._status and not home.remote_on:
            keepers = home.session.keepers()
        now = time.time()
        live = {
            s.tree: s
            for s in heartbeat.statuses()
            if s.fresh(now) and heartbeat.alive(s.pid)
        }
        servers: dict[Path, tuple[heartbeat.Keepers, bool]] = {}
        for tree in self._others():
            read = self._reads.get(tree)
            pairs = read.keepers if read is not None and read.keepers else ()
            # An index with no server at the read finds a server of its own path.
            found = {key: live.get(server or key) for key, server in pairs}
            servers[tree] = (
                heartbeat.Keepers(found or {tree: live.get(tree)}),
                tree.is_dir(),
            )
        return keepers, servers

    def _tick_open(self, keepers: heartbeat.Keepers) -> None:
        """Show how fresh the open tree is, and read it again after a refresh."""
        path = self.home.session.path
        before = None if self._keepers is None else seen_of(path, self._keepers)
        finished = before != seen_of(path, keepers) and not moving(path, keepers)
        self._show_open(keepers)
        if finished and not self._rereading:
            self._rereading = True
            background_tasks.create(self._reread_open())

    async def _reread_open(self) -> None:
        try:
            await self.show_tree_status()
        finally:
            self._rereading = False

    async def _read_again(self, trees: Sequence[Path]) -> None:
        loop = asyncio.get_running_loop()
        served = frozenset(self.service.served)
        read = await self._reader.submit(loop, self._read_trees, trees, served)
        self._reads.update(read)
        for tree, found in read.items():
            self._set_fresh(tree, found.fresh)

    # ------------------------------------------------------------------
    # The trees of this machine
    # ------------------------------------------------------------------

    def _others(self) -> list[Path]:
        path = self.home.session.path
        return [t for t in self._listed if t != path]

    async def show_trees(self) -> None:
        """Read how fresh each tree of this machine is, and show each one."""
        await self.service.show_service()
        home = self.home
        self._listed = listed(
            [str(home.session.path), *home.trees],
            self.service.served,
            [k.tree for k in self.service.kept],
        )
        self.render_rows()
        await self._read_again(self._others())
        if self._status and not home.remote_on:
            loop = asyncio.get_running_loop()
            keepers = await self._reader.submit(loop, home.session.keepers)
            self._show_open(keepers)

    def _read_trees(
        self, trees: Sequence[Path], served: frozenset[Path] = frozenset()
    ) -> dict[Path, Read]:
        """Return how fresh the index of each of *trees* is, read and closed again.

        Open no session for a tree whose folder is gone. A session of
        such a path reads as a tree with no index.
        """
        now = time.time()
        found: dict[Path, Read] = {}
        for tree in trees:
            if not tree.is_dir():
                found[tree] = Read(GONE)
                continue
            try:
                session = self._open_session(tree)
                try:
                    chunks, keepers = session.held(), session.keepers()
                finally:
                    session.close()
            except Exception as exc:
                found[tree] = Read(Fresh(doctor.FAIL, "Cannot read", str(exc)))
                continue
            fresh = freshness(tree, chunks, keepers, now, served=tree in served)
            pairs = tuple(
                (key, None if server is None else server.tree)
                for key, server in keepers.servers.items()
            )
            found[tree] = Read(fresh, chunks, pairs, seen_of(tree, keepers))
        return found

    def _set_fresh(self, tree: Path, fresh: Fresh) -> None:
        """Keep *fresh* for *tree*, and draw its row again when it changed."""
        self._fresh[tree] = fresh
        self._redraw(tree)

    def _shown(self, tree: Path) -> Fresh:
        """Return what the row of *tree* shows: a run of the window, else the read."""
        return self._building.get(tree) or self._fresh.get(tree, UNREAD)

    def _redraw(self, tree: Path) -> None:
        """Draw the row of *tree* again when what it shows changed."""
        if self._drawn.get(tree) != self._shown(tree):
            self._draw_row(tree)

    def render_rows(self) -> None:
        """Show one row for each tree: its name, freshness, and whether it is kept."""
        path = self.home.session.path
        trees = listed([str(path), *self.home.trees], self._listed, [])
        self.count.set_text(f"{len(trees)} tree{'' if len(trees) == 1 else 's'}")
        self.rows.clear()
        self._boxes = {}
        self._drawn = {}
        with self.rows:
            for tree in trees:
                self._boxes[tree] = ui.column().classes("w-full gap-0 ish-tree-row")
                self._draw_row(tree)

    def _draw_row(self, tree: Path) -> None:
        """Draw the row of *tree* again in its box, and leave every other row."""
        box = self._boxes.get(tree)
        if box is None:
            return
        path = self.home.session.path
        fresh = self._shown(tree)
        self._drawn[tree] = fresh
        box.clear()
        with box:
            self._row(
                tree,
                fresh,
                kept=tree in set(self.service.served),
                open_now=tree == path,
                recent=str(tree) in self.home.trees,
            )

    def _row(
        self, tree: Path, fresh: Fresh, *, kept: bool, open_now: bool, recent: bool
    ) -> None:
        name = tree.name or str(tree)
        with (
            ui.row()
            .classes("w-full items-center no-wrap gap-4 px-5 py-4")
            .mark("tree-row")
        ):
            with ui.column().classes("grow gap-0 min-w-0"):
                with ui.row().classes("items-center no-wrap gap-2 min-w-0"):
                    if open_now:
                        ui.label(name).classes("ish-tree-name ish-line")
                        ui.label("open").classes("ish-pill ish-open text-sm")
                    else:
                        # A button, so the keyboard reaches it.
                        ui.button(
                            name, on_click=lambda t=tree: self.home.open_tree(t)
                        ).props(f'flat dense no-caps aria-label="Open {name}"').classes(
                            "ish-tree-name"
                        ).mark("recent-tree")
                ui.label(cut_left(short_path(tree), PATH_CELLS)).classes(
                    "font-mono text-sm ish-muted ish-line"
                ).tooltip(str(tree))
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
                    ui.label(fresh.detail).classes("ish-muted text-sm ish-wrap")
            # A folder that is gone has nothing to keep current.
            if not fresh.gone:
                ui.switch(
                    "Keep current",
                    value=kept,
                    on_change=lambda e, t=tree: self.keep(t, e.value),
                ).props(f'aria-label="Keep {name} current"').classes("shrink-0").mark(
                    "keep"
                )
            with (
                ui.button(icon="more_horiz")
                .props(f'flat dense round aria-label="More for {name}"')
                .tooltip("More")
                .mark("tree-menu")
            ):
                with ui.menu():
                    if not open_now and not fresh.gone:
                        ui.menu_item(
                            "Open", on_click=lambda t=tree: self.home.open_tree(t)
                        ).mark("tree-open")
                    if not fresh.gone:
                        ui.menu_item(
                            "Refresh", on_click=lambda t=tree: self.build_index(t)
                        ).mark("tree-refresh")
                    if recent and not open_now:
                        ui.menu_item(
                            "Forget", on_click=lambda t=tree: self.forget_tree(t)
                        ).mark("tree-forget")

    def forget_tree(self, tree: Path) -> None:
        """Drop *tree* from the trees opened last, and from the rows."""
        self.home.forget_tree(tree)
        self._listed = [t for t in self._listed if t != tree]
        self._reads.pop(tree, None)
        self._fresh.pop(tree, None)
        self.render_rows()

    def _open_status(self) -> None:
        """Add what the index of the open tree holds, and who keeps it current."""
        status, keepers = self._status, self._keepers
        if not status or keepers is None:
            return
        with ui.column().classes("gap-0 pt-1 min-w-0").mark("tree"):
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
                ui.label(str(status["missing"])).classes("ish-muted text-sm ish-wrap")

    async def keep(self, tree: Path, on: bool) -> None:
        """Keep *tree* current with ish serve, or stop keeping it."""
        if on:
            await self.service.change_served(add=[str(tree)])
        else:
            await self.service.change_served(remove=[str(tree)])
        self._draw_row(tree)

    # ------------------------------------------------------------------
    # The index
    # ------------------------------------------------------------------

    def _progress(
        self, loop: asyncio.AbstractEventLoop, tree: Path
    ) -> Callable[[Progress], None]:
        """Return a callback that keeps each step of an index run of *tree*.

        The status line shows each step. The pill and the row show the
        step at the next tick, so a run of many steps draws no row for
        each of them.
        """

        def shown(step: Progress) -> None:
            self.home.status.set_text(f"{step}...")
            self._building[tree] = from_progress(step)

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
            self._redraw(tree)
        await self._read_again([tree])

    def refresh_behind(self) -> Callable[[], None]:
        """Mark the refresh of the open tree now, and return what starts it.

        The window marks the refresh before it reads what the index
        holds, so a question or a Refresh during that read finds the
        mark, and starts the refresh after the read. From the mark on, a
        question of Chat reads what is stored, and its reply says that
        the refresh runs, or why it failed. The status line and the pill
        show each step, as for Refresh. A refresh that showed a step
        shows the results and the status again at its end. The session
        refreshes nothing for a tree that ``ish serve`` keeps, and builds
        no index for a tree with none.
        """
        home = self.home
        session, loop = home.session, asyncio.get_running_loop()
        # The refresh draws in the page when it ends, wherever the window
        # started it from.
        layout = ui.context.client.layout
        path = session.path
        report = self._progress(loop, path)
        stepped: list[Progress] = []
        failed: list[Exception] = []
        model: list[Exception] = []

        def step(progress: Progress) -> None:
            stepped.append(progress)
            report(progress)

        refresher = Refresher(session)
        work = refresher.work(
            on_step=step,
            on_ready=lambda _reach: None,
            on_error=failed.append,
            on_model_error=model.append,
        )
        ended = asyncio.Event()
        self._behind = (refresher, ended)

        async def run() -> None:
            try:
                await self._refresher.submit(loop, work)
            finally:
                self._building.pop(path, None)
                self._redraw(path)
                ended.set()
            if refresher.stopped or session is not home.session:
                # The window left the tree, and closes its session.
                return
            with layout:
                if failed:
                    home.status.set_text(refresh_failed(failed[0]))
                    return
                if stepped:
                    await home.search_again()
                    await self.show_tree_status()
                if model:
                    home.status.set_text(model_failed(model[0]))

        def start() -> None:
            background_tasks.create(run(), name="ish-gui-refresh")

        return start

    async def stop_refresh(self) -> None:
        """End the refresh of the open tree at its next step, and wait for its end.

        The window calls this before it closes the session of a tree it
        leaves, so the refresh writes nothing to a closed store, and the
        refresh of the next tree does not wait behind it. The status line
        says so while it waits. The refresh stays the one of the open
        tree until it ends.
        """
        behind = self._behind
        if behind is None:
            return
        refresher, ended = behind
        refresher.stop()
        if not ended.is_set():
            name = refresher.session.path.name
            self.home.status.set_text(f"Stopping the refresh of {name}...")
        await ended.wait()
        if self._behind is behind:
            self._behind = None

    async def refresh(self) -> None:
        """Bring the index of the open tree up to date again, and show what it holds.

        The index of a server is the server's to refresh, so on the
        server this reads its status again and changes nothing. A
        refresh that the window started runs already, so say so and
        start no second one.
        """
        home = self.home
        if not home.remote_on and home.session.refreshing:
            home.status.set_text(REFRESHING_NOW)
            return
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
                self._redraw(path)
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
        self._draw_row(home.session.path)

    def _show_open(self, keepers: heartbeat.Keepers) -> None:
        """Keep how fresh the open tree is, and show it in the status line."""
        home, status = self.home, self._status
        path = home.session.path
        self._keepers = keepers
        missing = status.get("missing")
        fresh = freshness(
            path,
            int(status["chunks"]),
            keepers,
            time.time(),
            missing=None if missing is None else str(missing),
            served=path in set(self.service.served),
        )
        self._set_fresh(path, fresh)
        home.show_fresh(self._building.get(path, fresh))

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

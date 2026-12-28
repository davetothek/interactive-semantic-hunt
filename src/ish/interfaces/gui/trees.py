"""The Trees view of the window: the trees of this machine, the server, and the cards.

Three cards sit at the top: the service, the embedder, and the health
of ish. Below them, each tree of this machine shows how fresh its index
is, and whether ``ish daemon`` keeps it current. A last row signs this
machine in to the server that ``remote`` names.

When the window opens a tree, the index of the tree refreshes on a
thread, through the ``Refresher`` that the picker and the chats use. The
status line and the pill show each step, as for Refresh. A Refresh that
finds the index in use by another program waits on such a thread too.

The window reads the status files of the servers on every tick, Trees
shown or not, so the pill of the status line follows a refresh of a
server. A tick opens no session. It opens one for a tree only when the
server of the tree finished a refresh, which changes what the index
holds.
"""

import asyncio
import functools
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui

from ish.application import named_servers
from ish.application.division import IndexLeft
from ish.application.freshness import State, ago
from ish.application.keeping import LIST_SECONDS
from ish.application.ports.vector_store import StoreBusy, StoreUnreadable
from ish.application.progress import (
    DISCOVER,
    EMBED,
    HELD,
    QUEUED,
    READ,
    READY,
    WAIT,
    Progress,
)
from ish.interfaces import doctor, heartbeat, places
from ish.interfaces.conversation import model_failed, refresh_failed
from ish.interfaces.format import cut_left
from ish.interfaces.gui.health import HealthCard
from ish.interfaces.gui.home import Home, labelled
from ish.interfaces.gui.service import ServiceCard
from ish.interfaces.places import listed, short_path
from ish.interfaces.python.session import Reach, joined
from ish.interfaces.refresher import Refresher
from ish.interfaces.vocabulary import (
    Index,
    index_words,
    name_of_server,
    sentence,
    side_words,
    signs_in_at,
)
from ish.interfaces.worker import DaemonWorker, in_thread
from ish.settings import MCP_TOKEN_ENV_VAR

# How often the window reads the status files of the servers. A tick
# reads files of a few hundred bytes, so it runs while any view shows.
TICK_SECONDS = 2.0

# What Refresh says while the refresh that the window started runs.
REFRESHING_NOW = "The index of this tree refreshes now."

# What the window says when a server would build a deleted index again.
KEPT = (
    "ish daemon keeps {name} current and would build its index again. "
    "Turn off Keep current for it first."
)

# The cells of a path in a row: the end of the path, with its tree name.
PATH_CELLS = 64

# What the pill says while the views read a server. The place beside it
# names the server.
ON_THE_SERVER = "On the server"

# What a pill says for each stage of an index run.
DOING = {
    WAIT: "Waiting",
    HELD: "Waiting",
    QUEUED: "Waiting",
    DISCOVER: "Looking for files",
    READ: "Reading",
    EMBED: "Embedding",
    READY: "Finishing",
}

# What a refresh raises for an index that this ish must not write. That is no
# failure, and the text says all.
NOT_OURS = (IndexLeft, StoreUnreadable)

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
UNREAD = Fresh(doctor.INFO, sentence(index_words(Index.OPENING)))


def stepping(stage: str | None, done: int, total: int, text: str) -> Fresh:
    """Return the freshness of a tree while a refresh is at *stage*.

    A stage that counts shows *done* of *total* and a bar. Any other
    step, such as the start of a refresh, still moves.
    """
    doing = DOING.get(stage or "", sentence(index_words(Index.REFRESHING)))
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
        return Fresh(
            doctor.WARN,
            f"{sentence(index_words(Index.REFRESHING))} {target.name}",
            text,
            moving=True,
        )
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
    own: bool = True,
    refreshed: bool = False,
    left: bool = False,
) -> Fresh:
    """Return how fresh the index of *tree* with *chunks* is, and who keeps it.

    A tree that a refresh of the window just finished is up to date,
    which *refreshed* says. *left* says that this ish must not write the
    index, so the refresh left it as it is.

    Only the server that keeps *tree* itself tells that it refreshes. A
    tree with no chunk has no index yet. A tree that servers keep is up
    to date. The window brings any other tree up to date when it opens
    it, and a tree that ``watch_trees`` names says that no server runs
    for it.
    """
    for status in servers_of(tree, keepers):
        if status is not None and status.refreshing is not None:
            return serving(tree, status)
    if not chunks:
        return Fresh(
            doctor.INFO,
            sentence(index_words(Index.NO_INDEX)),
            missing or "",
            missing=True,
        )
    held = f"{chunks:,} chunks" if own else f"{chunks:,} chunks of other trees"
    servers = [s for s in keepers.servers.values() if s is not None]
    if servers and not keepers.unkept:
        finished = [s.last_finished for s in servers if s.last_finished]
        if len(finished) == len(servers):
            # Of several, tell of the one that waits longest.
            held += f" · {ago(now - min(finished))} ago"
        return Fresh(doctor.OK, sentence(index_words(Index.UP_TO_DATE)), held)
    if left:
        return Fresh(doctor.WARN, sentence(index_words(Index.LEFT)), held)
    if refreshed:
        return Fresh(doctor.OK, sentence(index_words(Index.UP_TO_DATE)), held)
    if served:
        return Fresh(
            doctor.OK,
            sentence(index_words(Index.INDEXED)),
            f"{held} · ish daemon does not run",
        )
    return Fresh(
        doctor.OK,
        sentence(index_words(Index.INDEXED)),
        f"{held} · the window refreshes it when it opens the tree",
    )


def unreadable(error: Exception | str) -> Fresh:
    """Return the freshness of a tree whose index nobody can read, for *error*."""
    return Fresh(doctor.FAIL, "Cannot read", str(error))


# What a pill says of a tree whose folder is gone.
GONE = Fresh(doctor.FAIL, places.GONE, "No folder is at this path now.", gone=True)


def signature(status: heartbeat.Status | None) -> tuple | None:
    """Return what of a server changes what the index of its tree holds."""
    if status is None:
        return None
    return (status.pid, status.refreshing is None, status.last_change)


def pill(fresh: Fresh) -> None:
    """Add the pill of *fresh*: a dot of its level, and its label."""
    with ui.row().classes(
        f"ish-pill ish-level-{fresh.level} items-center no-wrap gap-2 font-medium"
    ):
        ui.icon("circle").classes(f"ish-dot ish-level-{fresh.level}")
        ui.label(fresh.label).classes("ish-pill-text").mark("fresh")


@dataclass(frozen=True, slots=True)
class Unread:
    """The indexes of the open tree that this ish cannot read, at one look.

    *stamp* is ``Ish.index_stamp()`` from before the look. Another stamp can be
    an index that this ish reads. *why* names each index. *answers* says that a
    search reads another index meanwhile.
    """

    stamp: Any
    why: str
    answers: bool


@dataclass(frozen=True, slots=True)
class Read:
    """What a read of one tree found: its freshness, its count, and its servers.

    *own* marks a tree with an index of its own, which a row offers to
    delete. *keepers* pairs each index that ``keepers()`` names for the
    tree with the tree of the server that keeps it, or None, which a tick
    looks for among the status files. *seen* is the signature of those
    servers. *in_memory* is ``Keepers.in_memory``: a tick looks for no
    server of such a tree.
    """

    fresh: Fresh
    chunks: int = 0
    keepers: tuple[tuple[Path, Path | None], ...] = ()
    seen: tuple = ()
    own: bool = False
    in_memory: bool = False


def anchored(method):
    """Run the async handler *method* in the slot of the anchor of the window.

    A click comes from an element that the handler can delete, such as a
    row or a dialog, and the handler draws after an await. A slot of a
    deleted element raises there. The anchor stays for as long as the page.
    """

    @functools.wraps(method)
    async def run(self, *arguments, **options):
        with self.home.anchor:
            return await method(self, *arguments, **options)

    return run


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
        # The refresh of a tree that runs behind the window, and the event of
        # its end: the one of the open tree, and each Refresh of another
        # tree that waits for another program.
        self._behind: dict[Path, tuple[Refresher, asyncio.Event]] = {}
        # How often a person asked for a Refresh of the open tree.
        self._asked = 0
        # The other trees whose Refresh runs or waits, so a second click
        # starts no second one.
        self._indexing: set[Path] = set()
        # The trees of this machine are read on a thread of their own,
        # because each opens its index.
        self._reader = DaemonWorker("ish-gui-trees")
        # The status of the open tree, and the freshness of every tree.
        self._status: dict[str, Any] = {}
        # What the open tree shows of the indexes that this ish cannot read, or
        # None while it reads each of them.
        self._unread: Unread | None = None
        self._keepers: heartbeat.Keepers | None = None
        self._fresh: dict[Path, Fresh] = {}
        self._building: dict[Path, Fresh] = {}
        # The last step of each tree that the status line showed.
        self._steps: dict[Path, str] = {}
        # The trees whose refresh the window finished. A failed refresh, a
        # deleted index, and a forgotten tree take a tree out.
        self._refreshed: set[Path] = set()
        # The trees whose index the last refresh of the window left as it is.
        self._left: set[Path] = set()
        # What the last read of each other tree found.
        self._reads: dict[Path, Read] = {}
        # Which trees have an index of their own.
        self._own: dict[Path, bool] = {}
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
                    ui.label(sentence(side_words(None))).classes(
                        "text-lg font-semibold"
                    )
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
                    # Which of several servers the card and the window use.
                    self.server_choice = (
                        ui.select(
                            {place.key: place.name for place in self.home.servers},
                            on_change=self._server_chosen,
                        )
                        .props("dense outlined options-dense")
                        .classes("w-64 my-1")
                        .mark("server-choice")
                    )
                    self.server_choice.set_visibility(len(self.home.servers) > 1)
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
        # The dialog that asks before an index goes stands here, outside
        # the rows, because a row is drawn again while the dialog runs.
        self._dialogs = ui.element()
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
        if self._unread is not None:
            await self._look_again(self._unread)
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
            fresh = freshness(
                tree,
                read.chunks,
                kept,
                now,
                served=tree in served,
                own=read.own,
                refreshed=tree in self._refreshed,
                left=tree in self._left,
            )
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
        path, unless that server leaves the index as it is. No server keeps
        an index in memory. Say of each tree whether its folder is there.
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

        def keeping(server: Path, key: Path) -> heartbeat.Status | None:
            status = live.get(server)
            return None if status is None or key in status.left else status

        servers: dict[Path, tuple[heartbeat.Keepers, bool]] = {}
        for tree in self._others():
            read = self._reads.get(tree)
            pairs = read.keepers if read is not None and read.keepers else ()
            # An index with no server at the read finds a server of its own path.
            alone = read is not None and read.in_memory
            found = {
                key: None if alone else keeping(server or key, key)
                for key, server in pairs
            }
            servers[tree] = (
                heartbeat.Keepers(found or {tree: keeping(tree, tree)}),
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

    async def _look_again(self, before: Unread) -> None:
        """Read the open tree again when an index changed since *before*.

        A person can delete an index that this ish cannot read, and another
        program can build it. A refresh that runs shows its own end. Where
        another index answered, the person can be in a chat, so keep it.
        """
        home = self.home
        session, loop = home.session, asyncio.get_running_loop()
        if home.remote_on or session.refreshing:
            return
        if await self._reader.submit(loop, session.index_stamp) == before.stamp:
            return
        await self.show_tree_status()
        now = self._unread
        if session is not home.session or (
            now is not None and replace(now, stamp=before.stamp) == before
        ):
            return
        if before.answers:
            await home.show_index_again()
        else:
            await home.show_tree_again()

    async def _reread_open(self) -> None:
        try:
            await self.show_tree_status()
        finally:
            self._rereading = False

    async def _read_again(self, trees: Sequence[Path]) -> None:
        loop = asyncio.get_running_loop()
        served = frozenset(self.service.served)
        refreshed, left = frozenset(self._refreshed), frozenset(self._left)
        read = await self._reader.submit(
            loop, self._read_trees, trees, served, refreshed, left
        )
        self._reads.update(read)
        for tree, found in read.items():
            self._own[tree] = found.own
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
        self,
        trees: Sequence[Path],
        served: frozenset[Path] = frozenset(),
        refreshed: frozenset[Path] = frozenset(),
        left: frozenset[Path] = frozenset(),
    ) -> dict[Path, Read]:
        """Return how fresh the index of each of *trees* is, read and closed again.

        Open no session for a tree whose folder is gone. A session of
        such a path reads as a tree with no index. Ask the catalog for
        each tree whether its index file is there, so a row offers to
        delete an index whose folder is gone or whose file is damaged.
        """
        now = time.time()
        found: dict[Path, Read] = {}
        for tree in trees:
            own = self.home.session.index_exists(tree)
            if not tree.is_dir():
                found[tree] = Read(GONE, own=own)
                continue
            try:
                session = self._open_session(tree)
                try:
                    chunks, keepers = session.held(), session.keepers()
                    reach = session.reach()
                finally:
                    session.close()
            except Exception as exc:
                found[tree] = Read(unreadable(exc), own=own)
                continue
            if reach.unread is not None and reach.own_unread:
                # The count is that of a source beside the tree.
                found[tree] = Read(unreadable(reach.unread), own=own)
                continue
            fresh = freshness(
                tree,
                chunks,
                keepers,
                now,
                served=tree in served,
                own=own,
                refreshed=tree in refreshed,
                left=tree in left,
            )
            pairs = tuple(
                (key, None if server is None else server.tree)
                for key, server in keepers.servers.items()
            )
            found[tree] = Read(
                fresh, chunks, pairs, seen_of(tree, keepers), own, keepers.in_memory
            )
        return found

    def _keep_end(
        self, tree: Path, *, refreshed: bool = False, left: bool = False
    ) -> None:
        """Keep what the last refresh of *tree* by the window came to.

        *refreshed* and *left* are those of ``freshness()``. Neither is for a
        refresh that failed, and for a tree that the window forgets.
        """
        for trees, holds in ((self._refreshed, refreshed), (self._left, left)):
            (trees.add if holds else trees.discard)(tree)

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
                own=self._own.get(tree, False),
            )

    def _row(
        self, tree: Path, fresh: Fresh, *, kept: bool, open_now: bool, own: bool
    ) -> None:
        name = tree.name or str(tree)
        with (
            ui.row()
            .classes("w-full items-center gap-x-4 gap-y-2 px-5 py-4")
            .mark("tree-row")
        ):
            with ui.column().classes("grow gap-0 min-w-0 ish-tree-main"):
                with ui.row().classes("items-center no-wrap gap-2 min-w-0"):
                    if open_now:
                        ui.label(name).classes("ish-tree-name ish-line")
                        ui.label("open").classes("ish-pill ish-open text-sm")
                    else:
                        # A button, so the keyboard reaches it.
                        opener = ui.button(
                            name, on_click=lambda t=tree: self.home.open_tree(t)
                        ).props("flat dense no-caps")
                        labelled(opener, f"Open {name}").classes("ish-tree-name").mark(
                            "recent-tree"
                        )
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
            # The actions stay together, so a narrow row wraps them as one.
            with ui.row().classes("items-center no-wrap gap-2 shrink-0"):
                # A folder that is gone has nothing to keep current.
                if not fresh.gone:
                    switch = ui.switch(
                        "Keep current",
                        value=kept,
                        on_change=lambda e, t=tree: self.keep(t, e.value),
                    )
                    labelled(switch, f"Keep {name} current").classes("shrink-0").mark(
                        "keep"
                    )
                if not open_now and not fresh.gone:
                    button = ui.button(
                        "Open", on_click=lambda t=tree: self.home.open_tree(t)
                    ).props("no-caps outline dense")
                    labelled(button, f"Open the tree {name}").classes(
                        "shrink-0 ish-local"
                    ).mark("open-button")
                more = ui.button(icon="more_horiz").props("flat dense round")
                with (
                    labelled(more, f"More for {name}").tooltip("More").mark("tree-menu")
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
                        ui.menu_item(
                            "Remove from the list",
                            on_click=lambda t=tree: self.remove_tree(t),
                        ).mark("tree-forget")
                        if own:
                            ui.menu_item(
                                "Delete the index...",
                                on_click=lambda t=tree: self.ask_delete(t),
                            ).mark("tree-delete")

    def _say(self, text: str, **options: Any) -> None:
        """Show *text* as a notice that no redraw of a row can cancel.

        The click that starts a remove or a delete comes from an element
        of a row, a menu, or a dialog, and a tick draws the row again, or
        a dialog closes, before the handler runs. A notice made in the
        slot of a deleted element raises, so make it in an element that
        stays.
        """
        with self._dialogs:
            ui.notify(text, **options)

    @anchored
    async def remove_tree(self, tree: Path) -> None:
        """Take *tree* from the list of trees, and leave its index and its folder.

        The tree that is open stays in the rows, marked open, until the
        person opens another tree: the window never switches trees
        unasked. A tree that ``watch_trees`` names would come back at
        the next read, so it stops being kept current first. When that
        fails, say so and leave the row. A server that a shell started
        keeps the row in the list for as long as it runs. End a Refresh of
        the tree that waits for another program.
        """
        name = tree.name or str(tree)
        watched = tree in set(self.service.served)
        if watched:
            if not await self.service.change_served(remove=[str(tree)]):
                self._say(
                    f"{name} stays in the list: ish could not stop keeping it current.",
                    type="warning",
                    multi_line=True,
                )
                return
        if tree != self.home.session.path:
            await self.stop_refresh(tree)
        self.home.forget_tree(tree)
        shown = any(k.tree == tree and k.status is not None for k in self.service.kept)
        if not shown:
            self._listed = [t for t in self._listed if t != tree]
            self._reads.pop(tree, None)
            self._fresh.pop(tree, None)
            self._keep_end(tree)
        self.render_rows()
        if shown:
            self._say(
                f"ish daemon keeps {name} until it reads its list again. Open Trees "
                "again after that, and the row is gone."
                if watched
                else f"{name} stays in the list while ish daemon keeps it. "
                "Stop the daemon to remove the row."
            )
        elif tree == self.home.session.path:
            self._say(f"{name} stays open until you open another tree.")
        else:
            self._say(f"Removed {name} from the list.")

    @anchored
    async def ask_delete(self, tree: Path) -> None:
        """Ask whether to delete the index of *tree*, in a dialog.

        The dialog names the tree and the chunks of its own index, and
        says that the index of a tree below it stays. It names the folder
        that *tree* leads to now, and the delete refuses when the path
        leads elsewhere at the click. An index that cannot be counted
        can still go.
        """
        shown = tree.resolve()
        loop = asyncio.get_running_loop()
        try:
            chunks = await self.home.indexer.submit(
                loop, self.home.session.index_chunks, tree
            )
            counted = f"{chunks:,} chunks"
        except Exception as exc:
            counted = f"Cannot count the chunks of this index: {exc}"
        name = tree.name or str(tree)
        taken = False
        with (
            self._dialogs,
            ui.dialog()
            .props('aria-label="Delete an index"')
            .mark("index-dialog") as dialog,
            ui.card().classes("w-96"),
        ):
            ui.label(f"Delete the index of {name}?").classes("text-lg")
            ui.label(str(shown)).classes("font-mono text-sm ish-muted ish-wrap")
            ui.label(counted).classes("text-sm ish-wrap")
            ui.label(
                "The files of the tree stay. The index of a tree below it stays. "
                "Build the index again to search it."
            ).classes("ish-muted text-sm ish-wrap")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props(
                    "flat no-caps autofocus"
                ).mark("index-cancel")

                async def chosen() -> None:
                    # One click deletes once. A second click finds no index.
                    nonlocal taken
                    if taken:
                        return
                    taken = True
                    dialog.close()
                    await self.delete_index(tree, shown=shown)

                ui.button("Delete", on_click=chosen).props("no-caps").classes(
                    "ish-danger"
                ).mark("index-confirm")
        dialog.on("hide", dialog.delete)
        dialog.open()

    def _kept_text(self, tree: Path, session: Any) -> str | None:
        """Return why a server keeps the index of *tree* from going, or None."""
        name = tree.name or str(tree)
        if tree in set(self.service.served):
            return KEPT.format(name=name)
        server = session.kept_by(leaving=True)
        if server is None:
            return None
        if server.left:
            return (
                f"ish daemon runs for {server.tree} and would build the index of "
                f"{name} again. Stop the daemon first."
            )
        if server.tree == tree:
            return (
                f"ish daemon keeps {name} current and would build its index again. "
                "Stop the daemon first. When you turned off Keep current just now, "
                f"try again in {LIST_SECONDS:.0f} s."
            )
        return (
            f"ish daemon keeps {server.tree} current, which holds {name}. "
            "Stop the daemon first."
        )

    @anchored
    async def delete_index(self, tree: Path, *, shown: Path | None = None) -> None:
        """Delete the index of *tree* alone, and show the tree as having none.

        *shown* is the folder the dialog named. Refuse when *tree* leads
        elsewhere now. Hold the lock of a switch for the whole delete, so
        no switch replaces the open session between the checks and the
        delete. Decide inside the lock whether the tree is open, and use
        that one session. Refuse while a server keeps the tree, because
        it would build the index again. Stop the refresh of the tree
        first, then close the stores, so nothing builds the index again
        on its own. Say each failure.
        """
        home = self.home
        loop = asyncio.get_running_loop()
        name = tree.name or str(tree)
        expected = shown if shown is not None else tree.resolve()
        before = home.status.text
        working = f"Deleting the index of {name}..."
        home.status.set_text(working)
        try:
            async with home.switching:
                await self._delete_locked(tree, expected, loop)
        except Exception as exc:
            self._say(
                f"Cannot delete the index of {name}: {exc}",
                type="negative",
                multi_line=True,
            )
        finally:
            self._put_back(tree, working, before)

    async def _delete_locked(
        self, tree: Path, expected: Path, loop: asyncio.AbstractEventLoop
    ) -> None:
        """Delete the index of *tree* while the lock of a switch is held."""
        home = self.home
        name = tree.name or str(tree)
        if tree.resolve() != expected:
            raise LookupError(f"{tree} leads to another folder now. Nothing went.")
        is_open = tree == home.session.path
        held = home.session if is_open else None

        def kept() -> str | None:
            session = held or self._open_session(tree)
            try:
                return self._kept_text(tree, session)
            finally:
                if held is None:
                    session.close()

        def forget() -> None:
            session = held or self._open_session(tree)
            try:
                # Never delete the index of a tree the person did not confirm.
                if session.path.resolve() != expected:
                    raise LookupError(f"The window no longer reads {tree}.")
                session.forget_own()
            finally:
                if held is None:
                    session.close()

        try:
            why = await home.indexer.submit(loop, kept)
            if why is None:
                await self.stop_refresh(tree)
                await home.indexer.submit(loop, forget)
                self._keep_end(tree)
                self._say(f"Deleted the index of {name}.")
            else:
                self._say(why, type="warning", multi_line=True)
        except Exception as exc:
            self._say(
                f"Cannot delete the index of {name}: {exc}",
                type="negative",
                multi_line=True,
            )
        # Show what the tree holds now, and start the refresh again when
        # the delete stopped it.
        if is_open:
            await home.show_tree_again()
        else:
            await self._read_again([tree])

    def _open_status(self) -> None:
        """Add what the index of the open tree holds, and who keeps it current."""
        status, keepers = self._status, self._keepers
        if not status or keepers is None:
            return
        with ui.column().classes("gap-0 pt-1 min-w-0").mark("tree"):
            held = f"{status['chunks']} chunks in {status['files']} files"
            if not self._own.get(self.home.session.path, True):
                held += ", from the indexes of other trees"
            ui.label(held).classes("text-sm")
            languages = status.get("languages") or {}
            if languages:
                ui.label(
                    "  ".join(f"{name} {count}" for name, count in languages.items())
                ).classes("ish-muted text-sm")
            if not keepers.unkept:
                ui.label("ish-daemon keeps this index current.").classes(
                    "ish-muted text-sm"
                )
            elif keepers.kept:
                ui.label(
                    f"ish-daemon keeps {len(keepers.kept)} of "
                    f"{len(keepers.servers)} indexes current."
                ).classes("ish-muted text-sm")
            if status.get("missing"):
                ui.label(str(status["missing"])).classes("ish-muted text-sm ish-wrap")

    @anchored
    async def keep(self, tree: Path, on: bool) -> None:
        """Keep *tree* current with ish daemon, or stop keeping it."""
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
        each of them. A refresh that waits for another program gives the
        same step again each second. Show it once, so the status line stays
        free for what the person does meanwhile.
        """

        def shown(step: Progress) -> None:
            fresh = from_progress(step)
            if self._building.get(tree) != fresh:
                self._steps[tree] = f"{step}..."
                self.home.status.set_text(self._steps[tree])
                self._building[tree] = fresh

        def report(step: Progress) -> None:
            loop.call_soon_threadsafe(shown, step)

        return report

    @anchored
    async def build_index(self, tree: Path) -> None:
        """Build or refresh the index of *tree*, as the Refresh of the window does.

        The open tree goes through its own session. Another tree opens a
        session of its own for the run, and closes it after. When another
        program refreshes the index now, wait for it on a thread of its
        own, so no other call of the window waits.
        """
        home = self.home
        if tree == home.session.path:
            await self.refresh()
            return
        if tree in self._indexing:
            home.status.set_text(REFRESHING_NOW)
            return
        loop = asyncio.get_running_loop()
        report = self._progress(loop, tree)

        def run() -> int | None:
            session = self._open_session(tree)
            try:
                return session.index(report, wait=False)
            except StoreBusy:
                return None
            finally:
                session.close()

        self._indexing.add(tree)
        try:
            chunks = await home.indexer.submit(loop, run)
            if chunks is None:
                chunks = await self._index_later(tree, report)
            if chunks is None:
                return
        except NOT_OURS as exc:
            self._keep_end(tree, left=isinstance(exc, IndexLeft))
            home.status.set_text(str(exc))
        except Exception as exc:
            self._keep_end(tree)
            home.status.set_text(f"Error building the index of {tree.name}: {exc}")
        else:
            self._keep_end(tree, refreshed=True)
            home.status.set_text("Ready")
            if chunks:
                home.remember_tree(tree)
        finally:
            self._indexing.discard(tree)
            self._building.pop(tree, None)
            self._redraw(tree)
        await self._read_again([tree])

    async def _index_later(
        self, tree: Path, report: Callable[[Progress], None]
    ) -> int | None:
        """Refresh the index of *tree* once the other program ends.

        Return the chunks it holds, or None when ``stop_refresh()`` ended
        the wait. Raise the error of a refresh that failed.
        """
        loop = asyncio.get_running_loop()
        session = await self.home.indexer.submit(loop, self._open_session, tree)
        held: list[int] = []
        failed: list[Exception] = []
        refresher = Refresher(session, build=True)
        work = refresher.work(
            on_step=report,
            on_ready=lambda _reach: held.append(session.held()),
            on_error=failed.append,
        )

        def run() -> None:
            try:
                work()
            finally:
                session.close()

        ended = asyncio.Event()
        self._behind[tree] = (refresher, ended)
        try:
            await in_thread(loop, run, name="ish-gui-wait")
        finally:
            del self._behind[tree]
            ended.set()
        if failed:
            raise failed[0]
        return held[0] if held else None

    def refresh_behind(self, *, build: bool = False) -> Callable[[], None]:
        """Mark the refresh of the open tree now, and return what starts it.

        The window marks the refresh before it reads what the index
        holds, so a question or a Refresh during that read finds the
        mark, and starts the refresh after the read. From the mark on, a
        question of Chat reads what is stored, and its reply says that
        the refresh runs, or why it failed. The status line and the pill
        show each step, as for Refresh. A refresh that showed a step
        shows the results and the status again at its end. It builds no
        index for a tree with none.

        A Refresh that a person asked for and that waits for another
        program runs here with *build*. It builds the index when that
        program took it away, and ends as ``refresh()`` does.
        """
        home = self.home
        session, loop = home.session, asyncio.get_running_loop()
        # The refresh draws in the page when it ends, wherever the window
        # started it from.
        layout = ui.context.client.layout
        path = session.path
        report = self._progress(loop, path)
        stepped: list[Progress] = []
        held: list[int] = []
        failed: list[Exception] = []
        model: list[Exception] = []
        reached: list[Reach] = []

        def step(progress: Progress) -> None:
            stepped.append(progress)
            report(progress)

        def ready(reach: Reach) -> None:
            reached.append(reach)
            if build:
                held.append(session.held())

        refresher = Refresher(session, build=build)
        work = refresher.work(
            on_step=step,
            on_ready=ready,
            on_error=failed.append,
            on_model_error=model.append,
        )
        ended = asyncio.Event()
        self._behind[path] = (refresher, ended)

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
                # A build raises what the refresh of a read puts in the reach.
                left = bool(failed) and isinstance(failed[0], NOT_OURS)
                if left:
                    reached.append(await home.indexer.submit(loop, session.reach))
                elif failed:
                    self._keep_end(path)
                    home.status.set_text(refresh_failed(failed[0]))
                    return
                unread = bool(failed) and isinstance(failed[0], StoreUnreadable)
                left = left or reached[0].left is not None
                fresh = reached[0].freshness
                current = fresh is None or fresh.state is State.CURRENT
                self._keep_end(
                    path, refreshed=current and not left, left=left and not unread
                )
                left = left or reached[0].aged is not None
                if left:
                    # The index is not up to date. The note says why.
                    home.note = reached[0].notice
                if build and not left:
                    await self._show_indexed(path, held[0])
                elif stepped or left:
                    asked = self._asked
                    await home.search_again()
                    await self.show_tree_status()
                    # Another program can repair an index during the refresh.
                    # Read the note after the status, which a tick compares.
                    note = await self._note(joined(reached[0].left, reached[0].aged))
                    if session is not home.session or asked != self._asked:
                        # A newer Refresh, or another tree, shows its own end.
                        return
                    if note != home.note:
                        home.note = note
                        await home.search_again()
                elif self._status and self._keepers is not None:
                    self._show_open(self._keepers)
                if unread:
                    # No search reads this index, so no count shows the note.
                    home.status.set_text(str(failed[0]))
                if model:
                    home.status.set_text(model_failed(model[0]))

        def start() -> None:
            background_tasks.create(run(), name="ish-gui-refresh")

        return start

    async def stop_refresh(self, tree: Path | None = None) -> None:
        """End the refresh behind the window of a tree, and wait for its end.

        *tree* is the open tree when it is None. The refresh ends at its
        next step, and a wait for another program ends at once.

        The window calls this before it closes the session of a tree it
        leaves, so the refresh writes nothing to a closed store, and the
        refresh of the next tree does not wait behind it. The status line
        says so while it waits. The refresh stays the one of the open
        tree until it ends.
        """
        path = self.home.session.path if tree is None else tree
        behind = self._behind.get(path)
        if behind is None:
            return
        refresher, ended = behind
        refresher.stop()
        before = self.home.status.text
        stopping = f"Stopping the refresh of {path.name}..."
        if not ended.is_set():
            self.home.status.set_text(stopping)
        await ended.wait()
        if self._behind.get(path) is behind:
            del self._behind[path]
        self._put_back(path, stopping, before)

    def _put_back(self, tree: Path, shown: str, before: str) -> None:
        """Show *before* in the status line again when it still says *shown*.

        *before* can be a step of the refresh of *tree*. When that refresh
        ended meanwhile, the step is not true, so say what the end of a
        refresh says.
        """
        if self.home.status.text != shown:
            return
        ended = before == self._steps.get(tree) and tree not in self._behind
        self.home.status.set_text("Ready" if ended else before)

    @anchored
    async def refresh(self) -> None:
        """Bring the index of the open tree up to date again, and show what it holds.

        The index of a server is the server's to refresh, so on the
        server this reads its status again and changes nothing. A
        refresh that the window started runs already, so say so and
        start no second one. When another program refreshes the index now,
        wait for it behind the window, as the refresh of an opened tree
        does. The window can then open another tree, which ends the wait.
        """
        home = self.home
        if not home.remote_on and home.session.refreshing:
            home.status.set_text(REFRESHING_NOW)
            return
        self._asked += 1
        if not home.remote_on:
            loop = asyncio.get_running_loop()
            session, path = home.session, home.session.path
            index = functools.partial(
                session.index, self._progress(loop, path), wait=False
            )
            try:
                chunks = await home.indexer.submit(loop, index)
            except StoreBusy:
                self.refresh_behind(build=True)()
                return
            except NOT_OURS as exc:
                self._keep_end(path, left=isinstance(exc, IndexLeft))
                home.status.set_text(str(exc))
                chunks = None
            except Exception as exc:
                self._keep_end(path)
                home.status.set_text(f"Error building the index: {exc}")
                return
            finally:
                self._building.pop(path, None)
                self._redraw(path)
            if chunks is None:
                await self.show_tree_status()
                return
            await self._show_indexed(path, chunks)
            return
        await self.show_tree_status()

    async def _show_indexed(self, path: Path, chunks: int) -> None:
        """Show the open tree at *path* after a Refresh, which left *chunks* in it."""
        home = self.home
        self._keep_end(path, refreshed=True)
        if chunks:
            home.remember_tree(path)
        home.note = await self._note()
        home.status.set_text("Ready")
        await home.search_again()
        await self.show_tree_status()

    async def _note(self, left: str | None = None) -> str | None:
        """Return what each search of the open tree leaves out, or None.

        *left* says why the index is not up to date after a refresh.
        """
        home, loop = self.home, asyncio.get_running_loop()
        reach = await home.indexer.submit(loop, home.session.reach)
        left_out = await home.indexer.submit(loop, home.session.left_out)
        return joined(reach.gaps, left, left_out)

    async def show_tree_status(self) -> None:
        """Show what the index holds, and who keeps it current.

        On the server, show the status the server writes of its tree. An index
        that this ish cannot read has no status, so say that in its place, also
        where the index of a source answers.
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
            home.show_fresh(Fresh(doctor.INFO, ON_THE_SERVER, text))
            return
        self.server_status.clear()
        # Take the stamp first, so a change during the read is not missed.
        stamp = await home.indexer.submit(loop, home.session.index_stamp)
        unread = None
        try:
            status = await home.indexer.submit(loop, home.session.status)
            reach = await home.indexer.submit(loop, home.session.reach)
        except StoreUnreadable as exc:
            unread, own = Unread(stamp, str(exc), answers=False), True
        else:
            own = reach.own_unread
            if reach.unread is not None:
                unread = Unread(stamp, reach.unread, answers=True)
        self._unread = unread
        # A row also offers to delete an index that nobody here can read.
        self._own[home.session.path] = await home.indexer.submit(
            loop, home.session.has_own_index
        )
        if unread is not None and own:
            # A tick shows a tree again only with a status, or a new stamp.
            self._status, fresh = {}, unreadable(unread.why)
            self._set_fresh(home.session.path, fresh)
            home.show_fresh(self._building.get(home.session.path, fresh))
            return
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
            own=self._own.get(path, True),
            refreshed=path in self._refreshed,
            left=path in self._left,
        )
        self._set_fresh(path, fresh)
        home.show_fresh(self._building.get(path, fresh))

    # ------------------------------------------------------------------
    # Sign-in
    # ------------------------------------------------------------------

    def _server_chosen(self, event: Any) -> None:
        """Take the server that the person chose on the card."""
        if event.value:
            self.home.choose_server(event.value)

    async def show_server(self) -> None:
        """Say in the Trees view whether this machine is signed in to the server."""
        settings = self.home.server_settings
        self.server_buttons.set_visibility(bool(settings.remote))
        if not settings.remote:
            self.server_state.set_text(
                "Several servers are set. Choose one."
                if self.home.servers
                else "No server is set. Name one with remote in Settings."
            )
            return
        if settings.remote in self.server_choice.options:
            self.server_choice.set_value(settings.remote)
        loop = asyncio.get_running_loop()

        def read() -> tuple[str, Any]:
            return name_of_server(settings), self._make_login(settings).signed_in()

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
        settings = home.server_settings

        def ask() -> tuple[Any, list[str], str]:
            desk = self._make_login(settings)
            return desk, desk.methods(), desk.password_problem()

        try:
            desk, methods, problem = await home.lister.submit(loop, ask)
        except Exception as exc:
            said.set_text(f"Cannot reach the server: {exc}")
            return
        title.set_text(f"Sign in to {signs_in_at(settings)}")
        if not methods:
            named = named_servers.name_of(settings.remote, settings.remotes)
            variable = named_servers.token_variable(MCP_TOKEN_ENV_VAR, named)
            said.set_text(
                f"{name_of_server(settings)} offers no "
                f"sign-in. Ask its operator for a token, and set {variable}."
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
            ui.notify(f"Signed in to {name_of_server(settings)} as {signed.user}.")
            background_tasks.create(self.show_server())
            home.forget_remote()
            home.set_remote(True, server=settings.remote)

        go.on_click(submit)
        password.on("keydown.enter", submit)

    async def sign_out(self) -> None:
        """Delete the login token of the server, and read this machine again."""
        home = self.home
        loop = asyncio.get_running_loop()
        settings = home.server_settings

        def out() -> tuple[str, bool]:
            return name_of_server(settings), self._make_login(settings).sign_out()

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

    @anchored
    async def _open_typed(self) -> None:
        """Open the tree whose path the person typed."""
        typed = (self.tree_path.value or "").strip()
        if typed:
            self.add_dialog.close()
            await self.home.open_tree(Path(typed))

    @anchored
    async def browse(self) -> None:
        """Choose a tree with the folder picker of the system, and open it."""
        chosen = await self._choose_folder(self.home.session.path)
        if chosen is not None:
            self.add_dialog.close()
            await self.home.open_tree(chosen)

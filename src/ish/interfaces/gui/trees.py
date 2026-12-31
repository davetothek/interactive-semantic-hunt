"""The Trees view of the window: the trees of this machine, the server, and the cards.

Three cards sit at the top: the daemon, the embedder, and the health
of ish. Below them, each tree of this machine shows how fresh its index
is, and whether ish watches it. A last row signs this machine in to the
server that ``remote`` names.

When the window opens a tree, the index of the tree refreshes on a
thread, through the ``Refresher`` that the picker and the chats use. The
status line and the pill show each step, as for Refresh. A Refresh that
finds the index in use by another program waits on such a thread too.

The window asks the daemon for the state of each index on every tick, Trees
shown or not, so the pill of the status line follows a refresh of the
daemon. That call is no use of an index, so an open window starts no refresh.
A tick opens a session of a tree only after a round of the daemon that changed
what the index holds, or after another program wrote or deleted the index.
"""

import asyncio
import functools
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui

from ish import bootstrap
from ish.application import named_servers
from ish.application.division import IndexLeft
from ish.application.freshness import Heard
from ish.application.ports.vector_store import StoreBusy, StoreUnreadable
from ish.application.progress import Progress
from ish.interfaces import doctor
from ish.interfaces.conversation import model_failed, refresh_failed
from ish.interfaces.format import cut_left
from ish.interfaces.gui.daemon import DaemonCard
from ish.interfaces.gui.health import HealthCard
from ish.interfaces.gui.home import Home, labelled, tilde
from ish.interfaces.gui.keys import tip
from ish.interfaces.gui.pill import (
    UNREAD,
    Pill,
    Read,
    draw,
    from_progress,
    is_outdated,
    pill_of,
    rounds_of,
)
from ish.interfaces.places import listed, short_path
from ish.interfaces.python.session import Reach, joined
from ish.interfaces.refresher import Refresher
from ish.interfaces.vocabulary import (
    name_of_server,
    sentence,
    side_words,
    signs_in_at,
)
from ish.interfaces.worker import DaemonWorker, in_thread
from ish.paths import folder_gone
from ish.settings import MCP_TOKEN_ENV_VAR, config_stamp

# How often the window asks the daemon what it does. The answer is short, so a tick
# runs while any view shows.
TICK_SECONDS = 2.0

# What Refresh says while the refresh that the window started runs.
REFRESHING_NOW = "The index of this tree refreshes now."

# The cells of a path in a row: the end of the path, with its tree name.
PATH_CELLS = 64

# What the pill says while the views read a server. The place beside it
# names the server.
ON_THE_SERVER = "On the server"

# What a refresh raises for an index that this ish must not write. That is no
# failure, and the text says all.
NOT_OURS = (IndexLeft, StoreUnreadable)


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
        self.daemon = DaemonCard(
            home,
            service_manager=service_manager,
            choose_folder=choose_folder,
            build_index=self.build_index,
        )
        self.health = HealthCard(home, checks=checks, repair=repair)
        # The refresh of the open tree when the window opens it, on a
        # thread of its own, so a read of the status never waits for it.
        self._refresher = DaemonWorker("ish-gui-refresh")
        # The refresh of a tree that the window follows, and the event of its
        # end: the one of the open tree, and each Refresh of another tree.
        self._behind: dict[Path, tuple[Refresher, asyncio.Event]] = {}
        # How often a person asked for a Refresh of the open tree.
        self._asked = 0
        # The trees whose Refresh runs, or waits in its row, so a second click
        # starts no second one.
        self._indexing: set[Path] = set()
        # The trees of this machine are read on a thread of their own,
        # because each opens its index.
        self._reader = DaemonWorker("ish-gui-trees")
        # What the index of the open tree holds, or empty before its first read.
        self._status: dict[str, Any] = {}
        # What the open tree shows of the indexes that this ish cannot read, or
        # None while it reads each of them.
        self._unread: Unread | None = None
        # The step of each tree whose index run the window shows.
        self._building: dict[Path, Pill] = {}
        # The last step of each tree that the status line showed.
        self._steps: dict[Path, str] = {}
        # What the last read of each tree found.
        self._reads: dict[Path, Read] = {}
        # The trees the rows show, in their order, and the box of each row.
        self._listed: list[Path] = []
        self._boxes: dict[Path, Any] = {}
        # What each row shows, so a tick draws only a row that changed.
        self._drawn: dict[Path, tuple[Pill, bool, bool]] = {}
        # The label of the detail in each row that shows one.
        self._details: dict[Path, ui.label] = {}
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
            with ui.row().classes("w-full gap-4 items-stretch ish-cards"):
                self.daemon.build()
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
        """Ask the daemon what it does, and show each tree that changed.

        Open a session only for a tree whose last round changed its index, for one
        whose index another program wrote or deleted, and for one whose folder is
        back. While Trees shows, read the list of trees and the service of the login
        again too.
        """
        home = self.home
        loop = asyncio.get_running_loop()
        await self.daemon.ask()
        heard, path = self.daemon.heard, home.session.path
        others = self._others()

        def look() -> tuple[set[Path], set[Path]]:
            stamp = self._stamp()
            written = {t for t in (path, *others) if self._was_written(t, heard, stamp)}
            return {t for t in others if not folder_gone(t)}, written

        there, written = await self._reader.submit(loop, look)
        if self._unread is not None:
            await self._look_again(self._unread)
        again: list[Path] = []
        for tree in others:
            read = self._reads.get(tree)
            if tree not in there:
                self._reads[tree] = replace(read or Read(), gone=True)
            elif read is None or read.gone:
                again.append(tree)
            elif read.unread is None and (
                tree in written or is_outdated(tree, read, heard)
            ):
                # A tree that nobody can read waits for the next show of Trees.
                again.append(tree)
        opened = self._reads.get(path)
        if (
            opened is not None
            and self._status
            and not home.remote_on
            and not self._rereading
            and (path in written or is_outdated(path, opened, heard))
        ):
            self._rereading = True
            background_tasks.create(self._reread_open())
        for tree in self._boxes:
            self._show(tree)
        if again:
            await self._read_again(again)
        if home.tabs.value == "trees":
            await self.daemon.show()

    def _was_written(
        self, tree: Path, heard: Heard | None, stamp: frozenset[str]
    ) -> bool:
        """Return whether something beside the daemon changed the index of *tree*.

        Another program can write the index, and a person can edit the config of a
        tree around a submodule. Compare the last read with *stamp*, that of the
        catalog now, with those config files, and with the files beside the index.
        Open no index. A check that *heard* knows is a round of the daemon.
        """
        read, session = self._reads.get(tree), self.home.session
        if read is None:
            return False
        indexes = bootstrap.catalog(session.settings)
        if stamp != read.stamp:
            # An index appeared or went. A tree can read that of a tree around it.
            return True
        if any(config_stamp(outer) != then for outer, then in read.outer.items()):
            return True
        rounds = rounds_of(tree, read, heard)
        return any(
            (indexes.checked(indexes.path_for(index)) or 0.0)
            > max(checked or 0.0, rounds.get(index, 0.0))
            for index, checked in read.checks.items()
        )

    def _stamp(self) -> frozenset[str]:
        """Return what changes when an index of this machine appears or goes."""
        return bootstrap.catalog(self.home.session.settings).stamp()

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
        heard = self.daemon.heard
        found = await self._reader.submit(loop, self._read_trees, trees, heard)
        self._reads.update(found)
        for tree in trees:
            self._show(tree)

    # ------------------------------------------------------------------
    # The trees of this machine
    # ------------------------------------------------------------------

    def _others(self) -> list[Path]:
        path = self.home.session.path
        return [t for t in self._listed if t != path]

    async def show_trees(self) -> None:
        """Read how fresh each tree of this machine is, and show each one."""
        await self.daemon.ask()
        await self.daemon.show()
        home = self.home
        self._listed = listed(
            [str(home.session.path), *home.trees],
            self.daemon.watched,
        )
        self.render_rows()
        await self._read_again(self._others())

    def _read_trees(
        self, trees: Sequence[Path], heard: Heard | None
    ) -> dict[Path, Read]:
        """Return what the index of each of *trees* holds, read and closed again.

        Open no session for a tree whose folder is gone. A session of
        such a path reads as a tree with no index. Ask the catalog for
        each tree whether its index file is there, so a row offers to
        delete an index whose folder is gone or whose file is damaged.
        """
        found: dict[Path, Read] = {}
        # Take the stamp first, so a change during the read is not missed.
        stamp = self._stamp()
        for tree in trees:
            own = self.home.session.index_exists(tree)
            if folder_gone(tree):
                found[tree] = Read(own=own, gone=True)
                continue
            try:
                session = self._open_session(tree)
                try:
                    outer = session.outer_configs()
                    chunks, checks = session.held(), session.checks()
                    reach = session.reach()
                finally:
                    session.close()
            except Exception as exc:
                found[tree] = Read(own=own, unread=str(exc))
                continue
            if reach.unread is not None and reach.own_unread:
                # The count is that of a source beside the tree.
                found[tree] = Read(own=own, unread=reach.unread)
                continue
            read = Read(
                chunks,
                checks,
                stamp=stamp,
                outer=outer,
                own=own,
                missing=reach.missing or "",
            )
            found[tree] = replace(read, rounds=rounds_of(tree, read, heard))
        return found

    def _heard_of(self, tree: Path) -> Heard | None:
        """Return what the daemon said last of *tree*.

        The session of the open tree hears it too, and knows of a refresh that no
        daemon did.
        """
        heard = self.daemon.heard
        session = self.home.session
        own = session.heard if tree == session.path else None
        if own is None:
            return heard
        newest = own if heard is None or own.at > heard.at else heard
        return replace(newest, missed=own.missed)

    def _shown(self, tree: Path) -> Pill:
        """Return what the row of *tree* shows: a run of the window, else the read."""
        if tree in self._building:
            return self._building[tree]
        read = self._reads.get(tree)
        if read is None:
            return UNREAD
        return pill_of(
            tree,
            read,
            self._heard_of(tree),
            now=time.time(),
            interval=self.home.session.settings.refresh_seconds,
        )

    def _show(self, tree: Path) -> None:
        """Draw the row of *tree* again when what it shows changed.

        The age in the detail changes with each tick, so write such a text into its
        label. A new row closes the menu that a person opened. The status line shows
        the pill of the open tree, unless the views read the server.
        """
        row, drawn = self._row_of(tree), self._drawn.get(tree)
        if drawn != row:
            detail, label = row[0].detail, self._details.get(tree)
            if (
                drawn is not None
                and label is not None
                and detail
                and (replace(drawn[0], detail=detail), *drawn[1:]) == row
            ):
                self._drawn[tree] = row
                label.set_text(tilde(detail))
            else:
                self._draw_row(tree)
        if tree == self.home.session.path and not self.home.remote_on:
            self.home.show_fresh(self._shown(tree))
            self.home.show_indexing()

    def running(self, tree: Path) -> Pill | None:
        """Return the step of the index run of *tree*, or None when none runs."""
        return self._building.get(tree)

    def _row_of(self, tree: Path) -> tuple[Pill, bool, bool]:
        """Return the pill of *tree*, and whether ish watches and indexes it."""
        read = self._reads.get(tree)
        own = read is not None and read.own
        return self._shown(tree), tree in self.daemon.watched, own

    def render_rows(self) -> None:
        """Show one row for each tree: its name, its pill, and its switch."""
        path = self.home.session.path
        trees = listed([str(path), *self.home.trees], self._listed)
        self.count.set_text(f"{len(trees)} tree{'' if len(trees) == 1 else 's'}")
        self.rows.clear()
        self._boxes = {}
        self._drawn = {}
        self._details = {}
        with self.rows:
            for tree in trees:
                self._boxes[tree] = ui.column().classes("w-full gap-0 ish-tree-row")
                self._draw_row(tree)

    def _draw_row(self, tree: Path) -> None:
        """Draw the row of *tree* again in its box, and leave every other row."""
        box = self._boxes.get(tree)
        if box is None:
            return
        row = self._drawn[tree] = self._row_of(tree)
        self._details.pop(tree, None)
        box.clear()
        with box:
            self._row(tree, *row)

    def _row(self, tree: Path, shown: Pill, watched: bool, own: bool) -> None:
        open_now = tree == self.home.session.path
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
                draw(shown)
                if shown.share is not None:
                    # The theme colors the bar and its track from roles.
                    ui.linear_progress(
                        value=shown.share, show_value=False, size="6px"
                    ).props("rounded").classes("ish-progress").mark("progress")
                if shown.detail and (not shown.missing or shown.level == doctor.FAIL):
                    self._details[tree] = (
                        ui.label(tilde(shown.detail))
                        .classes("ish-muted text-sm ish-wrap")
                        .mark("fresh-detail")
                    )
                if shown.missing:
                    ui.button(
                        "Build the index", on_click=lambda t=tree: self.build_index(t)
                    ).props("no-caps outline dense").classes("ish-local").mark(
                        "build-index"
                    )
            # The actions stay together, so a narrow row wraps them as one.
            with ui.row().classes(
                "items-center no-wrap gap-2 shrink-0 ish-tree-actions"
            ):
                # A folder that is gone has nothing to watch.
                if not shown.gone:
                    switch = ui.switch(
                        "Watch",
                        value=watched,
                        on_change=lambda e, t=tree: self.watch(t, e.value),
                    )
                    labelled(switch, f"Watch {name}").classes("shrink-0").mark("watch")
                if not open_now and not shown.gone:
                    button = ui.button(
                        "Open", on_click=lambda t=tree: self.home.open_tree(t)
                    ).props("no-caps outline dense")
                    labelled(button, f"Open the tree {name}").classes(
                        "shrink-0 ish-local"
                    ).mark("open-button")
                ui.space()
                more = ui.button(icon="more_horiz").props("flat dense round")
                tip(more, "More", name=f"More for {name}")
                with more.mark("tree-menu"):
                    with ui.menu():
                        if not open_now and not shown.gone:
                            ui.menu_item(
                                "Open", on_click=lambda t=tree: self.home.open_tree(t)
                            ).mark("tree-open")
                        if not shown.gone:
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
        the next read, so ish stops watching it first. When that
        fails, say so and leave the row. End a Refresh of the tree that waits
        for another program.
        """
        name = tree.name or str(tree)
        if tree in self.daemon.watched:
            if not await self.daemon.change_watched(remove=[str(tree)]):
                self._say(
                    f"{name} stays in the list: ish could not stop watching it.",
                    type="warning",
                    multi_line=True,
                )
                return
        if tree != self.home.session.path:
            await self.stop_refresh(tree)
        self.home.forget_tree(tree)
        self._listed = [t for t in self._listed if t != tree]
        opened = tree == self.home.session.path
        if not opened:
            self._reads.pop(tree, None)
        self.render_rows()
        if opened:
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

    @anchored
    async def delete_index(self, tree: Path, *, shown: Path | None = None) -> None:
        """Delete the index of *tree* alone, and show the tree as having none.

        *shown* is the folder the dialog named. Refuse when *tree* leads
        elsewhere now. Hold the lock of a switch for the whole delete, so
        no switch replaces the open session between the checks and the
        delete. Decide inside the lock whether the tree is open, and use
        that one session. Stop the refresh of the tree first, then close the
        stores. The session refuses a watched tree and an index that another
        program holds, as ``ish --forget`` does. Say each failure.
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
            await self.stop_refresh(tree)
            await home.indexer.submit(loop, forget)
            self._say(f"Deleted the index of {name}.")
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
        """Add what the index of the open tree holds."""
        status = self._status
        if not status:
            return
        with ui.column().classes("gap-0 pt-1 min-w-0").mark("tree"):
            held = f"{status['chunks']} chunks in {status['files']} files"
            if not self._reads[self.home.session.path].own:
                held += ", from the indexes of other trees"
            ui.label(held).classes("text-sm")
            languages = status.get("languages") or {}
            if languages:
                ui.label(
                    "  ".join(f"{name} {count}" for name, count in languages.items())
                ).classes("ish-muted text-sm")
            if status.get("missing"):
                ui.label(str(status["missing"])).classes("ish-muted text-sm ish-wrap")

    @anchored
    async def watch(self, tree: Path, on: bool) -> None:
        """Let ish watch *tree*, or stop watching it."""
        if on:
            await self.daemon.change_watched(add=[str(tree)])
        else:
            await self.daemon.change_watched(remove=[str(tree)])
        # A change that failed leaves the switch of the row as the list says.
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
            shown_now = from_progress(step)
            if self._building.get(tree) != shown_now:
                self._steps[tree] = f"{step}..."
                self.home.status.set_text(self._steps[tree])
                self._building[tree] = shown_now
                if tree == self.home.session.path:
                    self.home.show_indexing()

        def report(step: Progress) -> None:
            loop.call_soon_threadsafe(shown, step)

        return report

    @anchored
    async def build_index(self, tree: Path) -> str:
        """Build or refresh the index of *tree*, as the Refresh of the window does.

        Return why the run did not end well, as the status line says it, or "".

        The open tree goes through its own session. Another tree opens a
        session of its own for the run, and closes it after. A run can take
        hours, and it can wait for another program. So follow it on a thread
        of its own, and no other call of the window waits.
        """
        home = self.home
        if tree == home.session.path:
            return await self.refresh()
        why = ""
        if tree in self._indexing:
            home.status.set_text(REFRESHING_NOW)
            return REFRESHING_NOW
        report = self._progress(asyncio.get_running_loop(), tree)
        self._indexing.add(tree)
        try:
            chunks = await self._follow(tree, report)
            if chunks is None:
                return why
        except NOT_OURS as exc:
            why = str(exc)
            home.status.set_text(why)
        except Exception as exc:
            why = f"Error building the index of {tree.name}: {exc}"
            home.status.set_text(why)
        else:
            home.status.set_text("Ready")
            if chunks:
                home.remember_tree(tree)
        finally:
            self._indexing.discard(tree)
            self._building.pop(tree, None)
            self._show(tree)
        # The daemon holds why it left an index as it is.
        await self.daemon.ask()
        await self._read_again([tree])
        return why

    async def _follow(
        self, tree: Path, report: Callable[[Progress], None]
    ) -> int | None:
        """Refresh the index of *tree*, which is not the open one, to its end.

        Return the chunks it holds, or None when ``stop_refresh()`` ended
        the following. Raise the error of a refresh that failed.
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
            await in_thread(loop, run, name="ish-gui-follow")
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
                self._show(path)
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
                    home.status.set_text(refresh_failed(failed[0]))
                    return
                unread = bool(failed) and isinstance(failed[0], StoreUnreadable)
                left = (
                    left or reached[0].left is not None or reached[0].aged is not None
                )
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
                else:
                    await self.show_tree_status()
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
    async def refresh(self) -> str:
        """Bring the index of the open tree up to date again, and show what it holds.

        Return why the refresh did not end well, as the status line says it, or "".

        The index of a server is the server's to refresh, so on the
        server this reads its status again and changes nothing. A
        refresh that the window started runs already, so say so and
        start no second one. When another program refreshes the index now,
        wait for it behind the window, as the refresh of an opened tree
        does. The window can open another tree meanwhile. That ends the
        following, and the daemon goes on with the refresh.
        """
        home = self.home
        runs = home.session.path in self._indexing or home.session.refreshing
        if not home.remote_on and runs:
            home.status.set_text(REFRESHING_NOW)
            return REFRESHING_NOW
        self._asked += 1
        why = ""
        if not home.remote_on:
            loop = asyncio.get_running_loop()
            session, path = home.session, home.session.path
            index = functools.partial(
                session.index, self._progress(loop, path), wait=False
            )
            following, ended = Refresher(session), asyncio.Event()
            self._behind[path] = (following, ended)
            self._indexing.add(path)
            try:
                chunks = await self._refresher.submit(loop, index)
            except StoreBusy:
                if not following.stopped:
                    self.refresh_behind(build=True)()
                return why
            except NOT_OURS as exc:
                chunks, why = None, str(exc)
            except Exception as exc:
                if not following.stopped:
                    why = f"Error building the index: {exc}"
                    home.status.set_text(why)
                return why
            finally:
                self._indexing.discard(path)
                self._building.pop(path, None)
                self._show(path)
                ended.set()
            if following.stopped:
                # The window left the tree as the refresh ended.
                return why
            if chunks is None:
                await self.daemon.ask()
                await self.show_tree_status()
                if session is home.session:
                    # Say it last. A search that began before can end in between.
                    home.status.set_text(why)
                return why
            await self._show_indexed(path, chunks)
            return why
        await self.show_tree_status()
        return why

    async def _show_indexed(self, path: Path, chunks: int) -> None:
        """Show the open tree at *path* after a Refresh, which left *chunks* in it."""
        home = self.home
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
        home.show_missing(str(reach.missing) if reach.empty else "")
        left_out = await home.indexer.submit(loop, home.session.left_out)
        return joined(reach.gaps, left, left_out)

    async def show_tree_status(self) -> None:
        """Show what the index holds, and how fresh it is.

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
            home.show_fresh(Pill(doctor.INFO, ON_THE_SERVER, text))
            return
        self.server_status.clear()
        session, heard = home.session, self.daemon.heard
        path = session.path
        # Take the stamp first, so a change during the read is not missed.
        stamp = await home.indexer.submit(loop, session.index_stamp)
        indexes = await home.indexer.submit(loop, self._stamp)
        unread = None
        try:
            outer = await home.indexer.submit(loop, session.outer_configs)
            status = await home.indexer.submit(loop, session.status)
            checks = await home.indexer.submit(loop, session.checks)
            reach = await home.indexer.submit(loop, session.reach)
        except StoreUnreadable as exc:
            unread, nothing = Unread(stamp, str(exc), answers=False), True
        else:
            nothing = reach.own_unread
            if reach.unread is not None:
                unread = Unread(stamp, reach.unread, answers=True)
        # A row also offers to delete an index that nobody here can read.
        own = await home.indexer.submit(loop, session.has_own_index)
        if session is not home.session:
            # The window opened another tree, which shows its own status.
            return
        self._unread = unread
        if unread is not None and nothing:
            # A tick shows a tree again only with a status, or a new stamp.
            self._status = {}
            self._reads[path] = Read(own=own, unread=unread.why)
            self._show(path)
            return
        self._status = status
        read = Read(
            int(status["chunks"]),
            checks,
            stamp=indexes,
            outer=outer,
            own=own,
            missing=str(status.get("missing") or ""),
            left=reach.left,
        )
        self._reads[path] = replace(read, rounds=rounds_of(path, read, heard))
        self._show(path)
        # The row of the open tree names the languages of the index too.
        self._draw_row(path)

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
            self._status = {}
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

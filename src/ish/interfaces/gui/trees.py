"""The Trees view of the window: the index of the tree, other trees, and the server.

The view shows what the index holds and who keeps it current, opens
another tree, and signs this machine in to the server that ``remote``
names.
"""

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui

from ish.application.progress import Progress
from ish.interfaces.gui.home import Home


class TreesView:
    """Show the tree the window reads, open another, and sign in to the server."""

    def __init__(
        self,
        home: Home,
        *,
        make_login: Callable[[Any], Any],
        choose_folder: Callable[[Path], Any],
    ) -> None:
        self.home = home
        self._make_login = make_login
        self._choose_folder = choose_folder

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        self.tree_title = ui.label(str(self.home.session.path)).classes("text-lg")
        self.tree_status = ui.column().classes("w-full").mark("tree")
        ui.button("Refresh", icon="refresh", on_click=self.refresh).props("no-caps")
        ui.separator()
        ui.label("Open a tree").classes("text-lg")
        with ui.row().classes("w-full items-center no-wrap"):
            self.tree_path = (
                ui.input(placeholder="A folder on this machine")
                .props("outlined dense")
                .classes("grow")
                .mark("tree-path")
            )
            self.tree_path.on("keydown.enter", self._open_typed)
            ui.button("Open", on_click=self._open_typed).props("no-caps").mark(
                "open-tree"
            )
            if self.home.native:
                ui.button("Browse...", icon="folder_open", on_click=self.browse).props(
                    "no-caps"
                ).mark("browse")
        ui.label("Recent").classes("ish-muted")
        self.recent = ui.column().classes("w-full gap-0").mark("recent")
        self.show_recent()
        ui.separator()
        ui.label("Server").classes("text-lg")
        self.server_state = ui.label("").classes("ish-muted").mark("server-state")
        self.server_buttons = ui.row().classes("gap-2")
        with self.server_buttons:
            ui.button("Sign in", icon="login", on_click=self.sign_in).props(
                "no-caps outline"
            ).mark("server-sign-in")
            ui.button("Sign out", icon="logout", on_click=self.sign_out).props(
                "no-caps outline"
            ).mark("server-sign-out")

    # ------------------------------------------------------------------
    # The index
    # ------------------------------------------------------------------

    def _progress(self, loop: asyncio.AbstractEventLoop) -> Callable[[Progress], None]:
        """Return a callback that shows each step of an index run."""

        def report(step: Progress) -> None:
            loop.call_soon_threadsafe(self.home.status.set_text, f"{step}...")

        return report

    async def refresh(self) -> None:
        """Bring the index up to date again, and show what it holds.

        The index of a server is the server's to refresh, so on the
        server this reads its status again and changes nothing.
        """
        home = self.home
        if not home.remote_on:
            loop = asyncio.get_running_loop()
            try:
                await home.indexer.submit(
                    loop, home.session.index, self._progress(loop)
                )
            except Exception as exc:
                home.status.set_text(f"Error building the index: {exc}")
                return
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
            self.tree_title.set_text(f"{remote.host}, the tree of the server")
            try:
                text = await home.indexer.submit(loop, remote.read, "index_status", {})
            except Exception as exc:
                text = f"The server did not answer: {exc}"
            self.tree_status.clear()
            with self.tree_status:
                ui.label(text).classes("font-mono whitespace-pre ish-muted")
            return
        status = await home.indexer.submit(loop, home.session.status)
        keepers = await home.indexer.submit(loop, home.session.keepers)
        self.tree_title.set_text(str(home.session.path))
        self.tree_status.clear()
        with self.tree_status:
            ui.label(f"{status['chunks']} chunks in {status['files']} files").classes(
                "ish-hit"
            )
            languages = status.get("languages") or {}
            ui.label(
                "  ".join(f"{name} {count}" for name, count in languages.items())
            ).classes("ish-muted")
            if not keepers.unkept:
                ui.label("ish-serve keeps this index current.").classes("ish-muted")
            elif keepers.kept:
                ui.label(
                    f"ish-serve keeps {len(keepers.kept)} of "
                    f"{len(keepers.servers)} indexes current."
                ).classes("ish-muted")
            if status.get("missing"):
                ui.label(str(status["missing"])).classes("ish-muted")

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
    # Trees of this machine
    # ------------------------------------------------------------------

    def forget(self, *, tree: bool) -> None:
        """For a new *tree*, list the recent trees again and clear the path field."""
        if tree:
            self.show_recent()
            self.tree_path.set_value("")

    def show_recent(self) -> None:
        """List the trees opened last, each one click to open again."""
        self.recent.clear()
        with self.recent:
            for tree in self.home.trees[1:]:
                ui.item(
                    tree, on_click=lambda t=tree: self.home.open_tree(Path(t))
                ).props("dense clickable").classes("font-mono text-sm ish-line").mark(
                    "recent-tree"
                )

    async def _open_typed(self) -> None:
        """Open the tree whose path the person typed."""
        typed = (self.tree_path.value or "").strip()
        if typed:
            await self.home.open_tree(Path(typed).expanduser())

    async def browse(self) -> None:
        """Choose a tree with the folder picker of the system, and open it."""
        chosen = await self._choose_folder(self.home.session.path)
        if chosen is not None:
            await self.home.open_tree(chosen)

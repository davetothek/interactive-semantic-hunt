"""What the window shows of an open tree with no index, in Search and in Chat.

The text comes from the session. The button runs the index run that the row of
the tree in Trees runs, and the progress shows in place of the button. No view
offers this for a tree on a server.
"""

from typing import Any

from nicegui import ui

from ish.interfaces.gui.home import Home

INDEX_THIS = "Index this tree"


class IndexOffer:
    """The text, the button, and the progress, in the view *name*."""

    def __init__(self, home: Home, name: str) -> None:
        self.home = home
        self.name = name
        self.box: Any = None

    def draw(self, text: str) -> None:
        """Add the offer to the page, below *text*, which says what is missing."""
        with ui.column().classes("w-full gap-3 ish-offer") as self.box:
            ui.label(text).classes("ish-wrap").mark(f"no-index-{self.name}")
            self.button = (
                ui.button(INDEX_THIS, on_click=self._build)
                .props("no-caps outline")
                .classes("ish-local")
                .mark(f"index-tree-{self.name}")
            )
            self.step = ui.label("").classes("text-sm").mark(f"index-step-{self.name}")
            self.bar = (
                ui.linear_progress(value=0, show_value=False, size="6px")
                .props("rounded")
                .classes("ish-progress")
                .mark(f"index-bar-{self.name}")
            )
            self.failed = (
                ui.label("")
                .classes("ish-level-fail ish-wrap text-sm")
                .mark(f"index-failed-{self.name}")
            )
        self.failed.set_visibility(False)
        self.show()

    def show(self) -> None:
        """Show the step of the index run in place of the button, while one runs."""
        if self.box is None or self.box.is_deleted:
            return
        run = self.home.indexing
        self.button.set_visibility(run is None)
        self.step.set_visibility(run is not None)
        self.bar.set_visibility(run is not None and run.share is not None)
        if run is not None:
            self.step.set_text(run.label)
            self.bar.set_value(run.share or 0)

    async def _build(self) -> None:
        """Build the index, and say beside the button why the run did not end well."""
        self.failed.set_visibility(False)
        why = await self.home.index_tree()
        if why and not self.box.is_deleted:
            self.failed.set_text(why)
            self.failed.set_visibility(True)

"""The chat of ``ish chat`` on a terminal: the replies, their sources, and a preview.

The replies fill the left side. The right side lists the sources of each
reply under its question, in a list that folds away, and the text of the
marked source just below it, so a reply needs no list of its own. The
chat is the ``Conversation`` the GUI holds too.

``ish chat`` shows this when its input and its output are a terminal. A
pipe gets the line mode of ``cli/chat.py``.
"""

import asyncio
import os
import shlex
import subprocess
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any

from rich.syntax import Syntax
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Collapsible,
    Footer,
    Header,
    Input,
    Markdown,
    OptionList,
    Static,
)
from textual.widgets.option_list import Option

from ish.application.ports.language_model import LanguageModelError
from ish.application.preview import load_text
from ish.domain.chunk import Chunk
from ish.interfaces.conversation import Conversation
from ish.interfaces.copies import copy_of
from ish.interfaces.format import display_path
from ish.interfaces.tui.app import DARK_SYNTAX, LIGHT_SYNTAX
from ish.interfaces.worker import DaemonWorker

PLACEHOLDER = "Ask about the files. /more for the full answer, /new to start again."

COMMANDS = ("/more", "/new", "/quit")

Run = Callable[..., subprocess.CompletedProcess]


class ChatApp(App[None]):
    """A chat about the files of one session, with its sources beside it."""

    CSS = """
    #main { height: 1fr; }
    #talk { width: 2fr; }
    #messages { height: 1fr; padding: 0 1; }
    #messages Markdown { margin: 0 0 1 0; }
    .question { color: $text-muted; text-style: bold; }
    #side { width: 1fr; border-left: solid $panel; padding: 0 1; }
    #sources { height: auto; max-height: 12; border: none; }
    #source-title { color: $text-muted; height: 1; }
    #preview-box { height: 1fr; }
    Input { dock: bottom; }
    """

    # The command palette would shadow ctrl+p, as in the picker.
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+c", "quit", "Quit"),
        ("ctrl+n", "new_chat", "New chat"),
        ("ctrl+o", "open_source", "Open source"),
        ("ctrl+s", "toggle_sources", "Sources"),
        ("ctrl+t", "cycle_theme", "Theme"),
    ]

    def __init__(
        self,
        session: Any,
        *,
        brief: bool = True,
        narrowing: Mapping[str, object] | None = None,
        remote: bool = False,
        theme: str = "",
        environ: Mapping[str, str] | None = None,
        run: Run = subprocess.run,
        leave: Callable[[], AbstractContextManager[Any]] | None = None,
    ) -> None:
        super().__init__()
        self.session = session
        given = dict(narrowing or {})
        self.conversation = Conversation(session, brief=brief, narrowing=lambda: given)
        # A source of a server has no file here. Its text is what came.
        self._remote = remote
        self._wanted_theme = theme
        self._environ = os.environ if environ is None else environ
        self._run = run
        # How the chat gives the terminal to an editor, and takes it back.
        self._leave = leave or self.suspend
        # One daemon thread asks the model, as the picker searches on one.
        self._asker = DaemonWorker("ish-chat")
        # The source of each line of the list, and None for a question.
        self._sources: list[Chunk | None] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="main"):
            with Vertical(id="talk"):
                yield VerticalScroll(id="messages")
                yield Input(placeholder=PLACEHOLDER, id="question")
            with Vertical(id="side"):
                with Collapsible(title="Sources", collapsed=False, id="sources-box"):
                    yield OptionList(id="sources")
                yield Static("", id="source-title")
                with VerticalScroll(id="preview-box"):
                    yield Static("", id="preview")
        yield Footer()

    def on_mount(self) -> None:
        """Take the theme of the settings, and the question field."""
        if self._wanted_theme in self.available_themes:
            self.theme = self._wanted_theme
        self.query_one("#question", Input).focus()

    def on_unmount(self) -> None:
        """Let the thread go. It is a daemon, so quitting never waits for it."""
        self._asker.stop()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        """Ask the question, or run the command, of the field."""
        line = event.value.strip()
        event.input.value = ""
        if not line:
            return
        if line == "/quit":
            self.exit()
        elif line == "/new":
            self.action_new_chat()
        elif line == "/more":
            await self._reply("/more", self.conversation.more)
        elif line.startswith("/"):
            self.notify(f"{line} is no command. Use {', '.join(COMMANDS)}.")
        else:
            await self._reply(
                line, lambda write, step: self.conversation.reply(line, write, step)
            )

    async def _reply(self, asked: str, run: Callable[..., Any]) -> None:
        """Show *asked*, run the reply on the thread, and show it as it comes."""
        messages = self.query_one("#messages", VerticalScroll)
        await messages.mount(Static(asked, classes="question"))
        reply = Markdown("*Searching...*")
        await messages.mount(reply)
        messages.scroll_end(animate=False)

        def show(text: str) -> None:
            self.call_from_thread(reply.update, text)

        def step(done: str) -> None:
            self.call_from_thread(reply.update, f"*{done}...*")

        loop = asyncio.get_running_loop()
        try:
            answered = await self._asker.submit(loop, run, show, step)
        except LanguageModelError as exc:
            await reply.update(
                f"{exc}\n\nName a language model: `language_model` and "
                "`allowed_language_models` in the config file."
            )
            return
        except LookupError as exc:
            await reply.update(str(exc))
            return
        except Exception as exc:
            text = f"The question failed: {exc}"
            if "ish remote login" in str(exc):
                text += "\n\nSign in with: `ish remote login`"
            await reply.update(text)
            return
        if answered.searched and answered.searched != (asked,):
            await messages.mount(
                Static(
                    f"Searched for: {' | '.join(answered.searched)}", classes="question"
                )
            )
        await reply.update(answered.text)
        messages.scroll_end(animate=False)
        self._list_sources(asked, answered.cited)

    def _list_sources(self, asked: str, cited: list[Chunk]) -> None:
        """Add the sources of one reply to the list, under its question."""
        listed = self.query_one("#sources", OptionList)
        listed.add_option(Option(asked, disabled=True))
        self._sources.append(None)
        for number, chunk in enumerate(cited, 1):
            shown = display_path(chunk.path, files=self.session.files, openable=False)
            listed.add_option(Option(f"[{number}] {shown}{chunk.location.render()}"))
            self._sources.append(chunk)

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        """Show the text of the marked source below the list."""
        chunk = self._marked(event.option_index)
        if chunk is not None:
            self.show_source(chunk)

    def _marked(self, index: int | None) -> Chunk | None:
        """Return the source at *index* of the list, or None for a question."""
        if index is None or not 0 <= index < len(self._sources):
            return None
        return self._sources[index]

    def text_of(self, chunk: Chunk) -> str:
        """Return the text of *chunk* to show.

        A chunk of a server shows the text the server sent. A chunk with a
        place, such as a slide, shows the text its parser gives. Any other
        chunk shows its lines, read from the file.
        """
        if self._remote:
            return (
                self.conversation.text_of(chunk)
                or chunk.text
                or ("The server sent no text of this chunk.")
            )
        parsed = self.session.text_of(chunk) if chunk.place is not None else None
        return parsed or load_text(
            chunk, self.session.settings.encodings, self.session.files
        )

    def show_source(self, chunk: Chunk) -> None:
        """Show *chunk* in the preview, in the colors of the theme."""
        shown = display_path(chunk.path, files=self.session.files, openable=False)
        self.query_one("#source-title", Static).update(
            f"{shown}{chunk.location.render()}"
        )
        syntax = Syntax(
            self.text_of(chunk),
            chunk.language or "text",
            theme=DARK_SYNTAX if self.current_theme.dark else LIGHT_SYNTAX,
            line_numbers=True,
            start_line=chunk.start_line,
            word_wrap=True,
        )
        self.query_one("#preview", Static).update(syntax)

    def action_new_chat(self) -> None:
        """Forget the chat so far, and clear the replies and the sources."""
        self.conversation.new()
        self.query_one("#messages", VerticalScroll).remove_children()
        self.query_one("#sources", OptionList).clear_options()
        self._sources.clear()
        self.query_one("#source-title", Static).update("")
        self.query_one("#preview", Static).update("")
        self.notify("The chat starts again.")

    def action_toggle_sources(self) -> None:
        """Fold the list of sources away, or open it again."""
        box = self.query_one("#sources-box", Collapsible)
        box.collapsed = not box.collapsed

    def action_cycle_theme(self) -> None:
        """Draw in the next registered theme, and draw the preview again."""
        names = sorted(self.available_themes)
        self.theme = names[(names.index(self.theme) + 1) % len(names)]
        self.notify(f"Theme: {self.theme}")
        chunk = self._marked(self.query_one("#sources", OptionList).highlighted)
        if chunk is not None:
            self.show_source(chunk)

    def action_open_source(self) -> None:
        """Open the marked source in ``$VISUAL`` or ``$EDITOR``, at its line.

        A source of a server has no file here, so its text opens from a
        copy that only this user can read, as ``/open`` of the line mode
        does.
        """
        chunk = self._marked(self.query_one("#sources", OptionList).highlighted)
        if chunk is None:
            self.notify("Mark a source in the list first.")
            return
        editor = self._environ.get("VISUAL") or self._environ.get("EDITOR")
        if not editor:
            self.notify("Set $EDITOR to open a source.", severity="warning")
            return
        if self._remote:
            path, line = copy_of(chunk, self.text_of(chunk)), 1
        else:
            path, line = chunk.path, chunk.start_line
        try:
            with self._leave():
                self._run([*shlex.split(editor), f"+{line}", str(path)], check=False)
        except SuspendNotSupported:
            self.notify("This terminal cannot be given to an editor.", severity="error")
        except OSError as exc:
            self.notify(f"Cannot start {editor}: {exc}", severity="error")

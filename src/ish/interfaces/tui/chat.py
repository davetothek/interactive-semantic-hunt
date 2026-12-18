"""The chat of ``ish chat`` on a terminal: the replies, their sources, and a preview.

The replies fill the left side. The right side holds the filters, the
sources of each reply under its question, in a list that folds away, and
the text of the marked source just below it, so a reply needs no list of
its own. The chat is the ``Conversation`` the GUI holds too.

The Type and Label filters offer what the tree holds. A type or label of
the command line starts ticked, and the person can untick it: each
question asks with what is ticked when it is asked. The lists show the
filters of the chat itself, so a tick and ``/type`` or ``/label`` change
one state. The heading of the filters names them, ``/under`` too.

``/retry`` and ``/edit`` answer in place of the last turn, and the window
shows the new turn in its place. ``/edit`` puts the last question in the
field, and Esc or an empty line cancels it. Each reply shows what it
took below it.

``ish chat`` shows this when its input and its output are a terminal. A
pipe gets the line mode of ``cli/chat.py``.
"""

import asyncio
import os
import shlex
import subprocess
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from rich.segment import Segment
from rich.syntax import Syntax
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import (
    Collapsible,
    Footer,
    Header,
    Input,
    Markdown,
    OptionList,
    SelectionList,
    Static,
)
from textual.widgets.option_list import Option, OptionDoesNotExist

from ish.application.ports.chat_store import StoredChat
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.busy import STEP_LOG_SECONDS, StepLog
from ish.interfaces.conversation import (
    AGAIN,
    EDIT_CANCELLED,
    EDITING,
    NEW,
    REPLACE,
    SAME,
    STEERING,
    Conversation,
    command_of,
    filters_line,
    retried_question,
    standing,
    taken,
)
from ish.interfaces.editor import EditorError, start, system_default
from ish.interfaces.format import display_path, lexer_of, preview_title
from ish.interfaces.python.session import Session
from ish.interfaces.tui.theme import ThemeKeeper, register_themes, syntax_theme
from ish.interfaces.worker import DaemonWorker

PLACEHOLDER = "Ask about the files. /more for the full answer, /new to start again."

COMMANDS = (
    "/more",
    "/retry",
    "/edit",
    "/model",
    "/type",
    "/label",
    "/under",
    "/new",
    "/chats",
    "/resume",
    "/quit",
)

# The filter lists of the window, by the word of the filter.
TICK_LISTS = (("type", "#types"), ("label", "#labels"))

# The lines that end the chat: the command, and the word of Vim.
QUIT = ("/quit", ":q")

# What the chat says to a new turn while a reply still runs.
WAIT = "Wait for the reply to finish."

# The width of the sidebar in percent of the screen, and its bounds.
SIDE_PERCENT = 34
SIDE_BOUNDS = (20, 70)

# The most lines the list of sources takes, and its bounds.
LIST_LINES = 12
LIST_BOUNDS = (3, 40)

Run = Callable[..., subprocess.CompletedProcess]


class Divider(Static):
    """A line the mouse drags to resize the panes on its two sides.

    A divider across reports the column the mouse is at, and one along a
    pane reports the row, each as a share of the screen.
    """

    def __init__(self, on_drag: Callable[[float], None], across: bool, **kw: Any):
        super().__init__(**kw)
        self._on_drag = on_drag
        self._across = across
        self._dragging = False

    def render(self) -> str:
        """Draw the line over the whole height or width of the divider."""
        width, height = self.size
        return "\n".join("│" * height) if self._across else "─" * width

    def on_mouse_down(self, event: Any) -> None:
        self._dragging = True
        self.capture_mouse()
        event.stop()

    def on_mouse_move(self, event: Any) -> None:
        if not self._dragging:
            return
        width, height = self.screen.size
        where = event.screen_x / width if self._across else event.screen_y / height
        self._on_drag(where)

    def on_mouse_up(self, event: Any) -> None:
        self._dragging = False
        self.release_mouse()
        event.stop()


def failed_text(exc: Exception) -> str:
    """Return the Markdown a reply shows when its answer fails with *exc*."""
    if isinstance(exc, LanguageModelError):
        return (
            f"{exc}\n\nName a language model: `language_model` and "
            "`allowed_language_models` in the config file."
        )
    if isinstance(exc, LookupError):
        return str(exc)
    text = f"The question failed: {exc}"
    if "ish remote login" in str(exc):
        text += "\n\nSign in with: `ish remote login`"
    return text


class TickList(SelectionList[str]):
    """A selection list whose box reads ``[X]`` when ticked and ``[ ]`` when not.

    The list of Textual draws the same mark either way and tells the two
    apart by color alone, which a terminal theme can make look alike.
    """

    def render_line(self, y: int) -> Strip:
        line = super().render_line(y)
        try:
            option = self.get_option_at_index(self.scroll_offset.y + y)
        except OptionDoesNotExist:
            return line
        segments = list(line)
        mark = "[X]" if option.value in self.selected else "[ ]"
        # The three cells of the box keep the style that makes a click tick.
        return Strip([Segment(mark, segments[1].style), *segments[3:]])


class ChatApp(App[None]):
    """A chat about the files of one session, with its sources beside it."""

    CSS = """
    * {
        scrollbar-size-vertical: 1;
        scrollbar-size-horizontal: 1;
        scrollbar-background: $background;
        scrollbar-background-hover: $background;
        scrollbar-background-active: $background;
        scrollbar-color: $panel-lighten-2;
        scrollbar-color-hover: $accent;
        scrollbar-color-active: $accent;
        scrollbar-corner-color: $background;
    }
    #main { height: 1fr; }
    #talk { width: 1fr; }
    #messages { height: 1fr; padding: 0 1; }
    #messages Markdown { margin: 0 0 1 0; }
    .question { color: $text-muted; text-style: bold; }
    #side { width: 34%; padding: 0 1; }
    #side-divider { width: 1; height: 1fr; color: $panel-lighten-2; }
    #side-divider:hover, #list-divider:hover { color: $accent; }
    #list-divider { height: 1; color: $panel-lighten-2; }
    #sources { height: auto; max-height: 12; border: none; }
    #types, #labels { height: auto; max-height: 8; border: none; }
    /* A ticked box in the success color and bold, an unticked one dim, so
       the two differ in any theme, also one of the terminal colors. */
    SelectionList > .selection-list--button {
        color: $text-disabled;
        background: $panel;
    }
    SelectionList > .selection-list--button-highlighted {
        color: $text-muted;
        background: $panel;
    }
    SelectionList > .selection-list--button-selected,
    SelectionList > .selection-list--button-selected-highlighted {
        color: $success;
        background: $panel;
        text-style: bold;
    }
    .filter-title { color: $text-muted; }
    .usage { color: $text-muted; margin: 0 0 1 0; }
    #source-title { color: $text-muted; height: 1; }
    #preview-box { height: 1fr; }
    Input { dock: bottom; }
    """

    # The command palette would shadow ctrl+p, as in the picker.
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+c", "interrupt", "Quit"),
        ("ctrl+n", "new_chat", "New chat"),
        ("ctrl+o", "open_source", "Open source"),
        ("ctrl+s", "toggle_sources", "Sources"),
        ("ctrl+f", "filters", "Filters"),
        # alt and an arrow, because the question field moves by word with
        # ctrl and an arrow. Priority, so they work in every pane.
        Binding("alt+left", "side(-5)", "Narrower", priority=True),
        Binding("alt+right", "side(5)", "Wider", priority=True),
        Binding("alt+up", "list(-3)", "Shorter list", priority=True),
        Binding("alt+down", "list(3)", "Taller list", priority=True),
        ("ctrl+t", "cycle_theme", "Theme"),
        Binding("escape", "cancel_edit", "Cancel edit", show=False),
    ]

    def __init__(
        self,
        session: Session,
        *,
        brief: bool = False,
        narrowing: Mapping[str, object] | None = None,
        theme: str = "",
        environ: Mapping[str, str] | None = None,
        run: Run = subprocess.run,
        leave: Callable[[], AbstractContextManager[Any]] | None = None,
        open_default: Callable[[list[str] | None, Path], None] = start,
        resumed: StoredChat | None = None,
        notice: str = "",
        saved: set[str] | None = None,
        tree: Path | None = None,
        config: str | Path | None = None,
    ) -> None:
        """Chat about the files of *session*.

        *tree* is the path the settings of the chat were loaded from, and
        *config* the config file the command line named. The chat keeps
        its theme against them. A chat of a server has no tree here, and
        reads the configuration of the working directory.
        """
        super().__init__()
        register_themes(self)
        # The kept chats that /chats listed last, which /resume numbers.
        self._listed: list[StoredChat] = []
        # The kept chat that the window goes on with when it opens, and
        # what the window says when it opens.
        self._resumed = resumed
        self._notice = notice
        self.session = session
        # The filters that stay as given, such as lang. A type, a label,
        # and a path are filters of the chat, which its commands change.
        # A type or a label starts ticked in its list, and can be unticked.
        filters, self._fixed = taken(narrowing)
        # The ids of the chats this window keeps, for its caller.
        self.conversation = Conversation(
            session,
            brief=brief,
            narrowing=self._narrowing,
            saved=set() if saved is None else saved,
            filters=filters,
        )
        # True while the field holds the last question for /edit.
        self.editing = False
        # The widgets of the last turn, and where its sources start in the
        # list, which /retry and /edit replace.
        self._last_shown: list[Widget] = []
        self._last_sources = 0
        # The question and the reply of an answer that failed, which a new
        # turn for that question takes the place of.
        self._failed_shown: list[Widget] = []
        self._wanted_theme = theme
        self._environ = os.environ if environ is None else environ
        self._themes = ThemeKeeper(
            self, tree or Path.cwd(), named=config, environ=self._environ
        )
        # Why the theme could not be kept, for the caller to show after
        # the chat has left the screen.
        self.theme_failure = ""
        self._run = run
        # How the chat gives the terminal to an editor, and takes it back.
        self._leave = leave or self.suspend
        # How a document with no lines, such as a deck, opens in its program.
        self._open_default = open_default
        # One daemon thread asks the model, as the picker searches on one,
        # and one fetches the types and labels, so neither waits on the other.
        self._asker = DaemonWorker("ish-chat")
        self._lister = DaemonWorker("ish-chat-filters")
        # The source of each line of the list, and None for a question.
        self._sources: list[Chunk | None] = []
        # True while a reply runs: the chat takes no new turn until it ends.
        self.answering = False
        # The size of the panes, which the person changes with keys.
        self.side_percent = SIDE_PERCENT
        self.list_lines = LIST_LINES

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="main"):
            with Vertical(id="talk"):
                yield VerticalScroll(id="messages")
                yield Input(placeholder=PLACEHOLDER, id="question")
            yield Divider(self.drag_side, across=True, id="side-divider")
            with Vertical(id="side"):
                # Folded: its heading names what is ticked.
                with Collapsible(title="Filters", collapsed=True, id="filters-box"):
                    filters = self.conversation.chat.filters
                    for name, title, widget in (
                        ("type", "Type", "types"),
                        ("label", "Label", "labels"),
                    ):
                        yield Static(title, classes="filter-title")
                        yield TickList(
                            *((value, value, True) for value in getattr(filters, name)),
                            id=widget,
                        )
                with Collapsible(title="Sources", collapsed=False, id="sources-box"):
                    yield OptionList(id="sources")
                yield Divider(self.drag_list, across=False, id="list-divider")
                yield Static("", id="source-title")
                with VerticalScroll(id="preview-box"):
                    yield Static("", id="preview")
        yield Footer()

    async def on_mount(self) -> None:
        """Take the theme of the settings, the question field, and a kept chat."""
        if self._wanted_theme in self.available_themes:
            self.theme = self._wanted_theme
        self._themes.start()
        self.query_one("#question", Input).focus()
        # Keep the end of the chat in view as a reply grows. A scroll of the
        # person lets go of it, and a scroll back to the end takes it again.
        self.query_one("#messages", VerticalScroll).anchor()
        self._show_ticked()
        self.run_worker(self.load_filters(), exclusive=True, group="filters")
        if self._resumed is not None:
            await self.go_on(self._resumed)
        if self._notice:
            self.notify(self._notice)

    def on_unmount(self) -> None:
        """Let the threads go. They are daemons, so quitting never waits."""
        self._asker.stop()
        self._lister.stop()

    def _narrowing(self) -> dict[str, object]:
        """Return the filters of the next question that the chat does not hold."""
        return dict(self._fixed)

    def _names(self) -> dict[str, list[str]]:
        """Return the types and the labels the tree holds, here or on a server."""
        names: dict[str, list[str]] = {}
        for name, kind in (("type", "types"), ("label", "labels")):
            entries = self.session.entries(kind)
            names[name] = [str(entry["name"]) for entry in entries]
        return names

    async def load_filters(self) -> None:
        """Offer the types and the labels the tree holds, behind the chat.

        Keep each value already in a list, ticked or not, so a value of the
        command line the tree does not list stays where the person sees it.
        """
        loop = asyncio.get_running_loop()
        try:
            names = await self._lister.submit(loop, self._names)
        except Exception as exc:
            self.notify(f"Cannot fetch the types and labels: {exc}", severity="warning")
            return
        for name, widget in (("type", "#types"), ("label", "#labels")):
            listed = self.query_one(widget, SelectionList)
            have = {
                listed.get_option_at_index(i).value for i in range(listed.option_count)
            }
            listed.add_options(
                [(value, value) for value in names[name] if value not in have]
            )

    def on_selection_list_selected_changed(
        self, event: SelectionList.SelectedChanged
    ) -> None:
        """Make what is ticked the filter of the chat, and name it on the heading."""
        listed = event.selection_list
        for name, widget in TICK_LISTS:
            if listed.id == widget.removeprefix("#"):
                self.conversation.chat.narrow(name, " ".join(listed.selected))
        self._show_ticked()

    def _show_ticked(self) -> None:
        """Write the filters of the chat on the heading of the filters."""
        box = self.query_one("#filters-box", Collapsible)
        box.title = filters_line(self.conversation.chat.filters)

    def _tick_filters(self) -> None:
        """Tick in each list what the filters of the chat hold, and nothing else.

        Add a value the list does not offer, so a filter of a command
        shows where the person can untick it.
        """
        filters = self.conversation.chat.filters
        for name, widget in TICK_LISTS:
            listed = self.query_one(widget, SelectionList)
            wanted = getattr(filters, name)
            have = {
                listed.get_option_at_index(i).value for i in range(listed.option_count)
            }
            listed.add_options(
                [(value, value) for value in wanted if value not in have]
            )
            listed.deselect_all()
            for value in wanted:
                listed.select(value)
        self._show_ticked()

    def action_side(self, change: int) -> None:
        """Widen the sidebar by *change* percent of the screen, or narrow it."""
        low, high = SIDE_BOUNDS
        self.side_percent = max(low, min(high, self.side_percent + change))
        self.query_one("#side", Vertical).styles.width = f"{self.side_percent}%"

    def action_list(self, change: int) -> None:
        """Give the list of sources *change* more lines, or fewer."""
        low, high = LIST_BOUNDS
        self.list_lines = max(low, min(high, self.list_lines + change))
        self.query_one("#sources", OptionList).styles.max_height = self.list_lines

    def drag_side(self, where: float) -> None:
        """Put the edge of the sidebar where the mouse is, as a share of the screen."""
        self.action_side(round((1 - where) * 100) - self.side_percent)

    def drag_list(self, where: float) -> None:
        """Give the list of sources the rows above the mouse."""
        listed = self.query_one("#sources", OptionList)
        top = listed.region.y
        rows = round(where * self.screen.size.height) - top
        self.action_list(rows - self.list_lines)

    def action_filters(self) -> None:
        """Open the filters, and move to the list of types, or fold them away."""
        box = self.query_one("#filters-box", Collapsible)
        box.collapsed = not box.collapsed
        if not box.collapsed:
            self.query_one("#types", SelectionList).focus()

    def exit(
        self,
        result: None = None,
        return_code: int = 0,
        message: Any | None = None,
    ) -> None:
        """Keep the theme the person chose, then end the chat.

        ``theme_failure`` then holds why the theme could not be kept.
        """
        self.theme_failure = self._themes.keep()
        super().exit(result, return_code, message)

    def action_interrupt(self) -> None:
        """End the chat as Ctrl-C ends a program, with the exit code 130."""
        self.exit(return_code=130)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        """Ask the question, or run the command, of the field.

        The reply runs as a worker, so the window goes on handling a
        resize and the keys while the answer gathers.
        """
        line = event.value.strip()
        if not line:
            if self.editing:
                self.action_cancel_edit()
            return
        if line in QUIT:
            self.exit()
            return
        if self.answering:
            # Keep the line, so the person can send it after the reply.
            self.notify(WAIT)
            return
        event.input.value = ""
        editing, self.editing = self.editing, False
        conversation = self.conversation
        word, value = command_of(line)
        if editing and not line.startswith("/"):
            self._start_reply(
                line,
                lambda write, step: conversation.edit(line, write, step),
                turn=standing(conversation.chat),
            )
        elif line == "/new":
            self.action_new_chat()
        elif line == "/more":
            self._start_reply("/more", conversation.more, turn=SAME)
        elif word == "/retry":
            self._start_reply(
                retried_question(conversation.chat),
                conversation.retry,
                turn=standing(conversation.chat),
            )
        elif word == "/edit":
            self.begin_edit(event.input)
        elif word in STEERING:
            self.steer(word, value)
        elif line == "/chats":
            await self.show_kept()
        elif word == "/resume":
            await self.resume(line.split()[1:])
        elif line.startswith("/"):
            self.notify(f"{line} is no command. Use {', '.join(COMMANDS)}.")
        else:
            self._start_reply(
                line, lambda write, step: conversation.reply(line, write, step)
            )

    def begin_edit(self, field: Input) -> None:
        """Put the last question in *field*, for the person to change and send."""
        try:
            field.value = self.conversation.last_question()
        except LookupError as exc:
            self.notify(str(exc))
            return
        field.cursor_position = len(field.value)
        self.editing = True
        self.notify(EDITING)

    def action_cancel_edit(self) -> None:
        """Stop an edit of the last question, and keep the last turn."""
        if not self.editing:
            return
        self.editing = False
        self.query_one("#question", Input).value = ""
        self.notify(EDIT_CANCELLED)

    def steer(self, word: str, value: str) -> None:
        """Run the command *word* that steers the chat, and say what it set."""
        try:
            said = self.conversation.steer(word, value)
        except (ValueError, LanguageModelError) as exc:
            self.notify(str(exc), severity="warning")
            return
        if word != "/model":
            self._tick_filters()
        self.notify(said)

    def _start_reply(
        self, asked: str, run: Callable[..., Any], *, turn: str = NEW
    ) -> None:
        """Mark the chat as answering, and run the reply as a worker.

        *turn* says how the reply stands to the last turn of the chat.
        """
        self.answering = True
        self.run_worker(self._reply(asked, run, turn), group="reply")

    async def _reply(self, asked: str, run: Callable[..., Any], turn: str) -> None:
        """Show *asked*, run the reply on the thread, and show it as it comes."""
        try:
            await self._show_reply(asked, run, turn)
        finally:
            self.answering = False

    async def _show_reply(
        self, asked: str, run: Callable[..., Any], turn: str = NEW
    ) -> None:
        """Show the reply that *run* writes, and keep the view as the chat is.

        Every reply that the chat holds in its last turn, a ``/more`` and
        a failed reply too, goes when a reply takes the place of that turn.
        """
        messages = self.query_one("#messages", VerticalScroll)
        question = Static(asked, classes="question")
        await messages.mount(question)
        log = StepLog()
        reply = Markdown(log.markdown())
        await messages.mount(reply)
        # A question goes to the end, which also takes the anchor again.
        messages.scroll_end(animate=False)
        # The steps show, and their clock moves, until the first block.
        stepping = self.set_interval(
            STEP_LOG_SECONDS, lambda: reply.update(log.markdown())
        )

        async def shown(text: str) -> None:
            stepping.stop()
            await reply.update(text)

        def show(text: str) -> None:
            self.call_from_thread(shown, text)

        def step(done: str) -> None:
            self.call_from_thread(log.step, done)

        loop = asyncio.get_running_loop()
        parts: list[Widget] = [question, reply]
        try:
            try:
                answered = await self._asker.submit(loop, run, show, step)
            finally:
                stepping.stop()
        except Exception as exc:
            await reply.update(failed_text(exc))
            if turn in (REPLACE, SAME):
                self._last_shown.extend(parts)
            elif turn == AGAIN:
                self._failed_shown.extend(parts)
            else:
                self._failed_shown = parts
            return
        if answered.searched and answered.searched != (asked,):
            searched = Static(
                f"Searched for: {' | '.join(answered.searched)}", classes="question"
            )
            await messages.mount(searched)
            parts.append(searched)
        await reply.update(answered.shown)
        usage = Static(answered.usage, classes="usage", markup=False)
        await messages.mount(usage)
        parts.append(usage)
        if turn == SAME:
            self._last_shown.extend(parts)
        else:
            if turn == REPLACE:
                await self._drop_last()
            if turn == AGAIN:
                for widget in self._failed_shown:
                    await widget.remove()
            self._failed_shown = []
            self._last_shown = parts
            self._last_sources = len(self._sources)
        self._list_sources(asked, answered.cited)

    async def _drop_last(self) -> None:
        """Remove each reply of the turn that a reply took the place of.

        Remove its sources too, those of a ``/more`` among them.
        """
        for widget in self._last_shown:
            await widget.remove()
        listed = self.query_one("#sources", OptionList)
        for index in range(len(self._sources) - 1, self._last_sources - 1, -1):
            listed.remove_option_at_index(index)
        del self._sources[self._last_sources :]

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

        The session decides: a server shows the text it sent, and a tree
        here shows the text of the file. Give it the text this chat kept.
        """
        return self.session.preview(chunk, self.conversation.text_of(chunk))

    def show_source(self, chunk: Chunk) -> None:
        """Show *chunk* in the preview, in the colors of the theme."""
        shown = display_path(chunk.path, files=self.session.files, openable=False)
        self.query_one("#source-title", Static).update(preview_title(chunk, shown))
        syntax = Syntax(
            self.text_of(chunk),
            lexer_of(chunk),
            theme=syntax_theme(self),
            line_numbers=True,
            start_line=chunk.start_line,
            word_wrap=True,
        )
        self.query_one("#preview", Static).update(syntax)

    async def show_kept(self) -> None:
        """List the chats kept of this tree, numbered for ``/resume N``."""
        self._listed = chat_log.kept(self.conversation.session)
        lines = [
            f"{number}. {chat_log.summary(kept)}"
            for number, kept in enumerate(self._listed, 1)
        ]
        text = "\n".join(lines) if lines else "No chat of this tree is kept."
        messages = self.query_one("#messages", VerticalScroll)
        await messages.mount(Static(text, classes="question"))
        messages.scroll_end(animate=False)

    async def resume(self, words: list[str]) -> None:
        """Go on with the chat that ``/resume N`` names, and show its turns."""
        number = int(words[0]) if len(words) == 1 and words[0].isdigit() else 0
        if not 1 <= number <= len(self._listed):
            self.notify("Name a chat by its number in /chats: /resume N")
            return
        self.action_new_chat()
        await self.go_on(self._listed[number - 1])

    async def go_on(self, kept: StoredChat) -> None:
        """Go on with the chat *kept*, and show its turns as they were kept."""
        self.conversation.resume(kept)
        messages = self.query_one("#messages", VerticalScroll)
        for turn in kept.turns:
            await messages.mount(Static(turn.question, classes="question"))
            await messages.mount(Markdown(turn.answer))
        messages.scroll_end(animate=False)

    def action_new_chat(self) -> None:
        """Forget the chat so far, and clear the replies and the sources."""
        if self.answering:
            self.notify(WAIT)
            return
        self.conversation.new()
        self.query_one("#messages", VerticalScroll).remove_children()
        self.query_one("#sources", OptionList).clear_options()
        self._sources.clear()
        self._last_shown = []
        self._last_sources = 0
        self._failed_shown = []
        self.query_one("#source-title", Static).update("")
        self.query_one("#preview", Static).update("")
        self.notify("The chat starts again.")

    def action_toggle_sources(self) -> None:
        """Fold the list of sources away, or open it again."""
        box = self.query_one("#sources-box", Collapsible)
        box.collapsed = not box.collapsed

    def action_cycle_theme(self) -> None:
        """Draw in the next registered theme, and draw the preview again.

        The chat keeps the theme as it ends, so the next chat and picker
        start in it.
        """
        self._themes.step()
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
        found = self.session.opening(chunk, self.conversation.text_of(chunk))
        if found.file is None:
            self.notify(found.missing, severity="warning")
            return
        if found.own_program:
            try:
                self._open_default(system_default(found.file), found.file)
            except EditorError as exc:
                self.notify(str(exc), severity="error")
            return
        editor = self._environ.get("VISUAL") or self._environ.get("EDITOR")
        if not editor:
            self.notify("Set $EDITOR to open a source.", severity="warning")
            return
        path, line = found.file, found.line
        try:
            with self._leave():
                self._run([*shlex.split(editor), f"+{line}", str(path)], check=False)
        except SuspendNotSupported:
            self.notify("This terminal cannot be given to an editor.", severity="error")
        except OSError as exc:
            self.notify(f"Cannot start {editor}: {exc}", severity="error")

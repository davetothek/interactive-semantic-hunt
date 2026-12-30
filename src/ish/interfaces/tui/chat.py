"""The chat of ``ish chat`` on a terminal, laid out for 80 columns.

From the top: a status line names the chat, the side it reads, and the
model. The Chat box holds each question and its reply, with each citation
``[n]`` in the accent. The Sources box lists the sources of each reply
under its question, a few rows at the start, and ``ctrl+s`` grows the
list and shows the marked source below it. The Ask box holds the
question field, and a key bar ends the window. ``ctrl+g`` makes the
question field large, and small again. From 120 columns the
replies and the sources stand side by side, the list starts tall, and the
marked source shows below it. A click on a source, or on a citation of a
reply, shows that source. The chat is the ``Conversation`` the GUI holds too.

The Type and Label filters offer what the tree holds, on ``ctrl+f``. A
type or label of the command line starts ticked, and the person can
untick it: each question asks with what is ticked when it is asked. The
lists show the filters of the chat itself, so a tick and ``/type`` or
``/label`` change one state. The heading of the filters names them,
``/under`` too, and so does the border of the Ask box.

``/retry`` and ``/edit`` answer in place of the last turn, and the window
shows the new turn in its place. ``/edit`` puts the last question in the
field, and Esc or an empty line cancels it. Each reply shows what it
took below it.

``/pin``, ``/unpin``, ``/why``, ``/fork``, and ``/export`` keep and reuse
the chat, as in the line chat. The heading of the filters and the border
of the Ask box name the pins. ``/fork`` goes on with the new chat, as
``/resume`` does. The status line names the chat by the title that the
rerank model wrote, else by its first question.

The window shows its question field at once. When the chat reads a tree
of this machine, the index refreshes on a thread, as the picker does, and
the status line shows each step of the refresh. A question asked before
the refresh ends reads the index as it was, and its reply says so.

``ctrl+r`` and ``/tree`` list the trees of this machine and the server,
``/tree PATH`` opens one tree, and ``/server`` reads the server. The
window stays in use until the new place is open. It then ends with a
``Switch``, and its caller shows a new chat there. The chat of each place
waits for the person until the program ends.

``ish chat`` shows this when its input and its output are a terminal. A
pipe gets the line mode of ``cli/chat.py``.
"""

import asyncio
import os
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from rich.segment import Segment
from textual import events
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.geometry import Size
from textual.layout import ArrangeResult, Layout
from textual.layouts.horizontal import HorizontalLayout
from textual.layouts.vertical import VerticalLayout
from textual.message import Message
from textual.strip import Strip
from textual.style import Style
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import (
    Collapsible,
    Markdown,
    OptionList,
    SelectionList,
    Static,
    TextArea,
)
from textual.widgets.collapsible import CollapsibleTitle
from textual.widgets.option_list import Option, OptionDoesNotExist

from ish import programs
from ish.application import progress
from ish.application.chat import NO_ANSWER
from ish.application.ports.chat_store import StoredChat
from ish.application.ports.language_model import LanguageModelError
from ish.application.progress import Progress
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.busy import STEP_LOG_SECONDS, Pacer, StepLog
from ish.interfaces.conversation import (
    ABOUT,
    AGAIN,
    CHAT_HINTS,
    COUNTING,
    EDIT_CANCELLED,
    EDITING,
    KEEPING,
    LABELS,
    MODELS,
    NEW,
    NOT_READ_AGAIN,
    READING_AGAIN,
    REPLACE,
    SAME,
    STEERING,
    TYPES,
    UP_TO_DATE,
    WAIT,
    Conversation,
    KeptText,
    Suggestion,
    ask_about,
    changes_the_index,
    chat_commands,
    command_of,
    copy_text,
    failed_answer,
    filters_line,
    first_mark,
    forked_line,
    kept_chunk,
    kept_credits,
    kept_opening,
    model_failed,
    picked,
    read_kept,
    refresh_failed,
    reply_text,
    retried_question,
    standing,
    starts_values,
    steering_words,
    stopped_text,
    suggestions,
    taken,
)
from ish.interfaces.copies import Opening
from ish.interfaces.editor import start
from ish.interfaces.format import (
    CLOSEST_SOURCES,
    citations,
    credit_lines,
    display_path,
    format_selection,
    lexer_of,
    preview_title,
    symbol_of,
)
from ish.interfaces.places import (
    NOTHING,
    ONE_PLACE,
    Carried,
    Joinable,
    Kept,
    NoFolder,
    NoServer,
    Opened,
    Places,
    Switch,
    ToSearch,
    arrival,
    login_command,
    needs_login,
    of,
    tree_at,
)
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.session import Session
from ish.interfaces.refresher import load_readers
from ish.interfaces.results import whole_marks
from ish.interfaces.tui import frame
from ish.interfaces.tui.frame import (
    FRAME_CSS,
    FRAME_ROWS,
    KEYS_ACTION,
    RESIZE,
    WIDE,
    Edge,
    Framed,
    Help,
    NormalKeys,
    ResultList,
    Run,
    Start,
    StatusLine,
    bottom_of,
    left_of,
    mode_part,
    right_of,
    shared_hints,
    side_part,
    top_of,
)
from ish.interfaces.tui.hints import Hint, HintLine, clicked, show_on_border
from ish.interfaces.tui.question import QuestionField
from ish.interfaces.tui.replies import Replies, Turns
from ish.interfaces.tui.rows import (
    Row,
    command_line,
    credit_line,
    question_heading,
    reason,
    source_line,
    sources_heading,
)
from ish.interfaces.tui.screens import ChatsScreen, ConfirmScreen
from ish.interfaces.tui.source import SourcePane
from ish.interfaces.vocabulary import (
    CHAT_HELP,
    LARGE_HELP,
    LARGE_KEY,
    SEARCH_BAR,
    SEARCH_COMMAND,
    SEARCH_HELP,
    SEARCH_KEY,
    ChatAction,
    HelpGroup,
    Index,
    Shared,
    bar_key,
    counted,
    index_words,
    state_of,
)
from ish.interfaces.worker import DaemonWorker, RunningReply

if TYPE_CHECKING:
    from ish.interfaces.places import Refresh
    from ish.interfaces.python.session import Reach
    from ish.interfaces.refresher import Refresher

PLACEHOLDER = "Ask about the files. /more for the full answer, /new to start again."

COMMANDS = (
    "/more",
    "/retry",
    "/edit",
    "/model",
    "/type",
    "/label",
    "/under",
    "/pin",
    "/unpin",
    "/why",
    ABOUT,
    "/copy",
    "/new",
    "/chats",
    "/resume",
    "/fork",
    "/export",
    "/tree",
    "/server",
    SEARCH_COMMAND,
    "/quit",
)

# The commands that change the place.
PLACES = ("/tree", "/server")

# What the first press of the key of the search says while an answer runs, and how
# long a second press goes back, in seconds. The notice shows for that time.
LEAVE_ANSWER = (
    f"An answer runs. Press {SEARCH_KEY} again to stop it and go back to the search."
)
LEAVE_SECONDS = 5.0

# How long a pause the second press needs, in seconds. A held key and a double click
# come faster, before a person can read the notice. A held key repeats after 0.25 to
# 1 second on most desktops, and then many times a second.
READ_SECONDS = 1.0

# The commands that the list over the question field offers.
OFFERED = chat_commands(COMMANDS)

# The filter lists of the window, by the word of the filter.
TICK_LISTS = (("type", "#types"), ("label", "#labels"))

# The lines that end the chat: the command, and the word of Vim.
QUIT = ("/quit", ":q")

# What Esc says when it has nothing to cancel, with the key that quits:
# q in the normal mode of vim, else ctrl+q. Esc never ends the chat.
QUIT_KEY = "Press {} to quit."

# How long that notice shows. Esc again while it shows adds no second one.
QUIT_KEY_SECONDS = 3.0

# The rows of the short list of sources: one row for each SHORT_SHARE rows
# of the terminal, and at least SHORT_LINES.
SHORT_LINES = 3
SHORT_SHARE = 5

# The rows of the tall list of sources, and the bounds of a size that the
# person sets.
LIST_LINES = 12
LIST_BOUNDS = (SHORT_LINES, 40)

# The rows that the list leaves to the pane it shares the rows with, the
# border of that pane included.
PANE_ROWS = 5

# The rows of a small question field with its border, and the share of the
# window that a large one takes, in percent.
FIELD_ROWS = 3
LARGE_PERCENT = 40

# The most rows of the list of the commands with its border, and the fewest,
# which show one command.
SLASH_ROWS = 10
SLASH_LEAST = 3

# The rows that the replies and the sources keep beside a large question
# field: PANE_ROWS for the replies, and one source in its border.
KEPT_ROWS = PANE_ROWS + 3

# The keys the chat answers under each keymap, for F1.
CHAT_KEYS: Help = {
    HelpGroup.QUESTION: (
        ("/", CHAT_HELP[ChatAction.COMMANDS]),
        ("up, down", "move in the list of the commands, or by line in the question"),
        ("tab, enter", "take the marked command, or its value"),
        ("\\ then enter", "write a new line, in every terminal"),
        ("alt+enter", "the same, and shift+enter where the terminal sends it"),
        (LARGE_KEY, CHAT_HELP[ChatAction.LARGE]),
        ("ctrl+f", CHAT_HELP[ChatAction.FILTERS]),
        ("ctrl+c", CHAT_HELP[ChatAction.STOP]),
        ("tab", "go to the replies, then to the sources, then back to the question"),
    ),
    HelpGroup.SOURCES: (
        ("ctrl+j, ctrl+k", "mark the next or the previous source"),
        ("ctrl+s", "grow the list of sources and show the marked one, or shrink it"),
        ("click", "show a source of the list, or the one of a citation [n]"),
        ("double click\nenter on the list", "open a source of the list"),
    ),
    HelpGroup.CHATS: (
        ("ctrl+l", CHAT_HELP[ChatAction.CHATS]),
        ("ctrl+l then p", "pin the marked chat, or unpin it"),
        ("ctrl+l then d", "delete the marked chat, after y confirms"),
        ("ctrl+n", CHAT_HELP[ChatAction.NEW]),
        ("/copy", CHAT_HELP[ChatAction.COPY_ANSWER]),
        ("pageup, pagedown", "scroll the chat a page, from a small question"),
    ),
    HelpGroup.VIEW: (
        (SEARCH_KEY, SEARCH_HELP),
        ("alt+left, alt+right", "less or more room for the sources"),
        ("alt+up, alt+down", "a shorter or a taller list of sources"),
        ("ctrl+q", "end the chat, as ctrl+c does with no answer to stop"),
    ),
}
CHAT_STANDARD_KEYS: Help = {
    HelpGroup.QUESTION: (
        ("esc", CHAT_HELP[ChatAction.STOP]),
        ("esc", "close the commands, cancel /edit, or name the quit key"),
        ("a letter", "on the sources or the replies: go back, and type it"),
    ),
    HelpGroup.CHATS: (("ctrl+l then up, down", "mark the next or the previous chat"),),
}
CHAT_VIM_KEYS: Help = {
    HelpGroup.SOURCES: (
        ("J, K", "mark the next or the previous source"),
        ("]f, [f", "the sources of the next or the previous reply"),
    ),
    HelpGroup.CHATS: (
        ("ctrl+l then j, k", "mark the next or the previous chat"),
        ("yy", CHAT_HELP[ChatAction.COPY_ANSWER]),
        ("j, k", "by line in the question, then scroll the chat"),
        ("gg, G", "the start or the end of the chat"),
        ("ctrl+d, ctrl+u", "scroll the chat half a page"),
    ),
    HelpGroup.NORMAL: (("esc", "in the normal mode: stop, or name the quit key"),),
}


def as_text(text: str) -> str:
    """Return *text* as markup that shows it as written.

    Escape each ``[`` alone. The escape of Textual also doubles a
    backslash before a tag, so a path such as ``C:\\docs\\`` lost its
    shape.
    """
    return text.replace("[", r"\[")


class TickList(NormalKeys, SelectionList[str]):
    """A selection list whose box reads ``[X]`` when ticked and ``[ ]`` when not.

    The list of Textual draws the same mark either way and tells the two
    apart by color alone, which a terminal theme can make look alike.
    """

    keeps = frozenset({"space"})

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


class FiltersTitle(NormalKeys, CollapsibleTitle):
    """The heading of the filters, which Tab reaches and Enter folds.

    Space does nothing here, because it ticks a filter one step of Tab away.
    """

    keeps = frozenset({"space"})


class Filters(Collapsible):
    """The Type and Label filters under a heading that reads the keys of the window."""

    def __init__(self, *, id: str) -> None:
        super().__init__(title="Filters", collapsed=True, id=id, classes="box")
        plain_title = self._title
        self._title = FiltersTitle(
            label=self.title,
            collapsed_symbol=plain_title.collapsed_symbol,
            expanded_symbol=plain_title.expanded_symbol,
            collapsed=True,
        )


# The paragraph of Textual, which its package does not export by name.
_PARAGRAPH: Any = Markdown.BLOCKS["paragraph_open"]


# The mark of the cells of a citation, which holds its number. The mark of a
# link of Textual would draw the citation in the color of a link.
CITED = "cited"


class CitedParagraph(_PARAGRAPH):
    """A paragraph of a reply, with each citation ``[n]`` in the accent.

    A click on a citation asks the window for its source.
    """

    def set_content(self, content: Content) -> None:
        # The backticks of inline code are gone from the plain text, so a
        # span of inline code tells a citation from code.
        code = [
            (span.start, span.end)
            for span in content.spans
            if span.style == ".code_inline"
        ]
        for cited in citations(content.plain):
            if not any(start < cited.end and cited.start < end for start, end in code):
                content = content.stylize("bold $accent", cited.start, cited.end)
                number = Style.from_meta({CITED: cited.number})
                content = content.stylize(number, cited.start, cited.end)
        super().set_content(content)

    def on_click(self, event: events.Click) -> None:
        """Ask the window for the source of the citation under the mouse."""
        number = event.style.meta.get(CITED)
        if number is not None:
            self.post_message(CitedMarkdown.Cited(self._markdown, number))


class CitedMarkdown(Markdown):
    """The Markdown of a reply, whose citations stand out from the text.

    *rows* are the rows of its sources in the list, in the order of their
    numbers. They are empty until the reply ends.
    """

    BLOCKS = {**Markdown.BLOCKS, "paragraph_open": CitedParagraph}

    rows = range(0)

    class Cited(Message):
        """A click on citation *number* of the reply *markdown*."""

        def __init__(self, markdown: "CitedMarkdown", number: int) -> None:
            super().__init__()
            self.markdown = markdown
            self.number = number


def waiting_note(step: str | None) -> str:
    """Return the note under a question that waits for the index.

    *step* is what the refresh of the index does now, or None before it
    shows a step.
    """
    return f"Waits for the index. {step}…" if step else "Waits for the index."


def said(who: str, widget: Widget) -> Horizontal:
    """Return *widget* behind the name of who said it, ``you`` or ``ish``."""
    return Horizontal(Static(who, classes=f"who {who}"), widget, classes="said")


def verbatim(text: str, classes: str) -> Static:
    """Return *text* as it reads: no markup, and no control character."""
    return Static(plain(text), classes=classes, markup=False)


class BesideOrBelow(Layout):
    """Lay widgets out on one line while their texts fit, else one below the other."""

    name = "beside-or-below"

    # The least cells between two texts on one line.
    GAP = 2

    def arrange(
        self, parent: Widget, children: list[Widget], size: Size, greedy: bool = True
    ) -> ArrangeResult:
        screen = parent.app.size
        cells = sum(each.get_content_width(size, screen) for each in children)
        fits = cells + self.GAP * (len(children) - 1) <= size.width
        chosen = HorizontalLayout() if fits else VerticalLayout()
        return chosen.arrange(parent, children, size, greedy)


class UsageLine(Horizontal):
    """The line below a reply, which gives a long usage a line of its own."""

    _beside_or_below = BesideOrBelow()

    @property
    def layout(self) -> Layout:
        return self._beside_or_below


def usage_line(usage: str, number: int) -> UsageLine:
    """Return the line below a reply: its *usage*, and the copy of reply *number*.

    A kept reply has no usage.
    """
    copy = clicked(Content(ChatAction.COPY_ANSWER), f"copy_reply({number})")
    return UsageLine(
        verbatim(usage, "usage" if usage else "no-usage"),
        HintLine(copy, classes="copy"),
        classes="usage-line aside",
    )


class ChatApp(Framed[Switch | ToSearch | None]):
    """A chat about the files of one session, with its sources below it."""

    CSS = (
        FRAME_CSS
        + """
    #main { height: 1fr; layout: vertical; }
    #messages { height: 1fr; padding: 0 1; }
    #turns { height: auto; min-height: 100%; }
    .failed MarkdownBlock { color: $error; }
    .said { height: auto; }
    .who { width: 5; color: $text-muted; text-style: bold; }
    .who.ish { color: $accent; }
    .said > .question, .said > Markdown { width: 1fr; }
    #messages Markdown { margin: 0; padding: 0; }
    .question { margin: 0 0 1 0; }
    .aside { color: $text-muted; margin: 0 0 1 5; }
    .usage-line { height: auto; }
    .usage-line > Static { width: 1fr; }
    .usage-line > .copy { width: auto; color: $accent; }
    #side { height: auto; }
    #sources-box { height: auto; }
    #sources, #sources:focus {
        height: auto;
        max-height: 3;
        border: none;
        padding: 0;
        background: $background;
        background-tint: $background 0%;
    }
    #filters-box { height: auto; padding: 0; }
    .field.large TextArea { height: 1fr; scrollbar-size-vertical: 1; }
    #slash {
        display: none;
        height: auto;
        border: round $accent;
        border-title-color: $accent;
        padding: 0;
        background: $background;
        background-tint: $background 0%;
    }
    #slash.shown { display: block; }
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
    #preview {
        display: none;
        height: 1fr;
        padding: 0 1;
        overflow-y: auto;
    }
    #side.grown #preview { display: block; }
    #main.wide { layout: horizontal; }
    #main.wide #messages { width: 1fr; }
    #main.wide #side { height: 1fr; }
    #main.wide #preview { display: block; }
    """
    )

    FIELD = "#question"
    SINGLE = False
    PREVIEW = "#preview"
    SECOND = "#side"
    STACK_PERCENT = 66
    # The least share still shows a source above its text.
    STACK_BOUNDS = (40, 80)
    KEY_HELP = CHAT_KEYS
    STANDARD_HELP = CHAT_STANDARD_KEYS
    VIM_HELP = CHAT_VIM_KEYS
    SHARED_HELP: ClassVar = {
        Shared.OPEN: HelpGroup.SOURCES,
        Shared.COPY: HelpGroup.SOURCES,
        Shared.ASK: HelpGroup.QUESTION,
        Shared.KEYS: HelpGroup.VIEW,
    }
    SHARED_ACTIONS: ClassVar = {
        Shared.OPEN: "open_source",
        Shared.COPY: "copy_place",
        Shared.ASK: "send",
        Shared.KEYS: KEYS_ACTION,
    }

    BINDINGS: ClassVar = [
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+c", "interrupt", "Quit"),
        ("pageup", "page(-1, 1)", "Page up"),
        ("pagedown", "page(1, 1)", "Page down"),
        ("ctrl+n", "new_chat", "New chat"),
        ("ctrl+o", "open_source", "Open source"),
        ("ctrl+s", "toggle_sources", "Sources"),
        ("ctrl+f", "filters", "Filters"),
        ("ctrl+l", "chats", "Chats"),
        # Priority, so the window ends before the field takes the text after the key.
        Binding(SEARCH_KEY, "search", SEARCH_HELP, priority=True),
        (LARGE_KEY, "large", LARGE_HELP),
        # Priority, because the question field deletes to its end with
        # ctrl+k. A terminal sends ctrl+j as a line feed, which Textual
        # reads as ctrl+j, and Enter as a carriage return.
        Binding("ctrl+j", "aside(1)", "Next source", priority=True),
        Binding("ctrl+k", "aside(-1)", "Previous source", priority=True),
        Binding("escape", "escape", "Cancel edit", show=False),
        # Priority, so the list of the commands takes the key before the
        # question field and the window. Each skips while no list shows.
        Binding("up", "slash(-1)", "Previous command", show=False, priority=True),
        Binding("down", "slash(1)", "Next command", show=False, priority=True),
        Binding("tab", "slash_pick(0)", "Take command", show=False, priority=True),
        Binding("enter", "slash_pick(1)", "Take command", show=False, priority=True),
        # Priority, so the focus moves before the window reads the next key.
        Binding("tab", "step_focus(1)", "Next box", show=False, priority=True),
        Binding(
            "shift+tab", "step_focus(-1)", "Previous box", show=False, priority=True
        ),
        Binding("escape", "slash_close", "Close commands", show=False, priority=True),
    ]

    def __init__(
        self,
        session: Session,
        *,
        brief: bool = False,
        narrowing: Mapping[str, object] | None = None,
        theme: str = "",
        environ: Mapping[str, str] | None = None,
        run: Run = programs.run,
        leave: Callable[[], AbstractContextManager[Any]] | None = None,
        open_default: Start = start,
        resumed: StoredChat | None = None,
        notice: str = "",
        saved: set[str] | None = None,
        tree: Path | None = None,
        config: str | Path | None = None,
        refresher: "Refresher | Refresh | None" = None,
        question: str = "",
        places: Places | None = None,
        carried: Carried = NOTHING,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Chat about the files of *session*.

        *question* is asked as soon as the window opens. The picker
        passes the query of a search that way.

        *tree* is the path the settings of the chat were loaded from, and
        *config* the config file the command line named. The chat keeps
        its theme and writes an option against them. A chat of a server
        has no tree here, and reads the configuration of the working
        directory. *refresher* refreshes the index of a tree here on a
        thread, from the first frame. *places* is what the program has
        open, and *carried* what the window before this one gives it. A
        place that showed before goes on with its chat. *clock* times the notice of
        the key that quits.
        """
        environ = os.environ if environ is None else environ
        super().__init__(
            session.settings,
            tree or Path.cwd(),
            theme=theme,
            config=config,
            environ=environ,
            run=run,
            leave=leave,
            open_default=open_default,
            places=places,
            carried=carried,
        )
        kept = Kept() if places is None else places.kept
        if places is None:
            self.place = of(session)
        # The kept chats that /chats listed last, which /resume numbers.
        self._listed: list[StoredChat] = []
        # The kept chat that the window goes on with when it opens, and
        # what the window says when it opens.
        self._resumed = resumed or kept.chat
        self._question = question
        # The line of the handed-over question and its note, while it waits.
        self._waiting: tuple[Horizontal, Static] | None = None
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
            filters=filters if kept.filters is None else kept.filters,
            model=kept.model,
            on_title=self._title_landed,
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
        # One daemon thread asks the model, as the picker searches on one,
        # and one fetches the types and labels, so neither waits on the other.
        self._asker = DaemonWorker("ish-chat")
        self._lister = DaemonWorker("ish-chat-filters")
        # The source of each line of the list, and None for a question.
        self._sources: list[Chunk | None] = []
        # The sources of the turns of a kept chat, which keeps no text,
        # each with its lines once read again, and the time the kept chat
        # began.
        self._kept: dict[Chunk, KeptText | None] = {}
        # The sources of a kept chat read now, so a mark during a read
        # starts no second one, and the chat each read is for.
        self._reading: set[Chunk] = set()
        self._kept_round = 0
        self._since = 0.0
        # True while a reply runs: the chat takes no new turn until it ends,
        # or until the person stops it.
        self.answering = False
        # The reply that runs, or the last one that ran.
        self._reply_run: RunningReply | None = None
        # The rows of the tall and of the short list of sources that the
        # person set, or None for the size that ish gives.
        self.list_lines = carried.list_lines
        self.short_lines = carried.short_lines
        # Whether ctrl+s made the list tall or short. None follows the
        # width: tall when wide, short when narrow.
        self.grown = carried.grown
        # Whether ctrl+g made the question field large.
        self.large = carried.large
        # The wait of a click on a source for a second click.
        self._showing: Timer | None = None
        # The first question of the chat, which names it, and the Markdown
        # of the last reply, new or kept, which yy copies through
        # copy_text().
        self._title = ""
        self._answer = ""
        # The Markdown of each reply with a copy below it, by its number.
        self._answers_shown: list[str] = []
        # The lines of the list of the commands, the values each list of
        # values holds, and the text whose list Esc closed.
        self._slash: list[Suggestion] = []
        # True once the arrows moved the mark, so Enter runs a choice.
        self._slash_moved = False
        self._values: dict[str, list[str]] = {TYPES: [], LABELS: [], MODELS: []}
        # Each name that the tree gave to a filter list since the chat opened.
        self._from_tree: dict[str, set[str]] = {name: set() for name, _ in TICK_LISTS}
        self._models_asked = False
        self._closed_for: str | None = None
        # The text of the field that the list of the commands saw last.
        self._slash_line = ""
        self._refresher = refresher
        # The step of the refresh that runs, which the status line shows,
        # or None. The pace comes from the steps the refresh gave.
        self._refreshing: str | None = None
        # The state of the index once a refresh ended, or None before.
        self._index: Index | None = None
        self._pacer = Pacer()
        # True once the refresh read or embedded a file.
        self._refresh_worked = False
        self._clock = clock
        # The time the notice of the key that quits showed last, or None.
        self._quit_key_shown: float | None = None
        # When the notice of the answer that runs showed, and the last press since.
        self._leave_asked: float | None = None
        self._leave_pressed = 0.0
        # True while the chat asks whether to leave turns that no store keeps.
        self._confirming = False

    def compose(self) -> ComposeResult:
        yield StatusLine(id="status")
        with Container(id="main"):
            with Replies(id="messages", classes="box"):
                # At least as tall as the box, so a short chat starts at
                # the top. The anchor of the box puts its end at the bottom.
                yield Turns(id="turns")
            with Vertical(id="side"):
                # Hidden until ctrl+f. Its heading names what is ticked.
                with Filters(id="filters-box"):
                    filters = self.conversation.chat.filters
                    for name, title, widget in (
                        ("type", "Type", "types"),
                        ("label", "Label", "labels"),
                    ):
                        yield Static(title, classes="filter-title")
                        yield TickList(
                            *(
                                (plain_line(value), value, True)
                                for value in getattr(filters, name)
                            ),
                            id=widget,
                        )
                with Vertical(id="sources-box", classes="box"):
                    yield ResultList(id="sources")
                yield SourcePane("", id="preview", classes="box")
        yield ResultList(id="slash")
        with Horizontal(id="ask-box", classes="field"):
            yield Static(self.modes.glyph, id="prompt")
            yield QuestionField(placeholder=PLACEHOLDER, id="question")
        yield HintLine(id="keys")

    async def on_mount(self) -> None:
        """Take the theme of the settings, the question field, and a kept chat."""
        self.take_theme()
        self.follow_focus()
        messages = self.query_one("#messages", VerticalScroll)
        messages.border_title = "Chat"
        hello = "\n".join([ask_about(self.place.name), "", *CHAT_HINTS])
        self._turns().say(Content.styled(hello, "$text-muted"))
        show_on_border(messages, Hint("^l", ChatAction.CHATS, "chats"))
        sources = self.query_one("#sources-box")
        sources.border_title = "Sources"
        self.query_one("#preview", Static).border_title = "Source"
        self.query_one("#ask-box").border_title = "Ask"
        self.query_one("#slash").border_title = "Commands"
        self.query_one("#filters-box").display = False
        self.write_field(self.carried.text)
        self.field.focus()
        self.show_side()
        # Keep the end of the chat in view as a reply grows. A scroll of the
        # person lets go of it, and a scroll back to the end takes it again.
        messages.anchor()
        self._fit(self.size)
        self._show_ticked()
        self.show_keys()
        self.run_worker(self.load_filters(), exclusive=True, group="filters")
        if self._refresher is not None:
            self._refresher.start(
                on_step=self._refresh_step,
                on_ready=self._refresh_ready,
                on_error=self._refresh_failed,
                on_model_error=self._model_failed,
                name="ish-refresh",
            )
        else:
            load_readers()
        if self._resumed is not None:
            await self.go_on(self._resumed)
        if self._question and self._refresher is None:
            await self._ask_handed_over()
        elif self._question:
            await self._show_waiting()
        if self._notice:
            self.notify(self._notice, markup=False)
        if self.carried.notice:
            self.notify(self.carried.notice, markup=False)

    def on_unmount(self) -> None:
        """Let the threads go. They are daemons, so quitting never waits.

        Nobody reads the answer that runs, so stop its cost too.
        """
        self.conversation.stop()
        self._asker.stop()
        self._lister.stop()
        if self._refresher is not None:
            self._refresher.stop()

    def on_resize(self, event: events.Resize) -> None:
        """Lay the panes out again for the new width of the terminal."""
        self._fit(event.size)
        # The window has its new size once it has drawn, and the bar fits it.
        self.call_after_refresh(self.show_keys)

    def _fit(self, size: Size) -> None:
        """Stand the replies and the sources side by side at ``WIDE`` columns."""
        self._wide = size.width >= WIDE
        self._height = size.height
        self.query_one("#main").set_class(self._wide, "wide")
        self.lay_panes()
        self.show_keys()
        self.show_status()

    @property
    def tall(self) -> bool:
        """Return True when the list of sources is tall."""
        return self._wide if self.grown is None else self.grown

    def shares_rows(self) -> bool:
        """Return True below the replies when the marked source shows too.

        The short list alone takes the rows it needs.
        """
        return not self._wide and self.tall

    def _field_rows(self) -> int:
        """Return the rows of the question field with its border.

        A large field leaves ``KEPT_ROWS`` to the panes, and the open list of
        the commands its rows. A short window has no room for a large one.
        """
        if not self.large:
            return FIELD_ROWS
        room = self._height - (FRAME_ROWS - FIELD_ROWS) - KEPT_ROWS
        most = room - self._slash_rows()
        return max(FIELD_ROWS, min(self._height * LARGE_PERCENT // 100, most))

    def _slash_most(self) -> int:
        """Return the most rows of the list of the commands with its border.

        When ctrl+g made the field large, the list leaves ``KEPT_ROWS`` to the
        panes too. It shows one command at least.
        """
        if not self.large:
            return SLASH_ROWS
        room = self._height - FRAME_ROWS - KEPT_ROWS
        return max(SLASH_LEAST, min(SLASH_ROWS, room))

    def _slash_rows(self) -> int:
        """Return the rows that a large field gives to the commands. Closed, none."""
        if not self.large or not self._slash:
            return 0
        return min(len(self._slash) + 2, self._slash_most())

    def _pane_rows(self) -> int:
        """Return the rows that the field, and its commands, leave to the panes."""
        frame_rows = FRAME_ROWS - FIELD_ROWS
        return self._height - frame_rows - self._field_rows() - self._slash_rows()

    def _crowded(self) -> bool:
        """Return True when the sources give up rows, so the replies keep theirs."""
        return self._field_rows() > FIELD_ROWS or self._slash_rows() > 0

    def lay_panes(self) -> None:
        """Lay out the question field, the sources, and the marked source.

        A list with a size that the person set keeps it. Any other list is
        as tall as its rows, up to the size that ish gives. Below the
        replies, the sources leave them their rows when the field is large.
        The open list of the commands takes its rows from a large field.
        """
        super().lay_panes()
        rows = self._field_rows()
        large = rows > FIELD_ROWS
        box = self.query_one("#ask-box")
        box.styles.height = rows
        box.set_class(large, "large")
        self.query_one(QuestionField).soft_wrap = large
        self._show_ask_border()
        side = self.query_one("#side")
        # One source in its border takes three rows.
        most = max(3, self._pane_rows() - PANE_ROWS)
        side.styles.max_height = most if self._crowded() and not self._wide else None
        self.query_one("#slash").styles.max_height = self._slash_most()
        side.set_class(self.tall, "grown")
        styles = self.query_one("#sources", OptionList).styles
        styles.max_height = self._list_rows()
        styles.height = None if self._set_rows() is None else self._list_rows()

    def _set_rows(self) -> int | None:
        """Return the rows that the person gave the list as it is now, or None."""
        return self.list_lines if self.tall else self.short_lines

    def _list_rows(self) -> int:
        """Return the most rows of the list. The pane beside it keeps some too."""
        rows = self._set_rows()
        if rows is None:
            short = max(SHORT_LINES, self._height // SHORT_SHARE)
            rows = LIST_LINES if self.tall else short
        room: float = self._pane_rows()
        if self.shares_rows():
            most = room - PANE_ROWS if self._crowded() else room
            room = min(room * self.stack_percent / 100, most)
        # The border of the list takes two rows.
        return max(1, min(rows, int(room) - PANE_ROWS - 2))

    def _shown_rows(self) -> int:
        """Return the rows that the list shows. An empty list counts as full."""
        rows = self._list_rows()
        if self._set_rows() is not None:
            return rows
        return min(rows, len(self._sources)) or rows

    def set_list(self, rows: int) -> None:
        """Give the list *rows* rows, tall or short as it is now."""
        low, high = LIST_BOUNDS
        rows = max(low, min(high, rows))
        if self.tall:
            self.list_lines = rows
        else:
            self.short_lines = rows
        self.lay_panes()

    def edges(self) -> list[Edge]:
        """Return the border of the replies, and the one below the list."""
        replies = self.query_one("#messages").region
        side = self.query_one("#side").region
        box = self.query_one("#sources-box").region
        preview = self.query_one("#preview").region
        rows = self.query_one("#sources").size.height
        if self._wide:
            beside = (right_of(replies), left_of(box), left_of(preview))
            first = Edge(beside, True, -1, side.width, self.share_cells)
        else:
            between = (bottom_of(replies), top_of(box))
            if not self.tall:
                return [Edge(between, False, -1, rows, self.set_list)]
            first = Edge(between, False, -1, side.height, self.share_cells)
        below = (bottom_of(box), top_of(preview))
        return [first, Edge(below, False, 1, rows, self.set_list)]

    def show_status(self) -> None:
        """Write the status line: the chat, the refresh, the side, and the model."""
        chat = self.conversation.chat
        settings = self.session.settings
        model = (
            chat.model or settings.answer_model or settings.language_model or "no model"
        )
        tree = plain_line(self.place.name) if self.place.host is None else ""
        left = Content.assemble(
            ("ish chat", "bold $accent"),
            "  ",
            (f"{tree}  " if tree else "", "$foreground"),
            (
                plain_line(self._title) or "a new chat",
                "$foreground" if self._title else "$text-muted",
            ),
        )
        refreshing: list[tuple[str, str]] = []
        if self.opening is not None:
            refreshing = [(self.opening_words(), "$warning")]
        elif self._refreshing:
            refreshing = [(f"{plain_line(self._refreshing)}…", "$warning")]
        elif self._index is not None:
            level = "$success" if self._index is Index.UP_TO_DATE else "$warning"
            refreshing = [(index_words(self._index), level)]
        if refreshing:
            refreshing.append(("  ·  ", "$text-disabled"))
        right = Content.assemble(
            "  ",
            *mode_part(self.modes),
            *refreshing,
            side_part(self.place),
            (plain_line(f" · {model}"), "$text-muted"),
        )
        self.query_one(StatusLine).show(left, right)

    def _from_thread(self, callback: Callable[..., Any], *arguments: Any) -> None:
        """Hand *callback* to the loop of the window, from another thread.

        A window that closed before the call, or as it came, has nothing
        to show it in, so drop the call.
        """
        if not self.is_running:
            return
        try:
            self.call_from_thread(callback, *arguments)
        except RuntimeError:
            # The window stopped between the test and the call.
            return

    def _title_landed(self, chat_id: str, title: str) -> None:
        """Hand a title that the rerank model wrote to the loop of the window.

        It comes on the thread of the title. The store holds the title
        when the window closed before it came.
        """
        self._from_thread(self.show_title, chat_id, title)

    def _refresh_step(self, step: Progress) -> None:
        """Hand a step of the refresh to the status line, from its thread.

        The refresh of another program can take hours, so the question that
        the picker handed over does not wait for it.
        """
        if changes_the_index(step):
            self._refresh_worked = True
        self._from_thread(self.show_refresh, self._pacer.describe(step))
        if step.stage == progress.WAIT:
            self._from_thread(self.call_later, self._ask_handed_over)

    def _refresh_ready(self, reach: "Reach") -> None:
        """Say that the refresh ended, from its thread."""
        self._from_thread(self.refreshed, state_of(reach))
        if reach.empty:
            self._from_thread(self.show_missing, str(reach.missing))
        said = reach.missing if self.arrived else None
        for text in (said, reach.left, reach.aged):
            if text is not None:
                self._from_thread(self.show_notice, text)

    def _refresh_failed(self, error: Exception) -> None:
        """Say that the refresh failed, from its thread."""
        self._from_thread(self.show_refresh_failed, str(error))

    def _model_failed(self, error: Exception) -> None:
        """Say that the embedding model did not load, from the thread of the refresh."""
        self._from_thread(self.show_model_failed, model_failed(error))

    def show_model_failed(self, text: str) -> None:
        """Say *text*, why the embedding model did not load, in a notice."""
        self.notify(text, severity="warning", markup=False)

    def show_missing(self, text: str) -> None:
        """Say in an empty chat that the tree has no index. *text* says it."""
        self._turns().say(reason(text))

    def show_notice(self, text: str) -> None:
        """Say *text*, what the index that opened lacks, in a notice."""
        self.notify(plain(text), severity="warning", markup=False)

    def show_refresh(self, step: str) -> None:
        """Show *step*, what the refresh of the index does now, on the status line."""
        self._refreshing = step
        if self._waiting is not None:
            self._waiting[1].update(plain(waiting_note(step)))
        self.show_status()

    async def _show_waiting(self) -> None:
        """Show the handed-over question as the line of the person, with a note.

        The note says that the question waits for the index, and what the
        index does. The question stays out of the field, which is the
        person's own.
        """
        asked = said("you", verbatim(self._question, "question"))
        note = verbatim(waiting_note(self._refreshing), "aside")
        self._waiting = (asked, note)
        await self._turns().mount(asked, note)
        self.query_one("#messages", VerticalScroll).scroll_end(animate=False)

    async def _ask_handed_over(self) -> None:
        """Ask the question that the picker handed over, once, as a question.

        With a refresh behind the chat, the question waits for its end, or
        for the first question that the person sends. The session then
        holds its chunks, and its reach is no longer stale. When the refresh
        waits for another program, the question reads what is stored. The
        text is a question, so no command or quit word of the field reads it.
        """
        question, self._question = self._question, ""
        if not question:
            return
        if self._waiting is not None:
            for widget in self._waiting:
                await widget.remove()
            self._waiting = None
        conversation = self.conversation
        self._start_reply(
            question,
            lambda write, step, stop: conversation.reply(question, write, step, stop),
        )

    def refreshed(self, state: Index) -> None:
        """Take the step off the status line, and say when the index changed."""
        self._refreshing = None
        self._index = state
        self.call_later(self._ask_handed_over)
        self.show_status()
        if self._refresh_worked and state is Index.UP_TO_DATE:
            self.notify(UP_TO_DATE)

    def show_refresh_failed(self, error: str) -> None:
        """Take the step off the status line, and say why the refresh failed."""
        self._refreshing = None
        self._index = Index.FAILED
        self.call_later(self._ask_handed_over)
        self.show_status()
        self.notify(
            refresh_failed(error),
            severity="error",
            markup=False,
        )

    def show_title(self, chat_id: str, title: str) -> None:
        """Name the chat *chat_id* by *title* on the status line, while it runs."""
        if self.conversation.chat.id == chat_id:
            self._title = title
            self.show_status()

    def action_step_focus(self, step: int) -> None:
        """Give the focus to the next box, or to the previous one."""
        self.modes.pending = ""
        if step > 0:
            self.screen.focus_next()
        else:
            self.screen.focus_previous()

    def _on_the_sources(self) -> bool:
        """Return True while the list of sources has the focus of the window.

        A screen such as F1 has a focus of its own, and leaves this one.
        """
        return self.screen_stack[0].focused is self.query_one("#sources")

    def focus_moved(self, before: Widget | None, now: Widget | None) -> None:
        """Name what Enter does, which opens a source from the list of sources."""
        super().focus_moved(before, now)
        if self.query_one("#sources") in (before, now):
            self.show_keys()
            self._show_ask_border()

    def show_keys(self) -> None:
        """Write the key bar: each key the chat answers in its mode."""
        normal = self.modes.normal
        bound = self.shared_keys(normal=normal)
        if self._on_the_sources():
            bound[Shared.OPEN] = bound.pop(Shared.ASK)
        elif self.places is not None and not self._wide:
            # The box of the question names Enter too. Its cells hold the way
            # back to the search in 80 columns.
            del bound[Shared.ASK]
        shared = shared_hints(bound, self.SHARED_ACTIONS, page=self.opens_page)
        if self.places is not None:
            shared.append(Hint("^r", "tree", "places"))
            shared.append(Hint(bar_key(SEARCH_KEY), SEARCH_BAR, "search"))
        # The normal mode keeps the way to more sources longest. The box of the
        # replies names the key of the kept chats too.
        sources = Hint(
            "^s",
            "fewer sources" if self.tall else "more sources",
            "toggle_sources",
            7 if normal else 4,
        )
        moves: list[Hint] = []
        ends = [Hint("^q", "quit", "quit")]
        if normal:
            moves = [
                Hint("j/k", "scroll", "move(1)", 3),
                Hint("J/K", "sources", "aside(1)", 3),
            ]
            ends = [Hint("i", "insert", "insert"), Hint("q", "quit", "quit")]
        keys = [
            *shared,
            *self.chat_hints(normal=normal),
            sources,
            *moves,
            RESIZE,
            Hint("^t", "theme", "cycle_theme"),
            *ends,
        ]
        self.key_bar(keys, front=len(shared), back=len(ends))

    def chat_hints(self, *, normal: bool) -> list[Hint]:
        """Return the actions of a chat for the key bar, in the order of ``ChatAction``.

        The box of the question names the key that stops an answer, and
        ``/copy`` has a key in the normal mode of vim alone.
        """
        found = {
            ChatAction.COMMANDS: ("", "", 0) if normal else ("/", "commands", 3),
            ChatAction.CHATS: ("^l", "chats", 6),
            ChatAction.NEW: ("^n", "new_chat", 5),
            ChatAction.FILTERS: ("^f", "filters", 2),
            ChatAction.COPY_ANSWER: ("yy", "copy", 2) if normal else ("", "", 0),
            ChatAction.LARGE: (bar_key(LARGE_KEY), "large", 1),
        }
        return [
            Hint(found[action][0], action, *found[action][1:])
            for action in ChatAction
            if action in found and found[action][0]
        ]

    def shared_keys(self, *, normal: bool) -> dict[Shared, str]:
        """Return the key of each shared action the chat answers."""
        if normal:
            return {
                Shared.OPEN: "o",
                Shared.COPY: "ctrl+y",
                Shared.ASK: "enter",
                Shared.KEYS: "?",
            }
        return {
            Shared.OPEN: "ctrl+o",
            Shared.COPY: "ctrl+y",
            Shared.ASK: "enter",
            Shared.KEYS: "f1, ctrl+/",
        }

    def _turns(self) -> Turns:
        """Return the container of the questions and the replies."""
        return self.query_one("#turns", Turns)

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

        Keep each value that is ticked, so a choice is never lost. Keep also each
        value that the tree never listed, such as one of the command line, so it
        stays where the person sees it. Drop any other value that the tree no
        longer has.
        """
        loop = asyncio.get_running_loop()
        try:
            names = await self._lister.submit(loop, self._names)
        except Exception as exc:
            self.notify(
                f"Cannot fetch the types and labels: {exc}",
                severity="warning",
                markup=False,
            )
            return
        self._values[TYPES] = names["type"]
        self._values[LABELS] = names["label"]
        for name, widget in TICK_LISTS:
            listed = self.query_one(widget, SelectionList)
            gone = self._from_tree[name].difference(names[name], listed.selected)
            self._from_tree[name].update(names[name])
            for index in reversed(range(listed.option_count)):
                if listed.get_option_at_index(index).value in gone:
                    listed.remove_option_at_index(index)
            have = {
                listed.get_option_at_index(i).value for i in range(listed.option_count)
            }
            listed.add_options(
                [
                    (plain_line(value), value)
                    for value in names[name]
                    if value not in have
                ]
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
        """Name the filters and the pins of the chat on their heading and Ask box."""
        chat = self.conversation.chat
        # A filter holds what the person typed, such as a pattern with [ ],
        # so the heading and the border take it as text, not as markup.
        self.query_one("#filters-box", Collapsible).title = as_text(
            filters_line(chat.filters, chat.pins)
        )
        self._show_ask_border()

    def _show_ask_border(self) -> None:
        """Name the line of a small field, the filters, the pins, and the key.

        The key is Enter, or the one that stops while an answer runs.
        """
        chat = self.conversation.chat
        field = self.query_one(QuestionField)
        count = field.document.line_count
        row = field.cursor_location[0] + 1
        hidden = count > 1 and not field.soft_wrap
        show_on_border(
            self.query_one("#ask-box"),
            f"line {row} of {count}" if hidden else "",
            steering_words(chat.filters, chat.pins),
            self._ask_key(),
        )

    def _ask_key(self) -> Hint | str:
        """Return the key of the box, and what it does now.

        Return no key while Enter opens a source of the list.
        """
        if not self.answering:
            return "" if self._on_the_sources() else Hint("↵", "send", "send")
        keys = "esc" if self._stops_on_escape() else "esc esc"
        return Hint(keys, ChatAction.STOP, "stop")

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
                [(plain_line(value), value) for value in wanted if value not in have]
            )
            listed.deselect_all()
            for value in wanted:
                listed.select(value)
        self._show_ticked()

    def action_side(self, change: int) -> None:
        """Give the sources *change* percent more of the window, or less.

        A short list below the replies has no share, so it gets a row more
        or a row less.
        """
        if self._wide or self.tall:
            super().action_side(change)
        else:
            self.action_list(1 if change > 0 else -1)

    def action_list(self, change: int) -> None:
        """Give the list of sources *change* more rows than it shows, or fewer."""
        self.set_list(self._shown_rows() + change)

    def action_large(self) -> None:
        """Make the question field large, or small again."""
        self.large = not self.large
        self.lay_panes()

    def action_filters(self) -> None:
        """Show the filters, and move to the list of types, or fold them away.

        Read the names again as the lists show, because a refresh of another
        process can bring new labels while the chat stays open.
        """
        box = self.query_one("#filters-box", Collapsible)
        box.collapsed = not box.collapsed
        box.display = not box.collapsed
        if not box.collapsed:
            self.query_one("#types", SelectionList).focus()
            self.run_worker(self.load_filters(), exclusive=True, group="filters")

    # ------------------------------------------------------------------
    # The list of the commands
    # ------------------------------------------------------------------

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        """Show the commands that the question starts, as the person types."""
        self._show_ask_border()
        self.show_slash(self.field.value)

    def on_text_area_selection_changed(self, event: TextArea.SelectionChanged) -> None:
        """Name the line that a small field shows, as the cursor moves."""
        self._show_ask_border()

    def show_slash(self, line: str) -> None:
        """List the commands, or the values of one, that *line* starts.

        The normal mode of vim shows no list, because a key is a command
        there. Esc closes the list until the text changes.
        """
        if line != self._closed_for:
            self._closed_for = None
        found: list[Suggestion] = []
        if not self.modes.normal and self._closed_for is None:
            found = suggestions(line, OFFERED, self._values)
        if line.startswith("/model ") and not self._models_asked:
            self._models_asked = True
            self.run_worker(self._load_models(), group="models")
        seen, self._slash_line = self._slash_line, line
        if starts_values(line, seen, "/label"):
            self.run_worker(self._load_labels(), exclusive=True, group="filters")
        before, self._slash = self._slash_rows(), found
        if self._slash_rows() != before:
            self.lay_panes()
        listed = self.query_one("#slash", OptionList)
        listed.clear_options()
        listed.add_options(
            [Option(Row(command_line(s.label, s.detail))) for s in found]
        )
        listed.set_class(bool(found), "shown")
        mark = first_mark(line)
        listed.highlighted = mark if found and mark >= 0 else None
        self._slash_moved = False

    async def _load_models(self) -> None:
        """Offer the models the session names for ``/model``, behind the chat."""
        loop = asyncio.get_running_loop()
        try:
            names = await self._lister.submit(loop, self.session.models)
        except Exception as exc:
            self.notify(f"Cannot name the models: {exc}", severity="warning")
            return
        self._values[MODELS] = list(names)
        self.show_slash(self.field.value)

    async def _load_labels(self) -> None:
        """Offer the labels that the tree holds now, for ``/label``."""
        await self.load_filters()
        self.show_slash(self.field.value)

    def _slash_open(self) -> bool:
        """Return True while the list of the commands shows for the question field."""
        return bool(self._slash) and self.focused is self.field

    def action_slash(self, step: int) -> None:
        """Mark the next or the previous line of the list, and stop at its ends."""
        if not self._slash_open():
            raise SkipAction()
        listed = self.query_one("#slash", OptionList)
        current = listed.highlighted
        start = -1 if current is None else current
        listed.highlighted = max(0, min(len(self._slash) - 1, start + step))
        self._slash_moved = True

    async def action_slash_pick(self, enter: int) -> None:
        """Take the marked line of the list into the field, and send it on Enter.

        Tab takes the marked line, or the first. Enter sends a whole
        command, or a line the arrows chose, as ``picked()`` decides, and
        else finishes the name.
        """
        if not self._slash_open():
            raise SkipAction()
        field = self.query_one(QuestionField)
        marked = self.query_one("#slash", OptionList).highlighted
        text, send = picked(
            field.value,
            self._slash,
            -1 if marked is None else marked,
            enter=bool(enter),
            moved=self._slash_moved,
        )
        if text != field.value:
            self.write_field(text)
        field.cursor_position = len(text)
        self.show_slash(text)
        if send:
            self.show_slash("")
            field.action_submit()

    def action_commands(self) -> None:
        """List the commands, as ``/`` at the start of a question does.

        An open list stays as it is, and a list that Esc closed opens again.
        """
        self.field.focus()
        if self.field.value not in ("", "/"):
            self.notify("Send or clear the question first. A command stands alone.")
        elif not self._slash:
            self._closed_for = None
            self.write_field("/")
            self.show_slash("/")

    async def action_send(self) -> None:
        """Send the question, or take the marked command, as Enter does."""
        self.field.focus()
        try:
            await self.action_slash_pick(1)
        except SkipAction:
            self.query_one(QuestionField).action_submit()

    def action_slash_close(self) -> None:
        """Close the list of the commands, and keep the mode of the field."""
        if not self._slash_open():
            raise SkipAction()
        self._closed_for = self.field.value
        self.show_slash(self._closed_for)

    def show_mode(self) -> None:
        """Show the mode, and the list of the commands in the insert mode alone."""
        super().show_mode()
        self._show_ask_border()
        self.show_slash(self.field.value)

    def action_interrupt(self) -> None:
        """Stop the answer that runs, or end the chat with the exit code 130.

        An answer that ends as the key comes takes the key, so the chat does
        not end by an accident of time.
        """
        if self.answering:
            self.stop_answer()
        else:
            self.exit(return_code=130)

    def action_stop(self) -> None:
        """Stop the answer that runs, from any mode."""
        self.stop_answer()

    def stop_answer(self) -> None:
        """Stop the answer that runs, and take the next question at once.

        The thread that asks can still wait for the end of a call. The next
        question then waits for that thread, and the window does not.
        """
        said_now = self.conversation.stop()
        if not said_now or self._reply_run is None:
            return
        self._reply_run.end(said_now)
        self._answers(False)

    def _answers(self, running: bool) -> None:
        """Say whether an answer runs, and name the key of the box."""
        self.answering = running
        self._leave_asked = None
        self._show_ask_border()

    def _stops_on_escape(self) -> bool:
        """Return True when Esc stops the answer, and does nothing else first."""
        types = self.modes.inserts and not self.away_from_the_field()
        return self.answering and not types

    def action_escape(self) -> None:
        """Cancel an edit, leave the insert mode, stop the answer, or name the key.

        Esc never ends the chat. It cancels an edit. While an answer runs, it
        stops the answer. Under vim, Esc of the insert mode goes to the normal
        mode first, and the next Esc stops. Esc on the list of
        sources or the filters gives the focus back to the question, in
        the normal mode under vim. When Esc has nothing else to do, a notice
        names the key that quits. While another place opens, Esc stops
        that wait and does nothing else.
        """
        if self.settle():
            return
        edited = self.editing
        if edited:
            self.action_cancel_edit()
        elif self._stops_on_escape():
            self.stop_answer()
            return
        away = self.away_from_the_field()
        if self.modes.vim and (away or not self.modes.normal):
            self.action_normal()
        elif away:
            self.field.focus()
        elif not edited:
            self.show_quit_key()

    def action_cancel(self) -> None:
        """Run Esc of the normal mode in the field as each other Esc of the chat."""
        self.action_escape()

    def show_quit_key(self) -> None:
        """Name the key that quits, once while the notice shows.

        The normal mode of vim quits on ``q``, and the insert mode and
        ``standard`` on ctrl+q.
        """
        now = self._clock()
        shown = self._quit_key_shown
        if shown is not None and now - shown < QUIT_KEY_SECONDS:
            return
        self._quit_key_shown = now
        key = "q" if self.modes.normal else "ctrl+q"
        self.notify(QUIT_KEY.format(key), timeout=QUIT_KEY_SECONDS)

    async def on_question_field_submitted(self, event: QuestionField.Submitted) -> None:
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
        if line == SEARCH_COMMAND:
            self.action_search()
            return
        # The handed-over question was asked first, so the screen shows the
        # questions in the order they were asked.
        await self._ask_handed_over()
        if self.answering:
            # Keep the line, so the person can send it after the reply.
            self.notify(WAIT)
            return
        if command_of(line)[0] in PLACES:
            # A line that the chat refuses stays, so the person can change it.
            if self.change_place(*command_of(line)):
                event.field.value = ""
                self.modes.sent()
                self.editing = False
            return
        event.field.value = ""
        self.modes.sent()
        editing, self.editing = self.editing, False
        conversation = self.conversation
        word, value = command_of(line)
        if editing and not line.startswith("/"):
            if len(conversation.chat.turns) <= 1:
                # The edit takes the place of the first question, which
                # names the chat.
                self._title = line
                self.show_status()
            self._start_reply(
                line,
                lambda write, step, stop: conversation.edit(line, write, step, stop),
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
            self.begin_edit()
        elif word in STEERING:
            self.steer(word, value)
        elif word in KEEPING:
            await self.keep(word, value)
        elif word == ABOUT:
            await self.about(line, value)
        elif word == "/copy":
            self.action_copy()
        elif line == "/chats":
            await self.show_kept()
        elif word == "/resume":
            await self.resume(line.split()[1:])
        elif line.startswith("/"):
            self.notify(
                f"{line} is no command. Use {', '.join(COMMANDS)}.", markup=False
            )
        else:
            self._start_reply(
                line,
                lambda write, step, stop: conversation.reply(line, write, step, stop),
            )

    def change_place(self, word: str, value: str) -> bool:
        """Run ``/tree`` or ``/server``. Return False when the chat refuses it."""
        if self.places is None:
            self.notify(ONE_PLACE)
        elif word == "/tree" and not value:
            self.action_places()
        elif word == "/tree":
            try:
                place = tree_at(value)
            except NoFolder as exc:
                self.notify(str(exc), severity="warning", markup=False)
                return False
            return self.go(place)
        else:
            try:
                place = self.places.server_at(value)
            except NoServer as exc:
                self.notify(str(exc), severity="warning", markup=False)
                return False
            return self.go(place)
        return True

    def action_search(self) -> None:
        """Go back to the search. While an answer runs, say so first.

        A second press while the notice shows leaves, and the end of the
        window stops the answer. It counts only after a pause of ``READ_SECONDS``,
        so a held key or a double click stops no answer by accident. A chat that
        no store keeps asks first too.
        """
        if self.places is None:
            self.notify(ONE_PLACE)
            return
        if self.answering and not self._leaves_the_answer():
            return
        self.settle()
        self.before_going(self._to_search)

    def _leaves_the_answer(self) -> bool:
        """Return True for the second press while an answer runs, and else say so."""
        now, asked = self._clock(), self._leave_asked
        paused = now - self._leave_pressed >= READ_SECONDS
        self._leave_pressed = now
        if asked is not None and now - asked < LEAVE_SECONDS:
            return paused
        self._leave_asked = now
        self.notify(LEAVE_ANSWER, severity="warning", timeout=LEAVE_SECONDS)
        return False

    def _to_search(self) -> None:
        """End the window for the picker, which can go back to this chat.

        A draft goes to the next chat.
        """
        assert self.places is not None
        self.places.keep(self.kept())
        self.exit(ToSearch(self.state(), self.readers()))

    def stays(self) -> str:
        """Return why the chat cannot leave its place: a reply that runs."""
        return WAIT if self.answering else ""

    def before_going(self, go: Callable[[], None]) -> None:
        """Run *go*, after a question when the chat holds turns that no store keeps.

        Do nothing while that question waits for its answer.
        """
        if self._confirming:
            return
        if not chat_log.is_unkept(self.session, self.conversation.chat):
            go()
            return
        self._confirming = True

        def answered(leave: bool | None) -> None:
            self._confirming = False
            if leave:
                go()

        # The list of the places is still on the screen, and closes first.
        self.call_later(
            self.push_screen,
            ConfirmScreen("Leave the chat", chat_log.LEAVE_UNKEPT),
            answered,
        )

    def kept(self) -> Kept:
        """Return the chat and what steers it, for the way back to this place."""
        chat = self.conversation.chat
        stored = chat_log.for_return(self.session, chat)
        return Kept(stored, chat.filters, chat.model)

    def carry(self, opened: Opened) -> Carried:
        """Return what the next chat gets: the line, the panes, and a notice."""
        chat = self.conversation.chat
        told = arrival(
            opened.place,
            self.place,
            kept=chat_log.for_return(self.session, chat) is not None,
            list_with="ctrl+l",
        )
        return replace(self.state(), notice=told)

    def state(self) -> Carried:
        """Return what the next chat gets: the draft and the size of each pane.

        The last question under edit and a command are no draft.
        """
        carried = super().state()
        if self.editing or carried.text.lstrip().startswith("/"):
            carried = replace(carried, text="")
        return replace(
            carried,
            list_lines=self.list_lines,
            short_lines=self.short_lines,
            grown=self.grown,
            large=self.large,
        )

    def readers(self) -> tuple[Joinable, ...]:
        """Return the threads that ask the model and list the filters."""
        return self._asker, self._lister

    def begin_edit(self) -> None:
        """Put the last question in the field, for the person to change and send."""
        try:
            self.write_field(self.conversation.last_question())
        except LookupError as exc:
            self.notify(str(exc), markup=False)
            return
        self.editing = True
        self.notify(EDITING)

    def action_cancel_edit(self) -> None:
        """Stop an edit of the last question, and keep the last turn."""
        if not self.editing:
            return
        self.editing = False
        self.write_field("")
        self.notify(EDIT_CANCELLED)

    def steer(self, word: str, value: str) -> None:
        """Run the command *word* that steers the chat, and say what it set."""
        try:
            said_now = self.conversation.steer(word, value)
        except (ValueError, LanguageModelError) as exc:
            self.notify(str(exc), severity="warning", markup=False)
            return
        if word != "/model":
            self._tick_filters()
        self.show_status()
        self.notify(said_now, markup=False)

    async def keep(self, word: str, value: str) -> None:
        """Run the command *word* that keeps or reuses the chat, and say what it did.

        ``/why`` shows its lines in the chat, as ``/chats`` does, and
        ``/fork`` goes on with the new chat, as ``/resume`` does.
        """
        conversation = self.conversation
        try:
            if word == "/fork":
                kept = conversation.fork(value)
            elif word == "/why":
                said_now = conversation.why()
            elif word == "/export":
                said_now = conversation.export(value)
            elif word == "/pin":
                said_now = conversation.pin(value)
            else:
                said_now = conversation.unpin()
        except (LookupError, ValueError) as exc:
            self.notify(str(exc), severity="warning", markup=False)
            return
        if word == "/fork":
            self.action_new_chat()
            await self.go_on(kept)
            self.notify(forked_line(kept), markup=False)
        elif word == "/why":
            await self._turns().mount(verbatim(said_now, "question"))
            self.query_one("#messages", VerticalScroll).scroll_end(animate=False)
        else:
            self._show_ticked()
            self.notify(said_now, markup=False)

    async def about(self, line: str, value: str) -> None:
        """Say in the chat what the tree holds, as ``/about`` does.

        Show *line* now, and count on a thread, because a server can take a
        second. This is no turn, so each command about the last answer still
        means that answer.
        """
        asked = said("you", verbatim(line, "question"))
        told = CitedMarkdown(COUNTING)
        await self._turns().mount(asked, said("ish", told))
        self.query_one("#messages", Replies).show_end()
        self.run_worker(self._tell(asked, told, value), group="about")

    async def _tell(self, asked: Widget, told: Markdown, value: str) -> None:
        """Show in *told* what ``/about`` says for *value*, or why it does not."""
        run = self.conversation.about
        try:
            reply = await self._lister.submit(asyncio.get_running_loop(), run, value)
            text = reply.shown
        except Exception as exc:
            told.add_class("failed")
            text = str(exc)
        # A new chat takes the old one off the screen.
        if told.is_attached:
            messages = self.query_one("#messages", Replies)
            hold = messages.hold()
            await told.update(plain(text))
            messages.show_reply(asked, hold)

    def _start_reply(
        self, asked: str, run: Callable[..., Any], *, turn: str = NEW
    ) -> None:
        """Mark the chat as answering, and run the reply as a worker.

        *turn* says how the reply stands to the last turn of the chat.
        """
        if self.settle():
            stays = f"The chat stays on {plain_line(self.place.name)}."
            self.notify(stays, markup=False)
        stop = self.conversation.begin(asked, turn)
        this = RunningReply(stop)
        self._reply_run = this
        self._answers(True)
        if not self._title and not asked.startswith("/"):
            self._title = asked
            self.show_status()
        self.run_worker(self._reply(asked, run, turn, this), group="reply")

    async def _reply(
        self, asked: str, run: Callable[..., Any], turn: str, this: RunningReply
    ) -> None:
        """Show *asked*, run the reply on the thread, and show it as it comes."""
        try:
            await self._show_reply(asked, run, turn, this)
        finally:
            # After a stop, the next question can be the one that runs.
            if self._reply_run is this:
                self._answers(False)

    async def _show_reply(
        self, asked: str, run: Callable[..., Any], turn: str, this: RunningReply
    ) -> None:
        """Show the reply that *run* writes, and keep the view as the chat is.

        Every reply that the chat holds in its last turn, a ``/more`` and
        a failed reply too, goes when a reply takes the place of that turn.
        The blocks of a stopped reply stay, above the text that says so.
        """
        messages = self.query_one("#messages", Replies)
        # From now on, no command asks for the answer of an old failure.
        for way_on in self.query(".way-on"):
            await way_on.remove()
        question = said("you", verbatim(asked, "question"))
        await self._turns().mount(question)
        log = StepLog()
        reply = CitedMarkdown(log.markdown())
        shown_reply = said("ish", reply)
        await self._turns().mount(shown_reply)
        # A question goes to the end, which also takes the anchor again.
        messages.show_end()
        # The steps show, and their clock moves, until the first block.
        stepping = self.set_interval(
            STEP_LOG_SECONDS, lambda: reply.update(log.markdown())
        )
        blocks = ""

        async def shown(text: str) -> None:
            nonlocal blocks
            # The thread wrote this before the stop, and the window reads it
            # after.
            if this.stop.stopped:
                return
            stepping.stop()
            blocks = text
            await update(text)

        async def update(text: str) -> None:
            hold = messages.hold()
            await reply.update(text)
            messages.show_reply(question, hold)

        def show(text: str) -> None:
            self.call_from_thread(shown, text)

        def step(done: str) -> None:
            self.call_from_thread(log.step, done)

        loop = asyncio.get_running_loop()
        parts: list[Widget] = [question, shown_reply]
        try:
            try:
                answered = await this.result(
                    self._asker.submit(loop, run, show, step, this.stop)
                )
            finally:
                stepping.stop()
        except Exception as exc:
            failed = failed_answer(exc, self.session.settings, turn)
            reply.add_class("failed")
            text = failed.text
            if needs_login(text):
                text += f"\n\nSign in with: `{login_command(text)}`"
            if failed.way_on:
                way_on = verbatim(failed.way_on, "aside way-on")
                await self._turns().mount(way_on)
                parts.append(way_on)
            await update(text)
            self._keep_shown(parts, turn)
            return
        if this.said:
            await update(stopped_text(blocks, this.said))
            self._keep_shown(parts, turn)
            return
        hold = messages.hold()
        if answered.searched and answered.searched != (asked,):
            searched = verbatim(
                f"Searched for: {' | '.join(answered.searched)}", "question aside"
            )
            await self._turns().mount(searched)
            parts.append(searched)
        await reply.update(answered.shown)
        self._answer = answered.markdown
        # The store keeps the title the rerank model wrote after the first
        # answer, which names the chat in place of its first question.
        self._title = self.conversation.title() or self._title
        self.show_status()
        parts.append(await self._show_usage(answered.usage, answered.markdown))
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
        # The answer read each source, so this asks no server.
        listed = [*answered.cited, *answered.closest]
        credits = credit_lines((c.path for c in listed), self.session.credit_of)
        reply.rows = self._list_sources(
            asked, listed, credits, closest=bool(answered.closest)
        )
        messages.show_reply(question, hold)

    async def _show_usage(self, usage: str, markdown: str) -> Widget:
        """Show the line below a reply, whose copy gives its *markdown*."""
        self._answers_shown.append(markdown)
        line = usage_line(usage, len(self._answers_shown) - 1)
        await self._turns().mount(line)
        return line

    def _keep_shown(self, parts: list[Widget], turn: str) -> None:
        """Keep *parts* of a reply that gave no answer until another replaces them."""
        if turn in (REPLACE, SAME):
            self._last_shown.extend(parts)
        elif turn == AGAIN:
            self._failed_shown.extend(parts)
        else:
            self._failed_shown = parts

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

    def _list_sources(
        self,
        asked: str,
        cited: list[Chunk],
        credits: Sequence[str],
        *,
        closest: bool = False,
    ) -> range:
        """Add the sources of one reply to the list, and return the rows it cites.

        They stand under the question, and the line of each of *credits*
        stands under them. Mark the first of them, so the
        newest sources are in view. With *closest*, the reply cites none of
        them, so they have a heading and no number.
        """
        listed = self.query_one("#sources", OptionList)
        listed.add_option(Option(Row(question_heading(asked)), disabled=True))
        self._sources.append(None)
        if closest:
            heading = Row(sources_heading(CLOSEST_SOURCES))
            listed.add_option(Option(heading, disabled=True))
            self._sources.append(None)
        first = len(self._sources)
        width = max((len(symbol_of(chunk)) for chunk in cited), default=0)
        for number, chunk in enumerate(cited, 1):
            shown = display_path(chunk.path, files=self.session.files, openable=False)
            lay = source_line(
                None if closest else number,
                symbol_of(chunk),
                f"{shown}{chunk.location.render()}",
                self.session.kind_of(chunk),
                width,
            )
            listed.add_option(Option(Row(lay)))
            self._sources.append(chunk)
        for credit in credits:
            listed.add_option(Option(Row(credit_line(credit)), disabled=True))
            self._sources.append(None)
        self.query_one("#sources-box").border_subtitle = (
            counted(len(cited), "closest source") if closest else f"{len(cited)} cited"
        )
        if cited:
            listed.highlighted = first
            # The short list then shows sources alone, its question above it. The
            # heading of the closest sources stays.
            top = first - 1 if closest else first
            self.call_after_refresh(listed.scroll_to, y=top, animate=False)
        return range(first, first if closest else first + len(cited))

    def on_click(self, event: events.Click) -> None:
        """Show the source of the list that a click marked. A second click opens it.

        A list that grows moves its rows. When the click must grow it, wait
        until no second click can come, so a double click stays on its row.
        """
        listed = self.query_one("#sources", OptionList)
        if event.widget is not listed:
            return
        if self._marked(event.style.meta.get("option")) is None:
            return
        if self._showing is not None:
            self._showing.stop()
            self._showing = None
        if event.chain == 1 and not self._shows_the_source():
            self._showing = self.set_timer(
                self.CLICK_CHAIN_TIME_THRESHOLD, self.show_marked
            )

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Open the source that Enter or a double click chose in the list."""
        if event.option_list.id == "sources":
            self.action_open_source()

    def on_cited_markdown_cited(self, event: CitedMarkdown.Cited) -> None:
        """Mark the source of a citation that a click chose, and show its text."""
        rows = event.markdown.rows
        if not 1 <= event.number <= len(rows):
            return
        self.query_one("#sources", OptionList).highlighted = rows[event.number - 1]
        self.show_marked()

    def _shows_the_source(self) -> bool:
        """Return True when the window shows the text of the marked source."""
        return self._wide or self.tall

    def show_marked(self) -> None:
        """Grow the list when the text of the marked source does not show."""
        if not self._shows_the_source():
            self.action_toggle_sources()

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        """Show the text of the marked source below the list."""
        chunk = self._marked(event.option_index)
        if chunk is not None:
            # Marking a source whose read failed reads it again. A redraw
            # of the preview alone starts no read, so no failure loops.
            failed = self._kept.get(chunk)
            if failed is not None and failed.retry and chunk not in self._reading:
                self._kept[chunk] = None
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
        """Show *chunk* in the preview, in the colors of the theme.

        The border of a source of a kept chat says that its lines are read
        again, or that they may have changed, or why none show. The key bar
        says when the open of the source opens a web page.
        """
        shown = display_path(chunk.path, files=self.session.files, openable=False)
        subtitle = symbol_of(chunk)
        reads = True
        if chunk in self._kept:
            found = self._kept[chunk]
            if found is None:
                text, subtitle, reads = "", READING_AGAIN, False
                if chunk not in self._reading:
                    self._reading.add(chunk)
                    self.run_worker(self._read_kept(chunk), group="kept")
            else:
                text, subtitle = found.text, found.note
                chunk = found.chunk
                reads = found.read
        else:
            text = self.text_of(chunk)
        # The chat has no query. The whole text is the source of an answer,
        # so each of its lines is marked and none is a hit.
        lines = whole_marks(text, chunk.start_line)[0] if text and reads else []
        marked = range(lines[0], lines[-1] + 1) if lines else range(0)
        frame.show_source(
            self,
            self.query_one("#preview", SourcePane),
            title=preview_title(chunk, shown),
            subtitle=subtitle,
            text=text,
            lexer=lexer_of(chunk),
            first=chunk.start_line,
            marked=marked,
            start=self.view_start(chunk),
            wrap=self.long_lines.wrap(self.session, chunk),
            credits=(
                credit_lines([chunk.path], self.session.credit_of)
                if text and reads
                else ()
            ),
        )
        self.mark_page(self.session.page_of(chunk) if reads else "")

    async def _read_kept(self, chunk: Chunk) -> None:
        """Read a source of a kept chat on the thread of the lists, once a chat.

        The read is a file of a tree, or a call to a server, so it runs
        off the loop of the window, once for each source while it runs.
        Show it while the source is marked. A read for a chat that is
        gone keeps nothing.
        """
        loop = asyncio.get_running_loop()
        round_ = self._kept_round
        try:
            found = await self._lister.submit(
                loop, read_kept, self.session, chunk, self._since
            )
        except Exception as exc:
            found = KeptText(
                f"Cannot read the source: {exc}",
                NOT_READ_AGAIN,
                False,
                chunk,
                retry=True,
            )
        if round_ != self._kept_round or chunk not in self._kept:
            return
        self._reading.discard(chunk)
        self._kept[chunk] = found
        if self._marked(self.query_one("#sources", OptionList).highlighted) == chunk:
            self.show_source(chunk)

    def redraw_preview(self) -> None:
        """Draw the marked source again, in the colors of the theme."""
        chunk = self._marked(self.query_one("#sources", OptionList).highlighted)
        if chunk is not None:
            self.show_source(chunk)

    def redraw_list(self) -> None:
        """Draw nothing again. The list of sources shows no kind column."""

    async def show_kept(self) -> None:
        """List the chats kept of this tree, numbered for ``/resume N``."""
        self._listed = chat_log.kept(self.conversation.session)
        lines = [
            f"{number}. {chat_log.summary(kept)}"
            for number, kept in enumerate(self._listed, 1)
        ]
        text = "\n".join(lines) if lines else "No chat of this tree is kept."
        messages = self.query_one("#messages", VerticalScroll)
        await self._turns().mount(verbatim(text, "question"))
        messages.scroll_end(animate=False)

    async def action_chats(self) -> None:
        """Show the chats kept of this tree, to open, pin, or delete one.

        With no chat kept, say so in the chat, as ``/chats`` does.
        """
        session = self.conversation.session
        if not chat_log.kept(session):
            await self.show_kept()
            return
        self.modes.pending = ""
        self.push_screen(
            ChatsScreen(
                lambda: chat_log.kept(session),
                line=chat_log.summary,
                pin=lambda c: chat_log.switch_pin(session, c),
                delete=self._delete_kept,
                opened=self._open_kept,
                warning=chat_log.DELETE_WARNING,
                vim=self.modes.vim,
            )
        )

    async def _open_kept(self, kept: StoredChat) -> None:
        """Go on with the chat *kept* that the list of ``ctrl+l`` chose."""
        if kept.id == self.conversation.chat.id:
            return
        if self.answering:
            self.notify(WAIT)
            return
        self.action_new_chat()
        await self.go_on(kept)

    async def _delete_kept(self, kept: StoredChat) -> None:
        """Delete the chat *kept*. Clear the chat when it is the open one.

        Raise ``ValueError`` as ``Conversation.delete_chat()`` does.
        """
        if self.conversation.delete_chat(kept.id):
            self.action_new_chat()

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
        self._title = kept.name
        self._since = kept.started
        self.show_status()
        messages = self.query_one("#messages", VerticalScroll)
        for turn in kept.turns:
            await self._turns().mount(said("you", verbatim(turn.question, "question")))
            reply = CitedMarkdown(reply_text(turn.answer))
            await self._turns().mount(said("ish", reply))
            # yy copies the last reply that the chat shows, a kept one too.
            self._answer = turn.answer
            await self._show_usage("", turn.answer)
            cited = [kept_chunk(source) for source in turn.sources]
            self._kept.update(dict.fromkeys(cited))
            credits = kept_credits(turn.answer)
            reply.rows = self._list_sources(turn.question, cited, credits)
        messages.scroll_end(animate=False)

    def action_new_chat(self) -> None:
        """Forget the chat so far, and clear the replies and the sources."""
        if self.answering:
            self.notify(WAIT)
            return
        self.conversation.new()
        # A draft stays, and u no longer reaches the chat before.
        field = self.field
        self.modes.filled(field.value, field.cursor_position)
        self._question, self._waiting = "", None
        self._turns().remove_children()
        self.query_one("#sources", OptionList).clear_options()
        self._sources.clear()
        self._kept.clear()
        self._reading.clear()
        self._kept_round += 1
        self._last_shown = []
        self._last_sources = 0
        self._failed_shown = []
        self._title = ""
        self._answer = ""
        self._answers_shown = []
        preview = self.query_one("#preview", Static)
        preview.update("")
        preview.border_title = "Source"
        preview.border_subtitle = None
        self.query_one("#sources-box").border_subtitle = None
        self.show_status()
        self.notify("The chat starts again.")

    def action_toggle_sources(self) -> None:
        """Grow the list of sources and show the marked one, or shrink it again."""
        self.grown = not self.tall
        self.lay_panes()
        self.show_keys()
        # The list has other rows now, so keep the marked one in view.
        listed = self.query_one("#sources", OptionList)
        self.call_after_refresh(listed.scroll_to_highlight)

    def action_move(self, lines: int) -> None:
        """Scroll the chat by *lines*."""
        messages = self.query_one("#messages", VerticalScroll)
        messages.scroll_relative(y=lines, animate=False, immediate=True)

    def action_top(self) -> None:
        """Scroll to the start of the chat."""
        self.query_one("#messages", VerticalScroll).scroll_home(animate=False)

    def action_bottom(self) -> None:
        """Scroll to the end of the chat, which follows a reply again."""
        self.query_one("#messages", VerticalScroll).scroll_end(animate=False)

    def action_page(self, direction: int, share: int = 2) -> None:
        """Scroll the chat by one *share* of its height: half of it, or all."""
        messages = self.query_one("#messages", VerticalScroll)
        self.action_move(direction * max(1, messages.size.height // share))

    def action_aside(self, step: int) -> None:
        """Mark the source *step* sources on, past the questions of the list."""
        rows = [row for row, chunk in enumerate(self._sources) if chunk is not None]
        if not rows:
            return
        listed = self.query_one("#sources", OptionList)
        current = listed.highlighted
        at = rows.index(current) if current in rows else 0
        listed.highlighted = rows[max(0, min(len(rows) - 1, at + step))]

    def action_file(self, step: int) -> None:
        """Mark the first source of the next reply, or of the previous one."""
        starts = [
            row + 1
            for row, chunk in enumerate(self._sources)
            if chunk is None
            and row + 1 < len(self._sources)
            and self._sources[row + 1] is not None
        ]
        if not starts:
            return
        listed = self.query_one("#sources", OptionList)
        current = listed.highlighted or 0
        # The reply the marked source belongs to: the last start at or above it.
        at = max((n for n, row in enumerate(starts) if row <= current), default=0)
        listed.highlighted = starts[max(0, min(len(starts) - 1, at + step))]

    def action_open(self) -> None:
        """Open the marked source, as ctrl+o does."""
        self.action_open_source()

    def action_copy_place(self) -> None:
        """Copy the place of the marked source, as ``path:line``."""
        chunk = self._marked(self.query_one("#sources", OptionList).highlighted)
        if chunk is None:
            self.notify("Mark a source in the list first.")
            return
        # A paste can end in a terminal.
        place = plain_line(format_selection(chunk, self.session.files))
        self.copy(place, "path:line")

    def action_copy(self) -> None:
        """Copy the last reply, new or kept, as ``copy_text()`` gives it."""
        if not self._answer:
            self.notify(NO_ANSWER)
            return
        self.copy(copy_text(self._answer), "the answer")

    def action_copy_reply(self, number: int) -> None:
        """Copy the reply *number*, which the line below it names."""
        self.copy(copy_text(self._answers_shown[number]), "the answer")

    def action_open_source(self) -> None:
        """Open the marked source as ``editor.launch`` says, at its line.

        A source of a server has no file here, so its whole file opens
        from a copy that only this user can read, as ``/open`` of the
        line mode does. The session reads that file from the server, so
        the read runs on the thread of the lists, and the window says so
        and keeps drawing. An Open of a source whose Open still reads
        does nothing.
        """
        chunk = self._marked(self.query_one("#sources", OptionList).highlighted)
        if chunk is None:
            self.notify("Mark a source in the list first.")
            return
        if chunk in self._kept:
            kept = self._kept[chunk]

            def where() -> Opening:
                return kept_opening(self.session, kept)

        else:
            sent = self.conversation.text_of(chunk)

            def where() -> Opening:
                return self.session.opening(chunk, sent)

        self.start_opening(chunk, where, self._lister)

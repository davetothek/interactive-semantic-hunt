"""The loop of `ish chat` and `ish remote chat`: ask, read, and ask again.

Each line is a question, answered from the chunks a search finds, with a
citation for each claim. The chat keeps its history in memory while it
runs, and writes none of it to disk. A line that starts with `/` is a
command of the chat. ``/tree`` and ``/server`` go on in another tree or on
the server. A question that fails says why in one line, and the chat goes
on. Ctrl-C stops the reply that runs, and Ctrl-C or Ctrl-D at the prompt
ends the chat.

The chat of a tree here starts at once. The index refreshes on a thread,
and its step shows on stderr in the line that a search shows, while no
reply runs and no person types the question at a terminal. A question
asked before the refresh ends reads the index as it was, and its reply
says so.

On a terminal, Tab finishes a command and the arrows reach the questions
asked before, through `readline`, which keeps them in memory only. A
reply is Markdown, and a terminal shows it rendered. With color, a
question turns grey once it is sent, and so do the sources of a reply,
each a link to its file at its lines.
"""

import logging
import shutil
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ish.application.answer import Answer
from ish.application.chat import NO_ANSWER, Chat, Reading, Turn
from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat
from ish.application.ports.language_model import LanguageModelError
from ish.application.progress import Progress
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.busy import ProgressLine, Ticker
from ish.interfaces.cli.actions import copy_answer
from ish.interfaces.cli.terminal import (
    MAX_WIDTH,
    fitted_footer,
    grey,
    rendered,
    tui_theme,
)
from ish.interfaces.conversation import (
    ABOUT,
    CHAT_COMMANDS,
    EDIT_CANCELLED,
    STEERING,
    UP_TO_DATE,
    about,
    changes_the_index,
    command_of,
    copy_text,
    export,
    fork,
    forked_line,
    help_lines,
    model_failed,
    pin,
    refresh_failed,
    retried_question,
    start_chat,
    steer,
    steering_words,
    taken,
    turn_usage,
    unpin,
    why,
)
from ish.interfaces.format import display_path, format_chat
from ish.interfaces.log import resolve_color
from ish.interfaces.places import (
    NO_SERVER,
    NOTHING,
    ONE_PLACE,
    Carried,
    Kept,
    NoFolder,
    NoServer,
    Place,
    Places,
    Switch,
    ToSearch,
    arrival,
    in_turn,
    tree_at,
    why_not,
)
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.session import Session, joined
from ish.interfaces.stream import StreamedAnswer
from ish.interfaces.vocabulary import SEARCH_COMMAND
from ish.settings import Settings

if TYPE_CHECKING:
    from ish.interfaces.places import Refresh
    from ish.interfaces.python.session import Reach
    from ish.interfaces.refresher import Refresher

log = logging.getLogger("ish.cli")

PROMPT = "ish> "

# The prompt of the line that changes the last question.
EDIT_PROMPT = "edit> "

# What the line chat says of the search, which is a window.
NO_WINDOW = "The search needs a terminal. Run ish -i there."

# The line chat runs every command of a chat.
COMMANDS = tuple(command.name for command in CHAT_COMMANDS)

HELP = (
    "Ask a question about the files, and ask again from the answer.\n"
    + help_lines(CHAT_COMMANDS)
    + "The prompt shows the filters and the pins. A kept chat keeps no model,\n"
    "no filter, and no pin. Tab finishes a command. Ctrl-D ends the chat.\n"
)


def prompt_of(filters: Filters, pins: Sequence[Chunk] = ()) -> str:
    """Return the prompt of the chat, with the filters and the pins of the next."""
    words = steering_words(filters, pins)
    return f"ish {words}> " if words else PROMPT


# Move up a line, to its start, and clear it, so a sent question can be
# written again in grey where it was typed.
_UP = "\x1b[1A\r\x1b[2K"


def complete(text: str, state: int, line: str) -> str | None:
    """Return choice *state* of the commands that *text* starts, or None.

    Finish only the first word of a line that starts with ``/``: a word
    of a question is no command.
    """
    if not line.startswith("/") or " " in line[: len(line) - len(text)]:
        return None
    found = [command for command in COMMANDS if command.startswith(text)]
    return found[state] if state < len(found) else None


def _use_readline() -> None:
    """Let Tab finish a command, and the arrows reach earlier lines.

    The history of `readline` stays in memory: no file is read or written,
    because a question can quote a specification. A system with no
    `readline` reads lines as before.

    A Python built on libedit, as uv installs it, reads its own syntax
    for a key binding and ignores the one of GNU readline.
    """
    readline = _readline()
    if readline is None:
        return
    readline.set_completer(
        lambda text, state: complete(text, state, readline.get_line_buffer())
    )
    readline.set_completer_delims(" \t\n")
    if _is_libedit(readline):
        readline.parse_and_bind("bind ^I rl_complete")
    else:
        readline.parse_and_bind("tab: complete")


def _is_libedit(module: Any) -> bool:
    """Return True when *module* is `readline` built on libedit.

    Python 3.13 names the library in ``backend``. Python 3.12 says it
    only in the text of the module.
    """
    backend = getattr(module, "backend", "")
    return backend == "editline" or "libedit" in (module.__doc__ or "")


def _say(text: str) -> None:
    """Write *text* on stderr as lines, without control characters."""
    sys.stderr.write(f"{plain(text)}\n")


def _failed(exc: Exception) -> None:
    """Log why a reply failed. The chat goes on."""
    log.error("%s", exc)
    log.debug("Traceback:", exc_info=True)


def _list(text: str) -> None:
    """Write *text* on stdout as lines, without control characters."""
    sys.stdout.write(f"{plain(text)}\n")


class _Loop:
    """One chat on one terminal or stream, and what it shows."""

    def __init__(
        self,
        session: Session,
        chat: Chat,
        ticker: list[Ticker],
        *,
        color: bool,
        render: bool,
        draw: bool,
        theme: str,
        narrowing: Mapping[str, object] | None = None,
    ) -> None:
        self.session = session
        # The filters of each question that no command of the chat sets.
        self.narrowing = narrowing or {}
        self.chat = chat
        self.ticker = ticker
        self.color = color
        self.render = render
        self.draw = draw
        self.theme = theme
        # The sources of the last reply, in the order of their numbers.
        self.cited: list[Chunk] = []
        # The last answer of the kept chat that goes on, as it was kept.
        self.kept_answer = ""
        # The kept chats that /chats listed last, which /resume numbers.
        self.listed: list[StoredChat] = []
        # What shows the full reply that runs as the model writes it.
        self.stream: StreamedAnswer | None = None
        # The text of a partial answer that a person saw last. A program
        # of this tree shows it before the chat starts. A server sends it
        # with the first search.
        self.noted = session.reach().missing
        # True while a reply runs, and its busy line holds the line of stderr.
        # The lock keeps the test of it and a draw of the refresh together.
        self.replying = False
        self.line_lock = threading.Lock()

    def copy(self) -> None:
        """Copy the last answer, new or kept, as ``ish ask --copy`` does."""
        last = self.chat.last
        found = chat_log.markdown_of(self.session, last) if last else self.kept_answer
        if found:
            copy_answer(self.session.settings, copy_text(found))
        else:
            _say(NO_ANSWER)

    def reply(self, run: Callable[[], Turn], *, question: str, full: bool) -> None:
        """Run one reply behind a busy line, and print it, or why it failed.

        On a terminal, show a *full* reply to *question* block by block as
        the model writes it.
        """
        self.ticker[:] = [Ticker()]
        self.stream = self._streamed(question) if full and self.render else None
        with self.line_lock:
            self.replying = True
        try:
            turn = run()
        except KeyboardInterrupt:
            self.ticker[0].stop()
            sys.stderr.write("ish: stopped\n")
            return
        except LookupError as exc:
            self.ticker[0].stop()
            _say(str(exc))
            return
        except Exception as exc:
            self.ticker[0].stop()
            _failed(exc)
            return
        finally:
            with self.line_lock:
                self.replying = False
        self.ticker[0].stop()
        self._note(turn.note)
        if turn.searched and turn.searched != (turn.question,):
            # A follow-up searched for what a model wrote. Show it, so a
            # person can tell why the reply read what it read.
            line = plain_line(f"Searched for: {' | '.join(turn.searched)}")
            sys.stderr.write(f"{grey(line) if self.color else line}\n")
        if self.stream is not None and self.stream.shown:
            text = self.stream.rest(turn.answer, kind_of=self.session.kind_of)
            self.cited = self.stream.cited
        else:
            text, self.cited = format_chat(
                turn.answer,
                turn.question,
                self.session.link,
                brief=turn.brief,
                kind_of=self.session.kind_of,
                files=self.session.files,
                credit_of=self.session.credit_of,
            )
            text = plain(text)
        if self.draw:
            text = self._drawn(text)
        sys.stdout.write(f"{text}\n\n")
        sys.stdout.flush()
        # What the turn took, beside it, as ish ask shows it below an answer.
        timing = self.session.settings.timing
        usage = turn_usage(turn.answer, timing=timing, unread=turn.unread)
        if not timing and sys.stderr.isatty():
            usage = fitted_footer(usage, shutil.get_terminal_size().columns)
        if self.color:
            usage = "\n".join(grey(line) for line in usage.split("\n"))
        sys.stderr.write(f"{usage}\n\n")

    def about(self, value: str) -> None:
        """Say on stdout what the tree holds, as ``/about`` does, or why not."""
        try:
            told = about(self.session, self.chat, value, self.narrowing)
            self._note(told.note)
            text = plain(told.text)
            sys.stdout.write(f"{self._drawn(text) if self.draw else text}\n\n")
        except ValueError as exc:
            _say(str(exc))
        except KeyboardInterrupt:
            # A server can take its time. The chat goes on.
            sys.stderr.write("ish: stopped\n")
        except Exception as exc:
            _failed(exc)

    def _note(self, note: str | None) -> None:
        """Warn with *note*, what a reply leaves out, unless it was said last."""
        if note != self.noted:
            self.noted = note
            if note:
                log.warning("%s", note)

    def _drawn(self, text: str) -> str:
        """Return the Markdown *text* drawn for the terminal, its sources grey."""
        width = min(shutil.get_terminal_size().columns, MAX_WIDTH)
        return rendered(
            text, width=width, color=self.color, grey_sources=True, theme=self.theme
        )

    def _streamed(self, question: str) -> StreamedAnswer:
        """Return what shows a full reply to *question* above the busy line."""
        return StreamedAnswer(
            question,
            self.session.link,
            write=self.ticker[0].above,
            render=self._drawn if self.draw else None,
            footnotes=False,
            files=self.session.files,
            credit_of=self.session.credit_of,
        )

    def sources(self) -> None:
        """List the chunks the last answer read, or say there is none yet."""
        turn = self.chat.last
        if turn is None:
            _say(NO_ANSWER)
            return
        if not turn.answer.sources:
            sys.stderr.write("The last answer read no chunk.\n")
            return
        for n, chunk in enumerate(turn.answer.sources, 1):
            path = display_path(chunk.path, files=self.session.files, openable=False)
            where = f"{path}{chunk.location.render()}"
            _list(plain_line(f"{n}. {where}  {chunk.kind}  {chunk.symbol}"))

    def open(self, words: list[str]) -> None:
        """Open source N of the last reply, or show its link.

        ``actions.open_source`` decides how, as for ``o N`` after an
        answer of ``ish ask``.
        """
        if not self.cited:
            sys.stderr.write("The last reply names no source.\n")
            return
        count = len(self.cited)
        if len(words) != 2 or not words[1].isdigit() or not 1 <= int(words[1]) <= count:
            sys.stderr.write(
                f"Give the number of a source: /open 1 to /open {count}.\n"
            )
            return
        from ish.interfaces.cli.actions import open_source

        chunk = self.cited[int(words[1]) - 1]
        open_source(self.session, self.session.settings, chunk)

    def sent(self, line: str, prompt: str = PROMPT) -> None:
        """Write the question just sent again, in grey, where it was typed."""
        width = shutil.get_terminal_size().columns
        rows = max(1, -(-(len(prompt) + len(line)) // width))
        sys.stdout.write(_UP * rows + grey(prompt + line) + "\n")


class _Refreshing:
    """Show the refresh of the index on stderr, behind the questions.

    The step shows in the line that a search shows, while no reply runs.
    The busy line of a reply holds that line until the reply ends. When
    a person *types* at a terminal, the line would draw over the text of
    the question. The prompt then shows no step, no notice, and no
    failure, and the note of the next reply says why a refresh failed.
    """

    def __init__(self, loop: _Loop, *, typing: bool) -> None:
        self.loop = loop
        self.typing = typing
        self.line = ProgressLine()
        # True once the refresh read or embedded a file.
        self.worked = False
        # Set when the chat ends, so a late step or failure says nothing.
        self.ended = threading.Event()

    def step(self, step: Progress) -> None:
        """Show *step* of the refresh, unless a reply holds the line."""
        if changes_the_index(step):
            self.worked = True
        with self.loop.line_lock:
            if not (self.ended.is_set() or self.loop.replying or self.typing):
                self.line.show(step)

    def ready(self, reach: "Reach") -> None:
        """Clear the line, and say when the refresh changed the index.

        Say why the index is not current when it is not.
        """
        said = joined(reach.left, reach.aged)
        if said is not None:
            self._said(logging.WARNING, said)
            return
        with self.loop.line_lock:
            if self.ended.is_set():
                return
            if self.loop.replying:
                if self.worked:
                    self.loop.ticker[0].note(UP_TO_DATE)
                return
            if self.typing:
                return
            self.line.clear()
            if self.worked:
                self.line.note(UP_TO_DATE)

    def failed(self, error: Exception) -> None:
        """Say why the refresh failed, unless the chat ended or a person types."""
        self._said(logging.ERROR, refresh_failed(error))

    def model_failed(self, error: Exception) -> None:
        """Say that the model did not load, unless the chat ended or a person types."""
        self._said(logging.WARNING, model_failed(error))

    def _said(self, level: int, text: str) -> None:
        with self.loop.line_lock:
            if self.ended.is_set() or self.typing:
                return
            if not self.loop.replying:
                self.line.clear()
            log.log(level, "%s", text)


def _readline() -> Any:
    """Return the `readline` module, or None on a system without it."""
    try:
        import readline
    except ImportError:
        return None
    return readline


def edited(read: Callable[[str], str], text: str, *, terminal: bool) -> str:
    """Return the question *text* as the person changes it.

    Show *text* first, always, so a person sees it whatever the line
    shows. When input and output are both a *terminal*, the line starts
    as *text* too, through GNU `readline`. libedit puts no text in the
    line, so a Python built on it gets the shown text alone.
    """
    _say(f"Change the question: {text}")
    module = _readline() if terminal else None
    if module is None or _is_libedit(module):
        return read(EDIT_PROMPT)
    module.set_startup_hook(lambda: module.insert_text(text))
    try:
        return read(EDIT_PROMPT)
    finally:
        module.set_startup_hook()


def on_a_terminal() -> bool:
    """Return True when the chat reads and writes a terminal.

    The chat of the TUI shows its sources beside the replies there. A
    pipe gets the line mode, whose text a program reads.
    """
    return sys.stdin.isatty() and sys.stdout.isatty()


@dataclass
class Later:
    """The chats that a program kept, and the line that goes on with them later.

    *lines* holds the line that the program gave for a place, by its key. The
    ids are those of this program alone. Another process can keep a chat of the
    same place meanwhile, and that is no turn of this program.
    """

    lines: dict[str, str] = field(default_factory=dict)
    ids: dict[str, set[str]] = field(default_factory=dict)

    def tell(self, settings: Settings, config: str | None = None) -> None:
        """Name the line of each place that kept a turn."""
        from ish.interfaces.cli.main import hint

        for key in (key for key, ids in self.ids.items() if ids):
            line = self.lines.get(key, line_of(Place(key), config))
            if line:
                hint(settings, f"Continue later: {line}")


def line_of(place: Place, config: str | None) -> str:
    """Return the line that goes on with the last chat kept of *place*."""
    from ish.interfaces.cli.main import continue_line

    if place.host is not None:
        return continue_line(server=True, config=config)
    return continue_line(path=place.path, config=config)


def run(
    session: Session,
    settings: Settings,
    *,
    full: bool,
    terminal: bool,
    narrowing: Mapping[str, object] | None = None,
    go_on: bool = False,
    follow_up: str = "",
    where: str = "tree",
    tree: Path | None = None,
    config: str | None = None,
    refresher: "Refresher | Refresh | None" = None,
    question: str = "",
    places: Places | None = None,
    carried: Carried = NOTHING,
    later: Later | None = None,
) -> int | ToSearch:
    """Run the chat on *session*: the window on a *terminal*, else the line loop.

    ``ish chat`` and ``ish remote chat`` both start here. The window lists
    the sources apart, so it gives the full answer. The line loop gives
    the brief answer unless *full* asks for the full one. With *go_on*,
    go on with the last chat kept of the place, as ``/resume`` does.
    *where* names the place, a tree or a server, when none is kept.
    When the chat kept a turn, name *follow_up*, the line that goes on
    with it later, after the window has left the screen. *refresher*
    refreshes the index of a tree here on a thread, while the chat runs.
    The window asks *question* when it opens. The line loop never does.

    With *places*, whose place that shows is *session*, the person can go
    on in another tree or on the server. The chat of each place runs in
    turn. The lines that go on later come after the last one, one for each
    place that kept a turn. *carried* is for the first window.

    Return ``ToSearch`` when the person goes back to the search. The caller
    then goes on, and names the lines of *later* at the end of the program.
    """
    from ish.interfaces.cli.main import report_step
    from ish.interfaces.cli.opening import turn_to_chat

    resumed = chat_log.last(session) if go_on else None
    notice = ""
    if go_on and resumed is None:
        notice = nothing_kept(session, where)
        sys.stderr.write(f"{notice}\n")
    start = places.place.key if places is not None else ""
    kept = later or Later()
    kept.lines.setdefault(start, follow_up)
    # What the line asked for holds in the first chat alone.
    first = True

    def one(carried: Carried) -> int | Switch | ToSearch:
        nonlocal first
        now_first, first = first, False
        shown, sent, refresh, root = session, narrowing, refresher, tree
        if places is not None and not now_first:
            opened = places.shown
            turn_to_chat(opened)
            shown, sent, refresh = opened.session, opened.narrowing, opened.refresh
            root = places.place.path if places.place.host is None else None
        key = places.place.key if places is not None else ""
        ids = kept.ids.setdefault(key, set())
        if terminal:
            return in_a_window(
                shown,
                brief=False,
                narrowing=sent,
                resumed=resumed if now_first else None,
                notice=notice if now_first else "",
                saved=ids,
                tree=root,
                config=config,
                refresher=refresh,
                question=question if now_first else "",
                places=places,
                carried=carried,
            )
        return converse(
            shown,
            brief=not full,
            narrowing=sent,
            report=report_step,
            color=resolve_color(settings.color, sys.stdout),
            render=sys.stdout.isatty(),
            resumed=resumed if now_first else None,
            saved=ids,
            refresher=refresh,
            places=places,
            carried=carried,
        )

    # With one place alone, no command gives a Switch.
    ended: Any = one(carried) if places is None else in_turn(places, one, carried)
    if not isinstance(ended, ToSearch):
        kept.tell(settings, config)
    return ended


def nothing_kept(session: Session, where: str) -> str:
    """Return why no kept chat of the *where* of *session* goes on."""
    if not session.settings.keep_chats:
        return "No chat is kept: keep_chats is off. A new chat starts."
    return f"No chat of this {where} is kept. A new chat starts."


def in_a_window(
    session: Session,
    *,
    brief: bool,
    narrowing: Mapping[str, object] | None = None,
    resumed: StoredChat | None = None,
    notice: str = "",
    saved: set[str] | None = None,
    tree: Path | None = None,
    config: str | None = None,
    refresher: "Refresher | Refresh | None" = None,
    question: str = "",
    places: Places | None = None,
    carried: Carried = NOTHING,
) -> int | Switch | ToSearch:
    """Run the chat of the TUI on *session* until the person quits it.

    Return 130 when Ctrl-C ended it, and 0 for /quit or Ctrl-Q. Return a
    ``Switch`` when the person goes on in another of *places*, and
    ``ToSearch`` for the search. Start with what the window before *carried*
    along. A theme among that saves the terminal a second question. A type
    or a label of *narrowing* starts ticked. With *resumed*, the window
    goes on with that kept chat. The window shows
    *notice* when it opens, because it hides what stderr shows. Add the
    id of each chat the window keeps to *saved*.
    *tree* and *config* are where the settings came from, which the
    chat keeps its theme against. *refresher* refreshes the index on a
    thread, and the status line shows its step. The window asks *question*
    when it opens.
    """
    from ish.interfaces.tui.chat import ChatApp

    app = ChatApp(
        session,
        brief=brief,
        narrowing=narrowing,
        theme=carried.theme or tui_theme(session.settings.tui_theme),
        resumed=resumed,
        notice=notice,
        saved=saved,
        tree=tree,
        config=config,
        refresher=refresher,
        question=question,
        places=places,
        carried=carried,
    )
    ended = app.run()
    if app.theme_failure:
        from ish.interfaces.cli.main import hint

        hint(session.settings, app.theme_failure)
    goes_on = isinstance(ended, Switch | ToSearch)
    return ended if goes_on else app.return_code or 0


def converse(
    session: Session,
    *,
    brief: bool,
    report: Callable[[Ticker, Any], None],
    narrowing: Mapping[str, object] | None = None,
    read_line: Callable[[str], str] | None = None,
    color: bool = False,
    render: bool = False,
    terminal: bool | None = None,
    resumed: StoredChat | None = None,
    saved: set[str] | None = None,
    refresher: "Refresher | Refresh | None" = None,
    places: Places | None = None,
    carried: Carried = NOTHING,
) -> int | Switch:
    """Run the chat on *session* until the person ends it. Return an exit code.

    Build the language model first, so a machine that allows no model
    stops before it reads any text, with exit code 1. Show each step of
    a reply through *report*. Read each line with *read_line*, or with
    ``input`` as it is when the chat starts. On a *terminal*, stdin by
    default, finish commands with Tab, and with *color* grey a sent
    question. With *render*, stdout faces a person: show a full reply as
    the model writes it, and draw each reply, its sources in grey with
    *color*. The ``render`` setting off leaves the Markdown as it is.
    Send the filters of *narrowing* with each question. A type, a label,
    or a path of it starts as a filter of the chat, which its command
    changes. A filter word in a question still wins over them. With
    *resumed*, go on with that kept chat, as ``/resume`` does. Add the
    id of each chat the store keeps to *saved*. Start *refresher* once
    the models are built, and show its steps on stderr. Return a
    ``Switch`` when the person goes on in another of *places*. The chat
    there starts with the notice of *carried*, and goes on with what the
    place kept.
    """
    read = read_line or input
    terminal = sys.stdin.isatty() if terminal is None else terminal
    try:
        session.prepare(brief)
    except Exception as exc:
        log.error("%s", exc)
        return 1
    ticker: list[Ticker] = []
    filters, rest = taken(narrowing)
    before = places.kept if places is not None else Kept()
    if before.filters is not None:
        filters = before.filters
    resumed = resumed or before.chat

    def ask(asked: str, reading: Reading, short: bool) -> Answer:
        stream = loop.stream
        return session.ask(
            asked,
            on_step=lambda step: report(ticker[0], step),
            brief=short,
            reading=reading,
            **({"on_block": stream.block} if stream and not short else {}),
            **reading.narrowed(rest),
        )

    settings = session.settings

    def start(kept: StoredChat | None = None, now: Chat | None = None) -> Chat:
        # The models are built above, so a missing one ends the chat at once.
        # A chat that takes the place of *now* keeps its model, filters, and
        # pins.
        return start_chat(
            session,
            ask,
            brief=brief,
            kept=kept,
            prepared=True,
            saved=saved,
            filters=now.filters if now else filters,
            model=now.model if now else before.model,
            pins=now.pins if now else (),
        )

    loop = _Loop(
        session,
        start(),
        ticker,
        color=color,
        render=render,
        draw=render and settings.render,
        theme=settings.render_theme,
        narrowing=rest,
    )

    def go_on(chosen: StoredChat) -> None:
        # Show the last answer as it was kept. No model reads it again.
        loop.chat = start(chosen, loop.chat)
        loop.cited = []
        loop.kept_answer = chosen.turns[-1].answer
        _list(chosen.turns[-1].answer)
        _say(plain_line(f"Going on with: {chosen.name}"))

    if terminal:
        _use_readline()
    sys.stderr.write("Ask about the files. /help names the commands.\n")
    if carried.notice:
        _say(carried.notice)
        # The loop takes this text as read, so say it here.
        if loop.noted:
            _say(loop.noted)
    refreshing = _Refreshing(loop, typing=terminal)
    if refresher is not None:
        refresher.start(
            on_step=refreshing.step,
            on_ready=refreshing.ready,
            on_error=refreshing.failed,
            on_model_error=refreshing.model_failed,
            name="ish-refresh",
        )
    try:
        return _talk(loop, read, go_on, resumed, places, terminal=terminal, color=color)
    finally:
        refreshing.ended.set()
        if refresher is not None:
            refresher.stop()


def _talk(
    loop: _Loop,
    read: Callable[[str], str],
    go_on: Callable[[StoredChat], None],
    resumed: StoredChat | None,
    places: Places | None,
    *,
    terminal: bool,
    color: bool,
) -> int | Switch:
    """Read each line of the chat, and answer it or run its command, until the end.

    Return 0 for Ctrl-D and ``/quit``, and 130 for Ctrl-C at the prompt.
    Return a ``Switch`` when ``/tree`` or ``/server`` opened a place.
    """
    session = loop.session
    if resumed is not None:
        go_on(resumed)
    while True:
        prompt = prompt_of(loop.chat.filters, loop.chat.pins)
        try:
            line = read(prompt).strip()
        except EOFError:
            sys.stdout.write("\n")
            return 0
        except KeyboardInterrupt:
            # Ctrl-C at the prompt ends the program, as it ends ish ask.
            # Ctrl-C during a reply stops that reply alone, in reply().
            sys.stdout.write("\n")
            return 130
        if not line:
            continue
        if terminal and color:
            loop.sent(line, prompt)
        if not line.startswith("/"):
            loop.reply(
                lambda question=line: loop.chat.ask(question),
                question=line,
                full=not loop.chat.brief,
            )
            continue
        words = line.split()
        word, value = command_of(line)
        if word == "/quit":
            return 0
        if word == "/help":
            sys.stdout.write(HELP)
        elif word in STEERING:
            try:
                _say(steer(loop.chat, word, value))
            except (ValueError, LanguageModelError) as exc:
                _say(str(exc))
        elif word == "/retry":
            loop.reply(
                loop.chat.retry,
                question=retried_question(loop.chat),
                full=not loop.chat.brief,
            )
        elif word == "/edit":
            _edit(loop, read, terminal=terminal)
        elif word == "/new":
            loop.chat.new()
            loop.cited = []
            loop.kept_answer = ""
            sys.stderr.write("The chat starts again.\n")
        elif word == "/more":
            last = loop.chat.last
            loop.reply(
                loop.chat.more, question=last.question if last else "", full=True
            )
        elif word == "/chats":
            loop.listed = chat_log.kept(session)
            for number, kept in enumerate(loop.listed, 1):
                _list(plain_line(f"{number:>3}  {chat_log.summary(kept)}"))
            if not loop.listed:
                sys.stderr.write("No chat of this tree is kept.\n")
        elif word == "/resume":
            chosen = _pick(loop.listed, words)
            if chosen is None:
                sys.stderr.write("Name a chat by its number in /chats: /resume N\n")
            else:
                go_on(chosen)
        elif word in ("/pin", "/unpin", "/why", "/fork", "/export"):
            _keeping(loop, word, value, go_on)
        elif word == ABOUT:
            loop.about(value)
        elif word == "/sources":
            loop.sources()
        elif word == "/copy":
            loop.copy()
        elif word == "/open":
            loop.open(words)
        elif word in ("/tree", "/server"):
            switch = _change_place(loop, read, word, value, places)
            if switch is not None:
                return switch
        elif word == SEARCH_COMMAND:
            _say(NO_WINDOW)
        else:
            _say(f"{word} is no command of the chat. /help names them.")


def _change_place(
    loop: _Loop,
    read: Callable[[str], str],
    word: str,
    value: str,
    places: Places | None,
) -> Switch | None:
    """Run ``/tree`` or ``/server``. Return the switch once a new place is open.

    ``/tree`` alone lists the places on stdout, one on each line.
    """
    if places is None:
        _say(ONE_PLACE)
    elif word == "/tree" and not value:
        found = places.rows()
        notes = places.notes(found)
        for row in found:
            detail = row.detail(notes.get(row.place.key, ""))
            _list(plain_line(f"{row.place.name}  {detail}"))
        if places.unread:
            _say(places.unread)
        if not places.servers:
            _say(NO_SERVER)
    elif word == "/tree":
        try:
            place = tree_at(value)
        except NoFolder as exc:
            _say(str(exc))
            return None
        return _go(loop, read, place, places)
    else:
        try:
            place = places.server_at(value)
        except NoServer as exc:
            _say(str(exc))
            return None
        return _go(loop, read, place, places)
    return None


def _go(
    loop: _Loop, read: Callable[[str], str], place: Place, places: Places
) -> Switch | None:
    """Open *place*, and return the switch to it. Return None when the chat stays.

    Ask first when no store keeps the turns of the chat. Ctrl-C stops the
    wait for a place. A place that does not open, or has no model, changes
    nothing here.
    """
    here = places.place

    if place == here:
        _say(f"Reading {here.name}.")
        return None
    if chat_log.is_unkept(loop.session, loop.chat):
        try:
            leaves = read(f"{chat_log.LEAVE_UNKEPT} [y/N] ").strip().lower() == "y"
        except (EOFError, KeyboardInterrupt):
            sys.stdout.write("\n")
            leaves = False
        if not leaves:
            return None
    _say(place.opening)
    opened = None
    try:
        opened = places.open(place)
        # Without a model, the chat there would end the program.
        opened.session.prepare(loop.chat.brief)
    except (Exception, KeyboardInterrupt) as exc:
        if opened is not None:
            places.drop(opened)
        if isinstance(exc, KeyboardInterrupt):
            _say(f"The chat stays on {here.name}.")
        else:
            _say(why_not(place, exc))
        return None
    kept = chat_log.for_return(loop.session, loop.chat)
    places.keep(Kept(kept, loop.chat.filters, loop.chat.model))
    told = arrival(opened.place, here, kept=kept is not None, list_with="/chats")
    return Switch(opened, Carried(notice=told))


def _edit(loop: _Loop, read: Callable[[str], str], *, terminal: bool) -> None:
    """Let the person change the last question, and answer it in place of its turn.

    An empty line, Ctrl-C, or Ctrl-D cancels, and the last turn stays.
    """
    try:
        question = loop.chat.last_question()
    except LookupError as exc:
        _say(str(exc))
        return
    try:
        both = terminal and sys.stdout.isatty()
        changed = edited(read, question, terminal=both).strip()
    except (EOFError, KeyboardInterrupt):
        changed = ""
    if not changed:
        sys.stderr.write(f"{EDIT_CANCELLED}\n")
        return
    loop.reply(
        lambda: loop.chat.edit(changed), question=changed, full=not loop.chat.brief
    )


def _keeping(
    loop: _Loop, word: str, value: str, go_on: Callable[[StoredChat], None]
) -> None:
    """Run a command that keeps or reuses the chat, through ``conversation.py``.

    ``/why`` lists on stdout, as ``/sources`` does. The others say what
    they did on stderr. ``/fork`` goes on with the new chat.
    """
    session = loop.session
    files = session.files
    try:
        if word == "/pin":
            _say(pin(loop.chat, loop.cited, value, files))
        elif word == "/unpin":
            _say(unpin(loop.chat))
        elif word == "/why":
            _list(why(loop.chat, loop.cited, files, session.kind_of))
        elif word == "/fork":
            kept = fork(session, loop.chat, value)
            go_on(kept)
            _say(forked_line(kept))
        else:
            _say(export(session, loop.chat, value))
    except (LookupError, ValueError) as exc:
        _say(str(exc))


def _pick(listed: list[StoredChat], words: list[str]) -> StoredChat | None:
    """Return the chat that ``/resume N`` names in *listed*, or None."""
    if len(words) != 2 or not words[1].isdigit():
        return None
    number = int(words[1])
    return listed[number - 1] if 1 <= number <= len(listed) else None

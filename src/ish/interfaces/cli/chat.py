"""The loop of `ish chat` and `ish remote chat`: ask, read, and ask again.

Each line is a question, answered from the chunks a search finds, with a
citation for each claim. The chat keeps its history in memory while it
runs, and writes none of it to disk. A line that starts with `/` is a
command of the chat. A question that fails says why in one line, and the
chat goes on. Ctrl-C stops the reply that runs, and Ctrl-C or Ctrl-D at
the prompt ends the chat.

On a terminal, Tab finishes a command and the arrows reach the questions
asked before, through `readline`, which keeps them in memory only. A
reply is Markdown, and a terminal shows it rendered. With color, a
question turns grey once it is sent, and so do the sources of a reply,
each a link to its file at its lines.
"""

import logging
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from ish.application.answer import Answer
from ish.application.chat import Chat, Reading, Turn
from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.busy import Ticker
from ish.interfaces.cli.terminal import (
    MAX_WIDTH,
    fitted_footer,
    grey,
    rendered,
    tui_theme,
)
from ish.interfaces.conversation import (
    EDIT_CANCELLED,
    STEERING,
    command_of,
    export,
    fork,
    forked_line,
    pin,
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
from ish.interfaces.python.session import Session
from ish.interfaces.stream import StreamedAnswer
from ish.settings import Settings

log = logging.getLogger("ish.cli")

PROMPT = "ish> "

# The prompt of the line that changes the last question.
EDIT_PROMPT = "edit> "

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
    "/sources",
    "/open",
    "/new",
    "/chats",
    "/resume",
    "/fork",
    "/export",
    "/help",
    "/quit",
)

HELP = """\
Ask a question about the files, and ask again from the answer.
  /more        the full answer of the last question, from what it read
  /retry       ask the last question again, with a new search
  /edit        change the last question, and ask it in place of the last turn
  /model NAME  answer with model NAME. /model alone names the choices
  /type KIND   search only chunks of KIND. /type alone clears it
  /label NAME  search only files with label NAME. /label alone clears it
  /under PATH  search only paths that PATH matches. /under alone clears it
  /pin N       read source N of the last answer in each next answer.
               /pin alone names the pins
  /unpin       let the search alone choose what each answer reads
  /why         why the last answer read each source: score, slot, rerank
  /sources     the chunks the last answer read
  /open N      open source N in your editor, or show its link
  /new         forget the chat so far, and keep the model and the filters
  /chats       the chats kept of this tree, the last first
  /resume N    go on with chat N of /chats
  /fork N      go on with a new chat that keeps turns 1 to N of this one
  /export [md|json] [PATH]
               write the chat with the path and lines of its sources
  /quit        end the chat, as Ctrl-D does
The prompt shows the filters and the pins. A kept chat keeps no model,
no filter, and no pin. Tab finishes a command.
"""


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
    ) -> None:
        self.session = session
        self.chat = chat
        self.ticker = ticker
        self.color = color
        self.render = render
        self.draw = draw
        self.theme = theme
        # The sources of the last reply, in the order of their numbers.
        self.cited: list[Chunk] = []
        # The kept chats that /chats listed last, which /resume numbers.
        self.listed: list[StoredChat] = []
        # What shows the full reply that runs as the model writes it.
        self.stream: StreamedAnswer | None = None
        # The text of a partial answer that a person saw last. A program
        # of this tree shows it before the chat starts. A server sends it
        # with the first search.
        self.noted = session.reach().missing

    def reply(self, run: Callable[[], Turn], *, question: str, full: bool) -> None:
        """Run one reply behind a busy line, and print it, or why it failed.

        On a terminal, show a *full* reply to *question* block by block as
        the model writes it.
        """
        self.ticker[:] = [Ticker()]
        self.stream = self._streamed(question) if full and self.render else None
        try:
            turn = run()
        except KeyboardInterrupt:
            self.ticker[0].stop()
            sys.stderr.write("ish: stopped\n")
            return
        except LookupError as exc:
            self.ticker[0].stop()
            sys.stderr.write(f"{exc}\n")
            return
        except Exception as exc:
            self.ticker[0].stop()
            log.error("%s", exc)
            log.debug("Traceback:", exc_info=True)
            return
        self.ticker[0].stop()
        if turn.note != self.noted:
            self.noted = turn.note
            if turn.note:
                log.warning("%s", turn.note)
        if turn.searched and turn.searched != (turn.question,):
            # A follow-up searched for what a model wrote. Show it, so a
            # person can tell why the reply read what it read.
            line = f"Searched for: {' | '.join(turn.searched)}"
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
            )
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
        )

    def sources(self) -> None:
        """List the chunks the last answer read, or say there is none yet."""
        turn = self.chat.last
        if turn is None:
            sys.stderr.write("There is no answer yet. Ask a question first.\n")
            return
        if not turn.answer.sources:
            sys.stderr.write("The last answer read no chunk.\n")
            return
        for n, chunk in enumerate(turn.answer.sources, 1):
            path = display_path(chunk.path, files=self.session.files, openable=False)
            where = f"{path}{chunk.location.render()}"
            sys.stdout.write(f"{n}. {where}  {chunk.kind}  {chunk.symbol}\n")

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
    sys.stderr.write(f"Change the question: {text}\n")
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
) -> int:
    """Run the chat on *session*: the window on a *terminal*, else the line loop.

    ``ish chat`` and ``ish remote chat`` both start here. The window lists
    the sources apart, so it gives the full answer. The line loop gives
    the brief answer unless *full* asks for the full one. With *go_on*,
    go on with the last chat kept of the place, as ``/resume`` does.
    *where* names the place, a tree or a server, when none is kept.
    When the chat kept a turn, name *follow_up*, the line that goes on
    with it later, after the window has left the screen.
    """
    from ish.interfaces.cli.main import hint, report_step

    resumed = chat_log.last(session) if go_on else None
    notice = ""
    if go_on and resumed is None:
        notice = nothing_kept(session, where)
        sys.stderr.write(f"{notice}\n")
    # The ids of the chats that this chat kept. Another process can keep a
    # chat of the same place meanwhile, and that is no turn of this chat.
    saved: set[str] = set()
    if terminal:
        ended = in_a_window(
            session,
            brief=False,
            narrowing=narrowing,
            resumed=resumed,
            notice=notice,
            saved=saved,
            tree=tree,
            config=config,
        )
    else:
        ended = converse(
            session,
            brief=not full,
            narrowing=narrowing,
            report=report_step,
            color=resolve_color(settings.color, sys.stdout),
            render=sys.stdout.isatty(),
            resumed=resumed,
            saved=saved,
        )
    if follow_up and saved:
        hint(settings, f"Continue later: {follow_up}")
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
) -> int:
    """Run the chat of the TUI on *session* until the person quits it.

    Return 130 when Ctrl-C ended it, and 0 for /quit or Ctrl-Q. A type
    or a label of *narrowing* starts ticked. With *resumed*, the window
    goes on with that kept chat. The window shows
    *notice* when it opens, because it hides what stderr shows. Add the
    id of each chat the window keeps to *saved*.
    *tree* and *config* are where the settings came from, which the
    chat keeps its theme against.
    """
    from ish.interfaces.tui.chat import ChatApp

    app = ChatApp(
        session,
        brief=brief,
        narrowing=narrowing,
        theme=tui_theme(session.settings.tui_theme),
        resumed=resumed,
        notice=notice,
        saved=saved,
        tree=tree,
        config=config,
    )
    app.run()
    if app.theme_failure:
        from ish.interfaces.cli.main import hint

        hint(session.settings, app.theme_failure)
    return app.return_code or 0


def for_chat(settings: Settings) -> Settings:
    """Return *settings* with the prompt cache and the compaction of a chat.

    A person reads a reply before the next question, which can come
    more than 5 minutes later. A chat keeps one session until it ends,
    and claude summarizes it when it grows past ``chat_autocompact``.
    """
    return replace(
        settings,
        prompt_cache=settings.chat_prompt_cache,
        autocompact=settings.chat_autocompact,
    )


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
) -> int:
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
    id of each chat the store keeps to *saved*.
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
            model=now.model if now else "",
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
    )

    def go_on(chosen: StoredChat) -> None:
        # Show the last answer as it was kept. No model reads it again.
        loop.chat = start(chosen, loop.chat)
        loop.cited = []
        sys.stdout.write(f"{chosen.turns[-1].answer}\n")
        sys.stderr.write(f"Going on with: {chosen.name}\n")

    if terminal:
        _use_readline()
    sys.stderr.write("Ask about the files. /help names the commands.\n")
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
                sys.stderr.write(f"{steer(loop.chat, word, value)}\n")
            except (ValueError, LanguageModelError) as exc:
                sys.stderr.write(f"{exc}\n")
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
            sys.stderr.write("The chat starts again.\n")
        elif word == "/more":
            last = loop.chat.last
            loop.reply(
                loop.chat.more, question=last.question if last else "", full=True
            )
        elif word == "/chats":
            loop.listed = chat_log.kept(session)
            for number, kept in enumerate(loop.listed, 1):
                sys.stdout.write(f"{number:>3}  {chat_log.summary(kept)}\n")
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
        elif word == "/sources":
            loop.sources()
        elif word == "/open":
            loop.open(words)
        else:
            sys.stderr.write(f"{word} is no command of the chat. /help names them.\n")


def _edit(loop: _Loop, read: Callable[[str], str], *, terminal: bool) -> None:
    """Let the person change the last question, and answer it in place of its turn.

    An empty line, Ctrl-C, or Ctrl-D cancels, and the last turn stays.
    """
    try:
        question = loop.chat.last_question()
    except LookupError as exc:
        sys.stderr.write(f"{exc}\n")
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
            sys.stderr.write(f"{pin(loop.chat, loop.cited, value, files)}\n")
        elif word == "/unpin":
            sys.stderr.write(f"{unpin(loop.chat)}\n")
        elif word == "/why":
            reasons = why(loop.chat, loop.cited, files, session.kind_of)
            sys.stdout.write(f"{reasons}\n")
        elif word == "/fork":
            kept = fork(session, loop.chat, value)
            go_on(kept)
            sys.stderr.write(f"{forked_line(kept)}\n")
        else:
            sys.stderr.write(f"{export(session, loop.chat, value)}\n")
    except (LookupError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")


def _pick(listed: list[StoredChat], words: list[str]) -> StoredChat | None:
    """Return the chat that ``/resume N`` names in *listed*, or None."""
    if len(words) != 2 or not words[1].isdigit():
        return None
    number = int(words[1])
    return listed[number - 1] if 1 <= number <= len(listed) else None

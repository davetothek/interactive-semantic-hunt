"""One chat on a session, as a window shows it: each reply, and its sources apart.

The GUI and the chat of the TUI show the sources of a reply in a list of
their own, so the text of a reply lists none. A full reply shows a block
at a time as the model writes it, and what the model does shows until
the first block. The chat itself is the ``Chat`` use case, which the
line mode of ``ish chat`` and the ``chat`` tool run too. Each of them
starts it through ``start_chat()``, so each asks ``reach()`` of the
session the same way.

``reply``, ``more``, ``retry``, and ``edit`` run on the thread of the
caller, which waits for the model. ``write`` and ``step`` are called on
that thread, so a window hands each to its own loop.

``Conversation.stop()`` ends the reply that runs, for each window. The
window calls ``begin()`` on its own thread as it takes a question, and
gives the handle to the thread that answers. So a stop finds the question
before that thread starts it, and the chat can take the next question
before that thread ends.

The commands that steer a chat are the same in every chat front end:
``/retry``, ``/edit``, ``/model``, ``/type``, ``/label``, and ``/under``.
``steer()`` runs the last four, and each front end shows the line it
returns.

The commands that keep and reuse a chat are the same in every chat
front end too. ``pin()`` and ``unpin()`` run ``/pin`` and ``/unpin``,
``why()`` runs ``/why``, ``fork()`` runs ``/fork``, and ``export()``
runs ``/export``. Source N is the source that a reply marks ``[N]``,
so each front end gives the sources of the last reply it showed.

``about()`` runs ``/about`` in every chat front end, and gives the reply
that each one renders. It asks no model and adds no turn.

``Conversation.delete_chat()`` deletes a kept chat for each window, and
starts a new chat when the deleted chat is the open one.
"""

import os
import textwrap
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import InitVar, dataclass, field, replace
from pathlib import Path
from typing import Any

from ish import paths
from ish.application.answer import Answer
from ish.application.chat import (
    FILTER_WORDS,
    QUERY_WORDS,
    Ask,
    Chat,
    NothingToRead,
    Reading,
    Steering,
    Turn,
)
from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat, StoredSource
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.language_model import LanguageModelError
from ish.application.ports.vector_store import StoreUnreadable
from ish.application.progress import EMBED, READ, Progress
from ish.domain.chunk import Chunk
from ish.domain.stop import Stop
from ish.interfaces import chat_log
from ish.interfaces.busy import FRAMES
from ish.interfaces.completion import label_choices
from ish.interfaces.copies import Opening
from ish.interfaces.format import (
    CLOSEST_LEAD,
    CREDIT,
    NOT_COVERED_TEXT,
    SOURCES_HEADINGS,
    answer_footer,
    answer_usage,
    bracket,
    display_path,
    format_about,
    format_chat,
    format_usage,
    mark_citations,
    symbol_of,
)
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.session import Session, joined
from ish.interfaces.stream import StreamedAnswer
from ish.interfaces.vocabulary import (
    CHAT_HELP,
    SEARCH_COMMAND,
    SEARCH_HELP,
    ChatAction,
    Index,
    index_words,
)
from ish.settings import Settings

# The commands that steer the next question, which ``steer()`` runs.
STEERING = ("/model", "/type", "/label", "/under")

# The commands that answer in place of the last turn.
REPLACING = ("/retry", "/edit")

# The commands that start an answer, or that take the last question for one.
ANSWERING = ("/more", *REPLACING)

# What a front end says when an edit ends with no question.
EDIT_CANCELLED = "The edit is cancelled. The last question stays."

# What a front end says when /edit puts the last question in the field.
EDITING = "Change the question, then press Enter. Esc cancels."

# The commands that keep and reuse a chat.
KEEPING = ("/pin", "/unpin", "/fork", "/export", "/why")

# The command that says what the tree holds, which ``about()`` runs.
ABOUT = "/about"

# What a window shows until ``/about`` has counted the chunks.
COUNTING = "Counting what the tree holds..."

# What each front end says to a question that comes while a reply runs. An
# answer costs time and money, so a second question never ends the first.
WAIT = "Wait for the reply to finish."

# What each front end says when a person stops an answer. A new question
# comes again with /retry. An answer in place of the last one leaves that
# one, so there is nothing to ask again.
RETRY_ASKS = "/retry asks it again."
# What a window says below a full answer that failed. /retry gives a new
# answer, and not the full one.
MORE_ASKS = "/more asks for the full answer again."
STOPPED = f"Stopped. {RETRY_ASKS}"
STOPPED_STAYS = "Stopped. The last answer stays."

# How a reply stands to the last turn of a chat, for a window that shows
# each turn: a new turn, a turn in place of it, the same turn again, as
# /more writes it, or a new turn for the question whose answer failed.
NEW, REPLACE, SAME, AGAIN = "new", "replace", "same", "again"

# What an empty chat says below the name of what it reads.
CHAT_HINTS = (
    "/ lists the commands.",
    "The bar below shows the first keys, and F1 shows all.",
)

# Questions that a person can ask of any tree, which an empty chat offers.
EXAMPLE_QUESTIONS = (
    "What does this tree do?",
    "Where does the program start?",
    "How do I run the tests?",
)

# What a window says when a person deletes the open chat while it replies.
# The reply would keep the chat again as it ends.
DELETE_WHILE_REPLYING = "Wait for the reply to finish, then delete the chat."

# What a chat says when the refresh behind it read or embedded a file.
UP_TO_DATE = f"The index is {index_words(Index.UP_TO_DATE)}."


def changes_the_index(step: Progress) -> bool:
    """Return True for a step of a refresh that reads or embeds a file.

    A refresh that finds nothing to do walks the tree and says nothing
    when it ends.
    """
    return step.stage in (READ, EMBED)


def refresh_failed(error: object) -> str:
    """Return what a front end says when the refresh behind it fails with *error*."""
    return plain_line(f"The refresh of the index failed: {error}")


def model_failed(error: object) -> str:
    """Return what a front end says when the embedding model fails to load.

    The refresh ended well before it, so the index is up to date.
    """
    return plain_line(f"Could not load the model: {error}")


def ask_about(name: str) -> str:
    """Return what an empty chat says first: *name* is the tree or the server."""
    return f"Ask about {plain_line(name)}"


def model_unset(exc: Exception, settings: Settings) -> bool:
    """Return True when *exc* says that no language model is set."""
    return isinstance(exc, LanguageModelError) and not settings.language_model


def no_model(exc: Exception, settings: Settings) -> str:
    """Return why no language model answers, and what to set when none is set."""
    failure = plain(str(exc))
    if not model_unset(exc, settings):
        return failure
    return (
        f"{failure}\n\nName a language model: `language_model` and "
        "`allowed_language_models` in the config file of the user."
    )


@dataclass(frozen=True, slots=True)
class FailedAnswer:
    """What a window shows of an answer that failed: *text*, and the way on.

    With *again*, the command of ``way_on`` can answer the question: ``/more``
    when *full*, else ``/retry``. With *unset*, no language model is set, so a
    person must name one first.
    """

    text: str
    again: bool = False
    unset: bool = False
    full: bool = False

    @property
    def way_on(self) -> str:
        """Return the line that names the command, or nothing when none helps."""
        if not self.again:
            return ""
        return MORE_ASKS if self.full else RETRY_ASKS


def failed_answer(exc: Exception, settings: Settings, turn: str = NEW) -> FailedAnswer:
    """Return what a window shows when an answer fails with *exc*.

    *settings* are those of the session that answers. *turn* says how the reply
    stands to the last turn, and ``SAME`` is a full answer of ``/more``. A
    ``LookupError`` asked no model: the tree has no index, or the chat has no
    answer yet.
    """
    full = turn == SAME
    if isinstance(exc, LookupError):
        return FailedAnswer(plain(str(exc)), full=full)
    if isinstance(exc, LanguageModelError):
        unset = model_unset(exc, settings)
        text = no_model(exc, settings)
        return FailedAnswer(text, again=not unset, unset=unset, full=full)
    text = f"The question failed: {plain(str(exc))}"
    return FailedAnswer(text, again=True, full=full)


# The lists of values that a front end offers for the argument of a
# command, by name.
MODELS, TYPES, LABELS = "models", "types", "labels"


@dataclass(frozen=True, slots=True)
class ChatCommand:
    """One command of a chat: its name, what it takes, and what it does.

    *argument* names what follows the name, and is empty for none.
    *values* names the list of values that a front end offers for the
    argument: ``MODELS``, ``TYPES``, or ``LABELS``, or empty for none.
    """

    name: str
    argument: str
    description: str
    values: str = ""

    @property
    def usage(self) -> str:
        """Return the name with what it takes, as ``/model NAME``."""
        return f"{self.name} {self.argument}".rstrip()


# Every command of a chat, in the order a list shows them. The line chat
# runs each of them. The chat of the terminal and the Chat view of the
# window take the commands they run through ``chat_commands()``.
CHAT_COMMANDS = (
    ChatCommand("/more", "", "the full answer of the last question, from what it read"),
    ChatCommand("/retry", "", "ask the last question again, with a new search"),
    ChatCommand(
        "/edit", "", "change the last question, and ask it in place of the last turn"
    ),
    ChatCommand(
        "/model",
        "NAME",
        "answer with model NAME. /model alone names the choices",
        MODELS,
    ),
    ChatCommand(
        "/type", "KIND", "search only chunks of KIND. /type alone clears it", TYPES
    ),
    ChatCommand(
        "/label",
        "NAME",
        "search only files with label NAME. /label -NAME leaves them out. "
        "/label alone clears it",
        LABELS,
    ),
    ChatCommand(
        "/under",
        "PATH",
        "search only at or under the directory PATH. /under alone clears it",
    ),
    ChatCommand(
        "/pin",
        "N",
        "read source N of the last answer in each next answer. "
        "/pin alone names the pins",
    ),
    ChatCommand("/unpin", "", "let the search alone choose what each answer reads"),
    ChatCommand(
        "/why", "", "why the last answer read each source: score, slot, rerank"
    ),
    # With no argument in the usage of this one and of /server, Enter runs a command
    # chosen in the list.
    ChatCommand(
        ABOUT,
        "",
        "what this tree holds, under the filters. /about NAME says it of one part",
    ),
    ChatCommand("/sources", "", "the chunks the last answer read"),
    ChatCommand("/open", "N", "open source N in your editor, or show its link"),
    ChatCommand("/copy", "", CHAT_HELP[ChatAction.COPY_ANSWER]),
    ChatCommand(
        "/new", "", "forget the chat so far, and keep the model and the filters"
    ),
    ChatCommand("/chats", "", "the chats kept of this tree, the last first"),
    ChatCommand("/resume", "N", "go on with chat N of /chats"),
    ChatCommand(
        "/fork", "N", "go on with a new chat that keeps turns 1 to N of this one"
    ),
    ChatCommand(
        "/export",
        "[md|json] [PATH]",
        "write the chat with the path and lines of its sources",
    ),
    ChatCommand(
        "/tree", "[PATH]", "open the tree at PATH, or list the trees and the server"
    ),
    ChatCommand("/server", "", "read the server. /server NAME reads one of several"),
    ChatCommand(SEARCH_COMMAND, "", SEARCH_HELP),
    ChatCommand("/help", "", "these commands"),
    ChatCommand("/quit", "", "end the chat"),
)


def chat_commands(names: Sequence[str]) -> tuple[ChatCommand, ...]:
    """Return the commands of *names*, in the order of ``CHAT_COMMANDS``.

    Raise ``KeyError`` for a name that is no command of a chat, so a
    front end cannot offer a command that the list does not describe.
    """
    known = {command.name: command for command in CHAT_COMMANDS}
    for name in names:
        if name not in known:
            raise KeyError(f"{name} is no command of a chat.")
    return tuple(c for c in CHAT_COMMANDS if c.name in names)


def command_entries() -> list[dict[str, str]]:
    """Return each command of ``CHAT_COMMANDS`` as data, in the order of the list.

    Each entry gives ``name``, ``argument``, and ``description``. The
    ``chats`` tool gives this list, so a client in another language,
    such as the VS Code extension, reads the commands from ish.
    """
    return [
        {"name": c.name, "argument": c.argument, "description": c.description}
        for c in CHAT_COMMANDS
    ]


@dataclass(frozen=True, slots=True)
class Suggestion:
    """One line of the list that a ``/`` at the start of a question shows.

    *text* is what the field holds once the person picks the line.
    *label* is what the line shows first, and *detail* what it does.
    *complete* says the picked line asks for nothing more, so Enter
    sends it.
    """

    text: str
    label: str
    detail: str
    complete: bool


def suggestions(
    line: str,
    commands: Sequence[ChatCommand],
    values: Mapping[str, Sequence[str]],
) -> list[Suggestion]:
    """Return the commands, or the values of one command, that *line* starts.

    A line that starts with ``/`` and holds no space gives each command
    whose name it starts. A command name, a space, and the start of a
    value gives each value of the list of that command, from *values*,
    that starts with it and is not all of it. A label takes a ``-`` and a
    comma, as in a query. A question, a value of no list, and a second word
    give none.
    """
    if not line.startswith("/") or "\n" in line:
        return []
    word, space, rest = line.partition(" ")
    if not space:
        return [
            Suggestion(
                command.name + (" " if command.argument else ""),
                command.usage,
                command.description,
                not command.argument,
            )
            for command in commands
            if command.name.startswith(word)
        ]
    command = next((c for c in commands if c.name == word), None)
    if command is None or not command.values or " " in rest:
        return []
    offered = values.get(command.values, ())
    if command.values == LABELS:
        offered = label_choices(rest, offered)
    return [
        Suggestion(f"{word} {value}", value, "", True)
        for value in offered
        if value.startswith(rest) and value != rest
    ]


def starts_values(line: str, before: str, command: str) -> bool:
    """Return True when *line* now asks for a value of *command*.

    *before* is the text that the field held at the last key. A window that stays
    open reads the labels again here, once for each command that a person types.
    """
    start = f"{command} "
    return line.startswith(start) and not before.startswith(start)


def first_mark(line: str) -> int:
    """Return the line that a new list of *line* marks: the first command, or none.

    A list of commands marks its first, so Enter or Tab finishes the
    name. A list of values marks none, so Enter sends the command as it
    is, such as ``/model`` that names the choices.
    """
    return -1 if " " in line else 0


def picked(
    line: str,
    found: Sequence[Suggestion],
    marked: int,
    *,
    enter: bool,
    moved: bool = False,
) -> tuple[str, bool]:
    """Return the text of the field after a pick from *found*, and whether to send it.

    A command can cost a model call, so Enter never runs a name that the
    person did not write or choose. Tab takes the marked line, or the
    first, and sends nothing. Enter sends the line as it is when no line
    is marked, or when it holds the whole name of the marked command.
    Enter takes a line that the person *moved* the mark to with the
    arrows, and sends it when it asks for nothing more. Else Enter only
    finishes the name, as Tab does.
    """
    if not 0 <= marked < len(found):
        if enter or not found:
            return line, enter
        marked = 0
    choice = found[marked]
    if enter and line.strip() == choice.text.strip():
        return line, True
    return choice.text, enter and moved and choice.complete


def help_lines(commands: Sequence[ChatCommand], width: int = 80) -> str:
    """Return a line for each of *commands*: its name and arguments, and what it does.

    A long usage takes a line of its own, and a long description goes
    on below, under the start of the descriptions.
    """
    lines = []
    indent = " " * 15
    for command in commands:
        usage = command.usage
        if len(usage) > 11:
            lines.append(f"  {usage}")
            first = indent
        else:
            first = f"  {usage:<13}"
        lines += textwrap.wrap(
            command.description,
            width,
            initial_indent=first,
            subsequent_indent=indent,
        )
    return "\n".join(lines) + "\n"


# What /pin alone and /unpin say when no source is pinned.
NO_PIN = "No source is pinned. /pin N pins source N of the last answer."

# What /why says below the sources that a rerank model chose.
NO_REASON = (
    "The rerank model gives no reason for a choice, so each line shows "
    "the score and the slot."
)


def start_chat(
    session: Session,
    ask: Ask,
    *,
    brief: bool,
    kept: StoredChat | None = None,
    conversation: str = "",
    prepared: bool = False,
    saved: set[str] | None = None,
    filters: Filters | None = None,
    model: str = "",
    pins: Sequence[Chunk] = (),
    on_title: Callable[[str, str], None] | None = None,
) -> Chat:
    """Start a chat on *session* that answers through *ask*.

    Every chat front end starts its chat here: the GUI, the chat window
    of the terminal, the line chat, and the ``chat`` tool. Each turn
    asks ``reach()`` of the session first. A tree that reaches no index
    raises ``NothingToRead`` with the shared text, and a partial answer
    carries that text as the note of its turn. A turn during a refresh
    of the index on a thread carries ``REFRESHING`` as its note. Build
    the models of the session after the first reach and before the first
    search, so a
    tree with no index says so before a missing model does. *prepared*
    says the caller built them already. Add the id of the chat to
    *saved* each time the store keeps it. Search under *filters*, read
    each chunk of *pins*, and answer with *model*, one of ``models()``
    of the session. The store keeps the title that ``title()`` of the
    session writes after the first answer, unless ``chat_titles`` is off,
    and gives *on_title* the id of the chat and the title when it lands,
    on the thread of the title.

    With *kept*, go on with that kept chat, under its id: its turns are
    the history, and ``/retry`` and ``/edit`` take its last question
    until the chat answers.
    """
    settings = session.settings
    built = [prepared]
    prior = chat_log.resumed(kept) if kept is not None else ""
    asked = kept.turns[-1].question if kept is not None and kept.turns else ""

    def reach() -> str | None:
        found = session.reach()
        if found.empty:
            raise NothingToRead(found.missing)
        if not built[0]:
            session.prepare(brief)
            built[0] = True
        return found.note

    return Chat(
        ask,
        brief=brief,
        write_query=session.query_for,
        budget_tokens=settings.chat_history_tokens,
        query_tokens=settings.chat_query_tokens,
        on_turn=chat_log.recorder(
            session,
            saved=saved,
            title=session.title if settings.chat_titles else None,
            on_title=on_title,
        ),
        prior=prior,
        conversation=kept.id if kept is not None else conversation,
        reach=reach,
        filters=filters or Filters(),
        # Ask for the models only when a person names one. A session
        # builds them to name them.
        models=lambda: session.models(),
        model=model,
        prior_question=asked,
        pins=pins,
    )


def steer(chat: Chat, word: str, value: str = "") -> str:
    """Run the command *word* of a chat with *value*, and return the line to show.

    ``/model NAME`` answers the next questions with that model, and
    ``/model`` alone names the model in use and the choices. ``/type``,
    ``/label``, and ``/under`` set a filter of the next searches, and
    each alone clears its filter. Raise ``ValueError`` with one line for
    a value the chat refuses. Raise ``LanguageModelError`` when the
    session has no model to name.
    """
    value = value.strip()
    if word == "/model":
        return str(chat.use_model(value) if value else chat.models())
    if word.removeprefix("/") not in FILTER_WORDS:
        raise ValueError(f"{word} is no command that steers a chat.")
    return filters_line(chat.narrow(word.removeprefix("/"), value))


def filters_line(filters: Filters, pins: Sequence[Chunk] = ()) -> str:
    """Return one line that names the filters of the next searches, and the pins."""
    line = plain_line(f"Filters: {filters.words() or 'none'}")
    return f"{line} · {pinned(pins)}" if pins else line


def pinned(pins: Sequence[Chunk]) -> str:
    """Return how many sources each next answer reads whatever it finds."""
    return f"{len(pins)} pinned"


def steering_words(filters: Filters, pins: Sequence[Chunk] = ()) -> str:
    """Return the *filters* and the *pins* of a chat in a few words, or empty.

    A prompt or the border of a field shows them, where a line is short.
    """
    words = plain_line(filters.words())
    if pins:
        words = f"{words} {pinned(pins)}".strip()
    return words


def place_of(chunk: Chunk, files: Files | None = None) -> str:
    """Return the path and the lines of *chunk*, as a person reads them."""
    shown = display_path(chunk.path, files=files, openable=False)
    return plain_line(f"{shown}{chunk.location.render()}")


# What a window says above a source of a kept chat. The store keeps the
# path and the lines of a source, and no text, so a window reads the
# lines again through the session.
READ_AGAIN = (
    "A kept chat keeps where a source is, not its text. "
    "These lines are read again from the tree."
)
MAY_HAVE_CHANGED = (
    "May have changed since this answer: the file changed after the chat began."
)
NOT_READ_AGAIN = "A kept chat keeps where a source is, not its text."
READING_AGAIN = "Reading the lines of the source again..."


@dataclass(frozen=True, slots=True)
class KeptText:
    """The text a window shows of a source of a kept chat, and what it says above it.

    *text* is the lines read again, or why they cannot be read when not
    *read*. *changed* says the file changed after the chat began. *chunk*
    is the source with the path that the session read, which opens, and
    the language of its file, which colors the text. *down* says the
    server did not answer. *retry* says the read failed in a way that a new
    try can fix, so a window reads the source again when the person marks it.
    """

    text: str
    note: str
    read: bool
    chunk: Chunk
    changed: bool = False
    down: bool = False
    retry: bool = False


def kept_chunk(source: StoredSource) -> Chunk:
    """Return the chunk a source of a kept chat names: a path and lines, no text."""
    symbol = source.title.rsplit(" > ", 1)[-1]
    return Chunk(
        path=Path(source.path),
        text="",
        kind="",
        language="",
        symbol=symbol or None,
        start_line=source.start_line,
        end_line=source.end_line,
    )


def kept_credits(text: str) -> list[str]:
    """Return the line of each credit in the list of sources of a kept answer.

    A kept chat holds them in its Markdown *text*, so a window shows them
    again with no question to a server.
    """
    found: list[str] = []
    listing = False
    for line in text.split("\n"):
        if line.startswith("## "):
            listing = line in SOURCES_HEADINGS
        elif listing and line.startswith(CREDIT):
            found.append(plain_line(line))
    return found


def without_sources(text: str) -> str:
    """Return the Markdown of a kept answer without its list of sources.

    A window that lists the sources of an answer in a panel shows the
    answer this way: the GUI, and the chat of the terminal while the
    sources stand beside it. A section after the list, such as the
    follow-up searches, stays. The sentence that leads into the closest
    sources goes with their list, so the text does not end on it.
    """
    kept: list[str] = []
    listing = False
    for line in text.split("\n"):
        if line.startswith("## "):
            listing = line in SOURCES_HEADINGS
        if not listing:
            if line.endswith(NOT_COVERED_TEXT):
                line = line.removesuffix(f" {CLOSEST_LEAD}")
            kept.append(line)
    return "\n".join(kept).rstrip()


def reply_text(reply: str) -> str:
    """Return the Markdown of *reply* as a chat shows it.

    One rule for a new reply and a kept one: no list of sources, as
    ``without_sources()`` leaves it out, each citation as ``[n]``, and no
    whitespace at the end. A kept answer marks a citation as a footnote,
    `` [^n]``, whose definition goes with the list. The space before the
    footnote stays, so a citation has one space before it. The chat of the
    terminal shows a kept reply as this text. Copy does not give it: see
    ``copy_text()``.
    """
    return plain(mark_citations(without_sources(reply), bracket))


def copy_text(markdown: str) -> str:
    """Return the Markdown that Copy gives for a stored reply, *markdown*.

    Each chat that copies a reply does so through this function,
    for a new reply and for a kept one. A new reply gives the Markdown of
    ``chat_log.markdown_of()``, and a kept reply gives the Markdown it
    holds, so both are the form of ``ish ask --copy``: the answer, each
    citation as a footnote, and below it the list of its sources, with
    the number of each source as its citation. A list that holds no
    source leaves its heading out, and so does a reply with no list. The
    copy holds no control character, because a paste can end in a terminal.
    """
    kept: list[str] = []
    lines = markdown.split("\n")
    at = 0
    while at < len(lines):
        line = lines[at]
        if line in SOURCES_HEADINGS:
            end = at + 1
            while end < len(lines) and not lines[end].startswith("## "):
                end += 1
            if not any(item.strip() for item in lines[at + 1 : end]):
                at = end
                continue
        kept.append(line)
        at += 1
    return plain("\n".join(kept)).rstrip()


def read_kept(session: Session, chunk: Chunk, since: float) -> KeptText:
    """Read a source of a kept chat again, through ``reread()`` of *session*.

    The GUI and the chat of the terminal show a source of a kept chat
    through this function. A kept chat keeps no text, so the lines are
    those of the tree now. Mark them as changed when the file changed
    after *since*, the time the chat began. A session that cannot tell
    when a file changed marks nothing.
    """
    again = session.reread(chunk)
    if again.text is None:
        return KeptText(
            again.reason,
            NOT_READ_AGAIN,
            False,
            chunk,
            down=again.down,
            retry=again.down,
        )
    named = replace(
        chunk,
        path=again.path or chunk.path,
        language=again.language or chunk.language,
    )
    changed = again.changed is not None and again.changed > since
    note = MAY_HAVE_CHANGED if changed else READ_AGAIN
    return KeptText(again.text, note, True, named, changed)


def kept_opening(session: Session, kept: KeptText | None) -> Opening:
    """Return where a source of a kept chat opens, from what ``read_kept()`` gave.

    The GUI and the chat of the terminal open a source of a kept chat
    through this function. A kept chat keeps no text, so a source of a
    server opens its whole file at the path read again, or the lines
    read again when the whole file does not open. A source of a tree
    here opens its file. *kept* is None while the lines are read. A source
    opens only once its lines read, so a path outside the tree never
    reaches an editor. Otherwise the opening says why nothing opens.
    """
    if kept is None:
        return Opening(missing=READING_AGAIN)
    if not kept.read:
        return Opening(missing=kept.text)
    return session.opening(kept.chunk, kept.text)


def pins_line(pins: Sequence[Chunk], files: Files | None = None) -> str:
    """Return one line that names each pinned source, or says there is none."""
    if not pins:
        return NO_PIN
    return "Pinned: " + ", ".join(place_of(chunk, files) for chunk in pins)


def pin(
    chat: Chat, cited: Sequence[Chunk], value: str, files: Files | None = None
) -> str:
    """Run ``/pin`` with *value* on *chat*, and return the line to show.

    ``/pin N`` makes each next answer read source N of the last reply,
    whatever the search finds. *cited* is the sources of that reply, by
    number. ``/pin`` alone names the pins. Raise ``LookupError`` before
    the first answer, and ``ValueError`` for a number that names no
    source.
    """
    value = value.strip()
    if not value:
        return pins_line(chat.pins, files)
    chat.latest("/pin")
    if not cited:
        raise ValueError("The last answer cites no source to pin.")
    count = len(cited)
    if not value.isdigit() or not 1 <= int(value) <= count:
        raise ValueError(f"Give the number of a source: /pin 1 to /pin {count}.")
    return pins_line(chat.pin(cited[int(value) - 1]), files)


def unpin(chat: Chat) -> str:
    """Run ``/unpin`` on *chat*: the search alone chooses what each answer reads."""
    chat.unpin()
    return NO_PIN


def why(
    chat: Chat,
    cited: Sequence[Chunk],
    files: Files | None = None,
    kind_of: Callable[[Chunk], str] | None = None,
) -> str:
    """Run ``/why`` on *chat*, and return the lines to show.

    Give one line for each source the last answer read, best first: its
    number in the reply, as *cited* holds them, or ``-`` for a source it
    read and did not cite, then where it is, the score of its search,
    the slot that offered it, and the rerank model that chose it. Raise
    ``LookupError`` before the first answer.
    """
    reasons = chat.why()
    if not reasons:
        return "The last answer read no source."
    numbers = {chunk: number for number, chunk in enumerate(cited, 1)}
    lines = ["Why the last answer read each source, best first:"]
    for reason in reasons:
        chunk = reason.chunk
        mark = f"[{numbers[chunk]}]" if chunk in numbers else "-"
        kind = f"  {kind_of(chunk)}" if kind_of is not None else ""
        score = "no score" if reason.score is None else f"score {reason.score:.3f}"
        chosen = f"  chosen by {reason.chosen}" if reason.chosen else ""
        lines.append(
            plain_line(
                f"{mark} {place_of(chunk, files)}{kind}  {symbol_of(chunk)}"
                f"  {score}  slot {reason.slot}{chosen}"
            )
        )
    if any(reason.chosen for reason in reasons):
        lines.append(NO_REASON)
    return "\n".join(lines)


def about(
    session: Session,
    chat: Chat,
    value: str = "",
    narrowing: Mapping[str, Any] | None = None,
) -> "Reply":
    """Run ``/about`` with *value*, and return the reply to show.

    Say what the tree of *session* holds, or the part that *value* names. Count
    under the filters that the next question has: a filter word in *value*, then
    those of *chat*, then *narrowing*. The note of the reply says what the counts
    leave out, as that of a turn does. When it gives the age of the index too, the
    text leaves that out. Ask no model, and add no turn, so the last
    answer stays the last one. Raise ``ValueError`` with one line for an unknown
    name, and for a tree or a server that does not say.
    """
    given = Reading(filters=chat.filters).narrowed(narrowing or {})
    filters = {word: given[word] for word in QUERY_WORDS if given.get(word)}
    try:
        told = session.described(value, **filters)
        # Ask after the count, because only an open finds an index to leave out.
        note = joined(session.reach().note, told.note)
        if f" {told.checked}" in (note or ""):
            told = replace(told, checked="")
        return Reply(format_about(told), [], note=note)
    except (ChunkSourceError, StoreUnreadable, OSError) as exc:
        raise ValueError(str(exc)) from exc


def fork(session: Session, chat: Chat, value: str = "") -> StoredChat:
    """Run ``/fork`` with *value*: keep the turns 1 to N of *chat* as a new chat.

    ``/fork`` alone takes every turn. The front end goes on with the
    chat it returns, as with a kept chat. Raise ``LookupError`` for a
    chat with no turn, and ``ValueError`` for a number that names no
    turn.
    """
    value = value.strip()
    if value and not value.isdigit():
        raise ValueError("Give the number of a turn: /fork N")
    return chat_log.fork(session, chat, int(value) if value else None)


def forked_line(kept: StoredChat) -> str:
    """Return what a front end says when it goes on with the fork *kept*."""
    count = len(kept.turns)
    turns = "turn 1" if count == 1 else f"turns 1 to {count}"
    return plain_line(f"A new chat goes on from {turns}: {kept.name}")


def export_form(value: str) -> tuple[str, str]:
    """Return the form and the path that the *value* of ``/export`` names.

    The first word is the form only when it is ``md`` or ``json``, and
    the rest of the value is the path, spaces and all. With no form
    word, the suffix of the path names the form: none or ``.md`` is
    Markdown, and ``.json`` is JSON. Raise ``ValueError`` for another
    suffix, so a path never names a form that the file does not hold.
    """
    value = value.strip()
    word, _space, rest = value.partition(" ")
    if word in chat_log.FORMS:
        return word, rest.strip()
    suffix = Path(value).suffix.lower()
    if suffix in ("", ".md"):
        return "md", value
    if suffix == ".json":
        return "json", value
    raise ValueError(
        f"/export writes md or json, not {suffix.lstrip('.')}. "
        "Name the form: /export md PATH, or /export json PATH."
    )


def exports() -> Path:
    """Return the folder of an export with no path: ``exports/`` in the data folder.

    A file there is out of the tree that the index reads, and the folder
    is there when the working directory is not one to write in, as for
    a window that starts in ``/``.
    """
    return paths.data_dir() / "exports"


def export(
    session: Session,
    chat: Chat,
    value: str = "",
    *,
    here: Path | None = None,
    folder: Path | None = None,
    clock: Callable[[], float] = time.time,
) -> str:
    """Run ``/export [md|json] [PATH]``: write *chat* to a file, and return the line.

    ``export_form()`` reads the form and the path. Write what a kept chat
    holds: the questions, the answers, and the path and lines of each
    source, and no text of a source. A relative path starts at *here*,
    the working directory unless given. With no path, write a file named
    by the time in *folder*, ``exports()`` unless given, so nothing goes
    into the tree. A path that is a folder gets a file of that name too.
    Write a new file only the user can read, and never over a file that
    is there. Return the line that says where the file is. Raise
    ``LookupError`` for a chat with no turn, and ``ValueError`` for a
    form no export writes, a file that is there, or a file that cannot
    be written.
    """
    form, given = export_form(value)
    kept = chat_log.current(session, chat)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock()))
    name = f"ish-chat-{stamp}.{form}"
    if given:
        path = Path(given).expanduser()
        if not path.is_absolute():
            path = (here or Path.cwd()) / path
    else:
        path = folder or exports()
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            raise ValueError(f"Cannot write {path}: {exc.strerror or exc}") from None
    if path.is_dir():
        path = path / name
    text = chat_log.exported(kept, form)
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError(
            f"{path} is there already, and stays as it is. "
            f"Name another file: /export {form} PATH"
        ) from None
    except OSError as exc:
        raise ValueError(f"Cannot write {path}: {exc.strerror or exc}") from None
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    return f"Wrote the chat to {path}"


def command_of(line: str) -> tuple[str, str]:
    """Return the first word of a command *line*, and the rest of the line."""
    word, _space, rest = line.strip().partition(" ")
    return word, rest.strip()


def asks(line: str) -> bool:
    """Return True when *line* starts an answer, or takes the last question for one.

    Such a line waits while an answer runs. Each other command works then, and
    changes nothing of that answer. ``Conversation.begin()`` sees to that.
    """
    word, _rest = command_of(line)
    return not word.startswith("/") or word in ANSWERING


def taken(narrowing: Mapping[str, object] | None) -> tuple[Filters, dict[str, object]]:
    """Return the filters a chat command sets, out of *narrowing*, and the rest.

    A type, a label, or a path of the command line starts as a filter
    of the chat, so its command clears it. The other filters, such as
    the languages, go with each question as they are.
    """
    rest = dict(narrowing or {})
    found: dict[str, Any] = {}
    for name in FILTER_WORDS:
        value = rest.pop(name, None)
        if name == "under":
            found[name] = str(value or "")
        else:
            found[name] = _words_of(value)
    return Filters(**found), rest


def _words_of(value: object) -> tuple[str, ...]:
    """Return a filter value of a command line as a tuple of words."""
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, Sequence):
        return tuple(str(v) for v in value)
    return ()


def turn_usage(
    answer: Answer, *, timing: bool = False, unread: Sequence[Chunk] = ()
) -> str:
    """Return what *answer* took, to show beside its turn.

    Give the one line of ``answer_footer()``: the time, the model, the
    chunks read, and the cost. With *timing*, as the ``timing`` setting
    asks, give the table of each stage instead. Every chat front end
    shows it, so a person who chose another model with ``/model`` sees
    what each turn cost. Name the count of *unread*, the pins that the
    answer did not read, because their text did not fit or could not be
    read: a pin promises to read a source, and the person must see when
    it did not.
    """
    usage = plain(
        format_usage(answer_usage(answer)) if timing else answer_footer(answer)
    )
    if not unread:
        return usage
    missed = f"{len(unread)} pinned not read"
    return f"{usage}\n{missed}" if timing else f"{usage} · {missed}"


# What a window shows before the step under way, below the table of ish. A
# chat shows the steps before the first block with the same mark.
_UNDER_WAY = f"\n{FRAMES[0]} "


def stopped_text(blocks: str, said: str) -> str:
    """Return the reply that a window shows after a stop.

    *blocks* are the ones that the window showed, which stay above *said*.
    A step below them ended with the stop, so leave it out.
    """
    kept, under_way, step = blocks.rpartition(_UNDER_WAY)
    # A step is the last line of what shows.
    blocks = kept if under_way and "\n" not in step.rstrip() else blocks
    return "\n\n".join(filter(None, (blocks, said)))


def standing(chat: Chat) -> str:
    """Return how ``/retry`` and ``/edit`` of *chat* stand to its last turn.

    The question whose answer failed, and the last question of a kept
    chat before the chat answers, come as a new turn, ``AGAIN``. Else
    the reply takes the place of the last turn, ``REPLACE``.
    """
    return AGAIN if chat.asks_again else REPLACE


def retried_question(chat: Chat) -> str:
    """Return the question that a front end shows for ``/retry`` of *chat*.

    Show the question that ``/retry`` asks, as ``Chat.last_question()``
    gives it. Show the command when the chat has none, so the reply that
    says so stands under it.
    """
    try:
        return chat.last_question()
    except LookupError:
        return "/retry"


def _no_link(_chunk: Chunk) -> str:
    """Link no source. A window lists the sources apart, and opens them itself."""
    return ""


def _quiet(_text: str) -> None:
    """Show nothing."""


@dataclass(frozen=True, slots=True)
class Reply:
    """The Markdown of one reply, its sources by number, and what it searched.

    *note* is the text of a partial answer, which a window shows beside it.
    *usage* says what the turn took, from ``turn_usage()``. *read* is each
    chunk the model read, best first, so a window can list the sources it
    read and did not cite. *markdown* is the reply as the store keeps it,
    which ``copy_text()`` turns into what Copy gives. *closest* is what the model
    read for a question that the documents do not cover. Such a reply cites
    nothing.
    """

    text: str
    cited: list[Chunk]
    searched: tuple[str, ...] = ()
    note: str | None = None
    usage: str = ""
    read: tuple[Chunk, ...] = ()
    markdown: str = ""
    closest: tuple[Chunk, ...] = ()

    @property
    def shown(self) -> str:
        """Return the Markdown a window shows: the reply, then its note."""
        return self.text if self.note is None else f"{self.text}\n\n> {self.note}"


@dataclass(frozen=True, slots=True)
class _Running:
    """The reply that runs, or that waits for the thread that answers.

    *turn* says how it stands to the last turn of the chat.
    """

    stop: Stop
    question: str
    turn: str


@dataclass
class Conversation:
    """Hold one chat on *session*, and turn each answer into a reply to show.

    *narrowing* returns the filters of each question that no command of
    the chat sets, such as the languages, as keywords of ``ask``. The
    chat starts under *filters* with *model*, and its commands change
    them. A brief chat writes the short answer alone, which streams
    nothing.
    """

    session: Session
    brief: bool = False
    narrowing: Callable[[], Mapping[str, object]] = dict
    # The id of each chat of this conversation that the store keeps.
    saved: set[str] = field(default_factory=set)
    # The filters and the model the chat starts with. The chat holds them
    # from then on, and its commands change them.
    filters: InitVar[Filters | None] = None
    model: InitVar[str] = ""
    # Hear of a title that the rerank model wrote, by the id of its chat,
    # on the thread of the title. A window hands it to its own loop.
    on_title: Callable[[str, str], None] | None = None
    _chat: Chat = field(init=False)
    _stream: StreamedAnswer | None = field(default=None, init=False)
    _step: Callable[[Any], None] | None = field(default=None, init=False)
    # The text of each source a reply cited. A server keeps the texts of
    # its last answer alone, and a window shows a source of any reply.
    _texts: dict[Chunk, str] = field(default_factory=dict, init=False)
    # The sources of the last reply, by number, which /pin and /why name.
    _cited: list[Chunk] = field(default_factory=list, init=False)
    # True from the question to the end of its reply, or to the stop.
    _replying: bool = field(default=False, init=False)
    _running: _Running | None = field(default=None, init=False)
    # What the chat held as ``begin()`` took the last question. Only that
    # question can still get an answer, so its thread reads this one.
    _steering: Steering | None = field(default=None, init=False)

    def __post_init__(self, filters: Filters | None, model: str) -> None:
        self._chat = self._begin(filters=filters or Filters(), model=model)

    @property
    def chat(self) -> Chat:
        """Return the chat."""
        return self._chat

    def steer(self, word: str, value: str = "") -> str:
        """Run the command *word* of the chat with *value*, as ``steer()`` does."""
        return steer(self._chat, word, value)

    def last_question(self) -> str:
        """Return the last question, for a person to change before ``edit``."""
        return self._chat.last_question()

    def pin(self, value: str = "") -> str:
        """Run ``/pin`` with *value* on the sources of the last reply, as ``pin()``."""
        return pin(self._chat, self._cited, value, self.session.files)

    def unpin(self) -> str:
        """Run ``/unpin``, as ``unpin()`` does."""
        return unpin(self._chat)

    def why(self) -> str:
        """Run ``/why`` on the sources of the last reply, as ``why()`` does."""
        session = self.session
        return why(self._chat, self._cited, session.files, session.kind_of)

    def about(self, value: str = "") -> Reply:
        """Run ``/about`` with *value*, as ``about()`` does. It can take a second."""
        return about(self.session, self._chat, value, self.narrowing())

    def export(self, value: str = "") -> str:
        """Run ``/export`` with *value*, as ``export()`` does."""
        return export(self.session, self._chat, value)

    def fork(self, value: str = "") -> StoredChat:
        """Run ``/fork`` with *value*, and return the new chat.

        A window shows the turns of the new chat, then goes on with it
        through ``resume``, as with any kept chat.
        """
        return fork(self.session, self._chat, value)

    def title(self) -> str:
        """Return the name of the chat, as ``chat_log.title_of()`` gives it."""
        return chat_log.title_of(self.session, self._chat)

    def begin(self, question: str, turn: str = NEW) -> Stop:
        """Take *question*, and return the handle for the thread that answers it.

        *turn* says how the reply stands to the last turn, such as ``REPLACE``.
        Give the handle to ``reply``, ``retry``, ``edit``, or ``more``. The
        reply runs under the filters, the model, and the pins of now. A command
        that sets another of them while the reply runs steers the next one.
        """
        self._steering = self._chat.steering
        self._running = _Running(Stop(), question, turn)
        self._replying = True
        return self._running.stop

    def stop(self) -> str:
        """End the reply that runs, and return what a window says then.

        Return an empty text when no reply runs, and when the reply is kept
        already. The question is no turn of the chat, and nothing of its reply
        comes later. ``/retry`` asks a new question again, and an answer in
        place of the last turn leaves that turn. The blocks on the screen are
        the affair of the window: they stay above the text, and no chat keeps
        them.
        """
        running = self._running
        if running is None or not running.stop.stop():
            return ""
        self._running = None
        self._replying = False
        if running.turn in (REPLACE, SAME):
            return STOPPED_STAYS
        self._chat.remember(running.question)
        return STOPPED

    def retry(
        self,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
        stop: Stop | None = None,
    ) -> Reply:
        """Ask the last question again, with a new search, in place of its turn.

        Raise ``LookupError`` before the first answer, as ``Chat.retry`` does.
        """
        question = retried_question(self._chat)
        stop = stop or self.begin(question, standing(self._chat))
        return self._run(
            question, lambda chat: chat.retry(stop, self._steering), write, step, stop
        )

    def edit(
        self,
        question: str,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
        stop: Stop | None = None,
    ) -> Reply:
        """Answer *question* in place of the last turn, as ``Chat.edit`` does."""
        stop = stop or self.begin(question, standing(self._chat))
        return self._run(
            question,
            lambda chat: chat.edit(question, stop, self._steering),
            write,
            step,
            stop,
        )

    def reply(
        self,
        question: str,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
        stop: Stop | None = None,
    ) -> Reply:
        """Answer *question* in the light of the chat so far.

        Give *write* the text shown so far each time a block comes, and
        *step* what the answer does until the first block. While only the
        table of ish shows, give each step to *write*, below that table. Raise
        ``NothingToRead`` with the shared text for a tree with no index, and
        ``Stopped`` after ``stop()``. *stop* is the handle of ``begin()``.
        """
        stop = stop or self.begin(question)
        return self._run(
            question,
            lambda chat: chat.ask(question, stop, self._steering),
            write,
            step,
            stop,
        )

    def more(
        self,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
        stop: Stop | None = None,
    ) -> Reply:
        """Write the full answer of the last question, from what it read.

        Raise ``LookupError`` before the first answer, with the text of
        ``Chat.more``.
        """
        last = self._chat.last
        question = last.question if last is not None else ""
        stop = stop or self.begin(question, SAME)
        return self._run(
            question, lambda chat: chat.more(stop, self._steering), write, step, stop
        )

    def _begin(
        self,
        kept: StoredChat | None = None,
        *,
        filters: Filters,
        model: str = "",
        pins: Sequence[Chunk] = (),
    ) -> Chat:
        """Start the chat, kept as it goes, and going on with *kept* when given."""
        return start_chat(
            self.session,
            self._answer,
            brief=self.brief,
            kept=kept,
            saved=self.saved,
            filters=filters,
            model=model,
            pins=pins,
            on_title=self.on_title,
        )

    def resume(self, kept: StoredChat) -> None:
        """Go on with the chat *kept*: the next question reads its history.

        Keep the filters, the pins, and the model of the chat so far,
        which the store does not keep.
        """
        self._texts.clear()
        self._cited = []
        self._chat = self._begin(
            kept,
            filters=self._chat.filters,
            model=self._chat.model,
            pins=self._chat.pins,
        )

    def delete_chat(self, chat_id: str) -> bool:
        """Delete the kept chat *chat_id*, as ``chat_log.delete_chat()`` does.

        Every window that deletes a chat calls this. The open chat cannot
        go on once its file is gone, so a new chat takes its place. Return
        True then, so the window clears the turns it shows. Raise
        ``ValueError`` with ``DELETE_WHILE_REPLYING`` for the open chat
        while it replies, and as ``chat_log.delete_chat()`` does.
        """
        if self._replying and self._chat.id == chat_id:
            raise ValueError(DELETE_WHILE_REPLYING)
        chat_log.delete_chat(self.session, chat_id)
        if self._chat.id != chat_id:
            return False
        self.new()
        return True

    def new(self) -> None:
        """Forget the chat so far, and the texts of its sources."""
        self._chat.new()
        self._texts.clear()
        self._cited = []

    def afresh(self) -> "Conversation":
        """Return a new conversation that shares no history with this one.

        Keep the filters, the pins, and the model, as ``new`` does. A
        window that starts a new chat while this one replies goes on with
        it, so the late reply ends in the chat that asked for it.
        """
        chat = self._chat
        other = replace(self, filters=chat.filters, model=chat.model)
        for chunk in chat.pins:
            other.chat.pin(chunk)
        return other

    def text_of(self, chunk: Chunk) -> str | None:
        """Return the text a reply of this chat read for *chunk*, or None."""
        return self._texts.get(chunk)

    def _run(
        self,
        question: str,
        run: Callable[[Chat], Turn],
        write: Callable[[str], None],
        step: Callable[[str], None],
        stop: Stop,
    ) -> Reply:
        session = self.session
        shown: list[str] = []

        def written(text: str) -> None:
            # The thread of the reply can end after the stop. An error here
            # also ends the work between two calls of a model.
            stop.check()
            shown.append(text)
            write("".join(shown))

        def stepped(done: Any) -> None:
            stop.check()
            # What the model does shows until a block of it takes its place. The
            # table of ish comes first and at once, so the step goes below it.
            if not shown:
                step(str(done))
            elif stream.opening:
                write(f"{''.join(shown)}{_UNDER_WAY}{plain_line(str(done))}\n")

        self._step = stepped
        stream = self._stream = StreamedAnswer(
            question,
            _no_link,
            write=written,
            footnotes=False,
            files=session.files,
            sources=False,
        )
        try:
            turn = run(self._chat)
        finally:
            # After a stop, the next question can be the one that runs.
            if self._running is not None and self._running.stop is stop:
                self._running = None
                self._replying = False
        if self._stream.shown:
            rest = self._stream.rest(turn.answer, kind_of=session.kind_of)
            text, cited = f"{''.join(shown)}\n{rest}", self._stream.cited
        else:
            text, cited = format_chat(
                turn.answer,
                turn.question,
                _no_link,
                brief=turn.brief,
                kind_of=session.kind_of,
                files=session.files,
                sources=False,
            )
            text = plain(text)
        closest: tuple[Chunk, ...] = ()
        if not turn.answer.covered:
            text, cited, closest = without_sources(text), [], turn.answer.sources
        for chunk in (*cited, *closest):
            kept = session.text_of(chunk)
            if kept:
                self._texts[chunk] = kept
        self._cited = list(cited)
        usage = turn_usage(
            turn.answer, timing=session.settings.timing, unread=turn.unread
        )
        read = turn.answer.sources
        markdown = chat_log.markdown_of(session, turn)
        searched = tuple(plain_line(query) for query in turn.searched)
        note = turn.note if turn.note is None else plain(turn.note)
        return Reply(text, cited, searched, note, usage, read, markdown, closest)

    def _answer(self, asked: str, reading: Reading, short: bool) -> Answer:
        """Ask the session, with each block of a full answer to the stream."""
        given: dict[str, Any] = reading.narrowed(self.narrowing())
        if self._stream is not None and not short:
            given["on_block"] = self._stream.block
        if self._step is not None:
            given["on_step"] = self._step
        return self.session.ask(asked, brief=short, reading=reading, **given)

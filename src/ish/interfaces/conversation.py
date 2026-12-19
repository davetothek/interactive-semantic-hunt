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

The commands that steer a chat are the same in every chat front end:
``/retry``, ``/edit``, ``/model``, ``/type``, ``/label``, and ``/under``.
``steer()`` runs the last four, and each front end shows the line it
returns.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import InitVar, dataclass, field
from typing import Any

from ish.application.answer import Answer
from ish.application.chat import (
    FILTER_WORDS,
    Ask,
    Chat,
    NothingToRead,
    Reading,
    Turn,
)
from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.format import (
    answer_footer,
    answer_usage,
    format_chat,
    format_usage,
)
from ish.interfaces.python.session import Session
from ish.interfaces.stream import StreamedAnswer

# The commands that steer the next question, which ``steer()`` runs.
STEERING = ("/model", "/type", "/label", "/under")

# The commands that answer in place of the last turn.
REPLACING = ("/retry", "/edit")

# What a front end says when an edit ends with no question.
EDIT_CANCELLED = "The edit is cancelled. The last question stays."

# What a front end says when /edit puts the last question in the field.
EDITING = "Change the question, then press Enter. Esc cancels."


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
) -> Chat:
    """Start a chat on *session* that answers through *ask*.

    Every chat front end starts its chat here: the GUI, the chat window
    of the terminal, the line chat, and the ``chat`` tool. Each turn
    asks ``reach()`` of the session first. A tree that reaches no index
    raises ``NothingToRead`` with the shared text, and a partial answer
    carries that text as the note of its turn. Build the models of the
    session after the first reach and before the first search, so a
    tree with no index says so before a missing model does. *prepared*
    says the caller built them already. Add the id of the chat to
    *saved* each time the store keeps it. Search under *filters*, and
    answer with *model*, one of ``models()`` of the session.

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
        return found.missing

    return Chat(
        ask,
        brief=brief,
        write_query=session.query_for,
        budget_tokens=settings.chat_history_tokens,
        query_tokens=settings.chat_query_tokens,
        on_turn=chat_log.recorder(session, saved=saved),
        prior=prior,
        conversation=kept.id if kept is not None else conversation,
        reach=reach,
        filters=filters or Filters(),
        # Ask for the models only when a person names one. A session
        # builds them to name them.
        models=lambda: session.models(),
        model=model,
        prior_question=asked,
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


def filters_line(filters: Filters) -> str:
    """Return one line that names the filters of the next searches."""
    return f"Filters: {filters.words() or 'none'}"


def command_of(line: str) -> tuple[str, str]:
    """Return the first word of a command *line*, and the rest of the line."""
    word, _space, rest = line.strip().partition(" ")
    return word, rest.strip()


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


def turn_usage(answer: Answer, *, timing: bool = False) -> str:
    """Return what *answer* took, to show beside its turn.

    Give the one line of ``answer_footer()``: the time, the model, the
    chunks read, and the cost. With *timing*, as the ``timing`` setting
    asks, give the table of each stage instead. Every chat front end
    shows it, so a person who chose another model with ``/model`` sees
    what each turn cost.
    """
    return format_usage(answer_usage(answer)) if timing else answer_footer(answer)


# How a reply stands to the last turn of a chat, for a window that shows
# each turn: a new turn, a turn in place of it, the same turn again, as
# /more writes it, or a new turn for the question whose answer failed.
NEW, REPLACE, SAME, AGAIN = "new", "replace", "same", "again"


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
    read and did not cite.
    """

    text: str
    cited: list[Chunk]
    searched: tuple[str, ...] = ()
    note: str | None = None
    usage: str = ""
    read: tuple[Chunk, ...] = ()

    @property
    def shown(self) -> str:
        """Return the Markdown a window shows: the reply, then its note."""
        return self.text if self.note is None else f"{self.text}\n\n> {self.note}"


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
    _chat: Chat = field(init=False)
    _stream: StreamedAnswer | None = field(default=None, init=False)
    _step: Callable[[Any], None] | None = field(default=None, init=False)
    # The text of each source a reply cited. A server keeps the texts of
    # its last answer alone, and a window shows a source of any reply.
    _texts: dict[Chunk, str] = field(default_factory=dict, init=False)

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

    def retry(
        self,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
    ) -> Reply:
        """Ask the last question again, with a new search, in place of its turn.

        Raise ``LookupError`` before the first answer, as ``Chat.retry`` does.
        """
        question = retried_question(self._chat)
        return self._run(question, lambda chat: chat.retry(), write, step)

    def edit(
        self,
        question: str,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
    ) -> Reply:
        """Answer *question* in place of the last turn, as ``Chat.edit`` does."""
        return self._run(question, lambda chat: chat.edit(question), write, step)

    def reply(
        self,
        question: str,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
    ) -> Reply:
        """Answer *question* in the light of the chat so far.

        Give *write* the text shown so far each time a block comes, and
        *step* what the model does until the first block. Raise
        ``NothingToRead`` with the shared text for a tree with no index.
        """
        return self._run(question, lambda chat: chat.ask(question), write, step)

    def more(
        self,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
    ) -> Reply:
        """Write the full answer of the last question, from what it read.

        Raise ``LookupError`` before the first answer, with the text of
        ``Chat.more``.
        """
        last = self._chat.last
        question = last.question if last is not None else ""
        return self._run(question, lambda chat: chat.more(), write, step)

    def _begin(
        self,
        kept: StoredChat | None = None,
        *,
        filters: Filters,
        model: str = "",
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
        )

    def resume(self, kept: StoredChat) -> None:
        """Go on with the chat *kept*: the next question reads its history.

        Keep the filters and the model of the chat so far, which the
        store does not keep.
        """
        self._texts.clear()
        self._chat = self._begin(
            kept,
            filters=self._chat.filters,
            model=self._chat.model,
        )

    def new(self) -> None:
        """Forget the chat so far, and the texts of its sources."""
        self._chat.new()
        self._texts.clear()

    def text_of(self, chunk: Chunk) -> str | None:
        """Return the text a reply of this chat read for *chunk*, or None."""
        return self._texts.get(chunk)

    def _run(
        self,
        question: str,
        run: Callable[[Chat], Turn],
        write: Callable[[str], None],
        step: Callable[[str], None],
    ) -> Reply:
        session = self.session
        shown: list[str] = []

        def written(text: str) -> None:
            shown.append(text)
            write("".join(shown))

        def stepped(done: Any) -> None:
            # What the model does shows until a block takes its place.
            if not shown:
                step(str(done))

        self._step = stepped
        self._stream = StreamedAnswer(
            question,
            _no_link,
            write=written,
            footnotes=False,
            files=session.files,
            sources=False,
        )
        turn = run(self._chat)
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
        for chunk in cited:
            kept = session.text_of(chunk)
            if kept:
                self._texts[chunk] = kept
        usage = turn_usage(turn.answer, timing=session.settings.timing)
        read = turn.answer.sources
        return Reply(text, cited, turn.searched, turn.note, usage, read)

    def _answer(self, asked: str, reading: Reading, short: bool) -> Answer:
        """Ask the session, with each block of a full answer to the stream."""
        given: dict[str, Any] = reading.narrowed(self.narrowing())
        if self._stream is not None and not short:
            given["on_block"] = self._stream.block
        if self._step is not None:
            given["on_step"] = self._step
        return self.session.ask(asked, brief=short, reading=reading, **given)

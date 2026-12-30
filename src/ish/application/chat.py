"""Chat use case: a conversation about the files of an index.

Each turn of a chat is one answer of the answer use case, from the chunks
a search finds, with a citation for each claim. The chat keeps what was
asked and answered while it lasts, and gives it to the model as context
for reading the next question. The history is never a source: the model
reads it under a heading that says so, and a claim still needs a chunk.

A follow-up such as "and its reset value?" names little to search for.
A model writes one search query for it from the history, which names
the subject the question leans on. Without that model, or when it fails,
the follow-up is searched alone and together with the question before
it. Either way, the chunks the last answer cited are offered again
beside the results. No model summarizes the history: past its budget,
it keeps the recent turns whole and only the questions of the older
ones.

A person steers the next questions of a chat. ``retry`` and ``edit``
answer in place of the last turn, ``narrow`` sets a filter of the
searches, ``use_model`` names another model of the same backend, and
``pin`` makes each next answer read a source of an earlier one. Each
front end calls these, so each command works the same in all of them.
The filters, the pins, and the model last while the chat runs: a kept
chat holds none of them.

``why`` gives the reason the last answer read each source, and
``title_of`` asks the rerank model for a short title of a chat.
"""

import logging
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Any

from ish.application.answer import (
    READ_BEFORE,
    Answer,
    AnswerBlock,
    Reason,
    SourceNumbers,
)
from ish.application.filters import Filters, parse_query, parse_under
from ish.application.overview import asks_for_overview, counted
from ish.application.ports.chunk_source import MAX_QUERY_CHARS
from ish.application.ports.language_model import LanguageModel, LanguageModelError
from ish.application.ranking import fuse_rankings
from ish.domain.chunk import Chunk
from ish.domain.labels import label_of
from ish.domain.match import Match
from ish.domain.stop import Stop, Stopped

# The history a prompt holds, against the 9,000 to 16,000 tokens of
# sources that an answer reads, so the sources stay most of the prompt.
HISTORY_TOKENS = 4_000

# How many characters make a token, to count the history without a model.
CHARS_PER_TOKEN = 4

# The history the model that writes a search query reads. The last turn
# or two name the subject of a follow-up, and a short prompt is cheap.
QUERY_HISTORY_TOKENS = 1_000

log = logging.getLogger(__name__)

# What the model reads above the history, so it reads the turns as context.
HISTORY_HEADING = (
    "This is a chat. The turns below are what was asked and answered "
    "before. Read the question in their light. They are no source: answer "
    "only from the sources, and cite them."
)

# What a turn says of an answer that the sources did not cover.
NOT_COVERED = "The sources do not cover it."

# What a turn says of an answer with no part that cites a source.
NO_CLAIM = "The answer cited no source."

# What /more says before the first answer of a chat.
NO_ANSWER = "There is no answer yet. Ask a question first."

# What a command about the last answer says in a chat that goes on with a
# kept chat, before its own first answer. The kept turns hold no chunk to
# write a full answer from, pin, or explain, and no question this chat can
# answer again.
NEEDS_A_TURN = (
    "{} needs an answer of this chat. A kept turn keeps where its sources "
    "are, not the sources. Ask a question to go on."
)

# What /more says in a chat that goes on with a kept chat, before its own
# first answer.
GO_ON = NEEDS_A_TURN.format("/more")

# The most sources a chat pins. Each pin reads first, inside the budget of
# an answer, so a few pins leave room for what the search finds.
MAX_PINS = 3

# The filters that a command of a chat sets, by the word of the query.
FILTER_WORDS = ("type", "label", "under")

# Every filter word a query writes before a colon.
QUERY_WORDS = ("lang", *FILTER_WORDS)


def no_such_model(name: str, choices: Sequence[str]) -> str:
    """Return the one line that refuses the model *name*, and names *choices*."""
    offered = ", ".join(choices) or "none"
    return f"{name} is no model of this chat. Choose one of: {offered}."


# Punctuation that ends a clause, which no space comes before.
_CLOSERS = ".,;:!?)"


@dataclass(frozen=True, slots=True)
class Reading:
    """How one answer of a chat finds its sources.

    Run each of *queries*, and offer the chunks of *carry* beside the
    results. Read the chunks of *pinned* whatever the search finds. With
    *only*, read those chunks and nothing else: no search and no rerank.
    *conversation* names the chat, so a model that keeps
    a session resumes it, and *numbers* gives each chunk one id over
    every answer of it.
    """

    queries: tuple[str, ...] = ()
    carry: tuple[Chunk, ...] = ()
    only: tuple[Chunk, ...] = ()
    # The chat an answer belongs to, which is no part of how it finds
    # its sources, so two readings that search alike are equal.
    conversation: str = field(default="", compare=False)
    numbers: SourceNumbers | None = field(default=None, compare=False)
    # The text of a partial answer that the reach before the search gave.
    note: str | None = field(default=None, compare=False)
    # The filters of the chat, which every search of the answer runs under.
    filters: Filters = Filters()
    # The model that writes the answer. Empty names the one of the settings.
    model: str = field(default="", compare=False)
    pinned: tuple[Chunk, ...] = ()
    # The id of the chat, which stays the same while the chat runs, so a
    # session of a server keeps the texts of each chat apart.
    chat: str = field(default="", compare=False)
    # The handle by which a person ends the answer, or None.
    stop: Stop | None = field(default=None, compare=False)
    # The words that a person typed, with no history above them. A query can
    # be the words of a model. Empty for an answer to no new question.
    question: str = field(default="", compare=False)
    # Whether the chat has an earlier turn, which such words can lean on.
    later: bool = field(default=False, compare=False)
    # The table that opened the last answer, and the front pages that it read,
    # for a full answer in its place.
    table: AnswerBlock | None = field(default=None, compare=False)
    pages: tuple[tuple[Chunk, str], ...] = field(default=(), compare=False)

    def narrowed(self, given: Mapping[str, Any]) -> dict[str, Any]:
        """Return the filters *given* with each filter of the chat in its place.

        A front end gives filters of its own, such as the languages of
        the command line. A filter that the chat sets wins over them.
        """
        found = dict(given)
        for name in FILTER_WORDS:
            value = getattr(self.filters, name)
            if value:
                found[name] = value
        return found


@dataclass(frozen=True, slots=True)
class Models:
    """The model that answers the next questions of a chat, and the choices.

    The first choice is the model of the settings.
    """

    in_use: str
    choices: tuple[str, ...]

    def __str__(self) -> str:
        if not self.choices:
            return "No model to choose from."
        return f"Model: {self.in_use}. Choices: {', '.join(self.choices)}."


@dataclass(frozen=True, slots=True)
class Turn:
    """One question of a chat, its answer, and the text the model read.

    *searched* holds the queries the first search ran, and is empty when
    the answer ran no search. *note* is the text of a partial answer:
    the tree has no index, and the answer comes from the sources beside
    it. *unread* holds each pinned chunk that the answer did not read,
    because its text did not fit the budget or could not be read.
    """

    question: str
    answer: Answer
    asked: str
    brief: bool
    searched: tuple[str, ...] = ()
    note: str | None = None
    unread: tuple[Chunk, ...] = ()


# Answer the text the model reads, find the sources as the reading says,
# and write the short answer when the flag is set.
Ask = Callable[[str, Reading, bool], Answer]

# Write one search query for a question, read in the light of the history.
# A turn that a person can stop gives its handle too, as ``stop``.
WriteQuery = Callable[..., str]

# Hear of each turn as it ends: the id of the chat, and every turn so far.
OnTurn = Callable[[str, tuple[Turn, ...]], None]

# Return the text of a partial answer, or None for a full one. Raise
# NothingToRead when the tree of the chat reaches no index.
PartialNote = Callable[[], str | None]

# Return the models an answer of a chat may use, the one of the settings
# first.
ModelNames = Callable[[], Sequence[str]]


class NothingToRead(LookupError):
    """Say that the tree of a chat reaches no index, so no model is asked."""


def _full() -> str | None:
    """Reach an index whole: a chat with no question to ask about it."""
    return None


def _no_models() -> tuple[str, ...]:
    """Offer no model: a chat with no session to give its models."""
    return ()


def _asked(question: str) -> str:
    """Return *question* with no space around it. Raise ``ValueError`` when empty."""
    question = question.strip()
    if not question:
        raise ValueError("The question is empty.")
    return question


@dataclass(frozen=True, slots=True)
class Steering:
    """What a person set for the next answers of a chat.

    An answer reads one of these from its start to its end. A command that sets
    another during the answer steers the next one alone.
    """

    filters: Filters = field(default_factory=Filters)
    model: str = ""
    pins: tuple[Chunk, ...] = ()


def _stopping(stop: Stop | None) -> AbstractContextManager[None]:
    """Run a part of a turn, and raise ``Stopped`` for each error after a stop.

    A search or a read has no request to end. It ends by itself, and what it
    says then, an error too, reaches nobody.
    """
    return nullcontext() if stop is None else stop.ends(lambda: None)


class Chat:
    """Hold one conversation, and answer each question of it."""

    def __init__(
        self,
        ask: Ask,
        *,
        brief: bool = True,
        budget_tokens: int = HISTORY_TOKENS,
        write_query: WriteQuery | None = None,
        query_tokens: int = QUERY_HISTORY_TOKENS,
        on_turn: OnTurn | None = None,
        prior: str = "",
        conversation: str = "",
        reach: PartialNote = _full,
        filters: Filters | None = None,
        models: ModelNames = _no_models,
        model: str = "",
        prior_question: str = "",
        pins: Sequence[Chunk] = (),
    ) -> None:
        """Answer through *ask*, briefly unless *brief* is False.

        Give each answer at most *budget_tokens* of the history. Search
        for a follow-up with the query *write_query* writes, when it is
        given, from at most *query_tokens* of the history. Give
        *on_turn* each turn as it ends. *prior* is the history of a chat
        that this one goes on with, under the id *conversation*, and
        *prior_question* its last question, which ``retry`` and ``edit``
        take before this chat has an answer of its own. Ask
        *reach* before each answer, so a tree with no index sends no
        question to a model, and a partial answer carries its note.
        Search under *filters*, and read each chunk of *pins*. Answer
        with *model*, one of the names that *models* gives, or with the
        model of the settings.
        """
        self._ask = ask
        self._reach = reach
        self._write_query = write_query
        self.brief = brief
        self._budget = budget_tokens * CHARS_PER_TOKEN
        self._query_budget = query_tokens * CHARS_PER_TOKEN
        self._turns: list[Turn] = []
        self._conversation = conversation or uuid.uuid4().hex
        self._numbers = SourceNumbers()
        self._on_turn = on_turn
        self._prior = prior
        self._prior_question = prior_question.strip() if prior else ""
        self._steering = Steering(
            filters if filters is not None else Filters(),
            model,
            tuple(dict.fromkeys(pins)),
        )
        self._models = models
        # The conversation that a model that keeps a session resumes. An
        # answer in place of the last turn starts a new one, so the model
        # never reads the answer it replaces. A stop starts a new one too.
        self._session = self._conversation
        # The question whose answer failed, which /retry and /edit ask
        # again as a new turn, or None.
        self._failed: str | None = None
        # The question whose answer in place of the last turn failed, which
        # /retry and /edit ask in place of that turn again, or None.
        self._replacing: str | None = None

    @property
    def id(self) -> str:
        """Return the id of the chat, which a store keeps it under."""
        return self._conversation

    @property
    def last(self) -> Turn | None:
        """Return the last turn, or None before the first answer."""
        return self._turns[-1] if self._turns else None

    @property
    def turns(self) -> tuple[Turn, ...]:
        """Return every turn of the chat, oldest first."""
        return tuple(self._turns)

    @property
    def steering(self) -> Steering:
        """Return what the next answers of the chat start with."""
        return self._steering

    @property
    def filters(self) -> Filters:
        """Return the filters that the next searches of the chat run under."""
        return self._steering.filters

    @property
    def model(self) -> str:
        """Return the model chosen for the next answers, or empty for the default."""
        return self._steering.model

    @property
    def pins(self) -> tuple[Chunk, ...]:
        """Return the chunks that each next answer reads, the first pinned first."""
        return self._steering.pins

    def pin(self, chunk: Chunk) -> tuple[Chunk, ...]:
        """Make each next answer read *chunk*, whatever the search finds.

        A pin is a chunk, not its text: each answer reads the text again.
        Return the pins. Raise ``ValueError`` past ``MAX_PINS``.
        """
        if chunk in self.pins:
            return self.pins
        if len(self.pins) >= MAX_PINS:
            raise ValueError(
                f"A chat pins at most {MAX_PINS} sources. /unpin clears them."
            )
        self._steering = replace(self._steering, pins=(*self.pins, chunk))
        return self.pins

    def unpin(self) -> None:
        """Let the search alone choose what the next answers read."""
        self._steering = replace(self._steering, pins=())

    def why(self) -> tuple[Reason, ...]:
        """Return why the last answer read each of its sources, best first.

        Raise ``LookupError`` before the first answer, as ``more`` does.
        """
        return self.latest("/why").answer.reasons

    def ask(
        self,
        question: str,
        stop: Stop | None = None,
        steering: Steering | None = None,
    ) -> Turn:
        """Answer *question* in the light of the chat so far.

        Search for a follow-up as ``_queries`` says, and offer the chunks
        the last answer cited beside the results. Raise ``ValueError``
        for an empty question, and ``NothingToRead`` for a tree with no
        index, before anything is searched or asked.

        A person ends the answer through *stop*, from another thread. Raise
        ``Stopped`` then, and keep no turn. The one who stops says so to
        ``remember()``.

        Answer under *steering*, or else under that of the chat now. A window
        gives the one of the moment that a person asked, because its thread can
        start later. ``retry``, ``edit``, and ``more`` take both too.
        """
        return self._answer(_asked(question), stop, steering)

    def remember(self, question: str) -> None:
        """Let ``retry`` and ``edit`` ask *question*, which a person stopped.

        A window calls this as it stops a new question, on its own thread. The
        thread that answers can end later, and says nothing here then.
        """
        self._failed = question
        self._replacing = None

    @property
    def failed(self) -> str | None:
        """Return the question whose answer failed or was stopped, or None.

        ``retry`` and ``edit`` ask it as a new turn, and replace no turn.
        """
        return self._failed

    @property
    def asks_again(self) -> bool:
        """Return True when ``retry`` and ``edit`` answer as a new turn.

        They do after an answer that failed. They do too in a chat that
        goes on with a kept chat, before an answer of its own: the kept
        turns are history that this chat cannot replace.
        """
        return self._failed is not None or self._kept_question() is not None

    def _kept_question(self) -> str | None:
        """Return the last question of the kept chat, before an answer of this one."""
        if self.last is None and self._prior_question:
            return self._prior_question
        return None

    def retry(self, stop: Stop | None = None, steering: Steering | None = None) -> Turn:
        """Ask the last question again, with a new search.

        Ask the question whose answer failed as a new turn, and the last
        question of a kept chat before this chat answers. Else answer the
        last question in place of its turn, or the edited one whose answer
        failed. Raise ``LookupError`` before the first answer, as ``more``
        does.
        """
        again = self._failed or self._kept_question()
        if again is not None:
            return self._answer(again, stop, steering)
        last = self.latest("/retry")
        return self._again(self._replacing or last.question, stop, steering)

    def edit(
        self,
        question: str,
        stop: Stop | None = None,
        steering: Steering | None = None,
    ) -> Turn:
        """Answer *question*, changed from the last question.

        In place of a question whose answer failed, or of the last
        question of a kept chat before this chat answers, ask it as a new
        turn. Else answer it in place of the last turn, and drop its
        answer. Raise ``ValueError`` for an empty question, and
        ``LookupError`` before the first answer, as ``more`` does.
        """
        question = _asked(question)
        if self.asks_again:
            return self._answer(question, stop, steering)
        self.latest("/edit")
        return self._again(question, stop, steering)

    def last_question(self) -> str:
        """Return the question for a person to change before ``edit``.

        Return the question whose answer failed, an edited one too, the last
        question of a kept chat before this chat answers, or else the last
        question.
        Raise ``LookupError`` before the first answer, as ``more`` does.
        """
        again = self._failed or self._kept_question() or self._replacing
        if again is not None:
            return again
        return self.latest("/edit").question

    def latest(self, command: str) -> Turn:
        """Return the last turn, or raise ``LookupError`` that names *command*.

        A command about the last answer, such as ``/pin``, asks it first.
        """
        last = self.last
        if last is None:
            raise LookupError(
                NEEDS_A_TURN.format(command) if self._prior else NO_ANSWER
            )
        return last

    def _again(
        self, question: str, stop: Stop | None, steering: Steering | None
    ) -> Turn:
        """Answer *question* in place of the last turn.

        The history of the answer leaves out the turn it replaces. When
        the answer fails, the last turn stays, and so does the session
        of the model. Remember *question* then, so ``retry`` and ``edit``
        ask it, and not the question of that turn. A stop remembers no other
        question. The turn is kept, and heard, only after the answer.
        """
        session = uuid.uuid4().hex
        try:
            turn = self._turn(question, self._turns[:-1], session, stop, steering)
        except Stopped:
            if question != self._replacing:
                self._replacing = None
            raise
        except BaseException:
            self._replacing = question
            raise
        self._replacing = None
        self._session = session
        self._turns[-1] = turn
        self._heard()
        return turn

    def _answer(
        self, question: str, stop: Stop | None, steering: Steering | None
    ) -> Turn:
        """Answer *question* after the turns of the chat, and keep the turn.

        When the answer fails, remember *question*, so ``retry`` and
        ``edit`` ask it again. An answer forgets it.
        """
        try:
            turn = self._turn(question, self._turns, self._session, stop, steering)
        except Stopped:
            raise
        except BaseException:
            self._failed = question
            self._replacing = None
            raise
        self._failed = self._replacing = None
        self._turns.append(turn)
        self._heard()
        return turn

    def _turn(
        self,
        question: str,
        turns: Sequence[Turn],
        session: str,
        stop: Stop | None,
        steering: Steering | None,
    ) -> Turn:
        """Answer *question* after *turns*, in *session* of a model.

        Change nothing that a window shows, so it can read the chat while the
        answer runs. The turn that comes back is finished: no stop ends it.
        """
        with self._until_kept(stop):
            return self._answered(question, turns, session, stop, steering)

    @contextmanager
    def _until_kept(self, stop: Stop | None) -> Iterator[None]:
        """Run a turn up to the point where the chat keeps it, or a stop ends it.

        A stop can come after a call of the model ended: in the check of the
        claims, or in a search between two calls. The session of the model then
        holds the stopped question and its answer. So the next question starts a
        session of its own, wherever the stop came.
        """
        try:
            with _stopping(stop):
                yield
            if stop is not None:
                stop.finish()
        except Stopped:
            self._session = uuid.uuid4().hex
            raise

    def _answered(
        self,
        question: str,
        turns: Sequence[Turn],
        session: str,
        stop: Stop | None,
        steering: Steering | None,
    ) -> Turn:
        """Search, ask, and return the turn of *question*."""
        steering = steering or self._steering
        note = self._reach()
        previous = turns[-1] if turns else None
        queries = (question,)
        carry: tuple[Chunk, ...] = ()
        if previous is not None:
            queries = self._queries(question, turns, stop)
            carry = cited(previous.answer)
        asked = self._with_history(question, turns)
        reading = Reading(
            queries,
            carry,
            note=note,
            filters=steering.filters,
            model=steering.model,
            pinned=steering.pins,
            stop=stop,
            question=question,
            later=bool(turns or self._prior),
            **self._same(session),
        )
        answer = self._ask(asked, reading, self.brief)
        unread = tuple(c for c in steering.pins if c not in answer.sources)
        for chunk in unread:
            log.warning("The answer did not read the pinned %s.", chunk.path)
        return Turn(
            question,
            answer,
            asked,
            self.brief,
            queries,
            answer.note or note,
            unread,
        )

    def narrow(self, word: str, value: str = "") -> Filters:
        """Narrow the searches of the next questions by the filter *word*.

        *word* is ``type``, ``label``, or ``under``. *value* holds the
        words that a query writes after ``word:``, apart by spaces. Two
        types are either type, and two labels are both labels. A ``-``
        before a label leaves it out. An empty *value* clears the filter.
        Return the filters of the chat. Raise ``ValueError`` for another
        word, for a value that names a filter, such as ``lang:cpp``, for
        paths apart by spaces, and for a value that ``parse_under()``
        refuses.
        """
        if word not in FILTER_WORDS:
            raise ValueError(
                f"{word} is no filter of a chat. Use /type, /label, or /under, "
                f"or write {word}: in the question."
            )
        words = value.split()
        for part in (piece for word_ in words for piece in word_.split(",")):
            plain = label_of(part) if word == "label" else part
            named, colon, rest = plain.partition(":")
            if colon and named in QUERY_WORDS:
                raise ValueError(
                    f"{part} names a filter. Give the {word} alone, "
                    f"as in /{word} {part.removesuffix(plain)}{rest or 'NAME'}."
                )
        if word == "under" and len(words) > 1:
            raise ValueError(
                "Give one path, or several joined by commas: /under PATH,PATH"
            )
        _text, found = parse_query(" ".join(f"{word}:{part}" for part in words))
        parse_under(found.under)
        filters = replace(self.filters, **{word: getattr(found, word)})
        self._steering = replace(self._steering, filters=filters)
        return filters

    def models(self) -> Models:
        """Return the model that answers the next questions, and the choices."""
        choices = tuple(self._models())
        in_use = self.model or (choices[0] if choices else "")
        return Models(in_use, choices)

    def use_model(self, name: str) -> Models:
        """Answer the next questions with the model *name*, one of the choices.

        Raise ``ValueError`` for a name that is not a choice, so no other
        model of the backend, and no other backend, gets a text.
        """
        choices = tuple(self._models())
        if name not in choices:
            raise ValueError(no_such_model(name, choices))
        model = "" if name == choices[0] else name
        self._steering = replace(self._steering, model=model)
        return Models(name, choices)

    def more(self, stop: Stop | None = None, steering: Steering | None = None) -> Turn:
        """Write the full answer of the last question, from what it read.

        Run no search and no rerank: the chunks are those the last answer
        read. Keep the table of the whole tree that opened it. The full
        answer takes the place of the last turn, so the history holds the
        longer text. Raise ``LookupError`` before the
        first answer, with a text that says how to go on when the chat
        goes on with a kept chat.
        """
        last = self.last
        if last is None:
            raise LookupError(GO_ON if self._prior else NO_ANSWER)
        # No search runs, so the note of the chunks is the note of the turn
        # that read them, unless the reach gives one now.
        note = self._reach() or last.note
        reading = Reading(
            only=last.answer.sources,
            note=note,
            model=(steering or self._steering).model,
            stop=stop,
            table=last.answer.own,
            pages=last.answer.pages,
            **self._same(self._session),
        )
        with self._until_kept(stop):
            answer = self._ask(last.asked, reading, False)
        # A chunk the last answer read keeps the reason of the answer that
        # chose it. A chunk the model looked up now keeps its own reason.
        before = {reason.chunk: reason for reason in last.answer.reasons}
        own = {reason.chunk: reason for reason in answer.reasons}
        answer = replace(
            answer,
            reasons=tuple(
                before.get(chunk) or own.get(chunk) or Reason(chunk, None, READ_BEFORE)
                for chunk in answer.sources
            ),
        )
        turn = Turn(last.question, answer, last.asked, False, note=answer.note or note)
        self._replacing = None
        self._turns[-1] = turn
        self._heard()
        return turn

    def _heard(self) -> None:
        if self._on_turn is not None:
            self._on_turn(self._conversation, tuple(self._turns))

    def _queries(
        self, question: str, turns: Sequence[Turn], stop: Stop | None
    ) -> tuple[str, ...]:
        """Return the searches of *question*, a follow-up of *turns*.

        Search for the query the model writes from the history. Without a
        model, or when it fails, search for the question alone and with
        the question before it, so a chat goes on without the model.

        Cut the question before it to the room that *question* leaves in
        the longest query a server takes. The server then refuses only a
        question that is too long by itself.

        A question about the whole tree names its subject, so search for it
        as it is and ask no model.
        """
        if asks_for_overview(question, later=True):
            return (question,)
        room = max(MAX_QUERY_CHARS - len(question) - 1, 0)
        joined = (question, f"{turns[-1].question[:room]} {question}".strip())
        if self._write_query is None:
            return joined
        try:
            history = history_text(turns, self._query_budget)
            more = {} if stop is None else {"stop": stop}
            with _stopping(stop):
                return (self._write_query(question, history, **more),)
        except LanguageModelError as exc:
            log.warning("%s Searching for the question and the one before it.", exc)
            return joined

    def new(self) -> None:
        """Forget the history, as if the chat started now.

        Start a new conversation, so a model that keeps a session starts
        a new one, and number the sources from 1 again. Keep the filters,
        the pins, and the model, which steer the questions and are no
        history.
        """
        self._turns.clear()
        self._conversation = uuid.uuid4().hex
        self._session = self._conversation
        self._numbers = SourceNumbers()
        self._prior = ""
        self._prior_question = ""
        self._failed = self._replacing = None

    def _same(self, session: str) -> dict:
        """Return the conversation and the numbering every answer of the chat shares.

        *session* is the conversation that the model resumes. Name the chat
        too, whose id outlasts the session of a retry.
        """
        return {
            "conversation": session,
            "numbers": self._numbers,
            "chat": self._conversation,
        }

    def _with_history(self, question: str, turns: Sequence[Turn]) -> str:
        """Return *question* with the history of *turns* the budget holds above it.

        The history of a chat this one goes on with comes first, cut from
        its start to what the budget leaves.
        """
        history = history_text(turns, self._budget)
        if self._prior:
            room = max(self._budget - len(history), 0)
            earlier = self._prior[-room:] if room else ""
            history = "\n\n".join(p for p in (earlier, history) if p)
        if not history:
            return question
        return f"{HISTORY_HEADING}\n\n{history}\n\nQuestion: {question}"


def title_of(model: LanguageModel | None, turn: Turn) -> str:
    """Return a short title of a chat whose first turn is *turn*, or empty.

    *model* is the rerank model, which writes the title in one cheap
    call, as ``title.md`` asks. Return empty with no rerank model, or
    when the model fails, so the first question stays the name of the
    chat.
    """
    if model is None:
        return ""
    try:
        written = model.title(f"Q: {turn.question}\nA: {said(turn.answer)}")
    except LanguageModelError as exc:
        log.info("No title of the chat: %s", exc)
        return ""
    log.info(
        "%s wrote the title %r for %d tokens",
        model.model_name,
        written.text,
        written.input_tokens,
    )
    return written.text


def cited(answer: Answer) -> tuple[Chunk, ...]:
    """Return each chunk *answer* cites, once, in the order it cites them."""
    found: dict[Chunk, None] = {}
    for part in answer.parts:
        for chunk in part.cites:
            found.setdefault(chunk, None)
    return tuple(found)


def said(answer: Answer) -> str:
    """Return what *answer* says with a source behind it, as plain text.

    Keep only the parts that cite a chunk. The model reads the history
    again in the next turn, and a part with no citation must not come
    back to it as something the chat already said. The table of a whole
    tree cites none, because ish counted it, so name its parts first.
    """
    if not answer.covered:
        return NOT_COVERED
    text = counted(answer.own) if answer.own is not None else ""
    for part in answer.parts:
        piece = part.text.strip()
        if not part.cites or not piece:
            continue
        if text and piece[0] not in _CLOSERS:
            text += " "
        text += piece
    return text or NO_CLAIM


def history_text(turns: Sequence[Turn], budget_chars: int) -> str:
    """Return the history of *turns* that fits *budget_chars*.

    Keep the newest turns whole while they fit, and the newest of all
    even when it alone does not. Of the turns before them, keep the
    questions alone, the newest while they fit. Return the text oldest
    first.
    """
    whole: list[str] = []
    used = 0
    # The turns before this index give their question alone.
    cut = 0
    for index in range(len(turns) - 1, -1, -1):
        text = f"Q: {turns[index].question}\nA: {said(turns[index].answer)}"
        if whole and used + len(text) > budget_chars:
            cut = index + 1
            break
        whole.append(text)
        used += len(text)
    asked: list[str] = []
    for turn in reversed(turns[:cut]):
        cost = len(turn.question) + len(" | ")
        if used + cost > budget_chars:
            break
        asked.append(turn.question)
        used += cost
    blocks = []
    if asked:
        blocks.append("Earlier questions: " + " | ".join(reversed(asked)))
    blocks.extend(reversed(whole))
    return "\n\n".join(blocks)


def merged(
    results: Sequence[Sequence[Match]], carry: Sequence[Chunk], limit: int
) -> list[Match]:
    """Return the results of several searches as one list, and *carry* after it.

    Keep each chunk once, with its best score, and the best *limit* of
    them by their places in the results, because the order of a search is
    not the order of its scores. Add each chunk of *carry* that is not
    there, with a score of 0, so a rerank still sees it.
    """
    best: dict[Chunk, float] = {}
    for found in results:
        for chunk, score in found:
            if chunk not in best or score > best[chunk]:
                best[chunk] = score
    # The list with no weight decides between chunks with equal places.
    by_score = sorted(best, key=lambda chunk: -best[chunk])
    places = [([match.chunk for match in found], 1.0) for found in results]
    fused = fuse_rankings([(by_score, 0.0), *places], limit)
    kept = [Match(chunk, best[chunk]) for chunk in fused]
    present = {match.chunk for match in kept}
    kept.extend(Match(chunk, 0.0) for chunk in carry if chunk not in present)
    return kept


def plan(
    reading: Reading,
    search: Callable[[str], Sequence[Match]],
    limit: int,
    reranker: LanguageModel | None,
    turns: int | None,
) -> tuple[Callable[[str], Sequence[Match]], LanguageModel | None, int | None]:
    """Return the search, the rerank model, and the turns of one answer of a chat.

    With the ``only`` of *reading*, return a search that gives those
    chunks, with no rerank model and no follow-up search. Else return a
    search whose first call runs the queries of the reading, merged, and
    adds its ``carry``. Its later calls are the follow-up searches the
    model asks for, and run as given.
    """
    if reading.only:
        chosen = [Match(chunk, 1.0) for chunk in reading.only]
        return lambda _text: chosen, None, 0
    first = [True]

    def found(text: str) -> Sequence[Match]:
        if not first[0]:
            return search(text)
        first[0] = False
        return merged(
            [search(query) for query in reading.queries], reading.carry, limit
        )

    return found, reranker, turns

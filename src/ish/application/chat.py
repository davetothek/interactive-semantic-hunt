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
"""

import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from ish.application.answer import Answer, SourceNumbers
from ish.application.ports.language_model import LanguageModel, LanguageModelError
from ish.domain.chunk import Chunk
from ish.domain.match import Match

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

# What /more says in a chat that goes on with a kept chat, before its own
# first answer. The kept turns hold no chunk to write a full answer from.
GO_ON = "/more needs an answer of this chat. Ask a question to go on."

# Punctuation that ends a clause, which no space comes before.
_CLOSERS = ".,;:!?)"


@dataclass(frozen=True, slots=True)
class Reading:
    """How one answer of a chat finds its sources.

    Run each of *queries*, and offer the chunks of *carry* beside the
    results. With *only*, read those chunks and nothing else: no search
    and no rerank. *conversation* names the chat, so a model that keeps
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


@dataclass(frozen=True, slots=True)
class Turn:
    """One question of a chat, its answer, and the text the model read.

    *searched* holds the queries the first search ran, and is empty when
    the answer ran no search. *note* is the text of a partial answer:
    the tree has no index, and the answer comes from the sources beside
    it.
    """

    question: str
    answer: Answer
    asked: str
    brief: bool
    searched: tuple[str, ...] = ()
    note: str | None = None


# Answer the text the model reads, find the sources as the reading says,
# and write the short answer when the flag is set.
Ask = Callable[[str, Reading, bool], Answer]

# Write one search query for a question, read in the light of the history.
WriteQuery = Callable[[str, str], str]

# Hear of each turn as it ends: the id of the chat, and every turn so far.
OnTurn = Callable[[str, tuple[Turn, ...]], None]

# Return the text of a partial answer, or None for a full one. Raise
# NothingToRead when the tree of the chat reaches no index.
PartialNote = Callable[[], str | None]


class NothingToRead(LookupError):
    """Say that the tree of a chat reaches no index, so no model is asked."""


def _full() -> str | None:
    """Reach an index whole: a chat with no question to ask about it."""
    return None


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
    ) -> None:
        """Answer through *ask*, briefly unless *brief* is False.

        Give each answer at most *budget_tokens* of the history. Search
        for a follow-up with the query *write_query* writes, when it is
        given, from at most *query_tokens* of the history. Give
        *on_turn* each turn as it ends. *prior* is the history of a chat
        that this one goes on with, under the id *conversation*. Ask
        *reach* before each answer, so a tree with no index sends no
        question to a model, and a partial answer carries its note.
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

    def ask(self, question: str) -> Turn:
        """Answer *question* in the light of the chat so far.

        Search for a follow-up as ``_queries`` says, and offer the chunks
        the last answer cited beside the results. Raise ``ValueError``
        for an empty question, and ``NothingToRead`` for a tree with no
        index, before anything is searched or asked.
        """
        question = question.strip()
        if not question:
            raise ValueError("The question is empty.")
        note = self._reach()
        previous = self.last
        queries = (question,)
        carry: tuple[Chunk, ...] = ()
        if previous is not None:
            queries = self._queries(question, previous)
            carry = cited(previous.answer)
        asked = self._with_history(question)
        reading = Reading(queries, carry, note=note, **self._same())
        answer = self._ask(asked, reading, self.brief)
        turn = Turn(question, answer, asked, self.brief, queries, answer.note or note)
        self._turns.append(turn)
        self._heard()
        return turn

    def more(self) -> Turn:
        """Write the full answer of the last question, from what it read.

        Run no search and no rerank: the chunks are those the last answer
        read. The full answer takes the place of the last turn, so the
        history holds the longer text. Raise ``LookupError`` before the
        first answer, with a text that says how to go on when the chat
        goes on with a kept chat.
        """
        last = self.last
        if last is None:
            raise LookupError(GO_ON if self._prior else NO_ANSWER)
        # No search runs, so the note of the chunks is the note of the turn
        # that read them, unless the reach gives one now.
        note = self._reach() or last.note
        reading = Reading(only=last.answer.sources, note=note, **self._same())
        answer = self._ask(last.asked, reading, False)
        turn = Turn(last.question, answer, last.asked, False, note=answer.note or note)
        self._turns[-1] = turn
        self._heard()
        return turn

    def _heard(self) -> None:
        if self._on_turn is not None:
            self._on_turn(self._conversation, tuple(self._turns))

    def _queries(self, question: str, previous: Turn) -> tuple[str, ...]:
        """Return the searches of a follow-up *question*.

        Search for the query the model writes from the history. Without a
        model, or when it fails, search for the question alone and with
        the question before it, so a chat goes on without the model.
        """
        joined = (question, f"{previous.question} {question}")
        if self._write_query is None:
            return joined
        try:
            history = history_text(self._turns, self._query_budget)
            return (self._write_query(question, history),)
        except LanguageModelError as exc:
            log.warning("%s Searching for the question and the one before it.", exc)
            return joined

    def new(self) -> None:
        """Forget the history, as if the chat started now.

        Start a new conversation, so a model that keeps a session starts
        a new one, and number the sources from 1 again.
        """
        self._turns.clear()
        self._conversation = uuid.uuid4().hex
        self._numbers = SourceNumbers()
        self._prior = ""

    def _same(self) -> dict:
        """Return the conversation and the numbering every answer of the chat shares."""
        return {"conversation": self._conversation, "numbers": self._numbers}

    def _with_history(self, question: str) -> str:
        """Return *question* with the history the budget holds above it.

        The history of a chat this one goes on with comes first, cut from
        its start to what the budget leaves.
        """
        history = history_text(self._turns, self._budget)
        if self._prior:
            room = max(self._budget - len(history), 0)
            earlier = self._prior[-room:] if room else ""
            history = "\n\n".join(p for p in (earlier, history) if p)
        if not history:
            return question
        return f"{HISTORY_HEADING}\n\n{history}\n\nQuestion: {question}"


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
    back to it as something the chat already said.
    """
    if not answer.covered:
        return NOT_COVERED
    text = ""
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
    them by score. The searches read one index with one model, so their
    scores compare. Add each chunk of *carry* that is not there, with a
    score of 0, so a rerank still sees it.
    """
    best: dict[Chunk, float] = {}
    for found in results:
        for chunk, score in found:
            if chunk not in best or score > best[chunk]:
                best[chunk] = score
    ranked = sorted(best.items(), key=lambda pair: pair[1], reverse=True)[:limit]
    kept = [Match(chunk, score) for chunk, score in ranked]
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

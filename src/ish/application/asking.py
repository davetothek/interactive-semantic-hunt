"""Ask use case: the search of an answer, its width, and the answer itself.

Every session answers through ``ask()``: the session of a tree on this
machine and the session of the tree of a server. Each gives the parts
that differ: where the chunks come from, how a text is read, and how a
citation is looked up. The rest is decided here, once.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ish.application.answer import (
    CITED_BEFORE,
    FOLLOW_UP,
    LOOKED_UP,
    OVERALL,
    PINNED,
    READ_BEFORE,
    Answer,
    AnswerBlock,
    AnswerCallback,
    AnswerQuestion,
    Reason,
)
from ish.application.candidates import candidates, with_hidden
from ish.application.glossary import Glossary
from ish.application.ports.language_model import LanguageModel
from ish.domain.chunk import Chunk
from ish.domain.match import Match

if TYPE_CHECKING:
    from ish.application.chat import Reading


@dataclass(frozen=True, slots=True)
class Fetched:
    """Hold the chunks one search found, and the note of that search.

    *note* and *complete* are those of ``Sources``. They belong to this search
    alone, so a session keeps no note between calls.
    """

    matches: Sequence[Match]
    note: str | None = None
    complete: bool = False


# Return the best chunks of a text, narrowed to the types given, at most
# the count given, with the note of the search.
Fetch = Callable[[str, Sequence[str], int], Fetched]


def ask(
    question: str,
    *,
    fetch: Fetch,
    type: Sequence[str],
    model: LanguageModel,
    reranker: LanguageModel | None,
    rerank_candidates: int,
    ask_chunks: int,
    hidden: Sequence[str],
    turns: int | None,
    default_turns: int,
    reading: "Reading | None",
    read: Callable[[Chunk], str | None],
    glossary: Glossary,
    kind_of: Callable[[Chunk], str],
    on_step: AnswerCallback | None = None,
    on_block: Callable[[AnswerBlock], None] | None = None,
    **options: Any,
) -> Answer:
    """Answer *question* from what *fetch* finds, written by *model*.

    *fetch* returns the best chunks of a text, narrowed to the types it
    gets. It gets *type* when the search names no type of its own. A
    rerank model sorts a wide search of *rerank_candidates* cheaply from
    the start of each chunk. Without one, the best *ask_chunks* as ranked
    are read in full. *turns* overrides *default_turns* for this
    question alone. A chat gives a *reading*, as ``plan()`` reads it.

    The answer carries the note of its searches. A source that sent none
    leaves the note of the *reading*, which the reach before a chat gave.
    It carries the reason it read each source too, as ``reasons_of()``
    gives them.

    *options* are the other keywords of ``AnswerQuestion``: the sizes,
    the checks of a claim, a ``prefetch``, and a ``lookup``.
    """
    wide = reranker is not None
    limit = rerank_candidates if wide else ask_chunks
    # The notes of the searches of this call alone.
    noted: list[Fetched] = []

    def narrowed(text: str, kinds: Sequence[str], count: int) -> Sequence[Match]:
        found = fetch(text, kinds or type, count)
        if found.note:
            noted.append(found)
        return found.matches

    # The slot of each chunk that a search of the type kept.
    slots: dict[Chunk, str] = {}

    def search(text: str) -> Sequence[Match]:
        # A wide search keeps the best of each type for the rerank. A
        # type the caller asked for is the whole search.
        if wide and not type:
            return candidates(narrowed, text, limit, hidden, slots)
        if not type:
            return with_hidden(narrowed, text, limit, hidden, slots)
        return narrowed(text, (), limit)

    found: Callable[[str], Sequence[Match]] = search
    chosen = reranker
    if reading is not None:
        from ish.application.chat import plan

        found, chosen, turns = plan(reading, search, limit, reranker, turns)
    offered = _Offered(found, slots, reading)
    pinned = reading.pinned if reading is not None and not reading.only else ()
    use_case = AnswerQuestion(
        # One conversation for the turns of this answer, or for the
        # questions of a chat. A new question elsewhere starts fresh.
        conversation=(reading.conversation if reading else "") or uuid.uuid4().hex,
        numbers=reading.numbers if reading else None,
        search=offered.search,
        model=model,
        reranker=chosen,
        turns=default_turns if turns is None else turns,
        read=read,
        glossary=glossary,
        kind_of=kind_of,
        on_block=on_block,
        pinned=pinned,
        stop=reading.stop if reading else None,
        **({"on_step": on_step} if on_step else {}),
        **options,
    )
    answer = use_case.answer(question)
    note = noted[-1].note if noted else (reading.note if reading else None)
    complete = bool(noted) and noted[-1].complete
    reasons = offered.reasons_of(answer, pinned)
    return replace(answer, note=note, complete=complete, reasons=reasons)


class _Offered:
    """Record each chunk the searches of one answer offered, and why.

    The first search is the one the rerank model judges. Each later
    search is a follow-up search that the model asked for. A chunk can
    come in both: the rerank model passes it over, and a follow-up search
    finds it again.
    """

    def __init__(
        self,
        found: Callable[[str], Sequence[Match]],
        slots: dict[Chunk, str],
        reading: "Reading | None",
    ) -> None:
        self._found = found
        self._slots = slots
        self._reading = reading
        self._searched = False
        # The score and the slot of each chunk of the first search.
        self._first: dict[Chunk, tuple[float | None, str]] = {}
        # The score of each chunk of a later search, as it first found it.
        self._later: dict[Chunk, float] = {}

    def search(self, text: str) -> Sequence[Match]:
        """Return what the search of the answer finds for *text*, and record it."""
        matches = self._found(text)
        first, self._searched = not self._searched, True
        for chunk, score in matches:
            if first:
                self._first.setdefault(chunk, self._slot(chunk, score))
            else:
                self._later.setdefault(chunk, score)
        return matches

    def _slot(self, chunk: Chunk, score: float) -> tuple[float | None, str]:
        """Return the score of *chunk* in the first search, and its slot."""
        reading = self._reading
        if reading is not None and reading.only:
            # The chunks the last answer read, with a score of no search.
            return None, READ_BEFORE
        if chunk in self._slots:
            return score, self._slots[chunk]
        if reading is not None and chunk in reading.carry:
            # A chunk the last answer cited, which no search found now.
            return None, CITED_BEFORE
        return score, OVERALL

    def reasons_of(self, answer: Answer, pinned: Sequence[Chunk]) -> tuple[Reason, ...]:
        """Return why *answer* read each of its sources, in their order.

        A pinned chunk reads whatever the search finds, so its slot is
        ``PINNED``, with the score of a search that found it too. A rerank
        model chose a chunk only when ``Answer.reranked`` holds it. A
        chunk of the first search that it passed over, and that a later
        search found again, came in through that search. A chunk that no
        search offered is one the model looked up in a file.
        """
        return tuple(self._reason(chunk, answer, pinned) for chunk in answer.sources)

    def _reason(self, chunk: Chunk, answer: Answer, pinned: Sequence[Chunk]) -> Reason:
        first = self._first.get(chunk)
        later = self._later.get(chunk)
        if chunk in pinned:
            score = first[0] if first is not None else later
            return Reason(chunk, score, PINNED)
        if chunk in answer.reranked:
            assert first is not None
            return Reason(chunk, *first, answer.rerank_model)
        if first is not None and (not answer.rerank_model or later is None):
            return Reason(chunk, *first)
        if later is not None:
            return Reason(chunk, later, FOLLOW_UP)
        return Reason(chunk, None, LOOKED_UP)

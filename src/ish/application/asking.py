"""Ask use case: the search of an answer, its width, and the answer itself.

Every session answers through ``ask()``: the session of a tree on this
machine and the session of the tree of a server. Each gives the parts
that differ: where the chunks come from, how a text is read, and how a
citation is looked up. The rest is decided here, once.

A question about the whole tree takes another way to its sources. The
session counts what the tree holds, and ``overview.table()`` opens the
answer with it. The model then writes from the front page of each part
alone. It gets no search of its own, because a passage that it finds inside
a part does not say what the part is for.
"""

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from ish.application.answer import (
    CITED_BEFORE,
    EXACT_NAME,
    FOLLOW_UP,
    FRONT_PAGE,
    LOOKED_UP,
    OVERALL,
    PINNED,
    READ_BEFORE,
    SEARCHING,
    Answer,
    AnswerBlock,
    AnswerCallback,
    AnswerQuestion,
    AnswerStep,
    Reason,
)
from ish.application.candidates import candidates, with_hidden
from ish.application.excerpts import beside, holds
from ish.application.filters import parse_query
from ish.application.glossary import Glossary
from ish.application.overview import (
    Contents,
    asks_for_overview,
    front_pages,
    table,
    told,
)
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.language_model import LanguageModel
from ish.domain.chunk import Chunk
from ish.domain.match import Match

if TYPE_CHECKING:
    from ish.application.chat import Reading

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Fetched:
    """Hold the chunks one search found, and the note of that search.

    *note* and *complete* are those of ``Sources``. They belong to this search
    alone, so a session keeps no note between calls. *excerpts* holds the lines
    around each name of the text, as ``Sources`` gives them, or nothing.
    """

    matches: Sequence[Match]
    note: str | None = None
    complete: bool = False
    excerpts: Sequence[Match] = ()


class Fetch(Protocol):
    """Return the best chunks of a text, with the note of the search.

    Narrow them to the types given, and give at most the count given. A call
    with *under* reads those paths in place of the ones the question names.
    Only an answer about a whole tree gives it.
    """

    def __call__(
        self, text: str, kinds: Sequence[str], count: int, /, *, under: str = ""
    ) -> Fetched: ...


# Say what the tree holds under the filters of a question, from the words
# that a person typed. Raise ``ChunkSourceError`` when a server does not say.
CountContents = Callable[[str], Contents]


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
    brief: bool = False,
    contents: CountContents | None = None,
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

    For a question about the whole tree, *contents* says what the tree
    holds. The answer then opens with that as a table, which *on_block*
    gets before the search. The model reads the front page of each part
    and what a person pinned, and it asks for no search. A check of the claims
    can still give it a turn to repair one. A claim that cites a file which the
    model opened by itself is unconfirmed. A tree with no front page
    asks no model, and the table is the answer. *contents* counts every
    chunk, so no other question calls it. *brief* says that the model was
    told to write a short answer alone.

    The model also gets the excerpts of a search. A rerank model reads only the
    start of a source, so the title that it reads says which source holds the name
    of an excerpt. The title for the answer does not, because a model that resumes
    a session starts again when the title of a source differs.

    *options* are the other keywords of ``AnswerQuestion``: the sizes,
    the checks of a claim, a ``prefetch``, and a ``lookup``.
    """
    wide = reranker is not None
    limit = rerank_candidates if wide else ask_chunks
    # The words that a person typed. A chat puts its history above them.
    typed = question if reading is None else reading.question
    opening = reading.table if reading is not None else None
    pages = reading.pages if reading is not None else ()
    held, began = None, time.monotonic()
    searching = AnswerStep(SEARCHING)
    if contents is not None and opening is None and _is_overview(typed, reading):
        if on_step is not None:
            on_step(searching)
        held = _held(typed, contents)
        opening = None if held is None else table(held)
    if opening is not None and on_block is not None:
        on_block(opening)
    # The notes of the searches of this call alone.
    noted: list[Fetched] = []
    # The excerpts of one search, and the names of all of them.
    near: dict[Chunk, float] = {}
    names: dict[str, None] = {}

    def narrowed(
        text: str, kinds: Sequence[str], count: int, **under: str
    ) -> Sequence[Match]:
        found = fetch(text, kinds or type, count, **under)
        if found.note:
            noted.append(found)
        near.update(found.excerpts)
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
    if held is not None and opening is not None:
        # A window shows below the table only a step that comes after it.
        if on_step is not None:
            on_step(searching)
        words, filters = parse_query(typed)
        # The paths of the pages take the place of ``under``, and are inside it.
        text = f"{words} {replace(filters, under='').words()}".strip()

        def pages_of(under: str, count: int) -> Sequence[Match]:
            return narrowed(text, (), count, under=under)

        starts = front_pages(held, pages_of)
        pages = tuple((match.chunk, part) for match, part in starts)
        slots.update((chunk, FRONT_PAGE) for chunk, _part in pages)
        # The model reads these pages alone: no model chooses among them, and
        # no turn is left for a search.
        found, chosen, turns = (lambda _text: [match for match, _ in starts]), None, 0
    waited = 0.0 if held is None else time.monotonic() - began

    def near_too(text: str) -> Sequence[Match]:
        # A chat merges several searches and cuts them to one limit. So add the
        # excerpts after that, or they take the places of results.
        near.clear()
        results = found(text)
        slots.update(dict.fromkeys(near, EXACT_NAME))
        names.update(dict.fromkeys(chunk.symbol or "" for chunk in near))
        return beside(results, [Match(*one) for one in near.items()], read)

    offered = _Offered(near_too, slots, reading)
    pinned = reading.pinned if reading is not None and not reading.only else ()
    part_of = dict(pages)
    if opening is not None:
        # A pin says what no part is for, so alone it is nothing to answer from.
        pinned = pinned if pages else ()
        # A file that a model reads by itself is no source here.
        options |= {"lookup": None, "given_only": True}

    def titled(chunk: Chunk) -> str:
        page = f", front page of {part_of[chunk]}" if chunk in part_of else ""
        return f"{kind_of(chunk)}{page}"

    def judged(chunk: Chunk) -> str:
        held = [name for name in names if holds(read(chunk), name)]
        said = f", holds {' and '.join(held)}" if held else ""
        return f"{titled(chunk)}{said}"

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
        kind_of=titled,
        judged_as=judged,
        on_block=on_block,
        pinned=pinned,
        stop=reading.stop if reading else None,
        **({"on_step": on_step} if on_step else {}),
        **options,
    )
    if opening is None:
        answer = use_case.answer(question)
    else:
        asked = told(opening, list(part_of.values()), brief=brief)
        answer = _opened(opening, use_case.answer(f"{question}\n\n{asked}"))
        answer = replace(_waited(answer, waited), pages=pages)
    note = noted[-1].note if noted else (reading.note if reading else None)
    complete = bool(noted) and noted[-1].complete
    reasons = offered.reasons_of(answer, pinned)
    return replace(answer, note=note, complete=complete, reasons=reasons)


def _is_overview(typed: str, reading: "Reading | None") -> bool:
    """Return True for a new question about the whole tree.

    An answer from chunks that were read before is no new overview.
    """
    if reading is None:
        return asks_for_overview(typed)
    return not reading.only and asks_for_overview(typed, later=reading.later)


def _held(typed: str, contents: CountContents) -> Contents | None:
    """Return what the tree holds, or None when a server does not say it.

    The answer then comes from the search, as for any other question.
    """
    try:
        return contents(typed)
    except (ChunkSourceError, OSError) as exc:
        log.warning("Cannot say what each part of the tree holds: %s", exc)
        return None


def _waited(answer: Answer, seconds: float) -> Answer:
    """Return *answer* with *seconds* more in the time of its search.

    The count and the front pages come before the use case starts its clock.
    """
    timings = tuple(
        (stage, spent + seconds if stage == SEARCHING else spent)
        for stage, spent in answer.timings
    )
    return replace(answer, timings=timings, seconds=answer.seconds + seconds)


def _opened(opening: AnswerBlock, answer: Answer) -> Answer:
    """Return *answer* with *opening*, the table of ish, as its first block.

    The table answers the question by itself, so the answer is covered
    also when the model found nothing. Claims with no layout become a
    block, because an answer with a block shows its blocks alone.
    """
    blocks = answer.blocks
    if answer.parts and not blocks:
        blocks = (AnswerBlock("prose", parts=answer.parts),)
    return replace(answer, covered=True, blocks=(opening, *blocks))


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
        if self._slots.get(chunk) == EXACT_NAME:
            # No search ranked an excerpt, so it has no score.
            return None, EXACT_NAME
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
            exact = self._slots.get(chunk) == EXACT_NAME
            return Reason(chunk, None if exact else score, PINNED)
        if chunk in answer.reranked:
            assert first is not None
            return Reason(chunk, *first, answer.rerank_model)
        if first is not None and (not answer.rerank_model or later is None):
            return Reason(chunk, *first)
        if later is not None and self._slots.get(chunk) == EXACT_NAME:
            return Reason(chunk, None, EXACT_NAME)
        if later is not None:
            return Reason(chunk, later, FOLLOW_UP)
        return Reason(chunk, None, LOOKED_UP)

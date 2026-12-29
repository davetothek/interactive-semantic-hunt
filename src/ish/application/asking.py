"""Ask use case: the search of an answer, its width, and the answer itself.

Every session answers through ``ask()``: the session of a tree on this
machine and the session of the tree of a server. Each gives the parts
that differ: where the chunks come from, how a text is read, and how a
citation is looked up. The rest is decided here, once.

A question about the whole tree takes another way to its sources. The
session counts what the tree holds, ``overview.table()`` opens the answer
with it, and the model reads the front page of each part in place of the
best chunks of one search.
"""

import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from ish.application.answer import (
    CITED_BEFORE,
    FOLLOW_UP,
    FRONT_PAGE,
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
    alone, so a session keeps no note between calls.
    """

    matches: Sequence[Match]
    note: str | None = None
    complete: bool = False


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
    gets before the search. The model reads the front page of each part,
    and a model that finds nothing there leaves the table as the answer.
    *contents* counts every chunk, so no other question calls it.

    *options* are the other keywords of ``AnswerQuestion``: the sizes,
    the checks of a claim, a ``prefetch``, and a ``lookup``.
    """
    wide = reranker is not None
    limit = rerank_candidates if wide else ask_chunks
    # The words that a person typed. A chat puts its history above them.
    typed = question if reading is None else reading.question
    opening = reading.table if reading is not None else None
    held = _held(typed, reading, contents) if opening is None else None
    if held is not None:
        opening = table(held)
    if opening is not None and on_block is not None:
        on_block(opening)
    # The notes of the searches of this call alone.
    noted: list[Fetched] = []

    def narrowed(
        text: str, kinds: Sequence[str], count: int, **under: str
    ) -> Sequence[Match]:
        found = fetch(text, kinds or type, count, **under)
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
    if held is not None and opening is not None:
        words, filters = parse_query(typed)
        # The part takes the place of ``under``, and is inside of it.
        text = f"{words} {replace(filters, under='').words()}".strip()

        def page_of(under: str, count: int) -> Sequence[Match]:
            return narrowed(text, (), count, under=under)

        found = _pages_first(lambda: front_pages(held, page_of), search, slots)
        # Each part has its page, so no model chooses among them.
        chosen = None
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
    if opening is None:
        answer = use_case.answer(question)
    else:
        answer = _opened(opening, use_case.answer(f"{question}\n\n{told(opening)}"))
    note = noted[-1].note if noted else (reading.note if reading else None)
    complete = bool(noted) and noted[-1].complete
    reasons = offered.reasons_of(answer, pinned)
    return replace(answer, note=note, complete=complete, reasons=reasons)


def _held(
    typed: str, reading: "Reading | None", contents: CountContents | None
) -> Contents | None:
    """Return what the tree holds for a question about all of it, or None.

    An answer from chunks that were read before is no new overview. A
    server that does not say what it holds leaves the answer to the search.
    """
    if contents is None or not asks_for_overview(typed):
        return None
    if reading is not None and reading.only:
        return None
    try:
        return contents(typed)
    except (ChunkSourceError, OSError) as exc:
        log.warning("Cannot say what each part of the tree holds: %s", exc)
        return None


def _pages_first(
    pages: Callable[[], Sequence[Match]],
    search: Callable[[str], Sequence[Match]],
    slots: dict[Chunk, str],
) -> Callable[[str], Sequence[Match]]:
    """Return a search whose first call gives *pages*, with their slot in *slots*.

    Its later calls are the follow-up searches the model asks for.
    """
    first = [True]

    def found(text: str) -> Sequence[Match]:
        if not first[0]:
            return search(text)
        first[0] = False
        matches = pages()
        slots.update((match.chunk, FRONT_PAGE) for match in matches)
        return matches

    return found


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

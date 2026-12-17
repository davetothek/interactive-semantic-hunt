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

from ish.application.answer import Answer, AnswerBlock, AnswerCallback, AnswerQuestion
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

    *note* is the text of a partial answer that the source sent with the
    chunks, or None. It belongs to this search alone, so a session keeps
    no note between calls.
    """

    matches: Sequence[Match]
    note: str | None = None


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

    *options* are the other keywords of ``AnswerQuestion``: the sizes,
    the checks of a claim, a ``prefetch``, and a ``lookup``.
    """
    wide = reranker is not None
    limit = rerank_candidates if wide else ask_chunks
    # The notes of the searches of this call alone.
    notes: list[str] = []

    def narrowed(text: str, kinds: Sequence[str], count: int) -> Sequence[Match]:
        found = fetch(text, kinds or type, count)
        if found.note:
            notes.append(found.note)
        return found.matches

    def search(text: str) -> Sequence[Match]:
        # A wide search keeps the best of each type for the rerank. A
        # type the caller asked for is the whole search.
        if wide and not type:
            return candidates(narrowed, text, limit, hidden)
        if not type:
            return with_hidden(narrowed, text, limit, hidden)
        return narrowed(text, (), limit)

    found: Callable[[str], Sequence[Match]] = search
    chosen = reranker
    if reading is not None:
        from ish.application.chat import plan

        found, chosen, turns = plan(reading, search, limit, reranker, turns)
    use_case = AnswerQuestion(
        # One conversation for the turns of this answer, or for the
        # questions of a chat. A new question elsewhere starts fresh.
        conversation=(reading.conversation if reading else "") or uuid.uuid4().hex,
        numbers=reading.numbers if reading else None,
        search=found,
        model=model,
        reranker=chosen,
        turns=default_turns if turns is None else turns,
        read=read,
        glossary=glossary,
        kind_of=kind_of,
        on_block=on_block,
        **({"on_step": on_step} if on_step else {}),
        **options,
    )
    answer = use_case.answer(question)
    note = notes[-1] if notes else (reading.note if reading else None)
    return replace(answer, note=note) if note else answer

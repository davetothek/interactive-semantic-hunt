"""Choose the candidates of an answer: the best overall, and the best of each type.

One search ranks every chunk on one scale, and a question in prose lands
nearest to prose. So a rerank model that judges the top of one search
never sees the code that does what a specification says. Search once for
each type as well, and keep the best few of each type beside the best
overall.
"""

from collections.abc import Callable, MutableMapping, Sequence

from ish.application.answer import OVERALL
from ish.application.categories import CODE, DOC, TEST
from ish.domain.chunk import Chunk
from ish.domain.match import Match

# The types an answer reads from. Configuration seldom explains anything,
# so it gets no place of its own and competes in the overall ranking.
KINDS = (DOC, TEST, CODE)

# Return the best of a query, as many as asked, narrowed to the types
# given, or to none for every type.
KindSearch = Callable[[str, Sequence[str], int], Sequence[Match]]


# Chunks of each hidden type that an answer with no rerank reads beside
# the best overall.
HIDDEN_SHARE = 2


def candidates(
    search: KindSearch,
    text: str,
    limit: int,
    hidden: Sequence[str] = (),
    slots: MutableMapping[Chunk, str] | None = None,
) -> list[Match]:
    """Return at most *limit* candidates for *text*, with each type in them.

    Keep the best of each type of ``KINDS`` and of each *hidden* type, a
    fifth of *limit* each, then fill the rest with the best overall.
    Return them in the order of the overall search, which is not the order of
    the scores, and then each one that this search did not reach. The overall
    search leaves out a hidden type, so its chunks take their places by their
    scores. Give *slots* the slot that kept each chunk first: its type, or
    ``OVERALL``.
    """
    overall = search(text, (), limit)
    floor = max(1, limit // 5)
    kept: dict[Chunk, float] = {}
    found: dict[Chunk, str] = {}
    for kind in (*KINDS, *hidden):
        for chunk, score in search(text, (kind,), floor):
            kept.setdefault(chunk, score)
            found.setdefault(chunk, kind)
    for chunk, score in overall:
        if len(kept) >= limit:
            break
        kept.setdefault(chunk, score)
        found.setdefault(chunk, OVERALL)
    if slots is not None:
        for chunk, slot in found.items():
            slots.setdefault(chunk, slot)
    ranked = [match for match in overall if match.chunk in kept]
    reached = {match.chunk for match in ranked}
    for chunk, score in kept.items():
        if chunk in reached:
            continue
        end = len(ranked)
        if found[chunk] in hidden:
            lower = (at for at, match in enumerate(ranked) if match.score < score)
            end = next(lower, end)
        ranked.insert(end, Match(chunk, score))
    return ranked[:limit]


def with_hidden(
    search: KindSearch,
    text: str,
    limit: int,
    hidden: Sequence[str] = (),
    slots: MutableMapping[Chunk, str] | None = None,
) -> list[Match]:
    """Return the best *limit* chunks for *text*, and a few of each *hidden* type.

    An answer with no rerank reads the chunks as ranked. A hidden type is
    not in that ranking, so add the best ``HIDDEN_SHARE`` of each one.
    A register map then gives its reset values to an answer, and never
    fills the top of a search. Give *slots* the slot of each chunk:
    ``OVERALL``, or the hidden type whose own search found it.
    """
    found = list(search(text, (), limit))
    slot = {match.chunk: OVERALL for match in found}
    for kind in hidden:
        for match in search(text, (kind,), HIDDEN_SHARE):
            if match.chunk not in slot:
                slot[match.chunk] = kind
                found.append(match)
    if slots is not None:
        for chunk, name in slot.items():
            slots.setdefault(chunk, name)
    return found

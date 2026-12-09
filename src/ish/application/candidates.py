"""Choose the candidates of an answer: the best overall, and the best of each type.

One search ranks every chunk on one scale, and a question in prose lands
nearest to prose. So a rerank model that judges the top of one search
never sees the code that does what a specification says. Search once for
each type as well, and keep the best few of each type beside the best
overall.
"""

from collections.abc import Callable, Sequence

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
    search: KindSearch, text: str, limit: int, hidden: Sequence[str] = ()
) -> list[Match]:
    """Return at most *limit* candidates for *text*, with each type in them.

    Keep the best of each type of ``KINDS`` and of each *hidden* type, a
    fifth of *limit* each, then fill the rest with the best overall.
    Return them by score, best first. The searches read one index with
    one model, so their scores compare. The overall search leaves out a
    hidden type, so only its own search reaches it.
    """
    overall = search(text, (), limit)
    floor = max(1, limit // 5)
    kept: dict[Chunk, float] = {}
    for kind in (*KINDS, *hidden):
        for chunk, score in search(text, (kind,), floor):
            kept.setdefault(chunk, score)
    for chunk, score in overall:
        if len(kept) >= limit:
            break
        kept.setdefault(chunk, score)
    ranked = sorted(kept.items(), key=lambda pair: pair[1], reverse=True)
    return [Match(chunk, score) for chunk, score in ranked[:limit]]


def with_hidden(
    search: KindSearch, text: str, limit: int, hidden: Sequence[str] = ()
) -> list[Match]:
    """Return the best *limit* chunks for *text*, and a few of each *hidden* type.

    An answer with no rerank reads the chunks as ranked. A hidden type is
    not in that ranking, so add the best ``HIDDEN_SHARE`` of each one.
    A register map then gives its reset values to an answer, and never
    fills the top of a search.
    """
    found = list(search(text, (), limit))
    seen = {match.chunk for match in found}
    for kind in hidden:
        for match in search(text, (kind,), HIDDEN_SHARE):
            if match.chunk not in seen:
                seen.add(match.chunk)
                found.append(match)
    return found

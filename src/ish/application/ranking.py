"""Rank chunks for a query, fusing a vector order with a lexical one.

Every store scores the same way. A store supplies two primitives, the
vector order and the lexical order, and this module decides when to run
the lexical half, how wide a slice to fuse, and how to fuse it. Keeping
the policy here means a ranking experiment changes one place and every
store answers the same question the same way.

The lexical half runs only when the query names something. Measured on
this repository over 20 queries, fusing a lexical order into a plain
description cost 10 points of top-1 accuracy, because the vector order
is already the better signal there.
"""

from collections.abc import Sequence

from ish.application.ports.vector_store import Lexical, ResultFilter, Semantic
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.words import words_in

# Rank constant from the Reciprocal Rank Fusion paper. Large enough that
# no single list can dominate on its top hit alone.
RRF_K = 60

# Weights for the fused rankings. The vector ranking is the stronger
# signal on this kind of corpus, so it carries three times the lexical
# weight. Measured on this repository over 20 queries: equal weights cost
# 10 points of top-1 accuracy, and 3 to 1 costs none.
SEMANTIC_WEIGHT = 3.0
LEXICAL_WEIGHT = 1.0

# The smallest slice worth fusing. A chunk ranked well by the lexical half
# alone must still be able to surface, so both halves offer more than the
# page the caller asked for.
MIN_FUSION_WIDTH = 20


def is_code_like(query: str) -> bool:
    """Return True when the query names something rather than describes it.

    Lexical matching earns its place only for a query that carries an
    identifier. Fusing it into a plain description costs accuracy,
    because the vector ranking is already the better signal there.
    """
    return bool(identifiers_in(query))


def identifiers_in(query: str) -> str:
    """Return the words of *query* that name something, one space apart.

    A name has an underscore, is a capital word of three letters or more,
    or mixes its case, such as IshApp or HTTPServer. A short capital word
    stays ordinary prose. A letter of any script counts, and a name
    starts at its first letter or underscore.
    """
    names = []
    for word in words_in(query, underscores=True):
        token = word
        while token and token[0].isdecimal():
            token = token[1:]
        if (
            "_" in token
            or (len(token) > 2 and token.isupper())
            or (not token.isupper() and any(char.isupper() for char in token[1:]))
        ):
            names.append(token)
    return " ".join(names)


def fuse_rankings(
    rankings: Sequence[tuple[Sequence[Chunk], float]], limit: int
) -> list[Chunk]:
    """Merge weighted ranked lists with Reciprocal Rank Fusion.

    Score each chunk by ``weight / (RRF_K + rank)`` in every list it
    appears in. A chunk that both retrievers rank well beats one that
    only a single retriever loves, which is the point of running two.
    """
    scores: dict[Chunk, float] = {}
    for ranking, weight in rankings:
        for rank, chunk in enumerate(ranking, 1):
            scores[chunk] = scores.get(chunk, 0.0) + weight / (RRF_K + rank)

    ordered = sorted(scores, key=lambda chunk: -scores[chunk])
    return ordered[:limit]


def fusion_width(limit: int) -> int:
    """Return how many candidates each half offers to the fusion."""
    return max(limit * 4, MIN_FUSION_WIDTH)


def rank(
    query_vector: Sequence[float],
    query_text: str,
    limit: int,
    keep: ResultFilter,
    *,
    semantic: Semantic,
    lexical: Lexical,
) -> list[Match]:
    """Return the *limit* best matches for a query.

    Rank by vector similarity alone when *query_text* is empty or reads
    as prose. Otherwise fuse the vector order with the lexical order,
    which recovers an exact identifier a vector alone can miss.

    Both primitives apply *keep* before they count, so a filtered search
    returns a full page whenever the index holds one. A filter applied
    after the top slice starved a narrow filter: measured on one index,
    ``--type code`` returned nothing at a limit of 20 and two results at
    a limit of 100.

    Report the cosine similarity as the score whether or not the lexical
    half ran, so the number means the same thing either way.
    """
    if not (query_text and is_code_like(query_text)):
        return semantic(query_vector, limit, keep)

    width = fusion_width(limit)
    candidates = semantic(query_vector, width, keep)
    # Match the names alone. The plain words of a query that also names
    # something matched every heading that held them: "control" in "DMA
    # control words sent to the host" lifted 14 sections titled
    # "... Control" above the section the vector ranked first.
    by_name = lexical(identifiers_in(query_text), width, keep)
    if not by_name:
        return candidates[:limit]

    fused = fuse_rankings(
        [
            ([match.chunk for match in candidates], SEMANTIC_WEIGHT),
            (by_name, LEXICAL_WEIGHT),
        ],
        limit,
    )
    similarity = {match.chunk: match.score for match in candidates}
    return [Match(chunk, similarity.get(chunk, 0.0)) for chunk in fused]

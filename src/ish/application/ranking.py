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

``reorder()`` then puts the candidates of a store in their last order. It
sees what no store holds: the text of each candidate and its type.
"""

import math
import re
from collections.abc import Callable, Mapping, Sequence

from ish.application.categories import DOC, TEST, Categorizer
from ish.application.ports.vector_store import Lexical, ResultFilter, Semantic
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.words import camel_words, words_in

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


# How many candidates a search asks a store for. The type of a candidate
# moves it, so the candidates below the page matter.
CANDIDATES = 400

# How many of the candidates are read for the words of the query. On two
# trees, 50 and 200 gave the same accuracy.
READ = 100

# The most characters of one candidate that are read for the words.
READ_CHARS = 2000

# What the type of a chunk moves its similarity. A test repeats the words of
# the code that it tests, and a guide those of the code that it describes, so
# both stand above that code by a few hundredths. A query that names a test
# wants the test.
TEST_COST = 0.05
DOC_COST = 0.03
TEST_GAIN = 0.05

# What the words of the query add at most.
WORDS_GAIN = 0.08

# What a chunk with the exact name of the query gains. A query of one word
# asks for that name. In a sentence, a name can be there on the way.
NAME_GAIN = 0.3
NAMED_GAIN = 0.08

_ASKS_FOR_A_TEST = re.compile(r"\b(?:tests?|tested|testing|benchmarks?)\b", re.I)

# The words that say nothing about the subject of a question.
_FILLER = frozenset(
    "a about an and are as at be been but by can could did do does for from had has "
    "have how i if in into is it its just me my no not of off on one only or our out "
    "over should so than that the their them then there these they this those to up "
    "was we were what when where which who why will with would you your".split()
)

_ENDINGS = ("ing", "ies", "es", "ed", "s")

# The constants of BM25: how soon a repeated word stops to count, and how
# much a long text pays for its length.
_SATURATION = 1.2
_LENGTH = 0.6


def reorder(
    query: str,
    matches: Sequence[Match],
    limit: int,
    *,
    kind_of: Categorizer,
    texts_of: Callable[[Sequence[Chunk]], Mapping[Chunk, str]],
) -> list[Match]:
    """Return the best *limit* of the candidates *matches* for *query*.

    Move each similarity by the type of its chunk, add what the words of the
    query find in the text, and add a gain for a chunk whose name the query
    gives. Read the text of the best ``READ`` candidates alone, through
    *texts_of*. The score of a match stays its similarity.
    """
    of_a_test = bool(_ASKS_FOR_A_TEST.search(query))
    costs = {TEST: TEST_GAIN if of_a_test else -TEST_COST, DOC: -DOC_COST}
    moved = [match.score + costs.get(kind_of(match.chunk), 0.0) for match in matches]
    order = sorted(range(len(matches)), key=lambda at: -moved[at])
    best = order[:READ]

    single = len(query.split()) == 1
    if not single:
        chunks = [matches[at].chunk for at in best]
        texts = texts_of(chunks)
        gains = _shares(
            _stems(query), [_head(c) + texts.get(c, "")[:READ_CHARS] for c in chunks]
        )
        for at, gain in zip(best, gains, strict=True):
            moved[at] += WORDS_GAIN * gain

    names = _names_in(query)
    read = set(best)
    for at in order if names else ():
        if _is_named(matches[at].chunk, names) and kind_of(matches[at].chunk) != DOC:
            moved[at] += NAME_GAIN if single else NAMED_GAIN
            read.add(at)
    # A candidate that nobody read has no gain of its words, so it stays below
    # each one that has.
    order.sort(key=lambda at: (at not in read, -moved[at]))
    return [matches[at] for at in order[:limit]]


def _names_in(query: str) -> frozenset[str]:
    """Return each name that *query* gives, with a dot between its parts.

    A query of one word is a name, whatever its letters are.
    """
    names = {word.strip(".,:;?!()\"'`") for word in query.split()}
    if len(names) > 1:
        names = {name for name in names if is_code_like(name)}
    return frozenset(name.replace("::", ".") for name in names if name)


def _is_named(chunk: Chunk, names: frozenset[str]) -> bool:
    """Return True when the last parts of the symbol of *chunk* are one of *names*."""
    symbol = (chunk.symbol or "").replace("::", ".").replace(" > ", ".")
    return any(symbol == name or symbol.endswith(f".{name}") for name in names)


def _stems(query: str) -> list[str]:
    """Return the start of each word of *query* that says what it is about."""
    words = (
        part.lower()
        for word in words_in(query)
        for part in camel_words(word)
        if len(part) > 1
    )
    return list(dict.fromkeys(_stem(word) for word in words if word not in _FILLER))


def _stem(word: str) -> str:
    """Return *word* with no English ending, when three letters or more stay."""
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word.removesuffix(ending) + ("y" if ending == "ies" else "")
    return word


def _head(chunk: Chunk) -> str:
    """Return the symbol and the file name of *chunk*, twice, to count for more."""
    return f"{chunk.symbol or ''} {chunk.path.name} " * 2


def _shares(stems: Sequence[str], texts: Sequence[str]) -> list[float]:
    """Return how well each of *texts* holds *stems*, from 0 to 1 for the best.

    Score by BM25 among *texts* alone. Count a stem where a word starts. A
    script with no spaces has no such place, so count it anywhere there.
    """
    lowered = [text.lower() for text in texts]
    mean = sum(map(len, lowered)) / len(lowered) if lowered else 0.0
    scores = [0.0] * len(lowered)
    for stem in stems:
        if stem.isascii():
            starts = re.compile(rf"(?<![^\W\d_]){re.escape(stem)}")
            # Most texts hold no such word, and a plain test finds that faster.
            counts = [
                len(starts.findall(text)) if stem in text else 0 for text in lowered
            ]
        else:
            counts = [text.count(stem) for text in lowered]
        holding = sum(map(bool, counts))
        rarity = math.log(1 + (len(texts) - holding + 0.5) / (holding + 0.5))
        for at, count in enumerate(counts):
            if count:
                length = 1 - _LENGTH + _LENGTH * len(lowered[at]) / mean
                scores[at] += (
                    rarity * count * (_SATURATION + 1) / (count + _SATURATION * length)
                )
    most = max(scores, default=0.0)
    return [score / most for score in scores] if most else scores

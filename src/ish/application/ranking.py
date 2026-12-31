"""Rank chunks for a query, fusing a vector order with a lexical one.

Every store scores the same way. A store supplies two primitives to
``rank()``, the vector order and the lexical order, and this module decides
when to run the lexical half, how wide a slice to fuse, and how to fuse it.
It also supplies one lookup, ``rows_of()``: the chunks with a row of a name.
Keeping the policy here means a ranking experiment changes one place and
every store answers the same question the same way.

The lexical half runs only when the query names something. Measured on
this repository over 20 queries, fusing a lexical order into a plain
description cost 10 points of top-1 accuracy, because the vector order
is already the better signal there.

``reorder()`` then puts the candidates of a store in their last order. It
sees what no store holds: the text of each candidate and its type.

``with_rows()`` ends the order. A table has one vector and one symbol for dozens of
names, so neither half finds the row of one name. This module decides which words of
a query are such a name, and where the chunks that a store finds for it stand.
"""

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from itertools import chain, islice, zip_longest

from ish.application.categories import DOC, TEST, Categorizer
from ish.application.ports.vector_store import Lexical, ResultFilter, Semantic
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.words import FILLER, camel_words, is_identifier, nfc, words_in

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

# The slice past which a page adds nothing to its own size. Each chunk of a slice
# is built, once for each index.
MAX_FUSION_WIDTH = 400


def is_code_like(query: str) -> bool:
    """Return True when the query names something rather than describes it.

    Lexical matching earns its place only for a query that carries an
    identifier. Fusing it into a plain description costs accuracy,
    because the vector ranking is already the better signal there.
    """
    return bool(identifiers_in(query))


def identifiers_in(query: str) -> str:
    """Return the words of *query* that name something, one space apart.

    ``is_identifier()`` decides. A name starts at its first letter or underscore.
    """
    names = []
    for word in words_in(query, underscores=True):
        token = word
        while token and token[0].isdecimal():
            token = token[1:]
        if is_identifier(token):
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
    """Return how many candidates each half offers to the fusion.

    A small page needs more than itself, so a chunk that one half ranks well
    can surface. A page of ``MAX_FUSION_WIDTH`` is wide enough by itself.
    """
    return max(min(limit * 4, MAX_FUSION_WIDTH), limit, MIN_FUSION_WIDTH)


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
# moves it, so the candidates below the page matter. More of them take longer
# and give the same accuracy, also in a tree of 80,000 chunks.
CANDIDATES = 200

# How many of the candidates are read for the words of the query. The right
# place can stand below the first hundred.
READ = 200

# The most characters of one candidate that are read for the words.
READ_CHARS = 2000

# The most words of a query that are looked for in the texts. Each one takes a
# pass over every text, and a pasted log holds thousands.
READ_WORDS = 64

# What the type of a chunk moves its similarity. A test repeats the words of
# the code that it tests, and a guide those of the code that it describes, so
# both stand above that code by a few hundredths. A query that names a test
# wants the test. A query with "to test" alone, as in "trigger a fault to test
# the alarm", can want the test or the code, so a test keeps its similarity.
TEST_COST = 0.05
DOC_COST = 0.03
TEST_GAIN = 0.05

# What the words of the query add at most.
WORDS_GAIN = 0.08

# What a chunk gains when its symbol is the name that the query gives. A query
# that is one name asks for that symbol, so it stands above every other one. A
# symbol that only holds the words of the name, as ``parse_config_file`` does
# for ``parse_config``, stands below it. In a sentence, a name can be there on
# the way.
NAME_GAIN = 1.0
PART_GAIN = 0.15
NAMED_GAIN = 0.08

# How many chunks with a row of the name that a query asks for come first, and how
# many come near the top when the query is a sentence. A tree can hold a copy of a
# table for each variant of a product.
ROWS_FIRST = 10
ROWS_NEAR = 3

# What can stand around a name in a query.
_MARKS = ".,:;?!()\"'`"

_ASKS_FOR_A_TEST = re.compile(
    r"\b(?:tests|tested|testing|benchmarks)\b|(?<!\bto )\b(?:test|benchmark)\b", re.I
)
_TO_TEST = re.compile(r"\bto (?:test|benchmark)\b", re.I)

# The endings that a stem leaves out, and the fewest letters that stay.
_ENDINGS = ("ing", "ies", "es", "ed", "s")
_STEM_LETTERS = 4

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
    texts_of: Callable[[Sequence[Chunk], int], Mapping[Chunk, str]],
) -> list[Match]:
    """Return the best *limit* of the candidates *matches* for *query*.

    Move each similarity by the type of its chunk, add what the words of the
    query find in the text, and add a gain for a chunk whose name the query
    gives. Read the text of the best ``READ`` candidates alone, through
    *texts_of*, which takes the chunks and the most characters of each. A
    query that is one name reads no text. The score of a match stays its
    similarity.
    """
    costs = {TEST: _move_of_a_test(query), DOC: -DOC_COST}
    kinds = [kind_of(match.chunk) for match in matches]
    # A chunk that the names alone found has no similarity. It is at most as
    # near as the last one that the vectors found.
    least = min((match.score for match in matches if match.score > 0), default=0.0)
    moved = [
        max(match.score, least) + costs.get(kind, 0.0)
        for match, kind in zip(matches, kinds, strict=True)
    ]
    order = sorted(range(len(matches)), key=lambda at: -moved[at])

    names = _names_in(query)
    single = len(query.split()) == 1
    # A plain word such as ``retry`` can be a name or a subject, so it reads too.
    one_name = single and (is_code_like(query) or "." in _dotted(query).strip("."))
    best = order if one_name else order[:READ]
    # Each test holds the word "test", so the verb says nothing about a text.
    stems = _stems(_TO_TEST.sub(" ", query))[:READ_WORDS]
    if stems:
        chunks = [matches[at].chunk for at in best]
        texts = {} if one_name else texts_of(chunks, READ_CHARS)
        held = [_head(chunk) + texts.get(chunk, "") for chunk in chunks]
        for at, gain in zip(best, _shares(stems, held), strict=True):
            moved[at] += WORDS_GAIN * gain

    for at in order if names else ():
        if kinds[at] == DOC:
            continue
        symbol = _dotted(matches[at].chunk.symbol or "")
        if _is_named(symbol, names):
            moved[at] += NAME_GAIN if single else NAMED_GAIN
        elif one_name and _holds(symbol, query):
            moved[at] += PART_GAIN
    order.sort(key=lambda at: -moved[at])
    return [matches[at] for at in order[:limit]]


def with_rows(
    query: str,
    order: Sequence[Match],
    *,
    rows_of: Callable[[Sequence[str]], Sequence[Sequence[Match]]],
    kind_of: Categorizer,
) -> list[Match]:
    """Return *order* with the chunks that hold a row of a name of *query* near the top.

    *rows_of* gives, for each name, the chunks with a row that defines it, the nearest
    first. With no such row, the order stays as it is.

    A query of one word asks for that name. Its rows come first, after the code that
    has the name. In a sentence, the rows take turns with the results, after the
    first one, because the sentence can be about something else.
    """
    single = len(query.split()) == 1
    names = _row_names_in(query)
    place = {match.chunk: at for at, match in enumerate(order)}
    # The order of the results knows more than the similarity alone.
    each = [
        sorted(rows, key=lambda row: place.get(row.chunk, len(order)))
        for rows in (rows_of(names) if names else ())
    ]
    in_turn = _unique(chain.from_iterable(zip_longest(*each)))
    if not in_turn:
        return list(order)
    rows = [
        order[place[row.chunk]] if row.chunk in place else row
        for row in in_turn[: ROWS_FIRST if single else ROWS_NEAR]
    ]
    if not single:
        return _unique(chain.from_iterable(zip_longest(order, rows)))
    asked = _names_in(query)
    code = [
        match
        for match in order
        if _is_named(_dotted(match.chunk.symbol or ""), asked)
        and kind_of(match.chunk) != DOC
    ]
    return _unique([*code, *rows, *order])


def _row_names_in(query: str) -> list[str]:
    """Return each name of *query* that asks for a row, once, at most ``READ_WORDS``.

    A name is a whole word, after the marks around it. A file name, a path, and a
    dotted name, such as ``pump_speed.py``, only hold one, and ask for something else.
    An abbreviation in a sentence asks for no row: each glossary has one, and prose
    is full of them.
    """
    words = query.split()
    names = dict.fromkeys(nfc(word.strip(_MARKS)) for word in words)
    asked = (
        name
        for name in names
        if name
        and identifiers_in(name) == name
        and (len(words) == 1 or not (name.isalpha() and name.isupper()))
    )
    return list(islice(asked, READ_WORDS))


def _unique(matches: Iterable[Match | None]) -> list[Match]:
    """Return each chunk of *matches* once, at its first place."""
    first: dict[Chunk, Match] = {}
    for match in matches:
        if match is not None:
            first.setdefault(match.chunk, match)
    return list(first.values())


def _move_of_a_test(query: str) -> float:
    """Return what *query* adds to the similarity of a test."""
    if _ASKS_FOR_A_TEST.search(query):
        return TEST_GAIN
    return 0.0 if _TO_TEST.search(query) else -TEST_COST


def _dotted(name: str) -> str:
    """Return *name* with a dot between its parts, in every language."""
    return name.replace("::", ".").replace(" > ", ".")


def _is_named(symbol: str, names: Iterable[str]) -> bool:
    """Return True when *symbol*, or its last part, is one of *names*."""
    return any(symbol == name or symbol.endswith(f".{name}") for name in names)


def _names_in(query: str) -> frozenset[str]:
    """Return each name that *query* gives, with a dot between its parts.

    A query of one word is a name, whatever its letters are.
    """
    names = {word.strip(_MARKS) for word in query.split()}
    if len(names) > 1:
        names = {name for name in names if is_code_like(name)}
    return frozenset(_dotted(name) for name in names if name)


def _parts(name: str) -> set[str]:
    """Return each word that *name* joins, in lower case."""
    return {part.lower() for word in words_in(name) for part in camel_words(word)}


def _holds(symbol: str, name: str) -> bool:
    """Return True when the last part of *symbol* holds every word of *name*.

    Of a *name* with several parts, such as ``Box.load``, take the last one.
    """
    wanted = _parts(_dotted(name).rpartition(".")[2])
    return bool(wanted) and wanted <= _parts(symbol.rpartition(".")[2])


def _stems(query: str) -> list[str]:
    """Return the start of each word of *query* that says what it is about."""
    words = (
        part.lower()
        for word in words_in(query)
        for part in camel_words(word)
        if len(part) > 1
    )
    return list(dict.fromkeys(_stem(word) for word in words if word not in FILLER))


def _stem(word: str) -> str:
    """Return *word* with no English ending, so the start fits its other forms."""
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= _STEM_LETTERS:
            return word.removesuffix(ending)
    return word


def _head(chunk: Chunk) -> str:
    """Return the symbol and the file name of *chunk*, twice, to count for more."""
    return f"{chunk.symbol or ''} {chunk.path.name} " * 2


def _shares(stems: Sequence[str], texts: Sequence[str]) -> list[float]:
    """Return how well each of *texts* holds *stems*, from 0 to 1 for the best.

    Score by BM25 among *texts* alone. Count a stem where a word starts, also
    inside a name in camel case. A script with no spaces has no such place,
    so count it anywhere there.
    """
    lowered = [text.lower() for text in texts]
    mean = sum(map(len, lowered)) / len(lowered) if lowered else 0.0
    scores = [0.0] * len(lowered)
    for stem in stems:
        if stem.isascii():
            starts = re.compile(rf"(?<![^\W\d_]){re.escape(stem)}")
            inside = re.compile(rf"(?<=[a-z0-9]){re.escape(stem.capitalize())}")
            # Most texts hold no such word, and a plain test finds that faster.
            counts = [
                len(starts.findall(low)) + len(inside.findall(text))
                if stem in low
                else 0
                for low, text in zip(lowered, texts, strict=True)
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

"""Choose the parts of files that hold a name of a question.

A search ranks by meaning, and it reads the index alone. A question can name a
register or a macro that only a generated file holds, which a grepable entry keeps
out of the index. So find the name as a grep does, and offer the lines around it to
the model beside the results of the search.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import chain, islice, zip_longest

from ish.application.filters import parse_query
from ish.application.grep import MAX_LINES, MAX_TEXT_CHARS, Asked, Grepped, Line
from ish.application.ranking import asked_names
from ish.domain.chunk import Chunk
from ish.domain.match import Match

# The names of one question to look for. Each one reads every file again.
NAMES = 3
SHORTEST_NAME = 3

# The matching lines to read of one file, and the lines around each. A record of a
# register map, or a row with the head of its table, seldom takes more.
LINES_A_FILE = 2
AROUND = 12

# The characters of one excerpt. A line of a generated table can be long.
EXCERPT_CHARS = 3_000

# The excerpts that a rerank model judges beside the results, and the fewer that an
# answer reads with no rerank. A client can ask a server for at most the last one.
TO_JUDGE = 8
TO_READ = 4
MAX_EXCERPTS = 20

# How long the files of one question are read. A person waits for the answer.
SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class Excerpt:
    """The lines around a *name* of a question, in one file."""

    name: str
    lines: tuple[Line, ...]

    @property
    def text(self) -> str:
        """Return the lines as one text."""
        return "\n".join(line.text for line in self.lines)


def names_of(query: str) -> tuple[str, ...]:
    """Return the names of *query* to look for, without its filter words.

    An abbreviation is in too many files to say what a question is about.
    """
    words, _filters = parse_query(query)
    names = (
        name
        for name in asked_names(words)
        if SHORTEST_NAME <= len(name) <= MAX_TEXT_CHARS
        and not (name.isalpha() and name.isupper())
    )
    return tuple(islice(names, NAMES))


def choose(
    names: Sequence[str],
    grep: Callable[[Asked, bool], Grepped],
) -> Iterable[Excerpt]:
    """Give the excerpts that hold one of *names*, the most useful first.

    *grep* reads the files of the index when its second argument is true, and the
    grepable ones when it is false. The names take turns. Of one name, a grepable file
    comes first, because no search finds it. One grep of both would end at its limit
    when many files of the index hold the name. Each file name gives one excerpt
    before any gives a second, and a text comes once, because a tree can hold copies
    of a generated file. Look for a name as a whole word, and as a part of a word when
    no file has that, such as the field of a C structure with a prefix before it.
    """
    each = []
    for name in names:
        for word in (True, False):
            asked = Asked(name, False, word, MAX_LINES, AROUND, LINES_A_FILE)
            parts = [_ordered(grep(asked, indexed)) for indexed in (False, True)]
            if any(parts):
                break
        each.append([Excerpt(name, lines) for lines in chain(*parts)])
    seen: set[tuple[str, ...]] = set()
    for excerpt in chain.from_iterable(zip_longest(*each)):
        if excerpt is None:
            continue
        key = tuple(line.text.strip() for line in excerpt.lines)
        if key not in seen:
            seen.add(key)
            yield excerpt


def _ordered(found: Grepped) -> list[tuple[Line, ...]]:
    """Return the groups of *found*, one of each file name before any second one."""
    count: Counter[str] = Counter()
    ranked = []
    for group in found.groups:
        name = group[0].path.name
        ranked.append((count[name], _cut(group)))
        count[name] += 1
    return [lines for _nth, lines in sorted(ranked, key=lambda one: one[0])]


def _cut(group: tuple[Line, ...]) -> tuple[Line, ...]:
    """Return the lines of *group* nearest to its first matching line.

    Take lines from the two sides in turn while ``EXCERPT_CHARS`` has room.
    """
    at = next(i for i, line in enumerate(group) if line.hit)
    first = last = at
    left = EXCERPT_CHARS - len(group[at].text)
    grew = True
    while grew:
        grew = False
        for step in (first - 1, last + 1):
            if 0 <= step < len(group) and len(group[step].text) < left:
                left -= len(group[step].text) + 1
                first, last = min(first, step), max(last, step)
                grew = True
    return group[first : last + 1]


def beside(
    found: Sequence[Match],
    excerpts: Sequence[Match],
    text_of: Callable[[Chunk], str | None],
) -> list[Match]:
    """Return *found* and *excerpts* in turns, so that a cut keeps some of each.

    Leave out an excerpt when a result on the same lines holds the name too. The
    symbol of an excerpt is that name.
    """
    fresh = [
        match
        for match in excerpts
        if not any(
            _overlaps(result.chunk, match.chunk)
            and holds(text_of(result.chunk), match.chunk.symbol or "")
            for result in found
        )
    ]
    turns = chain.from_iterable(zip_longest(found, fresh))
    return [match for match in turns if match is not None]


def holds(text: str | None, name: str) -> bool:
    """Return True when *text* has *name* in it, in capital or small letters."""
    return name.casefold() in (text or "").casefold()


def _overlaps(one: Chunk, other: Chunk) -> bool:
    """Return True when the two chunks share a line of one file."""
    return (
        one.path == other.path
        and one.start_line <= other.end_line
        and other.start_line <= one.end_line
    )

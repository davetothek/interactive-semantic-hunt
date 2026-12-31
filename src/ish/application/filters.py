"""Narrow what a search returns, without touching what is indexed.

A query-scope filter must never reach the index. One that decided what
to index would make the next refresh prune everything it excluded, so
``ish --lang markdown`` would silently delete every Python chunk. The
filters here are applied to results only, before the limit, so a
filtered search still returns a full page.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ish.application.categories import Categorizer, category_of
from ish.application.languages import LanguageResolver, as_typed, unique
from ish.application.ports.vector_store import FileFilter, ResultFilter
from ish.domain.chunk import Chunk
from ish.domain.labels import (
    EXCEPT,
    label_groups,
    label_of,
    label_test,
    label_words,
)
from ish.domain.words import nfc

# The keys of a filter written inside the query itself, as `lang:cpp`
# or `type:doc`. A front end that reads a filter word as the person
# types it takes the keys from here.
FILTER_KEYS = ("lang", "under", "type", "label")
_INLINE_FILTER = re.compile(rf"(?:^|\s)({'|'.join(FILTER_KEYS)}):(\S+)")

# The characters that make a value a pattern: a wildcard of a glob or a
# regular expression, an alternation, and an escape. ``under`` refuses
# each one, so a value written as a pattern fails and does not match
# nothing. Every other character is part of a directory name, such as
# ``c++`` or ``(old)``. The match is a prefix test, so the value of a
# client cannot keep a server busy.
UNDER_REFUSED = frozenset("*?|\\")

# The text of a refusal. It does not repeat the value, because a server
# over HTTP writes each failed call to its log.
UNDER_REFUSAL = (
    "The 'under' option takes a directory path, or several joined by "
    "commas, such as under:src/ish/,docs/. It takes no pattern: no "
    "* ? | or \\."
)

# How many paths a result filter keeps the answer of. A listing gives the
# chunks of one file after another, and the name and the labels of a file
# take longer than all other tests of a chunk.
PATHS_KEPT = 1024

# The text of a refusal of a step up. ``under`` narrows only the results
# that a search reads, and none of them is above the tree.
UNDER_OUTSIDE = (
    "The 'under' option takes a directory inside the tree, such as "
    "under:src/ish/. It takes no '..' step."
)


@dataclass(frozen=True, slots=True)
class Filters:
    """Say which results to show, without saying what to index.

    Group the narrowing options together so that adding one does not
    widen the signature of every interface that carries them.
    """

    lang: tuple[str, ...] = ()
    under: str = ""
    type: tuple[str, ...] = ()
    # Each group is labels joined by commas, and a "-" before a label leaves
    # it out. ``label_test()`` says which labels of a file pass the groups.
    label: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Tidy every name, and keep each one once.

        Hold the language as the reader spelled it, so the header shows
        what they typed. Which language a spelling means is known only
        to the registry, so ``build_result_filter()`` resolves it there.
        """
        object.__setattr__(self, "lang", unique(as_typed(name) for name in self.lang))
        object.__setattr__(self, "type", unique(as_typed(name) for name in self.type))
        object.__setattr__(self, "label", label_groups(self.label))

    def __bool__(self) -> bool:
        """Report whether anything is narrowed."""
        return bool(self.lang or self.under or self.type or self.label)

    def or_else(self, other: "Filters") -> "Filters":
        """Fill each empty field from *other*, and join the label groups.

        A filter typed into the query wins over the configured one, so
        one search can be narrowed and widened again without restarting.
        A label is the exception. Its groups must all match, so a label
        of the query narrows the labels of *other* further.
        """
        return Filters(
            lang=self.lang or other.lang,
            under=self.under or other.under,
            type=self.type or other.type,
            label=(*other.label, *self.label),
        )

    def describe(self) -> str:
        """Render the active filters for display, or an empty string."""
        parts = []
        if self.lang:
            parts.append(f"lang: {', '.join(self.lang)}")
        if self.type:
            parts.append(f"type: {', '.join(self.type)}")
        if self.under:
            parts.append(f"under: {self.under}")
        if self.label:
            parts.append(f"label: {_labels_shown(self.label)}")
        return "   ".join(parts)

    def words(self) -> str:
        """Return the filters as the words a query writes them in, or an empty string.

        ``parse_query()`` reads the words back to the same filters.
        """
        parts = []
        if self.lang:
            parts.append("lang:" + ",".join(self.lang))
        if self.type:
            parts.append("type:" + ",".join(self.type))
        parts.extend(f"label:{group}" for group in self.label)
        if self.under:
            parts.append(f"under:{self.under}")
        return " ".join(parts)


def _labels_shown(groups: Sequence[str]) -> str:
    """Return *groups* as a person reads them, such as ``board and not old``."""
    parts: list[str] = []
    for group in groups:
        words = label_words(group)
        plain = [word for word in words if not word.startswith(EXCEPT)]
        parts += [",".join(plain)] if plain else []
        parts += [f"not {label_of(word)}" for word in words if word.startswith(EXCEPT)]
    return " and ".join(unique(parts))


def parse_query(text: str) -> tuple[str, Filters]:
    """Split a typed query into its text and the filters written into it.

    Return the query with the filter words removed and the filters they
    named. Removing them matters: the embedder should see what the user
    is looking for, not how they narrowed it.
    """
    languages: list[str] = []
    types: list[str] = []
    labels: list[str] = []
    under = ""

    for key, value in _INLINE_FILTER.findall(text):
        if key == "lang":
            languages.extend(part for part in value.split(",") if part)
        elif key == "type":
            types.extend(part for part in value.split(",") if part)
        elif key == "label":
            # Each word is one group, so two words ask for both.
            labels.append(value)
        else:
            under = value

    # Collapse the gaps the removed words leave, so the embedder sees
    # the sentence the user meant rather than its spacing.
    remaining = " ".join(_INLINE_FILTER.sub(" ", text).split())
    return remaining, Filters(tuple(languages), under, tuple(types), tuple(labels))


def with_named_labels(text: str) -> str:
    """Return the query *text* with only the label words that name a label.

    A lone ``-`` narrows nothing here, and a server of 0.34.0 or before reads it as
    the name of a label. So send this text to a server. Every other word, and the
    space that ends the last one, stay. Return *text* as it is when nothing else is
    in it, because a server refuses an empty query.
    """

    def named(match: re.Match[str]) -> str:
        key, value = match.groups()
        if key != "label":
            return match[0]
        groups = label_groups((value,))
        return f"{match[0].removesuffix(value)}{groups[0]}" if groups else ""

    kept = _INLINE_FILTER.sub(named, text)
    return kept if kept.strip() else text


def parse_under(value: str) -> tuple[str, ...]:
    """Return each directory that *value* names, from the root of the base.

    *value* holds one directory path, or several joined by commas. Read
    a leading ``^``, a leading ``/`` or ``./``, a trailing ``$``, a
    trailing ``/``, and a trailing ``/**`` as no part of the path, so
    ``^/specs/$``, ``/specs``, and ``specs/**`` all name ``specs``. Read
    every other character as part of a name, so ``c++`` and ``(old)``
    name directories. Return an empty text for the root itself, which
    holds every path. Return no directory for an empty *value*.

    Raise ``ValueError`` for a character of ``UNDER_REFUSED``, and for a
    ``..`` step, so every interface refuses the same values.
    """
    found: list[str] = []
    for given in value.split(","):
        if not given.strip():
            continue
        part = given.strip().removeprefix("^").removesuffix("$").removesuffix("/**")
        if not UNDER_REFUSED.isdisjoint(part):
            raise ValueError(UNDER_REFUSAL)
        steps = [step for step in part.split("/") if step not in ("", ".")]
        if ".." in steps:
            raise ValueError(UNDER_OUTSIDE)
        found.append("/".join(steps))
    return unique(found)


def refused(filters: Filters) -> bool:
    """Return True when ``build_result_filter()`` takes no such *filters*.

    A front end that searches while a person types asks this before each
    search, because a filter word is no error while it is half typed. An
    error of the search itself then says why nothing was found.
    """
    try:
        parse_under(filters.under)
    except ValueError:
        return True
    return False


def under_path(path: str) -> str:
    """Return the longest start of *path* that ``under`` takes, whole steps only.

    A file name can hold a character that ``under`` refuses, a comma
    that joins two paths, or a ``^`` or ``$`` that ``parse_under()``
    drops at an end of the value. Stop at the first step that holds one,
    or at a ``..`` step, so the filter names the deepest directory it
    can. Return an empty text when the first step stops it, which
    narrows nothing.
    """
    stops = UNDER_REFUSED | {",", "^", "$"}
    steps: list[str] = []
    for step in path.split("/"):
        if not stops.isdisjoint(step) or step == "..":
            break
        steps.append(step)
    return "/".join(steps)


def rooted(path: Path) -> str:
    """Return *path* as a text that starts with a slash, the default base."""
    whole = path.as_posix()
    return whole if whole.startswith("/") else f"/{whole}"


def _under_test(directories: Sequence[str]) -> Callable[[str], bool] | None:
    """Return the test that a shown path is at or under one of *directories*.

    Compare whole steps of the path, so ``src/ish`` keeps ``/src/ish/x.py``
    and drops ``/src/ishmael/x.py``. The test compares the start of the
    path with each directory, so no value can make it search. A path
    equal to a directory passes too, so a value can name one file.
    Return None when nothing narrows: no directory, or the root.
    """
    if not directories or "" in directories:
        return None
    whole = frozenset(nfc(f"/{directory}") for directory in directories)
    below = tuple(nfc(f"/{directory}/") for directory in directories)

    def inside(shown: str) -> bool:
        path = nfc(shown)
        return path.startswith(below) or path in whole

    return inside


def under_reaches(value: str, shown: Iterable[str]) -> bool:
    """Return True when a path of a tree can pass ``under`` of *value*.

    *shown* is the path of the top of the tree, and of each named place in it, as
    ``under`` compares a path. A caller asks before it lists a tree, because a
    listing can cost a request to a server.
    """
    directories = parse_under(value)
    inside = _under_test(directories)
    if inside is None:
        return True
    tops = [nfc(top) for top in shown]
    named = [nfc(f"/{directory}") for directory in directories]
    return any(
        inside(top) or name.startswith(f"{top}/") for top in tops for name in named
    )


def build_result_filter(
    filters: Filters,
    categorize: Categorizer | None = None,
    resolve: LanguageResolver | None = None,
    shown: Callable[[Path], str] | None = None,
    labels_of: Callable[[Path], frozenset[str]] | None = None,
    hidden: Sequence[str] = (),
) -> ResultFilter:
    """Build the result filter, or None when nothing narrows the view.

    These narrow what a search returns. They must never reach the index,
    because a filter that decided what to index would make the next run
    prune everything it excluded.

    Resolve each language name with *resolve*, so ``lang:c`` matches the
    chunks the C++ parser stamped. Without it a spelling stands for
    itself, which is all a caller with no registry can know.

    Keep a chunk for ``under`` when the path that *shown* gives for it
    is at or under one of the directories that ``parse_under()`` reads.
    That path starts with a slash, the top of its base, so a file of a
    tree on a server matches by its name, as a person sees it. Without
    *shown*, match the whole path.

    Ask *labels_of* for the labels of the file of a chunk, and
    ``label_test()`` whether they pass. A label filter narrows the
    results alone, so a change of a label needs no new index. Without
    *labels_of*, no file has a label.

    ``under`` and ``label`` read the path alone. With one of them, return
    a ``FileFilter``, so a store can ask once for each file.
    """
    languages = frozenset((resolve or as_typed)(name) for name in filters.lang)
    types = frozenset(filters.type)
    hide = frozenset() if types else frozenset(hidden)
    sort_into = categorize or category_of
    path_of = shown or rooted
    labels_pass = label_test(filters.label)
    inside = _under_test(parse_under(filters.under))

    if not languages and not types and inside is None and not labels_pass and not hide:
        return None

    @lru_cache(maxsize=PATHS_KEPT)
    def in_view(path: Path) -> bool:
        if labels_pass is not None:
            held = labels_of(path) if labels_of is not None else frozenset()
            if not labels_pass(held):
                return False
        return inside is None or inside(path_of(path))

    def keep(chunk: Chunk) -> bool:
        if languages and chunk.language not in languages:
            return False
        if types and sort_into(chunk) not in types:
            return False
        if hide and sort_into(chunk) in hide:
            return False
        return in_view(chunk.path)

    if inside is None and labels_pass is None:
        return keep
    return FileFilter(keep, in_view)

"""Narrow what a search returns, without touching what is indexed.

A query-scope filter must never reach the index. One that decided what
to index would make the next refresh prune everything it excluded, so
``ish --lang markdown`` would silently delete every Python chunk. The
filters here are applied to results only, before the limit, so a
filtered search still returns a full page.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ish.application.categories import Categorizer, category_of
from ish.application.languages import LanguageResolver, as_typed, unique
from ish.application.ports.vector_store import ResultFilter
from ish.domain.chunk import Chunk

# The keys of a filter written inside the query itself, as `lang:cpp`
# or `type:doc`. A front end that reads a filter word as the person
# types it takes the keys from here.
FILTER_KEYS = ("lang", "under", "type", "label")
_INLINE_FILTER = re.compile(rf"(?:^|\s)({'|'.join(FILTER_KEYS)}):(\S+)")


@dataclass(frozen=True, slots=True)
class Filters:
    """Say which results to show, without saying what to index.

    Group the narrowing options together so that adding one does not
    widen the signature of every interface that carries them.
    """

    lang: tuple[str, ...] = ()
    under: str = ""
    type: tuple[str, ...] = ()
    # Each group is labels joined by commas. A chunk passes a group with
    # any of its labels, and it must pass every group.
    label: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Tidy every name, and keep each one once.

        Hold the language as the reader spelled it, so the header shows
        what they typed. Which language a spelling means is known only
        to the registry, so ``build_result_filter()`` resolves it there.
        """
        object.__setattr__(self, "lang", unique(as_typed(name) for name in self.lang))
        object.__setattr__(self, "type", unique(as_typed(name) for name in self.type))
        groups = (",".join(_words(group)) for group in self.label)
        object.__setattr__(self, "label", unique(group for group in groups if group))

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
            parts.append(f"label: {' and '.join(self.label)}")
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


def _words(group: str) -> tuple[str, ...]:
    """Return each word of *group*, a list joined by commas, once."""
    return unique(word.strip() for word in group.split(",") if word.strip())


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

    Match ``under`` against the path *shown* gives for a chunk, so a
    pattern names a file of a tree on a server as a person sees it.
    Without it, match the path as it is.

    Ask *labels_of* for the labels of the file of a chunk. A label
    filter narrows the results alone, so a change of a label needs no
    new index. Without *labels_of*, no file has a label.
    """
    languages = frozenset((resolve or as_typed)(name) for name in filters.lang)
    types = frozenset(filters.type)
    hide = frozenset() if types else frozenset(hidden)
    sort_into = categorize or category_of
    path_of = shown or Path.as_posix
    groups = [frozenset(_words(group)) for group in filters.label]
    try:
        pattern = re.compile(filters.under) if filters.under else None
    except re.error as exc:
        raise ValueError(
            f"The 'under' option has an invalid regular expression "
            f"{filters.under!r}: {exc}"
        ) from exc

    if not languages and not types and pattern is None and not groups and not hide:
        return None

    def keep(chunk: Chunk) -> bool:
        if languages and chunk.language not in languages:
            return False
        if types and sort_into(chunk) not in types:
            return False
        if hide and sort_into(chunk) in hide:
            return False
        if groups:
            held = labels_of(chunk.path) if labels_of is not None else frozenset()
            if not all(group & held for group in groups):
                return False
        return pattern is None or bool(pattern.search(path_of(chunk.path)))

    return keep

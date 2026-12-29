"""What a front end says when a search finds nothing, and what helps.

An empty list says nothing by itself. A person cannot tell a query with
no match from a filter word that is wrong or half typed. Each front end
asks here, so each gives the same reason and the same next step. The text
of a tree with no index comes from ``Ish.no_index()``, and not from here.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ish.application.filters import FILTER_KEYS, Filters, parse_query

# What a person calls the value of a filter that takes a name of a list. The
# list for ``under`` holds only the top folders, so it cannot refuse a value.
_NAMED = {"lang": "language", "type": "type", "label": "label"}

# Returns each value that a filter key such as ``lang:`` takes, or nothing when
# nobody can tell, such as for a server that does not answer.
Offered = Callable[[str], Sequence[str]]


@dataclass(frozen=True, slots=True)
class Nothing:
    """Why a list is empty, and the next step, which is empty when none helps."""

    text: str
    step: str = ""


def typing_filter(query: str, offered: Offered) -> bool:
    """Return True while the last word of *query* is a filter word half typed.

    A search of that word finds nothing or the wrong thing. A front end that
    searches while a person types keeps the results it shows until then. A
    folder is whole with or without the slashes at its ends, as in ``under``.
    """
    if not query or query[-1].isspace():
        return False
    key, colon, value = query.split()[-1].partition(":")
    if not colon or key not in FILTER_KEYS:
        return False
    typed = value.rpartition(",")[2].casefold()
    if not typed:
        return True
    typed = typed.strip("/")
    names = [name.casefold().strip("/") for name in offered(f"{key}:")]
    return typed not in names and any(name.startswith(typed) for name in names)


def nothing_found(
    query: str, offered: Offered, beside: Filters | None = None
) -> Nothing:
    """Return why a search of *query* found nothing, and what helps.

    *beside* holds the filters that a front end sent apart from the query, such
    as the type of a list of tests. A filter of the query wins over one of them,
    as in the search. A person removes a filter only where the query shows it, so
    for another the step is a new search.
    """
    words, typed = parse_query(query)
    beside = beside or Filters()
    used = typed.or_else(beside)
    for key, given in (
        ("lang", used.lang),
        ("type", used.type),
        ("label", _names(used.label)),
    ):
        names = {name.casefold() for name in offered(f"{key}:")} if given else set()
        for value in given:
            if names and value.casefold() not in names:
                shown = value in _names(getattr(typed, key))
                return Nothing(
                    f"No {_NAMED[key]} has the name {value}.",
                    f"Press Tab after {key}: to see the names."
                    if shown
                    else f"Start a search without {key}:{value}.",
                )
    if not used:
        return Nothing(f"No results for {words}." if words else "No results.")
    narrowed = used.words()
    said = f"No results for {words} with {narrowed}." if words else ""
    return Nothing(said or f"Nothing passes {narrowed}.", _way_out(typed, beside))


def _names(values: Sequence[str]) -> list[str]:
    """Return each name in *values*, where a label group holds several."""
    return [each for value in values for each in value.split(",")]


def _way_out(typed: Filters, beside: Filters) -> str:
    """Return how to search with none of the filters of *typed* and *beside*."""
    hidden = Filters(
        lang=() if typed.lang else beside.lang,
        under="" if typed.under else beside.under,
        type=() if typed.type else beside.type,
        label=tuple(each for each in beside.label if each not in typed.label),
    )
    if not hidden:
        # A filter that the query replaces is in use again once the word is gone.
        rest = f"with {beside.words()}" if beside else "all"
        return f"Remove {typed.words()} to search {rest}."
    if not typed:
        return f"Start a search without {hidden.words()}."
    return f"Remove {typed.words()}, or start a search without {hidden.words()}."

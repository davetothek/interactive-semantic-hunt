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

# What a list of every chunk says when the index holds none.
EMPTY_INDEX = "The index holds no chunk yet."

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
    searches while a person types keeps the results it shows until then.
    """
    if not query or query[-1].isspace():
        return False
    key, colon, value = query.split()[-1].partition(":")
    if not colon or key not in FILTER_KEYS:
        return False
    typed = value.rpartition(",")[2].casefold()
    if not typed:
        return True
    names = [name.casefold() for name in offered(f"{key}:")]
    return typed not in names and any(name.startswith(typed) for name in names)


def nothing_found(query: str, offered: Offered) -> Nothing:
    """Return why a search of *query* found nothing, and what helps."""
    words, filters = parse_query(query)
    for key, given in (
        ("lang", filters.lang),
        ("type", filters.type),
        ("label", [each for group in filters.label for each in group.split(",")]),
    ):
        names = {name.casefold() for name in offered(f"{key}:")} if given else set()
        for value in given:
            if names and value.casefold() not in names:
                return Nothing(
                    f"No {_NAMED[key]} has the name {value}.",
                    f"Press Tab after {key}: to see the names.",
                )
    if not filters:
        return Nothing(f"No results for {words}." if words else "No results.")
    narrowed = filters.words()
    said = f"No results for {words} with {narrowed}." if words else ""
    return Nothing(
        said or f"Nothing passes {narrowed}.", f"Remove {narrowed} to search all."
    )


def why_empty(query: str, used: Filters, offered: Offered) -> Nothing:
    """Return why the list of *query* is empty, with *used*, every filter it has.

    The settings can hold filters that the query does not. The reason names
    them too. A person removes only a filter that the query holds, so with none
    there is no next step.
    """
    words, typed = parse_query(query)
    whole = f"{words} {used.words()}".strip()
    if not whole:
        return Nothing(EMPTY_INDEX)
    why = nothing_found(whole, offered)
    return why if typed else Nothing(why.text)

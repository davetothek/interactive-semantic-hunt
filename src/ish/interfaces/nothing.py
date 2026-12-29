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
    searches while a person types asks ``to_search()`` what to do then.

    A folder needs no slash at its end. A folder above an offered one is whole
    too, because the list for ``under`` can hold the lower one alone.
    """
    if not query or query[-1].isspace():
        return False
    key, colon, value = query.split()[-1].partition(":")
    if not colon or key not in FILTER_KEYS:
        return False
    typed = value.rpartition(",")[2].casefold()
    names = [name.casefold() for name in offered(f"{key}:")] if typed else []
    if key == "under":
        typed = typed.strip("/")
        names = [name.strip("/") for name in names]
        if any(name.startswith(f"{typed}/") for name in names):
            return False
    if not typed:
        return True
    return typed not in names and any(name.startswith(typed) for name in names)


def to_search(query: str, shown: str | None, offered: Offered) -> str | None:
    """Return the query to search for while a person types *query*.

    Return None when the screen holds the right results. *shown* is the query
    that they answer, or None while no answer shows.

    A filter word half typed is no search. The answer of the words before it
    stays, and so does the one of an earlier form of that word, such as ``typ``.
    A key can end the search of those words before its answer shows. The screen
    then answers another query, so return the words before the filter word.
    """
    if not typing_filter(query, offered):
        return query
    *before, last = query.split()
    key, _colon, value = last.partition(":")
    if shown is None:
        # A part of a value can be wrong, and the reason then says so.
        return query if value else " ".join(before)
    seen = shown.split()
    earlier = seen[-1].partition(":")[0] if seen else ""
    if seen == before or (seen[:-1] == before and key.startswith(earlier)):
        return None
    return " ".join(before)


def nothing_found(query: str, offered: Offered) -> Nothing:
    """Return why a search of *query* found nothing, and what helps."""
    words, filters = parse_query(query)
    return _why(words, filters, Filters(), offered)


def why_empty(query: str, configured: Filters, offered: Offered) -> Nothing:
    """Return why the list of *query* is empty, and what helps.

    *configured* holds the filters of the settings, which apply to each query.
    The reason names them too. A person can remove or finish only a filter that
    the query holds, so the step names no other one.
    """
    words, typed = parse_query(query)
    if not words and not typed and not configured:
        return Nothing(EMPTY_INDEX)
    return _why(words, typed, configured, offered)


def _why(words: str, typed: Filters, configured: Filters, offered: Offered) -> Nothing:
    """Return why *words* find nothing under the filters *typed* and *configured*."""
    used = typed.or_else(configured)
    own = _values(typed)
    for key, given in _values(used).items():
        names = {name.casefold() for name in offered(f"{key}:")} if given else set()
        for value in given:
            if names and value.casefold() not in names:
                return Nothing(
                    f"No {_NAMED[key]} has the name {value}.",
                    f"Press Tab after {key}: to see the names."
                    if value in own[key]
                    else "",
                )
    if not used:
        return Nothing(f"No results for {words}." if words else "No results.")
    narrowed = used.words()
    said = f"No results for {words} with {narrowed}." if words else ""
    said = said or f"Nothing passes {narrowed}."
    if used == configured:
        # The query holds no filter that changes what the search reads.
        return Nothing(said)
    # A filter of the settings stays, so the search still does not read all.
    reads = "more" if configured else "all"
    return Nothing(said, f"Remove {typed.words()} to search {reads}.")


def _values(filters: Filters) -> dict[str, list[str]]:
    """Return each value of *filters* that takes a name of a list, by its key."""
    return {
        "lang": list(filters.lang),
        "type": list(filters.type),
        "label": [each for group in filters.label for each in group.split(",")],
    }

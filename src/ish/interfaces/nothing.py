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
    why, wrong = _why(words, typed.or_else(beside), offered)
    if wrong is None:
        return Nothing(why, _way_out(typed, beside) if typed or beside else "")
    key, name = wrong
    if name in _values(typed)[key]:
        return Nothing(why, _see_names(key))
    return Nothing(why, f"Start a search without {key}:{name}.")


def why_empty(query: str, configured: Filters, offered: Offered) -> Nothing:
    """Return why the list of *query* is empty, and what helps.

    *configured* holds the filters of the settings, which apply to each query.
    The reason names them too. A person can remove or finish only a filter that
    the query holds, so the step names no other one.
    """
    words, typed = parse_query(query)
    used = typed.or_else(configured)
    if not words and not used:
        return Nothing(EMPTY_INDEX)
    why, wrong = _why(words, used, offered)
    if wrong is not None:
        key, name = wrong
        return Nothing(why, _see_names(key) if name in _values(typed)[key] else "")
    if used == configured:
        # The query holds no filter that changes what the search reads.
        return Nothing(why)
    # A filter of the settings stays, so the search still does not read all.
    reads = "more" if configured else "all"
    return Nothing(why, f"Remove {typed.words()} to search {reads}.")


def _why(
    words: str, used: Filters, offered: Offered
) -> tuple[str, tuple[str, str] | None]:
    """Return why *words* find nothing under *used*, and a name that is wrong.

    The name comes with its key. It is None when each name is a known one.
    """
    for key, given in _values(used).items():
        names = {name.casefold() for name in offered(f"{key}:")} if given else set()
        for value in given:
            if names and value.casefold() not in names:
                return f"No {_NAMED[key]} has the name {value}.", (key, value)
    if not used:
        return f"No results for {words}." if words else "No results.", None
    narrowed = used.words()
    if not words:
        return f"Nothing passes {narrowed}.", None
    return f"No results for {words} with {narrowed}.", None


def _see_names(key: str) -> str:
    """Return how to see the names that the filter *key* takes."""
    return f"Press Tab after {key}: to see the names."


def _values(filters: Filters) -> dict[str, list[str]]:
    """Return each value of *filters* that takes a name of a list, by its key."""
    return {
        "lang": list(filters.lang),
        "type": list(filters.type),
        "label": [each for group in filters.label for each in group.split(",")],
    }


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

"""What a label is, and what a label filter asks of the labels of a file.

A filter holds groups, and a group holds labels joined by commas. A ``-``
before a label leaves out each file with that label. A label starts with a
letter, a digit, or ``_``, so a ``-`` is never a part of its name.
"""

import re
from collections.abc import Callable, Iterable, Sequence

# What stands before a label that a filter leaves out.
EXCEPT = "-"

# A label is one word that a query can name after a colon and between commas.
_LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def is_label(text: str) -> bool:
    """Return True when *text* can be the label of a file, for the ``label`` filter."""
    return _LABEL.fullmatch(text) is not None


def label_of(word: str) -> str:
    """Return the label that *word* of a group names, without the ``-``."""
    return word.removeprefix(EXCEPT).strip()


def label_words(group: str) -> tuple[str, ...]:
    """Return each word of *group*, a list joined by commas, once.

    A word that names no label, such as a lone ``-``, is half typed. Leave it
    out, so it narrows nothing.
    """
    found: dict[str, None] = {}
    for word in map(str.strip, group.split(",")):
        label = label_of(word)
        if label:
            found[f"{EXCEPT}{label}" if word.startswith(EXCEPT) else label] = None
    return tuple(found)


def label_groups(groups: Iterable[str]) -> tuple[str, ...]:
    """Return each of *groups* with its ``label_words()`` alone, once.

    A group that names no label narrows nothing, so leave it out.
    """
    tidied = (",".join(label_words(group)) for group in groups)
    return tuple(dict.fromkeys(group for group in tidied if group))


def leaves_out(groups: Iterable[str]) -> bool:
    """Return True when *groups* name a label with a ``-``."""
    return any(
        word.startswith(EXCEPT) for group in groups for word in label_words(group)
    )


def label_test(groups: Sequence[str]) -> Callable[[frozenset[str]], bool] | None:
    """Return the test that the labels of a file pass *groups*, or None for no label.

    A file passes a group when it holds one of the plain labels of the group, or
    the group has none, and it holds no label with a ``-``. It must pass every
    group. So a file with no label passes a group that only leaves labels out.
    """
    words = [label_words(group) for group in groups]
    wanted = [
        frozenset(word for word in group if not word.startswith(EXCEPT))
        for group in words
    ]
    wanted = [group for group in wanted if group]
    # A label that one group leaves out fails the file, whatever the others say.
    unwanted = frozenset(
        label_of(word) for group in words for word in group if word.startswith(EXCEPT)
    )
    if not wanted and not unwanted:
        return None

    def passes(held: frozenset[str]) -> bool:
        return unwanted.isdisjoint(held) and all(group & held for group in wanted)

    return passes

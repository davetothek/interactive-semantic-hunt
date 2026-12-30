"""Give each page of a wiki a path, from its title and those above it.

``Install guide/Flash the board (12347).md`` is page 12347 below the page
"Install guide". The number is always there. So two equal titles give two
paths, a new page changes no other path, and a path alone names its page.

A title can hold any character. Two folders whose cleaned titles are equal
are one folder. That does no harm, because each file has its number.
"""

import re
from collections.abc import Sequence
from typing import NamedTuple

from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree
from ish.domain.text import storable

SUFFIX = ".md"

_NO_TITLE = "no title"
# What takes no width, or turns the direction of the text around it.
_UNSEEN = re.compile("[\xad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
# What divides a path on some system, and each control character.
_DIVIDERS = re.compile(r"[/\\:\x00-\x1f\x7f-\x9f]+")
_NUMBER = re.compile(rf" \(([1-9][0-9]*)\){re.escape(SUFFIX)}\Z")


class Parent(NamedTuple):
    """A page above another one."""

    number: str
    title: str


class PathError(Exception):
    """A page has no path. The text says why, and starts with the page."""


class Outside(PathError):
    """A page is not in the tree."""


def above_of(tree: Tree, number: str, parents: Sequence[Parent]) -> Sequence[Parent]:
    """Return the pages of *parents* whose titles are folders of page *number*.

    *parents* are the pages above it, from the top of its space. The root of
    a tree of pages is no folder, because the name of the source stands for
    it. It is a file at the top. A tree of a space has the whole chain.

    Raise ``Outside`` for a page that is not below the root, and ``PathError``
    for a page above itself and for one with too many pages above it.
    """
    chain = [parent.number for parent in parents]
    if len(chain) > limits.DEPTH:
        raise too_deep(number)
    if len({*chain, number}) <= len(chain):
        raise PathError(f"page {number} has a page above itself")
    if not tree.root:
        return parents
    if number == tree.root:
        return ()
    if tree.root in chain:
        return parents[chain.index(tree.root) + 1 :]
    raise Outside(f"page {number} is not below page {tree.root}")


def too_deep(number: str) -> PathError:
    """Return the error of a page with too many pages above it."""
    return PathError(
        f"page {number} has more than {limits.DEPTH} pages above it, the most "
        f"that ish reads"
    )


def joined(number: str, title: str, above: Sequence[Parent]) -> str:
    """Return the path of page *number* below the pages *above*. Clean no title."""
    folders = [parent.title or f"{_NO_TITLE} ({parent.number})" for parent in above]
    return "/".join([*folders, f"{title or _NO_TITLE} ({number}){SUFFIX}"])


def path_of(tree: Tree, number: str, title: str, parents: Sequence[Parent]) -> str:
    """Return the path in *tree* of page *number*. Raise as ``above_of()`` does."""
    above = [
        Parent(parent.number, cleaned(parent.title))
        for parent in above_of(tree, number, parents)
    ]
    return joined(number, cleaned(title), above)


def number_in(path: str) -> str:
    """Return the number of the page that *path* names, or "" for none."""
    found = _NUMBER.search(path)
    return found[1] if found else ""


def title_in(path: str) -> str:
    """Return the title of the page that *path* names, as the path shows it."""
    return _NUMBER.sub("", path.rpartition("/")[2])


def cleaned(title: str) -> str:
    """Return *title* as one name of a path, or "" when it leaves nothing."""
    text = " ".join(_UNSEEN.sub("", storable(title)).split())
    text = _DIVIDERS.sub("-", text).lstrip(". ")
    return text[: limits.NAME_CHARS].rstrip()

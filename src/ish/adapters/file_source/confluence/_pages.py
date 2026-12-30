"""Hold the pages of a tree of a wiki by number, and give each one its path.

A page holds the number of the page above it, not its title. So a new title
of one page moves each page below it, with no request for any of them.
"""

import re
import sys
from collections.abc import Mapping
from dataclasses import replace
from typing import NamedTuple

from ish.adapters.file_source._requests import TooLarge, megabytes
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._api import Reply
from ish.adapters.file_source.confluence._paths import (
    Outside,
    Parent,
    above_of,
    cleaned,
    joined,
    too_deep,
)
from ish.adapters.file_source.confluence._storage import CONVERTER
from ish.domain.stamp import FileStamp

# A page, by its number and its version.
Edition = tuple[str, int]

# The number of a page and its version, as ``stamp_of()`` writes them.
_VERSION = re.compile(r"([1-9][0-9]*)\.([0-9]+)")
_WITHOUT_TEXT = " without text"


def stamp_of(number: str, version: int) -> FileStamp:
    """Return the stamp of page *number* at *version*.

    The text of a page depends on these two and on the converter alone. The
    title of a page above it changes its path, not its text.
    """
    return FileStamp(version, CONVERTER, f"{number}.{version}")


def edition_of(stamp: FileStamp | None) -> Edition | None:
    """Return the page and the version that *stamp* names, or None for none."""
    found = _VERSION.fullmatch(stamp.version) if stamp is not None else None
    return (found[1], int(found[2])) if found else None


def stamp_without_text(stamp: FileStamp) -> FileStamp:
    """Return the stamp of a page that gives no text at the version of *stamp*.

    It differs from *stamp*, so a run reads the page again when it has a text.
    It names no edition, so no request asks for it.
    """
    return replace(stamp, version=f"{stamp.version}{_WITHOUT_TEXT}")


def is_without_text(stamp: FileStamp | None) -> bool:
    """Return True for a stamp that ``stamp_without_text()`` made."""
    return stamp is not None and stamp.version.endswith(_WITHOUT_TEXT)


def version_of(page: Reply) -> int:
    """Return the version of *page*."""
    return page.inner("version").count("number")


def parents_of(page: Reply) -> tuple[Parent, ...]:
    """Return each page above *page*, from the top of its space."""
    return tuple(
        Parent(above.number(), above.title()) for above in page.each("ancestors")
    )


def is_in(tree: Tree, page: Reply) -> bool:
    """Return True when *page* is a page of *tree* now.

    *page* holds its space and the pages above it. Raise ``PathError`` for a
    page that no tree can hold.
    """
    if page.text("type") != "page" or page.text("status") != "current":
        return False
    try:
        above_of(tree, page.number(), parents_of(page))
    except Outside:
        return False
    space = page.inner("space").text("key")
    return bool(tree.root) or space.casefold() == tree.space.casefold()


class Page(NamedTuple):
    """One page.

    Attributes:
        version: Its version. None for a page above another one that the
            wiki does not list. Such a page is a folder and no file.
        title: Its title as a path shows it.
        parent: The number of the page above it, or "" at the top.
    """

    version: int | None
    title: str
    parent: str


class Pages:
    """The pages of one tree. ``held`` gives each one by its number."""

    def __init__(self, tree: Tree) -> None:
        self.held: dict[str, Page] = {}
        self._tree = tree
        # How many pages the wiki lists.
        self._count = 0
        # The bytes that the titles take in memory.
        self._size = 0
        # The listing, until a page changes.
        self._listing: Mapping[str, FileStamp] | None = None

    def __contains__(self, number: str) -> bool:
        """Return True when *number* is a page that the wiki lists."""
        page = self.held.get(number)
        return page is not None and page.version is not None

    def __len__(self) -> int:
        return self._count

    def numbers(self) -> list[str]:
        """Return the number of each page that the wiki lists, in its order."""
        return [n for n, page in self.held.items() if page.version is not None]

    def copy(self) -> "Pages":
        """Return the same pages, which a change of these does not change."""
        made = Pages(self._tree)
        made.held = dict(self.held)
        made._count, made._size = self._count, self._size
        made._listing = self._listing
        return made

    def add(self, page: Reply) -> bool:
        """Take *page* as the wiki gives it. Return True when it differs.

        The answer gives the title of each page above it too. That title can
        be older than the one a page gives of itself, so take it only for a
        page that the wiki does not list. Raise ``PathError`` for a page with
        no place in the tree, and ``TooLarge`` for more than ish lists.
        """
        number, version = page.number(), version_of(page)
        parent = ""
        for above in above_of(self._tree, number, parents_of(page)):
            if above.number not in self:
                self.put(above.number, Page(None, cleaned(above.title), parent))
            parent = above.number
        return self.put(number, Page(version, cleaned(page.title()), parent))

    def put(self, number: str, page: Page) -> bool:
        """Hold *page* as page *number*. Return True when it differs."""
        before = self.held.get(number)
        if page == before:
            return False
        if before is None:
            self._size += sys.getsizeof(page.title)
            self._check(len(self.held) + 1, self._size)
        self._count += (page.version is not None) - (number in self)
        self.held[number] = page
        self._listing = None
        return True

    def listing(self) -> Mapping[str, FileStamp]:
        """Return the path and the stamp of each page that the wiki lists.

        Raise ``PathError`` for a page with more pages above it than ish
        reads, as two pages above each other have. Raise ``TooLarge`` for
        paths that take more memory than ish gives them.
        """
        if self._listing is None:
            listed: dict[str, FileStamp] = {}
            size = 0
            for number, page in self.held.items():
                if page.version is not None:
                    path = joined(number, page.title, self._above(number, page))
                    listed[path] = stamp_of(number, page.version)
                    size += sys.getsizeof(path)
                    self._check(len(listed), size)
            self._listing = listed
        return self._listing

    def _above(self, number: str, page: Page) -> list[Parent]:
        """Return the pages above *page*, from the top."""
        above: list[Parent] = []
        while page.parent:
            if len(above) == limits.DEPTH:
                raise too_deep(number)
            parent = page.parent
            page = self.held[parent]
            above.append(Parent(parent, page.title))
        return above[::-1]

    def _check(self, count: int, size: int) -> None:
        """Raise ``TooLarge`` for more pages or longer paths than ish lists.

        Each path holds the title of its page, so *size* can be the one of
        the titles alone.
        """
        if count > limits.PAGES:
            raise TooLarge(
                f"{self._tree.site} lists more than {limits.PAGES:,} pages, the most "
                f"that ish lists"
            )
        if size > limits.PATH_BYTES:
            raise TooLarge(
                f"{self._tree.site} lists pages whose paths take more than "
                f"{megabytes(limits.PATH_BYTES)}, the most that ish lists"
            )

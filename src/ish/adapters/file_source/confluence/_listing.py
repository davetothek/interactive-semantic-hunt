"""List every page of a tree of a wiki, or fail.

The index drops each page that a listing leaves out. The search of a wiki
gives a list in parts, and a page that somebody saves or moves meanwhile
can fall between two of them. So count the pages, and compare the count with
the one that each part gives.

ish asks for the next part by the number of the pages that it has. It never
follows an address that the server gives, so the token stays at one site.
"""

import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import quote

from ish.adapters.file_source._requests import Answered, TooLarge, megabytes
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._api import Reply
from ish.adapters.file_source.confluence._paths import Parent, PathError, path_of
from ish.adapters.file_source.confluence._storage import CONVERTER
from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp

Get = Callable[..., Reply]
"""Ask the wiki for a place, with a query. See ``Wiki.get()``."""


def stamp_of(number: str, version: int) -> FileStamp:
    """Return the stamp of page *number* at *version*.

    The text of a page depends on these two and on the converter alone. The
    title of a page above it changes its path, not its text.
    """
    return FileStamp(version, CONVERTER, f"{number}.{version}")


def parents_of(page: Reply) -> tuple[Parent, ...]:
    """Return each page above *page*, from the top of its space."""
    return tuple(
        Parent(above.number(), above.title()) for above in page.each("ancestors")
    )


@dataclass(slots=True)
class _Round:
    """One reading of the whole list.

    Attributes:
        pages: The path and the stamp of each page, by its number.
        totals: Each count of the pages that a part of the list gave.
    """

    pages: dict[str, tuple[str, FileStamp]] = field(default_factory=dict)
    totals: set[int] = field(default_factory=set)

    def is_whole(self) -> bool:
        """Return True when the count stood still and is the number of pages."""
        return self.totals == {len(self.pages)}

    def repeats(self, before: "_Round") -> bool:
        """Return True when *before* gave the same pages and one same count.

        The wrong count is then the way of the server, such as for a page
        that it shows to nobody.
        """
        return (
            len(self.totals) == 1
            and self.totals == before.totals
            and self.pages.keys() == before.pages.keys()
        )


def list_pages(
    get: Get, tree: Tree, clock: Callable[[], float]
) -> Mapping[str, FileStamp]:
    """Return the path and the stamp of each page of *tree*.

    Read the list again when the count differs from the pages. Raise
    ``FileSourceError`` when the second list is not whole either.
    """
    end = clock() + limits.LISTING_SECONDS
    listed = _round(get, tree, clock, end)
    if not listed.is_whole():
        first, listed = listed, _round(get, tree, clock, end)
        if not (listed.is_whole() or listed.repeats(first)):
            counts = " or ".join(str(total) for total in sorted(listed.totals))
            raise FileSourceError(
                f"{tree.site} listed {len(listed.pages)} pages and counts {counts}. "
                f"ish needs the whole list, so it keeps the pages that the index has."
            )
    has_top = tree.root in listed.pages if tree.root else bool(listed.pages)
    if not has_top:
        _ask_for_the_top(get, tree)
    return dict(listed.pages.values())


def _round(get: Get, tree: Tree, clock: Callable[[], float], end: float) -> _Round:
    """Read the whole list once. Raise ``FileSourceError`` for one damaged page."""
    if tree.root:
        query = f"(ancestor = {tree.root} or id = {tree.root}) and type = page"
    else:
        query = f'space = "{tree.space}" and type = page'
    listed = _Round()
    start = size = 0
    while True:
        if clock() > end:
            hours = limits.LISTING_SECONDS / 3600
            raise FileSourceError(
                f"The list of {tree.site} took more than {hours:g} hours, the most "
                f"it may take"
            )
        part = get(
            "content/search",
            cql=query,
            expand="version,ancestors",
            limit=limits.PART,
            start=start,
        )
        listed.totals.add(part.count("totalSize"))
        pages = part.each("results")
        known = len(listed.pages)
        for page in pages:
            number, version = page.number(), page.inner("version").count("number")
            try:
                path = path_of(tree, number, page.title(), parents_of(page))
            except PathError as exc:
                raise FileSourceError(
                    f"{tree.site} sent a list that ish cannot use: {exc}"
                ) from None
            listed.pages[number] = path, stamp_of(number, version)
            size += sys.getsizeof(path)
        _check_size(tree, len(listed.pages), size)
        if "next" not in part.inner("_links"):
            return listed
        if len(listed.pages) == known:
            raise FileSourceError(
                f"{tree.site} names a next part of its list, and sent no new page"
            )
        start += len(pages)


def _check_size(tree: Tree, count: int, size: int) -> None:
    """Raise ``TooLarge`` for more pages or longer paths than ish lists."""
    if count > limits.PAGES:
        raise TooLarge(
            f"{tree.site} lists more than {limits.PAGES:,} pages, the most that ish "
            f"lists"
        )
    if size > limits.PATH_BYTES:
        raise TooLarge(
            f"{tree.site} lists pages whose paths take more than "
            f"{megabytes(limits.PATH_BYTES)}, the most that ish lists"
        )


def _ask_for_the_top(get: Get, tree: Tree) -> None:
    """Ask for the top of *tree* by itself, because the search did not find it.

    The search gives an empty list for a page or a space that is not there,
    for one that the token may not read, and while the wiki builds its search
    index again. Return only for a space that has no page, which the wiki
    answers without that index.
    """
    if tree.root:
        top, missing = f"page {tree.root}", f"page {tree.root}, which is there"
        place, query = f"content/{tree.root}", {"expand": "version"}
    else:
        top, missing = f"space {tree.space}", f"the pages of the space {tree.space}"
        place = f"space/{quote(tree.space, safe='')}/content/page"
        query = {"limit": 1}
    try:
        reply = get(place, **query)
    except Answered as exc:
        if exc.status not in (403, 404):
            raise
        raise FileSourceError(
            f"{tree.site} has no {top} that the token of git can read. Look at the "
            f"{'number' if tree.root else 'space'} in the url, and at the rights of "
            f"the token."
        ) from None
    if tree.root or reply.each("results"):
        raise FileSourceError(
            f"The search of {tree.site} does not find {missing}. Its index is not "
            f"whole, so ish keeps the pages that its own index has."
        )

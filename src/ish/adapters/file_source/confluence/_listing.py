"""List every page of a tree of a wiki, or fail.

The index drops each page that a listing leaves out. The search of a wiki
gives a list in parts, and a page that somebody saves or moves meanwhile
can fall between two of them. So count the pages, and compare the count with
the one that each part gives.

A refresh asks for the listing every 30 seconds, and the whole list of a
large tree takes most of a minute. So ``Lister`` keeps the last list, and asks
one question: which pages did somebody save last? Each answer also counts the
pages of the tree. The count shows a page that is gone, or that came from
another place, which no page of the answer does.

ish asks for the next part by the number of the pages that it has. It never
follows an address that the server gives, so the token stays at one site.
"""

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from urllib.parse import quote

from ish.adapters.file_source._requests import Answered
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._api import Reply
from ish.adapters.file_source.confluence._kept import Kept, KeptFile
from ish.adapters.file_source.confluence._pages import Pages, is_in
from ish.adapters.file_source.confluence._paths import Outside, PathError
from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)

Get = Callable[..., Reply]
"""Ask the wiki for a place, with a query. See ``Wiki.get()``."""

QUIET_SECONDS = 120.0
"""How long after a question a listing gives the kept list with no request."""

AGAIN_SECONDS = 15 * 60.0
"""How long after a whole list ish reads the next one, when it needs one.

The same holds after a whole list that failed. Until then, a listing gives the
kept list with the changes that ish knows."""

WHOLE_SECONDS = 6 * 60 * 60.0
"""How old the last whole list can be.

A page that moved in the tree can change neither the count nor the time of
an edit. The same holds for a page that came while another one went."""


class Lister:
    """Give the listing of one tree, with as few requests as it can."""

    def __init__(
        self,
        get: Get,
        tree: Tree,
        *,
        file: KeptFile | None,
        clock: Callable[[], float],
        now: Callable[[], float],
    ) -> None:
        """List *tree* through *get*.

        *file* keeps the list. With None, each listing is a whole one. *clock*
        measures how long a list takes, and *now* is the time that another
        process can read too.
        """
        self._get = get
        self._tree = tree
        self._file = file
        self._clock = clock
        self._now = now

    def listing(self) -> Mapping[str, FileStamp]:
        """Return the path and the stamp of each page of the tree.

        Raise ``FileSourceError`` when the wiki does not answer, or gives no
        whole list. The next call after a question that failed asks again. After
        a whole list that failed, the next calls give the kept list and its
        changes for a while.
        """
        if self._file is None:
            return self._whole(None).pages.listing()
        kept = self._file.load()
        if kept is None:
            newer = self._whole(None)
        else:
            newer, due = self._known(kept)
            if due:
                try:
                    newer = self._whole(newer)
                except FileSourceError:
                    self._file.save(self._without_a_list(newer), kept)
                    raise
        if newer is not kept:
            self._file.save(newer, kept)
        return newer.pages.listing()

    def _without_a_list(self, known: Kept) -> Kept:
        """Return *known* after a whole list that failed just now.

        Put the last question before that list, so the next call asks one and
        gives its answer. A clock that somebody set back can leave a list that
        is still to come, so take the time of now for it.
        """
        now = int(self._now())
        return replace(
            known,
            total=None,
            listed=min(known.listed, now),
            asked=min(known.asked, now - QUIET_SECONDS),
            tried=now,
        )

    def _whole(self, before: Kept | None) -> Kept:
        """Return the whole list, as the wiki gives it now.

        *before* is the last list, which tells the pages that this one lacks.
        """
        pages, total = _whole_list(self._get, self._tree, self._clock)
        unfound = self._still_there(before, pages) if before else frozenset()
        with _usable(self._tree):
            # Make each path now, because two pages above each other have none.
            pages.listing()
        fresh = frozenset(
            number
            for number in pages.numbers()
            if before is None or pages.held[number].version != before.version(number)
        )
        now = self._now()
        return Kept(pages, total, int(now), now, unfound=unfound, fresh=fresh)

    def _still_there(self, before: Kept, pages: Pages) -> frozenset[str]:
        """Add the pages of *before* to *pages* that it lacks and the wiki has.

        The search reads an index of its own. While the wiki builds that
        index again, a list lacks pages that are there, and its count agrees.
        So a page leaves only when the wiki itself says that it is gone.

        When many pages are lost, ask for some of them, evenly over the list,
        and raise ``FileSourceError`` when one of these is still there. A page
        that the search did not give to the last list either is none of them.
        Ask for each such page alone. Return the number of each page added.
        """
        gone = [number for number in before.pages.numbers() if number not in pages]
        lost = [number for number in gone if number not in before.unfound]
        known = [number for number in gone if number in before.unfound]
        there: set[str] = set()
        for number in [*_some(lost, limits.LOST), *known]:
            page = self._page(number)
            if page is None:
                continue
            if len(lost) > limits.LOST and number not in before.unfound:
                raise FileSourceError(
                    f"The search of {self._tree.site} lacks {len(lost)} pages that it "
                    f"listed before, and page {number} is still there. Its index is "
                    f"not whole, so ish keeps the pages that its own index has."
                )
            with _usable(self._tree):
                pages.add(page)
            there.add(number)
        return frozenset(there)

    def _page(self, number: str) -> Reply | None:
        """Return page *number* when it is a page of the tree now, or None.

        Raise ``FileSourceError`` for an answer that does not tell.
        """
        try:
            page = self._get(f"content/{number}", expand="version,ancestors,space")
        except Answered as exc:
            if exc.status not in (403, 404):
                raise
            return None
        with _usable(self._tree):
            return page if is_in(self._tree, page) else None

    def _known(self, kept: Kept) -> tuple[Kept, bool]:
        """Return what ish knows of the tree, and True when it takes a whole list.

        That is *kept* with no request after a question of a moment ago, and
        with the answer to one question after that.
        """
        now = self._now()
        if max(kept.asked, kept.listed, kept.tried) - now > QUIET_SECONDS:
            return kept, True
        waits = now - max(kept.listed, kept.tried) < AGAIN_SECONDS
        # The call that failed gave no list. So this one gives what ish knows,
        # however long after that it comes.
        waits = waits or kept.asked < kept.tried
        if not waits and now - kept.listed >= WHOLE_SECONDS:
            return kept, True
        if now - kept.asked < QUIET_SECONDS:
            return kept, False
        if not waits and kept.total is None:
            return kept, True
        newer = self._changed(kept)
        return newer, not waits and newer.total is None

    def _changed(self, kept: Kept) -> Kept:
        """Ask for the pages that somebody saved last, and add them to *kept*.

        Look at each page of the answer, because the search index can add an
        older edit after a newer one. The changes are all there when the last
        page of the answer is one that ish knows, and when the wiki counts the
        known pages and the new ones. Otherwise the result has no total. It
        has none either when a known page is not in the tree by this answer.

        Somebody can save a page while ish reads a whole list, after the part
        with that page. So after such a list, ish knows only the pages that it
        gave with no new version. Somebody saved them before the list began.
        """
        part = self._get(
            "content/search",
            cql=f"{_query(self._tree)} order by lastmodified desc",
            expand="version,ancestors",
            limit=limits.NEWEST,
        )
        total = part.count("totalSize")
        pages, given = kept.pages.copy(), part.each("results")
        known = left = False
        with _usable(self._tree):
            for page in given:
                number = page.number()
                try:
                    known = not pages.add(page) and number not in kept.fresh
                except Outside:
                    left |= number in pages and number not in kept.unfound
        reaches = len(given) >= total or known
        new = len(pages) - len(kept.pages)
        fits = kept.total is not None and total == kept.total + new and not left
        try:
            pages.listing()
        except PathError:
            # A page moved below another one, and the answer lacks the move
            # of that one. So the two are above each other.
            pages, fits = kept.pages, False
        return replace(
            kept,
            pages=pages,
            total=total if reaches and fits else None,
            asked=self._now(),
            fresh=frozenset(),
        )


@dataclass(slots=True)
class _Round:
    """One reading of the whole list.

    Attributes:
        pages: Each page that the list gave.
        totals: Each count of the pages that a part of the list gave.
        outside: The number of each page that is not below the root. The
            search can give a page of the tree that it was in before.
    """

    pages: Pages
    totals: set[int] = field(default_factory=set)
    outside: set[str] = field(default_factory=set)

    def __len__(self) -> int:
        """Return how many pages the list gave."""
        return len(self.pages) + len(self.outside)

    def add(self, page: Reply) -> None:
        """Take *page*. Raise as ``Pages.add()`` does, but for a page outside."""
        try:
            self.pages.add(page)
        except Outside:
            if page.number() not in self.pages:
                self.outside.add(page.number())
        else:
            self.outside.discard(page.number())

    def is_whole(self) -> bool:
        """Return True when the count stood still and is the number of pages."""
        return self.totals == {len(self)}

    def repeats(self, before: "_Round") -> bool:
        """Return True when *before* gave the same pages and one same count.

        The wrong count is then the way of the server, such as for a page
        that it shows to nobody.
        """
        return (
            len(self.totals) == 1
            and self.totals == before.totals
            and set(self.pages.numbers()) == set(before.pages.numbers())
        )


def _whole_list(get: Get, tree: Tree, clock: Callable[[], float]) -> tuple[Pages, int]:
    """Return each page of *tree*, and how many the wiki counts.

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
                f"{tree.site} listed {len(listed)} pages and counts {counts}. "
                f"ish needs the whole list, so it keeps the pages that the index has."
            )
        if not listed.is_whole():
            _tell_the_gap(tree, listed)
    has_top = tree.root in listed.pages if tree.root else bool(listed.pages)
    if not has_top:
        _ask_for_the_top(get, tree)
    (total,) = listed.totals
    return listed.pages, total


def _tell_the_gap(tree: Tree, listed: _Round) -> None:
    """Log that the count of *listed* is wrong, and warn when it is far off."""
    (total,) = listed.totals
    far = abs(total - len(listed)) > limits.HIDDEN
    log.log(
        logging.WARNING if far else logging.INFO,
        "The search of %s counts %d pages and gives %d, two times. ish lists these "
        "%d. Either the token of git cannot read every page, or the search is not "
        "whole.",
        tree.site,
        total,
        len(listed),
        len(listed),
    )


def _some(numbers: Sequence[str], most: int) -> Sequence[str]:
    """Return *numbers*, or *most* of them: the first, the last, and some between."""
    if len(numbers) <= most:
        return numbers
    return [numbers[n * (len(numbers) - 1) // (most - 1)] for n in range(most)]


@contextmanager
def _usable(tree: Tree) -> Iterator[None]:
    """Raise ``FileSourceError`` for a page of the wiki that has no path."""
    try:
        yield
    except PathError as exc:
        raise FileSourceError(
            f"{tree.site} sent a list that ish cannot use: {exc}"
        ) from None


def _query(tree: Tree) -> str:
    """Return the query of each page of *tree*."""
    if tree.root:
        return f"(ancestor = {tree.root} or id = {tree.root}) and type = page"
    return f'space = "{tree.space}" and type = page'


def _round(get: Get, tree: Tree, clock: Callable[[], float], end: float) -> _Round:
    """Read the whole list once. Raise ``FileSourceError`` for one damaged page."""
    listed = _Round(Pages(tree))
    start = 0
    while True:
        if clock() > end:
            hours = limits.LISTING_SECONDS / 3600
            raise FileSourceError(
                f"The list of {tree.site} took more than {hours:g} hours, the most "
                f"it may take"
            )
        part = get(
            "content/search",
            cql=_query(tree),
            expand="version,ancestors",
            limit=limits.PART,
            start=start,
        )
        listed.totals.add(part.count("totalSize"))
        pages = part.each("results")
        known = len(listed)
        with _usable(tree):
            for page in pages:
                listed.add(page)
        if len(listed.outside) > limits.OUTSIDE:
            raise FileSourceError(
                f"The search of {tree.site} gives more than {limits.OUTSIDE} pages "
                f"that are not below page {tree.root}. ish keeps the pages that its "
                f"own index has."
            )
        if "next" not in part.inner("_links"):
            return listed
        if len(listed) == known:
            raise FileSourceError(
                f"{tree.site} names a next part of its list, and sent no new page"
            )
        start += len(pages)


def top_of(get: Get, tree: Tree) -> Reply:
    """Return the top of *tree*, with no text. It is the smallest question of all."""
    if tree.root:
        return get(f"content/{tree.root}", expand="version")
    return get(f"space/{quote(tree.space, safe='')}/content/page", limit=1)


def _ask_for_the_top(get: Get, tree: Tree) -> None:
    """Ask for the top of *tree* by itself, because the search did not find it.

    The search gives an empty list for a page or a space that is not there,
    for one that the token may not read, and while the wiki builds its search
    index again. Return only for a space that has no page, which the wiki
    answers without that index.
    """
    if tree.root:
        top, missing = f"page {tree.root}", f"page {tree.root}, which is there"
    else:
        top, missing = f"space {tree.space}", f"the pages of the space {tree.space}"
    try:
        reply = top_of(get, tree)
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

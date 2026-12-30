"""Keep the list of the pages of a wiki from one refresh to the next.

Each refresh builds a new source, often in a new process. A whole list of a
large tree takes most of a minute, so a source reads the list of the one
before it from a file.

The file says what the wiki listed, and never what an index holds. So several
indexes of one tree share it. It holds no text of a page and no token.

The list also tells which pages a later one lacks. With no kept list, ish
believes what the search of the wiki finds, and the index drops the other
pages. So the file stays beside the indexes, where no system clears it.
"""

from dataclasses import dataclass, replace
from pathlib import Path

from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._api import Reply
from ish.adapters.file_source.confluence._own_file import OwnFile
from ish.adapters.file_source.confluence._pages import Page, Pages
from ish.adapters.file_source.confluence._paths import PathError, cleaned
from ish.application.ports.file_source import FileSourceError


@dataclass(frozen=True, slots=True)
class Kept:
    """The pages of a tree, as ish last knew them.

    Attributes:
        pages: Each page.
        total: How many pages the search of the wiki counts while it holds
            these. None when they can lack a change, so ish needs a whole
            list to know.
        listed: When the last whole list ended, in seconds.
        asked: When ish last asked the wiki, in seconds.
        unfound: The number of each page that the wiki has and that its
            search did not give to the last whole list.
        tried: When a whole list after that one failed, in seconds, or 0.
        fresh: The number of each page that is new in the last whole list, or
            has a new version there. Empty after the first question.
    """

    pages: Pages
    total: int | None
    listed: int
    asked: float
    unfound: frozenset[str] = frozenset()
    tried: int = 0
    fresh: frozenset[str] = frozenset()

    def version(self, number: str) -> int | None:
        """Return the version of page *number*, or None for no such page."""
        page = self.pages.held.get(number)
        return None if page is None else page.version


class KeptFile:
    """The kept list of one tree, in a directory that only the user can enter."""

    def __init__(self, directory: Path, tree: Tree) -> None:
        self._tree = tree
        self._file = OwnFile(directory, tree)

    def load(self) -> Kept | None:
        """Return the kept list, or None for a file that is not there or not valid."""
        found = self._file.read()
        if found is None:
            return None
        try:
            return self._read(*found)
        except (FileSourceError, PathError) as exc:
            self._file.refuse(exc)
            return None

    def _read(self, held: Reply, asked: float) -> Kept:
        """Return the list that *held* holds."""
        pages, unfound, fresh = Pages(self._tree), set[str](), set[str]()
        for row in held.each("pages"):
            version = row.count("version") if "version" in row else None
            page = Page(version, row.text("title"), row.text("parent"))
            if page.title != cleaned(page.title):
                raise PathError(f"page {row.number()} has a title that is no name")
            pages.put(row.number(), page)
            if "unfound" in row:
                unfound.add(row.number())
            if "fresh" in row:
                fresh.add(row.number())
        for number, page in pages.held.items():
            if page.parent and page.parent not in pages.held:
                raise PathError(f"page {number} has an unknown page above it")
        # Make each path now, because a page above itself has none.
        pages.listing()
        total = held.count("total") if "total" in held else None
        return Kept(
            pages,
            total,
            held.count("listed"),
            asked,
            unfound=frozenset(unfound),
            tried=held.count("tried") if "tried" in held else 0,
            fresh=frozenset(fresh),
        )

    def save(self, kept: Kept, before: Kept | None = None) -> None:
        """Keep *kept* for the next source.

        Write only the time of the question when that is all that differs from
        *before*, the list in the file. A list that ish cannot write costs one
        whole list.
        """
        same = (
            before is not None
            and before.pages.held == kept.pages.held
            and before == replace(kept, pages=before.pages, asked=before.asked)
        )
        if same:
            self._file.touch(kept.asked)
        else:
            self._file.write(_rows(kept), kept.asked)


def _rows(kept: Kept) -> dict[str, object]:
    """Return *kept* as the file holds it."""
    rows = [
        {"id": number, "title": page.title, "parent": page.parent}
        | ({} if page.version is None else {"version": page.version})
        | ({"unfound": True} if number in kept.unfound else {})
        | ({"fresh": True} if number in kept.fresh else {})
        for number, page in kept.pages.held.items()
    ]
    return (
        {"listed": kept.listed, "pages": rows}
        | ({} if kept.total is None else {"total": kept.total})
        | ({"tried": kept.tried} if kept.tried else {})
    )

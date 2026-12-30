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

import contextlib
import hashlib
import json
import logging
import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from ish.adapters import _http
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._api import Reply
from ish.adapters.file_source.confluence._pages import Page, Pages
from ish.adapters.file_source.confluence._paths import PathError, cleaned
from ish.application.ports.file_source import FileSourceError

log = logging.getLogger(__name__)

# The form of the file. A file of another form counts as none.
FORMAT = 1
# The user alone enters the directory. The names in it are the trees of a wiki.
DIRECTORY_MODE = 0o700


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
        name = hashlib.sha256(tree.address.encode()).hexdigest()[:32]
        self._path = directory / f"{name}.json"

    def load(self) -> Kept | None:
        """Return the kept list, or None for a file that is not there or not valid.

        A list names the pages that ish reads with the token. So a file of
        another user is not valid. ``cache_dir`` can name a place where any user
        makes the directory first.
        """
        try:
            with self._path.open("rb") as handle:
                status = os.fstat(handle.fileno())
                if hasattr(os, "getuid") and status.st_uid != os.getuid():
                    return None
                data = handle.read()
        except OSError:
            return None
        try:
            return self._read(data, status.st_mtime)
        except (_http.NotJson, FileSourceError, PathError) as exc:
            log.info("The kept list of %s is not valid: %s", self._tree.address, exc)
            return None

    def _read(self, data: bytes, asked: float) -> Kept | None:
        """Return the list that *data* holds, or None for one of another tree."""
        held = Reply(_http.decoded(data), "the kept file")
        if held.count("format") != FORMAT or held.text("tree") != self._tree.address:
            return None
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
        try:
            if same:
                os.utime(self._path, (kept.asked, kept.asked))
            else:
                self._write(kept)
        except OSError as exc:
            log.info("Cannot keep the list of %s: %s", self._tree.address, exc)

    def _write(self, kept: Kept) -> None:
        """Write *kept* to a new file, then put it in place, so no reader sees half."""
        rows = [
            {"id": number, "title": page.title, "parent": page.parent}
            | ({} if page.version is None else {"version": page.version})
            | ({"unfound": True} if number in kept.unfound else {})
            | ({"fresh": True} if number in kept.fresh else {})
            for number, page in kept.pages.held.items()
        ]
        held = {
            "format": FORMAT,
            "tree": self._tree.address,
            "listed": kept.listed,
            "pages": rows,
        }
        if kept.total is not None:
            held["total"] = kept.total
        if kept.tried:
            held["tried"] = kept.tried
        folder = self._path.parent
        folder.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
        # Only its owner can change the mode, so this fails for the directory of
        # another user.
        folder.chmod(DIRECTORY_MODE)
        # The file gets the mode 0600.
        handle, part = tempfile.mkstemp(dir=folder, suffix=".part")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(held, out, separators=(",", ":"))
            os.utime(part, (kept.asked, kept.asked))
            os.replace(part, self._path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(part)
            raise

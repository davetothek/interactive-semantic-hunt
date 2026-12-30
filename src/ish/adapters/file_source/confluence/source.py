"""Read a tree of pages of a Confluence wiki, each as a Markdown file.

``_address.py`` reads the address of the tree, ``_listing.py`` lists its
pages, and ``_storage.py`` turns the text of one page into Markdown. A page
has a new version for each edit, so a refresh reads only the pages whose
version moved.

A read can name a page by its path alone, such as one of a client of a
server over HTTP. The token can read more than the tree, so such a read
gives a page only when it is in the tree, at that path.
"""

import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from functools import cached_property
from pathlib import Path
from threading import Lock

from ish.adapters.file_source._connections import CONNECTIONS
from ish.adapters.file_source._credentials import git_credentials
from ish.adapters.file_source._requests import Answered, TooLarge, megabytes
from ish.adapters.file_source._silence import Silence, SourceTimeout
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree, tree_of
from ish.adapters.file_source.confluence._api import Credentials, Opener, Reply, Wiki
from ish.adapters.file_source.confluence._kept import KeptFile
from ish.adapters.file_source.confluence._listing import Lister
from ish.adapters.file_source.confluence._pages import is_in, parents_of, version_of
from ish.adapters.file_source.confluence._paths import PathError, number_in, path_of
from ish.adapters.file_source.confluence._storage import markdown, without_text
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import shown_url, words_of
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)

# The number of a page and its version, as ``stamp_of()`` writes them.
_VERSION = re.compile(r"([1-9][0-9]*)\.([0-9]+)")

# A page, by its number and its version.
Edition = tuple[str, int]


def _edition(stamp: FileStamp | None) -> Edition | None:
    """Return the page and the version that *stamp* names, or None for none."""
    found = _VERSION.fullmatch(stamp.version) if stamp is not None else None
    return (found[1], int(found[2])) if found else None


class ConfluenceSource:
    """List and read the pages of one tree. Any number of threads can call it."""

    web_original = True
    """The page is the original of each file, so a result opens it."""

    def __init__(
        self,
        url: str,
        revision: str = "",
        *,
        credentials: Credentials = git_credentials,
        opener: Opener = CONNECTIONS,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], float] = time.time,
    ) -> None:
        """Read the tree at *url*. A wrong address fails in the first call.

        An error here would stop each search that has this source beside it.
        *clock* measures a wait, and *now* is the time of the kept list.
        """
        self._url = url
        self._revision = revision
        self._shown = shown_url(url)
        self._credentials = credentials
        self._opener = opener
        self._clock = clock
        self._now = now
        # Where the list of the pages stays for the next source, or None.
        self._directory: Path | None = None
        self._silence = Silence(f"the other files of {self._shown}", clock)
        # The last listing. The reads after it use its versions.
        self._listed: Mapping[str, FileStamp] | None = None
        # The texts of pages, the least recently read first.
        self._kept: OrderedDict[Edition, bytes] = OrderedDict()
        self._held = 0
        # Guard the kept texts. No request runs under it.
        self._lock = Lock()

    @property
    def url(self) -> str:
        """Return the address of the tree, with no user name, for a message."""
        return self._shown

    @cached_property
    def _tree(self) -> Tree:
        return tree_of(self._url, self._revision)

    @cached_property
    def _wiki(self) -> Wiki:
        return Wiki(self._tree.site, credentials=self._credentials, opener=self._opener)

    def keep_in(self, directory: Path) -> None:
        """Keep the list of the pages in *directory*, for the next source."""
        self._directory = directory

    @cached_property
    def _lister(self) -> Lister:
        folder = self._directory
        file = None if folder is None else KeptFile(folder, self._tree)
        return Lister(
            self._get, self._tree, file=file, clock=self._clock, now=self._now
        )

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each page with a stamp made from its version."""
        listed = self._lister.listing()
        self._listed = listed
        log.info("Listed %d pages of %s", len(listed), self._shown)
        return listed

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        """Return the text of the page at *path*, at the version of *stamp*.

        With no stamp, read the version of the last listing. With no listing
        either, read the newest version of a page that is in the tree.
        """
        try:
            return self._read(path, stamp)
        except SourceTimeout:
            self._silence.warn()
            raise

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """End a silence, so a new run asks the wiki again.

        Fetch nothing. One request reads one page.
        """
        self._silence.end()

    def prefetch(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Do nothing. One request reads one page, so a read costs the same."""

    def _read(self, path: str, stamp: FileStamp | None) -> bytes:
        edition = _edition(stamp)
        if edition is None and self._listed is not None:
            edition = _edition(self._listed.get(path))
            if edition is None:
                raise self._missing(path)
        if edition is None:
            return self._newest(path)
        with self._lock:
            kept = self._kept.get(edition)
            if kept is not None:
                self._kept.move_to_end(edition)
                return kept
        number, version = edition
        page, storage = self._page(path, number, expand="version")
        if version_of(page) != version:
            page, storage = self._older(number, version)
        return self._text(edition, page, storage)

    def _newest(self, path: str) -> bytes:
        """Return the newest text of the page that *path* names.

        Anybody can write a path with the number of any page. So raise
        ``FileNotFoundError`` unless the page is in the tree at this path.
        """
        tree, number = self._tree, number_in(path)
        if not number:
            raise self._missing(path)
        page, storage = self._page(path, number, expand="version,ancestors,space")
        try:
            found = is_in(tree, page) and path == path_of(
                tree, number, page.title(), parents_of(page)
            )
        except PathError:
            found = False
        if not found:
            raise self._missing(path)
        return self._text((number, version_of(page)), page, storage)

    def _page(self, path: str, number: str, expand: str) -> tuple[Reply, str | None]:
        """Return page *number* as it is now, and its text in the storage format.

        Raise ``FileNotFoundError`` for a page that is gone, and for one that
        the token may not read.
        """
        try:
            return self._content(number, expand)
        except Answered as exc:
            if exc.status not in (403, 404):
                raise
            raise self._missing(path) from None

    def _older(self, number: str, version: int) -> tuple[Reply, str | None]:
        """Return page *number* as it was at *version*, and its text."""
        page, storage = self._content(
            number, "version", status="historical", version=version
        )
        found = version_of(page)
        if found != version:
            raise FileSourceError(
                f"{self._tree.site} sent version {found} of page {number} in place of "
                f"version {version}"
            )
        return page, storage

    def _content(
        self, number: str, expand: str, **query: str | int
    ) -> tuple[Reply, str | None]:
        """Return a page with its text, or with None when the answer is too large.

        Such a page still gives a text, which says so. After an error, each
        refresh would ask for it again.
        """
        place = f"content/{number}"
        try:
            page = self._get(place, expand=f"{expand},body.storage", **query)
            return page, page.inner("body").inner("storage").text("value")
        except TooLarge:
            return self._get(place, expand=expand, **query), None

    def _get(self, place: str, **query: str | int) -> Reply:
        """Ask the wiki, or fail at once in a silence."""
        with self._silence.guard():
            return self._wiki.get(place, **query)

    def _text(self, edition: Edition, page: Reply, storage: str | None) -> bytes:
        """Return *page* as Markdown, and keep it for the next read of *edition*."""
        if storage is None:
            most = megabytes(limits.ANSWER_BYTES)
            text = without_text(page.title(), f"is larger than {most}")
        else:
            text = markdown(page.title(), storage, self._tree.page(edition[0]))
        data = text.encode()
        with self._lock:
            self._held += len(data) - len(self._kept.pop(edition, b""))
            self._kept[edition] = data
            while self._held > limits.KEPT_BYTES:
                self._held -= len(self._kept.popitem(last=False)[1])
        return data

    def _missing(self, path: str) -> FileNotFoundError:
        return FileNotFoundError(f"{words_of(path)} is not in {self._shown}")

"""Read a tree of pages of a Confluence wiki, each as a Markdown file.

``_address.py`` reads the address of the tree, ``_listing.py`` lists its
pages, and ``_storage.py`` turns the text of one page into Markdown. A page
has a new version for each edit, so a refresh reads only the pages whose
version moved.

A run names the pages that it reads next, so one request gets 25 of them. A
page that such a request does not give is read alone. So one page never
stops the others, not even one whose text always comes too late. A page that
fails for a while gets a note in the place of its text, as ``_failed.py`` says.

A read can name a page by its path alone, such as one of a client of a
server over HTTP. The token can read more than the tree, so such a read
gives a page only when it is in the tree, at that path.
"""

import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from functools import cached_property
from pathlib import Path
from random import sample
from threading import Lock

from ish.adapters.file_source._connections import CONNECTIONS
from ish.adapters.file_source._credentials import git_credentials
from ish.adapters.file_source._requests import Answered, TooLarge, megabytes
from ish.adapters.file_source._silence import Silence, SourceTimeout
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree, tree_of
from ish.adapters.file_source.confluence._api import (
    Busy,
    Credentials,
    Opener,
    Reply,
    Unsigned,
    Wiki,
)
from ish.adapters.file_source.confluence._failed import FailedFile
from ish.adapters.file_source.confluence._kept import KeptFile
from ish.adapters.file_source.confluence._listing import Lister, top_of
from ish.adapters.file_source.confluence._pages import (
    Edition,
    edition_of,
    is_in,
    is_without_text,
    parents_of,
    version_of,
)
from ish.adapters.file_source.confluence._paths import (
    PathError,
    number_in,
    path_of,
    title_in,
)
from ish.adapters.file_source.confluence._storage import markdown, without_text
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import shown_url, words_of
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)


class Late(FileSourceError, TimeoutError):
    """The text of some pages came too late, and the wiki answers other requests."""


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
        # The pages that a run reads next, in their order, and the place of each.
        self._queue: list[Edition] = []
        self._places: dict[Edition, int] = {}
        # The pages that a batch did not give, and those that failed before.
        self._alone: set[Edition] = set()
        # The pages that failed before the last listing.
        self._failing: frozenset[Edition] = frozenset()
        # False once the wiki refuses the query of a batch.
        self._batches = True
        # The pages that gave no text since the last one that did.
        self._bad: set[str] = set()
        # True once the wiki gave a text in this run.
        self._gives = False
        # How many answers of this run came too late.
        self._late = 0
        # Guard the kept texts and the pages of a run. No request runs under it.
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

    @cached_property
    def _failed(self) -> FailedFile | None:
        folder = self._directory
        return None if folder is None else FailedFile(folder, self._tree, self._now)

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each page with a stamp made from its version.

        Leave out a page that the wiki lists and says to be gone for a while.
        """
        listed = self._lister.listing()
        if self._failed is not None:
            self._failing = frozenset(self._failed.editions())
            listed = self._failed.applied(listed)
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
        """Note the pages that the next reads ask for, and end a silence.

        Fetch nothing. The first read of a page gets the ones after it too.
        """
        self._silence.end()
        queue = self._editions(paths, stamps)
        with self._lock:
            self._queue = queue
            self._places = {edition: place for place, edition in enumerate(queue)}
            self._alone = set(self._failing)
            self._bad.clear()
            self._gives, self._late = False, 0

    def prefetch(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Get the pages at *paths* that ish does not hold, 25 in one request.

        Stop when the memory for the texts is full, or when the wiki is
        silent or refuses the token. Leave one single page to its read.
        """
        with self._lock:
            wanted = [
                edition
                for edition in self._editions(paths, stamps)
                if edition not in self._kept
            ]
        room = limits.KEPT_BYTES
        for start in range(0, len(wanted), limits.BATCH):
            batch = wanted[start : start + limits.BATCH]
            if len(batch) == 1 or not self._batches or room < 0:
                return
            try:
                made = self._fetch(batch, room)
            except FileSourceError as exc:
                log.debug("Cannot get pages before their read: %s", exc)
                return
            room -= sum(map(len, made.values()))

    def _editions(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None
    ) -> list[Edition]:
        """Return the page and the version that a read of each path asks for.

        Leave out a path with no version. Its read has to make sure that the
        page is in the tree.
        """
        stamps, listed = stamps or {}, self._listed or {}
        found = (edition_of(stamps.get(path) or listed.get(path)) for path in paths)
        return list(dict.fromkeys(edition for edition in found if edition is not None))

    def _read(self, path: str, stamp: FileStamp | None) -> bytes:
        named = is_without_text(stamp) or edition_of(stamp) is not None
        if not named and self._listed is not None:
            stamp = self._listed.get(path)
            if stamp is None:
                raise self._missing(path)
        if is_without_text(stamp):
            reason = "has a text that the wiki does not give"
            return without_text(title_in(path), reason).encode()
        edition = edition_of(stamp)
        if edition is None:
            return self._newest(path)
        with self._lock:
            kept = self._kept.get(edition)
            if kept is not None:
                self._kept.move_to_end(edition)
                return kept
            batch = self._batch_from(edition)
        if len(batch) > 1:
            made = self._fetch(batch, limits.KEPT_BYTES)
            if edition in made:
                return made[edition]
        try:
            data = self._one(path, edition)
        except (SourceTimeout, Unsigned):
            raise
        except OSError as exc:
            self._no_text_of(path, edition, exc)
            raise
        self._keep(edition, data)
        return data

    def _one(self, path: str, edition: Edition) -> bytes:
        """Return the text of the page of *edition*, with a request for it alone.

        Ask for the newest version, which is the one of *edition* unless
        somebody saved the page since.
        """
        number, version = edition
        with self._lock:
            failed = edition in self._alone
        page, storage = self._page(path, number, expand="version")
        newest = number, version_of(page)
        data = self._made(newest, page.title(), storage)
        self._gave_a_text()
        if newest != edition:
            page, storage = self._older(number, version)
            data = self._made(edition, page.title(), storage)
        if failed and self._failed is not None:
            self._failed.forget(number)
        return data

    def _gave_a_text(self) -> None:
        """Note that the wiki gives texts now."""
        with self._lock:
            self._bad.clear()
            self._gives = True

    def _no_text_of(self, path: str, edition: Edition, exc: OSError) -> None:
        """Note that *edition* gave *exc*. Begin a silence when no page has a text.

        A run knows the other pages of the list. So ask for the text of two of
        them, unless the wiki gave a text a moment ago. A search knows only
        the pages that it reads, so wait there for ``BAD`` of them. Count each
        page once, because a client of a server chooses what it reads.

        When another page has a text, keep the failure of a page of the list.
        """
        listed = self._listed or {}
        with self._lock:
            self._bad.add(edition[0])
            count = len(self._bad)
            sure = self._gives and count % limits.BAD
        gives = sure or self._gives_another() if listed else count < limits.BAD
        if not gives:
            self._silence.begin(
                f"{self._tree.site} lists its pages, and gives the text of none. "
                f"The last error: {exc}"
            )
        elif self._failed is not None and edition_of(listed.get(path)) == edition:
            gone = isinstance(exc, FileNotFoundError)
            if self._failed.note(edition, gone=gone):
                log.warning(
                    "%s lists %s and gives no text of it: %s. ish %s, and asks again "
                    "each hour.",
                    self._tree.site,
                    path,
                    "it has no such page that the token of git can read"
                    if gone
                    else exc,
                    "leaves it out" if gone else "puts a note in the place of its text",
                )

    def _gives_another(self) -> bool:
        """Return True when one of two other pages has a text now.

        Ask for no page that failed before. Take the first other page, and one
        of any place. Two pages with no text then do not end each run, because
        the next one asks for another page.
        """
        found = [edition_of(stamp) for stamp in (self._listed or {}).values()]
        others = [
            each[0]
            for each in found
            if each and each[0] not in self._bad and each not in self._failing
        ]
        first, rest = others[:1], others[1:]
        for number in first + sample(rest, min(1, len(rest))):
            try:
                page, storage = self._content(number, "version")
                self._text((number, version_of(page)), page, storage)
            except OSError as exc:
                log.debug("Page %s has no text either: %s", number, exc)
            else:
                self._gave_a_text()
                return True
        return False

    def _batch_from(self, edition: Edition) -> list[Edition]:
        """Return *edition* and the pages that a run reads after it, at most 25.

        Leave out each page that ish holds or that it reads alone. Return no
        page when *edition* is such a page. Hold ``_lock`` for the call.
        """
        place = self._places.get(edition)
        if place is None or edition in self._alone or not self._batches:
            return []
        return [
            later
            for later in self._queue[place : place + limits.BATCH]
            if later not in self._kept and later not in self._alone
        ]

    def _fetch(self, batch: list[Edition], room: int) -> dict[Edition, bytes]:
        """Read the pages of *batch* in one request, and return their texts.

        Keep each text while all of them take at most *room* bytes. The
        result can then have one text more, and no other. Read each page alone
        later that the answer lacks, that has another version, or that is
        damaged. After any error but a silence and a refused token, read all of
        them alone.
        """
        with self._lock:
            self._alone.update(batch)
        try:
            pages = self._pages(batch)
        except (SourceTimeout, Unsigned):
            raise
        except FileSourceError as exc:
            if isinstance(exc, Answered) and exc.status == 400:
                self._batches = False
            log.info("ish reads %d pages one by one: %s", len(batch), exc)
            return {}
        made: dict[Edition, bytes] = {}
        for edition in batch:
            if edition not in pages:
                continue
            self._gave_a_text()
            page, storage = pages[edition]
            data = made[edition] = self._made(edition, page.title(), storage)
            room -= len(data)
            if room < 0:
                break
            self._keep(edition, data)
        return made

    def _pages(self, batch: list[Edition]) -> dict[Edition, tuple[Reply, str]]:
        """Return each page of an answer about *batch* that has no damage.

        The version of a page is the one of now. So a page can have a version
        that *batch* does not name.
        """
        numbers = ", ".join(number for number, _ in batch)
        answer = self._get_text(
            "content/search",
            cql=f"id in ({numbers})",
            expand="version,body.storage",
            limit=limits.BATCH,
        )
        pages: dict[Edition, tuple[Reply, str]] = {}
        for page in answer.each("results"):
            try:
                edition = page.number(), version_of(page)
                page.title()
                pages[edition] = page, page.inner("body").inner("storage").text("value")
            except FileSourceError as exc:
                log.debug("ish reads one page of a batch alone: %s", exc)
        return pages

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
            page = self._get_text(place, expand=f"{expand},body.storage", **query)
            return page, page.inner("body").inner("storage").text("value")
        except TooLarge:
            return self._get(place, expand=expand, **query), None

    def _get(self, place: str, **query: str | int) -> Reply:
        """Ask the wiki, or fail at once in a silence."""
        with self._silence.guard():
            return self._send(place, **query)

    def _send(self, place: str, **query: str | int) -> Reply:
        """Ask the wiki, also in a silence.

        A token that the wiki refuses serves no other request either, so begin
        a silence.
        """
        try:
            return self._wiki.get(place, **query)
        except Unsigned as exc:
            self._silence.begin(exc.reason, advice=exc.advice)
            raise

    def _get_text(self, place: str, **query: str | int) -> Reply:
        """Ask for the text of some pages. Raise ``Late`` for a page that is slow.

        A run goes on past such a page when the wiki still answers a small
        question. A person who searches does not wait for that, so there each
        late answer begins a silence.
        """
        with self._silence.guard():
            try:
                return self._send(place, **query)
            except Busy:
                raise
            except SourceTimeout as exc:
                if self._listed is None or not self._answers():
                    raise
                raise Late(str(exc)) from None

    def _answers(self) -> bool:
        """Return True when the wiki answers a small question after a late answer."""
        with self._lock:
            self._late += 1
            if self._late >= limits.LATE:
                return False
        try:
            top_of(self._send, self._tree)
        except SourceTimeout:
            return False
        except FileSourceError as exc:
            log.debug("The wiki answers, with an error: %s", exc)
        return True

    def _text(self, edition: Edition, page: Reply, storage: str | None) -> bytes:
        """Return *page* as Markdown, and keep it for the next read of *edition*."""
        data = self._made(edition, page.title(), storage)
        self._keep(edition, data)
        return data

    def _made(self, edition: Edition, title: str, storage: str | None) -> bytes:
        """Return the page of *edition* as Markdown. With no *storage*, say why."""
        if storage is None:
            most = megabytes(limits.ANSWER_BYTES)
            return without_text(title, f"is larger than {most}").encode()
        return markdown(title, storage, self._tree.page(edition[0])).encode()

    def _keep(self, edition: Edition, data: bytes) -> None:
        """Keep *data*, and drop the texts that nobody read for the longest time."""
        with self._lock:
            self._alone.discard(edition)
            self._held += len(data) - len(self._kept.pop(edition, b""))
            self._kept[edition] = data
            while self._held > limits.KEPT_BYTES:
                self._held -= len(self._kept.popitem(last=False)[1])

    def drop(self) -> None:
        """Forget each text that this source keeps."""
        with self._lock:
            self._kept.clear()
            self._held = 0

    def _missing(self, path: str) -> FileNotFoundError:
        return FileNotFoundError(f"{words_of(path)} is not in {self._shown}")

"""Read a tree of a git repository over HTTP, with no clone.

Version 2 of the git protocol lets a client ask for a commit and its
trees with no file in them, ``filter blob:none`` at a depth of 1, and
then for single files by their ids. That is the partial clone of git,
done in memory: the listing costs one fetch of trees, and each refresh
reads only the files whose id moved. Any host that allows a partial
clone serves it, with no knowledge of the host.

A blob that holds a pointer of Git LFS gives way to its object, which
the batch API of the server sends. ``_lfs.py`` reads the pointers.

Several threads of one server can read one source at the same time.
One fetch brings each blob, and each read that waits for the blob gets
it from that fetch.
"""

import logging
import re
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from threading import Event, Lock

from ish.adapters.file_source._requests import Answered, TooLarge
from ish.adapters.file_source._silence import Silence, SourceTimeout
from ish.adapters.file_source.git import _lfs as lfs
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git import _protocol as protocol
from ish.adapters.file_source.git._pack import (
    BLOB,
    COMMIT,
    TAG,
    GitObject,
    read_pack,
)
from ish.adapters.file_source.git._transport import HttpGit
from ish.adapters.file_source.git._tree import read_tree
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import shown_url, words_of
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)

# The most files one request fetches. A first index reads every file,
# and one request each would cost a round trip each.
BATCH = 64
# How many bytes of fetched files a source keeps. A reader of a large
# tree reads one file again for each file that includes it, and a
# server can take seconds for each fetch. The size keeps a refresh of
# a large tree from holding the tree in memory. It holds the largest
# object that a fetch reads.
CACHE_BYTES = limits.OBJECT_BYTES
# How long a session that never lists keeps a commit before it asks the
# server again, so a server that answers previews follows the branch.
SETTLE_SECONDS = 300

# The id of a git object, such as a commit or a blob.
_OBJECT_ID = re.compile(r"[0-9a-f]{40}")
# The first line of a commit names its tree, and that of a tag its object.
_FIRST_LINE = re.compile(rb"(?:tree|object) ([0-9a-f]{40})\n")

# Send a GET of a path, or a POST of a body to it, and raise ``TooLarge``
# for an answer of more than a number of bytes.
Request = Callable[[str, bytes | None, int], bytes]


def stamp_of(oid: str) -> FileStamp:
    """Return a stamp for the file whose blob has the id *oid*.

    A blob id changes when the content changes. Each integer of the
    stamp takes 15 hex digits of the id, and the version holds all of
    it, so a reader can fetch that blob again.
    """
    return FileStamp(int(oid[:15], 16), int(oid[15:30], 16), oid)


def _blob_of(stamp: FileStamp | None) -> str | None:
    """Return the id of the blob that *stamp* names, or None when it names none."""
    if stamp is not None and _OBJECT_ID.fullmatch(stamp.version):
        return stamp.version
    return None


# The statuses with which a server that has no Git LFS answers a batch request.
_NO_LFS = frozenset({404, 422, 501})


class _Wait:
    """One blob that a fetch brings, for each read that waits for it."""

    def __init__(self) -> None:
        self.done = Event()
        # The content, or why its object of Git LFS failed, or the error
        # of the fetch. A fetch that left the object of Git LFS for its
        # own read, or that a BaseException stopped, gives none of them.
        self.data: bytes | None = None
        self.reason: str | None = None
        self.error: Exception | None = None


class GitSource:
    """List and read the files of one git repository at one commit."""

    def __init__(
        self,
        url: str,
        revision: str = "",
        *,
        request: Request | None = None,
        send: lfs.Send | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url.rstrip("/")
        # The address in a message.
        self._shown = shown_url(self._url)
        # A branch, a tag, a full ref, or a commit id. Empty follows the
        # branch HEAD names.
        self._revision = revision
        transport = HttpGit(self._url)
        self._request = request or transport
        # Send a request outside the git protocol, for the objects of Git LFS.
        self._send = send or transport.send
        self._clock = clock
        # The objects of Git LFS can come from another server than the files
        # of git, so each has a silence of its own.
        self._silence = Silence(f"the other files of {self._shown}", clock)
        self._lfs_silence = Silence(
            f"the other files that {self._shown} keeps in Git LFS", clock
        )
        # Why the server has no Git LFS, once a whole batch request got a
        # status of _NO_LFS. The source then asks no more for the life of
        # the source.
        self._no_lfs: str | None = None
        # Whether this run warned about the files that the server keeps in
        # Git LFS and cannot send.
        self._no_lfs_warned = False
        self._offered: dict[str, str] | None = None
        # The commit, its files by path to blob id, and when it was settled.
        self._settled: tuple[str, dict[str, str], float] | None = None
        self._listed = False
        # How many files the next request fetches, from the size of the files
        # of the last one.
        self._batch = BATCH
        # The most files of one request that fetches a blob, for each blob of
        # a batch that was too large.
        self._share: dict[str, int] = {}
        # The blobs that were too large with no other blob beside them.
        self._large: set[str] = set()
        self._queue: list[str] = []
        self._place: dict[str, int] = {}
        # The blob id of each queued path, for a read of the indexed version.
        self._queued: dict[str, str] = {}
        # The fetched files by blob id, the least recently read first.
        self._blobs: OrderedDict[str, bytes] = OrderedDict()
        self._held = 0
        # Why each blob that holds a pointer of Git LFS gave no object.
        self._lost: dict[str, str] = {}
        # The blobs that a fetch brings now, by blob id.
        self._pending: dict[str, _Wait] = {}
        # Lock order: _settling, then _lock. _settling lets one thread
        # settle a commit, and holds during the requests of the listing.
        # _lock keeps the cache and the queue, and no request runs under
        # it, so a read of a kept file never waits for the server. A
        # source calls no code above it, so a caller can hold its own
        # lock across a read.
        self._settling = Lock()
        self._lock = Lock()

    @property
    def url(self) -> str:
        """Return the URL of the repository, with no user name, for a message."""
        return self._shown

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file of the commit with a stamp made from its blob id."""
        with self._settling:
            commit = self._resolve()
            files = self._files_of(commit)
            self._settled = (commit, files, self._clock())
            self._listed = True
        log.info("Listed %d files of %s at %s", len(files), self._shown, commit[:12])
        return {path: stamp_of(oid) for path, oid in files.items()}

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        """Return the content of *path* at the commit of the listing.

        Fetch the blob *stamp* names when it names one, with no listing,
        so a reader gets the text the index was built from.
        """
        ids: Mapping[str, str] | None = None
        if stamp is not None and _OBJECT_ID.fullmatch(stamp.version):
            oid = stamp.version
        else:
            ids = self._current()
            found_id = ids.get(path)
            if found_id is None:
                raise FileNotFoundError(f"{words_of(path)} is not in {self._shown}")
            oid = found_id
        # Ask again after a fetch that gave this read nothing: it left the
        # blob or the object of Git LFS for the read that asks for it, or it
        # stopped.
        while True:
            # The waits of the blobs that this read fetches.
            waits: dict[str, _Wait] = {}
            try:
                with self._lock:
                    found = self._blobs.get(oid)
                    if found is not None:
                        self._blobs.move_to_end(oid)
                        return found
                    # Forget the reason, so the next read asks the server again.
                    # Ask it now when the reason is a silence that ended.
                    reason = self._lost.pop(oid, None)
                    if reason is not None and not self._lfs_silence.is_past(reason):
                        raise self._unreadable(path, reason)
                    waiting = self._pending.get(oid)
                    if waiting is None:
                        queued = self._queued if ids is None else ids
                        self._claim(path, oid, queued, waits)
                if waiting is None:
                    self._fetch_ids(waits)
                    found = self._outcome(path, oid, waits[oid])
                    if found is None:
                        raise FileSourceError(
                            f"{self._shown} sent no content for {words_of(path)}"
                        )
                    return found
                waiting.done.wait()
                found = self._outcome(path, oid, waiting)
                if found is not None:
                    return found
            finally:
                # End each wait after any exception too, so no read waits for ever.
                if waits:
                    with self._lock:
                        for wanted, wait in waits.items():
                            self._end(wanted, wait)

    def _outcome(self, path: str, oid: str, wait: _Wait) -> bytes | None:
        """Return the content that *wait* got for *path*, or None for no content.

        Raise the error of a failed object of Git LFS, and forget its
        reason, so the next read asks the server again. Raise the error
        of a failed fetch, so each read that waits fails with it at once.
        """
        if wait.data is not None:
            return wait.data
        if wait.reason is not None:
            with self._lock:
                self._lost.pop(oid, None)
            raise self._unreadable(path, wait.reason)
        if wait.error is not None:
            slow = isinstance(wait.error, SourceTimeout)
            made = SourceTimeout if slow else FileSourceError
            raise made(str(wait.error)) from wait.error
        return None

    def _unreadable(self, path: str, reason: str) -> FileSourceError:
        """Return the error of a read of *path*, whose object of Git LFS failed."""
        slow = self._lfs_silence.caused(reason)
        made = SourceTimeout if slow else FileSourceError
        return made(
            f"{self._shown} keeps {words_of(path)} in Git LFS, and ish cannot read "
            f"it: {reason}"
        )

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Keep the order of the next reads, so each request fetches a batch.

        Keep the blob id of each stamp too, so the reads of the versions
        an index holds come in batches as well. Forget each object of
        Git LFS that failed and each blob that was too large, and end a
        silence, so a new run asks the server again.
        """
        self._silence.end()
        self._lfs_silence.end()
        with self._lock:
            self._no_lfs_warned = False
            self._lost.clear()
            self._share.clear()
            self._large.clear()
            self._queue = list(paths)
            self._place = {path: n for n, path in enumerate(self._queue)}
            self._queued = {
                path: stamp.version
                for path, stamp in (stamps or {}).items()
                if _OBJECT_ID.fullmatch(stamp.version)
            }

    def prefetch(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Fetch the blob of each of *paths* that this source does not hold.

        Fetch the blob that the stamp of a path names, as ``read()``
        does, or else the blob of the path at the settled commit. Leave
        out a path the commit does not hold, a blob that another fetch
        brings, and a blob whose object of Git LFS failed. Fetch no blob
        that *paths* do not name, and at most ``BATCH`` blobs in one
        request. A read of one of these blobs waits for this fetch, and
        fails with it. A read after a failed fetch asks the server
        again, so log the error and raise none. Go on past a blob that
        is too large, because the others can still come.
        """
        given = stamps or {}
        try:
            named = {path: _blob_of(given.get(path)) for path in paths}
            ids: Mapping[str, str] = {}
            if None in named.values():
                ids = self._current()
            wanted: dict[str, None] = {}
            for path, blob in named.items():
                oid = blob or ids.get(path)
                if oid is not None:
                    wanted[oid] = None
            order = list(wanted)
            while order:
                order = self._fetch_next(order)
        except OSError as exc:
            log.debug(
                "Cannot prefetch %d files of %s: %s", len(paths), self._shown, exc
            )

    def drop(self) -> None:
        """Forget each blob that this source keeps."""
        with self._lock:
            self._blobs.clear()
            self._held = 0

    def _fetch_next(self, ids: Sequence[str]) -> list[str]:
        """Fetch one batch of *ids*, and return the ids that are left to fetch.

        Leave out a blob that another fetch brings, and one that the
        cache holds. End each wait after any exception too, so no read
        waits for ever.
        """
        waits: dict[str, _Wait] = {}
        try:
            with self._lock:
                missing = [oid for oid in ids if self._is_missing(oid)]
                if not missing:
                    return []
                batch = self._batch_of(missing[0], missing[1:])
                waits.update((oid, _Wait()) for oid in batch)
                self._pending.update(waits)
            try:
                self._fetch_ids(waits)
            except TooLarge as exc:
                log.debug("Cannot prefetch a file of %s: %s", self._shown, exc)
            return [oid for oid in missing if oid not in waits]
        finally:
            if waits:
                with self._lock:
                    for oid, wait in waits.items():
                        self._end(oid, wait)

    def _current(self) -> dict[str, str]:
        """Return the files of the settled commit, and settle one first if needed.

        A source that listed keeps the commit of its listing, so a run
        reads every file at the commit it stamped. A source that never
        listed asks again after ``SETTLE_SECONDS``, unless its revision
        is a commit id. One thread settles a commit, and the others use it.
        """
        files = self._still_settled()
        if files is not None:
            return files
        with self._settling:
            files = self._still_settled()
            if files is not None:
                return files
            settled = self._settled
            commit = self._resolve()
            if settled is not None and settled[0] == commit:
                self._settled = (commit, settled[1], self._clock())
                return settled[1]
            files = self._files_of(commit)
            self._settled = (commit, files, self._clock())
            return files

    def _still_settled(self) -> dict[str, str] | None:
        """Return the files of the settled commit while it holds, or None."""
        settled = self._settled
        if settled is not None and (
            self._listed
            or _OBJECT_ID.fullmatch(self._revision)
            or self._clock() - settled[2] < SETTLE_SECONDS
        ):
            return settled[1]
        return None

    def _claim(
        self, path: str, oid: str, ids: Mapping[str, str], waits: dict[str, _Wait]
    ) -> None:
        """Add to *waits* a wait for the blob *oid* of *path*, and for the next blobs.

        *ids* gives the blob id of each queued path. Hold ``_lock`` for
        the call. Fill *waits* before ``_pending``, so the caller can end
        each wait that ``_pending`` holds after any exception.
        """
        place = self._place.get(path)
        later_paths = self._queue[place + 1 :] if place is not None else []
        later = (ids[name] for name in later_paths if name in ids)
        waits.update((wanted, _Wait()) for wanted in self._batch_of(oid, later))
        self._pending.update(waits)

    def _is_missing(self, oid: str) -> bool:
        """Return True for a blob to fetch. Hold ``_lock`` for the call."""
        return (
            oid not in self._blobs
            and oid not in self._lost
            and oid not in self._pending
        )

    def _batch_of(self, oid: str, later: Iterable[str]) -> list[str]:
        """Return the blob *oid*, and the blobs of *later* to fetch with it.

        Leave out a blob that is not missing. Fetch a blob that is too
        large alone with no other. Fetch a blob of a batch that was too
        large only with others of such a batch, so the file that made it
        too large holds back no file outside it. Hold ``_lock`` for the
        call.
        """
        share = self._share.get(oid)
        most = 1 if oid in self._large else share or self._batch
        batch = {oid: None}
        for blob in later:
            if len(batch) >= most:
                break
            if (
                self._share.get(blob) == share
                and blob not in self._large
                and self._is_missing(blob)
            ):
                batch[blob] = None
        return list(batch)

    def _fetch_ids(self, waits: dict[str, _Wait]) -> None:
        """Fetch the blobs of *waits*, and keep them within ``CACHE_BYTES``.

        Give each wait its content or the reason it failed. Give each
        open wait the error of a failed fetch, so each read that waits
        fails at once and none asks the server again. The caller ends
        each wait. Take a wait out of *waits* when the fetch leaves out
        its blob. Run no request under ``_lock``.
        """
        # The blobs this fetch adds, which the reads after it are about to use.
        added: set[str] = set()
        try:
            objects = self._objects_of(waits)
            with self._lock:
                self._measure(objects, waits)
                chosen, lost = self._take(objects, waits, added)
            if chosen:
                unique = list(dict.fromkeys(chosen.values()))
                if self._no_lfs is None:
                    found, failed = lfs.download(self._url, unique, self._ask_lfs)
                else:
                    found = {}
                    failed = {pointer.oid: self._no_lfs for pointer in unique}
                with self._lock:
                    for oid, pointer in chosen.items():
                        if pointer.oid in found:
                            waits[oid].data = found[pointer.oid]
                            self._keep(oid, found[pointer.oid], added)
                        else:
                            waits[oid].reason = lost[oid] = failed[pointer.oid]
                    self._lost.update(lost)
                    self._drop_older(added)
            # A scan reports each file it cannot read at INFO. Warn once for
            # each reason, so the reader learns that the files are in Git LFS.
            for reason, count in Counter(lost.values()).items():
                if self._lfs_silence.caused(reason):
                    self._lfs_silence.warn()
                    continue
                if reason == self._no_lfs:
                    # One warning for each run, though a run fetches many times.
                    with self._lock:
                        warned, self._no_lfs_warned = self._no_lfs_warned, True
                    if warned:
                        continue
                log.warning(
                    "%d file(s) of %s are in Git LFS and ish cannot read them: %s",
                    count,
                    self._shown,
                    reason,
                )
        except Exception as exc:
            for wait in waits.values():
                if not wait.done.is_set():
                    wait.error = exc
            if isinstance(exc, SourceTimeout):
                self._silence.warn()
            raise

    def _objects_of(self, waits: dict[str, _Wait]) -> dict[str, GitObject]:
        """Fetch the blobs of *waits*, or the first of them when all are too large.

        A batch of large files can pass a limit that each file is under,
        and one file past a limit makes its whole batch fail. So ask
        again for a quarter of the batch. Take the other waits out of
        *waits*, and end each with nothing, so the read that waits asks
        for its blob again. Only a blob that is too large alone gives its
        error. The other blobs of its batches are then free of blame.
        """
        while True:
            ids = list(waits)
            try:
                return self._fetch([f"want {oid}" for oid in ids])
            except TooLarge as exc:
                with self._lock:
                    if len(ids) == 1:
                        self._large.update(ids)
                        self._share.clear()
                        raise
                    share = (len(ids) + 3) // 4
                    self._share.update(dict.fromkeys(ids, share))
                    for oid in ids[share:]:
                        self._end(oid, waits[oid])
                        del waits[oid]
                log.debug("Fetch %d files of %s: %s", share, self._shown, exc)

    def _measure(
        self, objects: Mapping[str, GitObject], fetched: Mapping[str, _Wait]
    ) -> None:
        """Set how many files the next request fetches, from the size of these.

        Aim at half of ``PACK_BYTES``, because the next files can be
        larger. Hold ``_lock`` for the call.
        """
        size = sum(len(made.data) for made in objects.values())
        fits = len(fetched) * limits.PACK_BYTES // (2 * size or 1)
        self._batch = max(1, min(BATCH, fits))
        for oid in fetched:
            self._share.pop(oid, None)

    def _take(
        self,
        objects: Mapping[str, GitObject],
        waits: Mapping[str, _Wait],
        added: set[str],
    ) -> tuple[dict[str, lfs.Pointer], dict[str, str]]:
        """Keep the blobs of a fetch, and end the wait of each that is done.

        Keep the object of Git LFS in place of a blob that holds its
        pointer. Return the objects to ask for in one batch request, and
        why each refused object fails. Refuse an object larger than
        ``CACHE_BYTES``. Get no more objects in one batch than the cache
        has room for, but always the object of the read. Each object the
        batch leaves out comes with the read that asks for it. Hold
        ``_lock`` for the call.
        """
        pointers: dict[str, lfs.Pointer] = {}
        for oid, made in objects.items():
            if made.kind == BLOB and oid not in self._blobs:
                pointer = lfs.pointer_of(made.data)
                if pointer is None:
                    self._keep(oid, made.data, added)
                    if oid in waits:
                        waits[oid].data = made.data
                else:
                    pointers[oid] = pointer
        self._drop_older(added)
        wanted = list(waits)
        first = pointers.get(wanted[0])
        read_size = first.size if first and first.size <= CACHE_BYTES else 0
        budget = max(CACHE_BYTES - self._held, read_size)
        chosen: dict[str, lfs.Pointer] = {}
        lost: dict[str, str] = {}
        # The order of *wanted* puts the blob of the read first.
        for oid in wanted:
            pointer = pointers.get(oid)
            if pointer is None:
                continue
            if pointer.size > CACHE_BYTES:
                waits[oid].reason = lost[oid] = (
                    f"the object holds {pointer.size} bytes, more than the "
                    f"{CACHE_BYTES} bytes that a source keeps"
                )
            elif pointer.size <= budget:
                chosen[oid] = pointer
                budget -= pointer.size
        self._lost.update(lost)
        # A read that waits for a plain blob of this fetch gets it now.
        # The read that fetches still waits for each object of Git LFS.
        for oid, wait in waits.items():
            if oid not in chosen:
                self._end(oid, wait)
        return chosen, lost

    def _end(self, oid: str, wait: _Wait) -> None:
        """End the wait for the blob *oid*. Hold ``_lock`` for the call.

        Leave a later wait for the same blob to the fetch that made it.
        """
        if self._pending.get(oid) is wait:
            del self._pending[oid]
        wait.done.set()

    def _keep(self, oid: str, data: bytes, added: set[str]) -> None:
        """Keep the content *data* of the blob *oid*, and note it in *added*."""
        self._blobs[oid] = data
        self._held += len(data)
        added.add(oid)

    def _drop_older(self, added: set[str]) -> None:
        """Drop the least recently read blobs until the cache fits ``CACHE_BYTES``.

        Keep the blobs in *added*. Another fetch can add blobs after
        them, so look past each one.
        """
        if self._held <= CACHE_BYTES:
            return
        for oid in [oid for oid in self._blobs if oid not in added]:
            self._held -= len(self._blobs.pop(oid))
            if self._held <= CACHE_BYTES:
                return

    def _offers(self) -> dict[str, str]:
        """Return what the server can do, asked once."""
        if self._offered is None:
            answer = self._ask(
                "info/refs?service=git-upload-pack", None, limits.REFS_BYTES
            )
            offered = self._read(protocol.capabilities, answer)
            features = offered.get("fetch", "").split()
            if "fetch" not in offered or "filter" not in features:
                raise FileSourceError(
                    f"{self._shown} does not allow a partial clone, so its tree "
                    f"cannot be listed without fetching every file."
                )
            self._offered = offered
        return self._offered

    def _resolve(self) -> str:
        """Return the id of the commit the revision names now."""
        self._offers()
        if _OBJECT_ID.fullmatch(self._revision):
            return self._revision
        arguments = ["peel", "symrefs"]
        if self._revision:
            candidates = [
                self._revision,
                f"refs/heads/{self._revision}",
                f"refs/tags/{self._revision}",
            ]
        else:
            candidates = ["HEAD"]
        arguments += [f"ref-prefix {name}" for name in candidates]
        answer = self._ask(
            "git-upload-pack",
            protocol.command("ls-refs", arguments),
            limits.REFS_BYTES,
        )
        found = self._read(protocol.refs, answer)
        for name in candidates:
            if name in found:
                oid, peeled = found[name]
                commit = peeled or oid
                if not _OBJECT_ID.fullmatch(commit):
                    raise FileSourceError(f"{self._shown} sent no object id for {name}")
                return commit
        named = self._revision or "HEAD"
        raise FileSourceError(f"{self._shown} has no branch or tag {named!r}")

    def _files_of(self, commit: str) -> dict[str, str]:
        """Return each file of *commit* by path, with its blob id."""
        objects = self._fetch([f"want {commit}", "deepen 1", "filter blob:none"])
        head = objects.get(commit)
        while head is not None and head.kind == TAG:
            head = objects.get(self._named_in(head))
        if head is None or head.kind != COMMIT:
            raise FileSourceError(f"{self._shown} sent no commit {commit}")
        return read_tree(self._shown, objects, self._named_in(head))

    def _named_in(self, made: GitObject) -> str:
        """Return the id of the tree of a commit, or of the object of a tag."""
        named = _FIRST_LINE.match(made.data)
        if named is None:
            raise FileSourceError(f"{self._shown} sent a damaged commit or tag")
        return named.group(1).decode()

    def _fetch(self, arguments: Sequence[str]) -> dict[str, GitObject]:
        """Return the objects that a ``fetch`` of *arguments* gets, by id."""
        body = protocol.command(
            "fetch", ["no-progress", "ofs-delta", *arguments, "done"]
        )
        # Keep no name for the answer, so its memory is free while the pack
        # expands.
        return self._read(
            read_pack,
            self._read(
                protocol.pack_of,
                self._ask("git-upload-pack", body, limits.PACK_BYTES),
            ),
        )

    def _ask(self, path: str, body: bytes | None, limit: int) -> bytes:
        """Send a request of the git protocol, or fail at once during a silence."""
        with self._silence.guard():
            return self._request(path, body, limit)

    def _ask_lfs(
        self, url: str, body: bytes | None, headers: Mapping[str, str], limit: int
    ) -> bytes:
        """Send a request of Git LFS, or fail at once during a silence."""
        with self._lfs_silence.guard():
            try:
                return self._send(url, body, headers, limit)
            except Answered as exc:
                # Only a POST is the batch request. The status of a GET
                # of one object says nothing about the server.
                if body is not None and exc.status in _NO_LFS:
                    self._no_lfs = str(exc)
                raise

    def _read[A, T](self, parse: Callable[[A], T], answer: A) -> T:
        """Return what *parse* makes of *answer*, and name the server in an error."""
        try:
            return parse(answer)
        except FileSourceError as exc:
            raise type(exc)(f"{self._shown}: {exc}") from exc

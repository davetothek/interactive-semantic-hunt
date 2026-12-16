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
from collections.abc import Callable, Mapping, Sequence
from threading import Event, Lock

from ish.adapters.file_source.git import _lfs as lfs
from ish.adapters.file_source.git import _protocol as protocol
from ish.adapters.file_source.git._pack import (
    BLOB,
    COMMIT,
    TAG,
    TREE,
    GitObject,
    read_pack,
)
from ish.adapters.file_source.git._transport import HttpGit
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.vector_store import FileStamp

log = logging.getLogger(__name__)

# How many files one request fetches. A first index reads every file,
# and one request each would cost a round trip each.
BATCH = 64
# How many bytes of fetched files a source keeps. A reader of a large
# tree reads one file again for each file that includes it, and a
# server can take seconds for each fetch. The size keeps a refresh of
# a large tree from holding the tree in memory.
CACHE_BYTES = 512 * 1024 * 1024
# How long a session that never lists keeps a commit before it asks the
# server again, so a server that answers previews follows the branch.
SETTLE_SECONDS = 300

# The id of a git object, such as a commit or a blob.
_OBJECT_ID = re.compile(r"[0-9a-f]{40}")
_FILE_MODES = (b"100644", b"100755", b"100664")

Request = Callable[[str, bytes | None], bytes]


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


def _unreadable(url: str, path: str, reason: str) -> FileSourceError:
    """Return the error of a read of *path*, whose object of Git LFS failed."""
    return FileSourceError(
        f"{url} keeps {path} in Git LFS, and ish cannot read it: {reason}"
    )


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
        # A branch, a tag, a full ref, or a commit id. Empty follows the
        # branch HEAD names.
        self._revision = revision
        transport = HttpGit(self._url)
        self._request = request or transport
        # Send a request outside the git protocol, for the objects of Git LFS.
        self._send = send or transport.send
        self._clock = clock
        self._offered: dict[str, str] | None = None
        # The commit, its files by path to blob id, and when it was settled.
        self._settled: tuple[str, dict[str, str], float] | None = None
        self._listed = False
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
        """Return the URL of the repository."""
        return self._url

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file of the commit with a stamp made from its blob id."""
        with self._settling:
            commit = self._resolve()
            files = self._files_of(commit)
            self._settled = (commit, files, self._clock())
            self._listed = True
        log.info("Listed %d files of %s at %s", len(files), self._url, commit[:12])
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
                raise FileNotFoundError(f"{path} is not in {self._url}")
            oid = found_id
        # Ask again after a fetch that gave this read nothing: it left the
        # object of Git LFS for the read that asks for it, or it stopped.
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
                    reason = self._lost.pop(oid, None)
                    if reason is not None:
                        raise _unreadable(self._url, path, reason)
                    waiting = self._pending.get(oid)
                    if waiting is None:
                        queued = self._queued if ids is None else ids
                        self._claim(path, oid, queued, waits)
                if waiting is None:
                    self._fetch_ids(waits)
                    found = self._outcome(path, oid, waits[oid])
                    if found is None:
                        raise FileSourceError(f"{self._url} sent no content for {path}")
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
            raise _unreadable(self._url, path, wait.reason)
        if wait.error is not None:
            raise FileSourceError(str(wait.error)) from wait.error
        return None

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Keep the order of the next reads, so each request fetches a batch.

        Keep the blob id of each stamp too, so the reads of the versions
        an index holds come in batches as well. Forget each object of
        Git LFS that failed, so a new run asks the server again.
        """
        with self._lock:
            self._lost.clear()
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
        again, so log the error and raise none.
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
            for start in range(0, len(order), BATCH):
                self._fetch_named(order[start : start + BATCH])
        except OSError as exc:
            log.debug("Cannot prefetch %d files of %s: %s", len(paths), self._url, exc)

    def _fetch_named(self, ids: Sequence[str]) -> None:
        """Fetch each blob of *ids* that no fetch brings and the cache does not hold.

        End each wait after any exception too, so no read waits for ever.
        """
        waits: dict[str, _Wait] = {}
        try:
            with self._lock:
                for oid in ids:
                    if (
                        oid not in self._blobs
                        and oid not in self._lost
                        and oid not in self._pending
                    ):
                        waits[oid] = _Wait()
                self._pending.update(waits)
            if waits:
                self._fetch_ids(waits)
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

        *ids* gives the blob id of each queued path. Leave out a blob
        this source holds, and a blob that another fetch brings. Hold
        ``_lock`` for the call. Fill *waits* before ``_pending``, so the
        caller can end each wait that ``_pending`` holds after any
        exception.
        """
        wanted = [oid]
        place = self._place.get(path)
        later_paths = self._queue[place + 1 :] if place is not None else []
        for later in later_paths:
            later_id = ids.get(later)
            if later_id is not None and later_id not in wanted:
                if (
                    later_id not in self._blobs
                    and later_id not in self._lost
                    and later_id not in self._pending
                ):
                    wanted.append(later_id)
            if len(wanted) >= BATCH:
                break
        waits.update((wanted_id, _Wait()) for wanted_id in wanted)
        self._pending.update(waits)

    def _fetch_ids(self, waits: Mapping[str, _Wait]) -> None:
        """Fetch the blobs of *waits*, and keep them within ``CACHE_BYTES``.

        Give each wait its content or the reason it failed. Give each
        open wait the error of a failed fetch, so each read that waits
        fails at once and none asks the server again. The caller ends
        each wait. Run no request under ``_lock``.
        """
        # The blobs this fetch adds, which the reads after it are about to use.
        added: set[str] = set()
        try:
            wanted = [f"want {oid}" for oid in waits]
            objects = read_pack(self._fetch(wanted))
            with self._lock:
                chosen, lost = self._take(objects, waits, added)
            if chosen:
                unique = list(dict.fromkeys(chosen.values()))
                found, failed = lfs.download(self._url, unique, self._send)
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
                log.warning(
                    "%d file(s) of %s are in Git LFS and ish cannot read them: %s",
                    count,
                    self._url,
                    reason,
                )
        except Exception as exc:
            for wait in waits.values():
                if not wait.done.is_set():
                    wait.error = exc
            raise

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
            answer = self._request("info/refs?service=git-upload-pack", None)
            self._offered = protocol.capabilities(answer)
            features = self._offered.get("fetch", "").split()
            if "fetch" not in self._offered or "filter" not in features:
                raise FileSourceError(
                    f"{self._url} does not allow a partial clone, so its tree "
                    f"cannot be listed without fetching every file."
                )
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
        answer = self._request(
            "git-upload-pack", protocol.command("ls-refs", arguments)
        )
        found = protocol.refs(answer)
        for name in candidates:
            if name in found:
                oid, peeled = found[name]
                return peeled or oid
        named = self._revision or "HEAD"
        raise FileSourceError(f"{self._url} has no branch or tag {named!r}")

    def _files_of(self, commit: str) -> dict[str, str]:
        """Return each file of *commit* by path, with its blob id.

        Leave out a symbolic link and a submodule. A link is indexed
        through its target when that is in the tree, and a submodule is
        another repository.
        """
        objects = read_pack(
            self._fetch([f"want {commit}", "deepen 1", "filter blob:none"])
        )
        head = objects.get(commit)
        while head is not None and head.kind == TAG:
            target = head.data.split(b"\n", 1)[0].removeprefix(b"object ").decode()
            head = objects.get(target)
        if head is None or head.kind != COMMIT:
            raise FileSourceError(f"{self._url} sent no commit {commit}")
        tree = head.data.split(b"\n", 1)[0].removeprefix(b"tree ").decode()
        files: dict[str, str] = {}
        self._walk(objects, tree, "", files)
        return files

    def _walk(
        self,
        objects: Mapping[str, GitObject],
        tree: str,
        prefix: str,
        files: dict[str, str],
    ) -> None:
        """Add each file under *tree* to *files*, by its path from the top.

        A damaged tree fails as the server, so a refresh of the other
        trees goes on.
        """
        found = objects.get(tree)
        if found is None or found.kind != TREE:
            raise FileSourceError(f"{self._url} sent no tree {tree}")
        data, offset = found.data, 0
        while offset < len(data):
            space = data.find(b" ", offset)
            nul = data.find(b"\0", space + 1)
            if space < 0 or nul < 0 or nul + 21 > len(data):
                raise FileSourceError(f"{self._url} sent a damaged tree {tree}")
            mode = data[offset:space]
            name = data[space + 1 : nul].decode("utf-8", "surrogateescape")
            oid = data[nul + 1 : nul + 21].hex()
            offset = nul + 21
            if mode == b"40000":
                self._walk(objects, oid, f"{prefix}{name}/", files)
            elif mode in _FILE_MODES:
                files[prefix + name] = oid

    def _fetch(self, arguments: Sequence[str]) -> bytes:
        """Return the pack a ``fetch`` of *arguments* gets."""
        body = protocol.command(
            "fetch", ["no-progress", "ofs-delta", *arguments, "done"]
        )
        return protocol.pack_of(self._request("git-upload-pack", body))

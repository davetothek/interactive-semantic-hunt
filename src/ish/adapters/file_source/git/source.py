"""Read a tree of a git repository over HTTP, with no clone.

Version 2 of the git protocol lets a client ask for a commit and its
trees with no file in them, ``filter blob:none`` at a depth of 1, and
then for single files by their ids. That is the partial clone of git,
done in memory: the listing costs one fetch of trees, and each refresh
reads only the files whose id moved. Any host that allows a partial
clone serves it, with no knowledge of the host.
"""

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence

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


class GitSource:
    """List and read the files of one git repository at one commit."""

    def __init__(
        self,
        url: str,
        revision: str = "",
        *,
        request: Request | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url.rstrip("/")
        # A branch, a tag, a full ref, or a commit id. Empty follows the
        # branch HEAD names.
        self._revision = revision
        self._request = request or HttpGit(self._url)
        self._clock = clock
        self._offered: dict[str, str] | None = None
        # The commit, its files by path to blob id, and when it was settled.
        self._settled: tuple[str, dict[str, str], float] | None = None
        self._listed = False
        self._queue: list[str] = []
        self._place: dict[str, int] = {}
        self._blobs: dict[str, bytes] = {}

    @property
    def url(self) -> str:
        """Return the URL of the repository."""
        return self._url

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file of the commit with a stamp made from its blob id."""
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
        if stamp is not None and _OBJECT_ID.fullmatch(stamp.version):
            if stamp.version not in self._blobs:
                self._fetch_ids([stamp.version])
            found = self._blobs.get(stamp.version)
            if found is None:
                raise FileSourceError(f"{self._url} sent no content for {path}")
            return found
        files = self._current()
        oid = files.get(path)
        if oid is None:
            raise FileNotFoundError(f"{path} is not in {self._url}")
        if oid not in self._blobs:
            self._fetch_blobs(path, files)
        found = self._blobs.get(oid)
        if found is None:
            raise FileSourceError(f"{self._url} sent no content for {path}")
        return found

    def prepare(self, paths: Sequence[str]) -> None:
        """Keep the order of the next reads, so each request fetches a batch."""
        self._queue = list(paths)
        self._place = {path: n for n, path in enumerate(self._queue)}

    def _current(self) -> dict[str, str]:
        """Return the files of the settled commit, and settle one first if needed.

        A source that listed keeps the commit of its listing, so a run
        reads every file at the commit it stamped. A source that never
        listed asks again after ``SETTLE_SECONDS``, unless its revision
        is a commit id.
        """
        settled = self._settled
        if settled is not None and (
            self._listed
            or _OBJECT_ID.fullmatch(self._revision)
            or self._clock() - settled[2] < SETTLE_SECONDS
        ):
            return settled[1]
        commit = self._resolve()
        if settled is not None and settled[0] == commit:
            self._settled = (commit, settled[1], self._clock())
            return settled[1]
        files = self._files_of(commit)
        self._settled = (commit, files, self._clock())
        return files

    def _fetch_blobs(self, path: str, files: Mapping[str, str]) -> None:
        """Fetch the blob of *path* and the blobs of the next queued paths."""
        wanted = [files[path]]
        place = self._place.get(path)
        later_paths = self._queue[place + 1 :] if place is not None else []
        for later in later_paths:
            oid = files.get(later)
            if oid is not None and oid not in wanted:
                wanted.append(oid)
            if len(wanted) >= BATCH:
                break
        self._fetch_ids(wanted)

    def _fetch_ids(self, wanted: Sequence[str]) -> None:
        """Fetch the blobs *wanted* names, and keep them in place of the last batch."""
        objects = read_pack(self._fetch([f"want {oid}" for oid in wanted]))
        # Keep one batch at a time, so a run of a large tree holds a
        # batch of files in memory and not the tree.
        self._blobs = {
            oid: made.data for oid, made in objects.items() if made.kind == BLOB
        }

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

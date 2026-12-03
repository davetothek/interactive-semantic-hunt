"""Read the files of a tree, from the disk or from the source the tree comes from.

A tree on a server has a root on this machine, an empty directory that
names it. A path under that root names a file of the source, and every
other path names a file on the disk. Each reader of a file asks here, so
a scan, a preview, and a parser that reads other files all reach a
source the same way.

A source changes while its index waits for the next refresh. Files that
read for a search, and not for a refresh, read each file of a source at
the version the index holds, so a chunk and the text read for it agree.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from ish.application.ports.file_source import FileSource
from ish.application.ports.vector_store import FileStamp

log = logging.getLogger(__name__)

# The stamp an index holds for a file of a source, or None for none.
Indexed = Callable[[Path], FileStamp | None]


class Files:
    """Read a file from the disk, or from the source whose root holds it."""

    def __init__(
        self,
        mounts: Mapping[Path, FileSource] | None = None,
        indexed: Indexed | None = None,
    ) -> None:
        """Read each source of *mounts* under its root.

        With *indexed*, read a file of a source at the version its
        stamp in the index names. Never give it to Files that refresh an
        index, because the refresh must read the newest version.
        """
        self._mounts = dict(mounts or {})
        self._indexed = indexed
        # The last listing of each source, by its root. A run lists a
        # source once and stamps every file from that listing.
        self._listings: dict[Path, dict[Path, FileStamp]] = {}

    @property
    def roots(self) -> tuple[Path, ...]:
        """Return the root of each source, in the order the sources were given."""
        return tuple(self._mounts)

    def mount_of(self, path: Path) -> Path | None:
        """Return the root of the source that holds *path*, or None for the disk."""
        for root in self._mounts:
            if path == root or root in path.parents:
                return root
        return None

    def name_of(self, path: Path) -> str | None:
        """Return *path* as a person names it, or None for a path on the disk.

        Name a path of a source from the name of its tree, the last part
        of its root, such as ``specs/docs/a.adoc``.
        """
        root = self.mount_of(path)
        if root is None:
            return None
        return (Path(root.name) / path.relative_to(root)).as_posix()

    def locate(self, named: Path) -> Path | None:
        """Return the path in a source that *named* gives, or None for no source.

        Read an absolute path under the root of a source as it is, and a
        relative path whose first part names a tree, as ``name_of()``
        writes it. A path on the disk comes first, so the caller asks
        here only for a path the disk does not hold.
        """
        if named.is_absolute():
            return named if self.mount_of(named) is not None else None
        if not named.parts:
            return None
        first, *rest = named.parts
        for root in self._mounts:
            if root.name == first:
                return root.joinpath(*rest)
        return None

    def listing(self, root: Path) -> dict[Path, FileStamp]:
        """List the source at *root* again, and return each file by its full path.

        Raise ``FileSourceError`` when the source cannot give its whole
        listing.
        """
        listed = self._mounts[root].listing()
        found = {root / name: stamp for name, stamp in listed.items()}
        self._listings[root] = found
        return found

    def read_bytes(self, path: Path) -> bytes:
        """Return the content of *path*.

        Raise ``OSError`` when the file cannot be read, and
        ``FileNotFoundError`` when it is not there. Read a file of a
        source at the version its index holds, when Files read that way.
        A server that no longer has that version gives the newest, with
        a warning.
        """
        root = self.mount_of(path)
        if root is None:
            return path.read_bytes()
        if path == root:
            raise IsADirectoryError(f"{path} is the root of a source, not a file")
        source = self._mounts[root]
        name = path.relative_to(root).as_posix()
        stamp = self._indexed(path) if self._indexed is not None else None
        if stamp is None:
            return source.read(name)
        try:
            return source.read(name, stamp)
        except OSError as exc:
            # Newer text beats none, and the next refresh brings the
            # index to it.
            log.warning(
                "Cannot read %s as the index holds it: %s. Reading the newest "
                "version, whose lines can differ.",
                self.name_of(path),
                exc,
            )
            return source.read(name)

    def stamp(self, path: Path) -> FileStamp:
        """Return the stamp of *path*, which changes when its content changes.

        Stamp a file of a source from its last listing, and list the
        source first when there is none. Raise ``FileNotFoundError`` for
        a file that is not there, and ``OSError`` when nobody can tell.
        """
        root = self.mount_of(path)
        if root is None:
            info = path.stat()
            return FileStamp(mtime_ns=info.st_mtime_ns, size=info.st_size)
        listed = self._listings.get(root)
        if listed is None:
            listed = self.listing(root)
        stamp = listed.get(path)
        if stamp is None:
            raise FileNotFoundError(f"{path} is not in the source {self.url_of(root)}")
        return stamp

    def version(self, path: Path) -> FileStamp | None:
        """Return the stamp of *path* for a cache, or None when it costs a listing.

        A reader that keeps the text of a file asks this before it uses
        the copy it holds. Give the stamp the index holds for a file of a
        source, when Files read that way. Otherwise a file of a source
        with no listing yet has no stamp to give without one, and a
        listing of a large tree takes seconds. Raise ``OSError`` as
        ``stamp()`` does.
        """
        root = self.mount_of(path)
        if root is not None and self._indexed is not None:
            held = self._indexed(path)
            if held is not None:
                return held
        if root is not None and root not in self._listings:
            return None
        return self.stamp(path)

    def exists(self, path: Path) -> bool:
        """Return True unless *path* is known to be gone.

        Treat an error that is not ``FileNotFoundError`` as "cannot
        tell" and keep the file, so a directory that turns unreadable, or
        a source that is down, does not empty the index.
        """
        try:
            self.stamp(path)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def prepare(self, paths: Sequence[Path]) -> None:
        """Tell each source which of its files the next reads ask for, in order."""
        for root, source in self._mounts.items():
            mine = [
                p.relative_to(root).as_posix()
                for p in paths
                if p != root and root in p.parents
            ]
            if mine:
                source.prepare(mine)

    def url_of(self, root: Path) -> str:
        """Return the address of the source at *root*."""
        return self._mounts[root].url

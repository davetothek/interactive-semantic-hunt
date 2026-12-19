"""Read the files of a tree, from the disk or from the source the tree comes from.

A tree on a server has a root on this machine, an empty directory that
names it. A path under that root names a file of the source, and every
other path names a file on the disk. The roots sit under one base, and
the path of a root under the base is the name of its source. A
directory on the disk can have a name too, a place. A folder of names
is a directory under the base, and it holds the sources of both kinds
whose names start with it. Each reader of a file asks here, so a scan,
a preview, and a parser that reads other files all reach a source the
same way.

A source changes while its index waits for the next refresh. Files that
read for a search, and not for a refresh, read each file of a source at
the version the index holds, so a chunk and the text read for it agree.
"""

import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ish.application.ports.file_source import FileSource
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)

# The stamp an index holds for a file of a source, or None for none.
Indexed = Callable[[Path], FileStamp | None]


@dataclass(frozen=True, slots=True)
class Readable:
    """What ``readable()`` decides of a path: the path to read, and whether to.

    *path* is the path with each ``..`` taken out. *allowed* says it may
    be read. *mounted* says it names a file of a tree on a server.
    """

    path: Path
    allowed: bool
    mounted: bool = False


def readable(path: Path, *, trees: Sequence[Path], sources: Sequence[Path]) -> Readable:
    """Decide whether *path*, which a record that anyone may write names, may be read.

    A kept chat is such a record. Take each ``..`` out first. A path under
    a root of *sources* names a file of a tree on a server, which only its
    server gives, so allow it as it is. Resolve any other path, its links
    too, and allow it only under one of *trees*: the tree a session reads,
    and the tree of each index that a search there reads.
    """
    named = Path(os.path.normpath(path))
    if any(named == root or root in named.parents for root in sources):
        return Readable(named, True, mounted=True)
    real = named.resolve()
    allowed = any(real.is_relative_to(Path(tree).resolve()) for tree in trees)
    return Readable(named, allowed)


class Files:
    """Read a file from the disk, or from the source whose root holds it."""

    def __init__(
        self,
        mounts: Mapping[Path, FileSource] | None = None,
        indexed: Indexed | None = None,
        base: Path | None = None,
        places: Mapping[Path, str] | None = None,
        labels: Mapping[Path, Sequence[str]] | None = None,
    ) -> None:
        """Read each source of *mounts* under its root.

        With *indexed*, read a file of a source at the version its
        stamp in the index names. Never give it to Files that refresh an
        index, because the refresh must read the newest version. *base*
        is the directory that holds every root. With none, it is the
        directory that holds the parent of each root. *places* names
        each directory on the disk that has a name. *labels* gives the
        labels of a root of a source or of a place.
        """
        self._mounts = dict(mounts or {})
        self._indexed = indexed
        if base is None and self._mounts:
            base = Path(os.path.commonpath([root.parent for root in self._mounts]))
        # With no source, no path is under the base.
        self._base = base or Path()
        self._places = dict(places or {})
        self._labels = {
            root: frozenset(given) for root, given in (labels or {}).items()
        }
        names = {root: root.relative_to(self._base).as_posix() for root in self._mounts}
        self._names = names | self._places
        # Where each name would sit under the base, and the root it names.
        self._spots = {self._base / name: root for root, name in self._names.items()}
        # The last listing of each source, by its root. A run lists a
        # source once and stamps every file from that listing.
        self._listings: dict[Path, dict[Path, FileStamp]] = {}

    @property
    def roots(self) -> tuple[Path, ...]:
        """Return the root of each source, in the order the sources were given."""
        return tuple(self._mounts)

    @property
    def places(self) -> tuple[Path, ...]:
        """Return each directory on the disk that has a name."""
        return tuple(self._places)

    @property
    def named(self) -> tuple[Path, ...]:
        """Return the root of each source and each place: every root with a name."""
        return tuple(self._names)

    def mount_of(self, path: Path) -> Path | None:
        """Return the root of the source that holds *path*, or None for the disk."""
        for root in self._mounts:
            if path == root or root in path.parents:
                return root
        return None

    def virtual(self, path: Path) -> bool:
        """Return True for a path in a tree on a server, or for a folder of names.

        No directory of this machine holds such a path, so no
        repository does, and only a refresh of its sources asks a
        server about it.
        """
        if self.mount_of(path) is not None:
            return True
        base = self._base
        return (path == base or base in path.parents) and bool(self.held_by(path))

    def held_by(self, folder: Path) -> list[Path]:
        """Return the root of each source and place whose name is in *folder*.

        *folder* is a directory under the base, such as the one
        ``locate()`` gives for ``hwe``.
        """
        return [
            root
            for spot, root in self._spots.items()
            if spot == folder or folder in spot.parents
        ]

    def name_of(self, path: Path) -> str | None:
        """Return *path* as a person names it, or None for a path with no name.

        Name a path from the name of the source or the place that holds
        it, such as ``specs/docs/a.adoc`` or ``hwe/specs/docs/a.adoc``.
        A place inside another place gives the name of the inner one.
        """
        root = self.mount_of(path) or self._place_of(path)
        if root is None:
            return None
        return (Path(self._names[root]) / path.relative_to(root)).as_posix()

    def locate(self, named: Path) -> Path | None:
        """Return the path that *named* gives, or None for a path with no name.

        Read an absolute path in a tree on a server, or of a folder of
        names, as it is. Read a relative path as ``name_of()`` writes
        it: ``hwe/specs/docs`` names a directory of a source or a place,
        and ``hwe`` names the folder that holds every source and place
        whose name starts with it. A path on the disk comes first, so
        the caller asks here only for a path the disk does not hold.
        """
        if named.is_absolute():
            return named if self.virtual(named) else None
        if not named.parts:
            return None
        for root, name in self._places.items():
            parts = Path(name).parts
            if named.parts[: len(parts)] == parts:
                return root.joinpath(*named.parts[len(parts) :])
        spot = self._base.joinpath(*named.parts)
        return spot if self.virtual(spot) else None

    def find(self, path: Path) -> Path | None:
        """Return the path a person gave, on the disk or by the name of a source.

        A path on the disk comes first. A relative path that starts with
        the name of a source names a place in it, such as ``specs/docs``,
        and a folder of names, such as ``hwe``, names every source in
        it. Return None for a path that is neither.
        """
        if path.exists():
            return path
        return self.locate(path)

    def labels_of(self, path: Path) -> frozenset[str]:
        """Return the labels of *path*: those of every root that holds it.

        A place inside another place has the labels of both.
        """
        found: frozenset[str] = frozenset()
        for root, labels in self._labels.items():
            if path == root or root in path.parents:
                found |= labels
        return found

    def _place_of(self, path: Path) -> Path | None:
        """Return the innermost place on the disk that holds *path*, or None."""
        holding = [r for r in self._places if path == r or r in path.parents]
        if not holding:
            return None
        return max(holding, key=lambda root: len(root.parts))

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
        """Tell each source which of its files the next reads ask for, in order.

        Give the stamp the index holds for each, when Files read that
        way, so a source fetches those versions together.
        """
        for source, names, stamps in self._by_source(paths):
            if stamps is None:
                source.prepare(names)
            else:
                source.prepare(names, stamps)

    def prefetch(self, paths: Sequence[Path]) -> None:
        """Let each source get its files of *paths* now, in as few requests as it can.

        A question reads these files next. Ask for the version the index
        holds, when Files read that way. Do nothing for a file on the
        disk. A read of a file that the source did not get fails as it
        does with no prefetch.
        """
        for source, names, stamps in self._by_source(paths):
            if stamps is None:
                source.prefetch(names)
            else:
                source.prefetch(names, stamps)

    def _by_source(
        self, paths: Sequence[Path]
    ) -> list[tuple[FileSource, list[str], dict[str, FileStamp] | None]]:
        """Return each source with its names of *paths*, in order, and their stamps.

        Give the stamps the index holds, or None when Files do not read
        the indexed versions.
        """
        found: list[tuple[FileSource, list[str], dict[str, FileStamp] | None]] = []
        for root, source in self._mounts.items():
            mine = [p for p in paths if p != root and root in p.parents]
            if not mine:
                continue
            names = [p.relative_to(root).as_posix() for p in mine]
            if self._indexed is None:
                found.append((source, names, None))
                continue
            stamps = {}
            for path, name in zip(mine, names, strict=True):
                stamp = self._indexed(path)
                if stamp is not None:
                    stamps[name] = stamp
            found.append((source, names, stamps))
        return found

    def url_of(self, root: Path) -> str:
        """Return the address of the source at *root*."""
        return self._mounts[root].url

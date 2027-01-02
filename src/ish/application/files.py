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

import copy
import hashlib
import logging
import os
import stat
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from ish.application.beneath import (
    directories_beneath,
    open_beneath,
    open_found,
    open_regular,
    real_path,
)
from ish.application.ports.file_source import (
    Caching,
    Credited,
    FileSource,
    Labeled,
    WebOriginal,
)
from ish.application.ports.parser import MAX_FILE_BYTES
from ish.domain.address import credit_text
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)

# The stamp an index holds for a file of a source, or None for none.
Indexed = Callable[[Path], FileStamp | None]

# What the sources answered in one question about labels, by the root of each.
LabelsGiven = dict[Path, Mapping[str, Sequence[str]]]

# The bytes at the start of a file past the bound of a read that the read
# keeps. The one chunk of such a file shows less than this.
HEAD_BYTES = 256 * 1024


class FileTooLarge(OSError):
    """Report a file that holds more bytes than ish reads of one file.

    The error is an ``OSError``, so each reader that goes on past a file
    it cannot read goes on past this one.

    Attributes:
        head: The start of the file, or nothing when only its size is known.
        stamp: The stamp of the file, which ``read_stamped()`` sets.
    """

    def __init__(self, size: int, most: int, head: bytes = b"") -> None:
        super().__init__(
            f"The file holds {size:,} bytes, and ish reads at most {most:,}"
        )
        self.head = head
        self.stamp = FileStamp(0, 0)


def read_all(handle: BinaryIO, most: int | None = None) -> bytes:
    """Return the bytes of the open file *handle*, or raise ``FileTooLarge``.

    *most* is the bound, and ``MAX_FILE_BYTES`` when it is None. Ask the
    file for its size before the read. Read at most one byte past the
    bound, because a file can grow while it is read.
    """
    most = most or MAX_FILE_BYTES
    size = os.fstat(handle.fileno()).st_size
    if size > most:
        raise FileTooLarge(size, most, handle.read(HEAD_BYTES))
    data = handle.read(size + 1)
    if len(data) > size:
        data += handle.read(most + 1 - len(data))
    return _bounded(data, most)


def _bounded(data: bytes, most: int) -> bytes:
    """Return *data*, or raise ``FileTooLarge`` past *most* bytes."""
    if len(data) > most:
        raise FileTooLarge(len(data), most, data[:HEAD_BYTES])
    return data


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


def _under(path: Path, trees: Sequence[Path]) -> bool:
    """Return whether *path* is one of *trees* or lies under one."""
    return any(path == tree or tree in path.parents for tree in trees)


def held_file(
    name: str,
    *,
    base: Path,
    files: "Files",
    held: Collection[Path],
    trees: Sequence[Path],
) -> Path | None:
    """Return the file that *name* gives, when an index holds it, or None.

    *name* is a path as a reply of a server writes it: from *base*, from
    the name of a source or a place, such as ``specs/docs/a.adoc``, or
    whole for a file outside *base*. Take each ``..`` out first. *held*
    is each file that holds a chunk of an index, so a name never gives
    a file that no result can name. A file on the disk must also be
    ``readable()`` from *trees*, the trees a search reads, so a link
    that points out of them gives nothing. A file of a tree on a server
    must lie at or under one of *trees* too: the index of a parent tree
    holds files outside the tree of this session.
    """
    given = Path(name)
    found = [base / given]
    located = files.locate(given)
    if located is not None:
        found.append(located)
    for path in found:
        clean = Path(os.path.normpath(path))
        if clean not in held:
            continue
        found_at = readable(clean, trees=trees, sources=files.roots)
        if found_at.mounted and not _under(clean, trees):
            continue
        if found_at.allowed:
            return clean
    return None


class Holders:
    """Find which of some directories holds a path.

    Compare the text of the paths. A grep and a search ask for each file of a large
    tree, and ``Path.parents`` makes an object for each directory above a file.
    """

    def __init__(self, roots: Iterable[Path]) -> None:
        """Look in *roots*, in their order."""
        texts = ((os.path.normcase(root), root) for root in roots)
        self._roots = [(text, os.path.join(text, ""), root) for text, root in texts]

    def of(self, path: Path) -> Path | None:
        """Return the first directory that is *path* or holds it, or None."""
        text = os.path.normcase(path)
        for own, top, root in self._roots:
            if text == own or text.startswith(top):
                return root
        return None


class Files:
    """Read a file from the disk, or from the source whose root holds it."""

    def __init__(
        self,
        mounts: Mapping[Path, FileSource] | None = None,
        indexed: Indexed | None = None,
        base: Path | None = None,
        places: Mapping[Path, str] | None = None,
        labels: Mapping[Path, Sequence[str]] | None = None,
        credits: Mapping[Path, str] | None = None,
    ) -> None:
        """Read each source of *mounts* under its root.

        With *indexed*, read a file of a source at the version its
        stamp in the index names. Never give it to Files that refresh an
        index, because the refresh must read the newest version. *base*
        is the directory that holds every root. With none, it is the
        directory that holds the parent of each root. *places* names
        each directory on the disk that has a name. *labels* gives the
        labels of a root of a source or of a place, and *credits* the
        credit that the user wrote for one.
        """
        self._mounts = dict(mounts or {})
        self._holders = Holders(self._mounts)
        self._indexed = indexed
        if base is None and self._mounts:
            base = Path(os.path.commonpath([root.parent for root in self._mounts]))
        # With no source, no path is under the base.
        self._base = base or Path()
        self._places = dict(places or {})
        self._labels = {
            root: frozenset(given) for root, given in (labels or {}).items()
        }
        # Each source that can give labels itself, with its root and the start
        # of the path of each of its files. A filter compares the text of a path,
        # because it can judge each file of a large tree.
        self._labeled = [
            (root, f"{root.as_posix()}/", source)
            for root, source in self._mounts.items()
            if isinstance(source, Labeled)
        ]
        self._credits = dict(credits or {})
        names = {root: root.relative_to(self._base).as_posix() for root in self._mounts}
        self._names = names | self._places
        # Where each name would sit under the base, and the root it names.
        self._spots = {self._base / name: root for root, name in self._names.items()}
        # The last listing of each source, by its root. A run lists a
        # source once and stamps every file from that listing.
        self._listings: dict[Path, dict[Path, FileStamp]] = {}
        # What a read of the disk stays in, or None to follow each link.
        self._within: Within | None = None

    def guarded(self, within: "Within") -> "Files":
        """Return the same files, with each read of the disk kept in *within*.

        A server over HTTP judges the path of a chunk and reads its text
        later. A link can replace the file, or a directory above it, in
        between. So each read judges the path again and opens the file
        that it judged, as ``Within.open()`` does. A file that lies
        outside raises ``PermissionError``. The two share each source and
        its listing.
        """
        files = copy.copy(self)
        files._within = within
        return files

    def at(self, stamps: Mapping[Path, FileStamp]) -> "Files":
        """Return the same files, with each read of a source at its version in *stamps*.

        Read a path that *stamps* does not hold as these files do. A reader of
        many files takes the stamps of an index once, and not once for each read.
        The two share each source and its listing.
        """
        files = copy.copy(self)
        otherwise = self._indexed

        def version(path: Path) -> FileStamp | None:
            stamp = stamps.get(path)
            if stamp is None and otherwise is not None:
                return otherwise(path)
            return stamp

        files._indexed = version
        return files

    @property
    def is_guarded(self) -> bool:
        """Return True when ``guarded()`` made these files."""
        return self._within is not None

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
        return self._holders.of(path)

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

    def root_of(self, name: str) -> Path | None:
        """Return the root of the source or the place called *name*, or None."""
        return self._spots.get(self._base / name)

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

    def labels_of(self, path: Path, given: LabelsGiven | None = None) -> frozenset[str]:
        """Return the labels of *path*: those of every root that holds it, and its own.

        A place inside another place has the labels of both. The source that
        holds *path* can give the file labels of its own. That question can
        import a package.

        Give each call of one question the same *given*, which is empty at
        first, so each source answers once for all paths. Keep it no longer than
        the question, because a refresh of another process can bring new labels.
        """
        found: frozenset[str] = frozenset()
        for root, labels in self._labels.items():
            if path == root or root in path.parents:
                found |= labels
        whole = path.as_posix()
        for root, top, source in self._labeled:
            if whole.startswith(top):
                given = {} if given is None else given
                if root not in given:
                    given[root] = source.labels()
                found = found.union(given[root].get(whole[len(top) :], ()))
        return found

    def labels_given(self, held: Callable[[Path], Collection[str]]) -> frozenset[str]:
        """Return each label that a source gives to a file of *held* itself.

        *held* gives the text of each path that the index of a root holds. The label
        of another file finds nothing. An option can also keep that file out of the
        index, and a client of a server then learns nothing of its subject.

        The question can import a package. It reads no index for a source with no
        label.
        """
        found: set[str] = set()
        for root, _top, source in self._labeled:
            answer = source.labels()
            if not answer:
                continue
            # The index holds a path as the platform writes it.
            paths, top = held(root), os.path.join(root, "")
            for path, labels in answer.items():
                if not found.issuperset(labels) and (
                    top + path.replace("/", os.sep) in paths
                ):
                    found.update(labels)
        return frozenset(found)

    def credit_of(self, path: Path) -> str:
        """Return the credit that a text of *path* asks for, or "" for none.

        It is one line that is safe to show: ``credit_text()`` cleans it,
        bounds it, and takes the password of a URL out. The credit of the user
        wins over the credit that the source itself gives. Asking a source of a
        package can import that package.

        A place inside another place with a credit has the credit of the inner
        one, when it has one. A source on a server is in no place, although
        its root can be in the directory of one.
        """
        mount = self.mount_of(path)
        if mount in self._credits:
            return credit_text(self._credits[mount])
        if mount is not None:
            source = self._mounts[mount]
            return credit_text(source.credit) if isinstance(source, Credited) else ""
        holding = [r for r in self._credits if path == r or r in path.parents]
        if not holding:
            return ""
        return credit_text(self._credits[max(holding, key=lambda r: len(r.parts))])

    def web_original(self, path: Path) -> bool:
        """Return True when the original of *path* is a web page, not a file.

        Only a source on a server can say so, for each of its files. Asking a
        source of a package can import that package.
        """
        mount = self.mount_of(path)
        source = None if mount is None else self._mounts[mount]
        return isinstance(source, WebOriginal) and source.web_original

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

    def open(self, path: Path) -> BinaryIO:
        """Open the file of the disk at *path* for a read, or raise ``OSError``."""
        if self._within is None:
            return open_regular(path)
        return self._within.open(path)[0]

    def read_bytes(self, path: Path, most: int | None = None) -> bytes:
        """Return the content of *path*.

        Raise ``OSError`` when the file cannot be read,
        ``FileNotFoundError`` when it is not there, and ``FileTooLarge``
        when it holds more than *most* bytes, or more than
        ``MAX_FILE_BYTES`` when *most* is None. Read a file of a
        source at the version its index holds, when Files read that way.
        A server that no longer has that version gives the newest, with
        a warning.
        """
        root = self.mount_of(path)
        if root is None:
            with self.open(path) as handle:
                return read_all(handle, most)
        if path == root:
            raise IsADirectoryError(f"{path} is the root of a source, not a file")
        most = most or MAX_FILE_BYTES
        source = self._mounts[root]
        name = path.relative_to(root).as_posix()
        stamp = self._indexed(path) if self._indexed is not None else None
        # Refuse a large file before the server sends it. A stamp with a
        # version, such as the id of a git blob, holds no count of bytes,
        # so the read measures that file.
        known = stamp or self._listings.get(root, {}).get(path)
        if known and not known.version and known.size > most:
            raise FileTooLarge(known.size, most)
        if stamp is None:
            return _bounded(source.read(name), most)
        try:
            data = source.read(name, stamp)
        except TimeoutError:
            # The newest version comes from the same silent server.
            raise
        except OSError as exc:
            # Newer text beats none, and the next refresh brings the
            # index to it.
            log.warning(
                "Cannot read %s as the index holds it: %s. Reading the newest "
                "version, whose lines can differ.",
                self.name_of(path),
                exc,
            )
            data = source.read(name)
        return _bounded(data, most)

    def read_stamped(
        self, path: Path, top: Path, most: int | None = None
    ) -> tuple[bytes, FileStamp]:
        """Return the content of *path* for an index run of *top*, and its stamp.

        The stamp is the stamp of the file that was read. A link that
        comes while the run reads, and goes again, then never leaves the
        text of its file under the stamp of the file of the tree. Raise
        ``OSError`` as ``read_bytes()`` does, and for a file with a link
        to a directory on the way, because a run enters no such link. *most*
        is the bound of ``read_bytes()``. The ``FileTooLarge`` of a large
        file carries its stamp.
        """
        if self.mount_of(path) is not None:
            try:
                return self.read_bytes(path, most), self.stamp(path)
            except FileTooLarge as exc:
                exc.stamp = self.stamp(path)
                raise
        if self._within is None:
            handle, real = open_found(top, path)
        else:
            handle, real = self._within.open(path)
        with handle:
            stamp = _stamp(os.fstat(handle.fileno()), path, real)
            try:
                return read_all(handle, most), stamp
            except FileTooLarge as exc:
                exc.stamp = stamp
                raise

    def stamp(self, path: Path) -> FileStamp:
        """Return the stamp of *path*, which changes when its content changes.

        Stamp a file of a source from its last listing, and list the
        source first when there is none. Raise ``FileNotFoundError`` for
        a file that is not there, and ``OSError`` when nobody can tell.
        """
        root = self.mount_of(path)
        if root is None:
            return self._on_disk(path)
        listed = self._listings.get(root)
        if listed is None:
            listed = self.listing(root)
        stamp = listed.get(path)
        if stamp is None:
            raise FileNotFoundError(f"{path} is not in the source {self.url_of(root)}")
        return stamp

    def _on_disk(self, path: Path) -> FileStamp:
        """Return the stamp of the file of the disk at *path*.

        The size of a file outside is no answer either, so guarded files
        ask the file that they opened.
        """
        if self._within is not None:
            handle, real = self._within.open(path)
            with handle:
                return _stamp(os.fstat(handle.fileno()), path, real)
        info = path.stat(follow_symlinks=False)
        if not stat.S_ISLNK(info.st_mode):
            return _stamp(info, path, path)
        return _stamp(path.stat(), path, real_path(path))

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

    def drop_fetched(self, root: Path | None) -> None:
        """Let the source at *root* forget the files that it keeps, if it keeps any."""
        source = None if root is None else self._mounts[root]
        if isinstance(source, Caching):
            source.drop()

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


class Within:
    """Tell whether a path, resolved, lies in one of some trees or in a source.

    This is the one rule of what a server over HTTP serves, and of what an
    include may read: each of the trees, each place of the ``sources``
    option, and each tree on a server of that option. A folder of names
    holds sources alone, so it passes too. Resolve the trees once.
    """

    def __init__(self, trees: Sequence[Path], files: Files) -> None:
        """Pass a path in *trees* or in a source or a place of *files*."""
        self._virtual = files.virtual
        self._trees = _all_real(trees)
        self.roots = self._trees | _all_real(files.places)
        # The outermost root first, which ``_judged()`` starts from.
        self._tops = Holders(sorted(self.roots, key=lambda root: len(root.parts)))
        # Names what an include may read, and gives no path away. The name
        # of a directory can be any bytes but NUL, a line end included.
        named = sorted(os.fsencode(root) for root in (*self.roots, *files.roots))
        self.mark = hashlib.sha256(b"\0".join(named)).hexdigest()[:16]

    def __call__(self, path: Path) -> Path | None:
        """Return *path* resolved when it lies inside, or None.

        Resolve each ``..`` and each link first, because a link in a tree
        can point out of it. A path that cannot be resolved, such as one
        with a NUL or a loop of links, is not inside.
        """
        real = _real(path)
        return real if real is not None and self.holds(real) else None

    def holds(self, real: Path) -> bool:
        """Return True when *real*, a path with no link in it, lies inside."""
        return self._virtual(real) or self._tops.of(real) is not None

    def in_a_tree(self, real: Path) -> bool:
        """Return True when *real* lies in one of the trees, whatever the sources."""
        return any(real.is_relative_to(tree) for tree in self._trees)

    def open(self, path: Path) -> tuple[BinaryIO, Path]:
        """Open the file of the disk at *path* for a read, when it lies inside.

        Judge the real path, then open that path with no link on the way,
        so the open file is the file that this judged. Return that path
        with it. Raise ``PermissionError`` for a file outside, and
        ``OSError`` for a file that cannot be read.
        """
        top, real = self._judged(path)
        return open_beneath(top, real), real

    def directories(self, path: Path) -> list[str]:
        """Return the name of each directory in *path*, when *path* lies inside.

        Give the name of a link to a directory too, wherever it leads.
        Raise ``PermissionError`` for a directory outside, and
        ``OSError`` for a directory that cannot be listed.
        """
        return directories_beneath(*self._judged(path))

    def _judged(self, path: Path) -> tuple[Path, Path]:
        """Return the root to start from for *path*, and *path* resolved.

        Start from the outermost root that holds it, because a link can
        replace the root of a tree inside another tree. Raise
        ``PermissionError`` for a path outside, and do not name the path.
        """
        real = _real(path)
        top = None if real is None else self._tops.of(real)
        if real is None or top is None:
            raise PermissionError("The file lies outside what may be read")
        return top, real


def includes_within(trees: Sequence[Path], files: Files) -> Within:
    """Return what the includes of the files of *trees* may read.

    A tree can be one file, which someone indexed alone. Its includes
    then read from the directory that holds it.
    """
    return Within([tree.parent if tree.is_file() else tree for tree in trees], files)


class Confined:
    """Read the files that a parser asks for, and only inside *within*.

    An AsciiDoc file includes any path its writer names, and the text
    enters the index and the replies under the path of the including
    file. So each read judges the real path of the included file first.
    A refused file reads as one that cannot be read, whether it exists or
    not, and the error names no path.

    Keep each refused path in ``refused``, so a run counts them once. Set
    ``left`` when a path leads out of the trees, so that the ``sources``
    option decides whether it reads. A run clears it before each parse,
    and stores ``mark`` with a file whose includes left the trees.
    """

    def __init__(self, files: Files, within: Within) -> None:
        """Read through *files* each path that *within* passes."""
        self._files = files
        # The files of a server keep to what it serves already.
        self._opened = files if files.is_guarded else files.guarded(within)
        self._within = within
        self.refused: set[Path] = set()
        self.left = False

    @property
    def mark(self) -> str:
        """Return the name of what an include may read."""
        return self._within.mark

    def read_bytes(self, path: Path) -> bytes:
        """Return the content of *path*, or raise ``OSError``.

        A link can replace the file between the judgment and the read, so
        the read opens the file that it judged.
        """
        return self._opened.read_bytes(self._inside(path))

    def version(self, path: Path) -> object:
        """Return the stamp of *path* for a cache, or raise ``OSError``."""
        return self._files.version(self._inside(path))

    def prefetch(self, paths: Sequence[Path]) -> None:
        """Let each source get its files of *paths*, without a refused one.

        Only a source gets a file ahead, so judge nothing without one.
        """
        if self._files.roots:
            self._files.prefetch([path for path in paths if self._within(path)])

    def _inside(self, path: Path) -> Path:
        """Return *path* resolved, or raise ``PermissionError`` when it is outside."""
        real = self._within(path)
        if real is None or not self._within.in_a_tree(real):
            self.left = True
        if real is None:
            if path not in self.refused:
                self.refused.add(path)
                log.debug("Leave out %s, which lies outside what may be read", path)
            raise PermissionError("The file lies outside what an include may read")
        return real


def served(path: Path, *, trees: Sequence[Path], files: Files) -> Path | None:
    """Return *path* resolved when a server over HTTP serves it, or None.

    A client on another machine names a path of the server, so the server
    reads only what it serves: *trees* and the sources of *files*, as
    ``Within`` decides. Return the resolved path, so the caller reads the
    path that this function checked.
    """
    return Within(trees, files)(path)


def find_served(path: Path, *, trees: Sequence[Path], files: Files) -> Path | None:
    """Return the path a client gave, resolved, when a server over HTTP serves it.

    Read *path* as ``Files.find()`` does: a path on the disk first, then
    a place by its name, such as ``specs/docs``. Ask ``served()`` before
    the disk says whether the path exists. A refused path then costs the
    same work whether it exists or not, so the time of a reply tells a
    client nothing of the disk. Return None for a path that is not served
    or not there. Raise what ``Path.exists()`` raises.
    """
    on_disk = served(path, trees=trees, files=files)
    if on_disk is not None and on_disk.exists():
        return on_disk
    named = files.locate(path)
    return None if named is None else served(named, trees=trees, files=files)


# How long a directory stays new after a change. A file system stamps a
# change with a coarse clock, so a second change in the same tick leaves
# the time of the directory as it was. A directory changed less than this
# before its read is read again in each call. The time of change is the
# ctime, because any user can set the mtime back and no user can set the
# ctime. On Windows, st_ctime_ns is the time of creation.
RECENT_NS = 2_000_000_000

# What one call finds of a directory: in a served tree with no link on
# the way down to it, in a tree on a server, or neither, so a path in it
# is resolved.
_PLAIN, _MOUNTED, _RESOLVE = "plain", "mounted", "resolve"

# The device, the inode, the mtime, and the ctime of a directory.
_Stamp = tuple[int, int, int, int]


class Served:
    """Tell, path by path, whether a server over HTTP serves a path.

    This is the one gate of what a server over HTTP sends. Each chunk, each
    path, and each count that a tool gives comes through it. The answer is
    the answer of ``served()``, at a lower cost: a listing asks once for
    each chunk, and a resolve costs a system call for each part of a path.

    Decide a path inside a served tree from its parts. Its file and each
    directory between it and the tree must be no link and no junction, so
    a path with either on the way is resolved, and so is a path outside
    every tree and a path with a ``..``.
    Resolve the served trees once. Keep each answer from one call to the
    next while each directory it read stays as it was: ``forget()`` starts
    a call, and the call checks the stamp of each directory again. A link
    made in a tree after the scan changes its directory, so the next call
    judges the path again.
    """

    def __init__(
        self,
        trees: Sequence[Path],
        files: Files,
        clock: Callable[[], int] = time.time_ns,
    ) -> None:
        """Serve *trees* and the sources of *files*, and read the time from *clock*."""
        # The rule itself, which the includes of a served file obey too.
        self.within = Within(trees, files)
        self._clock = clock
        self._roots = self.within.roots
        self._mounts = frozenset(files.roots)
        # Kept from call to call: each answer with the directory that it
        # read and the call that made it, and the links of each directory.
        self._answers: dict[Path, tuple[bool, Path | None, int]] = {}
        self._links: dict[Path, tuple[_Stamp, frozenset[str] | None]] = {}
        self._call = 0
        self._forget_call()

    def forget(self) -> None:
        """Start a call: check each directory again before an answer is used."""
        self._call += 1
        self._forget_call()

    def _forget_call(self) -> None:
        """Drop what the disk said in the last call."""
        self._states: dict[Path, str] = {}
        self._stamps: dict[Path, _Stamp | None] = {}
        self._read: dict[Path, tuple[frozenset[str] | None, bool]] = {}
        self._steadies: dict[Path, bool] = {}

    def __call__(self, path: Path) -> bool:
        """Return True when the server serves *path*, links included.

        A listing asks once for each chunk, so the common case is one
        lookup of the path and one of its directory.
        """
        kept = self._answers.get(path)
        if kept is not None:
            answer, parent, call = kept
            if call == self._call:
                return answer
            if parent is not None:
                steady = self._steadies.get(parent)
                if steady is None:
                    steady = self._steady(parent)
                if steady:
                    return answer
        answer, parent = self._judge(path)
        self._answers[path] = (answer, parent, self._call)
        return answer

    def _judge(self, path: Path) -> tuple[bool, Path | None]:
        """Return the answer for *path*, and its directory when the answer keeps.

        An answer that a resolve gave rests on more than one directory,
        so it holds for this call alone.
        """
        if path in self._roots:
            return True, None
        if path.name == "..":
            return self._resolved(path), None
        parent = path.parent
        state = self._state(parent)
        if state == _MOUNTED:
            return True, parent
        if state == _PLAIN:
            links, _same = self._links_of(parent)
            if links is not None and path.name not in links:
                return True, parent
        return self._resolved(path), None

    def _steady(self, directory: Path) -> bool:
        """Return True when an answer that *directory* gave in a past call holds."""
        state = self._state(directory)
        steady = state == _MOUNTED or (state == _PLAIN and self._links_of(directory)[1])
        self._steadies[directory] = steady
        return steady

    def _state(self, directory: Path) -> str:
        """Return what this call finds of *directory*, from its parts and the disk.

        Look for a ``..`` before a root of a source, because a ``..``
        below that root can name a path out of it.
        """
        state = self._states.get(directory)
        if state is not None:
            return state
        parent = directory.parent
        if directory in self._roots:
            state = _PLAIN
        elif parent == directory or directory.name == "..":
            state = _RESOLVE
        elif directory in self._mounts:
            state = _MOUNTED
        else:
            above = self._state(parent)
            if above == _MOUNTED:
                state = _MOUNTED
            elif above == _PLAIN and self._stamp(directory) is not None:
                state = _PLAIN
            else:
                state = _RESOLVE
        self._states[directory] = state
        return state

    def _stamp(self, directory: Path) -> _Stamp | None:
        """Return the stamp of *directory* in this call.

        Return None for a link, for a junction, for a path that is no
        directory, and for an error.
        """
        if directory in self._stamps:
            return self._stamps[directory]
        try:
            info = os.lstat(directory)
        except (OSError, ValueError):
            found = None
        else:
            # A junction of Windows is a directory to S_ISDIR, and it can
            # point out of the tree as a link can.
            plain = stat.S_ISDIR(info.st_mode) and not os.path.isjunction(directory)
            found = (
                (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
                if plain
                else None
            )
        self._stamps[directory] = found
        return found

    def _links_of(self, directory: Path) -> tuple[frozenset[str] | None, bool]:
        """Return the names of the links in *directory*, and whether they are as before.

        Read the directory once a call. Keep what it held while its stamp
        stays, unless it changed less than ``RECENT_NS`` before the read.
        Return None for a directory that cannot be read.
        """
        read = self._read.get(directory)
        if read is not None:
            return read
        stamp = self._stamp(directory)
        kept = self._links.get(directory)
        if stamp is not None and kept is not None and kept[0] == stamp:
            read = (kept[1], True)
        else:
            links = _links_in(directory) if stamp is not None else None
            if stamp is not None and self._clock() - stamp[3] > RECENT_NS:
                self._links[directory] = (stamp, links)
            else:
                self._links.pop(directory, None)
            read = (links, False)
        self._read[directory] = read
        return read

    def _resolved(self, path: Path) -> bool:
        """Return True when *path*, resolved, is in a served tree or a source."""
        return self.within(path) is not None


def _stamp(info: os.stat_result, path: Path, real: Path) -> FileStamp:
    """Return the stamp of the file at *real*, which *path* names.

    A link and a file that replaces it can have one mtime and one size.
    So the version of a link names the file that it leads to. Give no
    path away, because the version enters the index. A path that is no
    link has no version.
    """
    version = ""
    if real != path:
        version = hashlib.sha256(os.fsencode(real)).hexdigest()[:16]
    return FileStamp(info.st_mtime_ns, info.st_size, version)


def _all_real(paths: Sequence[Path]) -> frozenset[Path]:
    """Return each of *paths* resolved, without one that cannot be resolved."""
    found = (_real(Path(path)) for path in paths)
    return frozenset(real for real in found if real is not None)


def _real(path: Path) -> Path | None:
    """Return *path* resolved, or None when it cannot be resolved."""
    try:
        return path.resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def is_link(entry: Path | os.DirEntry[str]) -> bool:
    """Return True for a symbolic link and for a junction of Windows.

    A junction is a directory that leads to another place, and
    ``is_symlink()`` is False for one.
    """
    return entry.is_symlink() or entry.is_junction()


def _links_in(directory: Path) -> frozenset[str] | None:
    """Return the name of each link and junction in *directory*.

    Return None when the directory cannot be read.
    """
    try:
        with os.scandir(directory) as entries:
            return frozenset(entry.name for entry in entries if is_link(entry))
    except OSError:
        return None

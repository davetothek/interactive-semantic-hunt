"""Keep the document docling made of each PDF, beside the indexes.

docling takes seconds a page, and the answer reader parses a file again
to read a chunk. So the parser keeps each document as gzip JSON, named
by the SHA-256 of the bytes of the PDF, and reads it back in place of
a conversion. The document of FIPS 197 read back in 0.035 s against
92.4 s for its conversion.

The store also records which document each path was last read as.
After a refresh of a tree, ``prune()`` forgets each path of the tree
that its index no longer holds, and deletes each document that no path
names. A document a path names in another tree stays.

A keep and a prune hold the write lock of the database of the store,
so a prune never deletes a document that another process keeps at the
same time. An answer reads a document through ``load()``, takes no lock,
and records nothing. A document holds the text of its PDF. The folder and each
file in it are readable by the user alone.
"""

import gzip
import logging
import os
import sqlite3
import tempfile
import time
from collections.abc import Collection, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

log = logging.getLogger(__name__)

SUFFIX = ".json.gz"
TEMPORARY = ".tmp"
STALE_SECONDS = 3_600
"""The age of a temporary file that no keep is still writing."""

_TABLE = "CREATE TABLE IF NOT EXISTS kept (path TEXT PRIMARY KEY, digest TEXT NOT NULL)"


class KeptDocuments:
    """The documents docling made, in one folder, by the hash of each PDF."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def load(self, digest: str) -> bytes | None:
        """Return the document kept for *digest* as JSON, or None when there is none.

        A file that cannot be read is no document. The PDF is converted
        again and the file written again.
        """
        try:
            with gzip.open(self._file(digest), "rb") as stream:
                return stream.read()
        except (OSError, EOFError) as exc:
            if not isinstance(exc, FileNotFoundError):
                log.warning("Cannot read the kept document %s: %s", digest, exc)
            return None

    def claim(self, path: Path, digest: str) -> bytes | None:
        """Return the document kept for *digest*, and record *path* as its reader.

        Read and record under the lock, so a prune cannot delete the
        document between the two. Return None, and record nothing, when
        there is no document.
        """
        if not self.folder.is_dir():
            return None
        with self._locked() as db:
            document = self.load(digest)
            if document is not None:
                _record(db, path, digest)
        return document

    def keep(self, path: Path, digest: str, document: bytes) -> None:
        """Keep *document*, the JSON that *path* reads as, by its hash *digest*.

        Write under a temporary name. Then, under the lock, record the
        path and rename the file into place, so a reader never sees half
        of a document and a prune sees the path before the file.
        """
        self._make_folder()
        handle, temporary = tempfile.mkstemp(dir=self.folder, suffix=TEMPORARY)
        try:
            with (
                os.fdopen(handle, "wb") as raw,
                gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as stream,
            ):
                stream.write(document)
            with self._locked() as db:
                _record(db, path, digest)
                os.replace(temporary, self._file(digest))
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def record(self, path: Path, digest: str) -> None:
        """Record that *path* was last read as the document *digest*."""
        self._make_folder()
        with self._locked() as db:
            _record(db, path, digest)

    def prune(self, root: Path, stored: Collection[Path]) -> int:
        """Forget each path under *root* not in *stored*, and drop unnamed documents.

        *stored* holds the PDF files the index of *root* still reads
        with docling. Delete a temporary file older than
        ``STALE_SECONDS`` too, which a stopped keep left. Return how many
        documents were deleted.
        """
        if not self.folder.is_dir():
            return 0
        held = {str(path) for path in stored}
        deleted = 0
        with self._locked() as db:
            rows = db.execute("SELECT path FROM kept").fetchall()
            gone = [
                (path,)
                for (path,) in rows
                if path not in held and _under(Path(path), root)
            ]
            db.executemany("DELETE FROM kept WHERE path = ?", gone)
            named = {d for (d,) in db.execute("SELECT DISTINCT digest FROM kept")}
            for file in self.folder.glob(f"*{SUFFIX}"):
                if file.name.removesuffix(SUFFIX) not in named and _unlink(file):
                    deleted += 1
            stale = time.time() - STALE_SECONDS
            for file in self.folder.glob(f"*{TEMPORARY}"):
                if _modified(file) < stale:
                    _unlink(file)
        if deleted:
            log.info("Deleted %d kept documents that no indexed PDF names.", deleted)
        return deleted

    def _file(self, digest: str) -> Path:
        return self.folder / f"{digest}{SUFFIX}"

    def _make_folder(self) -> None:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextmanager
    def _locked(self) -> Iterator[sqlite3.Connection]:
        """Yield the database under its write lock, and commit at the end."""
        database = self.folder / "kept.db"
        # The database names the PDF files of the user, so it is theirs
        # alone from the start.
        os.close(os.open(database, os.O_CREAT | os.O_RDWR, 0o600))
        with closing(sqlite3.connect(database, timeout=30, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(_TABLE)
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")


def _record(db: sqlite3.Connection, path: Path, digest: str) -> None:
    db.execute(
        "INSERT OR REPLACE INTO kept (path, digest) VALUES (?, ?)", (str(path), digest)
    )


def _unlink(file: Path) -> bool:
    """Delete *file*. Return False when it is gone, or when it must stay.

    Windows deletes no file that another process reads, such as one for an
    answer, which takes no lock. A later prune deletes that file.
    """
    try:
        file.unlink()
    except (FileNotFoundError, PermissionError):
        return False
    return True


def _modified(file: Path) -> float:
    """Return when *file* last changed, or now when it is gone."""
    try:
        return file.stat().st_mtime
    except FileNotFoundError:
        return time.time()


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents

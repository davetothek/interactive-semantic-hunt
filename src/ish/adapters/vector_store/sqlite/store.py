"""SQLite adapter for the VectorStore protocol.

Hold chunks and their embeddings in one file, so a repeated query reuses
the work of the last one. Key vectors by content hash and model, so a
renamed file or an untouched definition never needs embedding again.

Store where a chunk is, never what it says. An index that held the
source would be a second readable copy of it, outside whatever protects
the repository, and outliving it. Read the text from the file when a
preview needs it.

Store every vector at unit length. Cosine similarity is then a dot
product, which halves the work in the search loop.

Keep the matrix a search scores in a file beside the index as well, and
map it into memory. ``_matrix.py`` holds the file, and ``_schema.py`` the
tables. SQLite stays the source of truth.

``_queries.py`` holds each query of a search, which ``reader.py`` runs too.

Keep the vectors of one repository in one shared store, which every
index of that repository attaches. A vector is keyed by the hash of the
text it stands for, so a second checkout of the repository finds the
vectors of the first and embeds only what differs. Chunk rows and file
stamps stay in the index of each tree, because a result names a file to
open, and a shared row would open the wrong checkout.

The TUI indexes on a worker thread and searches on another, so the
connection is opened for cross-thread use and every statement runs under
one lock. SQLite itself serializes writers; the lock is what keeps a
single connection safe to share.
"""

import array
import contextlib
import json
import logging
import math
import os
import shlex
import sqlite3
import stat
import time
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from ish.adapters.vector_store._words import row_key, terms_of
from ish.adapters.vector_store.sqlite._checked import checked_file, write_checked
from ish.adapters.vector_store.sqlite._lock import sweeping, warn_once, writing
from ish.adapters.vector_store.sqlite._matrix import (
    FILE_MODE,
    MATRIX_SUFFIXES,
    Matrix,
)
from ish.adapters.vector_store.sqlite._open import (
    BUSY_SECONDS,
    NOT_PERMITTED,
    busy,
    code_of,
    read_only,
)
from ish.adapters.vector_store.sqlite._queries import Queries
from ish.adapters.vector_store.sqlite._schema import (
    COPY_VECTORS,
    FILE_VERSIONS_SCHEMA,
    MIGRATES_FROM,
    PLACES_SCHEMA,
    ROWS_SCHEMA,
    SCHEMA,
    SCHEMA_VERSION,
    SHARED_META_SCHEMA,
    SHARED_VECTORS,
    VECTORS_NAMED_FROM,
    VECTORS_OF,
    VECTORS_SCHEMA,
    VECTORS_VERSION,
    WINDOWS_SCHEMA,
    WORDS_VERSION,
    higher,
    too_new,
)
from ish.application.ports.vector_store import (
    STALE,
    DivisionTest,
    Ranker,
    StoreDamaged,
    StoreReplaced,
    StoreTooNew,
    StoreUnreadable,
    StoreUnwritable,
)
from ish.domain.chunk import Chunk
from ish.domain.rows import row_names
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)


# How long after its last write a store waits before it writes the
# matrix file on a cache miss. An index run commits every few seconds,
# and a 100 MB file behind each commit would slow the picker searching
# beside it. A store that wrote writes the file when it closes instead.
SETTLE_SECONDS = 10.0

# Who may read an index: the user alone. Windows keeps no mode bits.
MODE_BITS = os.name == "posix"
DIRECTORY_MODE = 0o700
OTHERS = stat.S_IRWXG | stat.S_IRWXO


# The errors of a table that nobody can read: one of another form, and a
# damaged one.
UNREADABLE = (sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CORRUPT)


def _pack(vector: Sequence[float]) -> bytes:
    """Normalize a vector to unit length and pack it as float32."""
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return array.array("f", vector).tobytes()
    return array.array("f", [value / norm for value in vector]).tobytes()


JOINED = "joined"
"""The key in ``meta`` of an index that is new in its repository."""


def _referenced_by(index_path: Path) -> set[str] | None:
    """Return the content hashes the index at *index_path* references.

    Return an empty set for an index that is gone, and None for one
    that is there but cannot be read. The index of a newer ish can name a
    vector in a table that this ish does not know, so it cannot be read.
    """
    if not index_path.exists():
        return set()
    try:
        with contextlib.closing(read_only(index_path)) as db:
            if too_new(dict(db.execute("SELECT key, value FROM meta"))):
                return None
            rows = db.execute("SELECT DISTINCT content_hash FROM chunks").fetchall()
            rows += _window_hashes(db)
    except sqlite3.Error:
        return None
    return {str(row[0]) for row in rows}


def count_chunks(index_path: Path) -> int:
    """Return how many chunks the index at *index_path* holds, and open it read-only.

    Count the one file and no index beside it. Open no store and
    write nothing, so an index run that holds the file does not wait
    for this call. Raise ``sqlite3.Error`` for a file that cannot be read,
    and ``StoreTooNew`` for the index of a newer ish.
    """
    db = read_only(index_path)
    try:
        meta = dict(db.execute("SELECT key, value FROM meta"))
        if too_new(meta):
            raise StoreTooNew(meta.get("root", index_path))
        return int(db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
    finally:
        db.close()


def holds_chunk(
    index_path: Path, path: Path, part: Sequence[int | str | None] = ()
) -> bool:
    """Return True when the index at *index_path* holds a chunk of the file *path*.

    *part* is the start of a ``Chunk.identity``, and the chunk has each value
    of it. Open the file read-only, and return False for an index that cannot
    be read.
    """
    asked = "SELECT 1 FROM chunks WHERE path = ?"
    for column in ("start_line", "end_line", "kind", "symbol")[: len(part)]:
        asked += f" AND {column} IS ?"
    try:
        with contextlib.closing(read_only(index_path)) as db:
            row = db.execute(f"{asked} LIMIT 1", (str(path), *part)).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def holds_below(
    index_path: Path, folder: Path, passes: Callable[[Path], bool] | None = None
) -> bool:
    """Return True when the index at *index_path* read *folder* or a file below it.

    With *passes*, count only a file that it passes. Open the file read-only.
    The paths are a sorted key, so stop at the first file and read no name
    outside *folder*. Return True for an index that cannot be read, because
    nobody can then say that it holds nothing.
    """
    start = os.path.join(folder, "")
    end = start[:-1] + chr(ord(start[-1]) + 1)
    try:
        with contextlib.closing(read_only(index_path)) as db:
            rows = db.execute(
                "SELECT path FROM files WHERE path = ? OR (path >= ? AND path < ?)",
                (str(folder), start, end),
            )
            return any(passes is None or passes(Path(str(name))) for (name,) in rows)
    except sqlite3.Error:
        return True


def chunk_paths(index_path: Path) -> frozenset[str]:
    """Return the text of each path with a chunk in the index at *index_path*.

    Open the file read-only, and return none for an index that cannot be read.
    """
    try:
        with contextlib.closing(read_only(index_path)) as db:
            rows = db.execute("SELECT DISTINCT path FROM chunks").fetchall()
    except sqlite3.Error:
        return frozenset()
    return frozenset(str(path) for (path,) in rows)


def _window_hashes(db: sqlite3.Connection) -> list[tuple[str]]:
    """Return the hashes of every window of an index, and none for an older index."""
    made = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='windows'"
    ).fetchone()
    if made is None:
        return []
    return db.execute("SELECT DISTINCT content_hash FROM windows").fetchall()


def _place_of(chunk: Chunk) -> str | None:
    """Return the place of *chunk* as the JSON the place column holds."""
    if chunk.place is None:
        return None
    return json.dumps(chunk.place.to_dict(), sort_keys=True)


def make_directory(path: Path) -> None:
    """Make a directory of indexes for the user alone, unless it is there."""
    mode = DIRECTORY_MODE if MODE_BITS else 0o777
    path.mkdir(mode=mode, parents=True, exist_ok=True)


def _file_at(path: Path) -> tuple[int, int] | None:
    """Return the device and the inode of the file at *path*, or None for no file."""
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _make_private(path: Path) -> None:
    """Make the database file *path* for the user alone, unless it is there.

    SQLite gives the WAL files of a database the mode of its file. SQLite
    also reports a file that nobody can make, so pass over that error.
    Never open a file that is there. To close it drops the locks that
    another connection of this process holds on it.
    """
    make_directory(path.parent)
    if not MODE_BITS:
        return
    with contextlib.suppress(OSError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, FILE_MODE))


class Record(NamedTuple):
    """What an index file says of itself: its places, and whether ish is too old."""

    identity: dict[str, Path]
    # Whether a newer ish wrote it, so this ish does not open it.
    newer: bool
    # The version of its tables, or empty.
    schema: str = ""
    # The count of its writes, or empty.
    generation: str = ""


class SqliteVectorStore(Queries):
    """Persist chunks and embeddings in a single SQLite file."""

    def __init__(
        self,
        db_path: Path,
        *,
        model_id: str,
        root: Path | None = None,
        repository: Path | None = None,
        checkout: Path | None = None,
        shared: Path | None = None,
        siblings: Sequence[Path] = (),
        ranker: Ranker,
    ) -> None:
        """Open the index at *db_path* for the tree at *root*.

        Name the *repository* the tree belongs to and the *checkout* it
        is in when they are known. Both are recorded, so a later search
        can tell two checkouts of one repository apart without asking
        git again.

        Keep the vectors in *shared*, the store of the repository, when
        one is given, and in this index otherwise. An index that has
        moved its vectors into a shared store reaches it again on its
        own. *siblings* names the other indexes of the repository, which
        a sweep of the shared store asks before it deletes anything.
        *ranker* is the ranking policy a search runs.

        Raise ``StoreTooNew``, and change nothing, for an index that a newer
        ish wrote. Raise ``StoreDamaged``, and change nothing, when damage in a
        file stops the change to the tables of this ish. Raise
        ``StoreUnwritable`` when this process may not write one of the files.
        """
        super().__init__(db_path, model_id=model_id, tree=root, ranker=ranker)
        self._identity = {
            "root": root,
            "repository": repository,
            "checkout": checkout,
        }
        self._shared = shared
        self._siblings = list(siblings)
        # Whether a write of this store has set the modes of the files.
        self._tightened = False
        _make_private(db_path)

        # When this store last wrote.
        self._last_write = 0.0
        # Whether a query brought the matrix up to date from the rows that
        # changed. Such a matrix waits for close to reach the file.
        self._brought_up_to_date = False
        # Which file this store writes. Look before the open, so a file that
        # takes the name in between counts as another one. Windows makes the
        # file at the open, and lets nobody delete an open file.
        self._file = _file_at(db_path)
        self._db = sqlite3.connect(
            db_path, timeout=BUSY_SECONDS, check_same_thread=False
        )
        self._file = self._file or _file_at(db_path)
        try:
            meta = self._meta()
            self._refuse_newer(meta)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._prepare(meta)
        except StoreUnreadable:
            self._db.close()
            raise
        except sqlite3.OperationalError as exc:
            # Opening is where a caller met the writer and waited. Say
            # which file is held, and let the caller decide what to do.
            self._db.close()
            if code_of(exc) in NOT_PERMITTED:
                raise StoreUnwritable(
                    f"Cannot write the index of {root or db_path} in "
                    f"{db_path.parent}: {exc}. ish changes nothing there."
                ) from exc
            raise busy(db_path, exc) from exc

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @contextlib.contextmanager
    def _alone(self) -> Generator[dict[str, str] | None]:
        """Change the tables in one transaction, and give what ``_meta()`` reads in it.

        Another ish can write the index after the first look at its version.
        So take the write lock of SQLite, look again, and raise
        ``StoreTooNew`` before the first change. No other program sees the
        index with half of its tables.

        A script of SQL would commit an open transaction, so hold the
        automatic commits of ``sqlite3`` back until the end.
        """
        self._db.autocommit = True
        try:
            self._db.execute("BEGIN")
            try:
                # Write the header of the index, which locks this file alone.
                # BEGIN IMMEDIATE would also wait for each sibling that writes
                # the shared store.
                self._db.execute("PRAGMA main.user_version = 0")
                meta = self._meta()
                self._refuse_newer(meta)
                yield meta
                self._db.execute("COMMIT")
            finally:
                # SQLite can end the transaction itself after an error.
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
        finally:
            self._db.autocommit = sqlite3.LEGACY_TRANSACTION_CONTROL

    def _prepare(self, held: Mapping[str, str] | None) -> None:
        """Create or migrate the schema, discarding a build of an older version.

        *held* is what ``_meta()`` gave for the index.
        """
        meta = held or {}
        # An index that moved its vectors into a shared store names it,
        # so the store is reached again when nothing else names it.
        if self._shared is None and "shared" in meta:
            self._shared = Path(meta["shared"])
        self._attach()

        if meta.get("schema_version") != SCHEMA_VERSION:
            try:
                if self._bring_to_schema():
                    # Dropping a table frees its pages but leaves what they
                    # held. An index built before the source stopped being
                    # stored would keep that source readable on disk for ever.
                    self._db.execute("VACUUM main")
            except sqlite3.DatabaseError as exc:
                if code_of(exc) != sqlite3.SQLITE_CORRUPT:
                    raise
                # SQLite cannot drop a damaged table, so each open meets it.
                tree = self._identity["root"] or self._path
                raise StoreDamaged(
                    f"The index {self._path} is damaged. "
                    "Before you build it again, run: "
                    f"ish --forget {shlex.quote(str(tree))} "
                    "This also deletes each index of a folder below that tree.",
                    tree,
                ) from exc
        self._ensure_places()
        self._ensure_file_versions()
        self._ensure_table("windows", WINDOWS_SCHEMA)
        self._ensure_table("row_names", ROWS_SCHEMA)
        self._record_identity()

    def _bring_to_schema(self) -> bool:
        """Make the tables of this schema. Return True when a table was dropped."""
        with self._alone() as found:
            meta = found or {}
            version = meta.get("schema_version")
            if version == SCHEMA_VERSION:
                # Another program made the tables after the first look.
                return False
            if version == MIGRATES_FROM:
                return self._migrate_vectors()
            self._make_tables(found)
            return found is not None

    def _make_tables(self, held: Mapping[str, str] | None) -> None:
        """Make every table, in place of those of the index that *held* describes."""
        # The new tables hold no file, so the time of a check of the old ones
        # does not describe them. A deleted index can leave that time behind.
        with contextlib.suppress(OSError):
            checked_file(self._path).unlink()
        meta = held or {}
        kept = False
        if held is not None:
            log.info("Index schema changed. Rebuilding %s", self._path)
            kept = self._set_vectors_aside(meta)
            for trigger in ("chunks_fts_insert", "chunks_fts_delete"):
                self._db.execute(f"DROP TRIGGER IF EXISTS main.{trigger}")
            for table in (
                "chunks_fts",
                "vectors",
                "windows",
                "row_names",
                "chunks",
                "files",
                "meta",
            ):
                self._db.execute(f"DROP TABLE IF EXISTS main.{table}")
        self._db.executescript(SCHEMA)
        if self._shared is None:
            self._db.executescript(VECTORS_SCHEMA.format(schema="main"))
        rows = [
            ("schema_version", SCHEMA_VERSION),
            ("vectors_version", VECTORS_VERSION),
            ("words_version", WORDS_VERSION),
        ]
        if "generation" in meta:
            # Count on from the old generation, so a matrix file of the
            # old index never matches the stamp of the new one.
            rows.append(("generation", str(int(meta["generation"]) + 1)))
        self._db.executemany("INSERT INTO main.meta (key, value) VALUES (?, ?)", rows)
        self._record_shared()
        if kept:
            self._restore_vectors()

    def _set_vectors_aside(self, meta: Mapping[str, str]) -> bool:
        """Keep the vectors of an index of another schema, when they still apply.

        Copy them into the shared store when there is one. Otherwise rename
        the table, so the rebuild does not drop it, and return True for
        ``_restore_vectors()``. A rebuild then parses every file
        again and embeds nothing it already had. A tree on a server
        holds its vectors in its index, and embedding them again takes
        hours.

        Go on without the vectors only when nobody can read their table. Raise
        every other error, such as a full disk or a store that another program
        holds. The rebuild then stops, and the index stays as it is.
        """
        schema = meta.get("schema_version", "")
        version = meta.get("vectors_version")
        if version is None and schema.isdigit():
            version = "1" if int(schema) >= int(VECTORS_NAMED_FROM) else None
        if version != VECTORS_VERSION:
            return False
        held = self._db.execute(
            "SELECT name FROM main.sqlite_master WHERE type='table' AND name='vectors'"
        ).fetchone()
        if held is None:
            return False
        # Ask before the copy. After SQLite meets damage in a transaction, it
        # writes nothing more in it.
        error = self._unreadable_vectors()
        if error is not None:
            self._db.execute("DROP TABLE main.vectors")
            log.warning(
                "Cannot keep the vectors of %s: %s. They are embedded again.",
                self._path,
                error,
            )
            return False
        if self._shared is not None:
            log.info("Kept %d vectors of %s", self._share_vectors(), self._path)
            return False
        self._db.execute("DROP TABLE IF EXISTS main.kept_vectors")
        self._db.execute("ALTER TABLE main.vectors RENAME TO kept_vectors")
        return True

    def _restore_vectors(self) -> None:
        """Copy the vectors set aside into the table of this schema."""
        copy = COPY_VECTORS.format(target="main.vectors", source="main.kept_vectors")
        kept = self._db.execute(copy).rowcount
        self._db.execute("DROP TABLE main.kept_vectors")
        log.info("Kept %d vectors of %s", kept, self._path)

    def _unreadable_vectors(self) -> sqlite3.DatabaseError | None:
        """Return why nobody can read the vectors of the index, or None.

        A table of another form gives such an error, and so does a damaged
        one. Raise every other error, which says nothing about the table. Read
        each row on a connection of its own, so an error ends no transaction.
        """
        with contextlib.closing(read_only(self._path)) as db:
            try:
                for _row in db.execute(VECTORS_OF.format(source="vectors")):
                    pass
            except sqlite3.DatabaseError as exc:
                if code_of(exc) not in UNREADABLE:
                    raise
                return exc
        return None

    def _share_vectors(self) -> int:
        """Copy the vectors of the index into the shared store, and commit the copy.

        Return how many the store did not have. Call it inside ``_alone()``,
        before the table of the index goes. No vector then joins that table
        after the copy.

        SQLite commits the two files of one transaction one after the other. A
        full disk between the two commits would leave the vectors in no file.
        So the copy has a connection and a commit of its own. A copy that runs
        again changes nothing.

        Raise ``StoreDamaged`` when the damage is in the shared store. The index
        then keeps its table.
        """
        copy = COPY_VECTORS.format(target="main.vectors", source="tree.vectors")
        store = sqlite3.connect(str(self._shared), timeout=BUSY_SECONDS)
        with contextlib.closing(store) as db:
            # The copy must be on the disk before the index drops its table.
            db.execute("PRAGMA main.synchronous=FULL")
            db.execute("ATTACH DATABASE ? AS tree", (str(self._path),))
            try:
                with db:
                    copied = db.execute(copy).rowcount
                # The copy passes over a vector whose key the store has, and so
                # over damage in its row.
                for _row in db.execute(SHARED_VECTORS):
                    pass
                return copied
            except sqlite3.DatabaseError as exc:
                damaged = code_of(exc) == sqlite3.SQLITE_CORRUPT
                if damaged and self._unreadable_vectors() is None:
                    raise StoreDamaged(
                        f"The store of vectors {self._shared} is damaged. "
                        f"The index {self._path} stays as it is. Delete that "
                        "store, and a refresh of each tree of the repository "
                        "fills a new one.",
                        self._identity["root"] or self._path,
                    ) from exc
                raise

    def _ensure_places(self) -> None:
        """Add the place column to an index made before it existed.

        Write nothing when it is there, so opening an index stays free.
        """
        columns = self._db.execute("PRAGMA main.table_info(chunks)").fetchall()
        if all(column[1] != "place" for column in columns):
            with self._alone():
                self._db.execute(PLACES_SCHEMA)

    def _ensure_file_versions(self) -> None:
        """Add the version column of a file to an index made before it existed.

        Write nothing when it is there, so opening an index stays free.
        """
        columns = self._db.execute("PRAGMA main.table_info(files)").fetchall()
        if all(column[1] != "version" for column in columns):
            with self._alone():
                self._db.execute(FILE_VERSIONS_SCHEMA)

    def _ensure_table(self, name: str, schema: str) -> None:
        """Add the table *name*, by *schema*, to an index made before it existed.

        Write nothing when it is there, so opening an index stays free.
        """
        if not self._has_table(name):
            with self._alone():
                self._db.executescript(schema)

    def _attach(self) -> None:
        """Reach the shared store, when this index has one, and make sure it exists."""
        if self._shared is None:
            self._vectors = "main.vectors"
            return
        _make_private(self._shared)
        self._db.execute("ATTACH DATABASE ? AS shared", (str(self._shared),))
        self._db.execute("PRAGMA shared.journal_mode=WAL")
        self._db.execute("PRAGMA shared.synchronous=NORMAL")
        made = self._db.execute(
            "SELECT name FROM shared.sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if made is None:
            # A new store. Say what it is and whose it is, this once.
            # Opening writes nothing after that, as for an index.
            self._db.executescript(
                VECTORS_SCHEMA.format(schema="shared") + SHARED_META_SCHEMA
            )
            repository = self._identity.get("repository")
            if repository is not None:
                self._db.execute(
                    "INSERT OR IGNORE INTO shared.meta (key, value) "
                    "VALUES ('repository', ?)",
                    (str(repository),),
                )
            self._db.commit()
        self._vectors = "shared.vectors"

    def _record_shared(self) -> None:
        """Name the shared store in meta, so a later opening finds it unaided."""
        if self._shared is None:
            return
        self._db.execute(
            "INSERT OR REPLACE INTO main.meta (key, value) VALUES ('shared', ?)",
            (str(self._shared),),
        )

    def _migrate_vectors(self) -> bool:
        """Bring an index at MIGRATES_FROM to this version, keeping every vector.

        Copy the vectors into the shared store of the repository and
        drop the table they came from. An index outside any repository
        keeps its table. Nothing is embedded again either way: a vector
        is a second of embedding, and an index holds tens of thousands.
        Return True when the table went.
        """
        if self._shared is not None:
            moved = self._share_vectors()
            log.info("Moved %d vectors of %s into %s", moved, self._path, self._shared)
            self._db.execute("DROP TABLE main.vectors")
            self._record_shared()
        self._db.execute(
            "UPDATE main.meta SET value = ? WHERE key = 'schema_version'",
            (SCHEMA_VERSION,),
        )
        return self._shared is not None

    def _record_identity(self) -> None:
        """Store the tree this index was built from, and where it belongs.

        The file name carries only a hash of the path, so without this
        no one can tell which tree an index describes, nor which
        repository and checkout hold it.

        Write only what differs from what is stored. Opening an index is
        what a search, a status report, and a refresh of an unchanged
        tree all do, and a write there takes the write lock of every
        index the caller touches. It also moves ``PRAGMA data_version``,
        which makes a reader in another process discard the scored
        matrix it holds.

        An index that is new in a repository also records ``joined``, in
        the same transaction. A sweep that runs now has no such index in
        its list. The first writer of the index waits for that sweep. See
        ``writing()``.
        """
        wanted = {
            key: str(value)
            for key, value in self._identity.items()
            if value is not None
        }
        if not wanted:
            return
        with self._lock:
            stored = dict(
                self._db.execute(
                    "SELECT key, value FROM meta "
                    "WHERE key IN ('root', 'repository', 'checkout')"
                ).fetchall()
            )
            changed = {
                key: value for key, value in wanted.items() if stored.get(key) != value
            }
            if not changed:
                return
            if "repository" in changed:
                changed[JOINED] = "1"
            with self._db:
                self._db.executemany(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    list(changed.items()),
                )

    @staticmethod
    def read_record(db_path: Path) -> Record:
        """Return what an index says of itself, without opening it fully.

        An index made before repositories were recorded names only its
        tree, and a file that is not an index names nothing.
        """
        try:
            with contextlib.closing(read_only(db_path)) as db:
                meta = {
                    str(key): str(value)
                    for key, value in db.execute("SELECT key, value FROM meta")
                }
        except sqlite3.Error:
            return Record({}, newer=False)
        places = ("root", "repository", "checkout")
        identity = {key: Path(meta[key]) for key in places if key in meta}
        return Record(
            identity,
            too_new(meta),
            meta.get("schema_version", ""),
            meta.get("generation", ""),
        )

    @staticmethod
    def read_identity(db_path: Path) -> dict[str, Path]:
        """Return the tree, repository, and checkout an index records."""
        return SqliteVectorStore.read_record(db_path).identity

    @staticmethod
    def read_stamp(db_path: Path, path: Path) -> FileStamp | None:
        """Return the stamp an index holds for *path*, without opening it fully.

        Return None for an index that is not there, or that holds no
        such file.
        """
        if not db_path.exists():
            return None
        try:
            with contextlib.closing(read_only(db_path)) as db:
                db.row_factory = sqlite3.Row
                row = db.execute(
                    "SELECT * FROM files WHERE path = ?", (str(path),)
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        found = dict(row)
        return FileStamp(found["mtime_ns"], found["size"], found.get("version") or "")

    @staticmethod
    def read_stamps(db_path: Path) -> dict[Path, FileStamp]:
        """Return the version an index holds of each file, without opening it fully.

        A source on a server reads by it, so take the mark of a scan away, and leave
        out a file that waits to be read again. Return none for an index that is not
        there or that cannot be read.
        """
        if not db_path.exists():
            return {}
        try:
            with contextlib.closing(read_only(db_path)) as db:
                rows = db.execute(
                    "SELECT path, mtime_ns, size, version FROM files"
                ).fetchall()
        except sqlite3.Error:
            return {}
        found = (
            (path, FileStamp(when, size, mark or "")) for path, when, size, mark in rows
        )
        return {Path(path): stamp.unmarked() for path, stamp in found if stamp != STALE}

    @staticmethod
    def read_root(db_path: Path) -> Path | None:
        """Return the tree an index was built from, without opening it fully."""
        return SqliteVectorStore.read_identity(db_path).get("root")

    def clear(self) -> None:
        """Discard every indexed file.

        Keep the vectors. Re-indexing then costs parsing, not embedding.
        """
        with self._lock, self._db:
            self._mark_written()
            self._db.execute("DELETE FROM files")

    def renew_words(self) -> None:
        """Write the words of each name past ASCII, once for each index.

        An index holds the words that the release that wrote it made of
        each name. Write them again when the index records an older version
        or none, and leave the words of a newer release. Leave an index that
        another writer holds, or that this process cannot write, and try
        again on the next call. A search needs no current words to answer.
        """
        version = "SELECT value FROM meta WHERE key = 'words_version'"
        with self._lock:
            row = self._db.execute(version).fetchone()
            if row == (WORDS_VERSION,) or (row and higher(row[0], WORDS_VERSION)):
                return
            try:
                with self._db:
                    # Take the write lock before the read, so no other
                    # writer changes a row between the two.
                    self._db.execute("BEGIN IMMEDIATE")
                    self._write_words()
                    self._db.execute(
                        "INSERT OR REPLACE INTO meta (key, value) "
                        "VALUES ('words_version', ?)",
                        (WORDS_VERSION,),
                    )
            except sqlite3.OperationalError as exc:
                # The low byte is the error, and the rest its variant.
                read_only_file = exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_READONLY
                if not read_only_file and busy(self._path, exc) is exc:
                    raise
                log.debug("The words of %s stay for now: %s", self._path, exc)

    def _write_words(self) -> None:
        """Bring the ``terms`` of each row and of the lexical index up to date.

        The vectors and the matrix read neither, so the generation stays.
        """
        changed = [
            (row_id, symbol, held, wanted)
            for row_id, symbol, held in self._db.execute(
                "SELECT id, symbol, terms FROM chunks WHERE symbol IS NOT NULL"
            )
            if not symbol.isascii() and (wanted := terms_of(symbol)) != held
        ]
        # The lexical index keeps no copy of a row, so take out the old
        # words by their text before the row changes.
        self._db.executemany(
            "INSERT INTO chunks_fts(chunks_fts, rowid, symbol, terms) "
            "VALUES ('delete', ?, ?, ?)",
            [(row_id, symbol, held) for row_id, symbol, held, _ in changed],
        )
        self._db.executemany(
            "UPDATE chunks SET terms = ? WHERE id = ?",
            [(wanted, row_id) for row_id, _, _, wanted in changed],
        )
        self._db.executemany(
            "INSERT INTO chunks_fts(rowid, symbol, terms) VALUES (?, ?, ?)",
            [(row_id, symbol, wanted) for row_id, symbol, _, wanted in changed],
        )
        if changed:
            log.info("Wrote the words of %d names in %s", len(changed), self._path)

    def chunking(self) -> str:
        """Return the chunking stamp the files were read under, or empty."""
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM meta WHERE key = 'chunking'"
            ).fetchone()
        return "" if row is None else str(row[0])

    def set_chunking(self, stamp: str, expected: str | None = None) -> None:
        """Record the chunking stamp, only in place of *expected* when it is given."""
        with self._lock, self._db:
            # With *expected*, one statement compares and writes under the
            # write lock. chunking() reads a store with no row as empty, so
            # an empty *expected* also matches a missing row.
            if expected == "":
                self._db.execute(
                    "INSERT INTO meta (key, value) VALUES ('chunking', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value "
                    "WHERE meta.value = ''",
                    (stamp,),
                )
                return
            if expected is not None:
                self._db.execute(
                    "UPDATE meta SET value = ? WHERE key = 'chunking' AND value = ?",
                    (stamp, expected),
                )
                return
            self._db.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('chunking', ?)",
                (stamp,),
            )

    def _before_close(self) -> None:
        """Leave the matrix file current.

        A store that wrote held the file back while it wrote, and the next
        process would read the blobs again. Another program can have built the
        index again in its place. The file then belongs to that index, and its
        stamp can be the one of this store.
        """
        if not self._replaced():
            self._save_matrix_if_current()

    # ------------------------------------------------------------------
    # Index maintenance
    # ------------------------------------------------------------------

    @contextlib.contextmanager
    def writing(
        self, *, wait: bool = False, on_wait: Callable[[], None] = lambda: None
    ) -> Generator[None]:
        """Keep every other writer out of this index until the context ends.

        The first writer of an index that is new in its repository waits
        for the sweep that runs now, which did not list the index. Hold the
        lock of the shared store for no longer than that, because a first
        refresh embeds for hours. Each later sweep lists the index and
        waits for its lock.

        Look under the lock whether the open file still has its name. A
        forget that held the lock first deleted it, and SQLite then writes
        to a file that nobody finds. Look at the version there too. A newer
        ish makes its tables in the same file, while this store is open.
        """
        tree = self._identity["root"]
        joined = self._joined()
        if joined and self._shared is not None:
            repository = self._identity["repository"]
            with sweeping(self._shared, repository, wait=wait, on_wait=on_wait):
                pass
        with writing(self._path, tree, wait=wait, on_wait=on_wait):
            if self._replaced():
                raise StoreReplaced(
                    f"Another ish program deleted the index of {tree or self._path}, "
                    "or built it again, before this one could write it."
                )
            with self._lock:
                self._refuse_newer(self._meta())
            if joined:
                with self._lock, self._db:
                    self._db.execute("DELETE FROM meta WHERE key = ?", (JOINED,))
            yield

    def record_check(self, ended: float) -> None:
        """Record *ended* in the file beside the index, and write no row."""
        write_checked(self._path, ended)

    def _replaced(self) -> bool:
        """Return True when the open file no longer has its name.

        Compare the inodes. Two looks in a row give two inodes only on a
        file system that keeps none, and an inode proves nothing there. Go
        on with a warning then, as for a file system with no locks. Never
        open the file to compare descriptors. To close one drops the locks
        that SQLite holds on the file.
        """
        found = _file_at(self._path)
        if found == self._file:
            return False
        again = _file_at(self._path)
        if None in (found, again) or found == again:
            return True
        warn_once(
            self._path,
            f"The file system gives {self._path} another inode at each look. "
            "Run one ish program at a time on this index.",
        )
        return False

    def _joined(self) -> bool:
        """Return True for an index that nobody wrote since it joined its repository."""
        with self._lock:
            found = self._db.execute("SELECT 1 FROM meta WHERE key = ?", (JOINED,))
            return found.fetchone() is not None

    def file_stamps(self) -> Mapping[str, FileStamp]:
        """Return the stamp held for every indexed file, by the text of its path."""
        with self._lock:
            rows = self._db.execute(
                "SELECT path, mtime_ns, size, version FROM files"
            ).fetchall()
        return {
            path: FileStamp(mtime_ns, size, version or "")
            for path, mtime_ns, size, version in rows
        }

    def missing_vectors(self, hashes: Collection[str]) -> set[str]:
        """Return the subset of *hashes* with no vector for this model."""
        wanted = set(hashes)
        if not wanted:
            return set()

        present: set[str] = set()
        ordered = list(wanted)
        lock = self._lock
        # Stay well inside the SQLite variable limit for a large index.
        for start in range(0, len(ordered), 500):
            batch = ordered[start : start + 500]
            marks = ",".join("?" * len(batch))
            with lock:
                rows = self._db.execute(
                    f"SELECT content_hash FROM {self._vectors} "  # noqa: S608
                    f"WHERE model_id = ? AND content_hash IN ({marks})",
                    [self._model_id, *batch],
                ).fetchall()
            present.update(row[0] for row in rows)
        return wanted - present

    def paths_without_vectors(self) -> Collection[str]:
        """Return each path with a chunk or a window with no vector for this model.

        Look up each hash in the order of the index on the hashes. The cost
        follows the size of this index, and not that of the shared store.
        """
        lacks = (
            f"NOT EXISTS (SELECT 1 FROM {self._vectors} v "  # noqa: S608
            "WHERE v.content_hash = h.content_hash AND v.model_id = ?)"
        )
        with self._lock:
            rows = self._db.execute(
                "SELECT path FROM main.chunks WHERE content_hash IN "  # noqa: S608
                f"(SELECT content_hash FROM main.chunks h WHERE {lacks}) "
                "UNION SELECT c.path FROM main.windows w "
                "JOIN main.chunks c ON c.id = w.chunk_id WHERE w.content_hash IN "
                f"(SELECT content_hash FROM main.windows h WHERE {lacks})",
                (self._model_id, self._model_id),
            ).fetchall()
        return {path for (path,) in rows}

    def add_vectors(self, vectors: Mapping[str, Sequence[float]]) -> None:
        """Store vectors by content hash, at unit length.

        Keep a vector that is stored already. A hash and a model name one
        vector, and a reader that holds a matrix keeps the row of each
        hash it holds. A stored vector goes away only through a prune.
        """
        if not vectors:
            return
        rows = [
            (digest, self._model_id, len(vector), _pack(vector))
            for digest, vector in vectors.items()
        ]
        with self._lock, self._db:
            self._mark_written()
            self._db.executemany(
                f"INSERT OR IGNORE INTO {self._vectors} "  # noqa: S608
                "(content_hash, model_id, dim, data) VALUES (?, ?, ?, ?)",
                rows,
            )

    def set_file(
        self,
        path: Path,
        stamp: FileStamp,
        chunks: Sequence[tuple[Chunk, str]],
        windows: Mapping[str, Sequence[str]] | None = None,
        divides: DivisionTest | None = None,
    ) -> None:
        """Replace everything held for *path*, windows and rows of its chunks too."""
        text = str(path)
        # A long table takes seconds to read. Read it before the lock of the index.
        rows = [
            [row_key(name) for name in names]
            for names in row_names([chunk for chunk, _digest in chunks])
        ]
        with self._lock, self._db:
            # This write takes the lock of the index. No other process can
            # then change the chunking stamp before the rows are stored.
            self._mark_written()
            if divides is not None and not divides(self.chunking()):
                stamp = STALE
            self._db.execute("DELETE FROM chunks WHERE path = ?", (text,))
            self._db.execute(
                "INSERT OR REPLACE INTO files (path, mtime_ns, size, version) "
                "VALUES (?, ?, ?, ?)",
                (text, stamp.mtime_ns, stamp.size, stamp.version or None),
            )
            self._db.executemany(
                "INSERT INTO chunks "
                "(path, content_hash, kind, language, symbol, terms, "
                "start_line, end_line, place) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        text,
                        digest,
                        chunk.kind,
                        chunk.language,
                        chunk.symbol,
                        terms_of(chunk.symbol or ""),
                        chunk.start_line,
                        chunk.end_line,
                        _place_of(chunk),
                    )
                    for chunk, digest in chunks
                ],
            )
            if not windows and not any(rows):
                return
            held = self._db.execute(
                "SELECT id, content_hash FROM chunks WHERE path = ? ORDER BY id",
                (text,),
            ).fetchall()
            # The ids rise in the order of the chunks.
            self._db.executemany(
                "INSERT OR IGNORE INTO row_names (name, chunk_id) VALUES (?, ?)",
                [
                    (key, chunk_id)
                    for (chunk_id, _digest), keys in zip(held, rows, strict=True)
                    for key in keys
                ],
            )
            if windows:
                self._db.executemany(
                    "INSERT INTO windows (chunk_id, content_hash) VALUES (?, ?)",
                    [
                        (chunk_id, window)
                        for chunk_id, digest in held
                        for window in windows.get(digest, ())
                    ],
                )

    def remove_files(self, paths: Collection[Path]) -> None:
        """Drop everything held for *paths*.

        Leave the vectors in place. They are small, and keeping them
        means restoring a deleted file costs no embedding.
        """
        if not paths:
            return
        with self._lock, self._db:
            self._mark_written()
            self._db.executemany(
                "DELETE FROM files WHERE path = ?", [(str(p),) for p in paths]
            )

    def forget_stamps(self, paths: Collection[Path]) -> None:
        """Store ``STALE`` as the stamp of *paths*, and keep their chunks."""
        if not paths:
            return
        with self._lock, self._db:
            self._mark_written()
            self._db.executemany(
                "UPDATE files SET mtime_ns = ?, size = ?, version = NULL "
                "WHERE path = ?",
                [(STALE.mtime_ns, STALE.size, str(p)) for p in paths],
            )

    def prune_vectors(self) -> int:
        """Delete vectors no chunk references. Return how many went.

        A shared store is referenced by every index of the repository,
        so ask each sibling what it still uses before anything goes. A
        sibling that is gone references nothing. A sibling that cannot
        be read keeps everything: absence has many causes, and a vector
        costs a second of embedding to make again.
        """
        with self._lock, self._db:
            kept: set[str] = set()
            for sibling in self._siblings:
                referenced = _referenced_by(sibling)
                if referenced is None:
                    log.warning("Cannot read %s. Sweeping nothing.", sibling)
                    return 0
                kept.update(referenced)
            self._mark_written()
            self._db.execute(
                "CREATE TEMP TABLE IF NOT EXISTS kept (content_hash TEXT PRIMARY KEY)"
            )
            self._db.execute("DELETE FROM kept")
            self._db.execute(
                "INSERT OR IGNORE INTO kept SELECT content_hash FROM main.chunks"
            )
            self._db.execute(
                "INSERT OR IGNORE INTO kept SELECT content_hash FROM main.windows"
            )
            self._db.executemany(
                "INSERT OR IGNORE INTO kept (content_hash) VALUES (?)",
                [(digest,) for digest in kept],
            )
            cursor = self._db.execute(
                f"DELETE FROM {self._vectors} WHERE content_hash NOT IN "  # noqa: S608
                "(SELECT content_hash FROM kept)"
            )
            # Count the prune beside the vectors, for every index that
            # reads them. A reader then reads its matrix again, because a
            # hash that comes back can come back with another vector.
            self._db.execute(
                f"INSERT INTO {self._vectors_schema()}.meta (key, value) "  # noqa: S608
                "VALUES ('pruned', '1') ON CONFLICT(key) "
                "DO UPDATE SET value = CAST(value AS INTEGER) + 1"
            )
        return cursor.rowcount

    def _mark_written(self) -> None:
        """Note a write. Call it inside the write transaction.

        The kept matrix is stale once this store writes, and so is the
        matrix file beside the index. Count the write in ``meta`` as
        well, so a later process can tell. A replaced file can leave
        every row count unchanged while the vectors behind the ids
        change, so a count alone cannot tell.
        """
        self._writes += 1
        self._last_write = time.monotonic()
        self._db.execute(
            "INSERT INTO meta (key, value) VALUES ('generation', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
        )
        self._tighten()

    def _tighten(self) -> None:
        """Let the user alone read the files of this index, once for a store.

        Opening an index changes nothing, so the first write does this.
        Leave the directory, because a ``cache_dir`` can hold other files.
        """
        if self._tightened or not MODE_BITS:
            return
        self._tightened = True
        for database in filter(None, (self._path, self._shared)):
            for suffix in ("", "-wal", "-shm", *MATRIX_SUFFIXES):
                path = database.with_name(database.name + suffix)
                try:
                    if path.stat().st_mode & OTHERS:
                        path.chmod(FILE_MODE)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    log.debug("Cannot set the mode of %s: %s", path, exc)

    def _matrix_made(
        self, stamp: tuple[int, int], made: Matrix, *, whole: bool, anew: bool
    ) -> None:
        """Write a matrix read from the blobs at once, so the next process maps it.

        A matrix brought up to date waits for close, because a write of the
        whole file costs more than the update itself.
        """
        if not anew:
            self._brought_up_to_date = True
            return
        settled = time.monotonic() - self._last_write > SETTLE_SECONDS
        if whole and len(made.identifiers) and (self._writes == 0 or settled):
            self._matrix_file.save(stamp, made)

    def _save_matrix_if_current(self) -> None:
        """Leave the matrix file current when this store wrote.

        A store that wrote within the settle time kept the file back on
        each miss, and an index run never scores a matrix at all.
        Closing is when nothing waits on it. Build the matrix again when
        the kept one is stale or absent, so the first query of the next
        process maps the file and does not read the blobs. Leave the
        file current as well when a query brought the matrix up to date
        and the matrix is still current. Write no matrix that lacks a row.

        A person can go back to a model whose vectors are all stored. No
        refresh writes then, so replace the file of another model as well.
        """
        switched = self._matrix_file.is_of_another_model()
        if not (self._writes or self._brought_up_to_date or switched):
            return
        try:
            self._look_at_version()
        except StoreTooNew:
            # A newer ish keeps the matrix file of its own index.
            return
        cache = self._matrix_cache
        begins = not self._db.in_transaction
        try:
            if begins:
                self._db.execute("BEGIN")
            stamp = self._stamp()
            if stamp == self._matrix_file.saved:
                return
            rows = self._count_rows()
            if cache is not None and cache.current(self._token()):
                found = cache.matrix
            elif not self._writes and not (switched and self._has_each_vector()):
                # A store that only read leaves a stale matrix alone. The
                # vectors of a new model can take hours, and each refresh
                # would read those that are there.
                return
            else:
                # A query names the width it reads, and refuses another.
                # Here nothing names one, so vectors of two widths leave
                # no file.
                try:
                    held = self._updatable(None, self._proof())
                    if held is None:
                        found = self._read(None)
                    else:
                        found = self._updated(held, int(held.vectors.shape[1]))
                except ValueError:
                    return
        finally:
            if begins:
                self._db.rollback()
        if rows and len(found.identifiers) == rows:
            self._matrix_file.save(stamp, found)

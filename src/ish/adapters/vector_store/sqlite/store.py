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
import itertools
import json
import logging
import math
import os
import shlex
import sqlite3
import stat
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, NamedTuple

from ish.adapters.vector_store._words import terms_of
from ish.adapters.vector_store.sqlite._checked import checked_file, write_checked
from ish.adapters.vector_store.sqlite._lock import sweeping, warn_once, writing
from ish.adapters.vector_store.sqlite._matrix import (
    FILE_MODE,
    FORMAT_1_SUFFIX,
    MATRIX_SUFFIX,
    MATRIX_SUFFIXES,
    Matrix,
    MatrixFile,
    joined,
    updated,
)
from ish.adapters.vector_store.sqlite._schema import (
    COPY_VECTORS,
    FILE_VERSIONS_SCHEMA,
    MIGRATES_FROM,
    PLACES_SCHEMA,
    SCHEMA,
    SCHEMA_VERSION,
    SHARED_META_SCHEMA,
    SHARED_VECTORS,
    TOKENIZER,
    VECTORS_NAMED_FROM,
    VECTORS_OF,
    VECTORS_SCHEMA,
    VECTORS_VERSION,
    WINDOWS_SCHEMA,
    WORDS_VERSION,
    higher,
)
from ish.application.ports.vector_store import (
    STALE,
    DivisionTest,
    FileTest,
    Ranker,
    ResultFilter,
    StoreBusy,
    StoreDamaged,
    StoreReplaced,
    StoreTooNew,
    StoreUnreadable,
    file_test,
)
from ish.domain.chunk import Chunk
from ish.domain.location import location_from_dict
from ish.domain.match import Match
from ish.domain.stamp import FileStamp
from ish.domain.words import words_in

log = logging.getLogger(__name__)

# Read chunk details this many at a time while a filter is trimming the
# vector order. Reading a detail costs far more than scoring a vector,
# so the slice grows only as far as the filter makes it.
DETAIL_BATCH = 64

# Name this many files in one statement that reads the chunks of files.
# SQLite limits the variables of a statement.
FILE_BATCH = 500

# Read at most this many chunks in one statement of the lexical half, for
# the same reason.
ROW_BATCH = 500

# How long after its last write a store waits before it writes the
# matrix file on a cache miss. An index run commits every few seconds,
# and a 100 MB file behind each commit would slow the picker searching
# beside it. A store that wrote writes the file when it closes instead.
SETTLE_SECONDS = 10.0

# Who may read an index: the user alone. Windows keeps no mode bits.
MODE_BITS = os.name == "posix"
DIRECTORY_MODE = 0o700
OTHERS = stat.S_IRWXG | stat.S_IRWXO

# Count a word of a query at most this many times. Each repeat raises the
# weight of its word, so this keeps more than one. A log that a person
# pastes repeats one name hundreds of times, and this bounds the weight of
# that name against the other words.
MAX_REPEATS = 8

# The errors of a table that nobody can read: one of another form, and a
# damaged one.
UNREADABLE = (sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CORRUPT)

# Ask FTS5 for a query of at most this many words in one expression, which
# sorts the matches inside SQLite and reads the first rows alone. The time
# of one expression grows with the square of its words, so score a longer
# query one stem at a time. Both give the same order, but for chunks whose
# scores differ by rounding alone. ``_bm25`` says when.
JOINED_WORDS = 64


def _pack(vector: Sequence[float]) -> bytes:
    """Normalize a vector to unit length and pack it as float32."""
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return array.array("f", vector).tobytes()
    return array.array("f", [value / norm for value in vector]).tobytes()


def _unpack(blob: bytes) -> array.array:
    """Decode a packed float32 vector."""
    values = array.array("f")
    values.frombytes(blob)
    return values


def _phrases(text: str) -> list[str]:
    """Return each word of user text as a safe FTS5 phrase, in order.

    Quote every word, so punctuation in the query cannot be read as FTS5
    syntax. Keep the first ``MAX_REPEATS`` of each word. FTS5 ignores the
    case of a word and reads underscores as a space, so spellings that
    differ only in those share one count.
    """
    counts: Counter[str] = Counter()
    kept = []
    for word in words_in(text, underscores=True):
        phrase = " ".join(word.lower().replace("_", " ").split())
        counts[phrase] += 1
        if counts[phrase] <= MAX_REPEATS:
            kept.append(f'"{word}"')
    return kept


def _fts_query(text: str) -> str:
    """Turn user text into one FTS5 match expression.

    Join the phrases with OR, so any single word can match.
    """
    return " OR ".join(_phrases(text))


def _stems(phrases: Sequence[str]) -> list[tuple[str, ...]]:
    """Return the stems that the lexical index reads in each of *phrases*.

    Ask the tokenizer of the index. Phrases with the same stems match the
    same chunks with the same scores. A phrase of underscores alone has no
    stem.
    """
    numbers = {phrase: number for number, phrase in enumerate(dict.fromkeys(phrases))}
    found: list[list[str]] = [[] for _ in numbers]
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            f"CREATE VIRTUAL TABLE words USING fts5(word, tokenize='{TOKENIZER}')"
        )
        db.execute("CREATE VIRTUAL TABLE stems USING fts5vocab(words, instance)")
        db.executemany("INSERT INTO words (word, rowid) VALUES (?, ?)", numbers.items())
        for number, stem in db.execute(
            "SELECT doc, term FROM stems ORDER BY doc, offset"
        ):
            found[number].append(stem)
    return [tuple(found[numbers[phrase]]) for phrase in phrases]


JOINED = "joined"
"""The key in ``meta`` of an index that is new in its repository."""

BUSY_SECONDS = 2.0
"""How long to wait for a lock before the store says the index is busy.

Long enough for a commit in flight to land. Short enough that a caller
hears an answer. One index run held a call for 1800 s, and the caller
gave up with nothing to act on.
"""


def read_only(index_path: Path) -> sqlite3.Connection:
    """Open the index file at *index_path* read-only, whatever its name holds.

    The file name carries the name of the tree. A ``#``, ``?``, or ``%``
    in it ends or changes a URI that is written by hand, so quote the
    path as a URI. Write nothing, and create no file.
    """
    uri = Path(os.path.abspath(index_path)).as_uri()
    return sqlite3.connect(f"{uri}?mode=ro", uri=True)


def _referenced_by(index_path: Path) -> set[str] | None:
    """Return the content hashes the index at *index_path* references.

    Return an empty set for an index that is gone, and None for one
    that is there but cannot be read. The index of a newer ish can name a
    vector in a table that this ish does not know, so it cannot be read.
    """
    if not index_path.exists():
        return set()
    try:
        db = read_only(index_path)
    except sqlite3.Error:
        return None
    try:
        if _too_new(dict(db.execute("SELECT key, value FROM meta"))):
            return None
        rows = db.execute("SELECT DISTINCT content_hash FROM chunks").fetchall()
        rows += _window_hashes(db)
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return {str(row[0]) for row in rows}


def _too_new(meta: Mapping[str, str]) -> bool:
    """Return True when a newer ish wrote the index that holds *meta*.

    Its tables can have another form, or its vectors another meaning. A
    store that opened it would drop the first and mix the second.
    """
    return higher(meta.get("schema_version"), SCHEMA_VERSION) or higher(
        meta.get("vectors_version"), VECTORS_VERSION
    )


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
        if _too_new(meta):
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


def _window_hashes(db: sqlite3.Connection) -> list[tuple[str]]:
    """Return the hashes of every window of an index, and none for an older index."""
    made = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='windows'"
    ).fetchone()
    if made is None:
        return []
    return db.execute("SELECT DISTINCT content_hash FROM windows").fetchall()


def _best_of_each(identifiers: Sequence[int], scores: Any) -> tuple[Any, Any]:
    """Return each chunk id once, with the best score of its rows.

    A chunk with windows has a row for itself and one for each window,
    and the best of them is how near the chunk comes to the query.
    Return the input as it is when no id repeats.
    """
    import numpy

    ids = numpy.asarray(identifiers, dtype=numpy.int64)
    unique, inverse = numpy.unique(ids, return_inverse=True)
    if len(unique) == len(ids):
        return identifiers, scores
    best = numpy.full(len(unique), -numpy.inf, dtype=numpy.float32)
    numpy.maximum.at(best, inverse, scores)
    return unique.tolist(), best


def _place_of(chunk: Chunk) -> str | None:
    """Return the place of *chunk* as the JSON the place column holds."""
    if chunk.place is None:
        return None
    return json.dumps(chunk.place.to_dict(), sort_keys=True)


def _busy(path: Path, exc: sqlite3.OperationalError) -> Exception:
    """Return the error to raise for *exc*, named when a writer holds the file."""
    text = str(exc)
    if "lock" not in text and "busy" not in text:
        return exc
    return StoreBusy(
        f"Another process holds the index {path}. "
        f"An index run keeps the file until the run ends."
    )


def _code_of(exc: sqlite3.DatabaseError) -> int:
    """Return the code of *exc* without its variant, which the high bytes hold."""
    return exc.sqlite_errorcode & 0xFF


def _wrong_width(found: int, width: int) -> ValueError:
    """Return the error for a vector of *found* dimensions in a query of *width*."""
    return ValueError(
        f"The index holds {found}-dimension vectors but the query "
        f"has {width}. Re-index with the current model."
    )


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
    # The chunking stamp that its files were read under, or empty.
    chunking: str = ""
    # The version of its tables, or empty.
    schema: str = ""


class _Kept(NamedTuple):
    """The matrix that a store keeps between queries, and the state it is of."""

    token: tuple[int, int, int]
    matrix: Matrix
    # The state of the store of vectors. While it stays, a hash names the
    # vector it named.
    proof: tuple[int, int]
    # Whether each chunk and each window has a row.
    whole: bool

    def current(self, token: tuple[int, int, int]) -> bool:
        """Return True when no write since then can change the matrix.

        A new vector gives a whole matrix no row. So a commit to the store
        of vectors, the last part of *token*, makes only the other kind old.
        """
        return self.token == token or (self.whole and self.token[:2] == token[:2])


def _readable[**P, R](
    read: Callable[Concatenate["SqliteVectorStore", P], R],
) -> Callable[Concatenate["SqliteVectorStore", P], R]:
    """Make *read* raise ``StoreTooNew`` once a newer ish made the tables.

    A newer ish makes its tables in the same file, while this store is open.
    It can do so between the look and the read, so look again after an error.
    """

    @wraps(read)
    def call(store: "SqliteVectorStore", *args: P.args, **kwargs: P.kwargs) -> R:
        store._look_at_version()
        try:
            return read(store, *args, **kwargs)
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                store._look_at_version()
            raise

    return call


class SqliteVectorStore:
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
        file stops the change to the tables of this ish.
        """
        self._rank = ranker
        self._model_id = model_id
        self._path = db_path
        self._identity = {
            "root": root,
            "repository": repository,
            "checkout": checkout,
        }
        self._shared = shared
        self._siblings = list(siblings)
        # Where the vectors are, as SQL names the table.
        self._vectors = "main.vectors"
        # Whether a write of this store has set the modes of the files.
        self._tightened = False
        _make_private(db_path)

        # The TUI reaches the store from a worker thread, so the connection
        # may not stay bound to the thread that opened it.
        self._lock = threading.RLock()
        # The scored matrix, kept between queries. Reading every vector
        # out of SQLite and joining it cost more than the arithmetic:
        # measured on 23,215 chunks, 118 ms a query against 2 ms.
        self._matrix_cache: _Kept | None = None
        # One Path for each file, shared by its chunks. A filtered search
        # builds a chunk for each row it walks, tens of thousands, and
        # parsing a path again for each cost more than the filter itself.
        self._paths: dict[str, Path] = {}
        self._writes = 0
        # When this store last wrote, and the index state the matrix
        # file beside it was last read or written under.
        self._last_write = 0.0
        # Whether a query brought the matrix up to date from the rows that
        # changed. Such a matrix waits for close to reach the file.
        self._brought_up_to_date = False
        # The count of the commits of other connections at the last look at
        # the version of the index. A version changes only with a commit.
        self._looked: int | None = None
        # A second close finds the connection gone, so it does nothing.
        self._closed = False
        self._matrix_file = MatrixFile(
            db_path.with_name(db_path.name + MATRIX_SUFFIX),
            model_id,
            db_path.with_name(db_path.name + FORMAT_1_SUFFIX),
        )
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
            raise _busy(db_path, exc) from exc

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _meta(self) -> dict[str, str] | None:
        """Return what the index says about itself, or None for a new file."""
        found = self._db.execute(
            "SELECT name FROM main.sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if found is None:
            return None
        return dict(self._db.execute("SELECT key, value FROM main.meta").fetchall())

    def _refuse_newer(self, meta: Mapping[str, str] | None) -> None:
        """Raise ``StoreTooNew`` when *meta* says that a newer ish wrote the index."""
        if meta is not None and _too_new(meta):
            raise StoreTooNew(self._identity["root"] or self._path)

    def _look_at_version(self) -> None:
        """Raise ``StoreTooNew`` when a newer ish wrote the index since the open.

        Ask SQLite for its count of the commits of others, and read the
        version only when it moved.
        """
        with self._lock:
            row = self._db.execute("PRAGMA main.data_version").fetchone()
            if row[0] != self._looked:
                self._refuse_newer(self._meta())
                self._looked = row[0]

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
                if _code_of(exc) != sqlite3.SQLITE_CORRUPT:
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
        self._ensure_windows()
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
                if _code_of(exc) not in UNREADABLE:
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
                damaged = _code_of(exc) == sqlite3.SQLITE_CORRUPT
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

    def _ensure_windows(self) -> None:
        """Add the table of windows to an index made before it existed.

        Write nothing when it is there, so opening an index stays free.
        """
        made = self._db.execute(
            "SELECT name FROM main.sqlite_master WHERE type='table' AND name='windows'"
        ).fetchone()
        if made is None:
            with self._alone():
                self._db.executescript(WINDOWS_SCHEMA)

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
        nothing = Record({}, newer=False)
        try:
            db = read_only(db_path)
        except sqlite3.Error:
            return nothing
        try:
            meta = {
                str(key): str(value)
                for key, value in db.execute("SELECT key, value FROM meta")
            }
        except sqlite3.Error:
            return nothing
        finally:
            db.close()
        places = ("root", "repository", "checkout")
        identity = {key: Path(meta[key]) for key in places if key in meta}
        return Record(
            identity,
            _too_new(meta),
            meta.get("chunking", ""),
            meta.get("schema_version", ""),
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
            db = read_only(db_path)
        except sqlite3.Error:
            return None
        try:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM files WHERE path = ?", (str(path),)
            ).fetchone()
        except sqlite3.Error:
            return None
        finally:
            db.close()
        if row is None:
            return None
        found = dict(row)
        return FileStamp(found["mtime_ns"], found["size"], found.get("version") or "")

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
                if not read_only_file and _busy(self._path, exc) is exc:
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

    def close(self) -> None:
        """Close the database connection.

        Leave the matrix file current first. A store that wrote held
        the file back while it wrote, and the next process would read
        the blobs again.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._save_matrix_if_current()
            self._matrix_cache = None
            self._db.close()

    def __enter__(self) -> "SqliteVectorStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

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

    @_readable
    def vectors(self, hashes: Collection[str]) -> Mapping[str, Sequence[float]]:
        """Return the vector of each of *hashes* this model has stored."""
        found: dict[str, Sequence[float]] = {}
        ordered = list(dict.fromkeys(hashes))
        for start in range(0, len(ordered), 500):
            batch = ordered[start : start + 500]
            marks = ",".join("?" * len(batch))
            with self._lock:
                rows = self._db.execute(
                    f"SELECT content_hash, data FROM {self._vectors} "  # noqa: S608
                    f"WHERE model_id = ? AND content_hash IN ({marks})",
                    [self._model_id, *batch],
                ).fetchall()
            found.update({str(digest): _unpack(data) for digest, data in rows})
        return found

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
        """Replace everything held for *path*, the windows of its chunks with it."""
        text = str(path)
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
            if windows:
                held = self._db.execute(
                    "SELECT id, content_hash FROM chunks WHERE path = ?", (text,)
                ).fetchall()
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

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    @_readable
    def chunks(self) -> Sequence[Chunk]:
        """Return every chunk the store holds, ordered by path then line."""
        with self._lock:
            rows = self._db.execute(
                "SELECT path, kind, language, symbol, start_line, end_line, place "
                "FROM chunks ORDER BY path, start_line"
            ).fetchall()
        return [self._to_chunk(row) for row in rows]

    @_readable
    def count(self) -> int:
        """Return how many chunks the store holds."""
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) FROM chunks").fetchone()
        return int(row[0])

    @_readable
    def indexed_paths(self) -> Sequence[Path]:
        """Return every file the store has read, chunks or none."""
        with self._lock:
            rows = self._db.execute("SELECT path FROM files ORDER BY path").fetchall()
        return [Path(str(row[0])) for row in rows]

    @_readable
    def chunk_paths(self) -> Sequence[Path]:
        """Return every file that holds at least one chunk."""
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT path FROM chunks ORDER BY path"
            ).fetchall()
        return [Path(str(row[0])) for row in rows]

    def _to_chunk(self, row: Sequence[Any]) -> Chunk:
        """Build a Chunk from the stored column order.

        Leave the text empty. The index holds no source, so a caller
        that needs it reads the file.
        """
        path, kind, language, symbol, start, end, place = row[:7]
        return Chunk(
            path=self._path_of(str(path)),
            text="",
            kind=str(kind),
            language=str(language),
            symbol=None if symbol is None else str(symbol),
            start_line=int(start),
            end_line=int(end),
            place=None if place is None else location_from_dict(json.loads(place)),
        )

    def _path_of(self, name: str) -> Path:
        """Return the one ``Path`` of the file stored as *name*."""
        found = self._paths.get(name)
        if found is None:
            found = self._paths.setdefault(name, Path(name))
        return found

    @_readable
    def search(
        self,
        query_vector: Sequence[float],
        query_text: str = "",
        limit: int = 5,
        keep: ResultFilter = None,
    ) -> Sequence[Match]:
        """Rank chunks by vector similarity, fused with a lexical order."""
        return self._rank(
            query_vector,
            query_text,
            limit,
            keep,
            semantic=self._semantic,
            lexical=self._lexical,
        )

    def _lexical(
        self, query_text: str, limit: int, keep: ResultFilter = None
    ) -> list[Chunk]:
        """Return the *limit* chunks *keep* allows, best BM25 match first."""
        if not _fts_query(query_text) or limit <= 0:
            return []

        in_view = file_test(keep)
        answers: dict[str, bool] = {}
        kept: list[Chunk] = []
        with self._lock:
            # Another process can commit between two statements, and a
            # transaction gives every read one state of the index. One that
            # is open already does too, and its owner ends it. Under WAL the
            # open read blocks no writer, and no writer blocks it.
            begins = not self._db.in_transaction
            # An interrupt can arrive as BEGIN returns, or as a context
            # manager starts or ends. So begin inside the try, and close the
            # pages and end the transaction in a finally, with no manager.
            try:
                if begins:
                    self._db.execute("BEGIN")
                # Close the pages before the transaction ends. A statement
                # that is still open holds the state past its end.
                pages = self._best_first(query_text, max(limit, DETAIL_BATCH))
                try:
                    # Read in pages and stop at the limit, so a filter that
                    # rejects most rows still finds a full page behind them.
                    for row in itertools.chain.from_iterable(pages):
                        if in_view is not None:
                            name = str(row[0])
                            if name not in answers:
                                answers[name] = in_view(self._path_of(name))
                            if not answers[name]:
                                continue
                        chunk = self._to_chunk(row)
                        if keep is None or keep(chunk):
                            kept.append(chunk)
                            if len(kept) == limit:
                                break
                finally:
                    pages.close()
            except sqlite3.OperationalError as exc:
                # A damaged lexical index must not fail the whole query.
                log.debug("Lexical search skipped: %s", exc)
                return []
            finally:
                if begins:
                    self._db.rollback()

        return kept

    def _best_first(self, text: str, size: int) -> Generator[Sequence[Sequence[Any]]]:
        """Read the chunks that hold a word of *text*, best first, in pages.

        Give the columns that ``_to_chunk`` reads, for at most *size* chunks
        a page. Order the chunks by BM25, and chunks of one score by their
        ids. Call this inside one transaction.
        """
        phrases = _phrases(text)
        if len(phrases) <= JOINED_WORDS:
            found = self._db.execute(
                "SELECT c.path, c.kind, c.language, c.symbol, "
                "       c.start_line, c.end_line, c.place "
                "FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
                "WHERE chunks_fts MATCH ? "
                "ORDER BY bm25(chunks_fts, 2.0, 1.0)",
                (_fts_query(text),),
            )
            try:
                while rows := found.fetchmany(size):
                    yield rows
            finally:
                found.close()
            return

        identifiers, scores = self._bm25(phrases)
        # The ids rise, and a stable sort keeps their order in a tie.
        order = identifiers[scores.argsort(kind="stable")].tolist()
        size = min(size, ROW_BATCH)
        for start in range(0, len(order), size):
            yield [row[1:] for row in self._rows(order[start : start + size])]

    def _bm25(self, phrases: Sequence[str]) -> tuple[Any, Any]:
        """Return the ids of the chunks that hold a phrase, and their scores.

        The ids rise. The lowest score is the best match. Each score is
        the one of all *phrases* joined with OR.

        BM25 adds the scores of the phrases. Ask for one phrase at a time,
        once for each different stem, and add the scores in the order of
        the query, because the last bits of a sum depend on the order. The
        memory follows the matches of the stems, not the length of the
        query.

        The sum is the same to the last bit, unless the compiler of SQLite
        fused the multiplication and the addition of a term. That leaves out
        one rounding, so chunks with nearly equal scores can trade places.
        """
        import numpy

        named = [
            (stem, phrase)
            for stem, phrase in zip(_stems(phrases), phrases, strict=True)
            if stem
        ]
        hits: dict[tuple[str, ...], Any] = {}
        for stem, phrase in named:
            if stem not in hits:
                hits[stem] = numpy.fromiter(
                    self._db.execute(
                        "SELECT rowid, bm25(chunks_fts, 2.0, 1.0) "
                        "FROM chunks_fts WHERE chunks_fts MATCH ?",
                        (phrase,),
                    ),
                    dtype=[("id", "int64"), ("score", "float64")],
                )

        # The ids of an index can lie far apart, so size no array by an id.
        # Give each chunk that matched a position. The empty array stands
        # for a query with no stem.
        identifiers = numpy.unique(
            numpy.concatenate(
                [numpy.empty(0, "int64"), *(found["id"] for found in hits.values())]
            )
        )
        positions = {
            stem: numpy.searchsorted(identifiers, found["id"])
            for stem, found in hits.items()
        }
        scores = numpy.zeros(len(identifiers))
        for stem, _phrase in named:
            scores[positions[stem]] += hits[stem]["score"]
        return identifiers, scores

    def _semantic(
        self, query_vector: Sequence[float], top: int, keep: ResultFilter = None
    ) -> list[Match]:
        """Return the *top* chunks *keep* allows, most similar first.

        Read only the vectors, score them as one matrix, then read the
        details of the few that won. Fetching every row's text and
        building a chunk for each cost far more than the arithmetic:
        measured on 7000 chunks, the multiplication took 1 ms while
        materializing every row took 60.
        """
        norm = math.sqrt(sum(value * value for value in query_vector))
        if norm == 0.0 or top <= 0:
            return []

        import numpy

        identifiers, matrix = self._scored_matrix(len(query_vector))
        if len(identifiers) == 0:
            return []

        query = numpy.asarray(query_vector, dtype=numpy.float32) / norm
        identifiers, scores = _best_of_each(identifiers, matrix @ query)

        if keep is None:
            count = min(top, len(identifiers))
            best = numpy.argpartition(-scores, count - 1)[:count]
            best = best[numpy.argsort(-scores[best], kind="stable")]
            return self._details(identifiers, scores, best)

        # Walk the whole order a slice at a time and stop once the filter
        # has let *top* through, so a narrow filter still fills its page.
        order = numpy.argsort(-scores, kind="stable")
        step = max(top, DETAIL_BATCH)
        in_view = file_test(keep)
        files: int | None = None
        kept: list[Match] = []
        start = 0
        while start < len(order):
            for match in self._details(
                identifiers, scores, order[start : start + step]
            ):
                if keep(match.chunk):
                    kept.append(match)
                    if len(kept) == top:
                        return kept
            start += step
            if in_view is None:
                continue
            # The share that passed tells how many rows fill the page. To
            # ask about one file costs less than to read one row, so ask
            # about each file once those rows outnumber the files.
            if files is None:
                files = self._count_files()
            missing = (top - len(kept)) * start // (len(kept) + 1)
            if min(missing, len(order) - start) > files:
                order = self._in_view(identifiers, order[start:], in_view)
                start, in_view = 0, None
        return kept

    def _count_files(self) -> int:
        """Return how many files the store has read."""
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) FROM files").fetchone()
        return int(row[0])

    def _in_view(
        self, identifiers: Sequence[int], order: Any, in_view: FileTest
    ) -> Any:
        """Return the positions of *order* that belong to a file in view.

        Ask *in_view* once for each file, and keep the order. Read the ids
        of the files that pass or of the files that fail, whichever are
        fewer, so a filter that most files pass reads few rows.
        """
        import numpy

        with self._lock:
            rows = self._db.execute("SELECT path FROM files").fetchall()
        passed: list[str] = []
        failed: list[str] = []
        for (path,) in rows:
            name = str(path)
            (passed if in_view(self._path_of(name)) else failed).append(name)
        most_pass = len(failed) < len(passed)
        fewer = failed if most_pass else passed

        held: list[int] = []
        for first in range(0, len(fewer), FILE_BATCH):
            batch = fewer[first : first + FILE_BATCH]
            marks = ",".join("?" * len(batch))
            with self._lock:
                rows = self._db.execute(
                    f"SELECT id FROM chunks WHERE path IN ({marks})",  # noqa: S608
                    batch,
                ).fetchall()
            held.extend(int(row[0]) for row in rows)
        ids = numpy.asarray(identifiers)[order]
        return order[numpy.isin(ids, held, invert=most_pass)]

    def _scored_matrix(self, width: int):
        """Return the chunk ids and their vectors as one matrix.

        Build it once and keep it, because a query changes only the
        vector it is multiplied by. Build it again when this store has
        written since, or when another connection has committed. Map the
        file beside the index when it describes the index as it is.
        Otherwise bring the kept matrix up to date from the rows that
        changed, or read the blobs out of SQLite.

        A chunk with no vector yet has no row. Another index of the
        repository can store its vector, and this index then changes in
        nothing. So bring a matrix that lacks a row up to date after each
        commit to the store of vectors, and never write it to the file.
        """
        with self._lock:
            token = self._token()
            cache = self._matrix_cache
            if cache is not None and cache.current(token):
                return cache.matrix.identifiers, cache.matrix.vectors

            # Read the stamp, the proof, and the rows in one state of the
            # index. Begin inside the try, as ``_lexical`` does.
            begins = not self._db.in_transaction
            held = None
            read = False
            try:
                if begins:
                    self._db.execute("BEGIN")
                stamp = self._stamp()
                proof = self._proof()
                rows = self._count_rows()
                found = self._matrix_file.map(width, stamp, rows)
                if found is None:
                    held = self._updatable(width, proof)
                if held is not None:
                    found = self._updated(held, width)
                elif found is None:
                    found = self._read(width)
                    read = True
            finally:
                if begins:
                    self._db.rollback()

            whole = len(found.identifiers) == rows
            settled = time.monotonic() - self._last_write > SETTLE_SECONDS
            # A matrix read from the blobs is written to the file at once,
            # so the next process maps it. A matrix brought up to date
            # waits for close, because a write of the whole file costs
            # more than the update itself.
            if held is not None:
                self._brought_up_to_date = True
            elif read and rows and whole and (self._writes == 0 or settled):
                self._matrix_file.save(stamp, found)
            self._matrix_cache = _Kept(token, found, proof, whole)
            return found.identifiers, found.vectors

    def _updatable(self, width: int | None, proof: tuple[int, int]) -> Matrix | None:
        """Return the kept matrix when it can be brought up to date, or None.

        *proof* must show that no stored vector changed or went away since
        the kept matrix was read. The width must be *width*, when one is
        named.
        """
        cache = self._matrix_cache
        if cache is None or cache.proof != proof:
            return None
        held = cache.matrix
        if width is not None and width != int(held.vectors.shape[1]):
            return None
        return held

    def _read(self, width: int | None) -> Matrix:
        """Return the matrix of every blob, of vectors of *width*.

        With no *width*, take the width of the vectors. Raise ValueError
        for a vector of another width. Call this inside one transaction.
        """
        rows = self._vector_rows()
        if width is None:
            width = rows[0][2] if rows else 0
        wrong = next((row[2] for row in rows if row[2] != width), None)
        if wrong is not None:
            raise _wrong_width(wrong, width)
        return joined(rows, width)

    def _updated(self, held: Matrix, width: int) -> Matrix:
        """Return *held* brought up to date, with the vectors of new hashes read.

        Read the id and the hash of each row, and the vector of each hash
        that *held* does not have. A hash that *held* has stands for the
        same vector, because the caller proved that no vector changed.
        """
        keys = self._row_keys()
        where = {key: row for row, key in enumerate(held.key_list())}
        fetched = self._vectors_of({key for _id, key in keys if key not in where})
        wrong = next((dim for dim, _data in fetched.values() if dim != width), None)
        if wrong is not None:
            raise _wrong_width(wrong, width)
        vectors = {key: data for key, (_dim, data) in fetched.items()}
        return updated(held, where, keys, vectors)

    def _vector_rows(self) -> list[tuple[int, bytes, int, bytes]]:
        """Read the id, the hash, the width, and the vector of every row.

        Give a row for each chunk, in the order of the ids, then a row
        for each window, in the order of the table. A window row carries
        the id of its chunk, so a chunk with windows has several rows,
        and a search takes the best of them. Name the order, so that a
        matrix brought up to date has the rows of one read from the
        blobs. Call this inside one transaction.
        """
        rows = self._db.execute(
            "SELECT c.id, CAST(c.content_hash AS BLOB), v.dim, v.data "
            "FROM main.chunks c "
            f"CROSS JOIN {self._vectors} v "  # noqa: S608
            "ON v.content_hash = c.content_hash AND v.model_id = ? "
            "ORDER BY c.id",
            (self._model_id,),
        ).fetchall()
        rows += self._db.execute(
            "SELECT w.chunk_id, CAST(w.content_hash AS BLOB), v.dim, v.data "
            "FROM main.windows w "
            f"CROSS JOIN {self._vectors} v "  # noqa: S608
            "ON v.content_hash = w.content_hash AND v.model_id = ? "
            "ORDER BY w.rowid",
            (self._model_id,),
        ).fetchall()
        return rows

    def _row_keys(self) -> list[tuple[int, bytes]]:
        """Read the id and the hash of every row, in the order of ``_vector_rows``.

        Read no vector. A row whose hash has no vector is here too.
        """
        keys = self._db.execute(
            "SELECT id, CAST(content_hash AS BLOB) FROM main.chunks ORDER BY id"
        ).fetchall()
        keys += self._db.execute(
            "SELECT chunk_id, CAST(content_hash AS BLOB) FROM main.windows "
            "ORDER BY rowid"
        ).fetchall()
        return keys

    def _vectors_of(self, keys: Collection[bytes]) -> dict[bytes, tuple[int, bytes]]:
        """Return the width and the vector of each of *keys* this model has."""
        ordered = [key.decode("utf-8") for key in keys]
        found: dict[bytes, tuple[int, bytes]] = {}
        for start in range(0, len(ordered), ROW_BATCH):
            batch = ordered[start : start + ROW_BATCH]
            marks = ",".join("?" * len(batch))
            rows = self._db.execute(
                "SELECT CAST(content_hash AS BLOB), dim, data "
                f"FROM {self._vectors} "  # noqa: S608
                f"WHERE model_id = ? AND content_hash IN ({marks})",
                [self._model_id, *batch],
            ).fetchall()
            found.update({key: (dim, data) for key, dim, data in rows})
        return found

    def _vectors_schema(self) -> str:
        """Return the name of the database that holds the vectors."""
        return self._vectors.split(".")[0]

    def _proof(self) -> tuple[int, int]:
        """Return the state of the store of vectors that a kept matrix needs.

        A vector of a hash changes only when its table is made again,
        which moves the schema cookie, or when a prune deletes it, which
        ``prune_vectors`` counts. While both stay, each hash names the
        vector it named. The proof holds for writers of this version and
        later. A release before it counts no prune, and its sweep followed
        by another embedding of the same text can go unseen.
        """
        schema = self._vectors_schema()
        cookie = self._db.execute(f"PRAGMA {schema}.schema_version").fetchone()
        row = self._db.execute(
            f"SELECT value FROM {schema}.meta WHERE key = 'pruned'"  # noqa: S608
        ).fetchone()
        return int(cookie[0]), 0 if row is None else int(row[0])

    def _token(self) -> tuple[int, int, int]:
        """Return what moves when a write can change the matrix.

        Give the count of the writes of this store, then SQLite's counter of
        the commits of other connections, to the index and to the store of
        vectors.
        """
        index, vectors = (
            int(self._db.execute(f"PRAGMA {schema}.data_version").fetchone()[0])
            for schema in ("main", self._vectors_schema())
        )
        return self._writes, index, vectors

    def _count_rows(self) -> int:
        """Return how many rows a matrix has when no vector is absent."""
        row = self._db.execute(
            "SELECT (SELECT COUNT(*) FROM main.chunks) "
            "+ (SELECT COUNT(*) FROM main.windows)"
        ).fetchone()
        return int(row[0])

    def _stamp(self) -> tuple[int, int]:
        """Return the index state a matrix file must match to be current.

        The generation counts the writes made through this class. The
        row count guards against a writer that did not count, such as
        an older release still resident.
        """
        row = self._db.execute(
            "SELECT value FROM meta WHERE key = 'generation'"
        ).fetchone()
        generation = 0 if row is None else int(row[0])
        held = int(self._db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        return generation, held

    def _save_matrix_if_current(self) -> None:
        """Leave the matrix file current when this store wrote.

        A store that wrote within the settle time kept the file back on
        each miss, and an index run never scores a matrix at all.
        Closing is when nothing waits on it. Build the matrix again when
        the kept one is stale or absent, so the first query of the next
        process maps the file and does not read the blobs. Leave the
        file current as well when a query brought the matrix up to date
        and the matrix is still current. Write no matrix that lacks a row.
        """
        if not self._writes and not self._brought_up_to_date:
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
            elif not self._writes:
                # A store that only read leaves a stale matrix alone.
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

    def _details(
        self, identifiers: Sequence[int], scores: Any, best: Any
    ) -> list[Match]:
        """Read the chunks behind the rows at positions *best*, in that order."""
        order = [int(identifiers[index]) for index in best]
        found = {int(identifiers[index]): float(scores[index]) for index in best}
        return [
            Match(self._to_chunk(row), found[int(key)])
            for key, *row in self._rows(order)
        ]

    def _rows(self, order: Sequence[int]) -> list[tuple[Any, ...]]:
        """Read the row of each chunk that *order* names by id, in that order.

        The id comes first, then the columns that ``_to_chunk`` reads. An id
        that no chunk has gives no row.
        """
        marks = ",".join("?" * len(order))
        with self._lock:
            rows = self._db.execute(
                "SELECT id, path, kind, language, symbol, start_line, end_line, "
                f"place FROM chunks WHERE id IN ({marks})",  # noqa: S608
                order,
            ).fetchall()
        by_id = {int(row[0]): row for row in rows}
        return [by_id[key] for key in order if key in by_id]

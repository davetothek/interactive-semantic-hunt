"""Answer from an open index: the queries that a writer and a reader share.

``store.py`` opens an index to write it, and ``reader.py`` to read it alone.
Each opens the connection in its own way, and the queries here run on it.
"""

import array
import contextlib
import itertools
import json
import logging
import math
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, NamedTuple, Self

from ish.adapters.vector_store._words import row_key
from ish.adapters.vector_store.sqlite._matrix import (
    FORMAT_1_SUFFIX,
    MATRIX_SUFFIX,
    Matrix,
    MatrixFile,
    joined,
    updated,
)
from ish.adapters.vector_store.sqlite._schema import TOKENIZER, too_new
from ish.application.ports.vector_store import (
    FileTest,
    Ranker,
    ResultFilter,
    StoreTooNew,
    file_test,
)
from ish.domain.chunk import Chunk
from ish.domain.location import location_from_dict
from ish.domain.match import Match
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

# Count a word of a query at most this many times. Each repeat raises the
# weight of its word, so this keeps more than one. A log that a person
# pastes repeats one name hundreds of times, and this bounds the weight of
# that name against the other words.
MAX_REPEATS = 8

# Ask FTS5 for a query of at most this many words in one expression, which
# sorts the matches inside SQLite and reads the first rows alone. The time
# of one expression grows with the square of its words, so score a longer
# query one stem at a time. Both give the same order, but for chunks whose
# scores differ by rounding alone. ``_bm25`` says when.
JOINED_WORDS = 64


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


def _wrong_width(found: int, width: int) -> ValueError:
    """Return the error for a vector of *found* dimensions in a query of *width*."""
    return ValueError(
        f"The index holds {found}-dimension vectors but the query "
        f"has {width}. Re-index with the current model."
    )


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
    read: Callable[Concatenate["Queries", P], R],
) -> Callable[Concatenate["Queries", P], R]:
    """Run *read* inside ``_reading()`` of its store."""

    @wraps(read)
    def call(store: "Queries", *args: P.args, **kwargs: P.kwargs) -> R:
        return store._reading(lambda: read(store, *args, **kwargs))

    return call


def _in_one_state[**P, R](
    method: Callable[Concatenate["Queries", P], R],
) -> Callable[Concatenate["Queries", P], R]:
    """Run each statement of a method on one state of the index.

    Another process can commit between two statements. A file that it writes again
    has other ids then, so a chunk that the first statement found is gone at the
    second. A transaction gives every read one state. One that is open already
    does too, and its owner ends it. Under WAL the open read blocks no writer, and
    no writer blocks it.
    """

    @wraps(method)
    def call(store: "Queries", *args: P.args, **kwargs: P.kwargs) -> R:
        with store._lock:
            begins = not store._db.in_transaction
            # An interrupt can arrive as BEGIN returns, or as a context manager
            # starts or ends. So begin inside the try, with no manager.
            try:
                if begins:
                    store._db.execute("BEGIN")
                return method(store, *args, **kwargs)
            finally:
                if begins:
                    store._db.rollback()

    return call


class Queries:
    """Read the chunks and the vectors of one index over an open connection.

    A subclass opens ``_db``, and says in ``_vectors`` where the vectors are.
    """

    _db: sqlite3.Connection

    def __init__(
        self, db_path: Path, *, model_id: str, tree: Path | None, ranker: Ranker
    ) -> None:
        """Read the index at *db_path* of *tree*, and open nothing yet.

        *ranker* is the ranking policy a search runs.
        """
        self._rank = ranker
        self._model_id = model_id
        self._path = db_path
        self._tree = tree
        # Where the vectors are, as SQL names the table.
        self._vectors = "main.vectors"
        # The TUI reaches the store from a worker thread, so the connection
        # may not stay bound to the thread that opened it.
        self._lock = threading.RLock()
        # The scored matrix, kept between queries. Reading every vector
        # out of SQLite and joining it cost more than the arithmetic:
        # measured on 23,215 chunks, 118 ms a query against 2 ms.
        self._matrix_cache: _Kept | None = None
        # The matrix and the query of the last scores, with the ids and the scores.
        self._scores: tuple[Any, Any, Any, Any] | None = None
        # One Path for each file, shared by its chunks. A filtered search
        # builds a chunk for each row it walks, tens of thousands, and
        # parsing a path again for each cost more than the filter itself.
        self._paths: dict[str, Path] = {}
        # The writes of this connection, which SQLite's counter leaves out.
        self._writes = 0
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

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Close the database connection."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._before_close()
            self._matrix_cache = self._scores = None
            self._db.close()

    def _before_close(self) -> None:
        """Use the connection a last time. A reader has nothing to do."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _reading[R](self, read: Callable[[], R]) -> R:
        """Run *read*. Raise ``StoreTooNew`` once a newer ish made the tables.

        A newer ish makes its tables in the same file, while this store is
        open. It can do so between the look and the read, so look again after
        an error.
        """
        self._look_at_version()
        try:
            return read()
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                self._look_at_version()
            raise

    def _meta(self) -> dict[str, str] | None:
        """Return what the index says about itself, or None for a new file."""
        if not self._has_table("meta"):
            return None
        return dict(self._db.execute("SELECT key, value FROM main.meta").fetchall())

    def _has_table(self, name: str) -> bool:
        """Return True when the index has the table *name*."""
        found = self._db.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return found is not None

    def _refuse_newer(self, meta: Mapping[str, str] | None) -> None:
        """Raise ``StoreTooNew`` when *meta* says that a newer ish wrote the index."""
        if meta is not None and too_new(meta):
            raise StoreTooNew(self._tree or self._path)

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

    @_readable
    @_in_one_state
    def rows_of(
        self,
        names: Sequence[str],
        query_vector: Sequence[float],
        limit: int,
        keep: ResultFilter = None,
    ) -> Sequence[Sequence[Match]]:
        """Return, for each name, the *limit* nearest chunks with a row of it.

        Walk the chunks of each name on its own. One name can be in every chunk, and
        each other name of a pasted log in one.
        """
        ids, scores = self._scored(query_vector)
        if len(ids) == 0 or not self._has_table("row_names"):
            return [[] for _ in names]

        found = []
        for name in names:
            having = self._with_row(name)
            at = ids.searchsorted(having)
            # A chunk with no vector yet has no score.
            at = at[ids.take(at, mode="clip") == having]
            found.append(self._nearest(ids[at], scores[at], limit, keep))
        return found

    def _with_row(self, name: str) -> Any:
        """Return the id of each chunk with a row of *name*.

        One text of all ids takes a fifth of the time of a row for each.
        """
        import numpy

        (ids,) = self._db.execute(
            "SELECT group_concat(chunk_id) FROM main.row_names WHERE name = ?",
            (row_key(name),),
        ).fetchone()
        return numpy.fromstring(ids or "", dtype=numpy.int64, sep=",")

    @_in_one_state
    def _lexical(
        self, query_text: str, limit: int, keep: ResultFilter = None
    ) -> list[Chunk]:
        """Return the *limit* chunks *keep* allows, best BM25 match first."""
        if not _fts_query(query_text) or limit <= 0:
            return []

        in_view = file_test(keep)
        answers: dict[str, bool] = {}
        kept: list[Chunk] = []
        # Close the pages before the transaction ends. A statement that is still
        # open holds the state past its end. Do so in a finally, with no manager,
        # because an interrupt can arrive as a manager starts or ends.
        try:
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

    @_in_one_state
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
        if top <= 0:
            return []
        return self._nearest(*self._scored(query_vector), top, keep)

    def _scored(self, query_vector: Sequence[float]) -> tuple[Any, Any]:
        """Return the id of each chunk with a vector, and how near it comes.

        The ids rise. A query of zeros comes near nothing. Keep the last answer,
        because a search asks for the nearest chunks, and then for the chunks with a
        row of a name.
        """
        import numpy

        norm = math.sqrt(sum(value * value for value in query_vector))
        if norm == 0.0:
            return numpy.empty(0, numpy.int64), numpy.empty(0, numpy.float32)
        identifiers, matrix = self._scored_matrix(len(query_vector))
        query = numpy.asarray(query_vector, dtype=numpy.float32) / norm
        kept = self._scores
        if (
            kept is None
            or kept[0] is not matrix
            or not numpy.array_equal(kept[1], query)
        ):
            ids, scores = _best_of_each(identifiers, matrix @ query)
            kept = self._scores = (matrix, query, numpy.asarray(ids), scores)
        return kept[2], kept[3]

    def _nearest(
        self, identifiers: Any, scores: Any, top: int, keep: ResultFilter
    ) -> list[Match]:
        """Return the *top* chunks of *identifiers* that *keep* allows, best first."""
        import numpy

        if len(identifiers) == 0:
            return []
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

        ``_semantic()`` calls it inside its transaction, so each read here is of
        one state of the index.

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
        token = self._token()
        cache = self._matrix_cache
        if cache is not None and cache.current(token):
            return cache.matrix.identifiers, cache.matrix.vectors

        held = None
        read = False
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

        whole = len(found.identifiers) == rows
        if held is not None or read:
            self._matrix_made(stamp, found, whole=whole, anew=read)
        self._matrix_cache = _Kept(token, found, proof, whole)
        return found.identifiers, found.vectors

    def _matrix_made(
        self, stamp: tuple[int, int], made: Matrix, *, whole: bool, anew: bool
    ) -> None:
        """Take note of a matrix that came from no file. A reader writes none.

        *stamp* is the state of the index that it is of. *whole* says that no
        row lacks its vector. *anew* says that it was read from the blobs, and
        not brought up to date from the matrix before it.
        """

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

        A search also reads each source beside its tree, and the index of a
        source can hold the vectors of another model alone. Ask for one vector
        first, because the read looks for the vector of each row.
        """
        one = self._db.execute(
            f"SELECT 1 FROM {self._vectors} WHERE model_id = ? LIMIT 1",  # noqa: S608
            (self._model_id,),
        ).fetchone()
        if one is None:
            return []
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

    def _has_each_vector(self) -> bool:
        """Return True when no row of a matrix lacks its vector of this model."""
        row = self._db.execute(
            "SELECT EXISTS (SELECT 1 FROM "
            "(SELECT content_hash FROM main.chunks "
            "UNION ALL SELECT content_hash FROM main.windows) AS r "
            f"WHERE NOT EXISTS (SELECT 1 FROM {self._vectors} v "  # noqa: S608
            "WHERE v.content_hash = r.content_hash AND v.model_id = ?))",
            (self._model_id,),
        ).fetchone()
        return not row[0]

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

"""Test the lexical half of a search for a long query of many names.

FTS5 scores one expression of every word in a time that grows with the
square of the words. The store scores a long query one stem at a time.
The one expression stays the reference for the order and the scores.
"""

import contextlib
import functools
import itertools
import math
import random
import sqlite3
import sys
import threading
from collections import Counter
from collections.abc import Callable, Hashable, Iterator, Mapping, Sequence
from pathlib import Path
from types import FrameType

import pytest

from ish.adapters.vector_store.sqlite import SqliteVectorStore
from ish.adapters.vector_store.sqlite import store as store_module
from ish.adapters.vector_store.sqlite.store import (
    JOINED_WORDS,
    MAX_REPEATS,
    _fts_query,
    _phrases,
)
from ish.application.ports.vector_store import FileFilter
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)
FILES = 12
CHUNKS = 25
# More than any search here can find.
ALL = 10_000

# The parts of the names in the index. Several are spellings of one stem.
PARTS = (
    "load loads loading config configs store stores stored queue queues timer "
    "timed reader read reading parse parser parsed http2 row rows max index "
    "indexes indexed"
).split()

SHORT = "queue timer"
# Each word counts at most MAX_REPEATS times, so one word is never enough.
LONG = " ".join(PARTS * MAX_REPEATS)


def make_chunk(name: str, path: str, line: int = 1) -> Chunk:
    return Chunk(
        path=Path(path),
        text=f"def {name}(): pass",
        kind="function",
        language="python",
        symbol=name,
        start_line=line,
        end_line=line + 1,
    )


def put(store: SqliteVectorStore, path: str, *names: str) -> None:
    """Store one chunk for each of *names* as the content of the file *path*."""
    store.set_file(
        Path(path),
        STAMP,
        [(make_chunk(name, path, line), name) for line, name in enumerate(names, 1)],
    )


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture()
def store(db_path: Path) -> Iterator[SqliteVectorStore]:
    """Yield a store of names of one to four parts, many of them equal."""
    rnd = random.Random(3)
    with SqliteVectorStore(db_path, model_id="m", ranker=rank) as store:
        for number in range(FILES):
            names = [
                "_".join(rnd.choices(PARTS, k=rnd.randint(1, 4))) for _ in range(CHUNKS)
            ]
            put(store, f"file{number}.py", *names)
        yield store


@functools.cache
def adds_exactly() -> bool:
    """Return whether BM25 of two words is, to the last bit, the sum of both.

    A compiler can fuse the multiplication and the addition of each term,
    which leaves out one rounding. One processor can run both builds, so ask
    SQLite itself, on a table that holds nothing of the store.
    """
    rnd = random.Random(5)

    def text(*words: str) -> tuple[str]:
        return (" ".join(word for word in words for _ in range(rnd.randint(1, 9))),)

    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE names USING fts5(name)")
        db.executemany(
            "INSERT INTO names VALUES (?)",
            [text("left", "right", "other") for _ in range(300)]
            + [text("other") for _ in range(600)],
        )
        left, right, both = (
            db.execute(
                "SELECT bm25(names) FROM names WHERE names MATCH ? ORDER BY rowid",
                (words,),
            ).fetchall()
            for words in ("left", "right", "left OR right")
        )
    assert len(both) == 300
    return all(
        first + second == score
        for (first,), (second,), (score,) in zip(left, right, both, strict=True)
    )


def rounding(text: str, scores: Mapping[Hashable, float]) -> float:
    """Return how far rounding alone can move one of the *scores* of *text*.

    A sum has one term for each word, all of one sign, so no part of the sum
    is larger than the score. SQLite rounds a fused sum once a term. The
    store rounds each term and each addition. One rounding moves a number by
    at most half of epsilon, so n terms move a score by less than n + 1
    times epsilon.
    """
    largest = max(map(abs, scores.values()), default=0.0)
    return (len(_phrases(text)) + 1) * sys.float_info.epsilon * largest


def check_order(
    text: str, found: Sequence[Hashable], scores: Mapping[Hashable, float]
) -> None:
    """Assert that *found* follows *scores* wherever rounding cannot decide.

    Rounding can move both scores of a pair. So each pair that is further
    apart than twice the rounding keeps its order.
    """
    assert Counter(found) == Counter(scores.keys()), text
    ordered = [scores[key] for key in found]
    behind = [
        highest - score
        for highest, score in zip(
            itertools.accumulate(ordered, max), ordered, strict=True
        )
    ]
    assert max(behind, default=0.0) <= 2 * rounding(text, scores), text


def reference(store: SqliteVectorStore, text: str) -> list[tuple[int, float]]:
    """Return the id and the score of each match of the one expression."""
    return store._db.execute(
        "SELECT f.rowid, bm25(chunks_fts, 2.0, 1.0) "
        "FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
        "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 2.0, 1.0)",
        (_fts_query(text),),
    ).fetchall()


def expected(store: SqliteVectorStore, text: str) -> list[tuple[str, int]]:
    """Return the place of each chunk in the order of the one expression.

    Where a sum of the scores is not exact, rounding can decide the order of
    a long query. There, check the order of the store against the scores of
    the one expression, and return it.
    """
    where = {
        key: (path, line)
        for key, path, line in store._db.execute(
            "SELECT id, path, start_line FROM chunks"
        )
    }
    scores = {where[key]: score for key, score in reference(store, text)}
    if adds_exactly() or len(_phrases(text)) <= JOINED_WORDS:
        return list(scores)
    found = places(store._lexical(text, limit=ALL))
    check_order(text, found, scores)
    return found


def places(chunks: list[Chunk]) -> list[tuple[str, int]]:
    return [(str(chunk.path), chunk.start_line) for chunk in chunks]


def scored(store: SqliteVectorStore, text: str) -> list[tuple[int, float]]:
    """Return the id and the score of each match, scored one stem at a time."""
    identifiers, scores = store._bm25(_phrases(text))
    order = scores.argsort(kind="stable")
    return list(zip(identifiers[order].tolist(), scores[order].tolist(), strict=True))


def check_scores(store: SqliteVectorStore, text: str) -> None:
    """Assert that the sum of the stems gives the scores of the one expression."""
    found, wanted = scored(store, text), reference(store, text)
    if adds_exactly():
        assert found == wanted, text
        return
    scores = dict(wanted)
    check_order(text, [key for key, _score in found], scores)
    off = max((abs(score - scores[key]) for key, score in found), default=0.0)
    assert off <= rounding(text, scores), text


def statements(store: SqliteVectorStore, search: Callable[[], object]) -> list[str]:
    """Return each statement that *search* runs on the connection of *store*."""
    seen: list[str] = []
    store._db.set_trace_callback(seen.append)
    try:
        search()
    finally:
        store._db.set_trace_callback(None)
    return seen


def matches(store: SqliteVectorStore, text: str) -> int:
    """Return how many times a search for *text* asks the lexical index."""
    seen = statements(store, lambda: store._lexical(text, limit=5))
    return sum(" MATCH " in statement for statement in seen)


def random_query(rnd: random.Random) -> str:
    """Return a query of a few words, or of about as many as one expression takes."""
    spellings: tuple[Callable[[str], str], ...] = (
        lambda word: word,
        str.upper,
        str.title,
        lambda word: f"_{word}",
        lambda word: f"{word}__",
        lambda word: f"{word}s",
        lambda word: f"{word}ing",
        lambda word: f"{word}_{rnd.choice(PARTS)}",
        lambda word: f"{word}__{rnd.choice(PARTS)}_{rnd.choice(PARTS)}",
        lambda word: f"missing{word}",
        lambda word: "_" * rnd.randint(1, 3),
    )
    words = [
        rnd.choice(spellings)(rnd.choice(PARTS))
        for _ in range(rnd.choice([rnd.randint(1, 12), rnd.randint(50, 250)]))
    ]
    # Repeat a part of the query, as a pasted log does.
    return " ".join(words + rnd.choices(words, k=rnd.randint(0, len(words))))


class TestALongQueryKeepsTheOrderOfOneExpression:
    """BM25 of an expression is the sum of the scores of its words.

    A float sum depends on the order of its terms, so the store adds the
    scores in the order of the query. Every comparison here is exact where
    ``adds_exactly`` holds, and allows for rounding alone elsewhere.
    """

    def test_random_queries(self, store: SqliteVectorStore) -> None:
        rnd = random.Random(11)
        lengths: Counter[bool] = Counter()
        for _ in range(400):
            text = random_query(rnd)
            lengths[len(_phrases(text)) > JOINED_WORDS] += 1
            check_scores(store, text)
            found = store._lexical(text, limit=ALL)
            assert places(found) == expected(store, text), text
        # The queries reach both ways to score, and each of them often.
        assert min(lengths[True], lengths[False]) > 100

    def test_the_first_page_is_the_head_of_the_order(
        self, store: SqliteVectorStore
    ) -> None:
        found = store._lexical(LONG, limit=7)
        assert places(found) == expected(store, LONG)[:7]

    def test_chunks_of_one_score_keep_the_order_of_their_ids(
        self, store: SqliteVectorStore
    ) -> None:
        for number in range(30):
            put(store, f"tie{number}.py", "gadget_wheel")
        text = " ".join(["gadget", "wheel", *(f"missing{n}" for n in range(80))])
        assert len({score for _id, score in scored(store, text)}) == 1
        found = store._lexical(text, limit=ALL)
        assert places(found) == [(f"tie{number}.py", 1) for number in range(30)]
        assert places(found) == expected(store, text)

    def test_names_that_match_nothing(self, store: SqliteVectorStore) -> None:
        text = " ".join(f"missing{n}" for n in range(JOINED_WORDS + 1))
        assert store._lexical(text, limit=5) == []

    def test_words_of_underscores_alone_have_no_score(
        self, store: SqliteVectorStore
    ) -> None:
        assert scored(store, "_ __ ___") == []
        assert scored(store, f"_ {SHORT} __") == scored(store, SHORT)
        check_scores(store, SHORT)

    def test_a_limit_of_nothing(self, store: SqliteVectorStore) -> None:
        assert store._lexical(LONG, limit=0) == []

    def test_ids_that_lie_far_apart(self, store: SqliteVectorStore) -> None:
        """An index that ran for months has ids far above its count of chunks."""
        with store._db:
            store._db.execute(
                "INSERT INTO chunks (id, path, content_hash, kind, language, "
                "symbol, terms, start_line, end_line) VALUES "
                "(?, 'file0.py', 'h', 'function', 'python', 'queue', 'queue', 99, 99)",
                (2**60,),
            )
        put(store, "late.py", "queue_timer", "load_config")
        check_scores(store, LONG)
        assert places(store._lexical(LONG, limit=ALL)) == expected(store, LONG)

    @pytest.mark.parametrize("text", [SHORT, LONG], ids=["short", "long"])
    def test_a_word_of_a_chunk_that_is_gone(
        self, store: SqliteVectorStore, text: str
    ) -> None:
        """A damaged index can still hold the words of a chunk that is gone."""
        order = expected(store, text)
        path, line = order[0]
        store._db.execute("DROP TRIGGER chunks_fts_delete")
        with store._db:
            store._db.execute(
                "DELETE FROM chunks WHERE path = ? AND start_line = ?", (path, line)
            )
        assert len(scored(store, text)) == len(order)
        assert places(store._lexical(text, limit=ALL)) == order[1:]


class TestALongQueryAsksOnceForEachStem:
    """The time of a search follows the stems of a query, not its words."""

    def test_spellings_and_repeats_of_a_stem_share_one_statement(
        self, store: SqliteVectorStore
    ) -> None:
        load = "load loads loading loaded LOAD _load_"
        connect = "connect connects connected connecting"
        text = f"{load} {connect} timer timers " * MAX_REPEATS
        assert len(_phrases(text)) > JOINED_WORDS
        assert matches(store, text) == 3

    def test_a_longer_query_of_the_same_stems_asks_no_more(
        self, store: SqliteVectorStore
    ) -> None:
        names = [f"{first}_{second}" for first in PARTS[:9] for second in PARTS[9:18]]
        once = " ".join(names)
        assert len(_phrases(once)) > JOINED_WORDS
        assert matches(store, f"{once} " * MAX_REPEATS) == matches(store, once)

    def test_a_short_query_is_one_statement(self, store: SqliteVectorStore) -> None:
        """One name must not pay for the sum of a long query."""
        names = [f"name{n}" for n in range(JOINED_WORDS)]
        assert matches(store, "queue") == 1
        assert matches(store, " ".join(names)) == 1
        assert matches(store, " ".join([*names, "queue"])) == JOINED_WORDS + 1

    def test_a_page_of_chunks_is_bounded(
        self, store: SqliteVectorStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SQLite limits the variables of a statement, whatever the limit is."""
        monkeypatch.setattr(store_module, "ROW_BATCH", 7)
        order = expected(store, LONG)
        found: list[Chunk] = []
        seen = statements(store, lambda: found.extend(store._lexical(LONG, limit=ALL)))
        assert places(found) == order
        reads = sum(" id IN (" in statement for statement in seen)
        assert reads == math.ceil(len(order) / 7)


@pytest.mark.parametrize("text", [SHORT, LONG], ids=["short", "long"])
class TestAFilterOfTheLexicalHalf:
    """A filter runs before the limit, for a query of any length."""

    def test_a_filter_that_rejects_most_chunks_still_fills_the_page(
        self, store: SqliteVectorStore, text: str
    ) -> None:
        order = expected(store, text)
        wanted = set(order[-3:])
        found = store._lexical(
            text,
            limit=3,
            keep=lambda chunk: (str(chunk.path), chunk.start_line) in wanted,
        )
        assert places(found) == order[-3:]

    def test_a_file_filter_asks_once_for_each_file(
        self, store: SqliteVectorStore, text: str
    ) -> None:
        asked: Counter[Path] = Counter()
        judged: list[Chunk] = []

        def in_view(path: Path) -> bool:
            asked[path] += 1
            return path == Path("file3.py")

        def even(chunk: Chunk) -> bool:
            judged.append(chunk)
            return chunk.start_line % 2 == 0

        found = store._lexical(
            text, limit=ALL, keep=FileFilter(chunk=even, file=in_view)
        )
        order = expected(store, text)
        assert places(found) == [
            (path, line) for path, line in order if path == "file3.py" and not line % 2
        ]
        assert set(asked) == {Path(path) for path, _line in order}
        assert set(asked.values()) == {1}
        assert {chunk.path for chunk in judged} == {Path("file3.py")}

    def test_a_filter_reads_the_state_that_the_search_reads(
        self, store: SqliteVectorStore, db_path: Path, text: str
    ) -> None:
        """Another process commits while the filter judges the first chunk."""
        before = store.count()
        counts: list[int] = []

        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as other:

            def keep(chunk: Chunk) -> bool:
                if not counts:
                    other.remove_files([Path("file0.py")])
                counts.append(store.count())
                return True

            found = store._lexical(text, limit=ALL, keep=keep)

        assert counts == [before] * len(found)
        assert store.count() == before - CHUNKS

    def test_no_other_thread_uses_the_connection_during_a_search(
        self, store: SqliteVectorStore, text: str
    ) -> None:
        """A statement of another thread would join the open transaction."""
        taken: list[bool] = []

        def take() -> None:
            taken.append(store._lock.acquire(blocking=False))
            if taken[-1]:
                store._lock.release()

        def keep(chunk: Chunk) -> bool:
            other = threading.Thread(target=take)
            other.start()
            other.join()
            return True

        assert len(store._lexical(text, limit=1, keep=keep)) == 1
        assert taken == [False]


class TestALongQueryReadsOneState:
    """Another process can commit between two statements of one search."""

    @pytest.mark.parametrize(
        ("mark", "number"),
        [(" MATCH ", 2), (" MATCH ", 12), (" id IN (", 1), (" id IN (", 2)],
    )
    def test_a_commit_between_two_statements_changes_no_result(
        self, store: SqliteVectorStore, db_path: Path, mark: str, number: int
    ) -> None:
        """The second store takes its turn just before one statement starts."""
        before = store._lexical(LONG, limit=ALL)
        seen: list[str] = []
        committed: list[bool] = []

        with SqliteVectorStore(db_path, model_id="m", ranker=rank) as other:

            def commit(statement: str) -> None:
                if mark not in statement:
                    return
                seen.append(statement)
                if len(seen) == number:
                    other.remove_files([Path("file0.py"), Path("file1.py")])
                    put(other, "file2.py", *["queue_timer"] * 40)
                    committed.append(True)

            store._db.set_trace_callback(commit)
            # Two pages of chunks, so a commit can also come between them.
            page = len(before) // 2 + 1
            kept: list[Chunk] = []

            def last_of_all(chunk: Chunk) -> bool:
                kept.append(chunk)
                return len(kept) == len(before)

            assert store._lexical(LONG, limit=page, keep=last_of_all) == before[-1:]
            store._db.set_trace_callback(None)

        assert committed == [True]
        assert kept == before
        after = store._lexical(LONG, limit=ALL)
        assert after != before
        assert places(after) == expected(store, LONG)

    def test_an_open_writer_does_not_block_the_search(
        self, store: SqliteVectorStore, db_path: Path
    ) -> None:
        before = store._lexical(LONG, limit=ALL)
        with sqlite3.connect(db_path, timeout=0) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("DELETE FROM chunks")
            assert store._lexical(LONG, limit=ALL) == before
            writer.rollback()
        writer.close()


def snapshot_ended(store: SqliteVectorStore, db_path: Path) -> bool:
    """Return whether *store* holds no transaction and no old state of the file.

    A checkpoint that empties the log needs every reader to let go of it.
    """
    with sqlite3.connect(db_path, timeout=0) as other:
        other.execute("UPDATE files SET size = size + 1")
        other.commit()
        busy = other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    other.close()
    return not store._db.in_transaction and not busy


def interrupted(search: Callable[[], object], point: int) -> BaseException | None:
    """Interrupt *search* at one *point*, and return the error that it raised.

    Python raises the interrupt of a ctrl+c as a Python function starts, or
    as a C function returns. Count those points from 1. Return None for a
    search that ends before *point*.
    """
    seen = 0

    def interrupt(frame: FrameType, event: str, arg: object) -> None:
        nonlocal seen
        seen += event in ("call", "c_return")
        if seen == point:
            raise KeyboardInterrupt

    try:
        sys.setprofile(interrupt)
        search()
    except KeyboardInterrupt as error:
        return error
    finally:
        sys.setprofile(None)
    return None


@pytest.mark.parametrize("text", [SHORT, LONG], ids=["short", "long"])
class TestALexicalSearchEndsItsTransaction:
    """A transaction left open holds one old state, and the log then grows."""

    def test_after_every_match(
        self, store: SqliteVectorStore, db_path: Path, text: str
    ) -> None:
        assert store._lexical(text, limit=ALL)
        assert snapshot_ended(store, db_path)

    def test_after_a_page_that_stops_at_the_limit(
        self, store: SqliteVectorStore, db_path: Path, text: str
    ) -> None:
        assert len(store._lexical(text, limit=1)) == 1
        assert snapshot_ended(store, db_path)

    def test_after_a_filter_that_raises(
        self, store: SqliteVectorStore, db_path: Path, text: str
    ) -> None:
        def keep(chunk: Chunk) -> bool:
            raise LookupError(chunk.symbol)

        # The caught error holds the frames of the search while this looks.
        with pytest.raises(LookupError) as raised:
            store._lexical(text, limit=5, keep=keep)
        assert snapshot_ended(store, db_path)
        assert raised.value.args

    def test_after_an_interrupt_at_any_point(
        self, store: SqliteVectorStore, db_path: Path, text: str
    ) -> None:
        """A chat goes on after a ctrl+c, and its next search reads the index."""
        # The shortest long query has the fewest points.
        text = " ".join(text.split()[: JOINED_WORDS + 1])
        before = store._lexical(text, limit=5)
        for point in itertools.count(1):
            # The error holds the frames of the search while this looks, as
            # the last error of a Python shell does.
            error = interrupted(lambda: store._lexical(text, limit=5), point)
            if error is None:
                break
            assert snapshot_ended(store, db_path), f"interrupt at point {point}"
        assert point > 50
        assert store._lexical(text, limit=5) == before

    def test_after_a_damaged_index(
        self, store: SqliteVectorStore, db_path: Path, text: str
    ) -> None:
        store._db.execute("DROP TABLE chunks_fts")
        assert store._lexical(text, limit=5) == []
        assert snapshot_ended(store, db_path)

    def test_a_transaction_that_is_open_stays_open(
        self, store: SqliteVectorStore, text: str
    ) -> None:
        """Its owner ends it, and the search reads what it wrote."""
        before = store._lexical(text, limit=ALL)
        store._db.execute("BEGIN IMMEDIATE")
        store._db.execute("DELETE FROM chunks WHERE path != 'file4.py'")
        inside = store._lexical(text, limit=ALL)
        assert {str(chunk.path) for chunk in inside} == {"file4.py"}
        assert store._db.in_transaction
        store._db.rollback()
        assert store._lexical(text, limit=ALL) == before

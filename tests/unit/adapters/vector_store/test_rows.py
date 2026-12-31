"""Test how a store finds the chunk that holds a row of a name."""

import hashlib
import sqlite3
import time
import weakref
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ish.adapters.vector_store.federated import FederatedReader
from ish.adapters.vector_store.pure_python import PurePythonVectorStore
from ish.adapters.vector_store.sqlite import SqliteReader, SqliteVectorStore, _queries
from ish.adapters.vector_store.sqlite import store as store_module
from ish.application.ports.vector_store import FileFilter, VectorStore
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.rows import row_names
from ish.domain.stamp import FileStamp

STAMP = FileStamp(mtime_ns=1, size=1)
NEAR, HALF, FAR = [1.0, 0.0], [0.6, 0.8], [0.0, 1.0]
QUERY = NEAR


def table(name: str, *rows: str, line: int = 1, kind: str = "table") -> Chunk:
    """Return the chunk of a table with a row for each of *rows*."""
    body = "".join(f"|{row}\n|u8.0\n" for row in rows)
    text = f"[cols=2]\n|===\n{body}|===\n"
    return Chunk(Path(name), text, kind, "asciidoc", name, line, line + 9)


def digest_of(chunk: Chunk) -> str:
    return hashlib.sha256(f"{chunk.path} {chunk.text}".encode()).hexdigest()


def put(store: VectorStore, *held: tuple[Chunk, list[float]]) -> None:
    """Store each chunk in a file of its own, beside its vector."""
    for chunk, vector in held:
        digest = digest_of(chunk)
        store.add_vectors({digest: vector})
        store.set_file(chunk.path, STAMP, [(chunk, digest)])


def rows(store, name: str, vector=QUERY, limit: int = 10, keep=None) -> list[Match]:
    """Return each chunk with a row of *name*, in the order given."""
    (found,) = store.rows_of([name], vector, limit, keep)
    return list(found)


def paths(store, name: str, limit: int = 10, keep=None) -> list[str]:
    """Return the file of each chunk with a row of *name*, in the order given."""
    found = rows(store, name, limit=limit, keep=keep)
    return [str(match.chunk.path) for match in found]


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "index.db"


@pytest.fixture(params=["sqlite", "memory"])
def store(request, db_path: Path) -> Iterator[VectorStore]:
    made = (
        SqliteVectorStore(db_path, model_id="model-a", ranker=rank)
        if request.param == "sqlite"
        else PurePythonVectorStore(ranker=rank)
    )
    yield made
    made.close()


class TestRowsOf:
    def test_the_nearest_chunk_with_the_row_comes_first(self, store) -> None:
        put(
            store,
            (table("far.adoc", "PUMP_MAX", "PUMP_MIN"), FAR),
            (table("other.adoc", "AUX_PUMP_MAX", "PUMP_MAX_STEP"), NEAR),
            (table("near.adoc", "VALVE_MAX", "PUMP_MAX"), HALF),
        )
        assert paths(store, "PUMP_MAX") == ["near.adoc", "far.adoc"]
        assert paths(store, "PUMP_MAX", limit=1) == ["near.adoc"]
        assert paths(store, "PUMP") == []
        (first, second) = rows(store, "PUMP_MAX", [2.0, 0.0])
        assert (round(first.score, 3), round(second.score, 3)) == (0.6, 0.0)
        assert rows(store, "PUMP_MAX", [0.0, 0.0]) == []

    def test_each_name_gets_its_own_chunks(self, store) -> None:
        put(
            store,
            (table("far.adoc", "PUMP_MAX", "FLOW_MAX"), FAR),
            (table("half.adoc", "FLOW_MAX"), HALF),
            (table("near.adoc", "PUMP_MAX", "FLOW_MAX"), NEAR),
        )
        asked = ["FLOW_MAX", "TANK_MAX", "PUMP_MAX", "flow_max"]
        found = store.rows_of(asked, QUERY, 2)
        assert [[str(m.chunk.path) for m in each] for each in found] == [
            ["near.adoc", "half.adoc"],
            [],
            ["near.adoc", "far.adoc"],
            ["near.adoc", "half.adoc"],
        ]
        assert [list(each) for each in store.rows_of([], QUERY, 2)] == []

    def test_a_rare_name_beside_a_name_of_every_chunk(self, store) -> None:
        """The chunks of the one are full before the chunk of the other comes."""
        chunks = [table(f"{at:03}.adoc", "RESERVED_A") for at in range(200)]
        last = table("rare.adoc", "PUMP_MAX", "RESERVED_A")
        held = [(chunk, [1.0, at / 100]) for at, chunk in enumerate(chunks)]
        put(store, *held, (last, [1.0, 9.0]))
        judged: list[str] = []

        def keep(chunk: Chunk) -> bool:
            judged.append(chunk.path.name)
            return chunk.path.name != "000.adoc"

        common, rare = store.rows_of(["RESERVED_A", "PUMP_MAX"], QUERY, 2, keep)
        assert [m.chunk.path.name for m in common] == ["001.adoc", "002.adoc"]
        assert [m.chunk.path.name for m in rare] == ["rare.adoc"]
        assert judged.count("rare.adoc") == 1

    def test_the_rows_follow_each_write_and_each_query(self, store) -> None:
        put(store, (table("a.adoc", "PUMP_MAX"), NEAR), (table("b.adoc", "V_M"), HALF))
        assert [m.score for m in rows(store, "PUMP_MAX", NEAR)] == [1.0]
        assert [m.score for m in rows(store, "PUMP_MAX", FAR)] == [0.0]
        put(store, (table("b.adoc", "PUMP_MAX"), HALF))
        assert [m.score for m in rows(store, "PUMP_MAX", FAR)] == [
            pytest.approx(0.8),
            0.0,
        ]

    @pytest.mark.parametrize("asked", ["pump_max", "Pump_Max", "PUMP_MAX"])
    def test_a_name_has_no_case(self, store, asked: str) -> None:
        put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
        assert paths(store, asked) == ["a.adoc"]

    def test_a_filter_comes_before_the_limit(self, store) -> None:
        put(
            store,
            (table("a.adoc", "PUMP_MAX"), NEAR),
            (table("b.adoc", "PUMP_MAX", kind="section"), HALF),
            (table("c.adoc", "PUMP_MAX"), FAR),
        )
        sections = lambda chunk: chunk.kind == "section"  # noqa: E731
        assert paths(store, "PUMP_MAX", limit=1, keep=sections) == ["b.adoc"]
        asked: list[Path] = []

        def in_view(path: Path) -> bool:
            asked.append(path)
            return path.name == "c.adoc"

        only_c = FileFilter(lambda chunk: in_view(chunk.path), in_view)
        assert paths(store, "PUMP_MAX", limit=1, keep=only_c) == ["c.adoc"]

    def test_many_chunks_with_the_row(self, store) -> None:
        """More than one statement of SQLite reads."""
        chunks = [table(f"{at:04}.adoc", "PUMP_MAX") for at in range(150)]
        put(store, *((chunk, [1.0, at / 100]) for at, chunk in enumerate(chunks)))
        assert paths(store, "PUMP_MAX", 150) == [str(chunk.path) for chunk in chunks]
        last = lambda chunk: chunk.path.name == "0149.adoc"  # noqa: E731
        assert paths(store, "PUMP_MAX", 1, last) == ["0149.adoc"]

    def test_the_rows_go_with_their_file(self, store) -> None:
        put(store, (table("a.adoc", "PUMP_MAX"), NEAR), (table("b.adoc", "V_MAX"), FAR))
        put(store, (table("a.adoc", "PUMP_MIN"), NEAR))
        assert (paths(store, "PUMP_MAX"), paths(store, "PUMP_MIN")) == ([], ["a.adoc"])
        store.remove_files([Path("a.adoc")])
        assert paths(store, "PUMP_MIN") == []
        assert paths(store, "V_MAX") == ["b.adoc"]
        store.clear()
        assert paths(store, "V_MAX") == []

    def test_each_piece_of_a_table_has_its_own_rows(self, store) -> None:
        first = table("a.adoc", "PUMP_MAX")
        second = Chunk(
            first.path,
            table("a.adoc", "V_MAX").text,
            "table",
            "asciidoc",
            first.symbol,
            11,
            20,
        )
        store.add_vectors({"1": FAR, "2": NEAR})
        store.set_file(first.path, STAMP, [(first, "1"), (second, "2")])
        found = store.rows_of(["PUMP_MAX", "V_MAX"], QUERY, 5)
        assert [[m.chunk.start_line for m in each] for each in found] == [[1], [11]]

    def test_a_chunk_with_no_vector_yet_is_left_out(self, store) -> None:
        chunk = table("a.adoc", "PUMP_MAX")
        store.set_file(chunk.path, STAMP, [(chunk, "unknown")])
        assert paths(store, "PUMP_MAX") == []
        put(store, (table("b.adoc", "PUMP_MAX"), NEAR))
        assert paths(store, "PUMP_MAX") == ["b.adoc"]
        last = table("c.adoc", "PUMP_MAX")
        store.set_file(last.path, STAMP, [(last, "unknown")])
        assert paths(store, "PUMP_MAX") == ["b.adoc"]

    def test_a_window_can_be_the_nearest_part(self, store) -> None:
        chunk = table("a.adoc", "PUMP_MAX")
        store.add_vectors({"whole": FAR, "part": NEAR})
        store.set_file(chunk.path, STAMP, [(chunk, "whole")], {"whole": ["part"]})
        assert [round(m.score, 3) for m in rows(store, "PUMP_MAX")] == [1.0]


class TestTheOrderOfOtherQueriesStays:
    """The names of the rows are no words of the lexical half."""

    def test_a_search_of_a_store_does_not_see_them(self, db_path: Path) -> None:
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(
                store,
                (table("a.adoc", "PUMP_MAX"), FAR),
                (table("b.adoc", "X_Y"), NEAR),
            )
            found = store.search(QUERY, "PUMP_MAX", 5)
            assert [str(match.chunk.path) for match in found] == ["b.adoc", "a.adoc"]


class TestTheCostOfALog:
    """A pasted log holds dozens of names, and one can be in every chunk."""

    def test_no_chunk_is_asked_about_each_name(self, db_path: Path) -> None:
        chunks = [
            table("a.adoc", "RESERVED_A", *([f"PUMP_{at}"] if at < 63 else []), line=at)
            for at in range(20_000)
        ]
        log = ["RESERVED_A", *(f"PUMP_{at}" for at in range(63))]
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            store.add_vectors({str(at): [1.0, at / 9] for at in range(9)})
            held = [(chunk, str(at % 9)) for at, chunk in enumerate(chunks)]
            store.set_file(chunks[0].path, STAMP, held)
            began = time.process_time()
            for _ in range(60):
                common, *rare = store.rows_of(log, QUERY, 10)
            assert time.process_time() - began < 1
        assert [m.score for m in common] == [1.0] * 10
        assert [[m.chunk.start_line for m in each] for each in rare] == [
            [at] for at in range(63)
        ]

    def test_a_search_and_its_rows_score_the_chunks_once(
        self, db_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        scored = []
        real = _queries._best_of_each
        monkeypatch.setattr(
            _queries, "_best_of_each", lambda *held: scored.append(held) or real(*held)
        )
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
            store.search(QUERY, "PUMP_MAX", limit=10)
            assert paths(store, "PUMP_MAX") == ["a.adoc"]
        assert len(scored) == 1

    def test_a_closed_store_keeps_no_matrix(self, db_path: Path) -> None:
        """A server closes an index that nobody asks, to give its memory back."""
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
            assert paths(store, "PUMP_MAX") == ["a.adoc"]
            matrix = weakref.ref(store._scored_matrix(2)[1])
            assert matrix() is not None
        assert matrix() is None


class TestTheIndexFile:
    def test_another_program_can_write_while_a_long_table_is_read(
        self, db_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """To read the names of a hostile file takes seconds."""
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
            read: list[int] = []

            def slowly(chunks: Sequence[Chunk]) -> list[list[str]]:
                other = sqlite3.connect(db_path, timeout=0)
                with other:
                    other.execute("INSERT INTO meta VALUES ('other', '1')")
                other.close()
                read.append(len(chunks))
                return row_names(chunks)

            monkeypatch.setattr(store_module, "row_names", slowly)
            put(store, (table("a.adoc", "PUMP_MIN"), NEAR))
            assert read == [1]
            assert paths(store, "PUMP_MIN") == ["a.adoc"]

    def test_it_holds_no_name(self, db_path: Path) -> None:
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
        held = b"".join(p.read_bytes() for p in db_path.parent.iterdir())
        assert b"pump_max" not in held.lower()

    def test_the_lexical_index_stays_whole(self, db_path: Path) -> None:
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
            put(store, (table("a.adoc", "PUMP_MIN"), NEAR))
            store.renew_words()
        db = sqlite3.connect(db_path)
        db.execute(
            "INSERT INTO chunks_fts(chunks_fts, rank) VALUES('integrity-check', 1)"
        )
        assert db.execute("SELECT COUNT(*) FROM row_names").fetchone() == (1,)
        db.close()

    def test_an_index_from_before_the_rows(self, db_path: Path) -> None:
        """It answers as before, and the next writer adds the table."""
        chunk = table("a.adoc", "PUMP_MAX")
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (chunk, NEAR))
        db = sqlite3.connect(db_path)
        db.execute("DROP TABLE row_names")
        db.commit()
        db.close()
        with SqliteReader(db_path, model_id="model-a", ranker=rank) as reader:
            assert paths(reader, "PUMP_MAX") == []
            assert [m.chunk.path for m in reader.search(QUERY)] == [chunk.path]
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            assert paths(store, "PUMP_MAX") == []
            assert store.missing_vectors([digest_of(chunk)]) == set()
            put(store, (chunk, NEAR))
            assert paths(store, "PUMP_MAX") == ["a.adoc"]

    def test_an_index_that_is_built_again_forgets_them(self, db_path: Path) -> None:
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
        db = sqlite3.connect(db_path)
        db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        db.commit()
        db.close()
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("b.adoc", "V_MAX"), NEAR))
            assert (paths(store, "PUMP_MAX"), paths(store, "V_MAX")) == ([], ["b.adoc"])

    def test_another_schema_can_give_the_rows_other_columns(
        self, db_path: Path
    ) -> None:
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
        db = sqlite3.connect(db_path)
        db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        db.execute("DROP TABLE row_names")
        db.execute("CREATE TABLE row_names (word TEXT)")
        db.commit()
        db.close()
        with SqliteVectorStore(db_path, model_id="model-a", ranker=rank) as store:
            put(store, (table("a.adoc", "PUMP_MAX"), NEAR))
            assert paths(store, "PUMP_MAX") == ["a.adoc"]


class TestFederatedReader:
    def test_the_best_of_each_index(self) -> None:
        stores = [PurePythonVectorStore(ranker=rank) for _ in range(2)]
        put(
            stores[0],
            (table("a.adoc", "PUMP_MAX"), FAR),
            (table("b.adoc", "V_M"), NEAR),
        )
        put(stores[1], (table("c.adoc", "PUMP_MAX"), NEAR))
        reader = FederatedReader(stores)
        assert paths(reader, "PUMP_MAX") == ["c.adoc", "a.adoc"]
        assert paths(reader, "PUMP_MAX", limit=1) == ["c.adoc"]

    def test_two_checkouts_show_one_table_once(self) -> None:
        stores = [PurePythonVectorStore(ranker=rank) for _ in range(2)]
        tops = [Path("/one"), Path("/two")]
        for made, top in zip(stores, tops, strict=True):
            chunk = replace(table(f"{top}/a.adoc", "PUMP_MAX"), symbol="Pumps")
            put(made, (chunk, NEAR))
        scopes = [(Path("/git"), top) for top in tops]
        reader = FederatedReader(stores, scopes=scopes)
        assert paths(reader, "PUMP_MAX") == ["/one/a.adoc"]

    def test_an_index_with_two_paths_of_one_table_shows_it_once(self) -> None:
        """An index can hold the files of a checkout inside its own tree too."""
        stores = [PurePythonVectorStore(ranker=rank) for _ in range(2)]
        tops = [Path("/one"), Path("/one/two")]
        outer, inner = (
            replace(table(f"{top}/a.adoc", "PUMP_MAX"), symbol="Pumps") for top in tops
        )
        put(stores[0], (outer, NEAR), (inner, NEAR))
        put(stores[1], (inner, NEAR))
        reader = FederatedReader(stores, scopes=[(Path("/git"), top) for top in tops])
        assert paths(reader, "PUMP_MAX") == ["/one/a.adoc"]
        assert [str(m.chunk.path) for m in reader.search(NEAR)] == ["/one/a.adoc"]

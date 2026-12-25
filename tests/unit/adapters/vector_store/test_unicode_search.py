"""Test a search for names with letters past ASCII, over both stores."""

import sqlite3
import unicodedata
from pathlib import Path

import pytest

from ish.adapters.vector_store._words import split_identifier, terms_of
from ish.adapters.vector_store.pure_python import PurePythonVectorStore
from ish.adapters.vector_store.sqlite.store import SqliteVectorStore
from ish.application.ranking import rank
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp

STAMP = FileStamp(1, 1)


def nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


NAMES = (
    "måleRåde",
    "lag_særlige_tilfeller",
    "GrößeBerechnen",
    "zażółćGęśląJaźń",
    "ΆνοιγμαΑρχείου",
    "ОткрытьФайл",
    nfd("новыйМодуль"),
    "STRASSE_Ende",
    "İstanbulKöprü",
    "ışıkAç",
    "sürüm٣",
    "検索APIの説明",
)


def chunk(symbol: str) -> Chunk:
    return Chunk(
        path=Path("a.py"),
        symbol=symbol,
        kind="function",
        language="python",
        start_line=1,
        end_line=2,
        text="",
    )


@pytest.fixture(params=["sqlite", "memory"])
def store(request: pytest.FixtureRequest, tmp_path: Path):
    if request.param == "sqlite":
        made = SqliteVectorStore(tmp_path / "i.db", model_id="m", ranker=rank)
    else:
        made = PurePythonVectorStore(ranker=rank)
    made.set_file(Path("a.py"), STAMP, [(chunk(n), n) for n in NAMES])
    yield made
    made.close()


def found(store, query: str) -> set[str]:
    return {nfc_name(c.symbol) for c in store._lexical(query, 20)}


def nfc_name(name: str) -> str:
    return unicodedata.normalize("NFC", name)


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("Råde", "måleRåde"),
        (nfd("Råde"), "måleRåde"),
        ("måleRåde", "måleRåde"),
        ("særlige", "lag_særlige_tilfeller"),
        ("Größe", "GrößeBerechnen"),
        ("GRÖẞE", "GrößeBerechnen"),
        ("Gęślą", "zażółćGęśląJaźń"),
        ("ΆνοιγμαΑρχείου", "ΆνοιγμαΑρχείου"),
        ("Αρχείου", "ΆνοιγμαΑρχείου"),
        ("Файл", "ОткрытьФайл"),
        ("ФАЙЛ", "ОткрытьФайл"),
        ("Модуль", "новыйМодуль"),
        ("новыйМодуль", "новыйМодуль"),
        # A capital dotted I is the letter i.
        ("istanbul", "İstanbulKöprü"),
        ("Köprü", "İstanbulKöprü"),
        ("ışık", "ışıkAç"),
        ("sürüm٣", "sürüm٣"),
        ("API", "検索APIの説明"),
        ("検索", "検索APIの説明"),
    ],
)
def test_a_query_finds_the_name(store, query: str, name: str) -> None:
    assert found(store, query) == {name}


@pytest.mark.parametrize(
    "query",
    [
        # ß and SS are not one letter, so the two spellings stay apart.
        "straße",
        # A dotless i and a dotted i stay apart.
        "isik",
        # A run of Chinese is one word.
        "索",
        # A digit of another script is not the ASCII digit.
        "sürüm3",
    ],
)
def test_a_query_that_finds_nothing(store, query: str) -> None:
    assert found(store, query) == set()


def test_terms_add_the_composed_form_of_a_decomposed_name() -> None:
    name = nfd("новыйМодуль")
    assert terms_of(name) == "новый Модуль новыйМодуль"
    assert terms_of("måleRåde") == split_identifier("måleRåde") == "måle Råde"


class TestIndexOfAnOlderRelease:
    """Verify that a refresh renews the words of an index, and embeds nothing."""

    def old_index(self, tmp_path: Path) -> Path:
        """Make an index that holds the words an ASCII split gives."""
        path = tmp_path / "i.db"
        with SqliteVectorStore(path, model_id="m", ranker=rank) as store:
            store.add_vectors({"h1": [1.0, 0.0], "h2": [0.0, 1.0]})
            store.set_file(
                Path("a.py"),
                STAMP,
                [(chunk("måleRåde"), "h1"), (chunk("parse_query"), "h2")],
            )
        db = sqlite3.connect(path)
        with db:
            db.execute(
                "INSERT INTO chunks_fts(chunks_fts, rowid, symbol, terms) "
                "SELECT 'delete', id, symbol, terms FROM chunks "
                "WHERE symbol = 'måleRåde'"
            )
            db.execute("UPDATE chunks SET terms='m le R de' WHERE symbol='måleRåde'")
            db.execute(
                "INSERT INTO chunks_fts(rowid, symbol, terms) "
                "SELECT id, symbol, terms FROM chunks WHERE symbol = 'måleRåde'"
            )
            db.execute("DELETE FROM meta WHERE key='words_version'")
        db.close()
        return path

    def state(self, path: Path) -> tuple:
        db = sqlite3.connect(path)
        try:
            db.execute(
                "INSERT INTO chunks_fts(chunks_fts, rank) VALUES ('integrity-check', 1)"
            )
            return (
                db.execute("SELECT terms FROM chunks ORDER BY id").fetchall(),
                db.execute("SELECT value FROM meta WHERE key='generation'").fetchone(),
                db.execute("SELECT COUNT(*) FROM vectors").fetchone(),
            )
        finally:
            db.rollback()
            db.close()

    def test_opening_and_searching_write_nothing(self, tmp_path: Path) -> None:
        path = self.old_index(tmp_path)
        before = self.state(path)
        with SqliteVectorStore(path, model_id="m", ranker=rank) as store:
            assert store._lexical("Råde", 5) == []
        assert self.state(path) == before

    def test_renews_the_words_once(self, tmp_path: Path) -> None:
        path = self.old_index(tmp_path)
        _terms, generation, vectors = self.state(path)
        with SqliteVectorStore(path, model_id="m", ranker=rank) as store:
            store.renew_words()
            assert [c.symbol for c in store._lexical("Råde", 5)] == ["måleRåde"]
            changes = store._db.total_changes
            store.renew_words()
            assert store._db.total_changes == changes
        assert self.state(path) == (
            [("måle Råde",), ("parse query",)],
            generation,
            vectors,
        )

    def test_leaves_an_index_that_a_writer_holds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("ish.adapters.vector_store.sqlite.store.BUSY_SECONDS", 0.0)
        path = self.old_index(tmp_path)
        writer = sqlite3.connect(path)
        with SqliteVectorStore(path, model_id="m", ranker=rank) as store:
            writer.execute("BEGIN IMMEDIATE")
            store.renew_words()
            writer.rollback()
            store.renew_words()
            assert store._lexical("Råde", 5)
        writer.close()

    def test_searches_an_index_that_it_cannot_write(self, tmp_path: Path) -> None:
        path = self.old_index(tmp_path)
        before = self.state(path)
        with SqliteVectorStore(path, model_id="m", ranker=rank) as store:
            store._db.execute("PRAGMA query_only = ON")
            store.renew_words()
            assert [c.symbol for c in store._lexical("parse", 5)] == ["parse_query"]
        assert self.state(path) == before

    def test_raises_another_error(self, tmp_path: Path) -> None:
        path = self.old_index(tmp_path)
        with SqliteVectorStore(path, model_id="m", ranker=rank) as store:
            store._db.execute("DROP TABLE chunks_fts")
            with pytest.raises(sqlite3.OperationalError, match="chunks_fts"):
                store.renew_words()


def test_the_memory_store_has_no_words_to_renew() -> None:
    store = PurePythonVectorStore(ranker=rank)
    store.renew_words()
    assert store.count() == 0

"""Keep the document docling made of a PDF, read it back, and prune it."""

import gzip
import hashlib
import json
import logging
import os
import sqlite3
import stat
import threading
import time
from pathlib import Path

import pytest

from ish.adapters.parser.pdf import PdfParser, _kept
from ish.adapters.parser.pdf import _convert as convert_module
from ish.adapters.parser.pdf._kept import STALE_SECONDS, KeptDocuments
from ish.application.ports.parser import ParseError
from tests.read_only import contents
from tests.unit.adapters.parser.pdf.docling_files import Document
from tests.unit.adapters.parser.pdf.pdf_files import pdf


def _answer(heading: str = "1 Scope") -> bytes:
    doc = Document()
    doc.heading(heading)
    doc.text("text")
    return json.dumps({"outline": [], "document": doc.data}).encode()


class TestTheStore:
    def test_a_kept_document_reads_back(self, tmp_path: Path) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        kept.keep(tmp_path / "a.pdf", "abc", b'{"a": 1}')
        assert kept.load("abc") == b'{"a": 1}'

    def test_every_file_is_gzip_that_only_the_user_reads(self, tmp_path: Path) -> None:
        folder = tmp_path / "docling"
        KeptDocuments(folder).keep(tmp_path / "a.pdf", "abc", b"{}")
        file = folder / "abc.json.gz"
        assert gzip.decompress(file.read_bytes()) == b"{}"
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        assert stat.S_IMODE((folder / "kept.db").stat().st_mode) == 0o600
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700

    def test_no_document_reads_as_none(self, tmp_path: Path) -> None:
        assert KeptDocuments(tmp_path / "docling").load("abc") is None

    def test_a_damaged_document_reads_as_none_and_says_so(
        self, tmp_path: Path, caplog
    ) -> None:
        kept = KeptDocuments(tmp_path)
        (tmp_path / "abc.json.gz").write_bytes(b"not gzip")
        with caplog.at_level(logging.WARNING):
            assert kept.load("abc") is None
        assert "Cannot read the kept document abc" in caplog.text

    def test_a_keep_that_fails_leaves_no_temporary_file_and_no_row(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        kept = KeptDocuments(tmp_path / "docling")

        def refused(source, target):
            raise OSError("disk full")

        monkeypatch.setattr("os.replace", refused)
        with pytest.raises(OSError, match="disk full"):
            kept.keep(tmp_path / "a.pdf", "abc", b"{}")
        assert sorted(p.name for p in (tmp_path / "docling").iterdir()) == ["kept.db"]
        kept.record(tmp_path / "b.pdf", "b")
        with sqlite3.connect(tmp_path / "docling" / "kept.db") as db:
            rows = db.execute("SELECT path FROM kept").fetchall()
        assert rows == [(str(tmp_path / "b.pdf"),)]


class TestAClaim:
    """A cache hit reads the document and records its path under one lock."""

    def test_a_claim_reads_the_document_and_records_the_path(
        self, tmp_path: Path
    ) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        kept.keep(tmp_path / "a.pdf", "same", b"{}")
        assert kept.claim(tmp_path / "copy.pdf", "same") == b"{}"
        kept.prune(tmp_path, [tmp_path / "copy.pdf"])
        assert kept.load("same") == b"{}"

    def test_a_claim_of_no_document_records_nothing(self, tmp_path: Path) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        assert kept.claim(tmp_path / "a.pdf", "none") is None
        kept.keep(tmp_path / "b.pdf", "b", b"{}")
        assert kept.claim(tmp_path / "a.pdf", "none") is None
        with sqlite3.connect(tmp_path / "docling" / "kept.db") as db:
            rows = db.execute("SELECT path FROM kept").fetchall()
        assert rows == [(str(tmp_path / "b.pdf"),)]

    def test_a_prune_waits_for_a_claim(self, tmp_path: Path, monkeypatch) -> None:
        """A prune between the read and the record deleted the document."""
        folder = tmp_path / "docling"
        kept = KeptDocuments(folder)
        kept.keep(tmp_path / "old.pdf", "doc", b"{}")
        in_claim = threading.Event()
        go_on = threading.Event()
        real_load = KeptDocuments.load

        def slow_load(self, digest):
            found = real_load(self, digest)
            in_claim.set()
            go_on.wait(10)
            return found

        monkeypatch.setattr(KeptDocuments, "load", slow_load)
        claimed: list[bytes | None] = []
        claim = threading.Thread(
            target=lambda: claimed.append(kept.claim(tmp_path / "new.pdf", "doc"))
        )
        claim.start()
        assert in_claim.wait(10)
        prune = threading.Thread(
            target=KeptDocuments(folder).prune, args=(tmp_path, [tmp_path / "new.pdf"])
        )
        prune.start()
        prune.join(0.2)
        assert prune.is_alive()
        go_on.set()
        claim.join(10)
        prune.join(10)
        assert claimed == [b"{}"]
        assert real_load(kept, "doc") == b"{}"


class TestPrune:
    """A document stays while an indexed path names it."""

    def test_a_path_the_index_let_go_drops_its_document(self, tmp_path: Path) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        tree = tmp_path / "tree"
        for name in ("a", "b"):
            kept.keep(tree / f"{name}.pdf", name, b"{}")
        assert kept.prune(tree, [tree / "a.pdf"]) == 1
        assert kept.load("a") == b"{}"
        assert kept.load("b") is None

    def test_a_document_another_path_names_stays(self, tmp_path: Path) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        tree = tmp_path / "tree"
        kept.keep(tree / "a.pdf", "same", b"{}")
        kept.record(tree / "copy.pdf", "same")
        assert kept.prune(tree, [tree / "copy.pdf"]) == 0
        assert kept.load("same") == b"{}"

    def test_a_path_of_another_tree_stays(self, tmp_path: Path) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        kept.keep(tmp_path / "other" / "a.pdf", "a", b"{}")
        assert kept.prune(tmp_path / "tree", []) == 0
        assert kept.load("a") == b"{}"

    def test_a_new_document_replaces_what_a_path_named(self, tmp_path: Path) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        path = tmp_path / "tree" / "a.pdf"
        kept.keep(path, "old", b"{}")
        kept.keep(path, "new", b"{}")
        assert kept.prune(tmp_path / "tree", [path]) == 1
        assert kept.load("old") is None

    def test_a_store_never_written_prunes_nothing(self, tmp_path: Path) -> None:
        assert KeptDocuments(tmp_path / "docling").prune(tmp_path, []) == 0
        assert not (tmp_path / "docling").exists()

    def test_a_document_gone_before_the_prune_is_not_counted(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        kept.keep(tmp_path / "gone.pdf", "gone", b"{}")

        def raced(self, missing_ok=False):
            raise FileNotFoundError(self)

        monkeypatch.setattr(Path, "unlink", raced)
        assert kept.prune(tmp_path, []) == 0

    def test_a_document_that_an_answer_reads_stays_until_the_next_prune(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Windows deletes no file that another process reads."""
        kept, tree = KeptDocuments(tmp_path), tmp_path / "tree"
        kept.keep(tree / "a.pdf", "one", b"x")

        def refuse(self: Path) -> None:
            raise PermissionError("in use")

        with monkeypatch.context() as reading:
            reading.setattr(Path, "unlink", refuse)
            assert kept.prune(tree, []) == 0
        assert kept.load("one") == b"x"
        assert kept.prune(tree, []) == 1

    def test_a_temporary_file_a_stopped_keep_left_is_deleted(
        self, tmp_path: Path
    ) -> None:
        kept = KeptDocuments(tmp_path / "docling")
        kept.record(tmp_path / "x.pdf", "x")
        old = tmp_path / "docling" / "old.tmp"
        new = tmp_path / "docling" / "new.tmp"
        old.write_bytes(b"half")
        new.write_bytes(b"half")
        past = time.time() - STALE_SECONDS - 60
        os.utime(old, (past, past))
        kept.prune(tmp_path / "tree", [])
        assert (old.exists(), new.exists()) == (False, True)

    def test_the_age_of_a_file_that_is_gone_is_now(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        file = tmp_path / "gone.tmp"
        assert _kept._modified(file) >= time.time() - 1


class TestAPruneAndAKeepTakeTurns:
    """Two processes: one prunes while the other keeps a new document.

    The prune read the names, then deleted the files. A document that
    another process kept between the two was deleted with its row in
    place. The lock makes the two take turns.
    """

    def test_a_document_kept_during_a_prune_stays(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        folder = tmp_path / "docling"
        pruning = KeptDocuments(folder)
        keeping = KeptDocuments(folder)
        pruning.record(tmp_path / "old.pdf", "old")
        in_prune = threading.Event()
        go_on = threading.Event()
        real_glob = Path.glob

        def slow_glob(self, pattern):
            if (
                pattern == f"*{_kept.SUFFIX}"
                and threading.current_thread().name == "prune"
            ):
                in_prune.set()
                go_on.wait(10)
            return real_glob(self, pattern)

        monkeypatch.setattr(Path, "glob", slow_glob)
        prune = threading.Thread(
            target=pruning.prune, args=(tmp_path, []), name="prune"
        )
        prune.start()
        assert in_prune.wait(10)
        keep = threading.Thread(
            target=keeping.keep, args=(tmp_path / "new.pdf", "new", b"{}")
        )
        keep.start()
        # The keep waits for the lock the prune holds. Its rename has not
        # happened, so the prune cannot delete the new document.
        keep.join(0.2)
        assert keep.is_alive()
        assert not (folder / "new.json.gz").exists()
        go_on.set()
        prune.join(10)
        keep.join(10)
        assert keeping.load("new") == b"{}"
        with sqlite3.connect(folder / "kept.db") as db:
            rows = db.execute("SELECT path, digest FROM kept").fetchall()
        assert rows == [(str(tmp_path / "new.pdf"), "new")]

    def test_a_second_connection_waits_for_the_lock(self, tmp_path: Path) -> None:
        folder = tmp_path / "docling"
        kept = KeptDocuments(folder)
        kept.record(tmp_path / "a.pdf", "a")
        holder = sqlite3.connect(folder / "kept.db", isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        done = threading.Event()
        worker = threading.Thread(
            target=lambda: (kept.record(tmp_path / "b.pdf", "b"), done.set())
        )
        worker.start()
        assert not done.wait(0.2)
        holder.execute("COMMIT")
        holder.close()
        worker.join(10)
        assert done.is_set()


class TestTheParserKeepsWhatDoclingMade:
    """A second read of the same bytes converts nothing."""

    @pytest.fixture
    def conversions(self, monkeypatch) -> list[bytes]:
        made: list[bytes] = []

        def read(mode: str, data: bytes, limits) -> bytes:
            assert mode == "docling"
            made.append(data)
            return _answer()

        monkeypatch.setattr(convert_module, "read", read)
        return made

    def _parser(self, folder: Path) -> PdfParser:
        parser = PdfParser()
        parser.pdf_parser = "docling"
        parser.kept = KeptDocuments(folder)
        return parser

    def test_the_second_read_comes_from_the_kept_document(
        self, tmp_path: Path, conversions: list[bytes]
    ) -> None:
        data = pdf([["1 Scope", "text"]])
        path = tmp_path / "tree" / "a.pdf"
        first = self._parser(tmp_path / "docling").parse_bytes(path, data)
        again = self._parser(tmp_path / "docling").parse_bytes(path, data)
        assert conversions == [data]
        assert [c.text for c in again] == [c.text for c in first]
        assert [c.symbol for c in again] == ["1 Scope"]
        digest = hashlib.sha256(data).hexdigest()
        assert (tmp_path / "docling" / f"{digest}.json.gz").is_file()

    def test_a_read_records_the_path_so_a_prune_keeps_the_document(
        self, tmp_path: Path, conversions: list[bytes]
    ) -> None:
        data = pdf([["x"]])
        path = tmp_path / "tree" / "a.pdf"
        parser = self._parser(tmp_path / "docling")
        parser.parse_bytes(path, data)
        parser.kept.prune(tmp_path / "tree", [path])
        parser.parse_bytes(path, data)
        assert len(conversions) == 1
        parser.kept.prune(tmp_path / "tree", [])
        parser.parse_bytes(path, data)
        assert len(conversions) == 2

    def test_an_answer_reads_the_document_and_records_nothing(
        self, tmp_path: Path, conversions: list[bytes]
    ) -> None:
        """An answer over a disk that takes no write failed, or read it as text."""
        folder = tmp_path / "docling"
        data = pdf([["1 Scope", "text"]])
        path = tmp_path / "tree" / "a.pdf"
        first = self._parser(folder).parse_bytes(path, data)
        before = contents(folder)
        parser = self._parser(folder)
        parser.converts = False
        # A path that no index run recorded, which a claim would add.
        again = parser.parse_bytes(tmp_path / "tree" / "b.pdf", data)
        assert [c.text for c in again] == [c.text for c in first]
        assert contents(folder) == before
        assert not list(folder.glob("*-wal"))
        with pytest.raises(ParseError):
            parser.parse_bytes(path, pdf([["another document"]]))
        assert contents(folder) == before
        assert conversions == [data]

    def test_a_parser_with_no_store_converts_each_time(
        self, conversions: list[bytes]
    ) -> None:
        parser = PdfParser()
        parser.pdf_parser = "docling"
        data = pdf([["x"]])
        parser.parse_bytes(Path("/a.pdf"), data)
        parser.parse_bytes(Path("/a.pdf"), data)
        assert len(conversions) == 2

"""Test reading the source a chunk points at."""

import threading
import time
import tracemalloc
from dataclasses import replace
from pathlib import Path

import pytest

from ish.application import preview
from ish.application.files import Files, Within
from ish.application.preview import (
    Reader,
    Whole,
    is_source,
    load_around,
    load_text,
    read_heads,
    read_lines,
    read_whole,
    shown_around,
    texts_for_ranking,
)
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange
from ish.domain.stamp import FileStamp
from tests.unit.application.fake_source import FakeSource


def chunk(path: Path, start: int, end: int, text: str = "") -> Chunk:
    return Chunk(
        path=path,
        text=text,
        kind="function",
        language="python",
        symbol="f",
        start_line=start,
        end_line=end,
    )


class TestReadingFromTheFile:
    """Verify the lines a chunk covers are read back."""

    def test_reads_the_covered_lines(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_text("one\ntwo\nthree\nfour\n")
        assert load_text(chunk(target, 2, 3)) == "two\nthree\n"

    def test_reads_a_single_line(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_text("only\n")
        assert load_text(chunk(target, 1, 1)) == "only\n"

    def test_shows_the_file_as_it_is_now(self, tmp_path: Path) -> None:
        """A preview must not show what was indexed hours ago."""
        target = tmp_path / "a.py"
        target.write_text("old\n")
        held = chunk(target, 1, 1)
        target.write_text("new\n")
        assert load_text(held) == "new\n"


class TestTheLinesAroundAChunk:
    """Verify a preview shows the chunk in its file, with its lines marked."""

    def test_the_file_shows_on_each_side(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_text("".join(f"{n}\n" for n in range(1, 11)))
        around = load_around(chunk(target, 5, 6), context=2)
        assert around.text == "3\n4\n5\n6\n7\n8\n"
        assert around.first == 3
        assert list(around.marked) == [5, 6]

    def test_the_context_stops_at_the_ends_of_the_file(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_text("one\ntwo\nthree\n")
        around = load_around(chunk(target, 1, 3), context=3)
        assert around.text == "one\ntwo\nthree\n"
        assert around.first == 1

    def test_a_chunk_with_its_own_text_marks_all_of_it(self, tmp_path: Path) -> None:
        around = load_around(chunk(tmp_path / "gone.py", 4, 5, text="a\nb\n"))
        assert (around.text, around.first, list(around.marked)) == ("a\nb\n", 4, [4, 5])

    def test_a_message_marks_nothing(self, tmp_path: Path) -> None:
        around = load_around(chunk(tmp_path / "gone.py", 1, 2))
        assert "no longer exists" in around.text
        assert list(around.marked) == []


class TestAFileOfManyLines:
    """99 MB of short lines took 3.7 GB for the preview of one chunk."""

    @pytest.mark.parametrize("read", [read_lines, load_text])
    def test_a_read_holds_no_list_of_the_lines(self, tmp_path: Path, read) -> None:
        target = tmp_path / "a.py"
        target.write_text("ab\n" * 200_000)
        tracemalloc.start()
        try:
            assert read(chunk(target, 150_000, 150_001)) == "ab\nab\n"
            _, most = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert most < 5 * target.stat().st_size


class TestChunkThatCarriesItsText:
    """Verify a freshly parsed chunk needs no read."""

    def test_its_own_text_is_used(self, tmp_path: Path) -> None:
        absent = tmp_path / "gone.py"
        assert load_text(chunk(absent, 1, 1, text="held\n")) == "held\n"


class TestFailures:
    """Verify a preview explains itself rather than showing nothing."""

    def test_deleted_file(self, tmp_path: Path) -> None:
        message = load_text(chunk(tmp_path / "gone.py", 1, 2))
        assert "no longer exists" in message
        assert "Re-index" in message

    def test_unreadable_file(self, tmp_path: Path) -> None:
        import os

        target = tmp_path / "secret.py"
        target.write_text("x\n")
        os.chmod(target, 0o000)
        try:
            message = load_text(chunk(target, 1, 1))
        finally:
            os.chmod(target, 0o644)
        assert "Cannot read" in message

    def test_file_shorter_than_the_recorded_range(self, tmp_path: Path) -> None:
        """The file shrank since it was indexed."""
        target = tmp_path / "a.py"
        target.write_text("one\n")
        message = load_text(chunk(target, 40, 50))
        assert "has changed" in message

    def test_non_utf8_file(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_bytes(b"# caf\xe9\n")
        assert "Cannot read" in load_text(chunk(target, 1, 1))


class TestEncodings:
    """Verify that a preview reads a file in the configured encodings."""

    def test_load_text_reads_the_configured_encoding(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_bytes("one\r\nblåbær\r\n".encode("cp1252"))
        assert load_text(chunk(target, 2, 2), ("cp1252",)) == "blåbær\n"

    def test_load_text_explains_a_file_no_encoding_reads(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_bytes("blåbær\n".encode("cp1252"))
        assert load_text(chunk(target, 1, 1)).startswith(f"Cannot read {target}")

    def test_read_lines_reads_the_configured_encoding(self, tmp_path: Path) -> None:
        from ish.application.preview import read_lines

        target = tmp_path / "a.py"
        target.write_bytes("# ウォッチドッグ\n".encode("shift_jis"))
        assert read_lines(chunk(target, 1, 1), ("shift_jis",)) == "# ウォッチドッグ\n"
        assert read_lines(chunk(target, 1, 1)) is None


class TestReadHeads:
    """read_heads reads the first lines of each chunk of a file, in one pass."""

    def test_each_head_gives_its_lines(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_text("".join(f"line {n}\n" for n in range(1, 101)))
        heads = read_heads(target, [(90, 2), (3, 2), (4, 1)])
        assert heads == ["line 90\nline 91\n", "line 3\nline 4\n", "line 4\n"]

    def test_a_head_past_the_end_gives_what_is_there(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_text("one\ntwo\n")
        assert read_heads(target, [(2, 5), (9, 2)]) == ["two\n", None]
        # A head that starts where an earlier head found the end.
        assert read_heads(target, [(2, 5), (3, 1)]) == ["two\n", None]

    def test_a_lone_cr_ends_a_line_as_the_parser_reads_it(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_bytes(b"def a():\r    '''A.'''\r\rdef b():\r    '''B.'''\r")
        assert read_heads(target, [(4, 2), (1, 1)]) == [
            "def b():\n    '''B.'''\n",
            "def a():\n",
        ]

    def test_a_file_too_large_to_decode_whole_gives_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "a.py"
        target.write_bytes(b"def a():\r    pass\r")
        monkeypatch.setattr("ish.application.files.MAX_FILE_BYTES", 10)
        assert read_heads(target, [(1, 1)]) == [None]

    def test_a_long_line_ends_its_head(self, tmp_path: Path) -> None:
        from ish.application.preview import HEAD_LINE_BYTES

        target = tmp_path / "min.json"
        long = b"[" + b"1," * HEAD_LINE_BYTES + b"1]\n"
        target.write_bytes(b"head\n" + long + b"third\nfourth\n")
        first, again, later = read_heads(target, [(1, 3), (1, 2), (3, 2)])
        assert first == again
        assert first is not None
        assert first.startswith("head\n[1,1,")
        assert len(first) == len("head\n") + HEAD_LINE_BYTES
        # The lines after the long one keep their numbers.
        assert later == "third\nfourth\n"

    def test_a_head_that_starts_in_a_long_line_gives_nothing(
        self, tmp_path: Path
    ) -> None:
        """Every chunk of a minified file starts in its one long line."""
        from ish.application.preview import HEAD_LINE_BYTES

        target = tmp_path / "min.json"
        target.write_bytes(b"[" + b"1," * HEAD_LINE_BYTES + b"1]\nsecond\n")
        assert read_heads(target, [(1, 3), (1, 1), (2, 1)]) == [
            None,
            None,
            "second\n",
        ]

    def test_a_cut_drops_a_character_that_it_split(self, tmp_path: Path) -> None:
        from ish.application.preview import HEAD_LINE_BYTES

        target = tmp_path / "a.md"
        target.write_bytes(b"# T\n" + b"a" * (HEAD_LINE_BYTES - 1) + "é more".encode())
        (head,) = read_heads(target, [(1, 2)])
        assert head == "# T\n" + "a" * (HEAD_LINE_BYTES - 1)
        # A cut that splits a lead byte from the next byte drops it too.
        target.write_bytes(b"# T\n" + b"a" * (HEAD_LINE_BYTES - 2) + "€ more".encode())
        (head,) = read_heads(target, [(1, 2)])
        assert head == "# T\n" + "a" * (HEAD_LINE_BYTES - 2)

    def test_a_wide_file_longer_than_the_probe_reads_whole(
        self, tmp_path: Path
    ) -> None:
        from ish.application.preview import LINE_END_PROBE_BYTES

        target = tmp_path / "a.md"
        lines = [f"line {n}\n" for n in range(1, LINE_END_PROBE_BYTES)]
        target.write_bytes("".join(lines).encode("utf-16"))
        assert read_heads(target, [(len(lines), 1)]) == [lines[-1]]

    @pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
    def test_a_head_comes_from_the_file_that_the_files_open(
        self, tmp_path: Path, encoding: str
    ) -> None:
        """A summary read each file by its path, and followed a link out."""
        tree = tmp_path.resolve() / "tree"
        tree.mkdir()
        outside = tmp_path / "outside.md"
        for target in (outside, tree / "a.md"):
            target.write_bytes("one\ntwo\n".encode(encoding))
        (tree / "link.md").symlink_to(outside)
        files = Files().guarded(Within([tree], Files()))
        assert read_heads(tree / "a.md", [(2, 1)], files=files) == ["two\n"]
        assert read_heads(tree / "link.md", [(2, 1)]) == ["two\n"]
        assert read_heads(tree / "link.md", [(2, 1)], files=files) == [None]

    def test_line_endings_read_as_one_newline(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_bytes(b"one\r\ntwo\r\n")
        assert read_heads(target, [(2, 1)]) == ["two\n"]

    def test_the_configured_encoding_reads_a_head(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_bytes("one\nblåbær\n".encode("cp1252"))
        assert read_heads(target, [(2, 1)], ("cp1252",)) == ["blåbær\n"]
        assert read_heads(target, [(1, 1), (2, 1)]) == ["one\n", None]

    def test_a_wide_encoding_is_decoded_whole(self, tmp_path: Path) -> None:
        target = tmp_path / "a.py"
        target.write_bytes("one\ntwo\nthree\n".encode("utf-16"))
        assert read_heads(target, [(2, 2), (7, 1)]) == ["two\nthree\n", None]

    def test_a_wide_file_ends_its_last_line_as_a_narrow_one(
        self, tmp_path: Path
    ) -> None:
        narrow = tmp_path / "a.py"
        narrow.write_bytes(b"one\ntwo")
        wide = tmp_path / "b.py"
        wide.write_bytes("one\ntwo".encode("utf-16"))
        assert read_heads(narrow, [(1, 2)]) == ["one\ntwo"]
        assert read_heads(wide, [(1, 2)]) == read_heads(narrow, [(1, 2)])

    def test_a_last_line_with_no_newline_is_a_head(self, tmp_path: Path) -> None:
        """A line that ends at the end of the file is not a line the cut ended."""
        narrow = tmp_path / "a.md"
        narrow.write_bytes(b"# Only heading")
        wide = tmp_path / "b.md"
        wide.write_bytes("# Only heading".encode("utf-16"))
        assert read_heads(narrow, [(1, 1)]) == ["# Only heading"]
        assert read_heads(wide, [(1, 1)]) == read_heads(narrow, [(1, 1)])
        short = tmp_path / "c.md"
        short.write_bytes(b"ab")
        assert read_heads(short, [(1, 2)]) == ["ab"]

    def test_a_last_line_after_other_lines_is_a_head(self, tmp_path: Path) -> None:
        target = tmp_path / "a.md"
        target.write_bytes(b"one\ntwo\n# Last")
        assert read_heads(target, [(3, 1), (2, 2)]) == ["# Last", "two\n# Last"]

    def test_a_last_line_as_long_as_the_cut_is_a_head(self, tmp_path: Path) -> None:
        from ish.application.preview import HEAD_LINE_BYTES

        target = tmp_path / "a.md"
        target.write_bytes(b"a" * HEAD_LINE_BYTES)
        assert read_heads(target, [(1, 1)]) == ["a" * HEAD_LINE_BYTES]
        # One more byte makes a line that the cut ends.
        target.write_bytes(b"a" * (HEAD_LINE_BYTES + 1))
        assert read_heads(target, [(1, 1)]) == [None]

    def test_a_line_as_long_as_the_cut_that_ends_in_lf_is_whole(
        self, tmp_path: Path
    ) -> None:
        from ish.application.preview import HEAD_LINE_BYTES

        full = "a" * HEAD_LINE_BYTES
        target = tmp_path / "a.md"
        target.write_bytes(full.encode() + b"\nnext\n")
        assert read_heads(target, [(1, 1), (1, 2), (2, 1)]) == [
            full + "\n",
            full + "\nnext\n",
            "next\n",
        ]

    def test_a_line_as_long_as_the_cut_that_ends_in_crlf_is_whole(
        self, tmp_path: Path
    ) -> None:
        from ish.application.preview import HEAD_LINE_BYTES

        full = "a" * (HEAD_LINE_BYTES - 1)
        target = tmp_path / "a.md"
        # The CR is the last byte that the cut reads, and the LF follows it.
        target.write_bytes(full.encode() + b"\r\nnext\r\n")
        assert read_heads(target, [(1, 1), (2, 1)]) == [full + "\n", "next\n"]

    def test_a_utf8_byte_order_mark_is_no_part_of_a_head(self, tmp_path: Path) -> None:
        import codecs

        marked = tmp_path / "a.md"
        marked.write_bytes(codecs.BOM_UTF8 + b"# Title\ntext\n")
        wide = tmp_path / "b.md"
        wide.write_bytes("# Title\ntext\n".encode("utf-16"))
        assert read_heads(marked, [(1, 1), (2, 1)]) == ["# Title\n", "text\n"]
        assert read_heads(marked, [(1, 2)]) == read_heads(wide, [(1, 2)])

    def test_a_file_that_is_gone_gives_nothing(self, tmp_path: Path) -> None:
        assert read_heads(tmp_path / "gone.py", [(1, 2)]) == [None]
        assert read_heads(tmp_path / "gone.py", []) == []


class TestReadLines:
    """read_lines gives the real text or nothing, never an explanation."""

    def _chunk(self, path: Path, start: int, end: int, text: str = "") -> Chunk:
        return Chunk(path, text, "section", "asciidoc", "s", start, end)

    def test_the_lines_from_the_file(self, tmp_path: Path) -> None:
        from ish.application.preview import read_lines

        f = tmp_path / "a.adoc"
        f.write_text("one\ntwo\nthree\n")
        assert read_lines(self._chunk(f, 2, 3)) == "two\nthree\n"

    def test_the_text_a_chunk_carries(self, tmp_path: Path) -> None:
        from ish.application.preview import read_lines

        assert read_lines(self._chunk(tmp_path / "x", 1, 1, "kept")) == "kept"

    def test_none_when_it_cannot_be_read(self, tmp_path: Path) -> None:
        from ish.application.preview import read_lines

        f = tmp_path / "a.adoc"
        f.write_text("one\n")
        binary = tmp_path / "b.adoc"
        binary.write_bytes(b"\xff\xfe\xfa")
        assert read_lines(self._chunk(tmp_path / "gone", 1, 1)) is None
        assert read_lines(self._chunk(f, 5, 9)) is None
        assert read_lines(self._chunk(binary, 1, 1)) is None


class TestLinesThatTheParsersCount:
    """A preview and an answer number lines as the parsers do: by LF alone."""

    SOURCE = 'def a():\n    "A."\n\x0c\nx = \'  \x85\'\ndef b():\n    "B."\n'
    CHUNK_B = 'def b():\n    "B."\n'

    def _target(self, tmp_path: Path) -> tuple[Path, Chunk]:
        from ish.adapters.parser import PARSERS

        target = tmp_path / "a.py"
        target.write_bytes(self.SOURCE.encode())
        found = PARSERS["python"].build().parse(target, self.SOURCE)
        return target, next(c for c in found if c.symbol == "b")

    def test_the_parser_counts_after_the_special_characters(
        self, tmp_path: Path
    ) -> None:
        _, parsed = self._target(tmp_path)
        assert parsed.start_line == 5
        assert parsed.text == self.CHUNK_B

    def test_read_lines_agrees_with_the_parser(self, tmp_path: Path) -> None:
        from ish.application.preview import read_lines

        target, parsed = self._target(tmp_path)
        held = chunk(target, parsed.start_line, parsed.end_line)
        assert read_lines(held) == self.CHUNK_B

    def test_a_preview_agrees_with_the_parser(self, tmp_path: Path) -> None:
        target, parsed = self._target(tmp_path)
        held = chunk(target, parsed.start_line, parsed.end_line)
        assert load_text(held) == self.CHUNK_B
        around = load_around(held, context=1)
        assert around.first == 4
        assert around.text.split("\n")[1] == "def b():"

    def test_read_heads_agrees_with_read_lines(self, tmp_path: Path) -> None:
        from ish.application.preview import read_lines

        target, parsed = self._target(tmp_path)
        held = chunk(target, parsed.start_line, parsed.end_line)
        assert read_heads(target, [(parsed.start_line, 2)]) == [read_lines(held)]

    @pytest.mark.parametrize("ending", ["\r\n", "\r"])
    def test_crlf_and_lone_cr_count_as_one_line_end(
        self, tmp_path: Path, ending: str
    ) -> None:
        from ish.application.preview import read_lines

        target = tmp_path / "e.py"
        target.write_bytes(f"one{ending}two{ending}\x0c{ending}three{ending}".encode())
        assert read_lines(chunk(target, 4, 4)) == "three\n"
        assert read_lines(chunk(target, 2, 2)) == "two\n"


class TestAFileThatIsNotText:
    """Verify a slide is never read as lines of the file that holds it."""

    def _slide(self, tmp_path: Path) -> Chunk:
        from dataclasses import replace

        from ish.domain.location import SlideRange

        deck = tmp_path / "deck.pptx"
        deck.write_bytes(b"PK\x03\x04 binary\n")
        return replace(chunk(deck, 1, 1), place=SlideRange(2, 2))

    def test_read_lines_gives_nothing(self, tmp_path: Path) -> None:
        from ish.application.preview import read_lines

        assert read_lines(self._slide(tmp_path)) is None

    def test_load_text_names_the_place(self, tmp_path: Path) -> None:
        slide = self._slide(tmp_path)
        assert load_text(slide) == (
            f"{slide.path}#slide=2 is in a file that is not text, "
            "and its text could not be read again."
        )


class TestATreeFromASource:
    """Verify a preview reads a file of a source from the source."""

    def test_both_readers_read_through_the_files_given(self) -> None:
        from ish.application.files import Files
        from ish.application.preview import load_text, read_lines
        from tests.unit.application.fake_source import FakeSource

        root = Path("/data/ish/sources/specs")
        files = Files({root: FakeSource({"a.md": b"one\ntwo\nthree\n"})})
        chunk = Chunk(root / "a.md", "", "section", "markdown", "A", 2, 3)
        assert read_lines(chunk, files=files) == "two\nthree\n"
        assert load_text(chunk, files=files) == "two\nthree\n"


def _until(ready, seconds: float = 5.0) -> bool:
    """Wait for *ready* to hold, and say whether it did in time."""
    deadline = time.monotonic() + seconds
    while not ready() and time.monotonic() < deadline:
        time.sleep(0.001)
    return ready()


class TestAQuestionGoesBeforeTheWarmUp:
    """A question waits for one read of the warm-up at most.

    A warm-up read chunk after chunk and took the lock again at once, so
    a question seldom got it. On a tree from a git server, one read holds
    a fetch of 6 to 7 s, and questions failed at 60 s for minutes.

    The clock of each reader stands still until a test moves it, so the
    quiet time after a question ends only when the test says so. The
    tests read the count of questions to know that one waits.
    """

    def _chunk(self, name: str) -> Chunk:
        return Chunk(Path(name), "", "section", "markdown", name, 1, 1)

    def test_the_reads_of_a_question_go_before_the_next_warm_up_read(
        self,
    ) -> None:
        now = [0.0]
        order: list[str] = []
        started, release = threading.Event(), threading.Event()

        def read(chunk: Chunk) -> str:
            order.append(chunk.symbol)
            if chunk.symbol == "w1":
                started.set()
                release.wait(5)
            return chunk.symbol

        reader = Reader(read, quiet=0.01, clock=lambda: now[0])
        plan = [self._chunk(name) for name in ("w1", "w2", "w3")]
        warm = threading.Thread(
            target=lambda: [reader.idle(c) for c in plan], daemon=True
        )
        warm.start()
        # Free the warm-up when an assertion fails, so the test fails and
        # does not hang.
        try:
            assert started.wait(5)

            texts: list[str | None] = []
            asked = [self._chunk("q1"), self._chunk("q2")]
            question = threading.Thread(target=lambda: texts.extend(map(reader, asked)))
            question.start()
            assert _until(lambda: reader._questions == 1)
            release.set()
            question.join(5)
            assert texts == ["q1", "q2"]
            assert order == ["w1", "q1", "q2"]
        finally:
            release.set()
            now[0] = 1.0

        warm.join(5)
        assert order == ["w1", "q1", "q2", "w2", "w3"]

    def test_a_warm_up_alone_reads_at_once(self) -> None:
        reader = Reader(lambda chunk: chunk.symbol)
        assert reader.idle(self._chunk("w1")) == "w1"
        assert reader(self._chunk("q1")) == "q1"

    def test_one_read_runs_at_a_time(self) -> None:
        """The reads share one cache, so two questions never read at once."""
        order: list[str] = []
        started, release = threading.Event(), threading.Event()

        def read(chunk: Chunk) -> str:
            order.append(chunk.symbol)
            if chunk.symbol == "q1":
                started.set()
                release.wait(5)
            return chunk.symbol

        reader = Reader(read)
        first = threading.Thread(target=reader, args=(self._chunk("q1"),))
        second = threading.Thread(target=reader, args=(self._chunk("q2"),))
        first.start()
        assert started.wait(5)
        second.start()
        assert _until(lambda: reader._questions == 2)
        assert order == ["q1"]
        release.set()
        first.join(5)
        second.join(5)
        assert order == ["q1", "q2"]

    def test_a_read_that_fails_gives_the_turn_back(self) -> None:
        def read(chunk: Chunk) -> str:
            if chunk.symbol == "q1":
                raise OSError("gone")
            return chunk.symbol

        reader = Reader(read, quiet=0.0)
        with pytest.raises(OSError, match="gone"):
            reader(self._chunk("q1"))
        assert reader.idle(self._chunk("w1")) == "w1"


class TestAQuestionThatStopsWaiting:
    """A question that stops waiting for the turn leaves no count behind.

    A wait for the turn can raise, for example on an interrupt. The
    question then takes back its count, so the warm-up does not wait for
    it.
    """

    def test_the_warm_up_reads_after_a_wait_that_raises(self) -> None:
        class Interrupted(threading.Condition):
            def wait(self, timeout: float | None = None) -> bool:
                raise KeyboardInterrupt

        reader = Reader(lambda chunk: chunk.symbol, quiet=0.0)
        reader._turn = Interrupted()
        reader._reading = True
        with pytest.raises(KeyboardInterrupt):
            reader(Chunk(Path("q"), "", "section", "markdown", "q", 1, 1))
        assert reader._questions == 0
        reader._turn = threading.Condition()
        reader._reading = False

        texts: list[str | None] = []
        warm = threading.Thread(
            target=lambda: texts.append(
                reader.idle(Chunk(Path("w"), "", "section", "markdown", "w", 1, 1))
            ),
            daemon=True,
        )
        warm.start()
        warm.join(5)
        assert texts == ["w"]


class TestAQuestionNamesItsChunksFirst:
    """A question names the chunks it reads, in the turn of a question.

    A tree from a git server answered each read of a question with one
    fetch. Named together, the files come in a few requests.
    """

    def _chunk(self, name: str) -> Chunk:
        return Chunk(Path(name), "", "section", "markdown", name, 1, 1)

    def test_the_chunks_reach_the_prefetch(self) -> None:
        asked: list[list[str]] = []
        reader = Reader(
            lambda chunk: chunk.symbol,
            prefetch=lambda chunks: asked.append([c.symbol for c in chunks]),
        )
        reader.prefetch([self._chunk("q1"), self._chunk("q2")])
        reader.prefetch([])
        assert asked == [["q1", "q2"]]

    def test_a_reader_with_no_prefetch_does_nothing(self) -> None:
        reader = Reader(lambda chunk: chunk.symbol)
        reader.prefetch([self._chunk("q1")])
        assert reader(self._chunk("q1")) == "q1"

    def test_the_warm_up_waits_for_the_prefetch(self) -> None:
        order: list[str] = []
        started, release = threading.Event(), threading.Event()

        def prefetch(chunks) -> None:
            order.append("prefetch")
            started.set()
            release.wait(5)

        reader = Reader(
            lambda chunk: order.append(chunk.symbol), 0.0, prefetch=prefetch
        )
        asking = threading.Thread(
            target=reader.prefetch, args=([self._chunk("q1")],), daemon=True
        )
        asking.start()
        try:
            assert started.wait(5)
            # The prefetch holds the turn and counts as a question, which
            # is what keeps a warm-up read waiting.
            assert reader._reading
            assert reader._questions == 1
            warm = threading.Thread(
                target=reader.idle, args=(self._chunk("w1"),), daemon=True
            )
            warm.start()
            assert order == ["prefetch"]
        finally:
            release.set()
        asking.join(5)
        warm.join(5)
        assert order == ["prefetch", "w1"]


class TestReadWhole:
    """Read the whole file of a chunk, for a copy that opens at its line."""

    def test_the_whole_text_is_read(self, tmp_path: Path) -> None:
        path = tmp_path / "boot.c"
        path.write_bytes(b"int a;\r\nint b;\r\n")
        assert read_whole(path) == Whole("int a;\nint b;\n")

    def test_a_file_in_another_encoding_is_read_in_it(self, tmp_path: Path) -> None:
        path = tmp_path / "notes.txt"
        path.write_bytes("caf\xe9\n".encode("latin-1"))
        assert read_whole(path, ["latin-1"]) == Whole("caf\xe9\n")

    def test_a_file_that_cannot_be_read_says_why(self, tmp_path: Path) -> None:
        found = read_whole(tmp_path / "gone.c", shown="src/gone.c")
        assert found.text is None
        assert found.reason.startswith("Cannot read src/gone.c: ")

    def test_a_file_over_the_limit_does_not_open_whole(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(preview, "MAX_WHOLE_BYTES", 8)
        path = tmp_path / "map.json"
        path.write_bytes(b"0123456789")
        found = read_whole(path, shown="gen/map.json")
        assert found == Whole(
            None, "gen/map.json holds 10 bytes, more than the 8 that open whole."
        )

    @pytest.mark.parametrize("name", ["map.json", "link.json"])
    def test_a_large_file_of_the_disk_is_refused_before_a_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """A file of a gigabyte filled the memory before its size was checked."""
        monkeypatch.setattr(preview, "MAX_WHOLE_BYTES", 8)

        def never(self: Files, path: Path) -> bytes:
            raise AssertionError("a file over the limit was read")

        monkeypatch.setattr(Files, "read_bytes", never)
        (tmp_path / "map.json").write_bytes(b"0123456789")
        (tmp_path / "link.json").symlink_to(tmp_path / "map.json")
        found = read_whole(tmp_path / name, shown="gen/map.json")
        assert found.reason == (
            "gen/map.json holds 10 bytes, more than the 8 that open whole."
        )

    def _held(self, stamp: FileStamp) -> tuple[Files, Path, FakeSource]:
        """Return Files that read a tree of a server at *stamp*, and a file of it."""
        root = Path("/data/ish/sources/specs")
        source = FakeSource({"docs/a.adoc": b"= A\n"})
        return Files({root: source}, lambda path: stamp), root / "docs/a.adoc", source

    def test_a_stamp_with_a_size_refuses_a_file_of_a_source_before_a_read(
        self,
    ) -> None:
        files, path, source = self._held(FileStamp(1, 10**9))
        found = read_whole(path, files=files)
        assert found.reason == (
            "specs/docs/a.adoc holds 1,000,000,000 bytes, more than the "
            "4,194,304 that open whole."
        )
        assert source.reads == []

    def test_a_stamp_that_names_a_version_holds_no_size(self) -> None:
        """The stamp of a git blob builds its integers from the id of the blob."""
        files, path, source = self._held(FileStamp(1, 10**9, "0a1b2c"))
        assert read_whole(path, files=files) == Whole("= A\n")
        assert source.reads == ["docs/a.adoc"]

    def test_a_file_whose_stamp_holds_no_size_is_measured_after_the_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(preview, "MAX_WHOLE_BYTES", 2)
        files, path, source = self._held(FileStamp(1, 1, "0a1b2c"))
        found = read_whole(path, files=files)
        assert found.reason == (
            "specs/docs/a.adoc holds 4 bytes, more than the 2 that open whole."
        )
        assert source.reads == ["docs/a.adoc"]

    def test_a_file_that_is_no_text_does_not_open_whole(self, tmp_path: Path) -> None:
        path = tmp_path / "blob.c"
        path.write_bytes(b"\x80\x81\xff")
        found = read_whole(path, shown="blob.c")
        assert found == Whole(None, "blob.c is not text in an encoding that ish reads.")

    def test_a_file_of_a_source_reads_through_it_and_is_named_by_it(self) -> None:
        root = Path("/data/ish/sources/specs")
        source = FakeSource({"docs/a.adoc": b"= A\n\nText.\n"})
        files = Files({root: source})
        assert read_whole(root / "docs" / "a.adoc", files=files) == Whole(
            "= A\n\nText.\n"
        )
        source.down = True
        found = read_whole(root / "docs" / "a.adoc", files=files)
        assert found.reason.startswith("Cannot read specs/docs/a.adoc: ")


class TestIsSource:
    def test_a_chunk_with_its_own_text_shows_a_source(self, tmp_path: Path) -> None:
        assert is_source(chunk(tmp_path / "gone.py", 1, 2, "x = 1\n"), "x = 1\n")

    def test_a_text_that_a_front_end_sent_shows_a_source(self, tmp_path: Path) -> None:
        assert is_source(chunk(tmp_path / "gone.py", 1, 2), "x = 1\n", "x = 1\n")

    def test_a_file_that_reads_shows_a_source(self, tmp_path: Path) -> None:
        (tmp_path / "f.py").write_text("a = 1\nb = 2\n")
        assert is_source(chunk(tmp_path / "f.py", 1, 2), "a = 1\nb = 2\n")

    def test_a_file_that_is_gone_shows_a_message(self, tmp_path: Path) -> None:
        gone = chunk(tmp_path / "gone.py", 1, 2)
        assert not is_source(gone, load_text(gone))

    def test_a_file_that_changed_shows_a_message(self, tmp_path: Path) -> None:
        (tmp_path / "f.py").write_text("a = 1\n")
        moved = chunk(tmp_path / "f.py", 5, 9)
        assert not is_source(moved, load_text(moved))

    def test_a_slide_that_its_parser_reads_shows_a_source(self, tmp_path: Path) -> None:
        from ish.domain.location import SlideRange

        slide = replace(chunk(tmp_path / "deck.pptx", 1, 1), place=SlideRange(1, 1))
        assert is_source(slide, "Title\nBody")

    def test_a_slide_whose_file_is_gone_shows_a_message(self, tmp_path: Path) -> None:
        from ish.domain.location import SlideRange

        slide = replace(chunk(tmp_path / "deck.pptx", 1, 1), place=SlideRange(1, 1))
        assert not is_source(slide, load_text(slide))


class TestWhatAPreviewShows:
    def test_the_text_that_a_parser_gives_again_is_marked_whole(
        self, tmp_path: Path
    ) -> None:
        from ish.domain.location import SlideRange

        slide = replace(chunk(tmp_path / "deck.pptx", 3, 3), place=SlideRange(3, 3))
        around = shown_around(slide, "one\ntwo\n")
        assert (around.text, around.first, around.marked) == (
            "one\ntwo\n",
            3,
            range(3, 5),
        )

    def test_a_message_has_no_marked_line(self, tmp_path: Path) -> None:
        assert shown_around(chunk(tmp_path / "gone.py", 1, 2), None).marked == range(0)

    def test_a_file_that_reads_marks_the_lines_of_the_chunk(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "f.py").write_text("a\nb\nc\nd\n")
        around = shown_around(chunk(tmp_path / "f.py", 2, 3), None, context=1)
        assert (around.first, around.marked) == (1, range(2, 4))


class TestTextsForRanking:
    """A search reads its best candidates, and waits for no server."""

    def test_each_file_is_read_once(self, tmp_path: Path) -> None:
        path = tmp_path / "a.py"
        path.write_text("one\ntwo\nthree\n")
        first, second = chunk(path, 1, 1), chunk(path, 2, 3)
        read: list[Path] = []

        class Counted(Files):
            def read_bytes(self, path: Path, most: int | None = None) -> bytes:
                read.append(path)
                return super().read_bytes(path, most)

        texts = texts_for_ranking([first, second], 100, files=Counted())
        assert texts == {first: "one\n", second: "two\nthree\n"}
        assert read == [path]

    def test_only_the_start_of_a_chunk_is_kept(self, tmp_path: Path) -> None:
        path = tmp_path / "a.py"
        path.write_text("one\ntwo\nthree\n")
        assert texts_for_ranking([chunk(path, 2, 3)], 6) == {
            chunk(path, 2, 3): "two\nth"
        }
        held = chunk(path, 1, 1, text="a held text")
        assert texts_for_ranking([held], 6) == {held: "a held"}

    def test_the_lines_of_a_file_that_got_shorter_are_empty(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "a.py"
        path.write_text("one\n")
        assert texts_for_ranking([chunk(path, 5, 9)], 100) == {chunk(path, 5, 9): ""}

    def test_a_chunk_with_a_text_reads_no_file(self, tmp_path: Path) -> None:
        held = chunk(tmp_path / "gone.py", 1, 1, text="held")
        assert texts_for_ranking([held], 100) == {held: "held"}

    def test_a_file_that_does_not_read_is_left_out(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.py"
        bad.write_bytes(b"\xff\xfe\xfd\n\xe6")
        good = tmp_path / "good.py"
        good.write_text("one\n")
        chunks = [
            chunk(tmp_path / "gone.py", 1, 1),
            chunk(bad, 1, 1),
            chunk(good, 1, 1),
        ]
        assert list(texts_for_ranking(chunks, 100)) == [chunks[2]]

    def test_a_document_is_left_out(self, tmp_path: Path) -> None:
        path = tmp_path / "a.pdf"
        path.write_text("one\n")
        page = replace(chunk(path, 1, 1), place=PageRange(1, 1))
        assert texts_for_ranking([page], 100) == {}

    def test_a_file_that_is_no_text_is_left_out(self, tmp_path: Path) -> None:
        """Latin-1 reads any byte."""
        path = tmp_path / "a.bin"
        path.write_bytes(b"PK\x03\x00\xe6 one\n")
        assert texts_for_ranking([chunk(path, 1, 1)], 100, encodings=["latin-1"]) == {}

    def test_a_large_file_is_left_out(self, tmp_path: Path, monkeypatch) -> None:
        path = tmp_path / "a.py"
        path.write_text("one\ntwo\n")
        monkeypatch.setattr(preview, "RANKED_FILE_BYTES", 4)
        assert texts_for_ranking([chunk(path, 1, 1)], 100) == {}

    def test_all_files_together_have_a_bound(self, tmp_path: Path, monkeypatch) -> None:
        chunks = []
        for name in ("a.py", "b.py", "c.py"):
            (tmp_path / name).write_text("one\n")
            chunks.append(chunk(tmp_path / name, 1, 1))
        monkeypatch.setattr(preview, "RANKED_BYTES", 8)
        assert list(texts_for_ranking(chunks, 100)) == chunks[:2]

    def test_a_tree_on_a_server_is_never_asked(self) -> None:
        root = Path("/mounted")
        source = FakeSource({"a.py": b"one\n"})
        far = chunk(root / "a.py", 1, 1)
        files = Files({root: source})
        assert files.read_bytes(far.path) == b"one\n"
        source.reads.clear()
        assert texts_for_ranking([far], 100, files=files) == {}
        assert source.reads == []

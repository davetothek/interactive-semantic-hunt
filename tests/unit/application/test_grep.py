"""Test the grep use case: which files it reads, what it finds, and what it tells."""

import logging
import random
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish.application import grep
from ish.application.files import Files
from ish.application.grep import (
    Asked,
    Candidate,
    Common,
    Grep,
    Grepped,
    Kept,
    Listings,
    Part,
    candidates,
)
from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp
from ish.domain.text import split_lines
from tests.unit.application.fake_source import FakeSource

ROOT = Path("/base/plant")


class Clock:
    """A clock that gains *step* seconds each time somebody reads it."""

    def __init__(self, step: float = 0.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def on_disk(tmp_path: Path, **texts: str | bytes) -> list[Candidate]:
    """Write each of *texts*, and return the candidates in the order given."""
    found = []
    for name, text in texts.items():
        path = tmp_path / f"{name}.txt"
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        found.append(Candidate(path))
    return found


def run(
    wanted: list[Candidate],
    asked: Asked,
    *,
    files: Files | None = None,
    kept: Kept | None = None,
    clock: Clock | None = None,
) -> Grepped:
    made = Grep(files or Files(), kept or Kept(), clock or Clock())
    return made.run(wanted, asked, until=grep.SECONDS, unlisted=0)


def shown(found: Grepped) -> list[list[str]]:
    """Return each group as lines in the shape of grep, without the path."""
    return [
        [f"{line.number}{':' if line.hit else '-'}{line.text}" for line in group]
        for group in found.groups
    ]


class TestAsked:
    @pytest.mark.parametrize(
        ("given", "said"),
        [
            ({"text": "a"}, "at least 2 characters that are not blank"),
            ({"text": "  a \t"}, "at least 2 characters that are not blank"),
            ({"text": "ab\ncd"}, "must be one line"),
            ({"text": "ab\rcd"}, "must be one line"),
            ({"text": "a" * 201}, "holds 201 characters. A grep takes at most 200"),
            ({"text": "ab", "limit": 0}, "from 1 to 500 lines"),
            ({"text": "ab", "limit": 501}, "from 1 to 500 lines"),
            ({"text": "ab", "context": -1}, "from 0 to 20 lines around"),
            ({"text": "ab", "context": 21}, "from 0 to 20 lines around"),
        ],
    )
    def test_what_no_grep_takes_is_refused(self, given: dict, said: str) -> None:
        with pytest.raises(ValueError, match=said):
            Asked(**given)

    def test_the_bounds_themselves_pass(self) -> None:
        asked = Asked("a" * 200, limit=500, context=20)
        assert (asked.limit, asked.context) == (500, 20)


class TestMatching:
    TEXT = "pump_max = 1\nPUMP = 2\nXPUMP PUMP.\nnothing\n"

    def _found(self, tmp_path: Path, body: str, **asked) -> list[list[str]]:
        return shown(run(on_disk(tmp_path, a=body), Asked(**asked)))

    def test_the_case_does_not_matter_by_default(self, tmp_path: Path) -> None:
        assert self._found(tmp_path, self.TEXT, text="Pump") == [
            ["1:pump_max = 1", "2:PUMP = 2", "3:XPUMP PUMP."]
        ]

    def test_case_finds_a_capital_beside_a_letter_past_ascii(
        self, tmp_path: Path
    ) -> None:
        found = self._found(tmp_path, "særlig Pump", text="Pump", case=True)
        assert found == [["1:særlig Pump"]]

    def test_case_tells_capitals_apart(self, tmp_path: Path) -> None:
        found = self._found(tmp_path, self.TEXT, text="pump", case=True)
        assert found == [["1:pump_max = 1"]]

    def test_word_takes_an_underscore_as_a_letter(self, tmp_path: Path) -> None:
        found = self._found(tmp_path, self.TEXT, text="pump", word=True)
        assert found == [["2:PUMP = 2", "3:XPUMP PUMP."]]

    @pytest.mark.parametrize(
        ("line", "text", "whole"),
        [
            ("aab ab", "ab", True),
            ("abab", "ab", False),
            ("ab", "ab", True),
            ("xab", "ab", False),
            ("abx", "ab", False),
            ("(-ab)", "-ab", True),
            ("x-ab", "-ab", False),
            ("særab", "ab", False),
        ],
    )
    def test_a_word_ends_where_no_letter_follows(
        self, tmp_path: Path, line: str, text: str, whole: bool
    ) -> None:
        assert bool(self._found(tmp_path, line, text=text, word=True)) is whole

    def test_no_character_of_the_text_is_a_pattern(self, tmp_path: Path) -> None:
        text = "a.c\nabc\n(x+)+$ here\n"
        assert self._found(tmp_path, text, text="a.c") == [["1:a.c"]]
        assert self._found(tmp_path, text, text="(x+)+$", word=False) == [
            ["3:(x+)+$ here"]
        ]
        assert self._found(tmp_path, "a.c\nabc\n", text="a.c", word=True) == [["1:a.c"]]

    def test_a_blank_of_the_text_counts(self, tmp_path: Path) -> None:
        assert self._found(tmp_path, "abc\nab c\n", text="ab ") == [["2:ab c"]]

    @pytest.mark.parametrize(
        ("line", "text"),
        [
            ("İİ valve İ", "valve"),
            ("ΟΔΟΣ", "οδος"),
            ("οδος", "ΟΔΟΣ"),
            ("SÆRLIGE", "særlige"),
            ("😀 VALVE", "valve"),
        ],
    )
    def test_a_letter_keeps_its_place_without_its_case(
        self, tmp_path: Path, line: str, text: str
    ) -> None:
        """The capital I with a dot has two characters in small letters."""
        long = line + "." * 400
        ((first,),) = self._found(tmp_path, long, text=text)
        assert first == f"1:{long[:300]}…"

    def test_a_letter_past_ascii_can_have_a_small_one_of_ascii(self) -> None:
        """A text with one of these is never ruled out by its bytes."""
        letters = [
            letter
            for letter in map(chr, range(128, sys.maxunicode + 1))
            if any(part.isascii() for part in grep._folded(letter))
        ]
        assert letters == ["İ", grep.KELVIN]

    @pytest.mark.parametrize("letter", ["İ", grep.KELVIN])
    def test_such_a_letter_is_found(self, tmp_path: Path, letter: str) -> None:
        text = grep._folded(letter) * 2
        assert self._found(tmp_path, f"æ {letter}{letter}", text=text) == [
            [f"1:æ {letter}{letter}"]
        ]

    def test_only_a_text_that_can_hold_it_loses_its_case(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A grep of a large tree spent a third of its time on the case of letters."""
        files = on_disk(tmp_path, a="særlig valve", b="særlig PUMP")
        folded, real = [], grep._folded
        monkeypatch.setattr(
            grep, "_folded", lambda text: folded.append(text) or real(text)
        )
        assert shown(run(files, Asked("pump"))) == [["1:særlig PUMP"]]
        assert folded == ["pump", "særlig PUMP"]

    def test_a_cut_far_into_a_line_stands_around_the_text(self, tmp_path: Path) -> None:
        """Each capital I with a dot moved the cut by one character."""
        line = "İ" * 1000 + "valve" + "x" * 1000
        ((first,),) = self._found(tmp_path, line, text="valve")
        assert first == "1:…" + "İ" * 147 + "valve" + "x" * 148 + "…"

    def test_a_sigma_at_the_end_of_the_text_is_found_inside_a_word(
        self, tmp_path: Path
    ) -> None:
        """A sigma at the end of a word has a small letter of its own."""
        assert self._found(tmp_path, "ΟΔΟΣΑ", text="οδος") == [["1:ΟΔΟΣΑ"]]

    def test_a_line_is_shown_once_however_often_it_holds_the_text(
        self, tmp_path: Path
    ) -> None:
        assert self._found(tmp_path, "ab ab ab\nab\n", text="ab") == [
            ["1:ab ab ab", "2:ab"]
        ]


class TestLines:
    def test_the_numbers_are_those_of_split_lines(self, tmp_path: Path) -> None:
        """A form feed ends no line, and CRLF and CR end one."""
        raw = "one\x0ctwo\r\nthree\rpump\u2028here\n\npump\n"
        (file,) = on_disk(tmp_path, a=raw)
        found = run([file], Asked("pump"))
        lines = split_lines(raw.replace("\r\n", "\n").replace("\r", "\n"))
        assert [line.number for (line,) in found.groups] == [3, 5]
        assert [lines[line.number - 1].rstrip("\n") for (line,) in found.groups] == [
            line.text for (line,) in found.groups
        ]

    def test_context_joins_lines_that_meet(self, tmp_path: Path) -> None:
        text = "1\npump 2\n3\n4\npump 5\n6\n7\n8\npump 9"
        found = run(on_disk(tmp_path, a=text), Asked("pump", context=1))
        assert shown(found) == [
            ["1-1", "2:pump 2", "3-3", "4-4", "5:pump 5", "6-6"],
            ["8-8", "9:pump 9"],
        ]

    def test_context_shows_no_line_twice(self, tmp_path: Path) -> None:
        text = "1\npump 2\npump 3\n4\npump 5\n"
        found = run(on_disk(tmp_path, a=text), Asked("pump", context=5))
        assert shown(found) == [["1-1", "2:pump 2", "3:pump 3", "4-4", "5:pump 5"]]

    def test_context_stops_at_a_line_that_the_limit_left_out(
        self, tmp_path: Path
    ) -> None:
        """The line would show as one that does not hold the text."""
        text = "pump 1\n2\npump 3\n"
        found = run(on_disk(tmp_path, a=text), Asked("pump", limit=1, context=3))
        assert shown(found) == [["1:pump 1", "2-2"]]
        assert found.more

    def test_a_long_line_is_cut_around_the_text(self, tmp_path: Path) -> None:
        texts = {
            "head": "pump" + "x" * 1000,
            "middle": "a" * 1000 + "pump" + "x" * 1000,
            "tail": "a" * 1000 + "pump",
        }
        found = run(on_disk(tmp_path, **texts), Asked("pump"))
        head, middle, tail = (line.text for (line,) in found.groups)
        assert head == "pump" + "x" * 296 + "…"
        assert middle == "…" + "a" * 148 + "pump" + "x" * 148 + "…"
        assert tail == "…" + "a" * 296 + "pump"

    def test_a_long_line_of_context_is_cut_at_its_end(self, tmp_path: Path) -> None:
        text = "b" * 400 + "\npump\n"
        found = run(on_disk(tmp_path, a=text), Asked("pump", context=1))
        assert shown(found) == [["1-" + "b" * 300 + "…", "2:pump"]]


class TestLimit:
    def test_the_limit_counts_matching_lines_over_all_files(
        self, tmp_path: Path
    ) -> None:
        files = on_disk(tmp_path, a="pump\npump\n", b="pump\npump\n", c="pump\n", d="x")
        found = run(files, Asked("pump", limit=3))
        names = [(group[0].path.name, len(group)) for group in found.groups]
        assert names == [("a.txt", 2), ("b.txt", 1)]
        # The count of files goes on past the limit.
        assert (found.hits, found.read, found.more) == (3, 4, True)

    def test_a_limit_that_shows_every_line_left_nothing_out(
        self, tmp_path: Path
    ) -> None:
        found = run(on_disk(tmp_path, a="pump\npump\n", b="x"), Asked("pump", limit=2))
        assert not found.more

    def test_past_that_bound_a_line_with_the_text_is_context(self, tmp_path) -> None:
        """A record can name a thing three times above the value of it."""
        record = "name pump\nalias pump\nfield pump\nreset 0x28\n"
        files = on_disk(tmp_path, a=record)
        found = run(files, Asked("pump", context=12, each=2))
        assert shown(found) == [
            ["1:name pump", "2:alias pump", "3-field pump", "4-reset 0x28"]
        ]

    def test_a_bound_for_each_file_leaves_room_for_the_next_one(
        self, tmp_path: Path
    ) -> None:
        files = on_disk(tmp_path, a="pump\n" * 9, b="pump\n")
        found = run(files, Asked("pump", each=2))
        assert shown(found) == [["1:pump", "2:pump"], ["1:pump"]]
        assert (found.hits, found.more, found.full) == (2, True, False)

    def test_a_full_reply_takes_no_further_line(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(grep, "REPLY_CHARS", 1)
        found = run(on_disk(tmp_path, a="pump\npump\n"), Asked("pump"))
        assert shown(found) == [["1:pump"]]
        assert found.more
        assert found.full

    def test_a_reply_that_the_limit_ended_is_not_full(self, tmp_path: Path) -> None:
        found = run(on_disk(tmp_path, a="pump\npump\n"), Asked("pump", limit=1))
        assert (found.more, found.full) == (True, False)

    def test_the_lines_that_nobody_sees_cost_no_step_of_python(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A shared server spent its time on the hits of one common text."""
        finds = []
        find = grep._Matcher.find

        def counted(self, *given) -> int:
            finds.append(given)
            return find(self, *given)

        monkeypatch.setattr(grep._Matcher, "find", counted)
        found = run(on_disk(tmp_path, a="pump\n" * 5000), Asked("pump", limit=3))
        assert found.more
        assert len(finds) == 4


class TestWhatIsNoText:
    def test_a_file_that_is_no_text_is_counted_and_not_searched(
        self, tmp_path: Path
    ) -> None:
        files = on_disk(
            tmp_path,
            image=b"\x89PNG pump \xff\xfe",
            nul=b"pump\0pump",
            wide="pump".encode("utf-16"),
        )
        found = run(
            [*files, Candidate(tmp_path / "a.pdf", document=True)], Asked("pump")
        )
        assert [group[0].path.name for group in found.groups] == ["wide.txt"]
        assert (found.read, found.no_text, found.unread) == (1, 3, 0)

    def test_the_encodings_of_its_tree_read_a_file(self, tmp_path: Path) -> None:
        (file,) = on_disk(tmp_path, a="pumpe på".encode("latin-1"))
        assert run([file], Asked("på")).no_text == 1
        read = Candidate(file.path, ("latin-1",))
        assert shown(run([read], Asked("på"))) == [["1:pumpe på"]]

    def test_a_text_in_an_encoding_that_nobody_named_is_told_apart(
        self, tmp_path: Path
    ) -> None:
        """A grep said that no file holds a name of such a file."""
        files = on_disk(
            tmp_path,
            latin="pumpe på".encode("latin-1"),
            image=b"\x89PNG\0 pump \xff",
            nul=b"pump\0",
        )
        found = run(files, Asked("pump"))
        assert (found.no_text, found.undecoded) == (3, 1)

    def test_a_file_that_cannot_be_read_stops_nothing(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        files = on_disk(tmp_path, big="pump" * 5, small="pump")
        monkeypatch.setattr(grep, "MAX_TEXT_BYTES", 10)
        with caplog.at_level(logging.INFO, logger="ish.application.grep"):
            found = run([Candidate(tmp_path / "gone"), *files], Asked("pump"))
        assert shown(found) == [["1:pump"]]
        assert (found.read, found.unread, found.left) == (1, 2, 0)
        assert len([r for r in caplog.records if "Cannot grep" in r.getMessage()]) == 2


class TestTime:
    def test_the_files_after_the_end_are_left(self, tmp_path: Path) -> None:
        files = on_disk(tmp_path, a="pump", b="pump", c="pump", d="pump")
        # The clock is read once for the batch, and once for each file.
        found = run(files, Asked("pump"), clock=Clock(step=6.0))
        assert (found.read, found.left) == (2, 2)

    def test_the_clock_is_read_before_a_batch_is_fetched(self) -> None:
        source = FakeSource({f"{n}.c": b"pump" for n in range(70)})
        wanted = [
            Candidate(ROOT / f"{n}.c", mounted=True, stamp=FileStamp(1, 4))
            for n in range(70)
        ]
        clock = Clock()

        def slow(paths, stamps=None) -> None:
            source.prefetched.append(list(paths))
            clock.now = grep.SECONDS

        source.prefetch = slow  # type: ignore[method-assign]
        found = run(wanted, Asked("pump"), files=Files({ROOT: source}), clock=clock)
        assert [len(batch) for batch in source.prefetched] == [64]
        assert (found.read, found.left) == (0, 70)

    def test_a_grep_that_starts_late_fetches_nothing(self, tmp_path: Path) -> None:
        clock = Clock()
        clock.now = grep.SECONDS
        found = run(on_disk(tmp_path, a="pump"), Asked("pump"), clock=clock)
        assert (found.read, found.left) == (0, 1)


class SlowSource(FakeSource):
    """A source that answers a fetch only after ``go`` is set."""

    def __init__(self, files: dict[str, bytes]) -> None:
        super().__init__(files)
        self.go = threading.Event()

    def prefetch(self, paths, stamps=None) -> None:
        super().prefetch(paths, stamps)
        assert self.go.wait(10)


class TestASourceThatAnswersLate:
    """A server that took 45 s for one request held a call for 45 s."""

    OTHER = Path("/base/valve")

    @staticmethod
    def _wanted(root: Path, *names: str) -> list[Candidate]:
        return [
            Candidate(root / name, mounted=True, stamp=FileStamp(1, 4))
            for name in names
        ]

    @staticmethod
    def _run(wanted, files: Files, kept: Kept, seconds: float) -> Grepped:
        """Grep with a real clock, because the wait for a thread is real."""
        until = time.monotonic() + seconds
        return Grep(files, kept).run(wanted, Asked("pump"), until=until, unlisted=0)

    def test_the_call_ends_in_time_and_the_next_one_has_the_files(self) -> None:
        source, kept = SlowSource({"a.c": b"pump"}), Kept()
        files, wanted = Files({ROOT: source}), self._wanted(ROOT, "a.c")
        try:
            found = self._run(wanted, files, kept, 0.05)
            assert (found.read, found.left, found.further) == (0, 1, True)
            # The request still runs, and the next call sends no other one.
            found = self._run(wanted, files, kept, 0.05)
            assert (found.read, found.left, found.further) == (0, 1, True)
            assert source.prefetched == [["a.c"]]
        finally:
            source.go.set()
        with kept.fetching(ROOT):
            pass
        found = self._run(wanted, files, kept, 10)
        assert (found.read, found.left) == (1, 0)

    def test_the_disk_and_the_next_source_do_not_wait_for_it(
        self, tmp_path: Path
    ) -> None:
        slow = SlowSource({"a.c": b"pump"})
        files = Files({ROOT: slow, self.OTHER: FakeSource({"b.c": b"pump"})})
        wanted = [
            *self._wanted(ROOT, "a.c"),
            *self._wanted(self.OTHER, "b.c"),
            *on_disk(tmp_path, here="pump"),
        ]
        try:
            found = self._run(wanted, files, Kept(), 0.5)
        finally:
            slow.go.set()
        names = [group[0].path.name for group in found.groups]
        assert names == ["here.txt", "b.c"]
        assert (found.read, found.left) == (2, 1)

    def test_a_source_that_gets_no_time_is_asked_for_nothing(
        self, tmp_path: Path
    ) -> None:
        source = FakeSource({"a.c": b"pump"})
        wanted = [*on_disk(tmp_path, here="pump"), *self._wanted(ROOT, "a.c")]
        files = Files({ROOT: source})
        found = run(wanted, Asked("pump"), files=files, clock=Clock(step=6.0))
        assert (found.read, found.left, found.further) == (1, 1, False)
        assert source.prefetched == []

    def test_a_grep_that_ends_stops_the_thread_at_the_next_file(self) -> None:
        source = SlowSource({f"{n}.c": b"pump" for n in range(9)})
        kept, wanted = Kept(), self._wanted(ROOT, *source.files)
        try:
            self._run(wanted, Files({ROOT: source}), kept, 0.05)
        finally:
            source.go.set()
        with kept.fetching(ROOT):
            assert source.reads == []

    def test_a_call_with_only_files_of_the_disk_reads_no_further(
        self, tmp_path: Path
    ) -> None:
        """The reply told a client to repeat a call that left the same files."""
        files = on_disk(tmp_path, a="pump", b="pump", c="pump")
        found = run(files, Asked("pump"), clock=Clock(step=6.0))
        assert found.left
        assert not found.further

    def test_a_call_that_kept_nothing_new_reads_no_further(self) -> None:
        source = FakeSource({f"{n}.c": b"pump" for n in range(9)})
        wanted, clock = self._wanted(ROOT, *source.files), Clock(step=2.0)
        files = Files({ROOT: source})
        assert run(wanted, Asked("pump"), files=files, clock=clock).further
        clock, kept = Clock(step=2.0), Kept(most=1)
        found = run(wanted, Asked("pump"), files=files, kept=kept, clock=clock)
        assert found.left
        assert not found.further


class CachingSource(FakeSource):
    """A source that keeps what it fetches ahead, as the one of git does."""

    fails = False

    def __init__(self, files: dict[str, bytes]) -> None:
        super().__init__(files)
        self.held: set[str] = set()

    def prefetch(self, paths, stamps=None) -> None:
        super().prefetch(paths, stamps)
        if self.fails:
            raise MemoryError("a large pack")
        self.held.update(paths)

    def drop(self) -> None:
        self.held.clear()


class TestASourceThatKeepsItsFiles:
    """Two git sources of 300 MB each took a server to 731 MB for a store of 256."""

    WANTED = tuple(
        Candidate(ROOT / f"{n}.c", mounted=True, stamp=FileStamp(1, 4))
        for n in range(70)
    )

    @pytest.fixture()
    def source(self) -> CachingSource:
        return CachingSource({file.path.name: b"pump" for file in self.WANTED})

    @pytest.mark.parametrize("most", [grep.KEPT_BYTES, 8])
    def test_it_holds_no_file_after_a_grep(
        self, source: CachingSource, most: int
    ) -> None:
        kept = Kept(most)
        files = Files({ROOT: source})
        found = run(list(self.WANTED), Asked("pump"), files=files, kept=kept)
        assert (found.read, found.left) == (70, 0)
        with kept.fetching(ROOT):
            assert source.held == set()

    def test_it_keeps_what_a_grep_that_ended_did_not_take(self) -> None:
        """The next grep finds it there, and the request is not sent in vain."""
        source, kept, go = CachingSource({"a.c": b"pump"}), Kept(), threading.Event()
        fetch = source.prefetch

        def late(paths, stamps=None) -> None:
            assert go.wait(10)
            fetch(paths, stamps)

        source.prefetch = late  # type: ignore[method-assign]
        made = Grep(Files({ROOT: source}), kept)
        until = time.monotonic() + 0.05
        wanted = [Candidate(ROOT / "a.c", mounted=True, stamp=FileStamp(1, 4))]
        try:
            assert made.run(wanted, Asked("pump"), until=until, unlisted=0).left == 1
        finally:
            go.set()
        with kept.fetching(ROOT):
            assert source.held == {"a.c"}

    def test_a_fetch_that_fails_leaves_each_file_to_its_read(
        self, source: CachingSource, caplog
    ) -> None:
        """The thread ended with no answer, and each call waited its 20 s."""
        source.fails = True
        found = run(list(self.WANTED), Asked("pump"), files=Files({ROOT: source}))
        assert (found.read, found.left) == (70, 0)
        assert "MemoryError('a large pack')" in caplog.text


class TestALargeFile:
    """A file of 59 MB with one emoji took 785 MB, and eight at once 3.5 GB."""

    def test_pieces_find_what_the_whole_file_holds(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        dice = random.Random(7)
        words = ["pump", "PUMP_2", "", "valve", "😀", "xpump", "é pump", "long " * 9]
        for number in range(60):
            ends = dice.choice(["\n", "\r\n"])
            text = ends.join(dice.choices(words, k=dice.randrange(40)))
            mark = dice.choice([b"", b"\xef\xbb\xbf"])
            (file,) = on_disk(tmp_path, a=mark + text.encode())
            asked = Asked(
                "pump",
                word=dice.random() < 0.5,
                limit=dice.choice([1, 3, 50]),
                context=dice.randrange(4),
            )
            whole = run([file], asked)
            with monkeypatch.context() as patched:
                patched.setattr(grep, "PIECE_BYTES", dice.randrange(1, 30))
                assert run([file], asked) == whole, number

    def test_no_piece_holds_much_more_than_its_bound(self, monkeypatch) -> None:
        monkeypatch.setattr(grep, "PIECE_BYTES", 100)
        raw = b"pump 1234\n" * 1000
        pieces = list(grep._pieces(raw, (), around=2))
        assert len(pieces) == 91
        assert max(len(piece.text) for piece in pieces) == 150
        assert "".join(p.text[p.start : p.end] for p in pieces) == raw.decode()

    @pytest.mark.parametrize("encoding", ["utf-16", "latin-1"])
    def test_another_encoding_is_read_whole(self, monkeypatch, encoding: str) -> None:
        """A byte of a line end can be a half of another character there."""
        monkeypatch.setattr(grep, "PIECE_BYTES", 10)
        text = "pumpe på\n" * 20
        (piece,) = grep._pieces(text.encode(encoding), ("latin-1",), around=1)
        assert (piece.text, piece.start, piece.end) == (text, 0, len(text))


class TestASourceOnAServer:
    @pytest.fixture()
    def source(self) -> FakeSource:
        return FakeSource({"a.c": b"pump old\n", "b.c": b"pump b\n"})

    WANTED = (
        Candidate(ROOT / "a.c", mounted=True, stamp=FileStamp(1, 9)),
        Candidate(ROOT / "b.c", mounted=True, stamp=FileStamp(1, 7)),
    )

    def test_each_file_is_read_at_the_version_given(self, source: FakeSource) -> None:
        source.put("a.c", b"pump new\n")
        found = run(list(self.WANTED), Asked("pump"), files=Files({ROOT: source}))
        assert shown(found) == [["1:pump old"], ["1:pump b"]]
        assert source.prefetched == [["a.c", "b.c"]]
        assert source.prefetch_stamps == [
            {"a.c": FileStamp(1, 9), "b.c": FileStamp(1, 7)}
        ]

    def test_the_same_call_asks_the_server_for_nothing(
        self, source: FakeSource
    ) -> None:
        kept, files = Kept(), Files({ROOT: source})
        first = run(list(self.WANTED), Asked("pump"), files=files, kept=kept)
        source.down = True
        assert run(list(self.WANTED), Asked("pump"), files=files, kept=kept) == first
        assert len(source.prefetched) == 1

    def test_a_server_that_fails_is_counted(self, source: FakeSource) -> None:
        source.lost = {"a.c"}
        found = run(list(self.WANTED), Asked("pump"), files=Files({ROOT: source}))
        assert (found.read, found.unread) == (1, 1)

    def test_a_file_past_the_size_of_a_text_is_not_searched(
        self, source: FakeSource, monkeypatch
    ) -> None:
        source.put("b.c", b"pump" * 5)
        monkeypatch.setattr(grep, "MAX_TEXT_BYTES", 10)
        wanted = [self.WANTED[0], Candidate(ROOT / "b.c", (), False, True)]
        found = run(wanted, Asked("pump"), files=Files({ROOT: source}))
        assert (found.read, found.unread) == (1, 1)


class TestFetch:
    """A server gets the files of other servers before the first grep."""

    WANTED = TestASourceOnAServer.WANTED

    @pytest.fixture()
    def source(self) -> FakeSource:
        return FakeSource({"a.c": b"pump old\n", "b.c": b"pump b\n"})

    def _fetch(
        self, source: FakeSource, kept: Kept, *more: Candidate, step: float = 0.0
    ) -> bool:
        made = Grep(Files({ROOT: source}), kept, Clock(step))
        return made.fetch([*more, *self.WANTED], until=grep.SECONDS)

    def test_it_keeps_each_file_and_nothing_is_left(self, source: FakeSource) -> None:
        kept = Kept()
        assert not self._fetch(source, kept)
        assert kept.count == 2

    def test_it_reads_no_file_that_nobody_can_keep(
        self, source: FakeSource, tmp_path: Path, monkeypatch
    ) -> None:
        """One of the disk, a document, and one with no version."""
        read: list[Path] = []
        real = Files.read_bytes
        monkeypatch.setattr(
            Files,
            "read_bytes",
            lambda self, path, most=None: read.append(path) or real(self, path, most),
        )
        others = (
            *on_disk(tmp_path, a="pump"),
            Candidate(ROOT / "c.pdf", (), True, True, FileStamp(1, 1)),
            Candidate(ROOT / "d.c", (), False, True),
        )
        assert not self._fetch(source, Kept(), *others)
        assert read == [file.path for file in self.WANTED]

    def test_a_full_store_ends_it(self, source: FakeSource) -> None:
        """Each later part got the same files from the server again."""
        kept = Kept(most=10)
        assert not self._fetch(source, kept)
        assert kept.count == 1

    def test_a_file_that_does_not_read_ends_nothing(self, source: FakeSource) -> None:
        source.lost = {"a.c"}
        kept = Kept()
        assert not self._fetch(source, kept)
        assert kept.count == 1

    def test_the_end_of_the_time_leaves_files(self, source: FakeSource) -> None:
        assert self._fetch(source, Kept(), step=grep.SECONDS)


class TestCommon:
    def test_a_grep_past_the_bound_is_refused(self) -> None:
        """48 greps at once made each search of the other users wait."""
        common = Common(lambda: 0.0)
        with common.turn(0.0), common.turn(0.0):
            with (
                pytest.raises(ValueError, match="Too many greps run now"),
                common.turn(0.0),
            ):
                pass
        with common.turn(0.0):
            pass

    def test_the_files_are_built_once_until_a_clear(self) -> None:
        common, file = Common(), TestKept._file("a")
        sources, listing = common.files(Files)
        assert sources is not listing
        assert common.files(Files) == (sources, listing)
        common.kept.put(file, b"abc")
        common.clear()
        assert common.kept.get(file) is None
        assert common.files(Files)[0] is not sources


class TestKept:
    @staticmethod
    def _file(name: str, version: int | None = 1) -> Candidate:
        stamp = None if version is None else FileStamp(version, 3)
        return Candidate(ROOT / name, mounted=True, stamp=stamp)

    def test_a_new_version_takes_the_place_of_the_old_one(self) -> None:
        kept = Kept(most=4)
        kept.put(self._file("a"), b"old")
        kept.put(self._file("a", 2), b"new")
        assert kept.get(self._file("a")) is None
        assert kept.get(self._file("a", 2)) == b"new"

    def test_a_full_store_keeps_what_it_has(self) -> None:
        """To drop the oldest file would drop the one that the next call reads first."""
        kept = Kept(most=4)
        kept.put(self._file("a"), b"abc")
        kept.put(self._file("b"), b"abc")
        assert kept.get(self._file("a")) == b"abc"
        assert kept.get(self._file("b")) is None

    def test_a_file_with_no_version_is_not_kept(self) -> None:
        kept = Kept()
        kept.put(self._file("a", None), b"abc")
        assert kept.get(self._file("a", None)) is None

    def test_a_full_store_makes_room_from_what_nobody_asks_for(self) -> None:
        """A full store kept the files of a call that nobody sent again."""
        kept = Kept(most=6)
        for name in ("a", "b"):
            assert kept.put(self._file(name), b"abc", {ROOT / name})
        kept.ask([ROOT / "a", ROOT / "c"])
        assert kept.put(self._file("c"), b"abc", {ROOT / "a", ROOT / "c"})
        assert kept.get(self._file("a")) == kept.get(self._file("c")) == b"abc"
        assert kept.get(self._file("b")) is None
        assert not kept.put(self._file("d"), b"abc", {ROOT / n for n in "acd"})

    def test_a_file_larger_than_the_store_drops_no_other(self) -> None:
        kept = Kept(most=3)
        kept.put(self._file("a"), b"abc")
        assert not kept.put(self._file("b"), b"abcd", {ROOT / "b"})
        assert kept.get(self._file("a")) == b"abc"

    def test_clear_gives_the_room_back(self) -> None:
        kept = Kept(most=3)
        kept.put(self._file("a"), b"abc")
        kept.clear()
        kept.put(self._file("b"), b"abc")
        assert kept.get(self._file("a")) is None
        assert kept.get(self._file("b")) == b"abc"


class TestListings:
    FOUND = {ROOT / "gen" / "a.inc": FileStamp(1, 1)}

    def test_a_listing_stays_in_use_for_a_time(self) -> None:
        clock, asked = Clock(), []
        listings = Listings(clock)

        def make():
            asked.append(clock.now)
            return self.FOUND

        assert listings.of({"a": make}) == {"a": self.FOUND}
        clock.now = grep.LISTING_SECONDS - 1
        assert listings.of({"a": make}) == {"a": self.FOUND}
        clock.now = grep.LISTING_SECONDS
        assert listings.of({"a": make}) == {"a": self.FOUND}
        assert asked == [0.0, grep.LISTING_SECONDS]

    def test_a_failure_leaves_one_out_and_the_next_call_asks_again(
        self, caplog
    ) -> None:
        answers: Iterator = iter([FileSourceError("no route"), self.FOUND])

        def make():
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        listings = Listings(Clock())
        assert listings.of({"a": make, "b": lambda: {}}) == {"b": {}}
        assert "no route" in caplog.text
        assert listings.of({"a": make}) == {"a": self.FOUND}

    def test_a_slow_listing_is_ready_for_a_later_call(self, monkeypatch) -> None:
        """A listing of a large tree takes minutes, and a client waits one."""
        go, clock, made = threading.Event(), Clock(), []

        def make():
            made.append(1)
            assert go.wait(10)
            return self.FOUND

        waits = []
        join = threading.Thread.join

        def joined(thread, timeout=None) -> None:
            waits.append(timeout)
            join(thread, 0)

        listings = Listings(clock)
        with monkeypatch.context() as patched:
            patched.setattr(threading.Thread, "join", joined)
            assert listings.of({"a": make}) == {}
            clock.now = 4.0
            assert listings.of({"a": make}) == {}
            clock.now = grep.LISTING_WAIT + 5
            assert listings.of({"a": make}) == {}
        # The wait ends once for all calls that meet one listing.
        assert waits == [grep.LISTING_WAIT, grep.LISTING_WAIT - 4, 0.0]
        go.set()
        ((_started, thread),) = listings._under_way.values()
        thread.join(10)
        assert listings.of({"a": make}) == {"a": self.FOUND}
        assert made == [1]

    def test_the_wait_ends_with_the_time_of_the_call(self, monkeypatch) -> None:
        go, waits = threading.Event(), []
        monkeypatch.setattr(
            threading.Thread, "join", lambda _thread, timeout: waits.append(timeout)
        )
        try:
            assert Listings(Clock()).of({"a": lambda: go.wait(10)}, until=3.0) == {}
        finally:
            go.set()
        assert waits == [3.0]


class TestCandidates:
    @staticmethod
    def _of(held, parts, *, stamps=None, passes=lambda path: True) -> list[Candidate]:
        return candidates(
            held,
            parts,
            stamps=stamps or {},
            mounted=lambda path: path.is_relative_to(ROOT),
            passes=passes,
        )

    def test_the_files_of_the_disk_come_first_and_then_by_path(self) -> None:
        held = [ROOT / "z.c", Path("/w/b.c"), ROOT / "a.c", Path("/w/a.c")]
        found = self._of(held, [Part(Path("/w")), Part(ROOT)])
        assert [str(file.path) for file in found] == [
            "/w/a.c",
            "/w/b.c",
            "/base/plant/a.c",
            "/base/plant/z.c",
        ]
        assert [file.mounted for file in found] == [False, False, True, True]

    def test_the_innermost_tree_says_how_to_read_a_file(self) -> None:
        parts = [
            Part(Path("/w"), ("latin-1",), frozenset({".pdf"})),
            Part(Path("/w/in"), ("cp1252",)),
        ]
        held = [Path("/w/a.PDF"), Path("/w/in/a.pdf"), Path("/w/inner.c")]
        found = {str(f.path): f for f in self._of(held, parts)}
        assert found["/w/a.PDF"].document
        assert not found["/w/in/a.pdf"].document
        assert found["/w/in/a.pdf"].encodings == ("cp1252",)
        assert found["/w/inner.c"].encodings == ("latin-1",)

    def test_a_grepable_file_counts_for_the_tree_that_it_is_in(self) -> None:
        """The config of the inner tree can leave the file out."""
        outer = Part(
            Path("/w"),
            grepable={Path("/w/gen/a.inc"): None, Path("/w/in/gen/b.inc"): None},
        )
        found = self._of([], [outer, Part(Path("/w/in"))])
        assert [str(file.path) for file in found] == ["/w/gen/a.inc"]

    def test_a_file_that_an_index_holds_keeps_its_version(self) -> None:
        path = ROOT / "gen" / "a.c"
        part = Part(ROOT, grepable={path: FileStamp(2, 2), ROOT / "b": FileStamp(3, 3)})
        found = self._of([path], [part], stamps={path: FileStamp(1, 1)})
        assert [file.stamp for file in found] == [FileStamp(3, 3), FileStamp(1, 1)]

    def test_a_file_that_does_not_pass_is_left_out(self) -> None:
        held = [Path("/w/a.c"), Path("/w/b.c")]
        found = self._of(held, [], passes=lambda path: path.name == "b.c")
        assert [file.path.name for file in found] == ["b.c"]

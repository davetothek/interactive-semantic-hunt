"""Test which words a wordbook adds to a query, and how a book is changed."""

import time
from pathlib import Path

import pytest

from ish.application import wordbook
from ish.application.wordbook import (
    MAX_GROUPS,
    MAX_USED,
    BookFile,
    Books,
    Wordbook,
    WordbookError,
    added,
    group_of,
    parse,
    read_book,
    removed,
    said,
    sent,
)


def book(*lines: str) -> Wordbook:
    return parse("\n".join(lines))[0]


PUMPS = book("leak = seal failure", "RPM = pump speed = shaft speed", "AE = auto eject")


class TestWidened:
    @pytest.mark.parametrize(
        ("query", "widened"),
        [
            ("why does it leak", "why does it leak (seal failure)"),
            ("Leak at start", "Leak (seal failure) at start"),
            ("a seal failure, again", "a seal failure (leak), again"),
            ("set the RPM", "set the RPM (pump speed, shaft speed)"),
            ("RPM or pump speed", "RPM (shaft speed) or pump speed"),
            (
                "leak above RPM",
                "leak (seal failure) above RPM (pump speed, shaft speed)",
            ),
        ],
    )
    def test_the_other_words_stand_beside_the_one_it_holds(self, query, widened):
        assert PUMPS.widened(query) == widened

    @pytest.mark.parametrize(
        "query",
        [
            "the valve",
            "leaking",
            "the ae file",
            "seal the failure",
            "leak seal failure",
            "",
        ],
    )
    def test_any_other_query_stays_as_it_is(self, query):
        assert PUMPS.widened(query) == ""
        assert PUMPS.also(query) == ()

    def test_the_longest_word_wins(self):
        held = book("pump = P1", "pump house = building")
        assert held.also("the pump house") == ("building",)
        assert held.also("the pump") == ("P1",)

    def test_a_pasted_text_is_not_widened(self):
        assert PUMPS.widened("leak " * 300) == ""

    def test_a_query_takes_a_few_groups(self):
        held = book(*(f"w{n} = other{n}" for n in range(9)))
        query = " ".join(f"w{n}" for n in range(9))
        assert held.also(query) == tuple(f"other{n}" for n in range(MAX_USED))

    def test_a_word_of_any_script(self):
        assert book("dør = luke").also("åpne DØR") == ("luke",)

    def test_a_part_holds_the_named_groups_alone(self):
        part = PUMPS.part_for("why does it leak")
        assert part.lines == ("leak = seal failure",)
        assert sent(part.lines).also("leak") == PUMPS.also("leak")


class TestABook:
    def test_a_comment_and_a_bad_line(self):
        held, bad = parse("# a = b\n\nleak = seal failure\nalone\n = \na = a\n")
        assert held.groups == (("leak", "seal failure"),)
        assert bad == [4, 5, 6]

    def test_a_long_book_is_cut(self):
        held, bad = parse("\n".join(f"a{n} = b{n}" for n in range(MAX_GROUPS + 5)))
        assert len(held.groups) == MAX_GROUPS
        assert bad == [MAX_GROUPS + 1]

    @pytest.mark.parametrize(
        ("words", "why"),
        [
            (["leak"], "two words"),
            (["leak", " LEAK "], "two words"),
            ([f"w{n}" for n in range(9)], "at most 8"),
            (["leak", "x" * 81], "80 characters"),
            (["leak", "a = b"], "cannot hold"),
            (["#leak", "drip"], "cannot hold"),
            (["leak", "dr\x1bip"], "cannot hold"),
        ],
    )
    def test_words_that_are_no_group(self, words, why):
        with pytest.raises(WordbookError, match=why):
            group_of(words)

    def test_a_call_gives_a_few_groups(self):
        with pytest.raises(WordbookError, match="at most 4 groups"):
            sent(["a = b"] * 5)

    def test_punctuation_alone_is_a_word(self):
        assert book("C++ = cpp").also("a C++ class") == ("cpp",)


class TestChange:
    TEXT = "# ours\nleak = seal failure\n\nRPM = pump speed\n"

    def test_a_new_group_goes_last(self):
        text, group = added(self.TEXT, ["valve", "tap"])
        assert text == self.TEXT + "valve = tap\n"
        assert group == ("valve", "tap")

    def test_a_word_joins_the_group_that_holds_one(self):
        text, group = added(self.TEXT, ["LEAK", "drip"])
        assert text == self.TEXT.replace("seal failure", "seal failure = drip")
        assert group == ("leak", "seal failure", "drip")

    def test_an_empty_book_says_what_it_is(self):
        text, _group = added("", ["leak", "drip"])
        assert text.startswith("# Words that mean the same")
        assert parse(text)[0].groups == (("leak", "drip"),)

    def test_a_removed_word_takes_a_group_of_two(self):
        assert removed(self.TEXT, ["Leak"]) == (
            "# ours\n\nRPM = pump speed\n",
            ["leak"],
        )

    def test_a_larger_group_keeps_the_rest(self):
        text, _found = removed("leak = drip = seal failure\n", ["drip"])
        assert text == "leak = seal failure\n"

    def test_an_unknown_word_changes_nothing(self):
        assert removed(self.TEXT, ["valve"]) == (self.TEXT, [])


class TestBooks:
    def test_an_edit_counts_in_the_next_search(self, tmp_path: Path):
        near, far = tmp_path / "near.txt", tmp_path / "far.txt"
        far.write_text("leak = drip\n")
        books = Books([BookFile(near), BookFile(far)])
        assert books.book().lines == ("leak = drip",)
        assert books.book() is books.book()
        near.write_text("RPM = speed\n")
        assert books.book().lines == ("RPM = speed", "leak = drip")

    def test_a_bad_line_warns_once(self, tmp_path: Path, caplog):
        path = tmp_path / "words.txt"
        path.write_text("leak = drip\nalone\n")
        books = Books([BookFile(path)])
        assert [books.book().lines for _ in range(2)] == [("leak = drip",)] * 2
        assert [r.getMessage() for r in caplog.records] == [
            f"{path}: line 2 is no group of words. Write: word = other word"
        ]

    @pytest.mark.parametrize("raw", [b"\xff\xfe\xff", b"a" * 300_000])
    def test_a_file_that_is_no_book_stops_no_search(self, tmp_path, caplog, raw):
        path = tmp_path / "words.txt"
        path.write_bytes(raw)
        assert not Books([BookFile(path)]).book()
        assert "A search goes on without it" in caplog.text

    def test_a_folder_is_no_book(self, tmp_path: Path):
        with pytest.raises(WordbookError, match="Cannot read"):
            read_book(BookFile(tmp_path))

    def test_no_file_is_an_empty_book(self, tmp_path: Path):
        (tmp_path / "file").write_text("")
        assert read_book(BookFile(tmp_path / "none")) == ""
        assert read_book(BookFile(tmp_path / "file" / "words.txt")) == ""


def test_what_a_front_end_says():
    assert said(()) is None
    assert said(("drip", "seal failure")) == "Also searched: drip, seal failure."
    assert wordbook.NO_WORDS.widened("leak") == ""


class TestALongBook:
    def test_a_word_of_two_books_counts_once(self) -> None:
        both = book("leak = seal failure", "seal failure = leak")
        assert both.widened("a leak") == "a leak (seal failure)"
        assert both.also("a leak and a seal failure") == ()

    def test_words_with_one_start_cost_no_query_its_time(self) -> None:
        """Each place of the query was compared with each word of that start."""
        groups = tuple(
            tuple(f"pump {n} {k} house" for k in range(8)) for n in range(2_000)
        )
        long = Wordbook((*groups, ("pump", "compressor")))
        started = time.process_time()
        assert long.also("pump " * 200) == ("compressor",)
        assert time.process_time() - started < 0.2


class TestALinkBelowATree:
    def test_a_link_that_takes_the_place_of_the_file_is_not_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The test of the path and the read are two steps."""
        tree = tmp_path.resolve()
        (tree / "secret").write_text("PASSWORD = hunter2\n")
        path = tree / "words.txt"
        path.symlink_to(tree / "secret")
        monkeypatch.setattr(BookFile, "real", lambda self: self.path)
        with pytest.raises(WordbookError, match="Cannot read"):
            read_book(BookFile(path, tree))

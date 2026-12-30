"""Test a wiki that lists its pages, and does not give their texts.

A run of the index reads thousands of pages. A wiki that gives none of them
must not get a request for each one, in each refresh.
"""

import logging
from collections.abc import Callable
from typing import Any

import pytest

from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence import source as source_module
from ish.adapters.file_source.confluence._pages import stamp_of
from ish.adapters.file_source.confluence.source import ConfluenceSource
from ish.application.ports.file_source import FileSourceError
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    SITE,
    SPACE,
    TREE,
    Answer,
    FakeWiki,
    refusal,
)
from tests.unit.adapters.file_source.confluence.test_batches import (
    FIRST,
    batch,
    path,
    prepared,
    read,
    text,
)
from tests.unit.adapters.file_source.confluence.test_listing import opened

NUMBERS = range(FIRST, FIRST + 60)
LAST = NUMBERS[-1]


@pytest.fixture(autouse=True)
def any_page(monkeypatch) -> list[int]:
    """Return a list of the places that ish takes a page of any place from.

    With an empty list, take the last page.
    """
    places: list[int] = []

    def take(pages: list[str], count: int) -> list[str]:
        place = places.pop(0) if places else len(pages) - 1
        return pages[place : place + count]

    monkeypatch.setattr(source_module, "sample", take)
    return places


@pytest.fixture()
def wiki() -> FakeWiki:
    """Sixty pages below a root."""
    made = FakeWiki()
    made.add(12345, "Handbook")
    for number in NUMBERS:
        made.add(number, f"Page {number}", f"<p>Text {number}.</p>", parent=12345)
    return made


def texts(answer: Answer, *numbers: int) -> Callable[[str], Answer]:
    """Give *answer* to each request for the text of one of *numbers*, or of any."""

    def instead(words: str) -> Answer:
        kind, *named = words.split()
        asked = kind in ("batch", "page") and "bare" not in named
        wanted = not numbers or any(str(number) in named for number in numbers)
        return answer if asked and wanted else None

    return instead


def fails(source: ConfluenceSource, *numbers: int, **stamps: Any) -> list[OSError]:
    """Read each page, and return the error of each."""
    errors = []
    for number in numbers:
        with pytest.raises(OSError) as caught:
            source.read(path(number), stamps.get("stamp", lambda n: None)(number))
        errors.append(caught.value)
    return errors


def indexed(number: int) -> Any:
    """Return the stamp that an index holds of page *number*."""
    return stamp_of(str(number), 1)


class TestARunThatGetsNoText:
    """Verify it stops as soon as ish knows that no page has a text."""

    @pytest.mark.parametrize(
        "answer", [refusal(500), refusal(403), refusal(404), refusal(400), b"{}", b"<"]
    )
    def test_two_other_pages_tell(self, wiki, answer, caplog) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(answer)
        with caplog.at_level(logging.WARNING, logger=source_module.__name__):
            first, *later = fails(source, *NUMBERS)
        assert wiki.asked == [
            batch(*NUMBERS[:25]),
            f"page {FIRST}",
            "page 12345",
            f"page {LAST}",
        ]
        assert not isinstance(first, SourceTimeout)
        assert all(isinstance(each, SourceTimeout) for each in later)
        (record,) = caplog.records
        assert record.getMessage().startswith(
            f"{SITE} lists its pages, and gives the text of none. The last error: "
        )
        assert f"no more of the other files of {TREE}" in record.getMessage()

    @pytest.mark.parametrize("code", [429, 502, 503])
    def test_a_wiki_that_is_busy_is_asked_once(self, wiki, code) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(refusal(code))
        assert all(isinstance(each, SourceTimeout) for each in fails(source, *NUMBERS))
        assert wiki.asked == [batch(*NUMBERS[:25])]

    @pytest.mark.parametrize(
        ("answer", "said"),
        [
            (refusal(401), f"{SITE} refused the token that git keeps for it."),
            (
                refusal(302, Location="https://login.example.com/x"),
                f"{SITE} redirects ish to https://login.example.com.",
            ),
        ],
    )
    def test_a_token_that_the_wiki_refuses_is_sent_once(
        self, wiki, answer, said, caplog
    ) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(answer)
        with caplog.at_level(logging.WARNING, logger=source_module.__name__):
            first, *later = fails(source, *NUMBERS)
        assert wiki.asked == [batch(*NUMBERS[:25])]
        assert str(first).startswith(said)
        assert str(first).endswith("unset TOKEN")
        assert {str(each) for each in later} == {str(first)}
        # The next words of a warning would be a part of the command.
        (record,) = caplog.records
        assert "TOKEN" not in record.getMessage()

    def test_the_next_run_asks_again(self, wiki) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(refusal(500))
        fails(source, *NUMBERS)
        wiki.instead = lambda words: None
        source.prepare([path(number) for number in NUMBERS])
        read(source, *NUMBERS)


class TestAPageThatFailsBesideOthers:
    """Verify it stops no other page."""

    def test_one_other_text_is_enough(self, wiki) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(refusal(500), FIRST)
        fails(source, FIRST)
        read(source, *NUMBERS[1:])
        assert wiki.asked == [
            batch(*NUMBERS[:25]),
            f"page {FIRST}",
            "page 12345",
            *(f"page {number}" for number in NUMBERS[1:25]),
            batch(*NUMBERS[25:50]),
            batch(*NUMBERS[50:]),
        ]

    def test_the_first_page_of_the_list_can_be_one_too(self, wiki) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(refusal(500), FIRST, 12345)
        fails(source, FIRST)
        assert wiki.asked[1:] == [f"page {FIRST}", "page 12345", f"page {LAST}"]
        read(source, *NUMBERS[1:])

    def test_three_pages_do_not_stop_each_run(self, wiki, any_page) -> None:
        """The first page has no text either, and nor has one of any place."""
        any_page += [len(NUMBERS) - 2, 1]
        wiki.instead = texts(refusal(500), FIRST, 12345, LAST)
        source = prepared(wiki, FIRST)
        fails(source, FIRST)
        with pytest.raises(SourceTimeout, match="gives the text of none"):
            source.read(path(NUMBERS[1]))
        source.prepare([path(FIRST), path(NUMBERS[1])])
        fails(source, FIRST)
        assert wiki.asked[-2:] == ["page 12345", f"page {NUMBERS[2]}"]
        read(source, NUMBERS[1])

    def test_a_text_before_it_is_enough(self, wiki) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(refusal(500), 20030)
        read(source, *NUMBERS[:30])
        fails(source, 20030)
        read(source, *NUMBERS[31:])
        assert wiki.count("page 12345") == 0

    def test_a_wiki_that_stops_in_the_middle(self, wiki) -> None:
        """Ten pages with no text between them make ish look again."""
        source = prepared(wiki, *NUMBERS)
        read(source, *NUMBERS[:25])
        wiki.asked.clear()
        wiki.instead = texts(refusal(500))
        fails(source, *NUMBERS[25:])
        assert wiki.asked == [
            batch(*NUMBERS[25:50]),
            *(f"page {number}" for number in NUMBERS[25 : 25 + limits.BAD]),
            "page 12345",
            f"page {LAST}",
        ]

    def test_a_tree_of_one_page(self) -> None:
        """No other page can tell, so the run ends."""
        wiki = FakeWiki()
        wiki.add(12345, "Handbook")
        source = opened(wiki)
        source.listing()
        wiki.instead = texts(refusal(500))
        for _ in range(2):
            with pytest.raises(FileSourceError, match="500"):
                source.read("Handbook (12345).md")
        assert wiki.asked == ["search 0", "page 12345"]


LATE = [TimeoutError("late"), refusal(504)]


class TestASlowPage:
    """Verify a page whose text comes too late stops no other page.

    A batch with it is late too, so its other pages are read alone.
    """

    @pytest.mark.parametrize("answer", LATE)
    def test_the_other_pages_of_its_batch(self, wiki, answer) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(answer, 20010)
        read(source, *NUMBERS[:10])
        (error,) = fails(source, 20010)
        assert isinstance(error, TimeoutError)
        assert not isinstance(error, SourceTimeout)
        read(source, *NUMBERS[11:])
        assert wiki.asked == [
            batch(*NUMBERS[:25]),
            "page 12345 bare",
            *(f"page {number}" for number in NUMBERS[:11]),
            "page 12345 bare",
            *(f"page {number}" for number in NUMBERS[11:25]),
            batch(*NUMBERS[25:50]),
            batch(*NUMBERS[50:]),
        ]

    def test_it_can_be_the_first_one(self, wiki) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(TimeoutError("late"), FIRST)
        fails(source, FIRST)
        read(source, *NUMBERS[1:])

    def test_a_space_has_a_small_question_too(self, wiki) -> None:
        source = opened(wiki, SPACE)
        paths = list(source.listing())
        source.prepare(paths)
        wiki.instead = texts(TimeoutError("late"), FIRST)
        for name in paths:
            if str(FIRST) not in name:
                source.read(name)
        assert wiki.asked[2] == "space DEMO"

    def test_any_answer_to_the_small_question_is_a_sign_of_life(self, wiki) -> None:
        def answer(words: str) -> Answer:
            return refusal(500) if "bare" in words else late(words)

        late = texts(TimeoutError("late"), 20010)
        source = prepared(wiki, *NUMBERS)
        wiki.instead = answer
        read(source, *NUMBERS[:10], *NUMBERS[11:])

    @pytest.mark.parametrize("answer", LATE)
    def test_a_wiki_that_is_silent_ends_the_run(self, wiki, answer) -> None:
        source = prepared(wiki, *NUMBERS)
        wiki.instead = lambda words: answer
        assert all(isinstance(each, SourceTimeout) for each in fails(source, *NUMBERS))
        assert wiki.asked == [batch(*NUMBERS[:25]), "page 12345 bare"]

    def test_three_late_answers_end_the_run(self, wiki) -> None:
        """Each one holds the run for minutes, and the next run goes on."""
        source = prepared(wiki, *NUMBERS)
        wiki.instead = texts(TimeoutError("late"), 20010, 20030)
        read(source, *NUMBERS[:10])
        fails(source, 20010)
        read(source, *NUMBERS[11:25])
        assert all(
            isinstance(each, SourceTimeout) for each in fails(source, *NUMBERS[25:])
        )
        assert wiki.asked[-1] == batch(*NUMBERS[25:50])
        assert wiki.count("page 12345 bare") == limits.LATE - 1
        source.prepare([path(number) for number in NUMBERS[25:]])
        read(source, *NUMBERS[25:30], *NUMBERS[31:])


class TestASearchThatGetsNoText:
    """Verify a person who searches waits for few requests."""

    def test_a_token_that_the_wiki_refuses_is_sent_once(self, wiki) -> None:
        source = opened(wiki)
        wiki.instead = lambda words: refusal(401)
        stamps = {path(number): indexed(number) for number in NUMBERS}
        source.prefetch(list(stamps), stamps)
        fails(source, *NUMBERS, stamp=indexed)
        assert wiki.asked == [batch(*NUMBERS[:25])]

    def test_ten_pages_tell(self, wiki) -> None:
        source = opened(wiki)
        wiki.instead = lambda words: refusal(500)
        fails(source, *NUMBERS, stamp=indexed)
        assert wiki.asked == [f"page {number}" for number in NUMBERS[: limits.BAD]]

    def test_one_page_again_and_again_does_not_tell(self, wiki) -> None:
        """A client of a server over HTTP chooses the pages."""
        source = opened(wiki)
        wiki.remove(FIRST)
        fails(source, *[FIRST] * 30, stamp=indexed)
        assert source.read(path(LAST), indexed(LAST)) == text(LAST)

    def test_a_path_with_no_page_does_not_tell(self, wiki) -> None:
        source = opened(wiki)
        fails(source, *range(30000, 30030))
        assert source.read(path(LAST)) == text(LAST)

    def test_a_text_between_them_starts_the_count_again(self, wiki) -> None:
        source = opened(wiki)
        for number in NUMBERS[: limits.BAD - 1]:
            wiki.remove(number)
        for _ in range(3):
            fails(source, *NUMBERS[: limits.BAD - 1], stamp=indexed)
            source._kept.clear()
            source.read(path(LAST), indexed(LAST))

"""Test the reads of several pages in one request."""

import json
from typing import Any

import pytest

from ish.adapters import _http
from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.confluence import ConfluenceSource
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._pages import stamp_of
from ish.application.ports.file_source import FileSourceError
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    SITE,
    TREE,
    FakeWiki,
    refusal,
)
from tests.unit.adapters.file_source.confluence.test_listing import opened
from tests.unit.adapters.file_source.mutations import mutations

FIRST = 20000


@pytest.fixture()
def wiki() -> FakeWiki:
    """Sixty pages below a root."""
    made = FakeWiki()
    made.add(12345, "Handbook")
    for number in range(FIRST, FIRST + 60):
        made.add(number, f"Page {number}", f"<p>Text {number}.</p>", parent=12345)
    return made


def path(number: int) -> str:
    return f"Page {number} ({number}).md"


def text(number: int) -> bytes:
    return f"# Page {number}\n\nText {number}.\n".encode()


def batch(*numbers: int) -> str:
    """Return the words of a request for *numbers*."""
    return " ".join(["batch", *map(str, numbers)])


def prepared(wiki: FakeWiki, *numbers: int, **options) -> ConfluenceSource:
    """Return a source that listed the tree, and whose next reads are *numbers*."""
    source = opened(wiki, **options)
    source.listing()
    source.prepare([path(number) for number in numbers])
    wiki.asked.clear()
    return source


def read(source: ConfluenceSource, *numbers: int) -> None:
    """Read each page, and make sure of its text."""
    for number in numbers:
        assert source.read(path(number)) == text(number)


class TestARun:
    """Verify an index run reads its pages in few requests."""

    def test_each_request_reads_25_pages(self, wiki) -> None:
        numbers = range(FIRST, FIRST + 60)
        source = prepared(wiki, *numbers)
        read(source, *numbers)
        assert wiki.asked == [
            batch(*numbers[:25]),
            batch(*numbers[25:50]),
            batch(*numbers[50:]),
        ]
        assert limits.BATCH == 25

    def test_it_asks_for_the_text_and_the_version(self, wiki) -> None:
        read(prepared(wiki, FIRST, FIRST + 1), FIRST)
        address = wiki.requests[-1].full_url
        assert "cql=id%20in%20%2820000%2C%2020001%29" in address
        assert "expand=version%2Cbody.storage" in address
        assert "limit=25" in address

    def test_one_page_is_one_request_for_that_page(self, wiki) -> None:
        read(prepared(wiki, FIRST), FIRST)
        assert wiki.asked == [f"page {FIRST}"]

    def test_the_last_page_of_a_run_is_read_alone(self, wiki) -> None:
        numbers = range(FIRST, FIRST + 26)
        read(prepared(wiki, *numbers), *numbers)
        assert wiki.asked == [batch(*numbers[:25]), f"page {numbers[25]}"]

    def test_a_page_that_no_run_named_is_read_alone(self, wiki) -> None:
        source = prepared(wiki, FIRST, FIRST + 1)
        read(source, FIRST + 9)
        assert wiki.asked == [f"page {FIRST + 9}"]

    def test_a_batch_leaves_out_the_pages_that_ish_has(self, wiki) -> None:
        source = prepared(wiki, *range(FIRST, FIRST + 4))
        read(source, FIRST + 3)
        read(source, FIRST + 1)
        assert wiki.asked == [
            f"page {FIRST + 3}",
            batch(FIRST + 1, FIRST + 2),
        ]

    def test_the_stamps_name_the_versions(self, wiki) -> None:
        """A preview reads what the index holds, with no listing."""
        source = opened(wiki)
        numbers = range(FIRST, FIRST + 3)
        stamps = {path(n): stamp_of(str(n), 1) for n in numbers}
        source.prepare(list(stamps), stamps)
        for number in numbers:
            assert source.read(path(number), stamps[path(number)]) == text(number)
        assert wiki.asked == [batch(*numbers)]

    def test_a_path_with_no_version_is_in_no_batch(self, wiki) -> None:
        """Such a read has to make sure that the page is in the tree."""
        source = opened(wiki)
        source.prepare([path(FIRST), path(FIRST + 1)])
        source.prefetch([path(FIRST), path(FIRST + 1)])
        read(source, FIRST)
        assert wiki.asked == [f"page {FIRST}"]


class TestAPageThatABatchDoesNotGive:
    """Verify such a page is read alone, once."""

    def test_a_page_that_is_missing(self, wiki) -> None:
        numbers = range(FIRST, FIRST + 4)
        source = prepared(wiki, *numbers)
        wiki.lost.update({FIRST, FIRST + 2})
        read(source, *numbers)
        assert wiki.asked == [
            batch(*numbers),
            f"page {FIRST}",
            f"page {FIRST + 2}",
        ]

    def test_a_page_that_is_gone(self, wiki) -> None:
        source = prepared(wiki, FIRST, FIRST + 1)
        wiki.remove(FIRST)
        with pytest.raises(FileNotFoundError):
            source.read(path(FIRST))
        read(source, FIRST + 1)
        assert wiki.asked == [batch(FIRST, FIRST + 1), f"page {FIRST}"]

    def test_a_page_of_another_version(self, wiki) -> None:
        """Somebody saved it after the listing. The index holds the old stamp."""
        source = prepared(wiki, FIRST, FIRST + 1, FIRST + 2)
        wiki.edit(FIRST + 1, "<p>New.</p>")
        read(source, FIRST, FIRST + 1, FIRST + 2)
        assert wiki.asked == [
            batch(FIRST, FIRST + 1, FIRST + 2),
            f"page {FIRST + 1}",
            f"page {FIRST + 1} version 1",
        ]

    @pytest.mark.parametrize("name", ["id", "version", "body", "title"])
    def test_a_damaged_page(self, wiki, name) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            if words.startswith("batch"):
                answer["results"][1][name] = 7

        source = prepared(wiki, FIRST, FIRST + 1, FIRST + 2)
        wiki.change = change
        read(source, FIRST, FIRST + 1, FIRST + 2)
        assert wiki.asked[1:] == [f"page {FIRST + 1}"]

    def test_a_page_that_nobody_asked_for(self, wiki) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            if words.startswith("batch"):
                answer["results"][0]["id"] = "99"

        source = prepared(wiki, FIRST, FIRST + 1)
        wiki.change = change
        read(source, FIRST, FIRST + 1)
        assert wiki.asked[1:] == [f"page {FIRST}"]
        assert ("99", 1) not in source._kept


class TestABatchThatFails:
    """Verify its pages are read alone, and the next batch is tried."""

    def failing(self, wiki: FakeWiki, answer: Exception | bytes) -> None:
        first = batch(*range(FIRST, FIRST + 25))
        wiki.instead = lambda words: answer if words == first else None

    @pytest.mark.parametrize(
        "answer", [refusal(500), refusal(403), refusal(404), b"{}", b"<html>"]
    )
    def test_any_failure(self, wiki, answer) -> None:
        numbers = range(FIRST, FIRST + 50)
        source = prepared(wiki, *numbers)
        self.failing(wiki, answer)
        read(source, *numbers)
        assert wiki.asked == [
            batch(*numbers[:25]),
            *(f"page {number}" for number in numbers[:25]),
            batch(*numbers[25:]),
        ]

    def test_one_page_that_is_too_large(self, wiki) -> None:
        """A batch with it would fail again for each page before it."""
        big = str(FIRST + 3)

        def answer(words: str) -> Exception | None:
            large = words.startswith("batch") or words == f"page {big}"
            return _http.TooLarge(1) if large and big in words.split() else None

        numbers = range(FIRST, FIRST + 30)
        source = prepared(wiki, *numbers)
        wiki.instead = answer
        read(source, *numbers[:3])
        assert b"is larger than 64 MB" in source.read(path(FIRST + 3))
        read(source, *numbers[4:])
        assert wiki.count("batch") == 2
        assert wiki.count("page") == 26

    def test_a_wiki_that_takes_no_batch_is_asked_once(self, wiki) -> None:
        numbers = range(FIRST, FIRST + 60)
        source = prepared(wiki, *numbers)
        wiki.instead = lambda words: refusal(400) if "batch" in words else None
        read(source, *numbers)
        source.prepare([path(number) for number in numbers])
        source.prefetch([path(number) for number in numbers])
        assert wiki.count("batch") == 1
        assert wiki.count("page") == 60

    def test_a_new_run_tries_the_batch_again(self, wiki) -> None:
        numbers = range(FIRST, FIRST + 3)
        source = prepared(wiki, *numbers)
        wiki.instead = lambda words: refusal(500) if "batch" in words else None
        read(source, FIRST)
        wiki.instead = lambda words: None
        source.prepare([path(number) for number in numbers])
        read(source, FIRST + 1)
        assert wiki.asked[-1] == batch(FIRST + 1, FIRST + 2)

    @pytest.mark.parametrize("answer", [TimeoutError("late"), refusal(429)])
    def test_a_silent_wiki_gets_no_second_request(self, wiki, answer) -> None:
        source = prepared(wiki, FIRST, FIRST + 1, FIRST + 2)
        wiki.instead = lambda words: answer
        for number in range(FIRST, FIRST + 3):
            with pytest.raises(SourceTimeout):
                source.read(path(number))
        assert wiki.asked == [batch(FIRST, FIRST + 1, FIRST + 2)]


class TestThePrefetch:
    """Verify the pages of a question come before the reads."""

    def stamps(self, *numbers: int) -> dict[str, Any]:
        return {path(number): stamp_of(str(number), 1) for number in numbers}

    def test_the_reads_after_it_ask_nothing(self, wiki) -> None:
        stamps = self.stamps(*range(FIRST, FIRST + 30))
        source = opened(wiki)
        source.prefetch([*stamps, "Notes.md"], stamps)
        numbers = range(FIRST, FIRST + 30)
        assert wiki.asked == [batch(*numbers[:25]), batch(*numbers[25:])]
        for name, stamp in stamps.items():
            source.read(name, stamp)
        assert len(wiki.asked) == 2

    def test_it_uses_the_listing_with_no_stamp(self, wiki) -> None:
        source = opened(wiki)
        source.listing()
        source.prefetch([path(FIRST), path(FIRST + 1)])
        assert wiki.asked[1:] == [batch(FIRST, FIRST + 1)]

    def test_one_page_waits_for_its_read(self, wiki) -> None:
        source = opened(wiki)
        source.prefetch([path(FIRST)], self.stamps(FIRST))
        assert wiki.asked == []

    def test_a_page_that_ish_has_is_not_asked_for(self, wiki) -> None:
        stamps = self.stamps(FIRST, FIRST + 1, FIRST + 2)
        source = opened(wiki)
        source.read(path(FIRST), stamps[path(FIRST)])
        source.prefetch(list(stamps), stamps)
        assert wiki.asked == [f"page {FIRST}", batch(FIRST + 1, FIRST + 2)]

    def test_a_failed_batch_leaves_the_next_one(self, wiki) -> None:
        stamps = self.stamps(*range(FIRST, FIRST + 50))
        source = opened(wiki)
        wiki.instead = lambda words: refusal(500) if str(FIRST) in words else None
        source.prefetch(list(stamps), stamps)
        assert wiki.count("batch") == 2
        assert wiki.count("page") == 0

    def test_it_raises_no_error(self, wiki) -> None:
        stamps = self.stamps(*range(FIRST, FIRST + 50))
        wiki.instead = lambda words: TimeoutError("late")
        source = opened(wiki)
        source.prefetch(list(stamps), stamps)
        assert wiki.count("batch") == 1
        with pytest.raises(SourceTimeout):
            source.read(path(FIRST), stamps[path(FIRST)])
        wrong = opened(wiki, TREE.replace("https", "http"))
        wrong.prefetch(list(stamps), stamps)
        assert len(wiki.asked) == 1

    def test_it_stops_when_the_memory_is_full(self, wiki, monkeypatch) -> None:
        """A later batch would drive out the texts of the first one."""
        monkeypatch.setattr(limits, "KEPT_BYTES", 30 * len(text(FIRST)))
        stamps = self.stamps(*range(FIRST, FIRST + 60))
        source = opened(wiki)
        source.prefetch(list(stamps), stamps)
        assert wiki.count("batch") == 2
        for name in list(stamps)[:30]:
            source.read(name, stamps[name])
        assert wiki.count("page") == 0


class TestTheMemory:
    """Verify the texts of one batch stay within the bound."""

    def test_a_batch_that_is_larger_than_the_memory(self, wiki, monkeypatch) -> None:
        """Its last pages are read alone, not in one batch after another."""
        monkeypatch.setattr(limits, "KEPT_BYTES", 10 * len(text(FIRST)))
        numbers = range(FIRST, FIRST + 25)
        source = prepared(wiki, *numbers)
        read(source, *numbers)
        assert wiki.asked == [
            batch(*numbers),
            *(f"page {number}" for number in numbers[10:]),
        ]
        assert source._held == sum(map(len, source._kept.values()))
        assert source._held <= limits.KEPT_BYTES

    def test_a_first_page_that_is_larger_than_the_memory(
        self, wiki, monkeypatch
    ) -> None:
        monkeypatch.setattr(limits, "KEPT_BYTES", 5)
        source = prepared(wiki, FIRST, FIRST + 1)
        read(source, FIRST)
        assert wiki.asked == [batch(FIRST, FIRST + 1)]
        assert source._held == 0


def damaged_batches(wiki: FakeWiki, count: int) -> list[bytes]:
    whole = opened(wiki)._wiki.get(
        "content/search",
        cql=f"id in ({FIRST}, {FIRST + 1})",
        expand="version,body.storage",
        limit=25,
    )
    return list(mutations(json.dumps(whole._fields).encode(), count))


def test_each_damage_gives_a_text_or_a_read_alone(wiki) -> None:
    """The page alone is not damaged, so each read gives a text."""
    alone = 0
    for damaged in damaged_batches(wiki, 1500):
        wiki.instead = lambda words, data=damaged: data if "batch" in words else None
        stamps = {path(n): stamp_of(str(n), 1) for n in (FIRST, FIRST + 1)}
        source = opened(wiki)
        source.prepare(list(stamps), stamps)
        wiki.asked.clear()
        for name, stamp in stamps.items():
            assert source.read(name, stamp).startswith(b"# ")
        alone += len(wiki.asked) - 1
    assert alone > 1500


def test_a_refused_token_says_so(wiki) -> None:
    source = prepared(wiki, FIRST, FIRST + 1)
    wiki.instead = lambda words: refusal(401)
    with pytest.raises(FileSourceError, match=f"{SITE} refused the token"):
        source.read(path(FIRST))

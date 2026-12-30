"""Test the whole listing of a tree of a wiki.

The index drops each page that a listing leaves out. So a listing names
every page, or it fails.
"""

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ish.adapters.file_source._requests import Answered, TooLarge
from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.confluence import ConfluenceSource, _listing
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._listing import WHOLE_SECONDS
from ish.adapters.file_source.confluence._paths import number_in
from ish.adapters.file_source.confluence._storage import CONVERTER
from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    HANDBOOK,
    SITE,
    SPACE,
    TREE,
    FakeWiki,
    WikiPage,
    handbook,
    keeps,
    refusal,
)
from tests.unit.adapters.file_source.mutations import mutations


def opened(wiki: FakeWiki, url: str = TREE, **options) -> ConfluenceSource:
    return ConfluenceSource(url, credentials=keeps, opener=wiki, **options)


@pytest.fixture()
def wiki() -> FakeWiki:
    return handbook()


def fails(wiki: FakeWiki, url: str = TREE, **options) -> str:
    """Return the text of the error of a listing."""
    with pytest.raises(FileSourceError) as caught:
        opened(wiki, url, **options).listing()
    return str(caught.value)


class TestATree:
    """Verify a listing names each page with a path and a stamp."""

    def test_the_root_and_each_page_below_it(self, wiki) -> None:
        assert set(opened(wiki).listing()) == HANDBOOK
        assert wiki.asked == ["search 0"]

    def test_a_space(self, wiki) -> None:
        wiki.pages["99"] = WikiPage("99", [("Other space", "")], space="OPS")
        top = "DEMO Home/"
        assert set(opened(wiki, SPACE).listing()) == {
            "DEMO Home (12000).md",
            f"{top}Other notes (12001).md",
            *(f"{top}Handbook/{path}" for path in HANDBOOK if "12345" not in path),
            f"{top}Handbook (12345).md",
        }

    def test_a_stamp_is_the_version_of_the_page(self, wiki) -> None:
        wiki.edit(12348, "<p>It resets the board.</p>")
        listed = opened(wiki).listing()
        assert listed["Watchdog (12348).md"] == FileStamp(2, CONVERTER, "12348.2")
        assert listed["Handbook (12345).md"] == FileStamp(1, CONVERTER, "12345.1")

    def test_a_new_title_of_a_parent_moves_the_pages_below_it(self, wiki) -> None:
        before = opened(wiki).listing()
        wiki.edit(12346, title="Set up")
        after = opened(wiki).listing()
        assert "Set up/Flash the board (12347).md" in after
        assert "Set up (12346).md" in after
        assert after.keys() - before.keys() == {
            "Set up/Flash the board (12347).md",
            "Set up (12346).md",
        }

    def test_the_parts_come_one_after_another(self, wiki) -> None:
        """The address of the next part is one that the server chose."""
        wiki.most = 3
        assert set(opened(wiki).listing()) == HANDBOOK
        assert wiki.asked == ["search 0", "search 3"]
        assert all(r.full_url.startswith(f"{SITE}/rest/") for r in wiki.requests)

    def test_a_new_listing_asks_the_wiki_again(self, wiki) -> None:
        source = opened(wiki)
        source.listing()
        wiki.remove(12346)
        assert set(source.listing()) == {
            "Handbook (12345).md",
            "Flash the board (12347).md",
            "Watchdog (12348).md",
        }


def moved(*totals: int) -> Callable[[str, dict[str, Any]], None]:
    """Return a change that gives each search the next of *totals*."""
    left = list(totals)

    def change(words: str, answer: dict[str, Any]) -> None:
        answer["totalSize"] = left.pop(0)

    return change


def skipped(*times: int) -> Callable[[str, dict[str, Any]], None]:
    """Return a change that leaves the last page out of the searches *times*."""
    asked = iter(range(9))

    def change(words: str, answer: dict[str, Any]) -> None:
        if next(asked) in times:
            answer["results"].pop()

    return change


def outside(*numbers: int) -> Callable[[str, dict[str, Any]], None]:
    """Return a change that puts the pages *numbers* of an answer beside the tree."""

    def change(words: str, answer: dict[str, Any]) -> None:
        for page in answer.get("results", [answer]):
            if int(page["id"]) in numbers and "ancestors" in page:
                page["ancestors"] = [{"id": "12000", "title": "DEMO Home"}]

    return change


class TestAShortListing:
    """Verify a listing that lacks a page never looks whole."""

    def test_a_page_that_one_listing_skips_is_in_the_next(self, wiki) -> None:
        wiki.change = skipped(0)
        assert set(opened(wiki).listing()) == HANDBOOK
        assert wiki.asked == ["search 0"] * 2

    def test_two_listings_that_differ_fail(self, wiki) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            answer["results"].pop(len(wiki.asked))

        wiki.change = change
        said = fails(wiki)
        assert said == (
            f"{SITE} listed 3 pages and counts 4. ish needs the whole list, so it "
            f"keeps the pages that the index has."
        )
        assert wiki.asked == ["search 0"] * 2

    def test_a_count_that_stays_wrong_is_the_way_of_the_server(self, wiki) -> None:
        """A wiki can count a page that it shows to nobody."""
        wiki.change = moved(5, 5)
        assert set(opened(wiki).listing()) == HANDBOOK
        assert wiki.asked == ["search 0"] * 2

    @pytest.mark.parametrize("more", [limits.HIDDEN, limits.HIDDEN + 1])
    def test_a_count_that_stays_far_off_gives_a_warning(
        self, wiki, caplog, more: int
    ) -> None:
        """The list can be short then, and nobody else says so."""
        wiki.change = moved(4 + more, 4 + more)
        with caplog.at_level(logging.INFO, logger=_listing.__name__):
            assert set(opened(wiki).listing()) == HANDBOOK
        (record,) = [each for each in caplog.records if each.name == _listing.__name__]
        assert record.getMessage() == (
            f"The search of {SITE} counts {4 + more} pages and gives 4, two times. "
            f"ish lists these 4. Either the token of git cannot read every page, or "
            f"the search is not whole."
        )
        far = more > limits.HIDDEN
        assert record.levelno == (logging.WARNING if far else logging.INFO)

    def test_a_count_that_moves_in_a_listing_asks_again(self, wiki) -> None:
        wiki.most = 3
        wiki.change = moved(4, 5, 4, 4)
        assert set(opened(wiki).listing()) == HANDBOOK
        assert wiki.asked == ["search 0", "search 3"] * 2

    @pytest.mark.parametrize("totals", [(4, 5, 4, 5), (5, 5, 6, 6), (4, 5, 5, 5)])
    def test_a_count_that_moves_again_fails(self, wiki, totals) -> None:
        wiki.most = 3
        wiki.change = moved(*totals)
        assert "ish needs the whole list" in fails(wiki)

    def test_an_answer_that_breaks_off_fails(self, wiki) -> None:
        wiki.most = 1
        wiki.instead = lambda words: b'{"results": [' if words == "search 2" else None
        assert fails(wiki) == f"{SITE} sent an answer that is not JSON"
        assert wiki.asked == ["search 0", "search 1", "search 2"]

    @pytest.mark.parametrize("name", ["results", "totalSize", "_links"])
    def test_an_answer_with_no_field_fails(self, wiki, name) -> None:
        wiki.change = lambda words, answer: answer.pop(name)
        assert fails(wiki).endswith(f"with no valid {name!r}")

    @pytest.mark.parametrize("name", ["id", "version", "ancestors"])
    def test_one_damaged_page_fails_the_listing(self, wiki, name) -> None:
        wiki.change = lambda words, answer: answer["results"][2].pop(name)
        assert fails(wiki).endswith(f"with no valid {name!r}")

    @pytest.mark.parametrize("kept", [0, 4])
    def test_a_part_with_no_new_page_ends_the_listing(self, wiki, kept) -> None:
        """A server that names a next part for ever holds the refresh."""

        def change(words: str, answer: dict[str, Any]) -> None:
            answer["_links"]["next"] = "/again"
            if words != "search 0":
                answer["results"] = first[:kept]
            first.extend(answer["results"])

        first: list[Any] = []
        wiki.change = change
        assert fails(wiki) == (
            f"{SITE} names a next part of its list, and sent no new page"
        )
        assert wiki.asked == ["search 0", "search 4"]

    def test_a_page_above_itself_fails(self, wiki) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            answer["results"][3]["ancestors"] = [{"id": "12345"}, {"id": "12348"}]

        wiki.change = change
        assert fails(wiki) == (
            f"{SITE} sent a list that ish cannot use: page 12348 has a page above "
            f"itself"
        )

    def test_a_page_that_is_not_below_the_root_is_left_out(self, wiki) -> None:
        """The search can give a page of the tree that it was in before."""
        wiki.most = 3
        wiki.change = outside(12348)
        assert set(opened(wiki).listing()) == HANDBOOK - {"Watchdog (12348).md"}
        assert wiki.asked == ["search 0", "search 3"]

    def test_more_pages_outside_the_tree_than_in_it_fail(self, wiki) -> None:
        """An answer with no page above any other one would empty the index."""
        for number in range(20000, 20005):
            wiki.add(number, f"Page {number}", parent=12345)
        wiki.change = outside(*range(20000, 20004))
        assert len(opened(wiki).listing()) == 5
        wiki.change = outside(*range(20000, 20005))
        assert fails(wiki) == (
            f"The search of {SITE} gives more pages that are not below page 12345 than "
            f"pages that are. ish keeps the pages that its own index has."
        )

    def test_an_answer_with_no_page_above_any_other_one_fails(self, wiki) -> None:
        wiki.change = lambda words, answer: [
            page.update(ancestors=[]) for page in answer["results"]
        ]
        assert "more pages that are not below page 12345" in fails(wiki)

    @pytest.mark.parametrize("code", [400, 403, 404, 500])
    def test_a_refusal_of_the_search_fails(self, wiki, code) -> None:
        wiki.instead = lambda words: refusal(code)
        with pytest.raises(Answered, match=f"content/search answered {code}"):
            opened(wiki).listing()

    def test_a_silent_wiki_gets_no_second_request(self, wiki) -> None:
        wiki.instead = lambda words: TimeoutError("late")
        source = opened(wiki)
        for _ in range(2):
            with pytest.raises(SourceTimeout, match="late"):
                source.listing()
        assert wiki.asked == ["search 0"]


class TestAnEmptyListing:
    """The search says 200 and a count of 0 for a page that does not exist."""

    @pytest.mark.parametrize("code", [403, 404])
    def test_a_root_that_is_gone_fails(self, wiki, code) -> None:
        wiki.pages.clear()
        wiki.instead = lambda words: refusal(code) if "page" in words else None
        assert fails(wiki) == (
            f"{SITE} has no page 12345 that the token of git can read. Look at the "
            f"number in the url, and at the rights of the token."
        )
        assert wiki.asked == ["search 0", "page 12345 bare"]

    def test_a_failure_of_the_question_is_no_answer(self, wiki) -> None:
        wiki.pages.clear()
        wiki.instead = lambda words: refusal(500) if "page" in words else None
        assert "answered 500" in fails(wiki)

    @pytest.mark.parametrize("left", [0, 1])
    def test_a_search_that_leaves_out_the_root_fails(self, wiki, left) -> None:
        """A search index that the wiki builds again finds few pages, or none."""

        def change(words: str, answer: dict[str, Any]) -> None:
            if words == "search 0":
                answer["results"] = answer["results"][1 : 1 + left]
                answer["totalSize"] = left

        wiki.change = change
        assert fails(wiki) == (
            f"The search of {SITE} does not find page 12345, which is there. Its "
            f"index is not whole, so ish keeps the pages that its own index has."
        )

    def test_a_space_with_no_page_is_empty(self, wiki) -> None:
        wiki.pages.clear()
        assert opened(wiki, SPACE).listing() == {}
        assert wiki.asked == ["search 0", "space DEMO"]

    def test_a_space_that_is_not_there_fails(self, wiki) -> None:
        said = fails(wiki, f"{SITE}/spaces/~jo.doe")
        assert said.startswith(f"{SITE} has no space ~jo.doe that the token of git")
        assert wiki.asked == ["search 0", "space ~jo.doe"]

    def test_a_search_that_finds_no_page_of_a_space_fails(self, wiki) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            if words == "search 0":
                answer.update(results=[], totalSize=0)

        wiki.change = change
        assert "does not find the pages of the space DEMO" in fails(wiki, SPACE)


class TestTheLimits:
    """Verify each limit of a listing fails it, and names itself."""

    def test_the_time(self, wiki) -> None:
        wiki.most = 1
        times = iter([0.0, 0.0, limits.LISTING_SECONDS, limits.LISTING_SECONDS + 1])
        said = fails(wiki, clock=lambda: next(times))
        assert (
            said == f"The list of {SITE} took more than 2 hours, the most it may take"
        )
        assert wiki.asked == ["search 0", "search 1"]

    def test_the_pages(self, wiki, monkeypatch) -> None:
        monkeypatch.setattr(limits, "PAGES", 3)
        with pytest.raises(TooLarge, match="more than 3 pages, the most that ish"):
            opened(wiki).listing()

    def test_the_paths(self, wiki, monkeypatch) -> None:
        monkeypatch.setattr(limits, "PATH_BYTES", 2**18)
        for number in range(400, 800):
            wiki.add(number, "\U0001f680" * 200, parent=12346)
        with pytest.raises(TooLarge, match=r"paths take more than 0\.25 MB, the most"):
            opened(wiki).listing()


class TestDamagedAnswers:
    """Verify a damaged answer loses no page, or gives an error of the source."""

    def test_each_damage(self, wiki, tmp_path: Path) -> None:
        whole = opened(wiki)._wiki.get(
            "content/search",
            cql="(ancestor = 12345 or id = 12345) and type = page",
            expand="version,ancestors",
            limit=200,
        )
        numbers = {number_in(path) for path in HANDBOOK}
        now, fails_with = [0.0], 0
        for damaged in mutations(json.dumps(whole._fields).encode(), 1500):
            source = opened(wiki, now=lambda: now[0])
            source.keep_in(tmp_path)
            wiki.instead = lambda words: None
            now[0] += WHOLE_SECONDS
            source.listing()
            now[0] += WHOLE_SECONDS
            # The first answer is damaged, and so is the one of the second try.
            wiki.instead = lambda words, data=damaged: (
                data if "search" in words else None
            )
            try:
                listed = source.listing()
            except FileSourceError:
                fails_with += 1
            else:
                assert numbers <= {number_in(path) for path in listed}
        assert fails_with > 1000

"""Test that no page leaves the list before the wiki itself says so.

The search of a wiki reads an index of its own. While the wiki builds that
index again, the search finds few pages, and its count agrees with them. The
index of ish would then drop the others.
"""

import json
from itertools import pairwise
from pathlib import Path

import pytest

from ish.adapters.file_source._silence import SourceTimeout
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._listing import (
    AGAIN_SECONDS,
    QUIET_SECONDS,
    WHOLE_SECONDS,
)
from ish.application.ports.file_source import FileSourceError
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    HANDBOOK,
    SITE,
    SPACE,
    refusal,
)
from tests.unit.adapters.file_source.confluence.test_kept import WATCHDOG, World


@pytest.fixture()
def world(tmp_path: Path) -> World:
    made = World(tmp_path / "listings")
    assert set(made.after(0)) == HANDBOOK
    return made


@pytest.fixture()
def large(tmp_path: Path) -> World:
    """A tree with 100 pages below its root, beside the four of the handbook."""
    made = World(tmp_path / "listings")
    for number in range(20000, 20100):
        made.wiki.add(number, f"Page {number}", parent=12345)
    assert len(made.after(0)) == 104
    return made


def rows(world: World) -> list[dict]:
    """Return each page of the kept file, with no mark."""
    names = ("id", "title", "parent", "version")
    held = json.loads(world.file.read_bytes())["pages"]
    return [{name: row[name] for name in names} for row in held]


class TestAFewLostPages:
    """Verify ish asks for each page that the list lacks."""

    @pytest.mark.parametrize("code", [403, 404])
    def test_a_page_that_the_wiki_does_not_give_is_gone(
        self, world: World, code: int
    ) -> None:
        world.wiki.lost.add(12348)
        world.wiki.instead = lambda words: refusal(code) if "page" in words else None
        assert set(world.after(AGAIN_SECONDS)) == HANDBOOK - {WATCHDOG}
        assert world.wiki.asked == ["newest", "search 0", "page 12348 bare"]
        # The kept list lacks it too, so no later list asks for it.
        assert set(world.after(WHOLE_SECONDS)) == HANDBOOK - {WATCHDOG}
        assert world.wiki.asked == ["search 0"]

    def test_a_page_in_the_trash_is_gone(self, world: World) -> None:
        world.wiki.pages["12348"].status = "trashed"
        assert set(world.after(AGAIN_SECONDS)) == HANDBOOK - {WATCHDOG}

    def test_a_page_that_moved_out_of_the_tree_is_gone(self, world: World) -> None:
        world.wiki.move(12348, 12001)
        assert set(world.after(AGAIN_SECONDS)) == HANDBOOK - {WATCHDOG}

    def test_a_page_that_moved_to_another_space_is_gone(self, tmp_path: Path) -> None:
        world = World(tmp_path)
        first = world.after(0, SPACE)
        world.wiki.pages["12348"].space = "OPS"
        gone = "DEMO Home/Handbook/Watchdog (12348).md"
        assert world.after(AGAIN_SECONDS, SPACE).keys() == first.keys() - {gone}
        assert world.wiki.asked[-1] == "page 12348 bare"

    def test_a_page_that_is_still_there_stays(self, world: World) -> None:
        world.wiki.lost.add(12348)
        world.wiki.edit(12348, title="Dog")
        world.wiki.edit(12348)
        listed = world.after(AGAIN_SECONDS)
        assert world.wiki.asked == ["newest", "search 0", "page 12348 bare"]
        assert set(listed) == (HANDBOOK - {WATCHDOG}) | {"Dog (12348).md"}
        assert listed["Dog (12348).md"] == 3
        # The count of the search lacks the page too, so this is no change.
        assert world.after(AGAIN_SECONDS) == listed
        assert world.wiki.asked == ["newest"]

    def test_the_search_finds_it_again(self, world: World) -> None:
        world.wiki.lost.add(12348)
        world.after(AGAIN_SECONDS)
        world.wiki.lost.clear()
        assert set(world.after(AGAIN_SECONDS)) == HANDBOOK
        assert world.wiki.asked == ["newest", "search 0"]

    def test_a_folder_that_is_lost_with_its_page(self, world: World) -> None:
        """The pages below a lost one still name it, and that is no list."""
        world.wiki.lost.add(12346)
        assert set(world.after(AGAIN_SECONDS)) == HANDBOOK
        assert world.wiki.asked[-1] == "page 12346 bare"

    @pytest.mark.parametrize(
        "answer", [refusal(500), refusal(400), b"{}", b"<html>", TimeoutError("late")]
    )
    def test_any_other_answer_fails_the_list(self, world: World, answer) -> None:
        world.wiki.lost.add(12348)
        world.wiki.instead = lambda words: answer if "page" in words else None
        before = rows(world)
        with pytest.raises(FileSourceError) as caught:
            world.after(AGAIN_SECONDS)
        assert isinstance(caught.value, SourceTimeout) == isinstance(
            answer, TimeoutError
        )
        assert rows(world) == before
        assert set(world.after(QUIET_SECONDS)) == HANDBOOK
        world.wiki.instead = lambda words: None
        assert set(world.after(AGAIN_SECONDS)) == HANDBOOK
        assert world.wiki.asked == ["search 0", "page 12348 bare"]

    def test_a_page_above_itself_fails_the_list(self, world: World) -> None:
        def change(words: str, answer: dict) -> None:
            if "page" in words:
                answer["ancestors"] = [{"id": "12345"}, {"id": "12348"}]

        world.wiki.lost.add(12348)
        world.wiki.change = change
        with pytest.raises(FileSourceError, match="12348 has a page above itself"):
            world.after(AGAIN_SECONDS)

    def test_the_first_list_has_no_lost_page(self, tmp_path: Path) -> None:
        world = World(tmp_path)
        world.wiki.lost.add(12348)
        assert set(world.after(0)) == HANDBOOK - {WATCHDOG}
        assert world.wiki.asked == ["search 0"]


class TestManyLostPages:
    """Verify ish asks for 20 pages of a longer list of lost ones."""

    def test_pages_that_are_all_gone_leave(self, large: World) -> None:
        for number in range(20000, 20060):
            large.wiki.remove(number)
        assert len(large.after(AGAIN_SECONDS)) == 44
        asked = large.wiki.asked[2:]
        assert large.wiki.asked[:2] == ["newest", "search 0"]
        assert len(asked) == limits.LOST
        numbers = [int(words.split()[1]) for words in asked]
        assert (numbers[0], numbers[-1]) == (20000, 20059)
        assert {b - a for a, b in pairwise(numbers)} == {3, 4}

    def test_one_that_is_still_there_fails_the_list(self, large: World) -> None:
        """The wiki builds its search index again."""
        large.wiki.lost.update(range(20003, 20100))
        before = rows(large)
        with pytest.raises(FileSourceError) as caught:
            large.after(AGAIN_SECONDS)
        assert str(caught.value) == (
            f"The search of {SITE} lacks 97 pages that it listed before, and page "
            f"20003 is still there. Its index is not whole, so ish keeps the pages "
            f"that its own index has."
        )
        assert large.wiki.asked == ["newest", "search 0", "page 20003 bare"]
        assert rows(large) == before

    @pytest.mark.parametrize("count", [20, 21])
    def test_the_bound(self, large: World, count: int) -> None:
        large.wiki.lost.update(range(20000, 20000 + count))
        if count == limits.LOST:
            assert len(large.after(AGAIN_SECONDS)) == 104
            assert large.wiki.count("page") == limits.LOST
        else:
            with pytest.raises(FileSourceError, match="lacks 21 pages"):
                large.after(AGAIN_SECONDS)

    def test_a_kept_list_with_a_time_to_come_still_says_what_is_lost(
        self, large: World
    ) -> None:
        large.wiki.lost.update(range(20000, 20100))
        large.now -= WHOLE_SECONDS
        with pytest.raises(FileSourceError, match="lacks 100 pages"):
            large.after(QUIET_SECONDS)


class TestAPageThatTheSearchNeverGives:
    """Verify ish remembers such a page, and asks for it alone in each list."""

    def test_it_stays_when_a_large_branch_goes(self, large: World) -> None:
        """A sample of 20 pages can leave it out, and it is the only one there."""
        large.wiki.lost.add(20099)
        assert len(large.after(AGAIN_SECONDS)) == 104
        for number in range(20000, 20060):
            large.wiki.remove(number)
        listed = large.after(AGAIN_SECONDS)
        assert len(listed) == 44
        assert "Page 20099 (20099).md" in listed
        assert large.wiki.count("page") == limits.LOST + 1

    def test_it_never_makes_a_list_fail(self, large: World) -> None:
        """A sample of 20 pages can hold it, and each list would then fail."""
        large.wiki.lost.update(range(20000, 20003))
        large.after(AGAIN_SECONDS)
        for number in range(20003, 20063):
            large.wiki.remove(number)
        for _ in range(2):
            assert len(large.after(WHOLE_SECONDS)) == 44

    def test_more_of_them_than_one_sample(self, large: World) -> None:
        for first in (20000, 20020):
            large.wiki.lost.update(range(first, first + limits.LOST))
            assert len(large.after(WHOLE_SECONDS)) == 104
        assert large.wiki.count("page") == 2 * limits.LOST

    def test_it_leaves_when_the_wiki_says_so(self, large: World) -> None:
        large.wiki.lost.add(20099)
        large.after(AGAIN_SECONDS)
        large.wiki.remove(20099)
        assert len(large.after(WHOLE_SECONDS)) == 103
        assert large.wiki.count("page") == 1
        assert len(large.after(WHOLE_SECONDS)) == 103
        assert large.wiki.count("page") == 0

    def test_the_search_that_finds_it_again_makes_it_a_page_like_the_others(
        self, large: World
    ) -> None:
        large.wiki.lost.add(20099)
        large.after(AGAIN_SECONDS)
        large.wiki.lost = set(range(20050, 20099))
        with pytest.raises(FileSourceError, match="lacks 49 pages"):
            large.after(WHOLE_SECONDS)
        large.wiki.lost.clear()
        for _ in range(2):
            large.after(WHOLE_SECONDS)
        assert large.wiki.asked == ["search 0"]
        large.wiki.lost = set(range(20050, 20100))
        with pytest.raises(FileSourceError, match="lacks 50 pages"):
            large.after(WHOLE_SECONDS)

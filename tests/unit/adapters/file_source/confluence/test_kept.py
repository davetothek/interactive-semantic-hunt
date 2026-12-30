"""Test the list that ish keeps of a wiki, and the one question about changes.

A refresh asks every 30 seconds, and builds a new source each time. So each
call here has a source of its own, and only the kept file joins two of them.
"""

import json
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from ish.adapters.file_source.confluence import ConfluenceSource
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import tree_of
from ish.adapters.file_source.confluence._kept import Kept, KeptFile
from ish.adapters.file_source.confluence._listing import (
    AGAIN_SECONDS,
    QUIET_SECONDS,
    WHOLE_SECONDS,
)
from ish.adapters.file_source.confluence._pages import Page, Pages, stamp_of
from ish.application.ports.file_source import FileSourceError, Keeping
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    HANDBOOK,
    SITE,
    SPACE,
    TOKEN,
    TREE,
    FakeWiki,
    WikiPage,
    handbook,
    keeps,
    refusal,
)
from tests.unit.adapters.file_source.confluence.test_listing import outside
from tests.unit.adapters.file_source.mutations import mutations

FLASH = "Install guide/Flash the board (12347).md"
WATCHDOG = "Watchdog (12348).md"
START = 1_767_000_000.25

# What a wiki sends that is no list.
ANSWERS = [TimeoutError("late"), refusal(500), b"{"]


@dataclass
class World:
    """A wiki, the directory that keeps its list, and a clock that a test sets."""

    folder: Path
    wiki: FakeWiki = field(default_factory=handbook)
    now: float = START

    def source(self, url: str = TREE) -> ConfluenceSource:
        """Return a new source, as each refresh builds one."""
        made = ConfluenceSource(
            url, credentials=keeps, opener=self.wiki, now=lambda: self.now
        )
        made.keep_in(self.folder)
        return made

    def after(self, seconds: float, url: str = TREE) -> dict[str, int]:
        """Return the version of each page of a listing *seconds* later.

        ``wiki.asked`` then holds the requests of that listing alone.
        """
        self.now += seconds
        self.wiki.asked.clear()
        listed = self.source(url).listing()
        return {path: stamp.mtime_ns for path, stamp in listed.items()}

    @property
    def file(self) -> Path:
        (file,) = self.folder.iterdir()
        return file


@pytest.fixture()
def world(tmp_path: Path) -> World:
    made = World(tmp_path / "run" / "listings")
    assert set(made.after(0)) == HANDBOOK
    assert made.wiki.asked == ["search 0"]
    return made


@pytest.fixture()
def large(tmp_path: Path) -> World:
    """More pages than one question about changes gives."""
    made = World(tmp_path / "listings")
    for number in range(20001, 20041):
        made.wiki.add(number, f"Page {number}", parent=12345)
    assert len(made.after(0)) == 44
    return made


class TestTheTable:
    """Verify what each situation costs, and what it gives."""

    def test_a_question_a_moment_ago_costs_nothing(self, world: World) -> None:
        world.wiki.edit(12348)
        assert world.after(QUIET_SECONDS - 1)[WATCHDOG] == 1
        assert world.wiki.asked == []

    def test_no_change_costs_one_request(self, world: World) -> None:
        for _ in range(3):
            assert set(world.after(QUIET_SECONDS)) == HANDBOOK
            assert world.wiki.asked == ["newest"]
        # The time of a question counts, not the time of the list.
        world.after(QUIET_SECONDS - 1)
        assert world.wiki.asked == []

    def test_the_question_is_a_small_one(self, large: World) -> None:
        large.after(QUIET_SECONDS)
        (sent,) = large.wiki.requests[-1:]
        assert "limit=25" in sent.full_url
        assert "expand=version%2Cancestors" in sent.full_url

    def test_an_edit_comes_with_the_question(self, large: World) -> None:
        large.wiki.edit(12348)
        large.wiki.add(12349, "New", parent=12346)
        listed = large.after(QUIET_SECONDS)
        assert large.wiki.asked == ["newest"]
        assert listed[WATCHDOG] == 2
        assert listed["Install guide/New (12349).md"] == 1
        assert len(listed) == 45
        # The next source has the change too, with no request.
        assert large.after(1) == listed
        assert large.wiki.asked == []
        assert large.after(QUIET_SECONDS) == listed
        assert large.wiki.asked == ["newest"]

    def test_a_new_title_of_a_parent_moves_the_pages_below_it(
        self, large: World
    ) -> None:
        large.wiki.edit(12346, title="Set up")
        listed = large.after(QUIET_SECONDS)
        assert large.wiki.asked == ["newest"]
        assert listed["Set up/Flash the board (12347).md"] == 1
        assert FLASH not in listed

    def test_a_late_edit_below_a_known_page_is_found(self, large: World) -> None:
        """The search index can add an older edit after a newer one."""
        large.wiki.edit(20001)
        large.after(QUIET_SECONDS)
        page = large.wiki.pages["12348"]
        page.versions.append(page.versions[0])
        page.saved = large.wiki.pages["20001"].saved - 1
        assert large.after(QUIET_SECONDS)[WATCHDOG] == 2
        assert large.wiki.asked == ["newest"]

    def test_a_page_that_is_gone_waits_for_the_next_whole_list(
        self, world: World
    ) -> None:
        world.wiki.remove(12348)
        world.wiki.edit(12347)
        for passed in range(1, int(AGAIN_SECONDS / QUIET_SECONDS) + 1):
            listed = world.after(QUIET_SECONDS)
            assert world.wiki.asked == ["newest"], passed
            assert set(listed) == HANDBOOK
            assert listed[FLASH] == 2
        assert set(world.after(QUIET_SECONDS)) == HANDBOOK - {WATCHDOG}
        assert world.wiki.asked[0] == "search 0"
        assert "newest" not in world.wiki.asked

    def test_a_page_that_is_gone_later_costs_one_question_more(
        self, world: World
    ) -> None:
        world.after(AGAIN_SECONDS)
        world.wiki.remove(12348)
        assert set(world.after(QUIET_SECONDS)) == HANDBOOK - {WATCHDOG}
        assert world.wiki.asked[:2] == ["newest", "search 0"]
        # The next whole list has to wait again.
        world.wiki.remove(12347)
        world.after(QUIET_SECONDS)
        assert world.wiki.asked == ["newest"]

    def test_a_new_page_does_not_hide_one_that_is_gone(self, world: World) -> None:
        """The count of the pages is then the one of before."""
        world.wiki.remove(12348)
        world.wiki.add(12349, "New", parent=12345)
        listed = world.after(AGAIN_SECONDS)
        assert world.wiki.asked[:2] == ["newest", "search 0"]
        assert set(listed) == (HANDBOOK - {WATCHDOG}) | {"New (12349).md"}

    def test_a_page_that_moved_into_the_tree_needs_a_whole_list(
        self, large: World
    ) -> None:
        large.wiki.pages["12001"].saved = 0
        large.wiki.move(12001, 12346)
        listed = large.after(AGAIN_SECONDS)
        assert large.wiki.asked == ["newest", "search 0"]
        assert "Install guide/Other notes (12001).md" in listed

    def test_more_edits_than_one_question_gives(self, large: World) -> None:
        """The next question shows 25 known pages, and one edit is not in it."""
        for number in range(20001, 20027):
            large.wiki.edit(number)
        listed = large.after(QUIET_SECONDS)
        assert large.wiki.asked == ["newest"]
        assert sorted(listed.values()).count(2) == 25
        assert listed["Page 20001 (20001).md"] == 1
        assert large.after(QUIET_SECONDS) == listed
        listed = large.after(AGAIN_SECONDS)
        assert large.wiki.asked == ["search 0"]
        assert listed["Page 20001 (20001).md"] == 2

    def test_a_list_of_six_hours_ago_is_too_old(self, world: World) -> None:
        """A move can change neither the count nor the time of an edit."""
        world.wiki.move(12348, 12346)
        world.wiki.pages["12348"].saved = 0
        while world.now < START + WHOLE_SECONDS - AGAIN_SECONDS:
            world.after(AGAIN_SECONDS)
            assert world.wiki.asked == ["newest"]
        listed = world.after(AGAIN_SECONDS)
        assert world.wiki.asked == ["search 0"]
        assert "Install guide/Watchdog (12348).md" in listed

    def test_a_whole_list_with_no_change_is_a_new_one(self, world: World) -> None:
        """Only its time differs from the one of six hours ago."""
        world.after(WHOLE_SECONDS)
        assert world.wiki.asked == ["search 0"]
        world.after(QUIET_SECONDS)
        assert world.wiki.asked == ["newest"]

    def test_a_space_has_the_same_table(self, tmp_path: Path) -> None:
        world = World(tmp_path)
        first = world.after(0, SPACE)
        world.wiki.edit(12001)
        listed = world.after(QUIET_SECONDS, SPACE)
        assert world.wiki.asked == ["newest"]
        assert listed == {**first, "DEMO Home/Other notes (12001).md": 2}

    def test_an_empty_space(self, tmp_path: Path) -> None:
        world = World(tmp_path)
        world.wiki.pages.clear()
        assert world.after(0, SPACE) == world.after(QUIET_SECONDS, SPACE) == {}
        assert world.wiki.asked == ["newest"]

    def test_a_count_that_is_always_wrong_counts_as_no_change(
        self, tmp_path: Path
    ) -> None:
        """A wiki can count a page that it shows to nobody."""
        world = World(tmp_path)
        world.wiki.change = lambda words, answer: answer.update(
            totalSize=answer["totalSize"] + 1
        )
        world.after(0)
        assert world.wiki.asked == ["search 0"] * 2
        # The first question shows fewer pages than the count, and each is new.
        world.after(AGAIN_SECONDS)
        world.wiki.edit(12347)
        assert world.after(AGAIN_SECONDS)[FLASH] == 2
        assert world.wiki.asked == ["newest"]


class TestAnEditWhileAWholeListIsRead:
    """Verify it arrives with the next whole list at the latest.

    The list holds the old version of a page that it read before the edit. More
    than 25 later edits hide that page from the next question.
    """

    @staticmethod
    def edits(world: World) -> None:
        """Edit pages of a part that ish has, and then pages of later parts."""

        def answer(words: str) -> None:
            if words == "search 10" and world.wiki.pages["20001"].versions[1:] == []:
                for number in (20001, 20002, *range(20010, 20041)):
                    world.wiki.edit(number)

        world.wiki.most = 10
        world.wiki.instead = answer

    def test_of_a_tree_that_ish_knows(self, large: World) -> None:
        self.edits(large)
        listed = large.after(WHOLE_SECONDS)
        assert listed["Page 20001 (20001).md"] == 1
        assert listed["Page 20040 (20040).md"] == 2
        large.after(QUIET_SECONDS)
        listed = large.after(AGAIN_SECONDS)
        assert large.wiki.asked[0] == "search 0"
        assert listed["Page 20001 (20001).md"] == 2

    def test_of_a_tree_that_is_new(self, tmp_path: Path) -> None:
        world = World(tmp_path)
        for number in range(20001, 20041):
            world.wiki.add(number, f"Page {number}", parent=12345)
        self.edits(world)
        assert world.after(0)["Page 20001 (20001).md"] == 1
        assert world.after(AGAIN_SECONDS)["Page 20001 (20001).md"] == 2

    def test_a_quiet_wiki_needs_no_second_list(self, large: World) -> None:
        large.after(AGAIN_SECONDS)
        for passed in (AGAIN_SECONDS, WHOLE_SECONDS, AGAIN_SECONDS, AGAIN_SECONDS):
            large.wiki.edit(20001)
            large.after(passed)
        assert large.wiki.asked == ["newest"]

    def test_a_question_that_shows_each_page_needs_none_either(
        self, world: World
    ) -> None:
        world.after(AGAIN_SECONDS)
        assert world.wiki.asked == ["newest"]


class TestAPageThatIsNotBelowTheRoot:
    """The search can give a page of the tree that it was in before."""

    def test_it_leaves_when_the_wiki_says_so(self, world: World) -> None:
        world.wiki.change = outside(12348)
        assert set(world.after(QUIET_SECONDS)) == HANDBOOK
        assert world.wiki.asked == ["newest"]
        for passed in (AGAIN_SECONDS, AGAIN_SECONDS, WHOLE_SECONDS):
            assert set(world.after(passed)) == HANDBOOK - {WATCHDOG}
        assert world.wiki.asked == ["search 0"]

    def test_the_wiki_is_asked_in_one_list_alone(self, world: World) -> None:
        world.wiki.change = outside(12348)
        world.after(AGAIN_SECONDS)
        assert world.wiki.asked == ["newest", "search 0", "page 12348 bare"]
        world.wiki.edit(12347)
        assert world.after(AGAIN_SECONDS)[FLASH] == 2
        assert world.wiki.asked == ["newest"]

    def test_a_large_branch_leaves_too(self, large: World) -> None:
        """No later list fails, so a page that is gone leaves as well."""
        moved = range(20010, 20031)
        large.wiki.change = outside(*moved)
        large.wiki.remove(12348)
        for passed in (AGAIN_SECONDS, WHOLE_SECONDS):
            listed = large.after(passed)
            assert len(listed) == 44 - len(moved) - 1
            assert WATCHDOG not in listed

    def test_it_stays_when_the_wiki_has_it_in_the_tree(self, world: World) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            if "page" not in words:
                outside(12348)(words, answer)

        world.wiki.change = change
        for _ in range(2):
            assert set(world.after(AGAIN_SECONDS)) == HANDBOOK
            assert world.wiki.asked == ["newest", "search 0", "page 12348 bare"]

    def test_the_last_page_of_an_answer_can_be_one(self, large: World) -> None:
        """The last page of the tree tells whether ish knows the changes."""
        large.wiki.edit(12348)
        for number in range(20001, 20001 + limits.NEWEST - 1):
            large.wiki.edit(number)
        large.wiki.change = outside(12348)
        large.after(AGAIN_SECONDS)
        large.after(AGAIN_SECONDS)
        assert large.wiki.asked == ["newest"]


class TestAFailedQuestion:
    """Verify a wiki that gives no answer leaves the kept list as it is."""

    @pytest.mark.parametrize("answer", ANSWERS)
    def test_the_next_refresh_asks_again(self, world: World, answer) -> None:
        world.wiki.remove(12348)
        world.wiki.instead = lambda asked: answer if asked == "newest" else None
        before = world.file.read_bytes(), world.file.stat().st_mtime
        for _ in range(2):
            with pytest.raises(FileSourceError):
                world.after(AGAIN_SECONDS)
            assert world.wiki.asked == ["newest"]
            assert (world.file.read_bytes(), world.file.stat().st_mtime) == before
        world.wiki.instead = lambda asked: None
        assert set(world.after(1)) == HANDBOOK - {WATCHDOG}

    def test_one_damaged_page_fails_it(self, world: World) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            answer["results"][1]["ancestors"].append({"id": answer["results"][1]["id"]})

        world.wiki.change = change
        with pytest.raises(FileSourceError, match="sent a list that ish cannot use"):
            world.after(QUIET_SECONDS)

    def test_two_pages_above_each_other_wait_for_a_whole_list(
        self, large: World
    ) -> None:
        """A page moved below another one, whose own move the answer lacks."""
        large.wiki.move(12346, 20001)
        large.wiki.edit(12346)
        large.wiki.move(20001, 12345)
        kept = large.after(QUIET_SECONDS)
        assert "Page 20001/Install guide (12346).md" in kept
        # Now page 20001 goes below page 12346, which goes to the top again.
        large.wiki.move(12346, 12345)
        large.wiki.move(20001, 12346)
        large.wiki.edit(20001)
        for number in range(20010, 20034):
            large.wiki.edit(number)
        large.wiki.pages["12346"].saved = 0
        assert large.after(QUIET_SECONDS) == kept
        assert large.wiki.asked == ["newest"]
        assert large.after(1) == kept
        listed = large.after(AGAIN_SECONDS)
        assert large.wiki.asked == ["search 0"]
        assert "Install guide/Page 20001 (20001).md" in listed

    def test_an_answer_with_no_page_is_no_answer(self, world: World) -> None:
        def change(words: str, answer: dict[str, Any]) -> None:
            if words == "newest":
                answer["results"] = []

        world.wiki.change = change
        world.after(AGAIN_SECONDS)
        assert world.wiki.asked == ["newest", "search 0"]


class TestAFailedWholeList:
    """Verify it costs one list in 15 minutes, and holds no edit back."""

    @pytest.mark.parametrize("answer", ANSWERS)
    def test_the_edits_come_and_the_next_list_waits(self, world: World, answer) -> None:
        world.wiki.remove(12348)
        world.wiki.edit(12347)
        world.wiki.instead = lambda asked: answer if asked == "search 0" else None
        with pytest.raises(FileSourceError):
            world.after(AGAIN_SECONDS)
        assert world.wiki.asked == ["newest", "search 0"]
        assert world.after(1)[FLASH] == 2
        assert world.wiki.asked == ["newest"]
        world.wiki.edit(12346)
        for _ in range(6):
            listed = world.after(QUIET_SECONDS)
            assert world.wiki.asked == ["newest"]
            assert set(listed) == HANDBOOK
            assert listed["Install guide (12346).md"] == 2
        with pytest.raises(FileSourceError):
            world.after(AGAIN_SECONDS - 6 * QUIET_SECONDS)
        assert world.wiki.asked == ["search 0"]
        world.wiki.instead = lambda asked: None
        assert set(world.after(AGAIN_SECONDS)) == HANDBOOK
        assert world.wiki.asked == ["newest"]
        assert set(world.after(1)) == HANDBOOK
        assert world.wiki.asked == []
        assert set(world.after(QUIET_SECONDS)) == HANDBOOK - {WATCHDOG}
        assert world.wiki.asked[0] == "search 0"
        world.after(AGAIN_SECONDS)
        assert world.wiki.asked == ["newest"]

    def test_a_list_of_six_hours_ago_is_no_reason_to_hurry(self, world: World) -> None:
        world.wiki.edit(12347)
        world.wiki.instead = lambda asked: refusal(500) if "search" in asked else None
        with pytest.raises(FileSourceError):
            world.after(WHOLE_SECONDS)
        assert world.wiki.asked == ["search 0"]
        assert world.after(1)[FLASH] == 2
        assert world.wiki.asked == ["newest"]

    def test_a_refresh_each_hour_brings_the_edits_too(self, world: World) -> None:
        """Each one is late enough for a whole list, which fails."""
        world.wiki.instead = lambda asked: refusal(500) if "search" in asked else None
        world.wiki.remove(12348)
        for number in (12346, 12347):
            world.wiki.edit(number)
            with pytest.raises(FileSourceError):
                world.after(3600)
            listed = world.after(3600)
            assert world.wiki.asked == ["newest"]
        assert listed["Install guide (12346).md"] == listed[FLASH] == 2

    def test_a_clock_that_somebody_set_back_is_no_reason_either(
        self, world: World
    ) -> None:
        world.wiki.instead = lambda asked: refusal(500) if "search" in asked else None
        with pytest.raises(FileSourceError):
            world.after(-WHOLE_SECONDS)
        assert set(world.after(QUIET_SECONDS)) == HANDBOOK
        assert world.wiki.asked == ["newest"]

    def test_a_list_with_no_paths_counts_as_a_failed_one(self, world: World) -> None:
        """Two pages above each other have a number, and no path."""

        def change(words: str, answer: dict[str, Any]) -> None:
            if words == "search 0":
                root = {"id": "12345", "title": "Handbook"}
                for page, above in ((1, "12348"), (3, "12346")):
                    given = answer["results"][page]
                    given["ancestors"] = [root, {"id": above, "title": ""}]

        world.wiki.change = change
        with pytest.raises(FileSourceError, match="more than 100 pages above it"):
            world.after(WHOLE_SECONDS)
        assert set(world.after(QUIET_SECONDS)) == HANDBOOK
        assert world.wiki.asked == ["newest"]

    def test_with_no_kept_list_each_refresh_tries(self, tmp_path: Path) -> None:
        world = World(tmp_path / "listings")
        world.wiki.instead = lambda asked: refusal(500)
        for _ in range(2):
            with pytest.raises(FileSourceError):
                world.after(1)
            assert world.wiki.asked == ["search 0"]
        assert not world.folder.exists()


class TestTheFile:
    """Verify the kept file joins two sources, and no other file does."""

    def test_the_source_keeps_the_port(self, world: World) -> None:
        assert isinstance(world.source(), Keeping)

    def test_only_the_user_reads_it(self, world: World) -> None:
        if os.name == "posix":
            assert stat.S_IMODE(world.file.stat().st_mode) == 0o600
            assert stat.S_IMODE(world.folder.stat().st_mode) == 0o700

    def test_it_holds_no_token_and_no_text(self, world: World) -> None:
        held = world.file.read_text()
        assert TOKEN not in held
        assert "Hold the button" not in held
        assert "Flash the board" in held

    def test_no_change_writes_no_list(self, world: World) -> None:
        world.after(QUIET_SECONDS)
        before = world.file.stat()
        world.after(QUIET_SECONDS)
        after = world.file.stat()
        assert after.st_ino == before.st_ino
        assert after.st_mtime == pytest.approx(world.now)

    def test_two_addresses_of_one_tree_share_it(self, world: World) -> None:
        other = f"{SITE}/spaces/DEMO/pages/12345/A+new+title"
        assert set(world.after(1, other)) == HANDBOOK
        assert world.wiki.asked == []

    def test_two_trees_do_not(self, world: World) -> None:
        for url in (SPACE, f"{SPACE}/pages/12346"):
            world.after(1, url)
            assert world.wiki.asked == ["search 0"]
        assert len(list(world.folder.iterdir())) == 3

    def test_without_a_directory_each_list_is_a_whole_one(self) -> None:
        wiki = handbook()
        for _ in range(2):
            ConfluenceSource(TREE, credentials=keeps, opener=wiki).listing()
        assert wiki.asked == ["search 0"] * 2

    @pytest.mark.parametrize("ahead", ["file", "list"])
    def test_a_time_that_is_still_to_come_gives_a_whole_list(
        self, world: World, ahead: str
    ) -> None:
        """Somebody set the clock back."""
        later = world.now + QUIET_SECONDS + 1
        if ahead == "file":
            os.utime(world.file, (later, later))
        else:
            held = json.loads(world.file.read_text())
            world.file.write_text(json.dumps({**held, "listed": int(later) + 1}))
            os.utime(world.file, (world.now, world.now))
        assert set(world.after(0)) == HANDBOOK
        assert world.wiki.asked == ["search 0"]
        world.after(0)
        assert world.wiki.asked == []

    def test_a_directory_that_nobody_can_write_keeps_nothing(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "file").write_text("")
        world = World(tmp_path / "file" / "listings")
        for _ in range(2):
            assert set(world.after(1)) == HANDBOOK
            assert world.wiki.asked == ["search 0"]

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="Windows has no user ID")
    def test_a_file_of_another_user_is_not_read(
        self, world: World, monkeypatch
    ) -> None:
        """It could name pages outside the tree, which the token can read."""
        other = os.getuid() + 1
        monkeypatch.setattr(os, "getuid", lambda: other)
        assert set(world.after(1)) == HANDBOOK
        assert world.wiki.asked == ["search 0"]

    def test_a_directory_of_another_user_gets_no_file(
        self, world: World, monkeypatch
    ) -> None:
        """Any user can make it first where each user can write."""

        def refuse(path: Path, mode: int) -> None:
            raise PermissionError("Operation not permitted")

        before = world.file.read_bytes()
        world.wiki.edit(12347)
        monkeypatch.setattr(Path, "chmod", refuse)
        assert world.after(QUIET_SECONDS)[FLASH] == 2
        assert world.file.read_bytes() == before

    @pytest.mark.parametrize("edited", [True, False])
    def test_a_disk_that_is_full_leaves_the_file_of_before(
        self, world: World, monkeypatch, edited: bool
    ) -> None:
        def full(*given: object) -> None:
            raise OSError("No space left on device")

        world.after(QUIET_SECONDS)
        before = world.file.read_bytes()
        if edited:
            world.wiki.edit(12347)
        monkeypatch.setattr(os, "replace", full)
        # With no edit, only the time of the file changes.
        monkeypatch.setattr(os, "utime", full)
        assert world.after(QUIET_SECONDS)[FLASH] == 1 + edited
        assert world.file.read_bytes() == before


def damage(change: Callable[[dict[str, Any]], object]) -> Callable[[bytes], bytes]:
    """Return a change of the JSON of a kept file."""

    def apply(data: bytes) -> bytes:
        held = json.loads(data)
        change(held)
        return json.dumps(held).encode()

    return apply


class TestADamagedFile:
    """Verify a file that ish did not write so counts as none."""

    @pytest.mark.parametrize(
        "change",
        [
            lambda data: b"",
            lambda data: data[:-9],
            lambda data: b"[]",
            lambda data: b"[" * 100_000,
            damage(lambda held: held.update(format=99)),
            damage(lambda held: held.update(tree=f"{SPACE}/pages/1")),
            damage(lambda held: held.update(total="4")),
            damage(lambda held: held.pop("listed")),
            damage(lambda held: held["pages"][0].update(id="../..")),
            damage(lambda held: held["pages"][0].update(version=-1)),
            damage(lambda held: held["pages"][0].update(title="../../etc")),
            damage(lambda held: held["pages"][0].update(parent="99")),
            damage(lambda held: held["pages"][0].update(parent="12345")),
        ],
    )
    def test_it_gives_a_whole_list(self, world: World, change) -> None:
        world.file.write_bytes(change(world.file.read_bytes()))
        os.utime(world.file, (world.now, world.now))
        assert set(world.after(1)) == HANDBOOK
        assert world.wiki.asked == ["search 0"]
        assert set(world.after(1)) == HANDBOOK
        assert world.wiki.asked == []

    def test_each_damage(self, tmp_path: Path) -> None:
        tree = tree_of(TREE)
        pages = Pages(tree)
        pages.put("12345", Page(1, "Handbook", ""))
        pages.put("12346", Page(None, "Install guide", ""))
        pages.put("12347", Page(2, "Flash the board", "12346"))
        file = KeptFile(tmp_path, tree)
        file.save(Kept(pages, total=2, listed=1000, asked=2000.0))
        (path,) = tmp_path.iterdir()
        whole = path.read_bytes()
        none = 0
        for damaged in mutations(whole, 3000):
            path.write_bytes(damaged)
            kept = file.load()
            if kept is None:
                none += 1
                continue
            for name, stamp in kept.pages.listing().items():
                assert name.endswith(f"({stamp.version.partition('.')[0]}).md")
                assert ".." not in name.split("/")
        assert none > 1500

    def test_what_it_saved_comes_back(self, tmp_path: Path) -> None:
        tree = tree_of(TREE)
        pages = Pages(tree)
        pages.put("12346", Page(None, "Install \U0001f680 guide", ""))
        pages.put("12347", Page(2, "", "12346"))
        file = KeptFile(tmp_path, tree)
        assert file.load() is None
        for saved in (
            Kept(pages, None, listed=1000, asked=2000.5),
            Kept(pages, 1, listed=1000, asked=2000.5, fresh=frozenset({"12347"})),
        ):
            file.save(saved)
            kept = file.load()
            assert kept is not None
            assert kept.pages.held == pages.held
            assert replace(kept, pages=pages) == saved
        assert kept.pages.listing() == {
            "Install \U0001f680 guide/no title (12347).md": stamp_of("12347", 2)
        }


def test_a_page_of_another_space_is_no_page_of_the_tree(world: World) -> None:
    world.wiki.pages["99"] = WikiPage("99", [("Other", "")], space="OPS", saved=99)
    assert set(world.after(QUIET_SECONDS)) == HANDBOOK
    assert limits.NEWEST == 25

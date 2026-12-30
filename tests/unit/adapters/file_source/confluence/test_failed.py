"""Test what ish keeps of a page that a wiki lists and gives no text of."""

import json
import os
from pathlib import Path

import pytest

from ish.adapters.file_source.confluence._address import tree_of
from ish.adapters.file_source.confluence._failed import (
    REST_SECONDS,
    FailedFile,
    Failure,
)
from ish.adapters.file_source.confluence._listing import AGAIN_SECONDS
from ish.adapters.file_source.confluence._pages import stamp_of
from ish.adapters.parser import PARSERS
from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    SITE,
    SPACE,
    TREE,
    Answer,
    FakeWiki,
    handbook,
    refusal,
)
from tests.unit.adapters.file_source.confluence.test_batches import FIRST, batch, path
from tests.unit.adapters.file_source.confluence.test_kept import FLASH, World
from tests.unit.adapters.file_source.mutations import mutations

START = 1_767_000_000
ERROR = refusal(500)
LISTED = {
    "a (1).md": stamp_of("1", 4),
    "b (2).md": stamp_of("2", 1),
}


class Clock:
    """Tell the time that a test sets."""

    def __init__(self) -> None:
        self.now = float(START)

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def failed(tmp_path: Path, clock: Clock) -> FailedFile:
    return FailedFile(tmp_path, tree_of(TREE), clock)


def fail(failed: FailedFile, clock: Clock, *, gone: bool = False) -> None:
    """Let version 4 of page 1 fail until ish gives it up."""
    assert not failed.note(("1", 4), gone=gone)
    clock.now += AGAIN_SECONDS
    assert failed.note(("1", 4), gone=gone)


class TestAPageThatFails:
    """Verify when a listing gives it with no text, or leaves it out."""

    def test_nothing_changes_for_a_while(self, failed, clock) -> None:
        failed.note(("1", 4), gone=False)
        clock.now += AGAIN_SECONDS - 1
        assert not failed.note(("1", 4), gone=False)
        assert failed.applied(LISTED) is LISTED

    def test_then_its_stamp_says_that_it_has_no_text(self, failed, clock) -> None:
        fail(failed, clock)
        given = failed.applied(LISTED)
        assert given["b (2).md"] == LISTED["b (2).md"]
        assert given["a (1).md"] != LISTED["a (1).md"]
        assert isinstance(given["a (1).md"], FileStamp)

    def test_or_it_leaves_when_it_is_gone(self, failed, clock) -> None:
        fail(failed, clock, gone=True)
        assert list(failed.applied(LISTED)) == ["b (2).md"]

    def test_another_version_is_a_new_start(self, failed, clock) -> None:
        fail(failed, clock)
        newer = {"a (1).md": stamp_of("1", 5)}
        assert failed.applied(newer) is newer
        assert not failed.note(("1", 5), gone=False)

    def test_a_text_ends_it(self, failed, clock) -> None:
        fail(failed, clock)
        failed.forget("1")
        assert failed.applied(LISTED) is LISTED
        assert not failed.note(("1", 4), gone=False)

    def test_ish_asks_again_after_an_hour(self, failed, clock) -> None:
        fail(failed, clock)
        clock.now += 3600
        assert failed.applied(LISTED) is LISTED
        failed.note(("1", 4), gone=False)
        assert failed.applied(LISTED) != LISTED

    def test_ish_gives_it_up_one_time(self, failed, clock) -> None:
        """A page that never has a text gives one warning, not one each hour."""
        fail(failed, clock)
        for _ in range(3):
            clock.now += REST_SECONDS
            assert not failed.note(("1", 4), gone=False)
        clock.now += REST_SECONDS
        assert not failed.note(("1", 5), gone=False)
        clock.now += AGAIN_SECONDS
        assert failed.note(("1", 5), gone=False)

    def test_a_clock_that_somebody_set_back(self, failed, clock) -> None:
        fail(failed, clock)
        clock.now -= 10 * REST_SECONDS
        assert failed.applied(LISTED) is LISTED
        fail(failed, clock)

    def test_each_tree_has_its_own(self, tmp_path, failed, clock) -> None:
        fail(failed, clock)
        other = FailedFile(tmp_path, tree_of(SPACE), clock)
        assert other.applied(LISTED) is LISTED
        assert failed.editions() == {("1", 4)}
        assert other.editions() == set()


class TestManyPagesThatFail:
    """Verify ish gives each one up."""

    def test_there_is_no_most(self, failed, clock) -> None:
        editions = [(str(number), 1) for number in range(1, 151)]
        for given_up in (False, True):
            for edition in editions:
                assert failed.note(edition, gone=False) == given_up
            clock.now += AGAIN_SECONDS
        assert failed.editions() == set(editions)

    def test_two_of_them_with_a_refresh_each_day(self, failed, clock) -> None:
        """With no daemon, a long time passes from one failure to the next."""
        for given_up in (False, True):
            for number in ("1", "2"):
                assert failed.note((number, 1), gone=False) == given_up
            clock.now += 24 * 3600


class TestTheFile:
    """Verify a file that ish did not write so counts as none."""

    def test_what_it_saved_comes_back(self, failed, clock) -> None:
        failed.note(("1", 4), gone=False)
        clock.now += 60
        failed.note(("1", 4), gone=False)
        failed.note(("2", 1), gone=True)
        assert failed.load() == {
            "1": Failure(4, since=START, last=START + 60),
            "2": Failure(1, since=START + 60, last=START + 60, gone=True),
        }

    def test_each_damage(self, tmp_path, failed, clock) -> None:
        fail(failed, clock)
        (file,) = tmp_path.iterdir()
        whole, none = file.read_bytes(), 0
        for damaged in mutations(whole, 1000):
            file.write_bytes(damaged)
            none += not failed.load()
            assert "b (2).md" in failed.applied(LISTED)
        assert none > 500

    def test_a_field_of_another_type(self, tmp_path, failed, clock) -> None:
        fail(failed, clock)
        (file,) = tmp_path.iterdir()
        held = json.loads(file.read_text())
        held["failed"][0]["since"] = "yesterday"
        file.write_text(json.dumps(held))
        assert failed.load() == {}

    def test_a_disk_that_is_full_keeps_nothing(
        self, failed, clock, monkeypatch
    ) -> None:
        def full(*given: object) -> None:
            raise OSError("No space left on device")

        monkeypatch.setattr(os, "replace", full)
        for _ in range(3):
            assert not failed.note(("1", 4), gone=False)
            clock.now += AGAIN_SECONDS


class TestARead:
    """Verify which failures a source keeps, and how it reads such a page."""

    @pytest.fixture()
    def world(self, tmp_path: Path) -> World:
        wiki = FakeWiki()
        wiki.add(12345, "Handbook")
        for number in range(FIRST, FIRST + 30):
            wiki.add(number, f"Page {number}", f"<p>Text {number}.</p>", 12345)
        return World(tmp_path / "listings", wiki)

    def run(self, world: World, *numbers: int, answer: Answer = ERROR) -> None:
        """Read *numbers* as an index run does, while page 20000 gives *answer*."""
        source = world.source()
        source.listing()
        world.wiki.instead = lambda words: answer if words == f"page {FIRST}" else None
        source.prepare([path(number) for number in numbers])
        world.wiki.asked.clear()
        for number in numbers:
            try:
                source.read(path(number))
            except OSError:
                assert number == FIRST

    def kept(self, world: World) -> list[Path]:
        return list(world.folder.glob("*.failed"))

    def test_no_parser_reads_a_kept_file(self, world: World) -> None:
        """``cache_dir`` can be a folder of a tree that ish indexes."""
        self.run(world, FIRST)
        read = {suffix for each in PARSERS.values() for suffix in each.build().suffixes}
        assert ".json" in read
        kept = [file.suffix for file in world.folder.iterdir()]
        assert len(kept) == 2
        assert read.isdisjoint(kept)

    def test_one_that_failed_before_spoils_no_batch(self, world: World) -> None:
        """A page that is slow makes each batch slow that holds it."""
        self.run(world, FIRST)
        assert self.kept(world)
        self.run(world, FIRST, FIRST + 1, FIRST + 2)
        assert world.wiki.asked == [
            f"page {FIRST}",
            "page 12345",
            batch(FIRST + 1, FIRST + 2),
        ]

    def test_a_text_ends_the_failure(self, world: World) -> None:
        self.run(world, FIRST)
        self.run(world, FIRST, answer=None)
        (file,) = self.kept(world)
        assert json.loads(file.read_text())["failed"] == []

    def test_a_silence_is_no_failure_of_a_page(self, world: World) -> None:
        for answer in (refusal(429), refusal(401)):
            self.run(world, FIRST, answer=answer)
        assert self.kept(world) == []

    def test_a_version_that_the_search_gives_too_long(self, world: World) -> None:
        """The wiki has a newer one, and does not give the one of the list."""

        def change(words: str, answer: dict) -> None:
            for page in answer.get("results", ()):
                if page["id"] == str(FIRST) and not words.startswith("batch"):
                    page["version"]["number"] = 7

        world.wiki.change = change
        self.run(world, FIRST, answer=None)
        assert world.wiki.asked == [f"page {FIRST}", f"page {FIRST} version 7"]
        assert self.kept(world)

    def test_a_search_keeps_no_failure(self, world: World) -> None:
        """A client of a server chooses what a search reads."""
        self.run(world)
        world.wiki.instead = lambda words: refusal(500)
        with pytest.raises(OSError, match="500"):
            world.source().read(path(FIRST), stamp_of(str(FIRST), 1))
        source = world.source()
        source.listing()
        with pytest.raises(OSError, match="500"):
            source.read(path(FIRST), stamp_of(str(FIRST), 9))
        assert self.kept(world) == []

    def test_with_no_directory_there_is_no_failure_to_keep(self) -> None:
        world = World(Path(), handbook())
        source = world.source()
        source._directory = None
        world.wiki.instead = lambda words: (
            refusal(500) if words == "page 12347" else None
        )
        assert FLASH in source.listing()
        with pytest.raises(OSError, match="500"):
            source.read(FLASH)
        source.prepare([FLASH])

    def test_a_search_with_a_wrong_address_still_prepares_its_reads(
        self, world: World
    ) -> None:
        """A person changed the address, and the index of before is still there."""
        source = world.source(f"{SITE}/no-tree")
        source.prepare([FLASH], {FLASH: stamp_of("12347", 1)})
        with pytest.raises(FileSourceError):
            source.listing()

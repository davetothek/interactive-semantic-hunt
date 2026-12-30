"""Index a wiki through the composition root, and open a result of it."""

import contextlib
import logging
import shutil
import traceback
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.file_source import FILE_SOURCES
from ish.adapters.file_source.confluence import ConfluenceSource
from ish.adapters.file_source.confluence._listing import (
    AGAIN_SECONDS,
    QUIET_SECONDS,
    WHOLE_SECONDS,
)
from ish.application.attempts import Attempts
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.indexer import Attempt
from ish.interfaces.editor import launch
from ish.interfaces.python.api import Ish
from ish.runtime import runtime_dir
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    HANDBOOK,
    SITE,
    TOKEN,
    TREE,
    FakeWiki,
    handbook,
    keeps,
    refusal,
)

FLASH = "Install guide/Flash the board (12347).md"


class Embedder:
    """Embed a text by the words of the tests that it holds."""

    model_name = "stub"

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.texts += texts
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, float("button" in text), float("chip" in text)]


@dataclass
class World:
    """A wiki, the settings that name it, and the directories of a run."""

    wiki: FakeWiki
    settings: Settings
    embedder: Embedder
    data: Path
    project: Path
    now: float = 1_767_000_000.0

    @property
    def root(self) -> Path:
        (root,) = bootstrap.source_roots(self.settings)
        return root

    def refresh(self, after: float = QUIET_SECONDS) -> list[str]:
        """Refresh the index of the wiki, and return each path that it parsed.

        Do it *after* so many seconds, with a source of its own, as the daemon
        does.
        """
        self.now += after
        told: list[Attempt | None] = []
        self.wiki.asked.clear()
        self.embedder.texts.clear()
        bootstrap.refresh_index(
            self.settings,
            self.root,
            None,
            lambda _step: None,
            create=True,
            attempts=Attempts(tell=told.append),
        )
        return [each.path.relative_to(self.root).as_posix() for each in told if each]

    def indexed(self) -> set[str]:
        """Return the path of each page that the index holds."""
        with self.session() as ish:
            paths = [chunk.path for chunk in ish.chunks()]
        return {p.relative_to(self.root).as_posix() for p in paths if self.holds(p)}

    def holds(self, path: Path) -> bool:
        return self.root in path.parents

    def session(self) -> Ish:
        return Ish(self.project, settings=self.settings)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch) -> Iterator[World]:
    wiki, embedder = handbook(), Embedder()
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: embedder)
    project = tmp_path / "project"
    project.mkdir()
    data = tmp_path / "data"
    settings = of_the_user(
        Settings(git=False, cache_dir=str(data), sources=(f"wiki=confluence+{TREE}",))
    )
    made = World(wiki, settings, embedder, data, project)
    monkeypatch.setitem(
        FILE_SOURCES,
        "confluence",
        lambda url, revision: ConfluenceSource(
            url, revision, credentials=keeps, opener=wiki, now=lambda: made.now
        ),
    )
    yield made


class TestARefresh:
    """Verify a refresh reads the pages whose version moved, and no other."""

    def test_the_first_one_reads_each_page(self, world: World) -> None:
        assert set(world.refresh()) == HANDBOOK
        assert world.indexed() == HANDBOOK
        assert world.wiki.count("search") == 1
        assert world.wiki.count("batch") == 1
        assert world.wiki.count("page") == 0

    def test_a_batch_that_lacks_a_page_costs_no_other_page(self, world: World) -> None:
        def change(words: str, answer: dict) -> None:
            if words.startswith("batch"):
                del answer["results"][1]

        world.wiki.change = change
        assert set(world.refresh()) == HANDBOOK
        assert world.indexed() == HANDBOOK
        assert world.wiki.count("page") == 1

    def test_one_with_no_change_reads_and_parses_nothing(self, world: World) -> None:
        world.refresh()
        assert world.refresh() == []
        assert world.wiki.asked == ["newest"]
        assert world.refresh(after=30) == []
        assert world.wiki.asked == []
        assert world.embedder.texts == []

    def test_an_edit_reads_one_page(self, world: World) -> None:
        world.refresh()
        world.wiki.edit(12347, "<p>Hold the button twice.</p>")
        assert world.refresh() == [FLASH]
        assert world.wiki.asked == ["newest", "page 12347"]
        assert len(world.embedder.texts) == 1
        assert "Hold the button twice." in world.embedder.texts[0]

    def test_a_page_that_is_gone_leaves_the_index(self, world: World) -> None:
        world.refresh()
        world.wiki.remove(12348)
        assert world.refresh() == []
        assert world.indexed() == HANDBOOK
        assert world.refresh(after=AGAIN_SECONDS) == []
        assert world.indexed() == HANDBOOK - {"Watchdog (12348).md"}

    def test_a_page_that_moves_out_of_the_tree_leaves_the_index(
        self, world: World
    ) -> None:
        world.refresh()
        world.wiki.move(12346, 12000)
        assert world.refresh(after=AGAIN_SECONDS) == []
        assert world.indexed() == {"Handbook (12345).md", "Watchdog (12348).md"}

    def test_a_new_title_of_a_parent_embeds_no_page_below_it(
        self, world: World
    ) -> None:
        world.refresh()
        world.wiki.edit(12346, title="Set up")
        moved = {"Set up (12346).md", "Set up/Flash the board (12347).md"}
        assert set(world.refresh()) == moved
        assert not any("Flash the board" in text for text in world.embedder.texts)
        assert moved < world.indexed()

    @pytest.mark.parametrize("answer", [refusal(401), refusal(403), TimeoutError("x")])
    def test_a_wiki_that_refuses_leaves_the_index_as_it_is(
        self, world: World, answer: Exception
    ) -> None:
        world.refresh()
        world.wiki.instead = lambda words: answer
        with pytest.raises(FileSourceError):
            world.refresh()
        assert world.indexed() == HANDBOOK

    @pytest.mark.parametrize(
        ("lost", "refused"),
        [
            # The wiki builds its search index again, and lost a part of it.
            ({12346, 12347, 12348}, ""),
            ({12345, 12346, 12347, 12348}, ""),
            # The token lost its rights, or the page at the top is gone.
            ({12345, 12346, 12347, 12348}, "page"),
            # The answer about a lost page does not tell.
            ({12348}, "page 12348"),
        ],
    )
    def test_a_short_list_prunes_nothing(
        self, world: World, lost: set[int], refused: str
    ) -> None:
        world.refresh()
        world.wiki.lost = lost
        code = 403 if refused == "page" else 500
        world.wiki.instead = lambda words: (
            refusal(code) if refused and words.startswith(refused) else None
        )
        fails = refused or 12345 in lost
        with pytest.raises(FileSourceError) if fails else contextlib.nullcontext():
            assert world.refresh(after=AGAIN_SECONDS) == []
        assert world.indexed() == HANDBOOK

    @pytest.mark.parametrize(
        "change",
        [
            # The count moves in each list, or a page is never in its answer.
            lambda wiki, answer: answer.update(totalSize=len(wiki.asked)),
            lambda wiki, answer: answer["results"].pop(len(wiki.asked) % 3),
        ],
    )
    def test_a_list_that_is_never_whole_prunes_nothing(
        self, world: World, change
    ) -> None:
        world.refresh()
        world.wiki.change = lambda words, answer: (
            change(world.wiki, answer) if "search" in words else None
        )
        with pytest.raises(FileSourceError, match="ish needs the whole list"):
            world.refresh(after=WHOLE_SECONDS)
        assert world.indexed() == HANDBOOK

    @pytest.mark.parametrize(
        ("small", "asked"),
        [
            # The wiki lists its pages, and then sends nothing more.
            (False, ["page 12345 bare"]),
            # It still answers a small question.
            (
                True,
                ["page 12345 bare", "page 12345", "page 12345 bare", "page 12346"],
            ),
        ],
    )
    def test_a_wiki_that_sends_no_text_in_time(
        self, world: World, caplog, small: bool, asked: list[str]
    ) -> None:
        """Each page would wait for its whole timeout, one after another."""

        def answer(words: str) -> Exception | None:
            answers = words == "newest" or (small and "bare" in words)
            return None if answers else TimeoutError("late")

        world.refresh()
        for number in (12345, 12346, 12347, 12348):
            world.wiki.edit(number, f"<p>New {number}.</p>")
        world.wiki.instead = answer
        with caplog.at_level(logging.WARNING, logger="ish"):
            world.refresh()
        assert world.wiki.asked == [
            "newest",
            "batch 12345 12347 12346 12348",
            *asked,
        ]
        assert world.indexed() == HANDBOOK
        (warning,) = [record.getMessage() for record in caplog.records]
        assert f"no more of the other files of {TREE}" in warning

    def test_a_new_start_of_the_machine_loses_no_list(self, world: World) -> None:
        """The system clears the runtime directory then.

        The list tells which pages a search of the wiki lacks. Without it, the
        index drops each page that a half-built search does not find.
        """
        world.refresh()
        shutil.rmtree(runtime_dir(), ignore_errors=True)
        world.wiki.lost = {12346, 12347, 12348}
        for _ in range(2):
            assert world.refresh(after=AGAIN_SECONDS) == []
            assert world.indexed() == HANDBOOK

    def test_no_text_and_no_token_stays_on_this_machine(self, world: World) -> None:
        world.refresh()
        files = [path for path in world.data.rglob("*") if path.is_file()]
        assert world.data / "listings" in {path.parent for path in files}
        for path in files:
            held = path.read_bytes()
            assert TOKEN.encode() not in held
            assert b"Hold the button" not in held

    @pytest.mark.parametrize("words", ["newest", "search", "page", "batch"])
    @pytest.mark.parametrize(
        "answer",
        [
            refusal(401, f"Bearer {TOKEN}"),
            refusal(500, f"Bearer {TOKEN}"),
            refusal(302, Location=f"https://login.example.com/{TOKEN}?t={TOKEN}"),
            f"Bearer {TOKEN}".encode(),
            f'{{"results": "{TOKEN}", "id": "{TOKEN}"}}'.encode(),
            f'{{"totalSize": 4, "results": [{{"id": "{TOKEN}"}}]}}'.encode(),
        ],
    )
    def test_a_failure_shows_and_keeps_no_token(
        self, world: World, caplog, words: str, answer: Exception | bytes
    ) -> None:
        """A server can repeat the token of a request in its answer."""
        world.refresh()
        for number in (12347,) if words == "page" else (12346, 12347, 12348):
            world.wiki.edit(number, f"<p>New {number}.</p>")
        world.wiki.instead = lambda asked: answer if asked.startswith(words) else None
        after = WHOLE_SECONDS if words == "search" else QUIET_SECONDS
        said, asked = "", 0
        with caplog.at_level(logging.DEBUG):
            for _ in range(2):
                try:
                    world.refresh(after)
                except FileSourceError as exc:
                    said += "".join(traceback.format_exception(exc))
                asked += world.wiki.count(words)
        assert asked > 0
        assert bool(said) == (words in ("newest", "search"))
        kept = [path for path in world.data.rglob("*") if path.is_file()]
        assert world.data / "listings" in {path.parent for path in kept}
        held = b"".join(path.read_bytes() for path in kept)
        assert TOKEN.encode() not in held
        assert TOKEN not in said + caplog.text


class TestAResult:
    """Verify a result shows the text that ish read, and opens the page."""

    PAGE = f"{SITE}/pages/viewpage.action?pageId=12347"

    def test_it_links_to_its_page_and_opens_it(self, world: World) -> None:
        world.refresh()
        with world.session() as ish:
            chunk = ish.search("button", 1)[0].chunk
            assert chunk.path == world.root / FLASH
            assert ish.link(chunk) == ish.page_of(chunk) == self.PAGE
            opening = ish.opening(chunk)
        assert opening.address == self.PAGE
        assert opening.file is None
        opened = launch(
            opening, editor="", terminal=False, environ={}, platform="darwin"
        )
        assert opened.address == self.PAGE
        assert self.PAGE in (opened.words or [])

    def test_its_text_is_the_one_that_the_index_holds(self, world: World) -> None:
        """An edit after the refresh moved the lines of the page."""
        world.refresh()
        world.wiki.edit(12347, "<p>New.</p><p>Hold the button.</p>")
        with world.session() as ish:
            chunk = ish.search("button", 1)[0].chunk
            text = ish.text_of(chunk)
        assert text.splitlines() == ["# Flash the board", "", "Hold the button."]

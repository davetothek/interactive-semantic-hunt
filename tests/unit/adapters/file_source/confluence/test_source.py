"""Test how the source of a wiki reads its pages."""

import json
import logging

import pytest

from ish.adapters import _http
from ish.adapters.file_source._requests import Answered, TooLarge
from ish.adapters.file_source._silence import SILENT_SECONDS, SourceTimeout
from ish.adapters.file_source.confluence import ConfluenceSource
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence import source as source_module
from ish.adapters.file_source.confluence._address import tree_of
from ish.adapters.file_source.confluence._pages import stamp_of
from ish.adapters.link.tree_page import page_template
from ish.application.ports.file_source import (
    Caching,
    FileSource,
    FileSourceError,
    WebOriginal,
)
from ish.domain.stamp import FileStamp
from tests.unit.adapters.file_source.confluence.fake_wiki import (
    HANDBOOK,
    SITE,
    SPACE,
    TREE,
    FakeWiki,
    handbook,
    keeps,
    refusal,
)
from tests.unit.adapters.file_source.confluence.test_listing import opened
from tests.unit.adapters.file_source.mutations import mutations

FLASH = "Install guide/Flash the board (12347).md"
FLASH_TEXT = b"# Flash the board\n\nHold the button.\n"


@pytest.fixture()
def wiki() -> FakeWiki:
    return handbook()


class TestThePort:
    """Verify the source keeps the port, and asks nothing before a call needs it."""

    def test_it_is_a_file_source_whose_original_is_a_page(self, wiki) -> None:
        source = opened(wiki)
        assert isinstance(source, FileSource)
        assert isinstance(source, WebOriginal)
        assert source.web_original is True
        assert source.url == TREE
        assert wiki.asked == []

    def test_the_url_shows_no_user(self, wiki) -> None:
        source = opened(wiki, TREE.replace("//", "//jo@"))
        assert source.url == TREE
        assert set(source.listing()) == HANDBOOK

    @pytest.mark.parametrize(
        ("url", "revision", "said"),
        [
            (f"{SITE}/display/DEMO/Handbook", "", f"{SITE}/spaces/KEY/pages/NUMBER"),
            (f"{SITE}/pages/viewpage.action?pageId", "12345", "/spaces/KEY/pages/"),
            (TREE.replace("https", "http"), "", "confluence+https://"),
            (TREE, "7", "takes no revision"),
        ],
    )
    def test_a_wrong_address_fails_in_the_first_call(
        self, wiki, url, revision, said
    ) -> None:
        """An error of the constructor would stop the search of every other tree."""
        source = ConfluenceSource(url, revision, credentials=keeps, opener=wiki)
        source.prepare(["a"])
        source.prefetch(["a"])
        for call in (source.listing, lambda: source.read(FLASH)):
            with pytest.raises(FileSourceError) as caught:
                call()
            assert said in str(caught.value)
        assert wiki.asked == []

    def test_the_link_of_a_page_is_the_address_that_its_text_starts_from(self) -> None:
        for url in (TREE, SPACE, f"{SITE}/tools/wiki/spaces/DEMO/pages/12345"):
            link = page_template(url, "confluence").replace("{number}", "12347")
            assert link == tree_of(url).page("12347")


class TestARead:
    """Verify a read gives the text of the version that it asks for."""

    def test_a_page_of_the_listing(self, wiki) -> None:
        source = opened(wiki)
        source.listing()
        assert source.read(FLASH) == FLASH_TEXT
        assert wiki.asked == ["search 0", "page 12347"]

    def test_a_path_that_the_listing_does_not_hold(self, wiki) -> None:
        source = opened(wiki)
        source.listing()
        with pytest.raises(FileNotFoundError, match=r"is not in https://wiki\."):
            source.read("Other notes (12001).md")
        assert wiki.asked == ["search 0"]

    def test_an_edit_after_the_listing_leaves_the_listed_version(self, wiki) -> None:
        """The index holds the stamp of the listing, so the text must match it."""
        source = opened(wiki)
        source.listing()
        wiki.edit(12347, "<p>Hold it twice.</p>")
        assert source.read(FLASH) == FLASH_TEXT
        assert wiki.asked[1:] == ["page 12347", "page 12347 version 1"]

    def test_the_version_of_a_stamp_needs_no_listing(self, wiki) -> None:
        wiki.edit(12347, "<p>Hold it twice.</p>", "Flash")
        source = opened(wiki)
        assert source.read(FLASH, stamp_of("12347", 1)) == FLASH_TEXT
        new = source.read(FLASH, stamp_of("12347", 2))
        assert new == b"# Flash\n\nHold it twice.\n"
        assert wiki.count("search") == 0

    def test_a_version_that_the_wiki_dropped_fails(self, wiki) -> None:
        source = opened(wiki)
        with pytest.raises(Answered, match="content/12347 answered 404"):
            source.read(FLASH, stamp_of("12347", 9))

    def test_another_version_than_the_one_asked_for_fails(self, wiki) -> None:
        wiki.change = lambda words, answer: answer["version"].update(number=3)
        with pytest.raises(FileSourceError) as caught:
            opened(wiki).read(FLASH, stamp_of("12347", 1))
        assert str(caught.value) == (
            f"{SITE} sent version 3 of page 12347 in place of version 1"
        )

    @pytest.mark.parametrize("code", [403, 404])
    def test_a_page_that_is_gone_is_not_there(self, wiki, code) -> None:
        wiki.instead = lambda words: refusal(code)
        for stamp in (stamp_of("12347", 1), None):
            with pytest.raises(FileNotFoundError, match=r"\(12347\)\.md is not in"):
                opened(wiki).read(FLASH, stamp)

    def test_another_refusal_says_nothing_about_the_page(self, wiki) -> None:
        wiki.instead = lambda words: refusal(500)
        with pytest.raises(Answered, match="answered 500"):
            opened(wiki).read(FLASH, stamp_of("12347", 1))

    def test_a_relative_link_starts_from_the_page(self, wiki) -> None:
        wiki.edit(12347, '<p><a href="/x/AbC">More</a></p>')
        text = opened(wiki).read(FLASH)
        assert text.endswith(f"[More]({SITE}/x/AbC)\n".encode())

    @pytest.mark.parametrize("name", ["body", "version"])
    def test_a_page_with_no_text_or_version_fails(self, wiki, name) -> None:
        wiki.change = lambda words, answer: answer.pop(name)
        with pytest.raises(FileSourceError, match=f"no valid '{name}'"):
            opened(wiki).read(FLASH, stamp_of("12347", 1))


class TestAReadByThePathAlone:
    """A client of a server over HTTP names a path, and the token reads every page."""

    @pytest.mark.parametrize("url", [TREE, SPACE])
    def test_a_page_of_the_tree(self, wiki, url) -> None:
        path = FLASH if url == TREE else f"DEMO Home/Handbook/{FLASH}"
        assert opened(wiki, url).read(path) == FLASH_TEXT
        assert wiki.asked == ["page 12347"]

    def test_the_newest_version(self, wiki) -> None:
        source = opened(wiki)
        source.read(FLASH)
        wiki.edit(12347, "<p>Hold it twice.</p>")
        assert source.read(FLASH) == b"# Flash the board\n\nHold it twice.\n"

    @pytest.mark.parametrize(
        ("url", "path"),
        [
            (TREE, "Other notes (12001).md"),
            (TREE, "DEMO Home/Other notes (12001).md"),
            (TREE, "Flash the board (12347).md"),
            (TREE, "Install guide/Old title (12347).md"),
            (TREE, "Install guide/Flash the board (99).md"),
            (SPACE, "Another space (13000).md"),
        ],
    )
    def test_a_page_at_another_place_is_not_there(self, wiki, url, path) -> None:
        wiki.add(13000, "Another space")
        wiki.pages["13000"].space = "OPS"
        with pytest.raises(FileNotFoundError, match="is not in"):
            opened(wiki, url).read(path)

    @pytest.mark.parametrize("path", ["Notes.md", "Notes (12347)/a.md", "..", ""])
    def test_a_path_with_no_number_asks_nothing(self, wiki, path) -> None:
        with pytest.raises(FileNotFoundError):
            opened(wiki).read(path)
        assert wiki.asked == []

    @pytest.mark.parametrize(
        "other", [{"status": "trashed"}, {"type": "blogpost"}, {"status": "draft"}]
    )
    def test_another_kind_of_content_is_not_there(self, wiki, other) -> None:
        wiki.change = lambda words, answer: answer.update(other)
        with pytest.raises(FileNotFoundError):
            opened(wiki).read(FLASH)

    def test_a_page_above_itself_is_not_there(self, wiki) -> None:
        above = [{"id": "12345", "title": "A"}, {"id": "12347", "title": "B"}]
        wiki.change = lambda words, answer: answer.update(ancestors=above)
        with pytest.raises(FileNotFoundError):
            opened(wiki).read(FLASH)

    def test_the_key_of_a_space_can_be_in_other_letters(self, wiki) -> None:
        path = f"DEMO Home/Handbook/{FLASH}"
        assert opened(wiki, f"{SITE}/spaces/demo").read(path) == FLASH_TEXT

    def test_a_stamp_that_names_no_page_is_none(self, wiki) -> None:
        assert opened(wiki).read(FLASH, FileStamp(1, 1, "main")) == FLASH_TEXT


class TestTheKeptTexts:
    """Verify a page that was read once is read from the memory after that."""

    def test_each_version_is_asked_for_once(self, wiki) -> None:
        source = opened(wiki)
        for _ in range(3):
            source.read(FLASH, stamp_of("12347", 1))
        assert wiki.asked == ["page 12347"]

    def test_a_read_by_path_serves_the_reads_of_that_version(self, wiki) -> None:
        source = opened(wiki)
        source.read(FLASH)
        source.read(FLASH)
        source.read(FLASH, stamp_of("12347", 1))
        assert wiki.asked == ["page 12347"] * 2
        assert source._held == len(FLASH_TEXT)

    def test_the_text_read_longest_ago_goes_first(self, wiki, monkeypatch) -> None:
        monkeypatch.setattr(limits, "KEPT_BYTES", 80)
        source = opened(wiki)
        pages = ("12345", "12347", "12345", "12348", "12345", "12347")
        for number in pages:
            source.read("", stamp_of(number, 1))
        assert wiki.asked == [
            "page 12345",
            "page 12347",
            "page 12348",
            "page 12347",
        ]
        assert source._held == sum(map(len, source._kept.values())) <= 80

    def test_a_drop_gives_the_memory_back(self, wiki) -> None:
        source = opened(wiki)
        assert isinstance(source, Caching)
        source.read(FLASH, stamp_of("12347", 1))
        source.drop()
        assert (source._held, len(source._kept)) == (0, 0)
        source.read(FLASH, stamp_of("12347", 1))
        assert wiki.asked == ["page 12347"] * 2


class TestAPageThatIsTooLarge:
    """After an error, each refresh would ask for the page again."""

    def test_the_text_says_so(self, wiki) -> None:
        too_large = _http.TooLarge(limits.ANSWER_BYTES)
        wiki.instead = lambda words: None if "bare" in words else too_large
        source = opened(wiki)
        text = (
            b"# Flash the board\n\n**Note: This page is larger than 64 MB, so its "
            b"text is only on the wiki page.**\n"
        )
        assert source.read(FLASH, stamp_of("12347", 1)) == text
        assert source.read(FLASH) == text
        assert wiki.asked == ["page 12347", "page 12347 bare"] * 2

    def test_an_answer_with_no_text_that_is_too_large_fails(self, wiki) -> None:
        wiki.instead = lambda words: _http.TooLarge(limits.ANSWER_BYTES)
        with pytest.raises(TooLarge, match="more than 64 MB"):
            opened(wiki).read(FLASH)


class TestASilentWiki:
    """Verify one timeout ends the requests of a run, with one warning."""

    @pytest.mark.parametrize("answer", [TimeoutError("late"), refusal(429)])
    def test_the_other_reads_ask_nothing(self, wiki, answer, caplog) -> None:
        wiki.instead = lambda words: answer
        now = [0.0]
        source = opened(wiki, clock=lambda: now[0])
        with caplog.at_level(logging.WARNING, logger=source_module.__name__):
            for number in ("12346", "12347", "12348"):
                with pytest.raises(SourceTimeout):
                    source.read("", stamp_of(number, 1))
        assert wiki.asked == ["page 12346"]
        (record,) = caplog.records
        assert f"no more of the other files of {TREE} for 5 min" in record.getMessage()

        wiki.instead = lambda words: None
        source.prepare([FLASH])
        assert source.read(FLASH, stamp_of("12347", 1)) == FLASH_TEXT

    def test_the_time_ends_it_too(self, wiki) -> None:
        now = [0.0]
        source = opened(wiki, clock=lambda: now[0])
        wiki.instead = lambda words: TimeoutError("late")
        with pytest.raises(SourceTimeout):
            source.read(FLASH)
        wiki.instead = lambda words: None
        now[0] = SILENT_SECONDS
        assert source.read(FLASH) == FLASH_TEXT


class TestDamagedPages:
    """Verify a damaged answer to a read gives a text, or an error of the port."""

    def test_each_damage(self, wiki) -> None:
        source = opened(wiki)
        whole, _text = source._content("12347", "version,ancestors,space")
        for damaged in mutations(json.dumps(whole._fields).encode(), 1500):
            wiki.instead = lambda words, data=damaged: data
            for stamp in (None, stamp_of("12347", 1)):
                try:
                    assert opened(wiki).read(FLASH, stamp).startswith(b"# ")
                except (FileSourceError, FileNotFoundError):
                    pass

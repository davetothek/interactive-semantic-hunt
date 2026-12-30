"""Test the paths of the pages that ish holds by number."""

from typing import Any

import pytest

from ish.adapters.file_source._requests import TooLarge
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._api import Reply
from ish.adapters.file_source.confluence._pages import Page, Pages, is_in, stamp_of
from ish.adapters.file_source.confluence._paths import Outside, PathError

SITE = "https://wiki.example.com"
TREE = Tree(SITE, "DEMO", "12345")
SPACE = Tree(SITE, "DEMO")
HOME = (12000, "DEMO Home")
ROOT = (12345, "Handbook")
GUIDE = (12346, "Install guide")


def reply(
    number: int, title: str | None, *above: tuple[int, str], version: int = 1, **other
) -> Reply:
    """Return page *number* as the wiki gives it, with the pages *above* it."""
    page: dict[str, Any] = {
        "id": str(number),
        "title": title,
        "type": "page",
        "status": "current",
        "version": {"number": version},
        "ancestors": [{"id": str(n), "title": name} for n, name in above],
        "space": {"key": "DEMO"},
    }
    return Reply({**page, **other}, SITE)


def of(*pages: Reply, tree: Tree = TREE) -> Pages:
    made = Pages(tree)
    for page in pages:
        made.add(page)
    return made


class TestThePaths:
    """Verify each path comes from the titles that the pages have now."""

    def test_each_page_has_a_path_and_a_stamp(self) -> None:
        pages = of(
            reply(*ROOT, HOME),
            reply(*GUIDE, HOME, ROOT, version=3),
            reply(12347, "Flash", HOME, ROOT, GUIDE),
        )
        assert pages.listing() == {
            "Handbook (12345).md": stamp_of("12345", 1),
            "Install guide (12346).md": stamp_of("12346", 3),
            "Install guide/Flash (12347).md": stamp_of("12347", 1),
        }
        assert pages.numbers() == ["12345", "12346", "12347"]
        assert len(pages) == 3

    def test_a_space_has_the_whole_chain(self) -> None:
        pages = of(reply(*HOME), reply(*ROOT, HOME), tree=SPACE)
        assert list(pages.listing()) == [
            "DEMO Home (12000).md",
            "DEMO Home/Handbook (12345).md",
        ]

    def test_a_new_title_moves_each_page_below_it(self) -> None:
        pages = of(reply(*GUIDE, HOME, ROOT), reply(12347, "Flash", HOME, ROOT, GUIDE))
        assert pages.add(reply(12346, "Set up", HOME, ROOT, version=2))
        assert list(pages.listing()) == [
            "Set up (12346).md",
            "Set up/Flash (12347).md",
        ]

    @pytest.mark.parametrize("order", [1, -1])
    def test_the_entry_of_a_page_wins_over_the_one_of_a_page_below(self, order) -> None:
        """Somebody gave the page a new title between two parts of a list."""
        entries = [
            reply(12346, "Set up", HOME, ROOT, version=2),
            reply(12347, "Flash", HOME, ROOT, GUIDE),
        ]
        listed = of(*entries[::order]).listing()
        assert "Set up/Flash (12347).md" in listed

    def test_a_parent_that_is_not_listed_is_a_folder_alone(self) -> None:
        pages = of(reply(12347, "Flash", HOME, ROOT, GUIDE))
        assert list(pages.listing()) == ["Install guide/Flash (12347).md"]
        assert "12346" not in pages
        pages.add(reply(12347, "Flash", HOME, ROOT, (12346, "Set up")))
        assert list(pages.listing()) == ["Set up/Flash (12347).md"]
        pages.add(reply(*GUIDE, HOME, ROOT))
        assert len(pages) == 2

    def test_a_parent_with_no_title(self) -> None:
        pages = of(reply(12347, None, HOME, ROOT, (12340, "..")))
        assert list(pages.listing()) == ["no title (12340)/no title (12347).md"]


class TestAChange:
    """Verify a page says whether it differs from the one that ish holds."""

    def test_only_another_version_title_or_place_is_one(self) -> None:
        page = reply(12347, "Flash", HOME, ROOT, version=2)
        pages = of(page)
        assert not pages.add(page)
        assert pages.add(reply(12347, "Flash", HOME, ROOT, version=3))
        assert pages.add(reply(12347, "Flash it", HOME, ROOT, version=3))
        assert pages.add(reply(12347, "Flash it", HOME, ROOT, GUIDE, version=3))
        assert pages.add(reply(12347, "Flash it", HOME, ROOT, GUIDE, version=2))

    def test_a_copy_keeps_the_first_one_as_it_is(self) -> None:
        pages = of(reply(*GUIDE, HOME, ROOT))
        made = pages.copy()
        made.add(reply(12347, "Flash", HOME, ROOT, GUIDE))
        assert (len(pages), len(made)) == (1, 2)
        assert len(pages.listing()) == 1


class TestAPlaceThatIsNotValid:
    """Verify a page with no place in the tree gives no list."""

    def test_a_page_that_is_not_below_the_root(self) -> None:
        with pytest.raises(Outside, match="page 12347 is not below page 12345"):
            of(reply(12347, "Flash", HOME))

    def test_two_pages_above_each_other(self) -> None:
        """Each of the two moved, and each answer is older than one move."""
        pages = of(
            reply(12346, "A", HOME, ROOT, (12347, "B")),
            reply(12347, "B", HOME, ROOT, (12346, "A")),
        )
        with pytest.raises(PathError, match="has more than 100 pages above it"):
            pages.listing()

    def test_too_many_pages(self, monkeypatch) -> None:
        monkeypatch.setattr(limits, "PAGES", 2)
        pages = of(reply(*ROOT, HOME), reply(*GUIDE, HOME, ROOT))
        pages.add(reply(*GUIDE, HOME, ROOT, version=2))
        with pytest.raises(TooLarge, match="more than 2 pages, the most that ish"):
            pages.add(reply(12347, "Flash", HOME, ROOT))

    def test_paths_that_repeat_a_long_title(self, monkeypatch) -> None:
        """The titles alone are short. Each path holds the ones above it."""
        monkeypatch.setattr(limits, "PATH_BYTES", 2**14)
        chain = [HOME, ROOT]
        pages = Pages(TREE)
        for number in range(1, 40):
            page = (number, f"{number:0150}")
            pages.add(reply(*page, *chain))
            chain.append(page)
        with pytest.raises(TooLarge, match="paths take more than .* MB, the most"):
            pages.listing()


class TestIsIn:
    """Verify which pages belong to a tree."""

    def test_a_page_of_the_tree(self) -> None:
        assert is_in(TREE, reply(12347, "Flash", HOME, ROOT))
        assert is_in(TREE, reply(*ROOT, HOME))
        assert is_in(SPACE, reply(*HOME))
        assert is_in(Tree(SITE, "demo"), reply(*HOME))

    def test_a_page_of_another_place(self) -> None:
        assert not is_in(TREE, reply(12001, "Other notes", HOME))
        assert not is_in(SPACE, reply(12001, "Other", space={"key": "OPS"}))

    @pytest.mark.parametrize(
        "other", [{"status": "trashed"}, {"status": "draft"}, {"type": "blogpost"}]
    )
    def test_other_content(self, other) -> None:
        for tree in (TREE, SPACE):
            assert not is_in(tree, reply(12347, "Flash", HOME, ROOT, **other))

    def test_a_page_above_itself_has_no_answer(self) -> None:
        with pytest.raises(PathError, match="above itself"):
            is_in(TREE, reply(12347, "Flash", ROOT, GUIDE, GUIDE))


def test_a_page_holds_its_title_as_a_path_shows_it() -> None:
    """A long title stays out of the memory, and out of the kept list."""
    pages = of(reply(12347, "a/" * 5000, HOME, ROOT))
    assert pages.held == {"12347": Page(1, "a-" * 75, "")}

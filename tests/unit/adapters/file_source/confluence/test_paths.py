"""Test the paths that ish gives the pages of a wiki."""

import pytest

from ish.adapters.file_source._names import is_name
from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._paths import (
    Outside,
    Parent,
    PathError,
    number_in,
    path_of,
)

SITE = "https://wiki.example.com"
PAGES = Tree(SITE, "DEMO", "12345")
SPACE = Tree(SITE, "DEMO")
HOME = Parent("12000", "DEMO Home")
ROOT = Parent("12345", "Handbook")
GUIDE = Parent("12346", "Install guide")


def named(title: str) -> str:
    """Return the file name of a page below the root with *title*."""
    return path_of(PAGES, "12347", title, (HOME, ROOT))


def folder(title: str) -> str:
    """Return the folder of the pages below a page with *title*."""
    parents = (HOME, ROOT, Parent("12340", title))
    return path_of(PAGES, "12347", "A", parents).removesuffix("/A (12347).md")


class TestFolders:
    """Verify the folders of a page are the titles of the pages above it."""

    def test_a_page_is_in_the_folders_of_its_parents(self) -> None:
        path = path_of(PAGES, "12347", "Flash the board", (HOME, ROOT, GUIDE))
        assert path == "Install guide/Flash the board (12347).md"

    def test_the_root_is_a_file_at_the_top(self) -> None:
        assert path_of(PAGES, "12345", "Handbook", (HOME,)) == "Handbook (12345).md"
        assert named("Notes") == "Notes (12347).md"

    def test_a_space_has_the_whole_chain(self) -> None:
        path = path_of(SPACE, "12347", "Flash the board", (HOME, ROOT))
        assert path == "DEMO Home/Handbook/Flash the board (12347).md"
        assert path_of(SPACE, "12000", "DEMO Home", ()) == "DEMO Home (12000).md"

    @pytest.mark.parametrize("parents", [(), (HOME,), (HOME, GUIDE)])
    def test_a_page_that_is_not_below_the_root_has_no_path(self, parents) -> None:
        with pytest.raises(Outside, match="page 12347 is not below page 12345"):
            path_of(PAGES, "12347", "A", parents)

    def test_two_folders_of_one_name_are_one(self) -> None:
        assert folder("A/B") == folder("A:B") == "A-B"


class TestTitles:
    """Verify a title gives one name that a path can hold."""

    @pytest.mark.parametrize(
        ("title", "name"),
        [
            ("A/B", "A-B"),
            ("C:\\hw", "C-hw"),
            ("a \\/: b", "a - b"),
            ("a\x07\x1bb", "a-b"),
            ("a\tb\n  c\xa0d", "a b c d"),
            ("..", "no title"),
            ("../../etc", "-..-etc"),
            (". .hidden", "hidden"),
            ("", "no title"),
            (" \n", "no title"),
            ("Boot \U0001f680 log", "Boot \U0001f680 log"),
            ("Kjøring på æøå", "Kjøring på æøå"),
            ("a\u202eb\u200bc", "abc"),
            ("a \u200b b", "a b"),
        ],
    )
    def test_a_title_is_cleaned(self, title: str, name: str) -> None:
        assert named(title) == f"{name} (12347).md"
        assert is_name(named(title))

    def test_a_parent_with_no_title_has_its_number(self) -> None:
        assert folder("") == folder("..") == "no title (12340)"

    def test_a_long_title_is_cut(self) -> None:
        assert named("a" * 149 + " b") == f"{'a' * 149} (12347).md"
        assert folder("a" * 400) == "a" * 150

    def test_equal_titles_give_two_files(self) -> None:
        one, two = (
            path_of(PAGES, number, "Notes", (ROOT,)) for number in ("12347", "12348")
        )
        assert one != two


class TestAChainThatIsNotValid:
    """Verify a chain that no tree of pages has gives no path."""

    @pytest.mark.parametrize(
        "parents",
        [(ROOT, GUIDE, GUIDE), (ROOT, GUIDE, ROOT), (ROOT, Parent("12347", "A"))],
    )
    def test_a_page_above_itself(self, parents) -> None:
        with pytest.raises(PathError, match="above itself"):
            path_of(PAGES, "12347", "A", parents)

    def test_too_many_parents(self, monkeypatch) -> None:
        monkeypatch.setattr(limits, "DEPTH", 3)
        chain = (HOME, ROOT, GUIDE)
        assert path_of(PAGES, "12347", "A", chain) == "Install guide/A (12347).md"
        with pytest.raises(PathError, match="more than 3 pages above it, the most"):
            path_of(PAGES, "12347", "A", (*chain, Parent("12348", "B")))


class TestTheNumberInAPath:
    """Verify the number of a page comes back from its path."""

    @pytest.mark.parametrize("title", ["Notes", "Notes (7)", "..", "1.2"])
    def test_a_path_that_ish_made(self, title: str) -> None:
        assert number_in(named(title)) == "12347"

    @pytest.mark.parametrize(
        "path",
        [
            "Notes.md",
            "Notes (12347).txt",
            "Notes (12347)/a.md",
            "Notes (012347).md",
            "Notes (\u0661).md",
            "Notes (12347).md\n",
            "(12347).md",
        ],
    )
    def test_another_path_has_none(self, path: str) -> None:
        assert number_in(path) == ""

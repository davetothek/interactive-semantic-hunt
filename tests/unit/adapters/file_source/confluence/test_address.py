"""Test the addresses that name a tree of a wiki."""

import pytest

from ish.adapters.file_source.confluence._address import Tree, tree_of
from ish.application.ports.file_source import FileSourceError

SITE = "https://wiki.example.com"
SPACE_FORM = "confluence+https://wiki.example.com/spaces/KEY"


class TestTheForms:
    """Verify each form of the address of a page tree and of a space."""

    @pytest.mark.parametrize(
        "path",
        [
            "/spaces/DEMO/pages/12345",
            "/spaces/DEMO/pages/12345/",
            "/spaces/DEMO/pages/12345/Handbook",
            "/spaces/DEMO/pages/12345/Handbook+A%2FB/more",
            "/spaces/DEMO/pages/12345/Handbook?atl=1#Flash",
        ],
    )
    def test_a_page_names_the_tree_below_it(self, path: str) -> None:
        assert tree_of(SITE + path) == Tree(SITE, "DEMO", "12345")

    @pytest.mark.parametrize("path", ["", "/", "/overview", "/overview/"])
    def test_a_space_names_each_of_its_pages(self, path: str) -> None:
        assert tree_of(f"{SITE}/spaces/DEMO{path}") == Tree(SITE, "DEMO", "")

    @pytest.mark.parametrize("key", ["~jo.doe", "%7Ejo.doe"])
    def test_a_space_can_be_the_one_of_a_person(self, key: str) -> None:
        assert tree_of(f"{SITE}/spaces/{key}").space == "~jo.doe"

    def test_a_context_path_is_a_part_of_the_site(self) -> None:
        tree = tree_of(f"{SITE}/tools/wiki/spaces/DEMO/pages/12345")
        assert tree.site == f"{SITE}/tools/wiki"
        assert tree.page("12347") == (
            f"{SITE}/tools/wiki/pages/viewpage.action?pageId=12347"
        )

    @pytest.mark.parametrize(
        ("host", "site"),
        [
            ("Wiki.Example.com", SITE),
            ("me@wiki.example.com", SITE),
            ("wiki.example.com:8443", f"{SITE}:8443"),
        ],
    )
    def test_the_host_has_one_spelling_and_no_user(self, host: str, site: str) -> None:
        assert tree_of(f"https://{host}/spaces/DEMO").site == site

    def test_the_scheme_can_be_in_capitals(self) -> None:
        assert tree_of("HTTPS://wiki.example.com/spaces/DEMO").site == SITE


class TestAnAddressThatIshCannotRead:
    """Verify the error of each other form shows the form to write."""

    @pytest.mark.parametrize(
        "path",
        [
            "/display/DEMO/Handbook",
            "/x/AbCd",
            "/pages/viewpage.action?pageId",
            "/spaces/viewspace.action",
            "/spaces/DEMO/pages",
            "/spaces/DEMO/pages/Handbook",
            "/spaces/DEMO/pages/0",
            "/spaces/DEMO/blog/2026/12/30/12345/News",
            "/spaces/DE%22MO",
            "/spaces/~jo%22%20or%20id%20=%201",
            "/spaces/",
            "",
        ],
    )
    def test_another_form_fails_with_both_right_forms(self, path: str) -> None:
        with pytest.raises(FileSourceError) as caught:
            tree_of(SITE + path)
        said = str(caught.value)
        assert f"{SPACE_FORM}/pages/NUMBER" in said
        assert f"or {SPACE_FORM} for" in said

    def test_the_form_keeps_the_context_path(self) -> None:
        with pytest.raises(FileSourceError) as caught:
            tree_of(f"{SITE}/tools/display/DEMO/Handbook")
        assert "https://wiki.example.com/tools/spaces/KEY" in str(caught.value)

    @pytest.mark.parametrize("scheme", ["http", "confluence", "confluence+ssh"])
    def test_a_scheme_that_is_not_https_fails(self, scheme: str) -> None:
        """Plain http sends the token in the clear."""
        with pytest.raises(FileSourceError) as caught:
            tree_of(f"{scheme}://wiki.example.com/spaces/DEMO")
        assert f"{SPACE_FORM}/pages/NUMBER" in str(caught.value)
        assert "https" in str(caught.value)

    @pytest.mark.parametrize(
        "host", ["", "[::1]", "wiki.example.com:port", "a'b", "a%b", "a b", "[", "a\\b"]
    )
    def test_a_host_that_no_command_can_hold_fails(self, host: str) -> None:
        with pytest.raises(FileSourceError, match="confluence\\+https://HOST/spaces/"):
            tree_of(f"https://{host}/spaces/DEMO")

    def test_a_revision_fails(self) -> None:
        with pytest.raises(FileSourceError, match="takes no revision"):
            tree_of(f"{SITE}/spaces/DEMO/pages/12345", "7")

    def test_the_error_shows_no_query(self) -> None:
        with pytest.raises(FileSourceError) as caught:
            tree_of(f"{SITE}/display/DEMO?token=secret")
        assert "secret" not in str(caught.value)

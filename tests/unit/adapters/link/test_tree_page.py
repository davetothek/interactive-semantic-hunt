"""Test that a chunk of a tree on a server links to the web page of its file."""

from pathlib import Path

import pytest

from ish.adapters.link.file_uri import FileUri
from ish.adapters.link.tree_page import TreePage, page_template
from ish.application.ports.link import LinkResolver
from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange

ROOT = Path("/data/ish/trees/fw")


def _chunk(relative: str, start: int = 40, end: int = 52) -> Chunk:
    return Chunk(ROOT / relative, "t", "function", "c", "wdt_init", start, end)


def _page(url: str, kind: str = "git", revision: str = "") -> str:
    template = page_template(url, kind, revision)
    return TreePage({ROOT: template}, FileUri()).link(_chunk("src/my wdt.c"))


class TestHosts:
    """Verify the page of each known host, with and without a revision."""

    @pytest.mark.parametrize(
        ("url", "revision", "page"),
        [
            (
                "https://github.com/acme/fw.git",
                "",
                "https://github.com/acme/fw/blob/HEAD/src/my%20wdt.c#L40-L52",
            ),
            (
                "https://github.example.com/hw/fw/",
                "release/2.1",
                "https://github.example.com/hw/fw/blob/release/2.1/src/my%20wdt.c"
                "#L40-L52",
            ),
            (
                "https://user@gitlab.com/group/sub/fw.git",
                "v1",
                "https://gitlab.com/group/sub/fw/-/blob/v1/src/my%20wdt.c#L40-52",
            ),
            (
                "https://bitbucket.org/acme/fw.git",
                "",
                "https://bitbucket.org/acme/fw/src/HEAD/src/my%20wdt.c#lines-40:52",
            ),
            (
                "https://bitbucket.example.com/scm/HW/fw.git",
                "",
                "https://bitbucket.example.com/projects/HW/repos/fw/browse/"
                "src/my%20wdt.c#40-52",
            ),
            (
                "https://git.example.com/bitbucket/scm/HW/fw.git",
                "",
                "",
            ),
            (
                "https://bitbucket.example.com/bitbucket/scm/HW/fw.git",
                "refs/heads/main",
                "https://bitbucket.example.com/bitbucket/projects/HW/repos/fw/"
                "browse/src/my%20wdt.c?at=refs%2Fheads%2Fmain#40-52",
            ),
            (
                "https://gerrit.example.com/a/hw/fw",
                "",
                "https://gerrit.example.com/plugins/gitiles/hw/fw/+/HEAD/"
                "src/my%20wdt.c#40",
            ),
            (
                "https://android.googlesource.com/platform/fw",
                "main",
                "https://android.googlesource.com/platform/fw/+/main/src/my%20wdt.c#40",
            ),
            (
                "https://codeberg.org/acme/fw.git",
                "main",
                "https://codeberg.org/acme/fw/src/branch/main/src/my%20wdt.c#L40-L52",
            ),
            (
                "https://gitea.example.com/acme/fw",
                "0123456789abcdef0123456789abcdef01234567",
                "https://gitea.example.com/acme/fw/src/commit/"
                "0123456789abcdef0123456789abcdef01234567/src/my%20wdt.c#L40-L52",
            ),
            ("https://forgejo.example.com/acme/fw", "", ""),
            ("https://git.example.com/acme/fw.git", "main", ""),
            ("ssh://git@github.com/acme/fw.git", "", ""),
        ],
    )
    def test_the_page_of_a_git_host(self, url, revision, page) -> None:
        assert _page(url, revision=revision) == page

    def test_a_subversion_file_is_its_own_page(self) -> None:
        assert _page("https://svn.example.com/hw/trunk/", "svn") == (
            "https://svn.example.com/hw/trunk/src/my%20wdt.c"
        )

    def test_a_subversion_revision_pegs_the_page(self) -> None:
        assert _page("https://svn.example.com/hw/trunk", "svn", "48211") == (
            "https://svn.example.com/hw/trunk/src/my%20wdt.c?p=48211"
        )

    def test_a_subversion_server_without_http_has_no_page(self) -> None:
        assert page_template("svn://svn.example.com/hw", "svn") == ""

    @pytest.mark.parametrize(
        ("url", "site"),
        [
            (
                "https://wiki.example.com/spaces/DEMO/pages/12345/Handbook",
                "https://wiki.example.com",
            ),
            ("https://wiki.example.com/spaces/DEMO", "https://wiki.example.com"),
            (
                "https://me@wiki.example.com:8443/tools/wiki/spaces/DEMO",
                "https://wiki.example.com:8443/tools/wiki",
            ),
        ],
    )
    def test_a_page_of_a_wiki_has_its_number(self, url, site) -> None:
        assert page_template(url, "confluence") == (
            f"{site}/pages/viewpage.action?pageId={{number}}"
        )

    def test_an_address_that_names_no_tree_of_a_wiki_has_no_page(self) -> None:
        url = "https://wiki.example.com/display/DEMO"
        assert page_template(url, "confluence") == ""

    def test_a_kind_of_an_extension_has_no_page(self) -> None:
        assert page_template("https://github.com/acme/hw", "wiki", "3") == ""


class TestTreePage:
    """Verify a chunk of a tree links to its page, and every other chunk as before."""

    def test_satisfies_the_port(self) -> None:
        assert isinstance(TreePage({}, FileUri()), LinkResolver)

    def test_a_template_gives_the_page(self) -> None:
        links = TreePage({ROOT: "https://web/{path}?l={start}&e={end}"}, FileUri())
        assert links.link(_chunk("a/b.c")) == "https://web/a/b.c?l=40&e=52"

    def test_a_tree_with_no_template_gives_no_link(self) -> None:
        assert TreePage({ROOT: ""}, FileUri()).link(_chunk("a.c")) == ""

    def test_a_chunk_on_the_disk_links_as_before(self) -> None:
        chunk = Chunk(Path("/srv/a.c"), "t", "function", "c", "f", 3, 3)
        assert TreePage({ROOT: "https://web/{path}"}, FileUri()).link(chunk) == (
            "file:///srv/a.c#L3"
        )

    def test_a_slide_links_to_the_page_and_the_marker(self) -> None:
        chunk = Chunk(
            ROOT / "deck.pptx", "t", "slide", "pptx", "s", 1, 1, SlideRange(4, 4)
        )
        links = TreePage({ROOT: "https://web/{path}#L{start}"}, FileUri())
        assert links.link(chunk) == "https://web/deck.pptx#document"

    def test_a_document_read_as_one_chunk_links_no_lines(self) -> None:
        """A PDF of more than max_chunks chunks kept the line anchor #L1."""
        chunk = Chunk(ROOT / "big.pdf", "t", "file", "pdf", "big.pdf", 1, 900)
        template = "https://web/{path}#L{start}-L{end}"
        links = TreePage({ROOT: template}, FileUri(), frozenset({"pdf"}))
        assert links.link(chunk) == "https://web/big.pdf#document"

    @pytest.mark.parametrize(
        ("relative", "page"),
        [
            ("Install guide/Flash the board (12347).md", "12347"),
            ("Release 1.2 (12348).md", "12348"),
            ("Notes (draft) (12349)", "12349"),
        ],
    )
    def test_a_template_gives_the_number_of_the_file_name(self, relative, page) -> None:
        template = "https://wiki.example.com/pages/viewpage.action?pageId={number}"
        links = TreePage({ROOT: template}, FileUri())
        assert links.link(_chunk(relative)) == template.replace("{number}", page)

    @pytest.mark.parametrize(
        "relative",
        [
            "Notes.md",
            "Notes (draft).md",
            "Notes (12345) old.md",
            "Notes (12345)/Notes.md",
            "Notes (\u0661\u0662).md",
            "Notes ().md",
        ],
    )
    def test_a_file_name_with_no_number_gives_no_link(self, relative) -> None:
        links = TreePage({ROOT: "https://web/{number}/{path}"}, FileUri())
        assert links.link(_chunk(relative)) == ""

    def test_a_template_with_no_number_asks_for_none(self) -> None:
        links = TreePage({ROOT: "https://web/{path}"}, FileUri())
        assert links.link(_chunk("{number}.md")) == "https://web/%7Bnumber%7D.md"

    def test_a_document_with_a_number_links_to_its_page(self) -> None:
        chunk = Chunk(
            ROOT / "deck (12345).pptx",
            "t",
            "slide",
            "pptx",
            "s",
            1,
            1,
            SlideRange(4, 4),
        )
        links = TreePage({ROOT: "https://web/{number}#L{start}"}, FileUri())
        assert links.link(chunk) == "https://web/12345#document"

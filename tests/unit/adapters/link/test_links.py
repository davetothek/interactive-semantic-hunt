"""Test that a link opens the source of a chunk at its location."""

from dataclasses import replace
from pathlib import Path

from ish import bootstrap
from ish.adapters.link.base_url import BaseUrl
from ish.adapters.link.file_uri import FileUri
from ish.adapters.parser import PARSERS, documents
from ish.application.ports.link import LinkResolver
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange
from ish.settings import Settings

DOCUMENTS = documents(PARSERS)


def _chunk(path: str, start: int = 120, end: int = 164) -> Chunk:
    return Chunk(Path(path), "t", "section", "asciidoc", "s", start, end)


class TestFileUri:
    def test_the_file_uri_carries_the_line_fragment(self) -> None:
        link = FileUri().link(_chunk("/srv/docs/spec/a.adoc"))
        assert link == "file:///srv/docs/spec/a.adoc#L120-164"

    def test_a_space_in_the_path_is_escaped(self) -> None:
        link = FileUri().link(_chunk("/srv/docs/my spec.adoc", 3, 3))
        assert link == "file:///srv/docs/my%20spec.adoc#L3"


class TestADocumentLinksNoLines:
    """A document of more than max_chunks chunks linked to lines it does not have.

    ``CountLimited`` reads such a file as one chunk with lines and no
    place, so its link was ``#L1-900``, and Neovim opened the bytes of
    the PDF at line 1. Its language says that it is a document, and its
    link carries the marker ``#document`` in place of lines.
    """

    BIG = Chunk(Path("/specs/big.pdf"), "t", "file", "pdf", "big.pdf", 1, 900)
    PAGE = Chunk(
        Path("/specs/fips.pdf"), "t", "section", "pdf", "AES", 1, 9, PageRange(4, 5)
    )

    def test_a_document_with_no_place_links_the_marker(self) -> None:
        assert FileUri(DOCUMENTS).link(self.BIG) == "file:///specs/big.pdf#document"

    def test_a_document_with_a_place_links_its_place(self) -> None:
        assert FileUri(DOCUMENTS).link(self.PAGE) == "file:///specs/fips.pdf#page=4"

    def test_a_text_file_keeps_its_lines(self) -> None:
        link = FileUri(DOCUMENTS).link(_chunk("/workspace/a.adoc"))
        assert link == "file:///workspace/a.adoc#L120-164"

    def test_a_published_document_links_the_marker(self) -> None:
        links = BaseUrl("https://docs.example.com", Path("/specs"), DOCUMENTS)
        assert links.link(self.BIG) == "https://docs.example.com/big.pdf#document"
        assert links.link(replace(self.BIG, path=Path("/other/big.pdf"))) == (
            "file:///other/big.pdf#document"
        )

    def test_the_wiring_names_the_documents_of_the_registry(self) -> None:
        for settings in (Settings(), Settings(link_base="https://docs.example.com")):
            links = bootstrap.build_link_resolver(settings, Path("/specs"))
            assert links.link(self.BIG).endswith("big.pdf#document")


class TestBaseUrl:
    def test_the_path_is_taken_from_the_root(self) -> None:
        links = BaseUrl("https://docs.example.com/tree/", Path("/srv/docs"))
        assert (
            links.link(_chunk("/srv/docs/spec/a b.adoc"))
            == "https://docs.example.com/tree/spec/a%20b.adoc#L120-164"
        )

    def test_a_chunk_outside_the_root_links_to_its_file(self) -> None:
        links = BaseUrl("https://docs.example.com", Path("/srv/docs"))
        assert links.link(_chunk("/elsewhere/a.adoc")) == (
            "file:///elsewhere/a.adoc#L120-164"
        )


class TestWiring:
    def test_no_base_links_to_files(self) -> None:
        links = bootstrap.build_link_resolver(Settings(), Path("/srv/docs"))
        assert isinstance(links, FileUri)
        assert isinstance(links, LinkResolver)

    def test_a_base_links_to_it(self) -> None:
        settings = Settings(link_base="https://docs.example.com")
        links = bootstrap.build_link_resolver(settings, Path("/srv/docs"))
        assert isinstance(links, BaseUrl)
        assert links.link(_chunk("/srv/docs/a.adoc")).startswith(
            "https://docs.example.com/a.adoc#"
        )

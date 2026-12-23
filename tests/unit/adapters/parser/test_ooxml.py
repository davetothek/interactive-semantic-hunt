"""Test the reader of Office Open XML packages that the Office parsers share."""

import io
import zipfile
from pathlib import Path

import pytest

from ish.adapters.parser import _ooxml
from ish.adapters.parser._ooxml import (
    Rendering,
    iter_part,
    main_part,
    open_package,
    parse_part,
    read_file,
    read_part,
    relationships,
    row_line,
    row_pieces,
)
from ish.application.ports.parser import ParseError
from ish.domain.location import Section
from tests.unit.adapters.parser.ooxml_files import main_rels, package, rels


def opened(parts: dict[str, str | bytes]) -> zipfile.ZipFile:
    return open_package(package(parts))


class TestThePackage:
    """Verify a package opens, and a file that is not one fails."""

    def test_a_file_that_is_not_a_zip_fails(self) -> None:
        """An encrypted Office file is an OLE file, not a zip."""
        with pytest.raises(ParseError, match="not an Office Open XML package"):
            open_package(b"\xd0\xcf\x11\xe0 encrypted")

    def test_the_main_part_is_named_by_the_package_relationships(self) -> None:
        assert main_part(opened({"_rels/.rels": main_rels("word/doc.xml")})) == (
            "word/doc.xml"
        )

    def test_a_package_with_no_main_part_fails(self) -> None:
        with pytest.raises(ParseError, match="names no main document"):
            main_part(opened({"other.xml": "<a/>"}))

    def test_a_file_that_cannot_be_read_fails(self, tmp_path: Path) -> None:
        with pytest.raises(ParseError, match="Cannot read"):
            read_file(tmp_path / "gone.docx")


class TestReadingAPart:
    """Verify a part is read within its limits."""

    def test_a_part_the_package_lacks_is_none(self) -> None:
        assert read_part(opened({"a.xml": "<a/>"}), "b.xml") is None
        assert parse_part(opened({"a.xml": "<a/>"}), "b.xml") is None

    def test_an_entry_named_with_backslashes_and_capitals_is_found(self) -> None:
        """One writer names its entries ``xl\\SharedStrings.xml``."""
        found = opened({"xl\\SharedStrings.xml": "<sst/>"})
        assert read_part(found, "xl/sharedstrings.xml") == b"<sst/>"

    def test_a_part_larger_than_the_limit_fails(self, monkeypatch) -> None:
        """A zip entry can declare a false size, so the read itself stops."""
        monkeypatch.setattr(_ooxml, "MAX_PART_BYTES", 8)
        with pytest.raises(ParseError, match="holds more than"):
            read_part(opened({"a.xml": "<a>123456789</a>"}), "a.xml")

    def test_a_part_that_declares_a_document_type_fails(self) -> None:
        """Entities of a document type are how a small file expands."""
        bomb = '<!DOCTYPE a [<!ENTITY x "xxxx">]><a>&x;&x;</a>'
        with pytest.raises(ParseError, match="declares a document type"):
            parse_part(opened({"a.xml": bomb}), "a.xml")

    def test_a_part_that_is_not_xml_fails(self) -> None:
        with pytest.raises(ParseError, match="is not XML"):
            parse_part(opened({"a.xml": "<a>"}), "a.xml")

    def test_a_damaged_entry_fails(self) -> None:
        data = bytearray(package({"a.xml": "<a>" + "x" * 64 + "</a>"}))
        # The data of the first entry starts after its header and its name.
        data[30 + len("a.xml") + 2] ^= 0xFF
        damaged = zipfile.ZipFile(io.BytesIO(bytes(data)))
        with pytest.raises(ParseError, match="Cannot read the part a.xml"):
            read_part(damaged, "a.xml")

    def test_data_that_does_not_decompress_fails(self) -> None:
        data = bytearray(package({"a.xml": "<a>" + "x" * 64 + "</a>"}))
        # The first byte of the data names a kind of block that deflate lacks.
        data[30 + len("a.xml")] = 0x07
        with pytest.raises(ParseError, match="Cannot read the part a.xml"):
            read_part(open_package(bytes(data)), "a.xml")

    def test_an_entry_of_an_unknown_version_of_zip_fails(self) -> None:
        data = bytearray(package({"a.xml": "<a/>"}))
        data[data.index(b"PK\x01\x02") + 6] = 0xFA
        with pytest.raises(ParseError, match="not an Office Open XML package"):
            open_package(bytes(data))

    def test_an_entry_name_that_does_not_decode_fails(self) -> None:
        data = bytearray(package({"a.xml": "<a/>"}))
        entry = data.index(b"PK\x01\x02")
        # Bit 11 of the flags says that the name is UTF-8.
        data[entry + 9] |= 0x08
        data[entry + 46] = 0x97
        with pytest.raises(ParseError, match="not an Office Open XML package"):
            open_package(bytes(data))


class TestWhatOnePackageMayCost:
    """Verify the parts read from one package stop at a limit together.

    A small file can name one large part thousands of times, or hold
    thousands of large parts, each within the limit of one part.
    """

    def test_a_part_read_many_times_counts_each_time(self, monkeypatch) -> None:
        monkeypatch.setattr(_ooxml, "MAX_PACKAGE_BYTES", 35)
        monkeypatch.setattr(_ooxml, "MAX_RATIO", 0)
        found = opened({"a.xml": "<a>12345</a>"})
        assert read_part(found, "a.xml") == read_part(found, "a.xml")
        with pytest.raises(ParseError, match="The parts of the file hold more than"):
            read_part(found, "a.xml")

    def test_a_part_the_package_lacks_counts_its_name(self, monkeypatch) -> None:
        """A deck can list one missing slide with a name of 10 MB many times."""
        monkeypatch.setattr(_ooxml, "MAX_PACKAGE_BYTES", 25)
        monkeypatch.setattr(_ooxml, "MAX_RATIO", 0)
        found = opened({"a.xml": "<a/>"})
        assert read_part(found, "0123456789") is None
        assert read_part(found, "0123456789") is None
        with pytest.raises(ParseError, match="The parts of the file hold more than"):
            read_part(found, "0123456789")

    def test_a_part_is_new_once_under_every_spelling(self) -> None:
        """A small file can name one sheet thousands of times."""
        found = open_package(package({"x/a.xml": "<a/>", "x/b.xml": "<b/>"}))
        names = ["x/a.xml", "x/a.xml", "X/A.xml", "x\\a.xml", "x/b.xml"]
        assert [found.is_new(name) for name in names] == [True, *[False] * 3, True]

    def test_the_parts_a_package_lacks_are_one_part(self) -> None:
        found = open_package(package({"a.xml": "<a/>"}))
        assert [found.is_new(name) for name in ("b.xml", "c.xml")] == [True, False]

    def test_a_large_file_may_hold_more(self, monkeypatch) -> None:
        """The limit grows with the file, so no real workbook meets it."""
        monkeypatch.setattr(_ooxml, "MAX_PACKAGE_BYTES", 0)
        found = opened({"a.xml": "<a>" + "x" * 1_000 + "</a>"})
        assert len(read_part(found, "a.xml") or b"") == 1_007

    @pytest.mark.parametrize("xml", ["<a><b/><b/><b/></a>", '<a c="1" d="2" e="3"/>'])
    def test_a_tree_of_too_many_nodes_fails(self, monkeypatch, xml: str) -> None:
        """An element of 4 bytes takes 95 bytes of memory, an attribute more."""
        monkeypatch.setattr(_ooxml, "MAX_NODES", 3)
        assert parse_part(opened({"a.xml": "<a><b/></a>"}), "a.xml") is not None
        with pytest.raises(ParseError, match="more than 3 elements and attributes"):
            parse_part(opened({"a.xml": xml}), "a.xml")

    def test_a_part_is_found_without_a_walk_of_the_entries(self, monkeypatch) -> None:
        """A deck of 30,000 slides looks for 30,000 parts that it lacks."""
        found = opened({"A.xml": "<a/>", "b.xml": "<b/>"})

        def refuse(package: zipfile.ZipFile) -> list[str]:
            raise AssertionError("each lookup walks the entries")

        monkeypatch.setattr(zipfile.ZipFile, "namelist", refuse)
        assert read_part(found, "a.xml") == b"<a/>"
        assert read_part(found, "b.xml") == b"<b/>"
        assert read_part(found, "c.xml") is None


def tree(package: zipfile.ZipFile) -> list[str]:
    """Return each tag of the part ``s.xml``, read as one tree."""
    root = parse_part(package, "s.xml")
    return [node.tag for node in root.iter()] if root is not None else []


def rows(package: zipfile.ZipFile) -> list[str]:
    """Return the tag of each row of the part ``s.xml``, read a row at a time."""
    return [row.tag for row in iter_part(package, "s.xml", "row")]


@pytest.mark.parametrize("read", [tree, rows])
class TestXmlThatCostsTooMuch:
    """Verify each reader of a part stops at the bounds of a part.

    A few kilobytes of XML can take gigabytes in the parser.
    """

    @pytest.mark.parametrize(
        "xml",
        [
            '<s xmlns:x="12345678901"><row/></s>',
            "<s xmlns='12345678901'><row/></s>",
            '<s xmlns:x\n=\n"12345678901"><row/></s>',
            '<s xmlns:x="1" xmlns:y="12345678901"><row/></s>',
        ],
    )
    @pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
    def test_a_long_namespace_address_fails(
        self, monkeypatch, read, xml: str, encoding: str
    ) -> None:
        """The parser writes the address into each name under it."""
        monkeypatch.setattr(_ooxml, "MAX_ADDRESS", 10)
        with pytest.raises(ParseError, match="an address of more than 10 bytes"):
            read(opened({"s.xml": xml.encode(encoding)}))

    def test_an_address_in_the_limit_and_a_text_about_one_are_read(
        self, monkeypatch, read
    ) -> None:
        monkeypatch.setattr(_ooxml, "MAX_ADDRESS", 10)
        xml = '<s xmlns:x="1234567890"><row>xmlns="1</row><row>2345678901</row></s>'
        assert "row" in read(opened({"s.xml": xml}))

    @pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be"])
    def test_a_document_type_after_white_space_fails(self, read, encoding: str) -> None:
        bomb = " " * 5_000 + '<!DOCTYPE s [<!ENTITY x "xx">]><s><row>&x;</row></s>'
        data = bomb.encode(encoding)
        if encoding == "utf-16-be":
            data = b"\xfe\xff" + data
        with pytest.raises(ParseError, match="declares a document type"):
            read(opened({"s.xml": data}))

    @pytest.mark.parametrize(
        "xml",
        [
            "<s><b/><b/><b/></s>",
            '<s><row a="" b="" c=""/></s>',
        ],
    )
    def test_too_many_nodes_at_once_fail(self, monkeypatch, read, xml: str) -> None:
        monkeypatch.setattr(_ooxml, "MAX_NODES", 3)
        with pytest.raises(ParseError, match="more than 3 elements and attributes"):
            read(opened({"s.xml": xml}))

    @pytest.mark.parametrize(
        "xml",
        [
            "<s><a/><b/><c/></s>",
            '<s a="" b=""><row c=""/></s>',
            '<s xmlns:x="1"><x:a/><a xmlns="2"/><a/></s>',
        ],
    )
    def test_too_many_different_names_fail(self, monkeypatch, read, xml: str) -> None:
        """The parser keeps each name with its address for the whole part."""
        monkeypatch.setattr(_ooxml, "MAX_NAMES", 3)
        with pytest.raises(ParseError, match="more than 3 different names"):
            read(opened({"s.xml": xml}))

    def test_a_tag_of_too_many_attributes_fails(self, monkeypatch, read) -> None:
        """The parser builds every attribute of a tag before it gives the tag."""
        monkeypatch.setattr(_ooxml, "MAX_NAMES", 4)
        wide = " " * 65_536
        few = f'<s{wide}a="" b=""><row/></s>'
        assert "row" in read(opened({"s.xml": few}))
        many = f'<s{wide}a="" b="" c="" d="" e=""><row/></s>'
        with pytest.raises(ParseError, match="has more than 4 attributes"):
            read(opened({"s.xml": many}))


class TestTheEncodingOfAPart:
    """Verify a part is read as UTF-8 or UTF-16, the two that OPC allows."""

    def test_a_part_in_utf_16_is_read(self) -> None:
        xml = '<?xml version="1.0" encoding="UTF-16"?><s><row>\u00e9</row></s>'
        found = opened({"s.xml": xml.encode("utf-16")})
        assert [row.text for row in iter_part(found, "s.xml", "row")] == ["\u00e9"]

    def test_a_part_that_is_not_utf_16_fails(self) -> None:
        with pytest.raises(ParseError, match="is not UTF-16"):
            parse_part(opened({"s.xml": b"\xff\xfe<"}), "s.xml")

    @pytest.mark.parametrize("name", ["latin-1", "cp037"])
    def test_a_part_in_another_encoding_fails(self, name: str) -> None:
        """Another encoding can hide a document type from the search for one."""
        xml = f'<?xml version="1.0" encoding="{name}"?><s>\u00e9</s>'
        with pytest.raises(ParseError, match="is not XML"):
            parse_part(opened({"s.xml": xml.encode(name)}), "s.xml")


class TestIteratingAPart:
    """Verify a large part is read one element at a time."""

    def test_a_row_that_was_read_no_longer_counts(self, monkeypatch) -> None:
        """A sheet of 64 MB has more nodes than one tree may hold."""
        monkeypatch.setattr(_ooxml, "MAX_NODES", 12)
        monkeypatch.setattr(_ooxml, "_SLICE", 8)
        xml = "<s>" + "<row><a/><b><row/></b><c/></row>" * 4 + "</s>"
        assert len(list(iter_part(opened({"s.xml": xml}), "s.xml", "row"))) == 8

    def test_each_element_of_the_tag_is_yielded(self) -> None:
        found = opened({"s.xml": "<s><row>1</row><other/><row>2</row></s>"})
        assert [row.text for row in iter_part(found, "s.xml", "row")] == ["1", "2"]

    def test_a_missing_part_yields_nothing(self) -> None:
        assert list(iter_part(opened({}), "s.xml", "row")) == []

    def test_a_part_that_is_not_xml_fails(self) -> None:
        with pytest.raises(ParseError, match="is not XML"):
            list(iter_part(opened({"s.xml": "<s><row>"}), "s.xml", "row"))


class TestRelationships:
    """Verify a relationship names the part it points at."""

    def test_targets_resolve_against_the_folder_of_the_part(self) -> None:
        found = opened(
            {
                "ppt/slides/_rels/slide1.xml.rels": rels(
                    ("rN", "notesSlide", "../notesSlides/notesSlide1.xml"),
                    ("rA", "image", "/ppt/media/image1.png"),
                )
            }
        )
        assert relationships(found, "ppt/slides/slide1.xml") == {
            "rN": (f"{_RELS}/notesSlide", "ppt/notesSlides/notesSlide1.xml"),
            "rA": (f"{_RELS}/image", "ppt/media/image1.png"),
        }

    def test_an_external_target_is_left_out(self) -> None:
        external = (
            f'<Relationships xmlns="{_PACKAGE}">'
            '<Relationship Id="rL" Type="t" Target="https://example.invalid" '
            'TargetMode="External"/></Relationships>'
        )
        found = opened({"word/_rels/document.xml.rels": external})
        assert relationships(found, "word/document.xml") == {}

    def test_a_part_with_no_relationships_has_none(self) -> None:
        assert relationships(opened({}), "word/document.xml") == {}


_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"


class TestRows:
    """Verify a table row is one line, and rows divide under a limit."""

    def test_a_row_is_one_line(self) -> None:
        assert row_line(["a", "two\nlines", ""]) == "| a | two lines |  |"

    def test_rows_divide_under_the_limit_with_the_head_counted(self) -> None:
        rows = ["x" * 9] * 5
        assert row_pieces("h" * 9, rows, 30) == [range(0, 2), range(2, 4), range(4, 5)]

    def test_a_row_longer_than_the_limit_stands_alone(self) -> None:
        assert row_pieces("h", ["x" * 50, "y"], 10) == [range(0, 1), range(1, 2)]

    def test_no_rows_give_no_piece(self) -> None:
        assert row_pieces("h", [], 10) == []


class TestReadFile:
    """Verify a parser that opens its file itself reads no more than the scan."""

    def test_a_file_past_the_bound_fails(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(_ooxml, "MAX_FILE_BYTES", 10)
        target = tmp_path / "a.docx"
        target.write_bytes(b"x" * 10)
        assert read_file(target) == b"x" * 10
        target.write_bytes(b"x" * 11)
        with pytest.raises(ParseError, match="more than 10 bytes"):
            read_file(target)


class TestRendering:
    """Verify each chunk takes the next lines of the text a parser writes."""

    def test_lines_follow_on_and_white_space_gives_no_chunk(self) -> None:
        rendering = Rendering(Path("a.docx"), "docx")
        rendering.add("one\ntwo", "section", "A", Section("1", "A"))
        rendering.add(" \n", "section", "B", Section("2", "B"))
        rendering.add("three\n", "section", "C", Section("3", "C"))
        first, second = rendering.chunks
        assert (first.start_line, first.end_line, first.text) == (1, 2, "one\ntwo\n")
        assert (second.start_line, second.end_line) == (3, 3)
        assert (second.language, second.location) == ("docx", Section("3", "C"))

    def test_chunks_past_the_limit_of_text_fail(self, monkeypatch) -> None:
        """Each chunk counts, with the line break that ends it."""
        monkeypatch.setattr(_ooxml, "MAX_TEXT_CHARS", 8)
        rendering = Rendering(Path("a.docx"), "docx")
        rendering.add("one", "section", "A", Section("1", "A"))
        rendering.add("two", "section", "B", Section("2", "B"))
        with pytest.raises(ParseError, match="more than 8 characters"):
            rendering.add("x", "section", "C", Section("3", "C"))
        assert len(rendering.chunks) == 2

    def test_the_limit_is_far_above_a_part(self) -> None:
        """A workbook may show as much text as one part holds, and its lines more."""
        assert _ooxml.MAX_TEXT_CHARS >= 2 * _ooxml.MAX_PART_BYTES

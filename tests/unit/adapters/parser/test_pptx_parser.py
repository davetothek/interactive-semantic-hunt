"""Test the PowerPoint parser against small presentations built in memory."""

from io import BytesIO
from pathlib import Path
from weakref import WeakSet
from zipfile import ZipFile

import pytest

from ish.adapters.parser import _ooxml
from ish.adapters.parser import pptx as pptx_module
from ish.adapters.parser.pptx import PptxParser
from ish.application.ports.parser import BinaryParser, ParseError
from ish.domain.location import SlideRange
from tests.unit.adapters.parser.ooxml_files import (
    linked,
    main_rels,
    package,
    pptx,
    shape,
    slide_table,
)

DECK = Path("deck.pptx")


@pytest.fixture()
def parser() -> PptxParser:
    return PptxParser()


def texts(parser: PptxParser, data: bytes) -> list[str]:
    return [chunk.text for chunk in parser.parse_bytes(DECK, data)]


class TestIdentity:
    """Verify the parser reads bytes and claims the PowerPoint suffixes."""

    def test_satisfies_the_binary_port(self, parser: PptxParser) -> None:
        assert isinstance(parser, BinaryParser)
        assert parser.language == "pptx"

    def test_claims_presentations_templates_and_shows(self, parser) -> None:
        assert parser.suffixes == {
            ".pptx",
            ".pptm",
            ".potx",
            ".potm",
            ".ppsx",
            ".ppsm",
        }

    def test_parse_reads_the_file_itself(self, tmp_path: Path) -> None:
        path = tmp_path / "deck.pptx"
        path.write_bytes(pptx([shape("Hello.")]))
        (chunk,) = PptxParser().parse(path, "")
        assert chunk.text == "Hello.\n"


class TestSlides:
    """Verify each slide is one chunk, located and named by the slide."""

    def test_each_slide_is_a_chunk_numbered_as_it_shows(self, parser) -> None:
        data = pptx(
            [
                shape("Clock tree", placeholder="title") + shape("The PLL."),
                "",
                shape("No title here."),
            ]
        )
        chunks = parser.parse_bytes(DECK, data)
        assert [(c.kind, c.symbol, c.location.render()) for c in chunks] == [
            ("slide", "Clock tree", "#slide=1"),
            ("slide", "Slide 3", "#slide=3"),
        ]
        assert chunks[1].place == SlideRange(3, 3)
        assert [(c.start_line, c.end_line) for c in chunks] == [(1, 2), (3, 3)]

    def test_the_title_comes_first_whatever_the_order(self, parser) -> None:
        data = pptx(
            [
                shape("Body one.", "Body two.", placeholder="body")
                + shape("Reset", placeholder="ctrTitle")
            ]
        )
        assert texts(parser, data) == ["Reset\nBody one.\nBody two.\n"]

    def test_number_date_and_footer_are_left_out(self, parser) -> None:
        data = pptx(
            [
                shape("Gain")
                + shape("7", placeholder="sldNum")
                + shape("2026-12-03", placeholder="dt")
                + shape("Confidential", placeholder="ftr")
            ]
        )
        assert texts(parser, data) == ["Gain\n"]

    def test_a_group_and_a_choice_are_opened(self, parser) -> None:
        data = pptx(
            [
                f"<p:grpSp>{shape('In a group.')}</p:grpSp>"
                f"<mc:AlternateContent><mc:Choice>{shape('Chosen.')}</mc:Choice>"
                f"<mc:Fallback>{shape('Fallback.')}</mc:Fallback>"
                "</mc:AlternateContent>"
            ]
        )
        assert texts(parser, data) == ["In a group.\nChosen.\n"]

    def test_breaks_and_fields_are_read(self, parser) -> None:
        paragraph = (
            "<a:p><a:r><a:t>one</a:t></a:r><a:br/><a:r><a:t>two</a:t></a:r>"
            "<a:fld><a:t> three</a:t></a:fld><a:endParaRPr/></a:p><a:p/>"
        )
        data = pptx(
            [
                f"<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr><p:txBody>{paragraph}</p:txBody></p:sp>"
            ]
        )
        assert texts(parser, data) == ["one\ntwo three\n"]


class TestTablesDiagramsAndNotes:
    """Verify a table, a SmartArt diagram, and the notes join their slide."""

    def test_a_table_is_one_row_to_a_line(self, parser) -> None:
        data = pptx(
            [shape("Regs", placeholder="title") + slide_table(("A", "B"), ("1", "2"))]
        )
        assert texts(parser, data) == ["Regs\n| A | B |\n| 1 | 2 |\n"]

    def test_the_nodes_of_a_diagram_are_read(self, parser) -> None:
        frame = (
            "<p:graphicFrame><a:graphic><a:graphicData>"
            '<dgm:relIds r:dm="rD"/></a:graphicData></a:graphic></p:graphicFrame>'
        )
        points = (
            '<dgm:pt type="doc"><dgm:t><a:p><a:r><a:t>Doc</a:t></a:r></a:p></dgm:t>'
            "</dgm:pt>"
            "<dgm:pt><dgm:t><a:p><a:r><a:t>Plan</a:t></a:r></a:p></dgm:t></dgm:pt>"
            '<dgm:pt type="parTrans"><dgm:t><a:p><a:r><a:t>x</a:t></a:r></a:p></dgm:t>'
            "</dgm:pt>"
            '<dgm:pt type="asst"><dgm:t><a:p><a:r><a:t>Review</a:t></a:r></a:p>'
            "</dgm:t></dgm:pt>"
        )
        data = pptx([shape("Process") + frame], diagrams={1: points})
        assert texts(parser, data) == ["Process\nPlan\nReview\n"]

    def test_a_frame_with_no_table_and_no_diagram_adds_nothing(self, parser) -> None:
        chart = (
            "<p:graphicFrame><a:graphic><a:graphicData/></a:graphic></p:graphicFrame>"
        )
        lost = (
            "<p:graphicFrame><a:graphic><a:graphicData>"
            '<dgm:relIds r:dm="rGone"/></a:graphicData></a:graphic></p:graphicFrame>'
        )
        assert texts(parser, pptx([shape("Chart") + chart + lost])) == ["Chart\n"]

    def test_the_notes_come_last(self, parser) -> None:
        notes = shape("Say this slowly.", placeholder="body") + shape(
            "3", placeholder="sldNum"
        )
        data = pptx([shape("Watchdog", placeholder="title")], notes={1: notes})
        assert texts(parser, data) == ["Watchdog\nNotes:\nSay this slowly.\n"]


class TestNesting:
    """Verify a depth that no PowerPoint file has costs no more than its text."""

    def test_groups_of_any_depth_are_opened(self, parser) -> None:
        depth = 5000
        deck = pptx(["<p:grpSp>" * depth + shape("Deep") + "</p:grpSp>" * depth])
        assert texts(parser, deck) == ["Deep\n"]

    def test_a_paragraph_inside_a_paragraph_is_read_once(self, parser) -> None:
        inner = "<a:p><a:r><a:t>inner</a:t></a:r></a:p>"
        text = f"<a:p><a:r><a:t>outer</a:t>{inner} tail</a:r></a:p>"
        body = f"<p:sp><p:txBody>{text}</p:txBody></p:sp>"
        assert texts(parser, pptx([body])) == ["outer tail\ninner\n"]

    def test_a_table_inside_a_cell_is_read_once(self, parser) -> None:
        inner = slide_table(("inner",))
        outer = slide_table(("CELL",)).replace("</a:p>", f"</a:p>{inner}")
        assert texts(parser, pptx([outer])) == ["| CELL |\n| inner |\n"]

    def test_a_node_inside_a_node_of_a_diagram_is_read_once(self, parser) -> None:
        frame = (
            "<p:graphicFrame><a:graphic><a:graphicData>"
            '<dgm:relIds r:dm="rD"/></a:graphicData></a:graphic></p:graphicFrame>'
        )
        inner = "<dgm:pt><dgm:t><a:p><a:r><a:t>inner</a:t></a:r></a:p></dgm:t></dgm:pt>"
        outer = (
            f"<dgm:pt><dgm:t><a:p><a:r><a:t>outer</a:t></a:r></a:p>{inner}</dgm:t>"
            "</dgm:pt>"
        )
        assert texts(parser, pptx([frame], diagrams={1: outer})) == ["outer\ninner\n"]

    def test_a_slide_is_let_go_before_its_notes_are_read(
        self, parser, monkeypatch
    ) -> None:
        """A tree takes many times the size of its part."""
        alive: WeakSet = WeakSet()
        most = 0
        read = pptx_module.parse_part

        def counted(package, name):
            nonlocal most
            root = read(package, name)
            alive.add(root)
            most = max(most, len(alive))
            return root

        monkeypatch.setattr(pptx_module, "parse_part", counted)
        deck = pptx([shape("One"), shape("Two")], notes={1: shape("N"), 2: shape("N")})
        assert len(parser.parse_bytes(DECK, deck)) == 2
        assert most == 1


class TestSlidesOnOnePart:
    """Verify that a part is read once, however often a deck names it.

    23 KB with 4,000 slides on one part took 29 s, and 2.4 KB with 4,000
    frames on one diagram took 23 s.
    """

    FRAME = '<p:graphicFrame><dgm:relIds r:dm="rD"/></p:graphicFrame>'
    NODE = "<dgm:pt><dgm:t><a:p><a:r><a:t>node</a:t></a:r></a:p></dgm:t></dgm:pt>"

    @pytest.fixture(autouse=True)
    def read(self, monkeypatch) -> list[str]:
        """Return the name of each part that a parser reads."""
        read: list[str] = []
        inner = _ooxml.read_part
        monkeypatch.setattr(
            _ooxml,
            "read_part",
            lambda package, name: read.append(name) or inner(package, name),
        )
        return read

    def test_a_second_slide_on_one_part_gives_nothing(self, parser, read) -> None:
        deck = pptx([shape("One"), shape("Two"), shape("Three")])
        chunks = parser.parse_bytes(DECK, linked(deck, "slide2.xml", to="slide1.xml"))
        assert [(c.text, c.location.render()) for c in chunks] == [
            ("One\n", "#slide=1"),
            ("Three\n", "#slide=3"),
        ]
        assert len(read) == len(set(read))

    def test_each_slide_shows_the_notes_it_shares(self, parser, read) -> None:
        deck = pptx(
            [shape("One"), shape("Two")],
            notes={1: shape("Said", placeholder="body"), 2: shape("Unused")},
        )
        shared = linked(deck, "notesSlide2.xml", to="notesSlide1.xml")
        assert texts(parser, shared) == ["One\nNotes:\nSaid\n", "Two\nNotes:\nSaid\n"]
        assert len(read) == len(set(read))

    def test_each_frame_shows_the_diagram_it_shares(self, parser, read) -> None:
        deck = pptx(
            [self.FRAME * 2, shape("Two") + self.FRAME],
            diagrams={1: self.NODE, 2: self.NODE},
        )
        shared = linked(deck, "data2.xml", to="data1.xml")
        assert texts(parser, shared) == ["node\nnode\n", "Two\nnode\n"]
        assert len(read) == len(set(read))

    def test_many_frames_on_one_large_diagram_fail_before_the_join(
        self, parser, monkeypatch
    ) -> None:
        monkeypatch.setattr(_ooxml, "MAX_TEXT_CHARS", 20)
        monkeypatch.setattr(
            _ooxml.Rendering, "add", lambda *_: pytest.fail("the text was joined")
        )
        deck = pptx([self.FRAME * 5], diagrams={1: self.NODE})
        with pytest.raises(ParseError, match="hold more than 20 characters"):
            parser.parse_bytes(DECK, deck)


class TestFiles:
    """Verify an empty presentation gives nothing, and a broken one fails."""

    def test_no_slides_give_nothing(self, parser) -> None:
        assert parser.parse_bytes(DECK, pptx([])) == []

    def test_a_presentation_with_no_list_of_slides_gives_nothing(self, parser) -> None:
        data = package(
            {
                "_rels/.rels": main_rels("ppt/presentation.xml"),
                "ppt/presentation.xml": "<presentation/>",
            }
        )
        assert parser.parse_bytes(DECK, data) == []

    def test_a_package_without_its_presentation_gives_nothing(self, parser) -> None:
        data = package({"_rels/.rels": main_rels("ppt/presentation.xml")})
        assert parser.parse_bytes(DECK, data) == []

    def test_a_slide_the_package_lacks_is_skipped_and_keeps_its_number(
        self, parser
    ) -> None:
        source = ZipFile(BytesIO(pptx([shape("One"), shape("Two")])))
        kept = {
            name: source.read(name)
            for name in source.namelist()
            if name != "ppt/slides/slide1.xml"
        }
        chunks = parser.parse_bytes(DECK, package(kept))
        assert [c.location.render() for c in chunks] == ["#slide=2"]

    def test_a_slide_with_no_relationship_is_skipped_and_keeps_its_number(
        self, parser
    ) -> None:
        source = ZipFile(BytesIO(pptx([shape("One"), shape("Two")])))
        parts = {name: source.read(name) for name in source.namelist()}
        listing = parts["ppt/presentation.xml"].decode()
        parts["ppt/presentation.xml"] = listing.replace('r:id="rS1"', 'r:id="rGone"')
        chunks = parser.parse_bytes(DECK, package(parts))
        assert [c.location.render() for c in chunks] == ["#slide=2"]

    def test_a_file_that_is_not_a_presentation_fails(self, parser) -> None:
        with pytest.raises(ParseError):
            parser.parse_bytes(DECK, b"plain text")

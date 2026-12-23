"""Test that AsciiDoc includes resolve to the text a reader would see."""

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.adapters.parser.asciidoc import AsciiDocParser, _includes
from ish.adapters.parser.asciidoc._includes import MAX_DEPTH, Expander
from ish.adapters.parser.asciidoc._tables import _tables
from ish.adapters.parser.markdown import markdown_parser
from ish.application.files import Files


def _expander() -> Expander:
    """Return an expander that reads every file of the disk."""
    expander = Expander()
    expander.reader = Files()
    return expander


def _parser() -> AsciiDocParser:
    """Return a parser whose includes read every file of the disk."""
    parser = AsciiDocParser()
    parser.files = Files()
    return parser


def _expand(path: Path) -> list[str]:
    return _expander().expand(path, path.read_text().splitlines(keepends=True))


@pytest.fixture()
def spec(tmp_path: Path) -> Path:
    """A specification laid out like the register specifications."""
    (tmp_path / "common" / "detail").mkdir(parents=True)
    (tmp_path / "common" / "attributes.adoc").write_text(
        ":relative: common\n// a comment\n\n:header: tag=header_row\n"
    )
    (tmp_path / "common" / "paths.adoc").write_text(
        ":_REG_A: ./{relative}/detail/regs.adoc\n:REG_A: tag=REG_A\n"
    )
    (tmp_path / "common" / "include.adoc").write_text(
        "include::./attributes.adoc[]\n"
        "include::./paths.adoc[]\n"
        "// tag::header_row[]\n|Name |Reset\n// end::header_row[]\n"
    )
    (tmp_path / "common" / "detail" / "regs.adoc").write_text(
        "// tag::REG_A[]\n|REG_A\n|0x00C350\n// end::REG_A[]\n"
        "// tag::REG_B[]\n|REG_B\n|0x0\n// end::REG_B[]\n"
    )
    doc = tmp_path / "spec.adoc"
    doc.write_text(
        "include::./common/include.adoc[tags=none]\n"
        "include::./common/attributes.adoc[]\n"
        "include::./common/paths.adoc[]\n"
        "= Spec\n"
        "\n"
        "== Registers\n"
        "|===\n"
        "include::./common/include.adoc[{header}]\n"
        "include::{_REG_A}[{REG_A}]\n"
        "|===\n"
    )
    return doc


class TestExpand:
    def test_an_attribute_names_the_file_and_the_tag(self, spec: Path) -> None:
        expanded = _expand(spec)
        assert expanded[8] == "|REG_A\n|0x00C350\n"

    def test_a_tag_selects_its_region_and_drops_the_markers(self, spec: Path) -> None:
        assert _expand(spec)[7] == "|Name |Reset\n"

    def test_one_entry_a_line_so_line_numbers_hold(self, spec: Path) -> None:
        lines = spec.read_text().splitlines(keepends=True)
        assert len(_expand(spec)) == len(lines)

    def test_a_file_of_definitions_shows_no_text(self, spec: Path) -> None:
        expanded = _expand(spec)
        assert expanded[1] == "" and expanded[2] == ""

    def test_an_included_file_shows_its_text_without_comments(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "part.adoc").write_text("// note\n:x: 1\nshown {x}\n")
        doc = tmp_path / "d.adoc"
        doc.write_text("include::part.adoc[]\n")
        assert _expand(doc) == ["shown {x}\n"]

    def test_the_file_being_expanded_keeps_its_own_definitions(
        self, tmp_path: Path
    ) -> None:
        doc = tmp_path / "d.adoc"
        doc.write_text(":x: 1\nvalue {x}\n")
        assert _expand(doc) == [":x: 1\n", "value {x}\n"]

    def test_an_unset_attribute_leaves_the_include_as_written(
        self, tmp_path: Path
    ) -> None:
        doc = tmp_path / "d.adoc"
        doc.write_text(":p: a.adoc\n:p!:\ninclude::{p}[]\n")
        assert _expand(doc)[2] == "include::{p}[]\n"

    def test_a_missing_file_leaves_the_include_as_written(
        self, tmp_path: Path, caplog
    ) -> None:
        doc = tmp_path / "d.adoc"
        doc.write_text("include::gone.adoc[]\n")
        with caplog.at_level(
            logging.DEBUG, logger="ish.adapters.parser.asciidoc._includes"
        ):
            assert _expand(doc) == ["include::gone.adoc[]\n"]
        assert "1 included files could not be read" in caplog.text

    def test_an_unreadable_file_leaves_the_include_as_written(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "bin.adoc").write_bytes(b"\xff\xfe\xfa")
        doc = tmp_path / "d.adoc"
        doc.write_text("include::bin.adoc[]\n")
        assert _expand(doc) == ["include::bin.adoc[]\n"]

    def test_a_path_is_read_from_the_file_that_holds_the_include(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "a.adoc").write_text("include::b.adoc[]\n")
        (tmp_path / "sub" / "b.adoc").write_text("deep text\n")
        doc = tmp_path / "d.adoc"
        doc.write_text("include::sub/a.adoc[]\n")
        assert _expand(doc) == ["deep text\n"]

    def test_a_file_that_includes_itself_stops(self, tmp_path: Path) -> None:
        loop = tmp_path / "loop.adoc"
        loop.write_text("text\ninclude::loop.adoc[]\n")
        assert _expand(loop) == ["text\n", "include::loop.adoc[]\n"]

    def test_nesting_stops_at_the_depth_limit(self, tmp_path: Path) -> None:
        for n in range(MAX_DEPTH + 2):
            (tmp_path / f"f{n}.adoc").write_text(
                f"level {n}\ninclude::f{n + 1}.adoc[]\n"
            )
        text = _expand(tmp_path / "f0.adoc")[1]
        assert f"level {MAX_DEPTH}" in text
        assert f"level {MAX_DEPTH + 1}" not in text

    def test_several_tags_and_a_negated_one(self, tmp_path: Path) -> None:
        (tmp_path / "r.adoc").write_text(
            "// tag::a[]\nA\n// end::a[]\n"
            "// tag::b[]\nB\n// end::b[]\n"
            "// tag::c[]\nC\n// end::c[]\n"
        )
        doc = tmp_path / "d.adoc"
        doc.write_text('include::r.adoc[tags="a;c;!b"]\n')
        assert _expand(doc) == ["A\nC\n"]

    def test_text_with_no_final_newline_gets_one(self, tmp_path: Path) -> None:
        (tmp_path / "r.adoc").write_text("no newline")
        doc = tmp_path / "d.adoc"
        doc.write_text("include::r.adoc[]\nafter\n")
        assert _expand(doc) == ["no newline\n", "after\n"]

    def test_an_include_whose_target_stays_unresolved(self, tmp_path: Path) -> None:
        doc = tmp_path / "d.adoc"
        doc.write_text("include::{nowhere}/x.adoc[]\n")
        assert _expand(doc) == ["include::{nowhere}/x.adoc[]\n"]


class TestLinesSelectTheRows:
    """An include selects lines of a file by number, as Asciidoctor does.

    A register specification names each register row by its lines, as
    ``include::{_REG_A}[{REG_A}]`` with ``:REG_A: lines=2..3``. The
    selection was read as no selection, so each include brought the whole
    file of registers. One section of 40 such includes became 21 chunks of
    the same file, and its own chunk kept 43 raw directives.
    """

    @staticmethod
    def _regs(tmp_path: Path) -> None:
        (tmp_path / "regs.adoc").write_text(
            "// tag::REG_A[]\n|REG_A\n|0x1\n// end::REG_A[]\n"
            "// tag::REG_B[]\n|REG_B\n|0x2\n// end::REG_B[]\n"
        )

    def _include(self, tmp_path: Path, options: str) -> list[str]:
        self._regs(tmp_path)
        doc = tmp_path / "d.adoc"
        doc.write_text(f"include::regs.adoc[{options}]\n")
        return _expand(doc)

    def test_a_range_selects_its_lines(self, tmp_path: Path) -> None:
        assert self._include(tmp_path, "lines=2..3") == ["|REG_A\n|0x1\n"]

    def test_an_attribute_names_the_lines(self, tmp_path: Path) -> None:
        self._regs(tmp_path)
        doc = tmp_path / "d.adoc"
        doc.write_text(
            ":_REG_B: regs.adoc\n:REG_B: lines=6..7\ninclude::{_REG_B}[{REG_B}]\n"
        )
        assert _expand(doc)[2] == "|REG_B\n|0x2\n"

    @pytest.mark.parametrize(
        "options", ["lines=2;6..7", 'lines="2,6..7"', "lines=2; 6..7"]
    )
    def test_several_ranges(self, tmp_path: Path, options: str) -> None:
        assert self._include(tmp_path, options) == ["|REG_A\n|REG_B\n|0x2\n"]

    @pytest.mark.parametrize("options", ["lines=6..-1", "lines=6.."])
    def test_an_open_range_runs_to_the_end(self, tmp_path: Path, options: str) -> None:
        assert self._include(tmp_path, options) == ["|REG_B\n|0x2\n"]

    def test_a_tag_marker_inside_the_lines_is_dropped(self, tmp_path: Path) -> None:
        assert self._include(tmp_path, "lines=1..4") == ["|REG_A\n|0x1\n"]

    def test_lines_win_over_tags(self, tmp_path: Path) -> None:
        assert self._include(tmp_path, "tag=REG_A,lines=6..7") == ["|REG_B\n|0x2\n"]

    def test_a_range_past_the_end_selects_what_is_there(self, tmp_path: Path) -> None:
        assert self._include(tmp_path, "lines=7..40") == ["|0x2\n"]

    @pytest.mark.parametrize("options", ["lines=x..y", "lines=", "lines=0..0"])
    def test_lines_that_select_nothing_valid_select_no_lines(
        self, tmp_path: Path, options: str
    ) -> None:
        """A selection with no valid range is no selection, as for a tag."""
        assert self._include(tmp_path, options) == ["|REG_A\n|0x1\n|REG_B\n|0x2\n"]

    def test_a_section_of_selected_rows_keeps_them_inline(self, tmp_path: Path) -> None:
        rows = "".join(
            f"// tag::REG{n}[]\n|REG{n}\n|0x{n:04x}\n|a register of the table\n"
            f"// end::REG{n}[]\n"
            for n in range(40)
        )
        (tmp_path / "regs.adoc").write_text(rows)
        picks = "".join(
            f":_REG{n}: regs.adoc\n:REG{n}: lines={5 * n + 2}..{5 * n + 4}\n"
            for n in range(40)
        )
        includes = "".join(f"include::{{_REG{n}}}[{{REG{n}}}]\n" for n in range(3))
        doc = tmp_path / "d.adoc"
        doc.write_text(
            f"{picks}= Doc\n\n== Regs\n\nThe block has three registers.\n\n"
            f"|===\n|Name |Reset |Text\n\n{includes}|===\n"
        )
        chunks = list(_parser().parse(doc, doc.read_text()))
        (section,) = [c for c in chunks if "Regs" in c.symbol]
        assert section.kind == "section"
        assert "include::" not in section.text
        assert "|REG2\n|0x0002\n" in section.text
        assert "|REG3\n" not in section.text


class TestCache:
    """A file of definitions is read once, and its effect follows its inputs."""

    def test_the_cached_effect_matches_a_fresh_one(self, spec: Path) -> None:
        expander = _expander()
        lines = spec.read_text().splitlines(keepends=True)
        assert expander.expand(spec, lines) == expander.expand(spec, lines)

    def test_the_effect_follows_the_attributes_it_reads(self, tmp_path: Path) -> None:
        (tmp_path / "paths.adoc").write_text(":target: {base}/x.adoc\n")
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        (tmp_path / "one" / "x.adoc").write_text("from one\n")
        (tmp_path / "two" / "x.adoc").write_text("from two\n")
        expander = _expander()
        for base in ("one", "two"):
            doc = tmp_path / f"{base}.adoc"
            doc.write_text(
                f":base: {base}\ninclude::paths.adoc[]\ninclude::{{target}}[]\n"
            )
            text = expander.expand(doc, doc.read_text().splitlines(keepends=True))
            assert text[2] == f"from {base}\n"

    def test_a_cached_effect_can_unset(self, tmp_path: Path) -> None:
        (tmp_path / "unset.adoc").write_text(":x!:\n")
        expander = _expander()
        doc = tmp_path / "d.adoc"
        doc.write_text(":x: a.adoc\ninclude::unset.adoc[]\ninclude::{x}[]\n")
        lines = doc.read_text().splitlines(keepends=True)
        expander.expand(doc, lines)
        assert expander.expand(doc, lines)[2] == "include::{x}[]\n"

    def test_a_changed_file_is_read_again(self, tmp_path: Path) -> None:
        import os

        part = tmp_path / "p.adoc"
        part.write_text("old\n")
        doc = tmp_path / "d.adoc"
        doc.write_text("include::p.adoc[]\n")
        expander = _expander()
        lines = doc.read_text().splitlines(keepends=True)
        assert expander.expand(doc, lines) == ["old\n"]
        part.write_text("new\n")
        os.utime(part, (1, 1))
        assert expander.expand(doc, lines) == ["new\n"]


class TestWhatADefinitionFileSets:
    """A file of definitions sets the same attributes for each document."""

    @staticmethod
    def _read(expander: Expander, doc: Path, text: str) -> list[str]:
        doc.write_text(text)
        return expander.expand(doc, text.splitlines(keepends=True))

    def test_a_value_the_first_document_already_had_reaches_the_next(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "paths.adoc").write_text(":part: rows.adoc\n")
        (tmp_path / "rows.adoc").write_text("rows\n")
        includes = "include::paths.adoc[]\ninclude::{part}[]\n"
        expander = _expander()
        first = self._read(
            expander, tmp_path / "1.adoc", ":part: rows.adoc\n" + includes
        )
        assert first[2] == "rows\n"
        assert self._read(expander, tmp_path / "2.adoc", includes)[1] == "rows\n"

    def test_a_file_that_gets_text_shows_it(self, tmp_path: Path) -> None:
        part = tmp_path / "part.adoc"
        part.write_text(":x: 1\n")
        expander = _expander()
        body = "include::part.adoc[]\n"
        assert self._read(expander, tmp_path / "d.adoc", body) == [""]
        part.write_text(":x: 1\nA line of text.\n")
        assert self._read(expander, tmp_path / "d.adoc", body) == ["A line of text.\n"]


class TestALineThatIsHardToRead:
    """A pattern that starts again at each character takes minutes on one line."""

    # A pattern that is linear reads each line in milliseconds. One that is
    # quadratic takes 100 seconds or more, past the time limit of a test run.
    LONG = 200_000

    def _part(self, tmp_path: Path, options: str = "", part: str = "text\n"):
        (tmp_path / "part.adoc").write_text(part)
        doc = tmp_path / "d.adoc"
        doc.write_text(f"include::part.adoc[{options}]\n")
        return _expand(doc)

    def test_a_definition_with_a_long_run_of_spaces(self, tmp_path: Path) -> None:
        gap = " " * self.LONG
        doc = tmp_path / "d.adoc"
        (tmp_path / "part.adoc").write_text("text\n")
        doc.write_text(
            f":p:{gap}part{gap}x\n:p: {gap}part{gap}\ninclude::{{p}}.adoc[]\n"
        )
        assert _expand(doc)[2] == "text\n"

    def test_a_line_of_tags_that_never_end(self, tmp_path: Path) -> None:
        line = "tag::" * self.LONG + "\n"
        assert self._part(tmp_path, part=line) == [line]

    def test_a_marker_after_a_tag_that_does_not_end(self, tmp_path: Path) -> None:
        part = "tag::x[1] tag::a[]\nin\nend::a[]\nout\n"
        assert self._part(tmp_path, "tag=a", part) == ["in\n"]

    @pytest.mark.parametrize("filler", ["a", " "])
    def test_an_option_list_with_a_long_run(self, tmp_path: Path, filler: str) -> None:
        part = "// tag::a[]\nin\n// end::a[]\nout\n"
        options = f"{filler * self.LONG},tag=a"
        assert self._part(tmp_path, options, part) == ["in\n"]

    def test_many_ranges_of_a_long_file(self, tmp_path: Path) -> None:
        part = "".join(f"line {n}\n" for n in range(1, 20_001))
        ranges = ";".join(["9..12", "11", "3..4", "10..11", "2..3"] * 4_000)
        numbers = (2, 3, 4, 9, 10, 11, 12)
        assert self._part(tmp_path, f"lines={ranges}", part) == [
            "".join(f"line {n}\n" for n in numbers)
        ]

    def test_a_line_number_that_is_no_number(self, tmp_path: Path) -> None:
        """``isdigit()`` accepts a superscript, and ``int()`` refuses it."""
        two = "\N{SUPERSCRIPT TWO}"
        part = "one\ntwo\nthree\n"
        options = f"lines=2;{two};1..{two}"
        assert self._part(tmp_path, options, part) == ["two\n"]

    def test_a_line_number_past_the_digits_of_int(self, tmp_path: Path) -> None:
        """``int()`` refuses a text of more than 4,300 digits."""
        far = "9" * 5_000
        part = "one\ntwo\nthree\n"
        assert self._part(tmp_path, f"lines={far};002..{far}", part) == ["two\nthree\n"]

    @pytest.mark.parametrize("step", ["a/../", "a/"])
    def test_a_target_longer_than_any_path(self, tmp_path: Path, step: str) -> None:
        """Each step of a path is looked up with the whole path before it."""
        doc = tmp_path / "d.adoc"
        line = f"include::{step * self.LONG}part.adoc[]\n"
        doc.write_text(line)
        assert _expand(doc) == [line]


class MemoryReader:
    """Hold files in memory, as a tree from a source is held."""

    def __init__(self, files: dict[Path, bytes], known: bool = True) -> None:
        self.files = files
        self.known = known
        self.reads: list[Path] = []
        self.prefetched: list[list[Path]] = []

    def read_bytes(self, path: Path) -> bytes:
        self.reads.append(path)
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def version(self, path: Path) -> object:
        if path not in self.files:
            raise FileNotFoundError(path)
        return len(self.files[path]) if self.known else None

    def prefetch(self, paths: Sequence[Path]) -> None:
        self.prefetched.append(list(paths))


class TestAReader:
    """An include is read through the reader the parser is given."""

    ROOT = Path("/data/ish/sources/specs")

    def test_an_include_is_read_from_the_reader(self) -> None:
        reader = MemoryReader({self.ROOT / "regs.adoc": b"| CTRL | 0x0\n"})
        parser = AsciiDocParser()
        parser.files = reader
        assert parser.files is reader
        doc = self.ROOT / "spec.adoc"
        (chunk,) = parser.parse(doc, "= Spec\n\ninclude::regs.adoc[]\n")
        assert "| CTRL | 0x0" in chunk.text
        assert reader.reads == [self.ROOT / "regs.adoc"]

    def test_a_file_of_unknown_version_keeps_its_first_copy(self) -> None:
        part = self.ROOT / "p.adoc"
        reader = MemoryReader({part: b"old\n"}, known=False)
        expander = Expander()
        expander.reader = reader
        doc = self.ROOT / "d.adoc"
        assert expander.expand(doc, ["include::p.adoc[]\n"]) == ["old\n"]
        reader.files[part] = b"new\n"
        assert expander.expand(doc, ["include::p.adoc[]\n"]) == ["old\n"]
        assert reader.reads == [part]

    def test_with_no_reader_an_include_stays_as_written(self, spec: Path) -> None:
        lines = spec.read_text().splitlines(keepends=True)
        expander = Expander()
        expander.prefetch([spec])
        assert expander.expand(spec, lines) == lines
        with pytest.raises(PermissionError):
            expander.reader.read_bytes(spec)

    @pytest.mark.parametrize("target", ["x\0y.adoc", "loop.adoc"])
    def test_a_target_that_cannot_be_resolved_leaves_the_include(
        self, tmp_path: Path, target: str
    ) -> None:
        (tmp_path / "loop.adoc").symlink_to(tmp_path / "loop.adoc")
        doc = tmp_path / "d.adoc"
        line = f"include::{target}[]\n"
        assert _expander().expand(doc, [line]) == [line]

    def test_a_file_the_reader_lacks_leaves_the_include(self) -> None:
        expander = Expander()
        expander.reader = MemoryReader({})
        doc = self.ROOT / "d.adoc"
        assert expander.expand(doc, ["include::p.adoc[]\n"]) == ["include::p.adoc[]\n"]


ROOT = Path("/data/ish/sources/specs")


def tree() -> dict[Path, bytes]:
    """Two specifications whose includes nest two levels deep.

    An attribute file names the register file of each, so its path is
    known only after the attribute file is read.
    """
    return {
        ROOT / "a.adoc": (
            b"= A\n\n== Regs\n"
            b":local: parts/p1.adoc\n"
            b"include::common/attrs.adoc[]\n"
            b"include::{regs}[]\n"
            b"include::{local}[]\n"
            b":gone: parts/x.adoc\n:gone!:\n"
            b"include::{gone}[]\n"
        ),
        ROOT / "b.adoc": (
            b"= B\n\n== Regs\n"
            b"include::common/attrs.adoc[]\n"
            b"include::{regs2}[]\n"
            b"include::parts/p2.adoc[]\n"
            b"include::parts/none.adoc[]\n"
        ),
        ROOT / "common/attrs.adoc": (b":regs: regs/r1.adoc\n:regs2: regs/r2.adoc\n"),
        ROOT / "regs/r1.adoc": b"| R1 | 0x1\n",
        ROOT / "regs/r2.adoc": b"| R2 | 0x2\n",
        ROOT / "parts/p1.adoc": b"include::deep.adoc[]\n",
        ROOT / "parts/p2.adoc": b"include::deep2.adoc[]\n",
        ROOT / "parts/deep.adoc": b"deep one\n",
        ROOT / "parts/deep2.adoc": b"deep two\n",
    }


def lines_of(reader: MemoryReader, name: str) -> list[str]:
    return reader.files[ROOT / name].decode().splitlines(keepends=True)


class TestAnExpansionAsksForWhatItReadsNext:
    """Verify an expansion names the files its includes read before it reads one.

    A tree on a server answered each read of an include with one fetch,
    and a question waited for 44 of them, one after another.
    """

    def test_each_hint_names_every_target_the_known_attributes_resolve(
        self,
    ) -> None:
        reader = MemoryReader(tree())
        expander = Expander()
        expander.reader = reader
        expanded = expander.expand(ROOT / "a.adoc", lines_of(reader, "a.adoc"))
        assert "| R1 | 0x1\n" in expanded
        assert "deep one\n" in expanded
        # r1.adoc needs an attribute of attrs.adoc, so the one scan of
        # a.adoc leaves it out, and it is read on its own.
        assert reader.prefetched == [
            [ROOT / "common/attrs.adoc", ROOT / "parts/p1.adoc"],
            [ROOT / "parts/deep.adoc"],
        ]

    def test_a_hint_leaves_out_a_target_that_cannot_be_resolved(self) -> None:
        reader = MemoryReader({ROOT / "p.adoc": b"part\n"})
        expander = Expander()
        expander.reader = reader
        lines = ["include::p.adoc[]\n", "include::x\0y.adoc[]\n"]
        assert expander.expand(ROOT / "d.adoc", lines) == ["part\n", lines[1]]
        assert reader.prefetched == [[ROOT / "p.adoc"]]

    def test_a_kept_file_asks_for_nothing(self) -> None:
        reader = MemoryReader(tree())
        expander = Expander()
        expander.reader = reader
        lines = lines_of(reader, "a.adoc")
        first = expander.expand(ROOT / "a.adoc", lines)
        asked = len(reader.prefetched)
        assert expander.expand(ROOT / "a.adoc", lines) == first
        assert len(reader.prefetched) == asked


class TestAnExpansionHasABudget:
    """Verify a small file cannot take the memory or the time of the machine.

    Fifteen lines that double an attribute, or nine files that include
    each other, name more text than a machine holds. The tests lower the
    bounds, so each hostile file stays small.
    """

    WARNING = "ish.adapters.parser.asciidoc._includes"

    def _reader(self, **files: str) -> MemoryReader:
        return MemoryReader({ROOT / f"{n}.adoc": t.encode() for n, t in files.items()})

    def _expander(self, reader: MemoryReader) -> Expander:
        expander = Expander()
        expander.reader = reader
        return expander

    def _expand(self, reader: MemoryReader, name: str = "d") -> list[str]:
        doc = f"{name}.adoc"
        return self._expander(reader).expand(ROOT / doc, lines_of(reader, doc))

    @staticmethod
    def _asked(reader: MemoryReader, monkeypatch) -> list[Path]:
        """Return the list that gets each file an expansion asks *reader* for."""
        asked: list[Path] = []
        version = reader.version
        monkeypatch.setattr(
            reader, "version", lambda path: asked.append(path) or version(path)
        )
        return asked

    def test_attributes_that_double_stop_the_expansion(self, caplog) -> None:
        doubles = "".join(f":a{n}: {{a{n - 1}}}{{a{n - 1}}}\n" for n in range(1, 60))
        reader = self._reader(
            d=f"include::p.adoc[]\n:a0: xx\n{doubles}include::p.adoc[]\ntext\n",
            p="part\n",
        )
        lines = lines_of(reader, "d.adoc")
        with caplog.at_level(logging.WARNING, logger=self.WARNING):
            assert self._expand(reader) == ["part\n", *lines[1:]]
        assert "d.adoc" in caplog.text
        assert "1 of its includes stay as written" in caplog.text
        assert len(caplog.records) == 1

    def test_a_document_past_the_budget_keeps_its_prose(self) -> None:
        doubles = "".join(f":a{n}: {{a{n - 1}}}{{a{n - 1}}}\n" for n in range(1, 60))
        reader = self._reader(evil=":a0: xx\n" + doubles)
        parser = AsciiDocParser()
        parser.files = reader
        source = "= Doc\n\ninclude::evil.adoc[]\n\n== Part\n\nProse of the part.\n"
        chunks = parser.parse(ROOT / "d.adoc", source)
        assert [c.symbol for c in chunks] == ["Doc", "Doc > Part"]
        assert "Prose of the part.\n" in chunks[1].text

    def test_includes_that_fan_out_stop(self, monkeypatch) -> None:
        monkeypatch.setattr(_includes, "MAX_STEPS", 200 * _includes.INCLUDE_STEPS)
        files = {f"f{n}": f"include::f{n + 1}.adoc[]\n" * 20 for n in range(8)}
        reader = self._reader(**files, f8="leaf\n")
        asked = self._asked(reader, monkeypatch)
        assert self._expand(reader, "f0") == lines_of(reader, "f0.adoc")
        assert len(asked) <= 200

    def test_a_small_document_costs_about_what_the_largest_real_one_does(
        self, monkeypatch
    ) -> None:
        """Many small documents can include one file that fans out.

        So the budget of one document is a small multiple of what the
        largest real document spends: 472,357 steps, 3,222,732 steps of
        definitions, and 3,129,120 characters.
        """
        files = {f"f{n}": f"include::f{n + 1}.adoc[]\n" * 20 for n in range(8)}
        reader = self._reader(**files, f8="leaf\n")
        asked = self._asked(reader, monkeypatch)
        assert self._expand(reader, "f0") == lines_of(reader, "f0.adoc")
        assert len(asked) < 21_000
        assert _includes.MAX_STEPS >= 4 * 472_357
        assert _includes.MAX_DEFINING_STEPS >= 4 * 3_222_732
        assert _includes.MAX_APPLIED_BYTES >= 1.5 * 38_971_711
        assert _includes.MAX_TEXT_CHARS >= 10 * 3_129_120

    def test_chapters_that_each_include_a_large_attribute_file(self, caplog) -> None:
        """A specification sets its attributes again in each chapter.

        The largest real document known includes files of attributes with
        about 430,000 lines together, 28 times.
        """
        names = "".join(f":n{n}: v{n}\n" for n in range(60_000))
        chapters = "include::names.adoc[]\ninclude::p.adoc[]\n" * 220
        reader = self._reader(d=chapters, names=names, p="{n7} part\n")
        with caplog.at_level(logging.WARNING, logger=self.WARNING):
            assert self._expand(reader) == ["", "{n7} part\n"] * 220
        assert not caplog.records

    def test_a_deep_path_costs_more_than_its_length(self, monkeypatch) -> None:
        """The system reads each step of a path from the root."""
        monkeypatch.setattr(_includes, "MAX_STEPS", 200_000)
        reader = self._reader(d=f"include::{'a/' * 1_000}p.adoc[]\n" * 50)
        asked = self._asked(reader, monkeypatch)
        assert self._expand(reader) == lines_of(reader, "d.adoc")
        assert 1 <= len(asked) <= 4

    def test_the_text_of_the_includes_is_bounded(self, monkeypatch) -> None:
        monkeypatch.setattr(_includes, "MAX_TEXT_CHARS", 1_000)
        reader = self._reader(d="include::p.adoc[]\n" * 50, p="x" * 99 + "\n")
        expanded = self._expand(reader)
        assert expanded == ["x" * 99 + "\n"] * 10 + ["include::p.adoc[]\n"] * 40

    def test_the_lines_of_the_includes_are_bounded(self, monkeypatch) -> None:
        # An include also pays for the name of its file, six characters.
        steps = 4 * (_includes.INCLUDE_STEPS + 520)
        monkeypatch.setattr(_includes, "MAX_STEPS", steps)
        rows = "|\n" * 499
        reader = self._reader(d="include::p.adoc[]\n" * 9, p=rows)
        assert self._expand(reader) == [rows] * 4 + ["include::p.adoc[]\n"] * 5

    @pytest.mark.parametrize(
        ("bound", "most", "part", "decoded"),
        [
            ("MAX_TEXT_CHARS", 1_000, "x" * 4_001, False),
            ("MAX_TEXT_CHARS", 1_000, "x" * 1_001, True),
            ("MAX_STEPS", 1_000, "\n" * 1_001, True),
        ],
        ids=["bytes", "characters", "lines"],
    )
    def test_a_file_past_the_budget_is_never_split(
        self, monkeypatch, caplog, bound: str, most: int, part: str, decoded: bool
    ) -> None:
        """60 MB of empty lines take 3.8 GB as a list of lines."""
        monkeypatch.setattr(_includes, bound, most)
        texts: list[str] = []

        def decode(raw: bytes, encodings: Sequence[str]) -> str:
            texts.append(raw.decode())
            return texts[-1]

        def split_lines(text: str) -> list[str]:
            raise AssertionError("The text was split")

        monkeypatch.setattr(_includes, "decode", decode)
        monkeypatch.setattr(_includes, "split_lines", split_lines)
        reader = self._reader(d="include::p.adoc[lines=1]\ntext\n", p=part)
        with caplog.at_level(logging.WARNING, logger=self.WARNING):
            assert self._expand(reader) == lines_of(reader, "d.adoc")
        assert "1 of its includes stay as written" in caplog.text
        assert texts == [part] * decoded

    def test_one_tag_of_a_large_file_costs_its_own_lines(self, monkeypatch) -> None:
        """A specification takes hundreds of tags from one file of registers."""
        monkeypatch.setattr(_includes, "MAX_STEPS", 100 * 2 * _includes.INCLUDE_STEPS)
        rows = "".join(f"// tag::r{n}[]\n|R{n}\n// end::r{n}[]\n" for n in range(2_000))
        document = "".join(f"include::p.adoc[tag=r{n}]\n" for n in range(100))
        reader = self._reader(d=document, p=rows)
        assert self._expand(reader) == [f"|R{n}\n" for n in range(100)]

    def test_a_tag_that_nests_or_never_ends(self) -> None:
        part = (
            "end::a[]\n1\ntag::a[]\n2\ntag::b[]\n3\ntag::a[]\n4\n"
            "end::a[]\n5\nend::b[]\n6\ntag::b[]\n7\n"
        )
        document = "include::p.adoc[tag=a]\ninclude::p.adoc[tags=b;a;b]\n"
        reader = self._reader(d=document, p=part)
        assert self._expand(reader) == ["2\n3\n4\n", "2\n3\n4\n5\n7\n"]

    @pytest.mark.parametrize("applied", [64 * 1024 * 1024, 6_000, 0])
    def test_the_text_does_not_depend_on_what_the_expander_keeps(
        self, monkeypatch, applied: int
    ) -> None:
        """An answer reads a file again, and names a chunk by its lines."""
        monkeypatch.setattr(_includes, "MAX_APPLIED_BYTES", applied)
        definitions = "".join(f":n{n}: {{x}}{{x}}\n" for n in range(40))
        document = "".join(
            f":x: {n % 3}\ninclude::defs.adoc[]\ninclude::p.adoc[]\n" for n in range(9)
        )
        reader = self._reader(d=document, defs=definitions, p="{n3} part\n" * 3)
        lines = lines_of(reader, "d.adoc")
        warm = self._expander(reader)
        whole = warm.expand(ROOT / "d.adoc", lines)
        seen = set()
        for name in ("MAX_STEPS", "MAX_DEFINING_STEPS"):
            with monkeypatch.context() as patch:
                for bound in range(0, 6_000, 97):
                    patch.setattr(_includes, name, bound)
                    cold = self._expander(reader).expand(ROOT / "d.adoc", lines)
                    assert warm.expand(ROOT / "d.adoc", lines) == cold
                    seen.add(tuple(cold))
        assert tuple(whole) in seen and tuple(lines) in seen
        assert len(seen) > 10

    def test_a_kept_effect_costs_its_characters_again(self, monkeypatch) -> None:
        """An expansion pays for an effect, also when another one made it.

        The expander refuses a file by its length when it reads the file. So
        read each file under the bound that the expansion has.
        """
        document = "".join(
            f":x: {n}{'x' * 200}\ninclude::defs.adoc[]\ninclude::p.adoc[]\n"
            for n in range(9)
        )
        reader = self._reader(d=document, defs=":k: {x}{x}\n", p="part\n")
        lines = lines_of(reader, "d.adoc")
        seen = set()
        for bound in range(20, 5_000, 97):
            monkeypatch.setattr(_includes, "MAX_TEXT_CHARS", bound)
            expander = self._expander(reader)
            cold = expander.expand(ROOT / "d.adoc", lines)
            assert expander.expand(ROOT / "d.adoc", lines) == cold
            seen.add(tuple(cold))
        assert len(seen) == 10

    def test_the_kept_effects_are_bounded(self, monkeypatch) -> None:
        """Each document can give the attributes of one file other values."""
        monkeypatch.setattr(_includes, "MAX_KEPT_BYTES", 10_000)
        definitions = "".join(f":n{n}: {{x}}\n" for n in range(20))
        document = "".join(
            f":x: v{n}\ninclude::defs.adoc[]\ninclude::{{n7}}.adoc[]\n"
            for n in range(12)
        )
        files = {f"v{n}": f"text {n}\n" for n in range(12)}
        reader = self._reader(d=document * 2, defs=definitions, **files)
        expander = self._expander(reader)
        expanded = expander.expand(ROOT / "d.adoc", lines_of(reader, "d.adoc"))
        assert expanded[2::3] == [f"text {n}\n" for n in range(12)] * 2
        assert 1 <= len(expander._effects) <= 4

    def test_the_values_that_an_effect_reads_count(self, monkeypatch) -> None:
        """The key of an effect holds these values, also when no name keeps one.

        A run over 160 small documents took 5.2 GB.
        """
        monkeypatch.setattr(_includes, "MAX_KEPT_BYTES", 10_000)
        reader = self._reader(defs=":k: {x}\n:k: 1\n")
        expander = self._expander(reader)
        for n in range(12):
            value = "\N{ROCKET}" * 1_000 + str(n)
            expander.expand(
                ROOT / "d.adoc", [f":x: {value}\n", "include::defs.adoc[]\n"]
            )
            assert 1 <= len(expander._effects) <= 2

    def test_a_brace_that_closes_nothing_costs_a_step(self, monkeypatch) -> None:
        """The search for a reference starts again at each brace."""
        monkeypatch.setattr(_includes, "MAX_DEFINING_STEPS", 50_000)
        document = "".join(
            f":x: {n}\ninclude::defs.adoc[]\ninclude::p.adoc[]\n" for n in range(9)
        )
        reader = self._reader(
            d=document, defs=":k: {x}\n:n: " + "{a" * 5_000 + "\n", p="part\n"
        )
        shown = self._expand(reader)[2::3]
        assert shown == ["part\n"] * 2 + ["include::p.adoc[]\n"] * 7

    def test_the_effects_of_one_expansion_are_bounded(self, monkeypatch) -> None:
        """One document can give a file another value in each include.

        A file of 1 MB, included 1,000 times, took 3.9 GB. The expansion
        drops the effects it holds, and pays for the next use of each.
        """
        monkeypatch.setattr(_includes, "MAX_APPLIED_BYTES", 10_000)
        held: list[int] = []
        apply = Expander._apply

        def watched(self, file, kept, definitions, context) -> None:
            apply(self, file, kept, definitions, context)
            held.append(sum(e.size for e in context.applied.values()))
            assert held[-1] == context.applied_bytes

        monkeypatch.setattr(Expander, "_apply", watched)
        emoji = "\N{ROCKET}" * 1_000
        document = "".join(
            f":x: v{n}\ninclude::defs.adoc[]\ninclude::{{k}}.adoc[]\n"
            for n in range(12)
        )
        files = {f"v{n}": f"text {n}\n" for n in range(12)}
        reader = self._reader(d=document, defs=f":k: {{x}}\n:e: {emoji}\n", **files)
        assert self._expand(reader)[2::3] == [f"text {n}\n" for n in range(12)]
        assert max(held) <= 10_000
        # Each emoji takes four bytes, so two effects fit and three do not.
        assert held[:3] == [held[0], 2 * held[0], held[0]]

    def test_a_file_of_definitions_unsets_a_name_from_the_cache(self) -> None:
        document = ":a: v\ninclude::defs.adoc[]\ninclude::{a}.adoc[]\n" * 2
        reader = self._reader(d=document, defs=":a!:\n:b: 1\n", v="wrong\n")
        assert self._expand(reader)[2::3] == ["include::{a}.adoc[]\n"] * 2

    def test_a_hint_stops_at_attributes_that_double(self) -> None:
        doubles = "".join(f":a{n}: {{a{n - 1}}}{{a{n - 1}}}\n" for n in range(1, 60))
        reader = self._reader(
            d="include::p.adoc[]\n:a0: xx\n" + doubles + "include::q.adoc[]\n",
            p="include::r.adoc[]\n",
            r="deep\n",
        )
        assert self._expand(reader)[0] == "deep\n"
        assert reader.prefetched[0] == [ROOT / "p.adoc"]

    def test_a_prefetch_goes_on_past_a_document_with_no_budget(self) -> None:
        doubles = "".join(f":a{n}: {{a{n - 1}}}{{a{n - 1}}}\n" for n in range(1, 60))
        reader = self._reader(
            evil=f"include::p.adoc[]\n:a0: xx\n{doubles}include::q.adoc[]\n",
            good="include::r.adoc[]\n",
            p="part\n",
            q="never asked for\n",
            r="include::s.adoc[]\n",
            s="deep\n",
        )
        self._expander(reader).prefetch([ROOT / "evil.adoc", ROOT / "good.adoc"])
        assert reader.prefetched == [
            [ROOT / "p.adoc", ROOT / "r.adoc"],
            [ROOT / "s.adoc"],
        ]


class TestAnExpansionScansEachFileOnce:
    """Verify the hints of an expansion read each line of a file once.

    A scan for each include whose attribute an included file sets read
    the rest of the file again for each chapter of a book. A book of
    1,000 chapters took 13.1 s to parse against 0.1 s.
    """

    def test_a_book_of_chapters_costs_one_scan(self) -> None:
        chapters = 50
        files = {ROOT / "book.adoc": b"= Book\n"}
        book = ["= Book\n"]
        for c in range(chapters):
            files[ROOT / f"a{c}.adoc"] = f":chapter: c{c}\n".encode()
            files[ROOT / f"c{c}/intro.adoc"] = f"intro {c}\n".encode()
            book += [
                f"== Chapter {c}\n",
                f"include::a{c}.adoc[]\n",
                "include::{chapter}/intro.adoc[]\n",
            ]
        expander = Expander()
        expander.reader = MemoryReader(files)
        scanned: list[int] = []
        hint = expander._hint

        def counted(path: Path, rest: list[str], context) -> None:
            scanned.append(len(rest))
            hint(path, rest, context)

        expander._hint = counted
        expanded = expander.expand(ROOT / "book.adoc", book)
        assert f"intro {chapters - 1}\n" in expanded
        assert len(scanned) == 1
        assert sum(scanned) <= len(book)


class TestAPrefetchGetsOneLevelARequest:
    """Verify a prefetch of several files asks for each level of includes once."""

    def test_two_files_with_two_levels_ask_twice(self) -> None:
        reader = MemoryReader(tree())
        expander = Expander()
        expander.reader = reader
        # The reader knows that none.adoc and gone.adoc are not there.
        expander.prefetch([ROOT / "a.adoc", ROOT / "b.adoc", ROOT / "gone.adoc"])
        assert reader.prefetched == [
            [
                ROOT / "common/attrs.adoc",
                ROOT / "parts/p1.adoc",
                ROOT / "parts/p2.adoc",
            ],
            [
                ROOT / "regs/r1.adoc",
                ROOT / "parts/deep.adoc",
                ROOT / "regs/r2.adoc",
                ROOT / "parts/deep2.adoc",
            ],
        ]

    @pytest.mark.parametrize(
        ("bound", "decoded"),
        [("MAX_TEXT_BYTES", False), ("MAX_SOURCE_CHARS", True)],
        ids=["bytes", "characters"],
    )
    def test_a_document_too_large_for_a_parse_is_never_split(
        self, monkeypatch, bound: str, decoded: bool
    ) -> None:
        """Its parse gives one chunk and reads no include."""
        monkeypatch.setattr(_includes, bound, 40)
        past = "include::a.adoc[]\n".ljust(41, "\n")
        within = "include::b.adoc[]\n".ljust(40, "\n")
        seen: dict[str, list[str]] = {"decode": [], "split_lines": []}
        decode, split_lines = _includes.decode, _includes.split_lines

        def decoding(raw: bytes, encodings: Sequence[str]) -> str:
            seen["decode"].append(decode(raw, encodings))
            return seen["decode"][-1]

        def splitting(text: str) -> list[str]:
            seen["split_lines"].append(text)
            return split_lines(text)

        monkeypatch.setattr(_includes, "decode", decoding)
        monkeypatch.setattr(_includes, "split_lines", splitting)
        files = {"past": past, "within": within, "a": "one\n", "b": "two\n"}
        reader = MemoryReader(
            {ROOT / f"{n}.adoc": t.encode() for n, t in files.items()}
        )
        expander = Expander()
        expander.reader = reader
        expander.prefetch([ROOT / "past.adoc", ROOT / "within.adoc"])
        assert reader.prefetched == [[ROOT / "b.adoc"]]
        assert (past in seen["decode"]) is decoded
        assert past not in seen["split_lines"]
        assert within in seen["split_lines"]

    def test_the_chunks_after_a_prefetch_are_the_chunks_without_one(self) -> None:
        names = ("a.adoc", "b.adoc")
        plain = AsciiDocParser()
        plain.files = MemoryReader(tree())
        source = {n: tree()[ROOT / n].decode() for n in names}
        expected = [plain.parse(ROOT / n, source[n]) for n in names]

        reader = MemoryReader(tree())
        ahead = AsciiDocParser()
        ahead.files = reader
        ahead.prefetch([ROOT / name for name in names])
        asked = len(reader.prefetched)
        found = [ahead.parse(ROOT / n, source[n]) for n in names]
        assert found == expected
        # Only the file that is not there is asked for again.
        assert reader.prefetched[asked:] == [[ROOT / "parts/none.adoc"]]


class TestParser:
    """The AsciiDoc parser embeds resolved text, on the lines of the file."""

    def test_an_include_reads_in_the_encodings_of_the_parser(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "part.adoc").write_bytes("|RÉG |0x1\n".encode("cp1252"))
        doc = tmp_path / "spec.adoc"
        doc.write_text("= Spec\n\n== Regs\ninclude::part.adoc[]\n")
        parser = _parser()
        assert parser.encodings == ()
        unread = parser.parse(doc, doc.read_text())
        assert "include::part.adoc[]" in unread[-1].text

        parser = _parser()
        parser.encodings = ("cp1252",)
        chunks = parser.parse(doc, doc.read_text())
        assert "|RÉG |0x1\n" in chunks[-1].text

    def test_a_section_holds_the_rows_it_includes(self, spec: Path) -> None:
        chunks = _parser().parse(spec, spec.read_text())
        registers = next(c for c in chunks if c.symbol == "Spec > Registers")
        assert "|REG_A\n|0x00C350\n" in registers.text
        assert "|Name |Reset" in registers.text
        assert (registers.start_line, registers.end_line) == (6, 10)

    def test_a_long_section_divides_between_lines_of_the_file(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "big.adoc").write_text("x" * 300 + "\n")
        lines = ["= Doc\n"] + ["include::big.adoc[]\n" for _ in range(10)]
        doc = tmp_path / "d.adoc"
        doc.write_text("".join(lines))
        parser = _parser()
        parser.limit = 1000
        chunks = parser.parse(doc, doc.read_text())
        assert len(chunks) > 1
        assert all(len(c.text) <= 1000 for c in chunks)
        assert chunks[0].start_line == 1 and chunks[-1].end_line == 11
        for left, right in zip(chunks, chunks[1:], strict=False):
            assert right.start_line == left.end_line + 1

    def test_one_line_that_expands_past_the_cap_is_cut(
        self, tmp_path: Path, caplog
    ) -> None:
        (tmp_path / "huge.adoc").write_text("y" * 5000 + "\n")
        doc = tmp_path / "d.adoc"
        doc.write_text("= Doc\ninclude::huge.adoc[]\n")
        parser = _parser()
        parser.limit = 1000
        with caplog.at_level(
            logging.INFO, logger="ish.adapters.parser.asciidoc.parser"
        ):
            chunks = parser.parse(doc, doc.read_text())
        # The heading has no prose of its own, so the include alone remains.
        assert [(len(c.text), c.kind) for c in chunks] == [(1000, "table")]
        assert (chunks[0].start_line, chunks[0].end_line) == (2, 2)
        assert "1 lines expand past 1000" in caplog.text

    def test_a_file_with_no_heading_resolves_too(self, tmp_path: Path) -> None:
        (tmp_path / "part.adoc").write_text("Included prose sentence.\n")
        doc = tmp_path / "d.adoc"
        doc.write_text("Some prose here.\ninclude::part.adoc[]\n")
        (chunk,) = _parser().parse(doc, doc.read_text())
        assert chunk.text == "Some prose here.\nIncluded prose sentence.\n"

    def test_markdown_divides_nothing_itself(self) -> None:
        assert not hasattr(markdown_parser(), "limit")

    def test_build_parsers_sets_the_cap_on_asciidoc(self) -> None:
        from ish import bootstrap
        from ish.adapters.parser._limits import chars_for
        from ish.settings import Settings

        settings = Settings(context_tokens=4096)
        built = [
            p for p in bootstrap.build_parsers(settings) if p.language == "asciidoc"
        ]
        inner = built[0]._inner._inner  # CountLimited > SizeLimited > parser
        assert inner.limit == chars_for(4096)


class TestTables:
    """A table keeps its header with every row, whichever piece it lands in."""

    @staticmethod
    def _parse(tmp_path: Path, body: str, limit: int):
        doc = tmp_path / "d.adoc"
        doc.write_text(body)
        parser = _parser()
        parser.limit = limit
        return parser.parse(doc, doc.read_text())

    def test_a_table_that_fits_moves_whole_to_the_next_piece(
        self, tmp_path: Path
    ) -> None:
        body = "= Doc\n" + "prose line\n" * 8 + "|===\n|A |B\n\n|1 |2\n|===\n"
        chunks = self._parse(tmp_path, body, 100)
        table = next(c for c in chunks if "|A |B" in c.text)
        assert table.text.startswith("|===\n|A |B\n")
        assert table.text.count("|===") == 2

    def test_a_long_table_repeats_its_head_in_each_piece(self, tmp_path: Path) -> None:
        rows = "".join(f"|row{n} |value{n}\n" for n in range(30))
        body = (
            '= Doc\n[cols="1,1", options="header"]\n|===\n|Name |Value\n\n'
            + rows
            + "|===\n"
        )
        chunks = self._parse(tmp_path, body, 200)
        pieces = [c for c in chunks if "|row" in c.text]
        assert len(pieces) > 2
        for piece in pieces:
            assert "|Name |Value\n" in piece.text
            assert piece.text.count("|===") == 2
        later = pieces[1].text
        assert later.startswith(
            '[cols="1,1", options="header"]\n|===\n|Name |Value\n\n'
        )

    def test_a_head_that_opens_inside_an_include_is_repeated(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "head.adoc").write_text(
            "// tag::header_row[]\n"
            '[options="header"]\n'
            "|===\n|Name |Reset\n"
            "// end::header_row[]\n"
        )
        rows = "".join(f"|REG{n} |0x{n}\n" for n in range(30))
        (tmp_path / "rows.adoc").write_text(rows)
        body = (
            "= Doc\ninclude::head.adoc[tags=header_row]\n\n"
            + "include::rows.adoc[]\n" * 3
            + "|===\n"
        )
        chunks = self._parse(tmp_path, body, 600)
        pieces = [c for c in chunks if "|REG" in c.text]
        assert len(pieces) > 1
        assert all("|Name |Reset\n" in p.text for p in pieces)

    def test_a_table_with_no_header_row_repeats_its_delimiter_only(
        self, tmp_path: Path
    ) -> None:
        rows = "".join(f"|row{n}\n" for n in range(40))
        body = "= Doc\n|===\n" + rows + "|===\n"
        pieces = [c for c in self._parse(tmp_path, body, 120) if "|row" in c.text]
        assert pieces[1].text.startswith("|===\n|row")

    def test_a_long_head_is_not_repeated(self, tmp_path: Path) -> None:
        head = "|" + "h" * 80 + "\n"
        rows = "".join(f"|row{n}\n" for n in range(40))
        body = '= Doc\n[options="header"]\n|===\n' + head + "\n" + rows + "|===\n"
        pieces = [c for c in self._parse(tmp_path, body, 200) if "|row" in c.text]
        assert pieces[1].text.startswith("|===\n|row")

    def test_a_table_left_open_still_closes_each_piece(self, tmp_path: Path) -> None:
        rows = "".join(f"|row{n}\n" for n in range(40))
        pieces = [
            c
            for c in self._parse(tmp_path, "= Doc\n|===\n" + rows, 120)
            if "|row" in c.text
        ]
        assert all(p.text.count("|===") >= 1 for p in pieces)
        assert pieces[0].text.endswith("|===\n")


class TestFigures:
    @pytest.mark.parametrize(
        ("line", "text"),
        [
            ("image::timing.svg[Window timing,640]", "Figure: Window timing"),
            (
                'image::timing.svg[alt="Window timing", width=640]',
                "Figure: Window timing",
            ),
            (
                'image::dir/timing.drawio.svg[align="center"]',
                "Figure: timing.drawio.svg",
            ),
            ("image::timing.svg[]", "Figure: timing.svg"),
        ],
    )
    def test_a_figure_reads_as_a_line_of_text(self, tmp_path: Path, line, text) -> None:
        doc = tmp_path / "d.adoc"
        doc.write_text(f"= Doc\n.Timing of the window\n{line}\n")
        (chunk,) = _parser().parse(doc, doc.read_text())
        assert chunk.text == f"= Doc\nTiming of the window\n{text}\n"

    def test_a_literal_block_fence_is_not_a_title(self, tmp_path: Path) -> None:
        doc = tmp_path / "d.adoc"
        doc.write_text("= Doc\n....\nliteral\n....\n")
        (chunk,) = _parser().parse(doc, doc.read_text())
        assert chunk.text.count("....") == 2

    def test_markdown_keeps_its_text(self, tmp_path: Path) -> None:
        doc = tmp_path / "d.md"
        doc.write_text("# Doc\n.not a title\n")
        (chunk,) = markdown_parser().parse(doc, doc.read_text())
        assert ".not a title" in chunk.text


class TestLargeIncludesStandApart:
    """A section of prose that includes a table embedded as the table.

    A section of 1,109 characters of prose and four includes grew to 15,417
    characters, and its first chunk, mostly register rows, fell from the top
    50 to rank 141 for a question its prose answers.
    """

    @staticmethod
    def _parse(tmp_path: Path, body: str) -> list:
        doc = tmp_path / "d.adoc"
        doc.write_text(body)
        return list(_parser().parse(doc, doc.read_text()))

    @staticmethod
    def _rows(tmp_path: Path, count: int) -> None:
        rows = "".join(
            f"|REG{n} |0x{n:04x} |a register of the table\n" for n in range(count)
        )
        (tmp_path / "rows.adoc").write_text(rows)

    def test_the_prose_and_the_table_are_separate_chunks(self, tmp_path: Path) -> None:
        self._rows(tmp_path, 40)
        body = (
            "= Doc\n\n== Errors\n\nTrigger a fault to test the notification path.\n\n"
            "|===\n|Name |Reset\n\ninclude::rows.adoc[]\n|===\n"
        )
        chunks = self._parse(tmp_path, body)
        prose = next(
            c for c in chunks if c.kind == "section" and c.symbol == "Doc > Errors"
        )
        table = next(c for c in chunks if c.kind == "table")
        assert "Trigger a fault" in prose.text
        assert "|REG1 " not in prose.text
        assert "include::rows.adoc[]" in prose.text
        assert (prose.start_line, prose.end_line) == (3, 11)
        assert table.symbol == "Doc > Errors (table)"
        assert (table.start_line, table.end_line) == (7, 11)
        assert table.text.startswith("|===\n|Name |Reset\n")

    def test_a_small_include_stays_in_the_prose(self, tmp_path: Path) -> None:
        (tmp_path / "note.adoc").write_text("A short included sentence.\n")
        chunks = self._parse(tmp_path, "= Doc\n\nProse here.\ninclude::note.adoc[]\n")
        assert [c.kind for c in chunks] == ["document"]
        assert "A short included sentence." in chunks[0].text

    def test_a_section_of_only_a_table_yields_only_the_table(
        self, tmp_path: Path
    ) -> None:
        self._rows(tmp_path, 40)
        chunks = self._parse(
            tmp_path, "= Doc\n\n== Regs\n\n|===\ninclude::rows.adoc[]\n|===\n"
        )
        assert [c.kind for c in chunks if "Regs" in c.symbol] == ["table"]

    def test_a_large_include_outside_a_table_stands_alone(self, tmp_path: Path) -> None:
        self._rows(tmp_path, 40)
        body = (
            "= Doc\n\nSome prose.\n"
            "include::rows.adoc[]\ninclude::rows.adoc[]\n"
            "More prose.\n"
        )
        chunks = self._parse(tmp_path, body)
        tables = [c for c in chunks if c.kind == "table"]
        assert [(c.start_line, c.end_line) for c in tables][0][0] == 4
        assert tables[-1].end_line == 5
        assert "More prose." in chunks[0].text and "|REG1 " not in chunks[0].text

    def test_markdown_keeps_one_chunk_a_section(self, tmp_path: Path) -> None:
        doc = tmp_path / "d.md"
        doc.write_text("# Doc\n\ninclude::rows.adoc[]\n")
        assert [c.kind for c in markdown_parser().parse(doc, doc.read_text())] == [
            "document"
        ]


class CountedLines(list):
    """Count each line that a caller takes, by its number or in a slice."""

    taken = 0

    def __getitem__(self, key):
        found = super().__getitem__(key)
        self.taken += len(found) if isinstance(key, slice) else 1
        return found


class CountedTables(dict):
    """Count each table that a caller looks at."""

    seen = 0

    def values(self):
        for table in super().values():
            self.seen += 1
            yield table


class TestALargeIncludeCostsItsOwnSection:
    """Verify the time to divide a file grows with the file, not with its square.

    A file of 390 KB with 10,000 sections took 19.6 s, because each
    section with a large include copied the lines of the whole file. One
    section with 20,000 tables looked at each table for each include.
    """

    COUNT = 60

    @staticmethod
    def _parser(source: str) -> tuple[AsciiDocParser, Path]:
        parser = AsciiDocParser()
        rows = "|a row of the table\n" * 40
        doc = ROOT / "d.adoc"
        parser.files = MemoryReader(
            {doc: source.encode(), ROOT / "rows.adoc": rows.encode()}
        )
        return parser, doc

    def test_a_section_reads_its_own_lines_alone(self, monkeypatch) -> None:
        part = "== Part\n\nProse.\n\ninclude::rows.adoc[]\n"
        source = "= Doc\n\nProse.\n\n" + part * self.COUNT
        parser, doc = self._parser(source)
        made: list[CountedLines] = []
        expand = parser._expand

        def counted(path: Path, lines: list[str]) -> list[str]:
            made.append(CountedLines(expand(path, lines)))
            return made[0]

        monkeypatch.setattr(parser, "_expand", counted)
        chunks = parser.parse(doc, source)
        kinds = [c.kind for c in chunks]
        assert kinds == ["document", *["section", "table"] * self.COUNT]
        assert made[0].taken <= 8 * len(made[0])

    def test_a_section_looks_at_each_table_once(self, monkeypatch) -> None:
        table = "|===\ninclude::rows.adoc[]\n|===\n\n"
        source = "= Doc\n\nProse.\n\n" + table * self.COUNT
        parser, doc = self._parser(source)
        made: list[CountedTables] = []

        def counted(*args):
            tables, open_at = _tables(*args)
            made.append(CountedTables(tables))
            return made[-1], open_at

        monkeypatch.setattr("ish.adapters.parser.asciidoc.parser._tables", counted)
        chunks = parser.parse(doc, source)
        spans = [(c.start_line, c.end_line) for c in chunks if c.kind == "table"]
        assert spans == [(n, n + 2) for n in range(5, 5 + 4 * self.COUNT, 4)]
        assert sum(tables.seen for tables in made) <= 2 * self.COUNT

    def test_an_include_between_two_tables_stands_alone(self) -> None:
        include = "include::rows.adoc[]\n"
        source = (
            f"= Doc\n\nProse.\n\n{include}\n|===\n|a |b\n|===\n\n{include}\n"
            f"|===\n{include}|===\n\n{include}"
        )
        parser, doc = self._parser(source)
        chunks = parser.parse(doc, source)
        spans = [(c.start_line, c.end_line) for c in chunks if c.kind == "table"]
        assert spans == [(5, 5), (11, 11), (13, 15), (17, 17)]
        assert "|a |b" in chunks[0].text and "a row of the table" not in chunks[0].text

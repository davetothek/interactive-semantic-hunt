"""Test the Tree-sitter parser through its Verilog and SystemVerilog flavor."""

from pathlib import Path

import pytest

from ish.adapters.parser.systemverilog import KINDS, systemverilog_parser
from ish.application.ports.parser import ParseError, Parser

SRC = Path("probe.sv")


@pytest.fixture(scope="module")
def parser():
    return systemverilog_parser()


def listed(parser, source: str, path: Path = SRC) -> list[tuple[str, str | None]]:
    return [(c.kind, c.symbol) for c in parser.parse(path, source)]


class TestIdentity:
    """Verify the parser satisfies the port and claims both languages."""

    def test_satisfies_the_port(self, parser) -> None:
        assert isinstance(parser, Parser)

    def test_language_is_systemverilog(self, parser) -> None:
        assert parser.language == "systemverilog"

    def test_claims_verilog_and_systemverilog_suffixes(self, parser) -> None:
        assert parser.suffixes == {".v", ".vh", ".sv", ".svh"}

    def test_every_kind_is_a_node_type_of_the_grammar(self) -> None:
        """A misspelled node type would match nothing, with no error."""
        import tree_sitter_systemverilog
        from tree_sitter import Language

        grammar = Language(tree_sitter_systemverilog.language())
        unknown = [name for name in KINDS if not grammar.id_for_node_kind(name, True)]
        assert unknown == []


class TestDesignUnits:
    """Verify each design unit is a chunk named from its header."""

    def test_an_ansi_module(self, parser) -> None:
        source = "module m #(parameter W = 8) (input logic clk_i);\nendmodule\n"
        assert listed(parser, source) == [("module", "m")]

    def test_a_verilog_2005_module(self, parser) -> None:
        source = "module old(clk, q);\n  input clk;\n  output q;\nendmodule\n"
        assert listed(parser, source, Path("old.v")) == [("module", "old")]

    def test_an_interface_a_package_and_a_class(self, parser) -> None:
        source = (
            "interface bus_if (input logic clk);\n  logic v;\nendinterface\n"
            "package p;\nendpackage\n"
            "class c extends base;\nendclass\n"
        )
        assert listed(parser, source) == [
            ("interface", "bus_if"),
            ("package", "p"),
            ("class", "c"),
        ]

    def test_a_program_and_a_checker(self, parser) -> None:
        source = "program pr;\nendprogram\nchecker chk(logic a);\nendchecker\n"
        assert listed(parser, source) == [("program", "pr"), ("checker", "chk")]

    def test_a_module_whose_header_names_nothing_keeps_its_chunk(self, parser) -> None:
        """The grammar puts a missing name in the header, and the body stays."""
        assert listed(parser, "module ;\n  assign a = b;\nendmodule\n") == [
            ("module", None)
        ]

    def test_lines_and_text(self, parser) -> None:
        source = "\nmodule m;\n  assign a = b;\nendmodule\n"
        (chunk,) = parser.parse(SRC, source)
        assert (chunk.start_line, chunk.end_line) == (2, 4)
        assert chunk.text == "module m;\n  assign a = b;\nendmodule\n"
        assert chunk.language == "systemverilog"


class TestMembers:
    """Verify the definitions inside a unit get the name of the unit as a prefix."""

    def test_functions_and_tasks_of_a_module(self, parser) -> None:
        source = (
            "module m;\n"
            "  function automatic logic f(input logic a); return a; endfunction\n"
            "  task t(); endtask\n"
            "endmodule\n"
        )
        assert listed(parser, source) == [
            ("module", "m"),
            ("function", "m::f"),
            ("task", "m::t"),
        ]

    def test_methods_and_a_covergroup_of_a_class(self, parser) -> None:
        source = (
            "class mon extends uvm_monitor;\n"
            "  function void build_phase(uvm_phase phase);\n  endfunction\n"
            "  virtual task run_phase(uvm_phase phase);\n  endtask\n"
            "  covergroup cg;\n    coverpoint a;\n  endgroup\n"
            "endclass\n"
        )
        assert listed(parser, source) == [
            ("class", "mon"),
            ("function", "mon::build_phase"),
            ("task", "mon::run_phase"),
            ("covergroup", "mon::cg"),
        ]

    def test_a_prototype_is_not_a_chunk(self, parser) -> None:
        source = (
            "class c;\n"
            "  extern function void ext();\n"
            "  pure virtual task pv();\n"
            "endclass\n"
        )
        assert listed(parser, source) == [("class", "c")]

    def test_a_method_defined_outside_its_class_is_qualified(self, parser) -> None:
        assert listed(parser, "function void c::ext();\nendfunction\n") == [
            ("function", "c::ext")
        ]

    def test_typedefs_of_a_package(self, parser) -> None:
        source = (
            "package p;\n"
            "  typedef enum logic [1:0] { IDLE, BUSY } state_e;\n"
            "  typedef struct packed { logic a; } s_t;\n"
            "endpackage\n"
        )
        assert listed(parser, source) == [
            ("package", "p"),
            ("type", "p::state_e"),
            ("type", "p::s_t"),
        ]

    def test_a_property_and_a_sequence(self, parser) -> None:
        source = (
            "property p_req;\n  @(posedge clk) req |-> ##1 ack;\nendproperty\n"
            "sequence s_ack;\n  ##1 ack;\nendsequence\n"
        )
        assert listed(parser, source) == [("property", "p_req"), ("sequence", "s_ack")]


class TestProcedures:
    """Verify a procedural block is named by its label, or by its keyword."""

    def test_a_labeled_block_is_named_by_its_label(self, parser) -> None:
        source = (
            "module m;\n"
            "  always_ff @(posedge clk_i) begin : p_count\n"
            "    q <= q + 1;\n"
            "  end\n"
            "endmodule\n"
        )
        assert listed(parser, source)[1] == ("always", "m::p_count")

    def test_an_unlabeled_block_is_named_by_its_keyword(self, parser) -> None:
        source = (
            "module m;\n"
            "  always_comb begin\n    x = 1;\n  end\n"
            "  always @(posedge clk) y <= 1;\n"
            "  initial begin\n    $display(1);\n  end\n"
            "  final $display(2);\n"
            "endmodule\n"
        )
        assert listed(parser, source)[1:] == [
            ("always", "m::always_comb"),
            ("always", "m::always"),
            ("initial", "m::initial"),
            ("final", "m::final"),
        ]

    def test_a_block_in_a_generate_loop_is_found(self, parser) -> None:
        source = (
            "module m;\n"
            "  for (genvar i = 0; i < 2; i++) begin : gen_lanes\n"
            "    always_ff @(posedge clk) z[i] <= 0;\n"
            "  end\n"
            "endmodule\n"
        )
        assert listed(parser, source)[1] == ("always", "m::always_ff")


class TestComments:
    """Verify a definition keeps the comments directly above it."""

    def test_line_and_block_comments(self, parser) -> None:
        source = "// Count cycles.\n/* Wraps at W bits. */\nmodule m;\nendmodule\n"
        (chunk,) = parser.parse(SRC, source)
        assert chunk.start_line == 1
        assert chunk.text.startswith("// Count cycles.\n")

    def test_the_comment_of_a_typedef(self, parser) -> None:
        """The comment is a sibling of the data declaration around the typedef."""
        source = "// The states of the fetch FSM.\ntypedef enum { IDLE } state_e;\n"
        (chunk,) = parser.parse(SRC, source)
        assert (chunk.kind, chunk.start_line) == ("type", 1)

    def test_the_comment_of_a_method(self, parser) -> None:
        """The comment is a sibling of the class item around the method."""
        source = (
            "class d;\n"
            "  // Build the monitor.\n"
            "  virtual function void build();\n"
            "  endfunction\n"
            "endclass\n"
        )
        method = parser.parse(SRC, source)[1]
        assert (method.symbol, method.start_line, method.end_line) == ("d::build", 2, 4)

    def test_a_comment_after_a_blank_line_stays_out(self, parser) -> None:
        source = "// Licence.\n\nmodule m;\nendmodule\n"
        (chunk,) = parser.parse(SRC, source)
        assert chunk.start_line == 3


class TestFilesWithoutADefinition:
    """Verify a header of parameters is one chunk, named after the file."""

    def test_a_header_of_parameters_is_one_chunk(self, parser) -> None:
        source = "`define RESET_BIT 6\nlocalparam int Width = 32;\n"
        (chunk,) = parser.parse(Path("rtl/defs.svh"), source)
        assert (chunk.kind, chunk.symbol) == ("file", "defs")
        assert (chunk.start_line, chunk.end_line) == (1, 2)
        assert chunk.text == source

    def test_a_long_header_divides_at_its_blank_lines(self, parser) -> None:
        pump, valve = (
            f"// The {name}s.\n"
            + "".join(f"localparam int {name}Width{n} = {n};\n" for n in range(30))
            for name in ("Pump", "Valve")
        )
        chunks = parser.parse(Path("rtl/defs.svh"), f"{pump}\n{valve}")
        assert [c.text for c in chunks] == [pump, valve]
        assert {(c.kind, c.symbol) for c in chunks} == {("file", "defs")}
        assert [(c.start_line, c.end_line) for c in chunks] == [(1, 31), (33, 63)]

    def test_a_file_with_an_error_and_no_definition_is_one_chunk(self, parser) -> None:
        source = "parameter int XLEN = 32;\nfoo bar[$] = {;\n"
        (chunk,) = parser.parse(SRC, source)
        assert chunk.kind == "file"

    def test_a_long_file_keeps_the_text_that_the_grammar_cannot_read(
        self, parser
    ) -> None:
        widths = "".join(f"localparam int Width{n} = {n};\n" for n in range(30))
        broken = "$$$ @@@ )(\n"
        chunks = parser.parse(SRC, f"{widths}\n{broken}")
        assert "".join(c.text for c in chunks) == widths + broken

    def test_a_file_of_comments_is_empty(self, parser) -> None:
        assert parser.parse(SRC, "// Nothing here.\n/* Nor here. */\n") == []

    def test_an_empty_file_is_empty(self, parser) -> None:
        assert parser.parse(SRC, "") == []

    def test_a_file_the_grammar_cannot_read_raises(self, parser) -> None:
        with pytest.raises(ParseError):
            parser.parse(SRC, ")))) ;;;; ((((\n")


class TestATreeOfAnyDepth:
    """An assignment of 1,500 terms raised RecursionError and hid the module."""

    DEPTH = 20_000

    def test_a_long_sum_hides_no_definition(self, parser) -> None:
        source = (
            "module m;\nassign x = " + "1+" * self.DEPTH + "1;\n"
            "task t; endtask\nendmodule\n"
        )
        assert [name for _kind, name in listed(parser, source)] == ["m", "m::t"]

    def test_the_label_below_many_timing_controls(self, parser) -> None:
        source = (
            "module m;\ninitial " + "@(a) " * self.DEPTH + "begin : p_wait\nend\n"
            "endmodule\n"
        )
        assert ("initial", "m::p_wait") in listed(parser, source)

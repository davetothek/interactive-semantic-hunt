"""Test the Tree-sitter parser through its C and C++ flavor."""

from pathlib import Path

import pytest

from ish.adapters.parser import _tree_sitter
from ish.adapters.parser.cpp import cpp_parser
from ish.application.ports.parser import ParseError, Parser

SRC = Path("probe.cpp")


@pytest.fixture(scope="module")
def parser():
    return cpp_parser()


def symbols(parser, source: str, path: Path = SRC) -> list[str | None]:
    return [c.symbol for c in parser.parse(path, source)]


class TestIdentity:
    """Verify the parser satisfies the port and claims both languages."""

    def test_satisfies_the_port(self, parser) -> None:
        assert isinstance(parser, Parser)

    def test_language_is_cpp(self, parser) -> None:
        assert parser.language == "cpp"

    def test_claims_c_and_cpp_suffixes(self, parser) -> None:
        for suffix in (".c", ".h", ".cpp", ".hpp", ".cc", ".cxx"):
            assert suffix in parser.suffixes

    def test_owns_the_ambiguous_header_suffix(self, parser) -> None:
        """One parser owns .h, so no conflict can arise."""
        assert ".h" in parser.suffixes


class TestFunctions:
    """Verify plain functions."""

    def test_c_function(self, parser) -> None:
        assert symbols(parser, "int gcd(int a, int b) { return a; }\n") == ["gcd"]

    def test_static_function(self, parser) -> None:
        assert symbols(parser, "static void helper(void) {}\n") == ["helper"]

    def test_pointer_return(self, parser) -> None:
        assert symbols(parser, "char *dup(const char *s) { return 0; }\n") == ["dup"]

    def test_prototype_is_chunked(self, parser) -> None:
        """A header is mostly declarations, so they are its content."""
        assert symbols(parser, "int later(int a);\n") == ["later"]

    def test_line_numbers(self, parser) -> None:
        chunks = parser.parse(SRC, "\n\nint f(void) {\n  return 1;\n}\n")
        assert (chunks[0].start_line, chunks[0].end_line) == (3, 5)

    def test_language_is_stamped(self, parser) -> None:
        chunks = parser.parse(SRC, "int f(void) {}\n")
        assert chunks[0].language == "cpp"


class TestDocComments:
    """Verify that an attached comment travels with the definition."""

    def test_line_comment_is_included(self, parser) -> None:
        source = "// Add two integers.\nint add(int a, int b) { return a + b; }\n"
        chunk = parser.parse(SRC, source)[0]
        assert chunk.start_line == 1
        assert chunk.text.startswith("// Add two integers.")

    def test_block_comment_is_included(self, parser) -> None:
        source = "/* Compute a thing. */\nint go(void) { return 0; }\n"
        assert parser.parse(SRC, source)[0].start_line == 1

    def test_a_separated_comment_is_left_out(self, parser) -> None:
        """A blank line means the comment belongs to something else."""
        source = "// Unrelated note.\n\nint go(void) { return 0; }\n"
        assert parser.parse(SRC, source)[0].start_line == 3


class TestTypes:
    """Verify classes, structs, unions, and enums."""

    def test_class(self, parser) -> None:
        assert symbols(parser, "class Widget { int x; };\n") == ["Widget"]

    def test_struct(self, parser) -> None:
        assert symbols(parser, "struct Point { double x, y; };\n") == ["Point"]

    def test_union(self, parser) -> None:
        assert symbols(parser, "union Value { int i; float f; };\n") == ["Value"]

    def test_enum(self, parser) -> None:
        assert symbols(parser, "enum Color { RED, GREEN };\n") == ["Color"]

    def test_kinds_are_distinct(self, parser) -> None:
        source = "class A {};\nstruct B {};\nenum C { X };\nint d(void) {}\n"
        kinds = [c.kind for c in parser.parse(SRC, source)]
        assert kinds == ["class", "struct", "enum", "function"]

    def test_forward_declaration_is_not_a_definition(self, parser) -> None:
        assert symbols(parser, "struct Opaque;\nclass Fwd;\n") == []

    def test_a_type_reference_makes_no_second_chunk(self, parser) -> None:
        """`struct Node *next` names Node but does not define it again."""
        source = "struct Node { int v; struct Node *next; };\n"
        assert symbols(parser, source) == ["Node"]

    def test_anonymous_type_has_no_symbol(self, parser) -> None:
        chunks = parser.parse(SRC, "typedef enum { RED } Color;\n")
        assert chunks[0].symbol is None


class TestNesting:
    """Verify qualified names."""

    SOURCE = (
        "namespace geometry {\n"
        "class Point {\n"
        "public:\n"
        "  double norm() const { return 0.0; }\n"
        "};\n"
        "}\n"
    )

    def test_members_are_qualified(self, parser) -> None:
        assert "geometry::Point::norm" in symbols(parser, self.SOURCE)

    def test_class_is_qualified_by_namespace(self, parser) -> None:
        assert "geometry::Point" in symbols(parser, self.SOURCE)

    def test_namespace_itself_is_a_chunk(self, parser) -> None:
        assert "geometry" in symbols(parser, self.SOURCE)

    def test_out_of_line_definition_keeps_its_qualifier(self, parser) -> None:
        source = "double Point::norm() const { return 0.0; }\n"
        assert symbols(parser, source) == ["Point::norm"]


class TestErrorHandling:
    """Verify the error-tolerant contract."""

    def test_partial_parse_returns_what_was_read(self, parser) -> None:
        """Tree-sitter recovers, so a good definition must survive."""
        source = "int good(void) { return 1; }\n\nint bad( { { {\n"
        assert "good" in symbols(parser, source)

    def test_unreadable_source_raises(self, parser) -> None:
        with pytest.raises(ParseError):
            parser.parse(SRC, "$$$ ((( ]]] ###\n")

    def test_empty_file_is_not_an_error(self, parser) -> None:
        assert parser.parse(SRC, "") == []

    def test_comments_only_is_not_an_error(self, parser) -> None:
        assert parser.parse(SRC, "// nothing here\n") == []


class TestUnicode:
    """Verify that byte offsets and line numbers survive wide characters."""

    def test_name_after_a_unicode_comment(self, parser) -> None:
        source = "// café naïve — notes\nint after(void) { return 0; }\n"
        chunk = parser.parse(SRC, source)[0]
        assert chunk.symbol == "after"
        assert chunk.start_line == 1


class TestDeclarations:
    """Verify header content, which is declarations rather than bodies."""

    HEADER = (
        "/* Compute a checksum. */\n"  # 1
        "unsigned checksum(const char *d);\n"  # 2
        "\n"  # 3
        "class Widget {\n"  # 4
        "public:\n"  # 5
        "    /// Draw the widget.\n"  # 6
        "    void draw(Surface& s) const;\n"  # 7
        "    int width() const;\n"  # 8
        "    virtual ~Widget();\n"  # 9
        "private:\n"  # 10
        "    int width_;\n"  # 11
        "    Surface* surface_;\n"  # 12
        "};\n"  # 13
    )

    def test_a_header_is_more_than_one_chunk(self, parser) -> None:
        """The whole class as a single blob is not searchable enough."""
        assert len(parser.parse(Path("w.h"), self.HEADER)) == 5

    def test_free_function_declaration(self, parser) -> None:
        assert "checksum" in symbols(parser, self.HEADER, Path("w.h"))

    def test_method_declarations_are_qualified(self, parser) -> None:
        found = symbols(parser, self.HEADER, Path("w.h"))
        assert "Widget::draw" in found
        assert "Widget::width" in found

    def test_destructor_is_found(self, parser) -> None:
        assert "Widget::~Widget" in symbols(parser, self.HEADER, Path("w.h"))

    def test_data_members_are_not_chunked(self, parser) -> None:
        """A field carries nothing to search for."""
        found = symbols(parser, self.HEADER, Path("w.h"))
        assert "Widget::width_" not in found
        assert "Widget::surface_" not in found

    def test_declaration_keeps_its_doc_comment(self, parser) -> None:
        chunks = parser.parse(Path("w.h"), self.HEADER)
        draw = next(c for c in chunks if c.symbol == "Widget::draw")
        assert draw.start_line == 6
        assert "Draw the widget" in draw.text

    def test_declaration_kind(self, parser) -> None:
        chunks = parser.parse(Path("w.h"), self.HEADER)
        draw = next(c for c in chunks if c.symbol == "Widget::draw")
        assert draw.kind == "declaration"

    def test_a_variable_is_not_a_declaration_chunk(self, parser) -> None:
        assert symbols(parser, "static int counter = 0;\n") == []


class TestRedundantDeclarations:
    """Verify that a file does not list a function twice."""

    def test_prototype_yields_to_its_definition(self, parser) -> None:
        source = "int gcd(int a, int b);\n\nint gcd(int a, int b) { return a; }\n"
        chunks = parser.parse(Path("m.c"), source)
        assert [c.symbol for c in chunks] == ["gcd"]
        assert chunks[0].kind == "function"

    def test_an_undefined_prototype_survives(self, parser) -> None:
        source = "void defined(void) {}\nvoid only_declared(void);\n"
        assert symbols(parser, source, Path("m.c")) == ["defined", "only_declared"]

    def test_declaration_in_a_header_is_kept(self, parser) -> None:
        """Nothing defines it here, so it is the only record of the API."""
        assert symbols(parser, "void api(void);\n", Path("a.h")) == ["api"]


class TestMethodKind:
    """Verify that a definition inside a class reads as a method."""

    SOURCE = "class A {\npublic:\n  void run() { }\n  bool done() const;\n};\n"

    def test_inline_definition_is_a_method(self, parser) -> None:
        chunks = parser.parse(Path("a.hpp"), self.SOURCE)
        run = next(c for c in chunks if c.symbol == "A::run")
        assert run.kind == "method"

    def test_free_function_stays_a_function(self, parser) -> None:
        chunks = parser.parse(SRC, "void loose(void) {}\n")
        assert chunks[0].kind == "function"


C_FILE = Path("probe.c")

KNR = "int add(a, b)\nint a;\nint b;\n{\n    return a + b;\n}\n"


class TestKAndRDefinitions:
    """The C++ grammar cannot read a K&R definition, and dropped it.

    A K&R definition declares its parameters between the parameter list
    and the body. A file of them alone raised ParseError, and one beside
    a modern definition lost the K&R one with no signal. A .c file whose
    tree holds an error is read again with the C grammar.
    """

    def test_a_file_of_k_and_r_definitions_is_read(self, parser) -> None:
        (chunk,) = parser.parse(C_FILE, KNR)
        assert (chunk.kind, chunk.symbol) == ("function", "add")
        assert (chunk.start_line, chunk.end_line) == (1, 6)
        assert chunk.text == KNR

    def test_a_k_and_r_definition_beside_a_modern_one(self, parser) -> None:
        source = KNR + "\nvoid next(void)\n{\n    n = 1;\n}\n"
        assert symbols(parser, source, C_FILE) == ["add", "next"]

    def test_the_chunks_keep_the_language_of_the_parser(self, parser) -> None:
        assert {c.language for c in parser.parse(C_FILE, KNR)} == {"cpp"}

    def test_a_header_is_read_by_the_cpp_grammar_alone(self, parser) -> None:
        """A header may hold C++, so it gets no second reading."""
        with pytest.raises(ParseError):
            parser.parse(Path("probe.h"), KNR)

    def test_a_clean_file_is_parsed_once(self, monkeypatch) -> None:
        fresh = cpp_parser()
        build, grammars = _tree_sitter._build_parser, []

        def built(grammar: object) -> object:
            grammars.append(grammar)
            return build(grammar)

        monkeypatch.setattr(_tree_sitter, "_build_parser", built)
        assert symbols(fresh, "void f(void)\n{\n}\n", C_FILE) == ["f"]
        assert grammars == [fresh._grammar]

    def test_the_cpp_reading_stays_when_the_c_grammar_reads_worse(self, parser) -> None:
        """C++ in a .c file, with an error both grammars meet."""
        source = (
            "class Widget {\n  public:\n    void draw();\n};\n"
            'SECTION(".text")\n'
            "void Widget::draw() {\n}\n"
        )
        found = symbols(parser, source, C_FILE)
        assert "Widget" in found and "Widget::draw" in found

    def test_a_reading_that_loses_a_chunk_is_not_kept(self) -> None:
        """Fewer errors alone do not win. The fallback must keep every chunk."""
        from ish.adapters.parser import _tree_sitter

        class Node:
            def __init__(self, error: bool) -> None:
                self.has_error = error
                self.is_error = error
                self.is_missing = False
                self.children: list = []

        class Tree:
            def __init__(self, error: bool) -> None:
                self.root_node = Node(error)

        fresh = cpp_parser()
        main_chunks = fresh.parse(C_FILE, "void f(void)\n{\n}\n")
        readings = iter([(Tree(True), list(main_chunks)), (Tree(False), [])])
        fresh._read = lambda *args: next(readings)
        assert fresh.parse(C_FILE, "") == list(main_chunks)
        assert _tree_sitter._errors(Node(False)) == 0


class TestSystemC:
    """Verify a SystemC module reads as the struct its macro declares."""

    def listed(self, parser, source: str) -> list[tuple[str, str | None]]:
        return [(c.kind, c.symbol) for c in parser.parse(SRC, source)]

    def test_a_module_is_a_struct_named_by_its_macro(self, parser) -> None:
        """The grammar reads `SC_MODULE(stimulus) {` as a function named SC_MODULE."""
        source = (
            "SC_MODULE(stimulus) {\n"
            "  sc_in<bool> clk;\n"
            "  SC_CTOR(stimulus) {\n"
            "    SC_METHOD(entry);\n"
            "  }\n"
            "  void entry() {}\n"
            "};\n"
        )
        assert self.listed(parser, source) == [
            ("struct", "stimulus"),
            ("method", "stimulus::stimulus"),
            ("method", "stimulus::entry"),
        ]

    def test_the_text_of_a_chunk_is_the_text_of_the_file(self, parser) -> None:
        source = "// Drive the filter.\nSC_MODULE( fir )\n{\n};\n"
        (chunk,) = parser.parse(SRC, source)
        assert chunk.text == source
        assert (chunk.start_line, chunk.end_line) == (1, 4)

    def test_a_constructor_in_a_plain_class(self, parser) -> None:
        source = (
            'class top : public sc_core::sc_module {\n  SC_CTOR(top) : p("p") {}\n};\n'
        )
        assert self.listed(parser, source) == [("class", "top"), ("method", "top::top")]

    def test_a_constructor_with_parameters(self, parser) -> None:
        """IEEE 1666-2023 adds the parameters of the constructor after the name."""
        source = "SC_MODULE(m) {\n  SC_CTOR(m, int a, int b) {}\n};\n"
        assert self.listed(parser, source) == [("struct", "m"), ("method", "m::m")]

    def test_has_process_is_not_a_declaration(self, parser) -> None:
        source = (
            "struct producer : sc_module {\n"
            "  SC_HAS_PROCESS(producer);\n"
            "  producer(sc_module_name n) : sc_module(n) {}\n"
            "};\n"
        )
        assert self.listed(parser, source) == [
            ("struct", "producer"),
            ("method", "producer::producer"),
        ]


class TestSystemCRewrite:
    """Verify the rewrite keeps every line and leaves the rest of the file alone."""

    def test_a_file_with_no_macro_is_unchanged(self) -> None:
        from ish.adapters.parser.cpp import systemc

        source = "int SC_X(void);\n"
        assert systemc(source) == source
        assert systemc("int f();\n") == "int f();\n"

    def test_each_macro_is_written_as_cpp(self) -> None:
        from ish.adapters.parser.cpp import systemc

        assert systemc(
            "SC_MODULE( m ) {\n  SC_CTOR(m) {}\n  SC_HAS_PROCESS(m);\n};\n"
        ) == ("struct m {\n  m() {}\n  \n};\n")

    def test_a_directive_stays_as_it_is(self) -> None:
        from ish.adapters.parser.cpp import systemc

        source = "#define SC_MODULE(n) struct n : sc_module\nSC_MODULE(x) {};\n"
        assert (
            systemc(source)
            == "#define SC_MODULE(n) struct n : sc_module\nstruct x {};\n"
        )

    def test_a_macro_split_over_lines_keeps_its_lines(self) -> None:
        from ish.adapters.parser.cpp import systemc

        source = "SC_MODULE(\n  m\n) {};\n"
        assert systemc(source) == source


DEPTH = 20_000
"""Levels of a tree. The call stack of Python holds about 1,000."""


class TestATreeOfAnyDepth:
    """A long sum or a deep call nests one level for each term.

    The walk used the call stack, so 1,500 terms in one initializer
    raised RecursionError, and the file lost every definition.
    """

    def test_a_long_sum_hides_no_definition(self, parser) -> None:
        source = "int x = " + "1+" * DEPTH + "1;\nint f() {}\n"
        assert symbols(parser, source) == ["f"]

    def test_a_deep_expression_outside_a_definition(self, parser) -> None:
        source = "x = " + "(" * DEPTH + "1" + ")" * DEPTH + ";\nint f() {}\n"
        assert symbols(parser, source) == ["f"]

    def test_a_name_behind_many_pointers(self, parser) -> None:
        source = "int " + "*" * DEPTH + "f() {}\n"
        assert symbols(parser, source) == ["f"]

    def test_the_errors_of_a_deep_tree_are_counted(self, parser) -> None:
        """The C grammar reads the file again, and its errors are compared."""
        source = KNR + "x = " + "(" * DEPTH + "1 1" + ")" * DEPTH + ";\n"
        assert symbols(parser, source, C_FILE) == ["add"]

    def test_a_function_in_many_nested_namespaces(self, parser) -> None:
        depth = 600
        source = "namespace a {\n" * depth + "void f() {}\n" + "}\n" * depth
        chunks = parser.parse(SRC, source)
        assert len(chunks) == depth + 1
        assert chunks[-1].symbol == "::".join(["a"] * depth + ["f"])


class DownwardNode:
    """A node that refuses each lookup that searches the tree from its root."""

    def __init__(self, node) -> None:
        self._node = node

    @property
    def children(self) -> list["DownwardNode"]:
        return [DownwardNode(child) for child in self._node.children]

    def child_by_field_name(self, name: str) -> "DownwardNode | None":
        child = self._node.child_by_field_name(name)
        return child and DownwardNode(child)

    def __getattr__(self, name: str):
        assert name not in {"parent", "prev_sibling", "next_sibling"}
        return getattr(self._node, name)


class DownwardTree:
    """A tree whose root is a ``DownwardNode``."""

    def __init__(self, tree) -> None:
        self.root_node = DownwardNode(tree.root_node)


class TestALongRunOfComments:
    """80,000 lines of comments above one function took 13.8 s.

    Tree-sitter finds the sibling before a node, and the parent of a
    node, from the root of the tree. A run of comments then costs the
    square of its length.
    """

    def test_the_walk_only_looks_down(self, parser, monkeypatch) -> None:
        library = _tree_sitter._build_parser(parser._grammar)

        class Downward:
            def parse(self, read, progress_callback) -> DownwardTree:
                tree = library.parse(read, progress_callback=progress_callback)
                return DownwardTree(tree)

        monkeypatch.setattr(_tree_sitter, "_build_parser", lambda _: Downward())
        source = "int a;\n// one\n// two\nint f() {}\n"
        (chunk,) = parser.parse(SRC, source)
        assert (chunk.start_line, chunk.end_line) == (2, 4)

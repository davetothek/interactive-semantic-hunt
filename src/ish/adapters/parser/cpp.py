"""Read C and C++ with the Tree-sitter C++ grammar.

The walk lives in ``_tree_sitter.py``. This module names the node types
that become chunks, and which of them nest their children.

SystemC is C++ with macros the grammar cannot expand. It reads
``SC_MODULE(fir) {`` as a function named ``SC_MODULE``. ``systemc()``
writes each macro as the C++ it stands for before the grammar reads the
file, so a module is a struct named ``fir`` and its constructor and
processes are its methods.
"""

import re

from ish.adapters.parser._tree_sitter import TreeSitterParser

# `SC_MODULE(fir)` declares `struct fir : sc_core::sc_module`.
_SC_MODULE = re.compile(r"\bSC_MODULE[ \t]*\([ \t]*(\w+)[ \t]*\)")
# `SC_CTOR(fir)` declares the constructor `fir(sc_core::sc_module_name)`.
# IEEE 1666-2023 adds the parameters of the constructor after the name.
_SC_CTOR = re.compile(r"\bSC_CTOR[ \t]*\([ \t]*(\w+)[ \t]*(?:,([^()\n]*))?\)")
# `SC_HAS_PROCESS(fir);` declares a type alias, which is not a definition.
_SC_HAS_PROCESS = re.compile(r"\bSC_HAS_PROCESS[ \t]*\([ \t]*\w+[ \t]*\)[ \t]*;")
# A directive line defines the macros, so it stays as it is. Each pattern
# matches inside one line, so a rewrite never adds or drops a line break.
_DIRECTIVE = re.compile(r"^[ \t]*#.*$", re.MULTILINE)


def cpp_parser() -> TreeSitterParser:
    """Build the C and C++ parser.

    One parser owns both languages. The C++ grammar reads nearly all C,
    and the two share the ``.h`` suffix, so splitting them would leave
    every header ambiguous. It cannot read a K&R definition, which
    declares its parameters between the parameter list and the body. A
    ``.c`` file it leaves an error in is read again with the C grammar.
    """
    import tree_sitter_c
    import tree_sitter_cpp

    return TreeSitterParser(
        language="cpp",
        suffixes=frozenset({".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx"}),
        grammar=tree_sitter_cpp.language(),
        fallbacks={".c": tree_sitter_c.language()},
        rewrite=systemc,
        kinds={
            "function_definition": "function",
            "class_specifier": "class",
            "struct_specifier": "struct",
            "union_specifier": "union",
            "enum_specifier": "enum",
            "namespace_definition": "namespace",
            # A header is mostly declarations, so they are its content.
            "declaration": "declaration",
            "field_declaration": "declaration",
        },
        member_kinds={"function_definition": "method"},
        needs_function=frozenset({"declaration", "field_declaration"}),
        containers=frozenset(
            {"class_specifier", "struct_specifier", "namespace_definition"}
        ),
        needs_body=frozenset(
            {
                "class_specifier",
                "struct_specifier",
                "union_specifier",
                "enum_specifier",
            }
        ),
    )


def systemc(source: str) -> str:
    """Return *source* with each SystemC module macro written as plain C++.

    Keep every line break, so each line of the result is the same line
    of the file. Leave a directive line as it is, because the macros are
    defined there. Return a file with no SystemC macro unchanged.
    """
    if "SC_" not in source:
        return source
    parts: list[str] = []
    end = 0
    for directive in _DIRECTIVE.finditer(source):
        parts.append(_expand(source[end : directive.start()]))
        parts.append(directive.group(0))
        end = directive.end()
    parts.append(_expand(source[end:]))
    return "".join(parts)


def _expand(code: str) -> str:
    code = _SC_MODULE.sub(r"struct \1", code)
    code = _SC_CTOR.sub(lambda m: f"{m[1]}({m[2] or ''})", code)
    return _SC_HAS_PROCESS.sub("", code)

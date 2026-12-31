"""Read C and C++ with the Tree-sitter C++ grammar.

The walk lives in ``_tree_sitter.py``. This module names the node types
that become chunks, and which of them nest their children.

SystemC is C++ with macros the grammar cannot expand. It reads
``SC_MODULE(fir) {`` as a function named ``SC_MODULE``. ``systemc()``
writes each macro as the C++ it stands for before the grammar reads the
file, so a module is a struct named ``fir`` and its constructor and
processes are its methods.

A header can hold nothing but values, such as the stack size of each
task. No definition names them, so ``_values()`` finds them, and the file
becomes chunks with the name of the file.
"""

import re
from collections.abc import Iterator
from typing import Any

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

# The nodes whose children are at the scope of the file. A declaration
# below any other node is a local variable or a member of a type.
_FILE_SCOPE = frozenset(
    {
        "translation_unit",
        "preproc_if",
        "preproc_ifdef",
        "preproc_elif",
        "preproc_elifdef",
        "preproc_else",
        "linkage_specification",
        "declaration_list",
        "template_declaration",
        "ERROR",
    }
)
_MACROS = frozenset({"preproc_def", "preproc_function_def"})
_VARIABLE = "declaration"
_CONSTANT = frozenset({b"const", b"constexpr"})
# The end of a line that a backslash does not continue.
_LINE_END = re.compile(rb"(?<!\\)(?<!\\\r)\n")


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
        # A header of macros and constants holds the values a reader looks
        # for, so it gives chunks although it defines nothing else.
        whole_file="file",
        values=_values,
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


def _values(root: Any, data: bytes) -> Iterator[Any]:
    """Yield each node that defines a value at the scope of the file, in order.

    A value is a constant, or a macro with a body. A macro with parameters
    counts too. Its body says how to make a value, such as the address of a
    register, and no other chunk holds it. The macro of an include guard is
    no value, with or without a body.
    """
    guard = _guard(root, data)
    waiting = [root]
    while waiting:
        node = waiting.pop()
        if node.type in _MACROS:
            if _body(node, data) and node != guard:
                yield node
        elif node.type == _VARIABLE:
            if _is_constant(node, data):
                yield node
        elif node.type in _FILE_SCOPE:
            waiting.extend(reversed(node.children))


def _is_constant(declaration: Any, data: bytes) -> bool:
    """Return True when *declaration* gives a constant its first value.

    A variable that can change is state, and a constant with no first value
    gets it in another file. The constant can be the name, or what the name
    points to. In plain words, the grammar reads `Close valve;` as a
    variable, and such text has no constant.
    """
    node = next((n for n in declaration.children if n.type == "init_declarator"), None)
    if node is None:
        return False
    around = [declaration]
    while node is not None:
        around.append(node)
        node = node.child_by_field_name("declarator")
    return any(
        child.type == "type_qualifier" and _text(child, data) in _CONSTANT
        for node in around
        for child in node.children
    )


def _body(macro: Any, data: bytes) -> bytes:
    """Return the body of *macro* with no comment, empty when it has none.

    When a blank follows the name of a macro with no body, the grammar takes
    the next line as the body. A real body starts on the line of the name, or
    after a backslash at the end of that line.
    """
    value = macro.child_by_field_name("value")
    if value is None:
        return b""
    before = macro.children[macro.children.index(value) - 1]
    if _LINE_END.search(data[before.end_byte : value.start_byte]):
        return b""
    return _text(value, data).split(b"//", 1)[0].strip()


def _guard(root: Any, data: bytes) -> Any:
    """Return the macro of the include guard of a file, or None.

    The guard is the first `#ifndef` at the top of the file that gives its own
    macro the body `1`. A second one is a flag with a default, and so is one
    inside another `#if`. A guard whose macro has no body needs
    no answer here. An `#ifndef` around a macro with another body gives the
    macro its default value.
    """
    return next(
        (
            macro
            for block in root.children
            if (name := _undefined(block)) is not None
            for macro in block.children
            if macro.type == "preproc_def"
            and _text(macro.child_by_field_name("name"), data) == _text(name, data)
            and _body(macro, data) == b"1"
        ),
        None,
    )


def _undefined(node: Any) -> Any:
    """Return the macro that `#ifndef` or `#if !defined()` asks for, or None."""
    if node.type == "preproc_ifdef":
        asks = node.children[0].type == "#ifndef"
        return node.child_by_field_name("name") if asks else None
    test = node.child_by_field_name("condition")
    if test is None or test.type != "unary_expression":
        return None
    asked = test.child_by_field_name("argument").children
    return next((child for child in asked if child.type == "identifier"), None)


def _text(node: Any, data: bytes) -> bytes:
    return data[node.start_byte : node.end_byte]

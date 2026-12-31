"""Read Verilog and SystemVerilog with the Tree-sitter SystemVerilog grammar.

The walk lives in ``_tree_sitter.py``. This module names the node types
that become chunks, which of them nest their children, and where the
grammar keeps the name of each.
"""

from typing import Any

from ish.adapters.parser._tree_sitter import TreeSitterParser

# A design unit, or a class, holds the definitions that get its name as
# a prefix.
_CONTAINERS = frozenset(
    {
        "module_declaration",
        "interface_declaration",
        "program_declaration",
        "package_declaration",
        "class_declaration",
        "checker_declaration",
    }
)

# A module, an interface, a program, a function, or a task keeps its name
# in a header node, not in a field of its own.
_HEADERS = frozenset(
    {
        "module_ansi_header",
        "module_nonansi_header",
        "interface_ansi_header",
        "interface_nonansi_header",
        "program_ansi_header",
        "program_nonansi_header",
        "function_body_declaration",
        "task_body_declaration",
    }
)

# A procedural block has no name. Its label, `begin : p_count`, sits in
# the first block of its statement, under these wrappers.
_PROCEDURES = frozenset({"always_construct", "initial_construct", "final_construct"})
_WRAPPERS = frozenset(
    {
        "statement",
        "statement_item",
        "statement_or_null",
        "procedural_timing_control_statement",
    }
)
_BLOCKS = frozenset({"seq_block", "par_block"})

_IDENTIFIERS = frozenset({"simple_identifier", "escaped_identifier"})

# A typedef sits in a data declaration, a method in a class item, and an
# item of a package or a module in an item node. The comments above the
# definition are siblings of the outermost of these.
_WRAPPERS_OF_DEFINITIONS = frozenset(
    {
        "data_declaration",
        "class_method",
        "class_item",
        "package_item",
        "module_item",
        "interface_item",
    }
)

KINDS = {
    "module_declaration": "module",
    "interface_declaration": "interface",
    "program_declaration": "program",
    "package_declaration": "package",
    "class_declaration": "class",
    "checker_declaration": "checker",
    "function_declaration": "function",
    "task_declaration": "task",
    "always_construct": "always",
    "initial_construct": "initial",
    "final_construct": "final",
    "covergroup_declaration": "covergroup",
    "property_declaration": "property",
    "sequence_declaration": "sequence",
    "type_declaration": "type",
}
"""The node types that become chunks, and the kind of each."""


def systemverilog_parser() -> TreeSitterParser:
    """Build the Verilog and SystemVerilog parser.

    One parser reads both languages. SystemVerilog is a superset of
    Verilog, and on 121 Verilog files of two public cores the
    SystemVerilog grammar left an error in fewer files than the Verilog
    grammar did.
    """
    import tree_sitter_systemverilog

    return TreeSitterParser(
        language="systemverilog",
        suffixes=frozenset({".v", ".vh", ".sv", ".svh"}),
        grammar=tree_sitter_systemverilog.language(),
        kinds=KINDS,
        containers=_CONTAINERS,
        namer=_name,
        comments=frozenset({"one_line_comment", "block_comment"}),
        wrappers=_WRAPPERS_OF_DEFINITIONS,
        # A header of parameters and macros holds the values a reader
        # looks for, so it gives chunks although it defines nothing else.
        whole_file="file",
    )


def _name(node: Any, data: bytes) -> str:
    """Return the name of the definition *node*, or an empty string.

    Name a procedural block by its label, and by its keyword when it has
    no label, so `always_ff` in module `m` reads as `m::always_ff`.
    Qualify a function defined outside its class, `c::ext`, by its scope.
    """
    if node.type in _PROCEDURES:
        return _label(node, data) or _text(node.children[0], data)
    if node.type == "type_declaration":
        names = [child for child in node.children if child.type in _IDENTIFIERS]
        return _text(names[-1], data) if names else ""
    named = node.child_by_field_name("name")
    if named is not None:
        scopes = [child for child in node.children if child.type == "class_scope"]
        return "".join(_text(part, data) for part in [*scopes, named])
    header = next((child for child in node.children if child.type in _HEADERS), None)
    return _name(header, data) if header is not None else ""


def _label(node: Any, data: bytes) -> str:
    """Return the label of the first block of a procedure, or an empty string.

    Each `@(a)` before the block nests it one level, so go down in a loop.
    """
    below = _WRAPPERS | _BLOCKS
    while node is not None and node.type not in _BLOCKS:
        node = next((child for child in node.children if child.type in below), None)
    if node is None:
        return ""
    labels = [part for part in node.children if part.type in _IDENTIFIERS]
    return _text(labels[0], data) if labels else ""


def _text(node: Any, data: bytes) -> str:
    return data[node.start_byte : node.end_byte].decode("utf-8", "replace")

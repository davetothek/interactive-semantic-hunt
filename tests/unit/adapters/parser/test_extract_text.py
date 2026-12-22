"""Test where a definition starts for the Python parser adapter."""

import ast

from ish.adapters.parser.python import _start_line


def test_start_line_without_decorator():
    node = ast.parse("def f():\n    pass\n").body[0]
    assert isinstance(node, ast.FunctionDef)
    assert _start_line(node) == 1


def test_start_line_with_decorators():
    node = ast.parse("@one\n@two\ndef f():\n    pass\n").body[0]
    assert isinstance(node, ast.FunctionDef)
    assert _start_line(node) == 1

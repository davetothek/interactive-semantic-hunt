"""Test that the interfaces share code only through neutral modules.

A module of ``src/ish/interfaces/`` outside a front end imports no
front end. A front end imports no other front end. Only the entry
points under ``cli/`` start another interface.
"""

import ast
from pathlib import Path

import pytest

import ish.interfaces

ROOT = Path(ish.interfaces.__file__).parent
FRONT_ENDS = frozenset({"cli", "tui", "gui", "mcp"})

# The entry points under ``cli/`` and the front end that each starts.
ENTRY_POINTS = {
    ("cli/__init__.py", "mcp"),
    ("cli/chat.py", "tui"),
    ("cli/gui.py", "gui"),
    ("cli/main.py", "tui"),
    ("cli/remote.py", "mcp"),
}


def targets(tree: ast.AST) -> list[str]:
    """Return each module of ``ish.interfaces`` that *tree* imports, at any depth."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.append(node.module)
            if node.module == "ish.interfaces":
                found += [f"ish.interfaces.{alias.name}" for alias in node.names]
    return [name for name in found if name.startswith("ish.interfaces.")]


def crossings(root: Path) -> list[str]:
    """Return each import under *root* that crosses to a front end it may not reach."""
    wrong: list[str] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        owner = relative.parts[0] if len(relative.parts) > 1 else None
        for name in targets(ast.parse(path.read_text(encoding="utf-8"))):
            front = name.split(".")[2]
            if front not in FRONT_ENDS or front == owner:
                continue
            if (relative.as_posix(), front) in ENTRY_POINTS:
                continue
            wrong.append(f"{relative.as_posix()} imports {name}")
    return wrong


class TestSeams:
    def test_no_interface_module_crosses_to_a_front_end(self) -> None:
        assert crossings(ROOT) == []

    @pytest.mark.parametrize(
        ("module", "source"),
        [
            (
                "conversation.py",
                "from ish.interfaces.cli.stream import StreamedAnswer\n",
            ),
            ("install.py", "def f():\n    from ish.interfaces.gui import launcher\n"),
            ("install.py", "from ish.interfaces import gui\n"),
            ("tui/chat.py", "from ish.interfaces.gui.editor import start\n"),
            ("mcp/server.py", "import ish.interfaces.tui.app\n"),
            ("cli/main.py", "from ish.interfaces.gui import app\n"),
        ],
    )
    def test_a_crossing_import_is_found(
        self, tmp_path: Path, module: str, source: str
    ) -> None:
        path = tmp_path / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        assert crossings(tmp_path) == [
            f"{module} imports {targets(ast.parse(source))[-1]}"
        ]

    @pytest.mark.parametrize(
        ("module", "source"),
        [
            ("cli/main.py", "from ish.interfaces.tui.app import IshApp\n"),
            ("tui/chat.py", "from ish.interfaces.tui.theme import syntax_theme\n"),
            ("tui/chat.py", "from ish.interfaces import chat_log\n"),
            ("install.py", "from . import launcher\n"),
        ],
    )
    def test_an_allowed_import_passes(
        self, tmp_path: Path, module: str, source: str
    ) -> None:
        path = tmp_path / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        assert crossings(tmp_path) == []

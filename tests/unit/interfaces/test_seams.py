"""Test that the interfaces share code only through neutral modules.

A module of ``src/ish/interfaces/`` outside a front end imports no
front end, and names no path in one. A front end imports no other
front end. Only the entry points under ``cli/`` start another
interface.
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


def package_of(relative: Path) -> list[str]:
    """Return the parts of the package of the module at *relative*, under ``ish``."""
    return ["ish", "interfaces", *relative.parent.parts]


def targets(tree: ast.AST, package: list[str]) -> list[str]:
    """Return each module of ``ish.interfaces`` that *tree* imports, at any depth.

    Resolve a relative import from *package*, the package of the module.
    """
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.append(module)
            found += [f"{module}.{alias.name}" for alias in node.names]
    return [name for name in found if name.startswith("ish.interfaces.")]


# The literal part of an f-string that builds a name and no path of this
# package: the launchd domain ``gui/UID`` of the service.
NAMES = {("service.py", "gui/")}


def named_paths(tree: ast.AST, module: str) -> list[str]:
    """Return each path that *tree*, the module at *module*, names in a front end.

    A path is a string that starts with the name of a front end and a
    slash, or a front end on the right of a ``/`` join, as in
    ``Path(__file__).parent / "gui" / "assets"``.
    """
    parts = {
        id(value)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for value in node.values
        if isinstance(value, ast.Constant) and (module, value.value) in NAMES
    }
    found: list[str] = []
    for node in ast.walk(tree):
        if id(node) in parts:
            continue
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            right = node.right
            if isinstance(right, ast.Constant) and right.value in FRONT_ENDS:
                found.append(right.value)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.split("/")[0] in FRONT_ENDS and "/" in node.value:
                found.append(node.value)
    return found


def crossings(root: Path) -> list[str]:
    """Return each import or path under *root* that crosses to a front end."""
    wrong: list[str] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        owner = relative.parts[0] if len(relative.parts) > 1 else None
        tree = ast.parse(path.read_text(encoding="utf-8"))
        reached: set[str] = set()
        for name in targets(tree, package_of(relative)):
            front = name.split(".")[2]
            if front not in FRONT_ENDS or front == owner or front in reached:
                continue
            reached.add(front)
            if (relative.as_posix(), front) in ENTRY_POINTS:
                continue
            wrong.append(f"{relative.as_posix()} imports {name}")
        if owner not in FRONT_ENDS:
            wrong += [
                f"{relative.as_posix()} names {n}"
                for n in named_paths(tree, relative.as_posix())
            ]
    return wrong


class TestSeams:
    def test_no_interface_module_crosses_to_a_front_end(self) -> None:
        assert crossings(ROOT) == []

    @pytest.mark.parametrize(
        ("module", "source", "wrong"),
        [
            (
                "conversation.py",
                "from ish.interfaces.cli.stream import StreamedAnswer\n",
                "imports ish.interfaces.cli.stream",
            ),
            (
                "install.py",
                "def f():\n    from ish.interfaces.gui import launcher\n",
                "imports ish.interfaces.gui",
            ),
            (
                "install.py",
                "from ish.interfaces import gui\n",
                "imports ish.interfaces.gui",
            ),
            (
                "tui/chat.py",
                "from ish.interfaces.gui.editor import start\n",
                "imports ish.interfaces.gui.editor",
            ),
            (
                "mcp/server.py",
                "import ish.interfaces.tui.app\n",
                "imports ish.interfaces.tui.app",
            ),
            (
                "cli/main.py",
                "from ish.interfaces.gui import app\n",
                "imports ish.interfaces.gui",
            ),
            (
                "install.py",
                "from .gui import editor\n",
                "imports ish.interfaces.gui",
            ),
            (
                "install.py",
                "from . import gui\n",
                "imports ish.interfaces.gui",
            ),
            (
                "tui/chat.py",
                "from ..gui.editor import start\n",
                "imports ish.interfaces.gui.editor",
            ),
            (
                "launcher.py",
                'ASSETS = Path(__file__).parent / "gui" / "assets"\n',
                "names gui",
            ),
            (
                "launcher.py",
                'ICON = ROOT / "gui/assets/ish-dark.svg"\n',
                "names gui/assets/ish-dark.svg",
            ),
            (
                "launcher.py",
                'ICON = f"gui/assets/{name}"\n',
                "names gui/assets/",
            ),
            (
                "service.py",
                'ICON = f"gui/assets/{name}"\n',
                "names gui/assets/",
            ),
        ],
    )
    def test_a_crossing_is_found(
        self, tmp_path: Path, module: str, source: str, wrong: str
    ) -> None:
        path = tmp_path / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        assert crossings(tmp_path) == [f"{module} {wrong}"]

    @pytest.mark.parametrize(
        ("module", "source"),
        [
            ("cli/main.py", "from ish.interfaces.tui.app import IshApp\n"),
            ("tui/chat.py", "from ish.interfaces.tui.theme import syntax_theme\n"),
            ("tui/chat.py", "from ish.interfaces import chat_log\n"),
            ("tui/chat.py", "from .theme import syntax_theme\n"),
            ("tui/chat.py", "from .. import chat_log\n"),
            ("install.py", "from . import launcher\n"),
            ("install.py", "from .icons import ICON\n"),
            ("gui/app.py", 'ICON = Path(__file__).parent / "gui" / "x.svg"\n'),
            ("launcher.py", 'ASSETS = Path(__file__).parent / "assets"\n'),
            ("launcher.py", 'WORD = "gui"\n'),
            ("service.py", 'DOMAIN = f"gui/{uid}"\n'),
        ],
    )
    def test_an_allowed_import_or_path_passes(
        self, tmp_path: Path, module: str, source: str
    ) -> None:
        path = tmp_path / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        assert crossings(tmp_path) == []

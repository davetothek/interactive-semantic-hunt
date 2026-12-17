"""Read the ish modules that each module of a layer imports.

The guards of the dependency rule read the source with ``ast``, so an
import inside a function counts as much as one at the top of a module.
"""

import ast
from collections.abc import Iterator
from pathlib import Path

import ish

SRC = Path(ish.__file__).parent


def module_name(path: Path) -> str:
    """Return the dotted name of the module at *path*."""
    parts = path.relative_to(SRC.parent).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imported(source: str, package: str) -> Iterator[str]:
    """Yield every module of ish that *source*, a module of *package*, imports.

    Resolve a relative import against *package*. Yield ``a.b.c`` for
    ``from a.b import c``, so a submodule imported by name counts.
    """
    parts = package.split(".")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = ".".join(parts[: len(parts) - node.level + 1])
                base = f"{base}.{node.module}" if node.module else base
            else:
                base = node.module or ""
            names = [base] + [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        yield from (name for name in names if name.split(".")[0] == "ish")


def violations(layer: str, forbidden: tuple[str, ...], allowed: tuple[str, ...] = ()):
    """Return each import of a module under *layer* that the rule forbids.

    A name is forbidden when it is one of *forbidden* or lies under one,
    unless it is one of *allowed* or lies under one.
    """

    def under(name: str, prefixes: tuple[str, ...]) -> bool:
        return any(name == p or name.startswith(p + ".") for p in prefixes)

    found = []
    for path in sorted(
        (SRC / layer.removeprefix("ish.").replace(".", "/")).rglob("*.py")
    ):
        module = module_name(path)
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        for name in imported(path.read_text(encoding="utf-8"), package):
            if under(name, forbidden) and not under(name, allowed):
                found.append(f"{module} imports {name}")
    return found

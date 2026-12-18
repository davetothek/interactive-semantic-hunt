"""Write one option to a config file, and keep the rest of it as it was.

The file belongs to the person, so a write changes the one key it names
and keeps every comment, blank line, and other key in its place. A value
is checked as the loader reads it before it is written, so the file left
behind loads. The GUI, ``ish service``, and the TUI write through it.
"""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import ParseError

from ish.settings import ConfigError, option_value, set_above_the_user


def _document(path: Path) -> tomlkit.TOMLDocument:
    """Read *path* as a document tomlkit can change, or start an empty one."""
    if not path.is_file():
        return tomlkit.document()
    try:
        return tomlkit.parse(path.read_text(encoding="utf-8"))
    except ParseError as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc


def _save(path: Path, document: tomlkit.TOMLDocument) -> None:
    """Write *document* to *path* whole, or leave the file as it was."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.tmp")
    partial.write_text(tomlkit.dumps(document), encoding="utf-8")
    os.replace(partial, path)


def write(path: Path, name: str, value: Any) -> Any:
    """Set option *name* to *value* in the file at *path*. Return the value set.

    Raise ``ConfigError`` for a value the option cannot hold, or for a
    file that is not valid TOML. Write nothing then.
    """
    held = option_value(name, value)
    document = _document(path)
    document[name] = list(held) if isinstance(held, tuple) else held
    _save(path, document)
    return held


def remove(path: Path, name: str) -> None:
    """Remove option *name* from the file at *path*, so its default applies."""
    if not path.is_file():
        return
    document = _document(path)
    if name in document:
        del document[name]
        _save(path, document)


def overridden_by(
    start: Path,
    name: str,
    *,
    named: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Return the source that sets *name* over the file of the user, or None.

    A value written to the file of the user has no effect there, so a
    front end writes nothing and names the source. ``settings`` decides
    it, by the precedence its loader uses: the variable ``ISH_NAME``,
    then the named file, *named* or ``ISH_CONFIG``, else the nearest
    file of the tree at *start*.
    """
    return set_above_the_user(name, start=start, named=named, environ=environ)

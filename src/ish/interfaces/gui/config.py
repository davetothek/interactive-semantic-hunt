"""Write one option of the GUI to the config file of the user.

The file belongs to the person, so a write changes the one key it names
and keeps every comment, blank line, and other key in its place. A value
is checked as the loader reads it before it is written, so the file the
GUI leaves behind loads.
"""

import os
import tomllib
from dataclasses import fields
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import ParseError

from ish.settings import ConfigError, Settings, option_value, project_configs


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


def overridden_by(start: Path, name: str) -> Path | None:
    """Return the config file of the tree at *start* that sets *name*, or None.

    A file of the tree wins over the file of the user, so a value the
    GUI writes does not apply there. The nearest file is the one that
    wins.
    """
    for path in reversed(project_configs(start)):
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if name in raw:
            return path
    return None


def editable() -> list[Any]:
    """Return the fields of ``Settings`` that a form can edit.

    Leave out an option whose items are tables, such as ``sources``. A
    line of text cannot hold a table.
    """
    return [f for f in fields(Settings) if not f.metadata["table"]]


def shown(value: Any) -> str:
    """Return *value* as the text of a form field."""
    if isinstance(value, tuple):
        return ", ".join(str(v) for v in value)
    return str(value)

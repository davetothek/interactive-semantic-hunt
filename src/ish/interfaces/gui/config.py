"""The options the Settings view of the GUI edits, and how a field shows one.

The view writes a change through ``ish.interfaces.config_file``.
"""

from dataclasses import fields
from typing import Any

from ish.interfaces.config_file import overridden_by, remove, write
from ish.settings import Settings

__all__ = ["editable", "items", "overridden_by", "remove", "shown", "write"]


def editable() -> list[Any]:
    """Return the fields of ``Settings`` that a form can edit.

    Leave out an option whose items are tables, such as ``sources``. A
    line of text cannot hold a table.
    """
    return [f for f in fields(Settings) if not f.metadata["table"]]


def has_lines(f: Any) -> bool:
    """Return True when option *f* is a list whose items are each a line of text.

    An item such as a credit holds commas, so a comma cannot end one.
    """
    return isinstance(f.default, tuple) and f.metadata["split"] == "\n"


def shown(f: Any, value: Any) -> str:
    """Return *value* of option *f* as the text of a form field."""
    if isinstance(value, tuple):
        return ("\n" if has_lines(f) else ", ").join(str(v) for v in value)
    return str(value)


def items(f: Any, text: str) -> list[str]:
    """Return the items of the list option *f* that the *text* of its field holds."""
    parts = text.split("\n" if has_lines(f) else ",")
    return [part.strip() for part in parts if part.strip()]

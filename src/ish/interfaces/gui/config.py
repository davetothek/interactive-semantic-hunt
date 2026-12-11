"""The options the Settings view of the GUI edits, and how a field shows one.

The view writes a change through ``ish.interfaces.config_file``.
"""

from dataclasses import fields
from typing import Any

from ish.interfaces.config_file import overridden_by, remove, write
from ish.settings import Settings

__all__ = ["editable", "overridden_by", "remove", "shown", "write"]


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

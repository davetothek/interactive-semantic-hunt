"""Keep the record of the daemon that runs, in one file of the user.

A program reads the file to find the doorway. So a program with another
environment, such as a cron job with no ``XDG_RUNTIME_DIR``, finds the
same daemon. The daemon that holds the lock is the only writer.
"""

import contextlib
import json
import logging
import os
from dataclasses import asdict
from pathlib import Path
from typing import get_args

from ish.adapters.channel._errors import unreachable
from ish.application.ports.channel import DaemonRecord, StartedBy

log = logging.getLogger(__name__)

# Who may read the file: the user alone.
FILE_MODE = 0o600


def write_record(path: Path, record: DaemonRecord) -> None:
    """Write *record* at *path* in one step, so a reader never sees half of it."""
    text = json.dumps(asdict(record) | {"index": str(record.index)}, indent=1)
    part = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        # A daemon with the same process ID can have died before its rename.
        part.unlink(missing_ok=True)
        descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(part, path)
    except OSError as exc:
        raise unreachable(exc, path) from exc
    finally:
        # The next daemon has another process ID, so it never deletes this part.
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)


def read_record(path: Path) -> DaemonRecord | None:
    """Return the record at *path*, or None when there is none.

    A file of another shape is no record, and a warning names it. Pass over
    a field that this ish does not know, because a newer daemon can write
    one. Raise ``Unreachable`` when the file does not open.
    """
    try:
        text = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise unreachable(exc, path) from exc
    try:
        return _record(json.loads(text))
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        log.warning("Cannot read the record of the ish daemon in %s.", path)
        return None


def _record(raw: dict[str, object]) -> DaemonRecord:
    """Return *raw* as a record. Raise an error for a field that is not right."""
    started_by = {name: name for name in get_args(StartedBy)}[raw["started_by"]]
    return DaemonRecord(
        address=_text(raw["address"]),
        pid=_whole(raw["pid"]),
        version=_text(raw["version"]),
        prefix=_text(raw["prefix"]),
        index=Path(_text(raw["index"])),
        started=_number(raw["started"]),
        started_by=started_by,
    )


def _text(value: object) -> str:
    """Return *value*, a text that the system takes as a path."""
    if not isinstance(value, str):
        raise TypeError
    if b"\0" in os.fsencode(value):
        raise ValueError
    return value


def _whole(value: object) -> int:
    """Return *value*, a whole number. JSON has a true, which Python counts as 1."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError
    return value


def _number(value: object) -> float:
    """Return *value*, a number with or without a fraction."""
    return value if isinstance(value, float) else float(_whole(value))

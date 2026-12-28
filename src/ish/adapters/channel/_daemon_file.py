"""Keep the record of the daemon that runs, in one file of the user.

A program reads the file to find the doorway. So a program with another
environment, such as a cron job with no ``XDG_RUNTIME_DIR``, finds the
same daemon. The daemon that holds the lock is the only writer.

On Windows the file also holds the key of the pipe, so a program that reads it
can call the daemon. There the mode of the file does nothing. The file gets its
rights from the directory. A profile lets in its user, the system, and the
administrators. With an ``XDG_DATA_HOME`` outside the profile, the rights of that
directory decide who can read the key.
"""

import contextlib
import functools
import json
import logging
import math
import os
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import get_args

from ish.adapters.channel._errors import unreachable
from ish.adapters.channel._parts import part_of
from ish.application.ports.channel import DaemonRecord, Obstacle, StartedBy

log = logging.getLogger(__name__)

# Who may read the file: the user alone. Windows has no such mode.
FILE_MODE = 0o600

# How often to try a call that Windows refuses, and the pause between two tries.
TRIES = 10
PAUSE_SECONDS = 0.02

# The most that ``pid_t`` holds, a signed number of 32 bits.
MAX_PID = 2**31 - 1


def write_record(path: Path, record: DaemonRecord) -> None:
    """Write *record* at *path* in one step, so a reader never sees half of it."""
    text = json.dumps(asdict(record) | {"index": str(record.index)}, indent=1)
    try:
        with part_of(path) as part:
            descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(text)
            _tried(lambda: os.replace(part, path))
    except OSError as exc:
        raise unreachable(exc, path) from exc


def delete_record(path: Path) -> None:
    """Delete the record at *path*. A record that stays names a daemon that is gone."""
    with contextlib.suppress(OSError):
        path.unlink()


def read_record(path: Path) -> DaemonRecord | None:
    """Return the record at *path*, or None when there is none.

    A file of another shape is no record, and one warning names it. Pass over
    a field that this ish does not know, because a newer daemon can write
    one. Raise ``Unreachable`` when the file does not open.
    """
    try:
        text = _tried(path.read_bytes)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise unreachable(exc, path) from exc
    try:
        return _record(json.loads(text))
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        _warn_of(path)
        return None


def _tried[T](work: Callable[[], T]) -> T:
    """Do *work*, and try again for a short time when the system refuses it.

    Windows renames no file over one that a program reads at that moment, and it
    opens no file in the middle of such a rename.
    """
    for _again in range(TRIES - 1):
        try:
            return work()
        except PermissionError:
            time.sleep(PAUSE_SECONDS)
    return work()


@functools.cache
def _warn_of(path: Path) -> None:
    """Name a damaged record once, because a program reads it many times a second."""
    log.warning("Cannot read the record of the ish daemon in %s.", path)


def _record(raw: dict[str, object]) -> DaemonRecord:
    """Return *raw* as a record. Raise an error for a field that is not right."""
    started_by = {name: name for name in get_args(StartedBy)}[raw["started_by"]]
    obstacle = raw.get("obstacle")
    if obstacle is not None:
        # A newer daemon can give a kind that this ish does not know.
        obstacle = {name: name for name in get_args(Obstacle)}.get(obstacle, "failed")
    return DaemonRecord(
        address=_text(raw["address"]),
        pid=_pid(raw["pid"]),
        version=_text(raw["version"]),
        prefix=_text(raw["prefix"]),
        index=Path(_text(raw["index"])),
        started=_number(raw["started"]),
        started_by=started_by,
        obstacle=obstacle,
        obstacle_path=_text(raw.get("obstacle_path", "")),
        key=_text(raw.get("key", "")),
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


def _pid(value: object) -> int:
    """Return *value*, the ID of one process.

    A signal to 0 or to a negative number goes to a group of processes.
    """
    number = _whole(value)
    if not 0 < number <= MAX_PID:
        raise ValueError
    return number


def _number(value: object) -> float:
    """Return *value*, a number with or without a fraction.

    JSON of Python has a NaN and an infinity, and neither one is a time.
    """
    number = value if isinstance(value, float) else float(_whole(value))
    if not math.isfinite(number):
        raise ValueError
    return number

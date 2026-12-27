"""Keep when the last complete check of an index ended, beside the index.

The time has a file of its own. A write to the index tells each reader that
the index changed. A check that finds no change must not say that.

The file holds the time as text, in whole seconds of the wall clock, and
nothing about the tree. The time of the file itself does not count, because
a copy of the directory gives each file a new one.
"""

import logging
import os
from pathlib import Path

from ish.adapters.vector_store.sqlite._matrix import FILE_MODE

log = logging.getLogger(__name__)

CHECKED_SUFFIX = ".checked"
"""What the name of this file adds to the name of its index file."""

# More than the digits of any time that ish writes.
LONGEST = 20


def checked_file(index_path: Path) -> Path:
    """Return the file that holds the time of the index at *index_path*."""
    return index_path.with_name(index_path.name + CHECKED_SUFFIX)


def write_checked(index_path: Path, ended: float) -> None:
    """Record *ended* for the index at *index_path*. The caller holds its lock.

    Write over the old time and then cut the rest, so a reader finds a time at
    each moment. When the write fails, the old time stays. The index then
    seems older than it is, never newer.
    """
    text = str(int(ended)).encode("ascii")
    path = checked_file(index_path)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, FILE_MODE)
        try:
            os.write(descriptor, text)
            os.ftruncate(descriptor, len(text))
        finally:
            os.close(descriptor)
    except OSError as exc:
        log.info("Cannot record the check of the index in %s: %s", path, exc)


def read_checked(index_path: Path) -> float | None:
    """Return the time recorded for the index at *index_path*, or None for none."""
    try:
        with checked_file(index_path).open("rb") as file:
            text = file.read(LONGEST)
    except OSError:
        return None
    return float(text) if text.isdigit() else None

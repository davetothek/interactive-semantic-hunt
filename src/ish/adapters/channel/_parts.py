"""Make a file of the daemon under a name of its own, before the rename.

A rename puts the whole file at its path in one step. The name of the part
holds the process ID of the daemon, so no other process makes a file there.
"""

import contextlib
import os
import re
from collections.abc import Generator
from pathlib import Path


@contextlib.contextmanager
def part_of(path: Path) -> Generator[Path]:
    """Give the name of a part beside *path*, and leave no file there.

    A kill before the rename leaves a part. Only the holder of the daemon
    lock writes here, so delete each old part of *path* first.
    """
    parts = re.compile(rf"\.{re.escape(path.name)}\.[1-9][0-9]*\.part")
    with contextlib.suppress(OSError):
        for each in path.parent.iterdir():
            if parts.fullmatch(each.name):
                _delete(each)
    part = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        yield part
    finally:
        _delete(part)


def _delete(part: Path) -> None:
    """Delete *part*. Pass over an error, because the next daemon tries again."""
    with contextlib.suppress(OSError):
        part.unlink()

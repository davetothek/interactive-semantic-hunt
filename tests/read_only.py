"""A directory that this process may not write, for the tests of a reader."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

needs_modes = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="Only a system with mode bits refuses the write, and never to root.",
)

# SQLite makes these beside a file that it reads.
COMPANIONS = ("-wal", "-shm")


@contextmanager
def read_only(folder: Path) -> Iterator[None]:
    """Let nobody make or delete a file in *folder*."""
    folder.chmod(0o555)
    try:
        yield
    finally:
        folder.chmod(0o755)


def contents(folder: Path) -> dict[str, bytes]:
    """Return the bytes of each file in *folder*, without the WAL files."""
    return {
        file.name: file.read_bytes()
        for file in folder.iterdir()
        if file.is_file() and not file.name.endswith(COMPANIONS)
    }

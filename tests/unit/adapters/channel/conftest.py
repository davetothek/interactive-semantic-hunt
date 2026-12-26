"""Fixtures for the tests of the channel to the daemon."""

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture()
def short_dir() -> Iterator[Path]:
    """Give a directory with a short path, because a socket takes no long one."""
    with tempfile.TemporaryDirectory(prefix="ish-", dir="/tmp") as name:
        yield Path(name)

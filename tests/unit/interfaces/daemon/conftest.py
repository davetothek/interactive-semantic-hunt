"""Fixtures for the tests of the daemon."""

import os
from collections.abc import Iterator

import pytest

from tests.unit.interfaces.daemon.talking import Talking


@pytest.fixture()
def talking(short_runtime_dir) -> Iterator[Talking]:
    """The daemon on a real socket."""
    if os.name != "posix":
        pytest.skip("Windows has no channel to the daemon")
    made = Talking()
    made.start()
    yield made
    made.close()

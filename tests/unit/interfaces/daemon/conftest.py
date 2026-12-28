"""Fixtures for the tests of the daemon."""

from collections.abc import Iterator

import pytest

from tests.unit.interfaces.daemon.talking import Talking


@pytest.fixture()
def talking(short_runtime_dir) -> Iterator[Talking]:
    """The daemon on a real socket, or on a real pipe on Windows."""
    made = Talking()
    made.start()
    yield made
    made.close()

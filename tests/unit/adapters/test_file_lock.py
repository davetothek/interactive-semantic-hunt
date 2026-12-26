"""Verify the lock of an open file, apart from what a caller makes of it.

``vector_store/sqlite/test_lock.py`` tests the lock between processes and
threads, and the call of Windows.
"""

import errno
import os

import pytest

from ish.adapters import _file_lock
from ish.adapters._file_lock import NO_LOCKS, free, open_lock, take


def test_an_open_that_makes_nothing_leaves_no_file(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        open_lock(tmp_path / "a.lock", create=False)
    assert list(tmp_path.iterdir()) == []


def test_a_lock_is_free_again_after_its_holder(tmp_path) -> None:
    first, second = (open_lock(tmp_path / "a.lock") for _ in range(2))
    try:
        assert take(first)
        assert not take(second)
        free(first)
        assert take(second)
    finally:
        os.close(first)
        os.close(second)


@pytest.mark.parametrize("number", sorted(NO_LOCKS | {errno.EIO}))
def test_an_error_of_the_lock_call_reaches_the_caller(
    tmp_path, monkeypatch, number
) -> None:
    """The index goes on with no lock, and the daemon does not. Each one decides."""

    def broken(*_args: object, **_options: object) -> None:
        raise OSError(number, "No locks available")

    monkeypatch.setattr(_file_lock, "_call", broken)
    descriptor = open_lock(tmp_path / "a.lock")
    try:
        with pytest.raises(OSError, match="No locks available") as said:
            take(descriptor)
        assert said.value.errno == number
        # To free a lock that was never there is no error.
        free(descriptor)
    finally:
        os.close(descriptor)

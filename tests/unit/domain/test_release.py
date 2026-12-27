"""Test the order of two releases."""

import pytest

from ish.domain.release import newer


@pytest.mark.parametrize(
    ("latest", "current", "expected"),
    [
        ("0.18.0", "0.17.0", True),
        ("0.17.10", "0.17.9", True),
        ("1.0.0", "0.99.99", True),
        ("0.17.0", "0.17.0", False),
        ("0.16.0", "0.17.0", False),
        ("0.18.0rc1", "0.17.0", False),
        ("0.18.0", "unknown", False),
        ("", "0.17.0", False),
    ],
)
def test_only_a_later_release_is_newer(
    latest: str, current: str, expected: bool
) -> None:
    assert newer(latest, current) is expected

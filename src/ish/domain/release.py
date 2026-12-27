"""The order of two releases of ish."""

import re

_RELEASE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
"""A version that has an order: three numbers.

A pre-release, a local version, and an unknown version have none.
"""


def newer(latest: str, current: str) -> bool:
    """Say whether *latest* is a release after *current*.

    A version with no order is neither newer nor older than another one.
    """
    new, old = _RELEASE.match(latest), _RELEASE.match(current)
    if new is None or old is None:
        return False
    return tuple(map(int, new.groups())) > tuple(map(int, old.groups()))

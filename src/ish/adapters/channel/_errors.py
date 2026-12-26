"""Turn an error of the system into the error of the port."""

import errno
from pathlib import Path

from ish.application.ports.channel import Obstacle, Unreachable

_KINDS: dict[int | None, Obstacle] = {
    errno.ENOENT: "absent",
    # A socket file with no daemon behind it, such as after a kill.
    errno.ECONNREFUSED: "absent",
    errno.EACCES: "denied",
    errno.EPERM: "denied",
    errno.EROFS: "denied",
    # A sandbox can forbid the whole family of sockets.
    errno.EAFNOSUPPORT: "denied",
    errno.ENAMETOOLONG: "long",
    # Python itself refuses an address that is too long, with no number.
    None: "long",
}


def unreachable(exc: OSError, path: Path) -> Unreachable:
    """Return the error for *path* that *exc* means. Raise it from *exc*."""
    return Unreachable(_KINDS.get(exc.errno, "failed"), path)

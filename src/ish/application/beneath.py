"""Open a file of the disk for a read, and never wait for it.

A path can name a named pipe or a device. The open of a pipe waits until
a program writes to it, and a device can give bytes for ever. A read of
a file that someone else names must do neither.
"""

import os
import stat
from pathlib import Path
from typing import BinaryIO

NOT_REGULAR = "It is not a regular file"

# The open of a pipe must not wait for its writer. Windows changes the
# ends of lines unless a file opens as binary.
_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def open_regular(path: Path) -> BinaryIO:
    """Open the file that *path* leads to, through each link, for a read.

    Raise ``OSError`` for a path that leads to no regular file, and for a
    file that cannot be read.
    """
    return _regular(os.open(path, _READ))


def _regular(descriptor: int) -> BinaryIO:
    """Return the open file of *descriptor*, or raise when it is no regular file."""
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise PermissionError(NOT_REGULAR)
    return os.fdopen(descriptor, "rb")

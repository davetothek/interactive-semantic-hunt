"""Open a file of the disk for a read, and the file that was judged alone.

A path can name a named pipe or a device. The open of a pipe waits until
a program writes to it, and a device can give bytes for ever. So each
open here refuses a file that is not a regular file.

A gate resolves a path and judges the place it leads to. A read by that
path follows each link that the disk holds at the time of the read. So a
file or a directory that a link replaces between the two leads the read
out of the tree. ``open_beneath()`` gives the file that the gate judged,
or it fails, and ``directories_beneath()`` does the same for a directory.
"""

import os
import stat
from pathlib import Path
from typing import BinaryIO

REPLACED = "The file is not the one that was checked"
NOT_REGULAR = "It is not a regular file"

# Linux and macOS open a name in an open directory, and refuse a link at
# that name. Windows can do neither.
_STEPS = os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")

_NO_LINK = getattr(os, "O_NOFOLLOW", 0)

# The open of a pipe must not wait for its writer. Windows changes the
# ends of lines unless a file opens as binary.
_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)

# O_PATH opens a directory that this user can pass but not list. macOS
# has no such flag, so a directory there must be one the user can list.
_PASS = getattr(os, "O_PATH", 0)
_LIST = os.O_RDONLY | _NO_LINK | getattr(os, "O_DIRECTORY", 0)


def open_regular(path: Path) -> BinaryIO:
    """Open the file that *path* leads to, through each link, for a read.

    Raise ``OSError`` for a path that leads to no regular file, and for a
    file that cannot be read.
    """
    return _regular(os.open(path, _READ))


def open_beneath(top: Path, real: Path) -> BinaryIO:
    """Open the file at *real* for a read, and follow no link below *top*.

    *top* is a directory that no other user can replace, or *real*
    itself. *real* is a path at or under *top* with no link in it, as
    ``Path.resolve()`` gives it. Raise ``OSError`` when a link has
    replaced a part of the path, and when the file cannot be read.

    On a system that cannot open one part at a time, open the file, then
    check that the path still leads to the file that is open. That finds
    one replacement, and each pair of them. It does not find a directory
    that changes to a link and back again, each time between the right
    two calls.
    """
    if _STEPS:
        return _regular(_by_steps(top, real, _READ | _NO_LINK))
    return _open_then_check(real)


def open_found(top: Path, path: Path) -> tuple[BinaryIO, Path]:
    """Open the file that a walk of *top* found at *path*, and give its real path.

    A walk enters no link to a directory, so no directory between *top*
    and *path* is one. The file itself can be a link, and the walk takes
    the file that the link leads to, in the tree or out of it. Open that
    file by its real path, which then is not *path*. *top* has no link in
    it. Raise ``OSError`` as ``open_beneath()`` does.
    """
    try:
        return open_beneath(_start(top, path), path), path
    except OSError:
        if not path.is_symlink() or real_path(path.parent) != path.parent:
            raise
    real = real_path(path)
    return open_beneath(_start(top, real), real), real


def directories_beneath(top: Path, real: Path) -> list[str]:
    """Return the name of each directory in the directory at *real*, sorted.

    Follow no link below *top*, as ``open_beneath()`` does, and give the
    name of a link that leads to a directory too. Raise ``OSError`` for a
    directory that cannot be listed. On a system that cannot open one
    part at a time, list the directory, then check its path.
    """
    if not _STEPS:
        names = directories_in(real)
        if real_path(real) != real:
            raise PermissionError(REPLACED)
        return names
    descriptor = _by_steps(top, real, _LIST)
    try:
        return directories_in(descriptor)
    finally:
        os.close(descriptor)


def directories_in(directory: Path | int) -> list[str]:
    """Return the name of each directory in *directory*, sorted.

    *directory* is a path or the descriptor of an open directory. Give
    the name of a link that leads to a directory too.
    """
    with os.scandir(directory) as entries:
        return sorted(entry.name for entry in entries if _is_directory(entry))


def real_path(path: Path) -> Path:
    """Return *path* with each link in it resolved, as far as the disk tells."""
    return Path(os.path.realpath(path))


def _is_directory(entry: os.DirEntry[str]) -> bool:
    """Return True for a directory, and False for an entry nobody can tell about."""
    try:
        return entry.is_dir()
    except OSError:
        return False


def _start(top: Path, real: Path) -> Path:
    """Return the directory from which to open *real*, a path in *top* or not.

    A tree can lie in a directory that another user writes to, so start
    above it where a directory needs no right to be listed.
    """
    return top if not _PASS and real.is_relative_to(top) else Path(real.anchor)


def _by_steps(top: Path, real: Path, flags: int) -> int:
    """Open each part of *real* below *top* in the directory before it.

    Open the last part with *flags*, and return its descriptor.
    """
    first, *names = [top, *real.relative_to(top).parts]
    if not names:
        return os.open(first, flags)
    directory = os.open(first, _LIST | _PASS)
    try:
        for name in names[:-1]:
            below = os.open(name, _LIST | _PASS, dir_fd=directory)
            # Close no descriptor twice. An interrupt can come after a close, and
            # the error of a second close hides it.
            above, directory = directory, below
            os.close(above)
        return os.open(names[-1], flags, dir_fd=directory)
    finally:
        os.close(directory)


def _regular(descriptor: int) -> BinaryIO:
    """Return the open file of *descriptor*, or raise when it is no regular file."""
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise PermissionError(NOT_REGULAR)
    return os.fdopen(descriptor, "rb")


def _open_then_check(real: Path) -> BinaryIO:
    """Open *real*, then raise unless *real* still names the open file itself."""
    handle = open_regular(real)
    try:
        if real_path(real) == real:
            with open_regular(real) as again:
                if os.path.sameopenfile(handle.fileno(), again.fileno()):
                    return handle
        raise PermissionError(REPLACED)
    except BaseException:
        handle.close()
        raise

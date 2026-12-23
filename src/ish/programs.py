"""Start another program, and never one that the working directory holds.

The working directory is often a tree that a person did not write.
Windows looks there for a program before it reads ``PATH``, and so does
``shutil.which``. A program of ish that starts another one by its name
goes through ``run()`` or ``started()``, and asks ``find()`` where it is.

Some programs read the directory they start in. An installer reads a
config file of it, git reads the config of the repository there, and
Python looks there for a module. ``outside_every_tree()`` is the place to
start such a program.

ish does not set ``NoDefaultCurrentDirectoryInExePath``, which turns the
search of Windows off. Each terminal and editor that ish starts would get
it too, and a person there could no longer start a program by its name.
"""

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ish.paths import on_windows

if TYPE_CHECKING:
    import subprocess


def outside_every_tree() -> str:
    """Return the root of the disk that holds ish, which is no tree to search."""
    return Path(sys.prefix).anchor


def find(name: str) -> str | None:
    """Return the path of the program *name*, or None when there is none.

    On Windows, read only the absolute directories of ``PATH``, and then
    the system directory. A relative or an empty one names a place below
    the working directory. Windows itself always reads the system
    directory, and a ``PATH`` can name it as ``%SystemRoot%\\system32``
    with the variable not expanded.
    """
    import shutil

    if not on_windows() or os.path.dirname(name):
        return shutil.which(name)
    system = os.path.join(os.environ.get("SYSTEMROOT", ""), "System32")
    for directory in [*os.environ.get("PATH", "").split(os.pathsep), system]:
        if os.path.isabs(directory):
            # With a directory in the name, which looks in no other place.
            found = shutil.which(os.path.join(directory, name))
            if found is not None:
                return found
    return None


def started(words: Sequence[str]) -> list[str]:
    """Return *words* with the program as a path, for Windows to start.

    Raise ``FileNotFoundError`` when ``find()`` has no path for it. Look
    for an ``.exe`` when the name has no suffix, as Windows does. A
    ``.cmd`` file reads its arguments again as a command line, and an
    argument can be the name of a file in the tree. Elsewhere, and for a
    path, return the words as they are.
    """
    name, *rest = words
    if not on_windows() or os.path.dirname(name):
        return [name, *rest]
    wanted = name if os.path.splitext(name)[1] else f"{name}.exe"
    found = find(wanted)
    if found is None:
        raise FileNotFoundError(f"neither PATH nor the system directory holds {wanted}")
    return [found, *rest]


def run(words: Sequence[str], **options: Any) -> "subprocess.CompletedProcess[Any]":
    """Run *words* as ``subprocess.run`` does, with the program of ``started()``."""
    import subprocess

    return subprocess.run(started(words), **options)

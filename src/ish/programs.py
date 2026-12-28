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

A program can also end when the one that started it goes, through
``parent_watched()``. An editor starts a server on stdio as the leader of a
process group of its own, so a signal to the group of the editor does not
reach it. A server busy with an answer reads no end of its input until the
answer ends. The reader of a PDF is such a leader too.
"""

import os
import signal
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ish.paths import on_windows

if TYPE_CHECKING:
    import subprocess

# How often the watch of ``parent_watched()`` asks for the parent, in
# seconds. A process that outlives its parent by this long costs little.
PARENT_SECONDS = 1.0


def outside_every_tree() -> str:
    """Return the root of the disk that holds ish, which is no tree to search."""
    return Path(sys.prefix).anchor


def python(
    platform: str = sys.platform,
    executable: str = sys.executable,
    *,
    console: bool = False,
) -> str:
    """Return the Python that runs ish, with no console window on Windows.

    ``pythonw.exe`` has no console, so each console program that it starts opens a
    window. With *console*, return the one that has a console. The caller hides it
    with ``CREATE_NO_WINDOW``, and the programs that it starts use it too.
    """
    if platform == "win32":
        other = Path(executable).with_name("python.exe" if console else "pythonw.exe")
        if other.is_file():
            return str(other)
    return executable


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


def terminate() -> None:
    """Send SIGTERM to this process. On Windows, end it at once."""
    os.kill(os.getpid(), signal.SIGTERM)


@contextmanager
def parent_watched(
    interval: float = PARENT_SECONDS,
    *,
    first: int | None = None,
    parent: Callable[[], int] = os.getppid,
    end: Callable[[], None] = terminate,
) -> Iterator[threading.Thread | None]:
    """End this process with SIGTERM when the process that started it goes.

    While the block runs, ask for the parent every *interval* seconds on
    a daemon thread, and call *end* once when the parent is another.
    *first* is the process that started this one, by default the parent now.
    Give the thread to the block. On POSIX an orphan gets a new parent.
    Windows gives none, so there no watch starts, and the block gets None.
    """
    if sys.platform == "win32":
        yield None
        return
    first = parent() if first is None else first
    done = threading.Event()

    def watch() -> None:
        while not done.wait(interval):
            if parent() != first:
                end()
                return

    thread = threading.Thread(target=watch, name="ish-parent", daemon=True)
    thread.start()
    try:
        yield thread
    finally:
        done.set()

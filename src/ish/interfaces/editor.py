"""Choose the editor that opens a result at its line, and start it.

The GUI and the chat of the TUI open a result through this module.

The ``editor`` setting is empty, or a command with ``{file}`` and
``{line}``. Empty opens the file in the default application of the
system, without the line. A command opens it as the person says, such
as ``code -g {file}:{line}``, or a script of their own that finds the
editor they have open.
"""

import os
import shlex
import subprocess
import sys
from pathlib import Path


class EditorError(Exception):
    """Raise when no editor can open a file. The message says what to set."""


def from_template(template: str, file: Path, line: int) -> list[str]:
    """Return the command a template names, with ``{file}`` and ``{line}`` filled.

    Split the template into words before it is filled, so a space in a
    path stays inside one word. Expand a ``~`` at the start of the
    first word, so a script in the home directory runs.
    """
    words = shlex.split(template)
    if not words:
        raise EditorError("The editor command is empty.")
    words[0] = os.path.expanduser(words[0])
    return [w.replace("{file}", str(file)).replace("{line}", str(line)) for w in words]


def system_default(file: Path | str, platform: str = sys.platform) -> list[str] | None:
    """Return the command that opens *file*, or a URL, in its default application.

    Return None on Windows, where ``os.startfile`` opens it, and no
    command does.
    """
    if platform == "win32":
        return None
    return ["open" if platform == "darwin" else "xdg-open", str(file)]


def command(
    editor: str, file: Path, line: int, platform: str = sys.platform
) -> list[str] | None:
    """Return the command that opens *file* at *line* as *editor* says.

    Return None when only ``os.startfile`` can open it.
    """
    choice = editor.strip()
    if not choice:
        return system_default(file, platform)
    return from_template(choice, file, line)


def start(words: list[str] | None, file: Path | str, cwd: Path | None = None) -> None:
    """Run *words* apart from the interface, or open *file* with ``os.startfile``.

    Run in *cwd*, the folder of the tree, so an editor the command
    starts opens in that tree. Raise ``EditorError`` with the command
    that failed.
    """
    if words is None:
        # Only Windows defines it.
        getattr(os, "startfile")(file)  # noqa: B009
        return
    try:
        subprocess.Popen(
            words,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd=cwd,
        )
    except OSError as exc:
        raise EditorError(f"Cannot run {shlex.join(words)}: {exc}") from exc

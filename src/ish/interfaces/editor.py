"""Choose the program that opens a source at its line, and start it.

Every interface that opens a source asks ``launch``: the CLI for ``o N``
after an answer and for ``/open N`` of the line chat, the chat of the
TUI, and the GUI. ``copies.opening`` says where a source opens, and
``launch`` says which program opens it there.

The ``editor`` setting is empty, or a command with ``{file}`` and
``{line}``, such as ``code -g {file}:{line}``, or a script of the
person that finds the editor they have open.
"""

import os
import shlex
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ish.interfaces.copies import Opening

NO_EDITOR = "Set $EDITOR, or the editor setting, to open a source."
"""What a terminal says when no program can open a source in it."""


class EditorError(Exception):
    """Raise when no editor can open a file. The message says what to set."""


@dataclass(frozen=True, slots=True)
class Launch:
    """How a source opens: a command, or why none opens.

    *words* is the command, or None where only ``os.startfile`` opens
    *file*. With *foreground*, the command uses the terminal, so the
    caller gives it the terminal and waits for it. Otherwise the command
    runs apart. With no *file*, *reason* says why nothing opens.
    """

    words: list[str] | None = None
    file: Path | None = None
    foreground: bool = False
    reason: str = ""


def launch(
    found: Opening,
    *,
    editor: str,
    terminal: bool,
    environ: Mapping[str, str] | None = None,
    platform: str = sys.platform,
) -> Launch:
    """Return how the source that *found* names opens.

    Try in this order. A document that is not text, such as a PDF,
    Word, PowerPoint, or Excel file, opens in its own program, because
    an editor cannot read it. ``copies.opening()`` finds it by the
    language of its chunk. The *editor* setting
    comes next, because the person set it for ish. On a *terminal*,
    ``$VISUAL`` or ``$EDITOR`` of *environ* follow, by default of the
    process, at the line of the source. With
    none of them, a terminal gives the reason, and the caller shows the
    link. A window, with no *terminal*, opens the file in the default
    application of the system.

    On a terminal, the *editor* command runs in the terminal, so a
    command such as ``nvim +{line} {file}`` works there too.
    """
    if found.file is None:
        return Launch(reason=found.missing)
    file, line = found.file, found.line
    if found.own_program:
        return Launch(system_default(file, platform), file)
    if editor.strip():
        try:
            words = from_template(editor, file, line, platform)
        except ValueError as exc:
            return Launch(reason=f"The editor setting does not parse: {exc}.")
        return Launch(words, file, foreground=terminal)
    if not terminal:
        return Launch(system_default(file, platform), file)
    environ = os.environ if environ is None else environ
    name = "VISUAL" if environ.get("VISUAL") else "EDITOR"
    shell = environ.get(name)
    if not shell:
        return Launch(reason=NO_EDITOR)
    try:
        words = split_command(shell, platform)
    except ValueError as exc:
        return Launch(reason=f"${name} does not parse: {exc}.")
    return Launch([*words, f"+{line}", str(file)], file, foreground=True)


def split_command(text: str, platform: str = sys.platform) -> list[str]:
    """Return the words of the command *text*, as the shell of *platform* reads them.

    A path to a program that holds a space and no quotes stays one word,
    such as ``C:\\Program Files\\Vim\\vim.exe``. On Windows, a backslash
    is part of a path, and double quotes hold a word with spaces.
    """
    if os.path.isfile(text.strip()):
        return [text.strip()]
    if platform != "win32":
        return shlex.split(text)
    words = shlex.split(text, posix=False)
    return [w[1:-1] if len(w) > 1 and w[0] == w[-1] == '"' else w for w in words]


def from_template(
    template: str, file: Path, line: int, platform: str = sys.platform
) -> list[str]:
    """Return the command a template names, with ``{file}`` and ``{line}`` filled.

    Split the template into words before it is filled, so a space in a
    path stays inside one word. Expand a ``~`` at the start of the
    first word, so a script in the home directory runs.
    """
    words = split_command(template, platform)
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

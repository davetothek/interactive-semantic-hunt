"""Choose the program that opens a source, and start it.

Every interface that opens a source asks ``launch``: the CLI for ``o N``
after an answer and for ``/open N`` of the line chat, the chat of the
TUI, and the GUI. ``copies.opening`` says where a source opens, and
``launch`` says which program opens it there.

The ``editor`` setting is empty, or a command with ``{file}`` and
``{line}``, such as ``code -g {file}:{line}``, or a script of the
person that finds the editor they have open. A window uses it first. A
terminal uses ``$VISUAL`` or ``$EDITOR`` first, and the setting serves
when neither is set, unless the command line gave ``--editor``.

A source whose original is a web page opens in the browser of the desktop,
through the system opener. With no desktop, as over ssh, nothing starts and
the front end shows the address. The opener can then find only a browser of
the text terminal, which would draw over the window that called it.

``start`` asks ``programs.started`` where the program is, so Windows never
starts one that it finds by its name in the tree.
"""

import os
import shlex
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from ish import programs
from ish.domain.address import web_address
from ish.interfaces.copies import Opening
from ish.settings import EditorOfTheLine

NO_EDITOR = "Set $VISUAL, $EDITOR, or the editor setting, to open a source."
"""What a terminal says when no program can open a source in it."""


SETTLE_SECONDS = 1.5
"""How long a program has to fail before the window calls it started."""

STDERR_LINES = 3
STDERR_CHARS = 300

EDITOR_HINT = (
    "Set the editor setting to choose another program, "
    "for example: foot nvim +{line} {file}"
)
"""What a failed start tells the person to do."""

PAGE_HINT = "Open the page yourself:"
"""What comes before the address of a page that no program here opened."""

NO_DESKTOP = f"This session has no desktop with a browser. {PAGE_HINT}"
"""What a front end says before the address when no desktop is here."""


class EditorError(Exception):
    """Raise when no editor can open a file. The message says what to set."""


@dataclass(frozen=True, slots=True)
class Launch:
    """How a source opens: a command, or why none opens.

    *words* is the command, or None where only ``os.startfile`` opens
    *file* or *address*, the address of a web page. With *foreground*, the
    command uses the terminal, so the caller gives it the terminal and waits
    for it. Otherwise the command runs apart. A *reason* says why nothing
    opens.
    """

    words: list[str] | None = None
    file: Path | None = None
    foreground: bool = False
    reason: str = ""
    address: str = ""

    @property
    def target(self) -> Path | str | None:
        """Return what opens, a file or an address, or None when nothing does."""
        return None if self.reason else self.file or self.address or None

    @property
    def refusal(self) -> str:
        """Return why nothing opens, with the address for a person to use."""
        return f"{self.reason} {self.address}".rstrip()


def launch(
    found: Opening,
    *,
    editor: str,
    terminal: bool,
    environ: Mapping[str, str] | None = None,
    platform: str = sys.platform,
) -> Launch:
    """Return how the source that *found* names opens.

    Try in this order. A web page opens in the browser of the desktop, when
    ``has_desktop()`` finds one. No editor setting changes that, because an
    editor shows no page. A document that is not text, such as a PDF,
    Word, PowerPoint, or Excel file, opens in its own program, because
    an editor cannot read it. ``copies.opening()`` finds it by the
    language of its chunk.

    A window, with no *terminal*, uses the *editor* setting, then the
    program that ``text_default()`` names.

    A *terminal* uses an *editor* that the command line gave, as an
    ``EditorOfTheLine``. Else ``$VISUAL`` or ``$EDITOR`` of *environ*
    comes first, by default of the process, at the line of the source.
    The *editor* setting serves when neither is set. With no command at
    all, the terminal gives the reason, and the caller shows the link.
    A terminal runs the command in the terminal, so a command such as
    ``nvim +{line} {file}`` works there.
    """
    environ = os.environ if environ is None else environ
    if found.address:
        if not has_desktop(environ, platform):
            return Launch(reason=NO_DESKTOP, address=found.address)
        words = system_default(found.address, platform)
        return Launch(words, address=found.address)
    if found.file is None:
        return Launch(reason=found.missing)
    file, line = found.file, found.line
    if found.own_program:
        return Launch(system_default(file, platform), file)
    asked = isinstance(editor, EditorOfTheLine)
    name = "VISUAL" if environ.get("VISUAL") else "EDITOR"
    shell = environ.get(name, "")
    if editor.strip() and (not terminal or asked or not shell):
        try:
            words = from_template(editor, file, line, platform)
        except ValueError as exc:
            return Launch(reason=f"The editor setting does not parse: {exc}.")
        return Launch(words, file, foreground=terminal)
    if not terminal:
        return Launch(text_default(file, platform), file)
    if not shell:
        return Launch(reason=NO_EDITOR)
    try:
        words = split_command(shell, platform)
    except ValueError as exc:
        return Launch(reason=f"${name} does not parse: {exc}.")
    return Launch([*words, f"+{line}", str(file)], file, foreground=True)


def has_desktop(environ: Mapping[str, str], platform: str = sys.platform) -> bool:
    """Return True when a browser of this machine can show the person a page.

    On Linux, a program finds the screen through ``DISPLAY`` or
    ``WAYLAND_DISPLAY``, which ssh can carry too. WSL is no exception, because
    ``xdg-open`` alone opens a page there. The Neovim client has openers for
    WSL, so its rule takes WSL with no screen too. On macOS and Windows, a
    session over ssh would open the page on a screen far from the person.
    """
    if platform in ("darwin", "win32"):
        return not environ.get("SSH_CONNECTION")
    return bool(environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"))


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


def text_default(file: Path | str, platform: str = sys.platform) -> list[str]:
    """Return the command that shows the text *file* with no editor set.

    On Windows and macOS, the default application of a script can be the
    program that runs it. A source comes from any tree or server, so a
    program that only shows text opens it there. ``xdg-open`` goes by the
    type of the file on Linux.
    """
    if platform == "win32":
        return ["notepad.exe", str(file)]
    if platform == "darwin":
        return ["open", "-t", str(file)]
    return ["xdg-open", str(file)]


class Started:
    """A program that ``start`` ran, and what it did in its first seconds.

    A thread waits for the program, so it never stays a zombie. The
    program writes its errors to an unnamed temporary file, so a program
    that writes much never blocks on a full pipe.
    """

    def __init__(
        self,
        words: list[str],
        file: Path | str,
        process: subprocess.Popen,
        errors: IO[bytes],
    ) -> None:
        self.program = Path(words[0]).name
        self.said = opened_line(file, words)
        page = web_address(str(file))
        self._hint = f"{PAGE_HINT} {page}" if page else EDITOR_HINT
        self._process = process
        self._errors = errors
        self._ended = threading.Event()
        self._code = 0
        self._tail = ""
        threading.Thread(target=self._reap, name="ish-editor-reap", daemon=True).start()

    def _reap(self) -> None:
        """Wait for the program to end, then keep the end of what it wrote."""
        self._code = self._process.wait()
        self._tail = _last_lines(self._errors)
        self._ended.set()

    def failure(self, timeout: float = SETTLE_SECONDS) -> str:
        """Return why the program failed, or "" when it did not fail.

        Wait up to *timeout* seconds for it to end. A program that is
        still running then is an editor that stays open, which is no
        failure. Call this on a thread, never on the loop of a window.
        """
        if not self._ended.wait(timeout) or self._code == 0:
            return ""
        reason = f" Reason: {self._tail.rstrip('.')}." if self._tail else ""
        return f"{self.program} ended with code {self._code}.{reason} {self._hint}"


def opened_line(file: Path | str, words: list[str] | None) -> str:
    """Return the line that names *file* and the program of *words* that opens it.

    *file* can be the address of a web page, which the line gives whole. Name
    the system opener where *words* is None, which is the case where
    ``os.startfile`` opens the file.
    """
    if web_address(str(file)):
        return f"Opened {file} in the browser."
    program = Path(words[0]).name if words else "the system opener"
    return f"Opened {Path(file).name} with {program}."


def _last_lines(errors: IO[bytes]) -> str:
    """Return the last lines of *errors*, short, and close it."""
    try:
        size = errors.seek(0, os.SEEK_END)
        errors.seek(max(0, size - 4096))
        text = errors.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""
    finally:
        errors.close()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    tail = " ".join(lines[-STDERR_LINES:])
    return tail if len(tail) <= STDERR_CHARS else "..." + tail[-STDERR_CHARS:]


def start(
    words: list[str] | None, file: Path | str, cwd: Path | None = None
) -> Started | None:
    """Run *words* apart from the interface, or open *file* with ``os.startfile``.

    *file* is a file, or the address of a web page. Run in *cwd*, the folder of
    the tree, so an editor the command starts opens in that tree. Return at
    once with a ``Started``, whose
    ``failure()`` says whether the program ended with an error soon
    after. Return None where ``os.startfile`` opened the file. Raise
    ``EditorError`` with *words* when Windows finds no such program, or
    when it does not run.
    """
    if words is None:
        # Only Windows defines it.
        getattr(os, "startfile")(file)  # noqa: B009
        return None
    errors = tempfile.TemporaryFile()
    try:
        process = subprocess.Popen(
            programs.started(words),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=errors,
            start_new_session=True,
            cwd=cwd,
        )
    except OSError as exc:
        errors.close()
        raise EditorError(f"Cannot run {shlex.join(words)}: {exc}") from exc
    return Started(words, file, process, errors)

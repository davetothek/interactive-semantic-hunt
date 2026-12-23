"""Put a text on the clipboard of the desktop, through the command of the platform.

The desktop window of ``ish gui`` copies here, from Python. It must not
copy through the Clipboard API of its page, which can end the process of
the window. In a Qt window, the call asks pywebview for a permission.
The handler of pywebview raises in a slot of PyQt6, and PyQt6 aborts.
The window runs in a process of its own, so a copy from the process of
the page server cannot reach the clipboard of the toolkit.

Each platform has a command that reads the text on its standard input:
``wl-copy`` on Wayland, ``xclip`` or ``xsel`` on X11, ``pbcopy`` on
macOS, and ``clip`` on Windows.
"""

import os
import subprocess
import sys
from collections.abc import Callable, Mapping

from ish import programs

# The longest wait for a command. A command of the clipboard returns at
# once: it starts a child that keeps the text, and exits.
TIMEOUT_SECONDS = 5


class ClipboardError(Exception):
    """Raise when the text did not get to the clipboard. The message says why."""


class NoCommand(ClipboardError):
    """Raise when this desktop has no clipboard command. The message names one."""


def missing(environ: Mapping[str, str] = os.environ) -> str:
    """Return what to install when the desktop of *environ* has no clipboard command."""
    if environ.get("WAYLAND_DISPLAY"):
        return "No clipboard command was found. Install wl-copy (wl-clipboard)."
    if environ.get("DISPLAY"):
        return "No clipboard command was found. Install xclip or xsel."
    return (
        "No clipboard command was found. Install wl-copy (wl-clipboard) "
        "on Wayland, or xclip or xsel on X11."
    )


def command(
    platform: str = sys.platform,
    environ: Mapping[str, str] = os.environ,
    which: Callable[[str], str | None] = programs.find,
) -> list[str] | None:
    """Return the command that puts its standard input on the clipboard.

    Return None when this desktop has none. On Linux, the display server
    of the session chooses the command: Wayland first, then X11.
    """
    if platform == "darwin":
        return ["pbcopy"]
    if platform == "win32":
        return ["clip"]
    if environ.get("WAYLAND_DISPLAY") and which("wl-copy"):
        return ["wl-copy"]
    if environ.get("DISPLAY"):
        if which("xclip"):
            return ["xclip", "-selection", "clipboard"]
        if which("xsel"):
            return ["xsel", "--clipboard", "--input"]
    return None


def copy(
    text: str,
    *,
    platform: str = sys.platform,
    environ: Mapping[str, str] = os.environ,
    which: Callable[[str], str | None] = programs.find,
    run: Callable[..., subprocess.CompletedProcess] = programs.run,
) -> None:
    """Put *text* on the clipboard of the desktop.

    Raise ``NoCommand`` when no command is found, and ``ClipboardError``
    when the command fails.
    """
    words = command(platform, environ, which)
    if words is None:
        raise NoCommand(missing(environ))
    options: dict[str, object] = {}
    if platform == "win32":
        # clip reads UTF-16 with a byte order mark as Unicode, and other
        # bytes in the code page of the console.
        data = text.encode("utf-16")
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        data = text.encode()
    if platform == "darwin":
        # pbcopy reads its input in the encoding of the locale.
        options["env"] = {**environ, "LC_CTYPE": "UTF-8"}
    try:
        # The child that keeps the text holds each pipe it gets open, so
        # the command gets no pipe for its output.
        done = run(
            words,
            input=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_SECONDS,
            check=False,
            **options,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(f"{words[0]} failed: {exc}") from exc
    if done.returncode:
        raise ClipboardError(f"{words[0]} exited with status {done.returncode}.")

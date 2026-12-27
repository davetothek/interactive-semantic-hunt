"""Configure logging for every interface.

Send every record to stderr, so stdout stays clean for piped output and
for the MCP transport. Verbosity 0 shows warnings only, which in normal
use is nothing at all.
"""

import logging
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import PurePath
from typing import TextIO

from ish.interfaces.plain import plain, plain_line


class _Ansi:
    GREY = "\033[90m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    BOLD_RED = "\033[1;91m"
    RESET = "\033[0m"


def on_one_line(value: object) -> object:
    """Return *value* on one line when it is a text, a path, or an error."""
    if isinstance(value, str | PurePath | BaseException):
        return plain_line(str(value))
    return value


def message_of(
    record: logging.LogRecord, shown: Callable[[object], object] = on_one_line
) -> str:
    """Return the message of *record* without control characters.

    An argument is often a path, a heading, or the text of an error, so a
    newline in it becomes a space and no argument can start a line of the
    log. A newline that the message itself holds stays. *shown* gives what the
    message shows of each argument.
    """
    args = record.args
    if isinstance(args, tuple):
        args = tuple(shown(arg) for arg in args)
    elif isinstance(args, Mapping):
        args = {name: shown(arg) for name, arg in args.items()}
    message = str(record.msg)
    return plain(message % args if args else message)


class _DeltaFormatter(logging.Formatter):
    """Stamp the first record with the clock and every later one with the delta.

    A run is read as one story, so the time since it began says more
    than the time of day on every line.
    """

    def __init__(self, use_color: bool = True) -> None:
        super().__init__(datefmt="%H:%M:%S")
        self._color = use_color
        self._first: float | None = None

    def _prefix(self, record: logging.LogRecord) -> str:
        if self._first is None:
            self._first = record.created
            ts = self.formatTime(record, self.datefmt)
            tag = f"{ts:>9s}"
            if self._color:
                return f"{_Ansi.GREY}{tag}{_Ansi.RESET}"
            return tag

        delta = record.created - self._first
        m, s = divmod(int(delta), 60)
        h, m = divmod(m, 60)
        tag = f"+{h:02d}:{m:02d}:{s:02d}"
        if self._color:
            return f"{_Ansi.GREY}{tag}{_Ansi.RESET}"
        return tag

    def _level_color(self, levelno: int) -> str:
        if levelno >= logging.CRITICAL:
            return _Ansi.BOLD_RED
        if levelno >= logging.ERROR:
            return _Ansi.RED
        if levelno >= logging.WARNING:
            return _Ansi.YELLOW
        if levelno >= logging.INFO:
            return ""
        if levelno >= logging.DEBUG:
            return _Ansi.CYAN
        return _Ansi.BLUE  # TRACE

    def _level_tag(self, levelno: int) -> str:
        if levelno >= logging.CRITICAL:
            return "[FTL] "
        if levelno >= logging.ERROR:
            return "[ERR] "
        if levelno >= logging.WARNING:
            return "[WAR] "
        if levelno >= logging.INFO:
            return "[INF] "
        if levelno >= logging.DEBUG:
            return "[DBG] "
        return "[TRC] "

    def format(self, record: logging.LogRecord) -> str:
        prefix = self._prefix(record)
        msg = message_of(record)
        if self._color:
            color = self._level_color(record.levelno)
            reset = _Ansi.RESET if color else ""
            return f"{prefix} {color}{msg}{reset}"
        tag = self._level_tag(record.levelno)
        return f"{prefix} {tag}{msg}"


# Trace level (below DEBUG)
TRACE = 5
logging.addLevelName(TRACE, "TRACE")

_VERBOSITY_MAP: dict[int, int] = {
    0: logging.WARNING,
    1: logging.INFO,
    2: logging.DEBUG,
}


class _StderrHandler(logging.StreamHandler):
    """Write to whatever ``sys.stderr`` is when the record arrives.

    A handler that captures the stream at construction keeps writing to
    the original one after it is replaced, which loses output whenever
    stderr is redirected.
    """

    def __init__(self) -> None:
        super().__init__(sys.stderr)

    @property
    def stream(self):  # type: ignore[override]
        return sys.stderr

    @stream.setter
    def stream(self, value: object) -> None:
        """Ignore the stream the base class tries to pin."""


def resolve_color(mode: str, stream: TextIO | None = None) -> bool:
    """Decide whether to color what goes to *stream*, stderr by default.

    Treat ``auto`` as "color only when the stream is a terminal and
    ``NO_COLOR`` is not set", the convention of no-color.org. ``always``
    colors whatever the stream, because it is asked for by name.
    """
    if mode == "auto":
        if os.environ.get("NO_COLOR"):
            return False
        return (stream or sys.stderr).isatty()
    return mode == "always"


def setup_logging(
    verbosity: int = 0,
    color: bool = True,
    handler: logging.Handler | None = None,
) -> None:
    """Configure the ish logger to write each record without control characters.

    A program calls this before it reads its settings, with no color. A
    warning about a config file names its path, and any tree can choose
    that path. The program calls this again when the settings say how much
    to log, and whether to color it. *handler* takes the records in place of
    stderr, for a program that another one logs for.
    """
    level = _VERBOSITY_MAP.get(verbosity, TRACE)

    if handler is None:
        handler = _StderrHandler()
        handler.setFormatter(_DeltaFormatter(use_color=color))

    root = logging.getLogger("ish")
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

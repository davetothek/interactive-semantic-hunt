"""Keep the log of a program that nobody watches, such as a daemon of a host.

The file lives long, and other programs copy it, for example into a report of a
defect. The text of an error can hold a secret. So the log gives the text of an
error only when ish raised it for a person, as ``problems.py`` decides, and the
text of a config that is wrong. Such a text can quote the system, a server, or a
value of the config. It shows no user part and no query of a URL. Any other error
gives its type, its files, its lines, and the reason of the system.
"""

import contextlib
import logging
import os
import stat
import sys
import threading
import warnings
from collections.abc import Iterator
from pathlib import Path, PurePath
from types import TracebackType
from typing import TextIO

from ish.application.ports.daemon import Problem
from ish.application.problems import problem_of, text_of
from ish.application.refresh import Misconfigured
from ish.domain.address import words_of
from ish.interfaces.log import message_of
from ish.interfaces.plain import plain_line
from ish.settings import ConfigError

log = logging.getLogger(__name__)

MAX_BYTES = 1_000_000
"""The most bytes of the log file. The old file can hold as many."""

MAX_FRAMES = 40
"""The most lines of a traceback for one error, those nearest to the error."""

FILE_MODE = 0o600
"""Who can read the log: the user alone."""


def problem_for_a_person(exc: Exception) -> Problem:
    """Return the problem of *exc*, with the text of a config that is wrong."""
    return problem_of(Misconfigured(str(exc)) if isinstance(exc, ConfigError) else exc)


def said_of(exc: Exception) -> str:
    """Return the text of *exc* when ish raised it, or its type and its place."""
    return plain_line(text_of(problem_for_a_person(exc)))


def without_text(value: object) -> object:
    """Return *value*, an argument of a log message, as the file shows it.

    An error that ish did not raise gives its type and its place. A value that ish
    does not know can show an error inside it, such as a list of errors. Give its
    type alone. A text can hold a URL, so it goes through ``words_of()``.
    """
    if isinstance(value, Exception):
        return said_of(value)
    if isinstance(value, str):
        return words_of(value)
    if isinstance(value, PurePath):
        return plain_line(str(value))
    if value is None or isinstance(value, int | float):
        return value
    return type(value).__name__


class Private(logging.Formatter):
    """Write a record with its time, and with no text of an error in a traceback.

    Nobody knows what the message of another library holds. So such a record gives
    its place alone.
    """

    def format(self, record: logging.LogRecord) -> str:
        if record.name.partition(".")[0] == "ish":
            said = message_of(record, without_text)
        else:
            said = f"{record.name} logs at {record.pathname}:{record.lineno}"
        trace = _trace(record.exc_info[1]) if record.exc_info else []
        head = f"{self.formatTime(record)} {record.levelname} {said}"
        return "\n".join([head, *trace])


def _trace(error: BaseException | None) -> list[str]:
    """Return the type, the files, and the lines of *error* and of each cause."""
    lines: list[str] = []
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        places = _places(error.__traceback__)[-MAX_FRAMES:]
        lines += [f"  {type(error).__name__}", *places]
        cause = None if error.__suppress_context__ else error.__context__
        error = error.__cause__ or cause
    return lines


def _places(trace: TracebackType | None) -> list[str]:
    places = []
    while trace is not None:
        name = trace.tb_frame.f_code.co_filename
        places.append(f"    {name}:{trace.tb_lineno}")
        trace = trace.tb_next
    return places


class LogFile(logging.Handler):
    """Write each record to the file at *path*, and keep one old file beside it.

    Raise ``OSError`` when the file does not open. Only one process may have the
    handler of one path, because two of them would each move the file away.

    A record that does not reach the disk is lost. Nobody reads the standard error
    of this program, and the next record tries again.
    """

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.setFormatter(Private())
        self._path = path
        self._file = _opened(path)
        self._over = False

    def emit(self, record: logging.LogRecord) -> None:
        if self._over:
            # A thread can come late, and another process can have the file now.
            return
        with contextlib.suppress(Exception):
            line = self.format(record).encode("utf-8", "backslashreplace")
            line = line[: MAX_BYTES - 1] + b"\n"
            # A file that did not open again after a turn is closed here.
            if self._file.closed or self._file.tell() + len(line) > MAX_BYTES:
                self._turn()
            self._file.write(line)

    def _turn(self) -> None:
        """Move the file to the place of the old one, and begin a new file."""
        self._file.close()
        with contextlib.suppress(FileNotFoundError):
            os.replace(self._path, self._path.with_name(f"{self._path.name}.1"))
        self._file = _opened(self._path)

    def close(self) -> None:
        self.acquire()
        self._over = True
        self._file.close()
        self.release()
        super().close()


def _opened(path: Path):
    """Open *path* to add to it, for the user alone. Follow no link.

    Not every system has each flag. A pipe at the path must not hold the program.
    """
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_BINARY"):
        flags |= getattr(os, name, 0)
    file = open(os.open(path, flags, FILE_MODE), "ab", buffering=0)  # noqa: SIM115
    try:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise OSError(f"{path} is no file")
        if os.name == "posix":
            # The owner alone can do this, so it also refuses a file of another user.
            os.fchmod(file.fileno(), FILE_MODE)
    except OSError:
        file.close()
        raise
    return file


@contextlib.contextmanager
def all_to(handler: logging.Handler) -> Iterator[None]:
    """Send each record, each warning, and each error of a thread to *handler*.

    Every logger gets it, also the one of a library. The caller logs an error of the
    main thread, because Python asks its hook only after the end of this context.
    """
    root, ours = logging.getLogger(), logging.getLogger("ish")
    before = root.handlers[:], ours.handlers[:]
    hooks = sys.unraisablehook, threading.excepthook
    show = warnings.showwarning
    root.handlers[:], ours.handlers[:] = [handler], []
    sys.unraisablehook = _unraisable
    threading.excepthook = _uncaught_on_a_thread
    # The checker takes a function of a module for a constant.
    warnings.showwarning = _warned  # ty: ignore[invalid-assignment]
    try:
        yield
    finally:
        warnings.showwarning = show
        sys.unraisablehook, threading.excepthook = hooks
        root.handlers[:], ours.handlers[:] = before
        handler.close()


def _uncaught_on_a_thread(given: threading.ExceptHookArgs) -> None:
    if given.exc_type is not SystemExit:
        name = given.thread.name if given.thread else "unknown"
        log.error("An error ends the thread %s", name, exc_info=given.exc_value)


def _unraisable(given: "sys.UnraisableHookArgs") -> None:
    log.error("Python cannot raise an error", exc_info=given.exc_value)


def _warned(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    log.warning("Python gives a %s at %s:%d", category.__name__, filename, lineno)

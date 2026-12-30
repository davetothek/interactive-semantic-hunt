"""Act on an answer of `ish ask`: copy it, open a source, or go on in a chat.

``--copy`` sends the Markdown of the answer to the clipboard through
OSC 52, an escape sequence that the terminal reads. The terminal of the
person sets its own clipboard, so a copy works over SSH too.

With ``ask_actions``, a terminal waits for one key after the answer. A
pipe never waits, because a command that waits for a key stops a
script.
"""

import base64
import os
import re
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from types import FrameType
from typing import Any

from ish import programs
from ish.domain.chunk import Chunk
from ish.interfaces.log import resolve_color
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.session import Session
from ish.settings import Settings

LINE = "↵ done · c chat · o N open source N · y copy"
"""The line that names each key after an answer."""

DONE = "done"
"""The person ended the wait with Enter or another key."""
GO_ON = "chat"
"""The person goes on with the answer in a chat."""
STOPPED = "stopped"
"""The person ended the wait with Ctrl-C."""

COPIED = "Sent the answer to the clipboard of the terminal."
NO_TERMINAL = "No terminal to copy the answer to."

MAX_COPY = 100_000
"""The longest OSC 52 sequence ish sends, in bytes. A terminal drops a
longer one, or cuts it, with no word: xterm takes about 100 KB."""

# The terminal of the process. The escape sequence goes there when
# stdout is a pipe, so the pipe gets the Markdown alone.
TTY = "CONOUT$" if sys.platform == "win32" else "/dev/tty"

_CTRL_C = "\x03"
_ENTER = ("\r", "\n")
_ERASE = ("\x7f", "\b")
# Go to the start of the line and clear it.
_CLEAR = "\r\x1b[2K"


def osc52(text: str) -> str:
    """Return the OSC 52 sequence that puts *text* on the clipboard."""
    data = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"\x1b]52;c;{data}\x07"


def copy(text: str, *, tty: str | None = None) -> bool:
    """Send *text* to the clipboard of the terminal. Return False with no terminal.

    Write to stdout when it is a terminal, and to *tty*, by default
    ``TTY``, otherwise. The terminal gives no reply, so True says that
    the sequence went out.
    """
    sequence = osc52(text)
    if sys.stdout.isatty():
        sys.stdout.write(sequence)
        sys.stdout.flush()
        return True
    try:
        with open(tty or TTY, "w", encoding="ascii") as terminal:
            terminal.write(sequence)
    except OSError:
        return False
    return True


def copy_answer(settings: Settings, text: str, *, tty: str | None = None) -> None:
    """Copy *text*, and say so in one line on stderr.

    With no terminal, or a text too long for one, say so too, and copy
    nothing. The answer is on stdout all the same, so the exit code
    stays.
    """
    from ish.interfaces.cli.main import hint

    size = len(osc52(text))
    if size > MAX_COPY:
        sys.stderr.write(
            f"The answer is too long to copy through the terminal: "
            f"{size // 1000} KB, against {MAX_COPY // 1000} KB at most.\n"
        )
        return
    if copy(text, tty=tty):
        hint(settings, COPIED)
    else:
        sys.stderr.write(f"{NO_TERMINAL}\n")


def offered(settings: Settings, *, brief: bool) -> bool:
    """Return True when a key may follow an answer.

    ``ask_actions`` is on, the answer is a full one, and a person reads
    and types at a terminal. stderr shows the line of the keys, so it is
    a terminal too.
    """
    if not settings.ask_actions or brief:
        return False
    return all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))


# One key at the start of what a read gave: an escape sequence, such as
# an arrow, or one character of UTF-8.
_ESCAPE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|O.|[^\[O])?", re.DOTALL)
_LEADS = ((0x80, 1), (0xE0, 2), (0xF0, 3), (0xF8, 4))

# The bytes a read took from the terminal past the key it gave. A paste,
# or ``o12`` typed fast, comes in one read, and the next key is here.
_PENDING = bytearray()

# The signals that end the process with no ``finally``. Each restores
# the terminal before the process ends.
_ENDS = ("SIGTERM", "SIGHUP", "SIGQUIT")


class _Raw:
    """Raw mode on the terminal of *descriptor*, while the ``with`` block runs.

    Keep the setting of the terminal from before in one place. Put it
    back as the block ends, also on Ctrl-C and on an error. Put it back
    too on SIGTERM, SIGHUP, or SIGQUIT, which end the process with no
    ``finally``, and then end the process as the signal does.
    """

    def __init__(self, descriptor: int) -> None:
        import termios

        self.descriptor = descriptor
        self.before = termios.tcgetattr(descriptor)
        self.handlers: dict[int, Any] = {}

    def __enter__(self) -> "_Raw":
        import termios
        import tty

        for name in _ENDS:
            number = getattr(signal, name)
            self.handlers[number] = signal.signal(number, self.end)
        tty.setraw(self.descriptor, termios.TCSANOW)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.restore()
        for number, handler in self.handlers.items():
            signal.signal(number, handler)

    def restore(self) -> None:
        """Put the setting of the terminal back as it was before the block."""
        import termios

        termios.tcsetattr(self.descriptor, termios.TCSADRAIN, self.before)

    def end(self, number: int, _frame: FrameType | None) -> None:
        """Restore the terminal, then end the process as signal *number* does.

        A job in the background that sets the terminal gets SIGTTOU,
        which stops it, so ``kill %1`` after ``bg`` would leave it
        stopped. Ignore SIGTTOU while the setting goes back. After a
        hangup the terminal is gone, and no setting goes back, so the
        signal still ends the process.
        """
        import termios

        before = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
        try:
            self.restore()
        except termios.error:
            pass
        finally:
            signal.signal(signal.SIGTTOU, before)
        signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)


def read_key(platform: str = sys.platform) -> str:
    """Read one key from stdin, with no echo and no Enter, and return it.

    Read in raw mode, through ``_Raw``. In raw mode Ctrl-C is a key,
    ``\\x03``, and so is Ctrl-Z. An escape sequence, such as an arrow,
    gives Escape, and the read takes the whole sequence. Keep the keys
    after the first for the next read, so a paste or a fast ``o12``
    loses no key. Keep a key typed between two reads too. Return an
    empty text at the end of the input.
    """
    if platform == "win32":
        return _windows_key()
    if not _PENDING:
        with _Raw(sys.stdin.fileno()) as raw:
            _PENDING.extend(os.read(raw.descriptor, 1024))
    if not _PENDING:
        return ""
    found = _ESCAPE.match(_PENDING)
    if found is not None:
        size, key = found.end(), "\x1b"
    else:
        size = next((n for lead, n in _LEADS if _PENDING[0] < lead), 1)
        key = bytes(_PENDING[:size]).decode("utf-8", "replace")
    del _PENDING[:size]
    return key


def drop_typeahead(platform: str = sys.platform) -> None:
    """Drop the keys typed while the answer ran, so none of them acts on it.

    A person who pressed Enter while the answer ran sees the line of the
    keys before Enter ends the wait. Do nothing for a stdin that is no
    terminal, or that has no descriptor.
    """
    _PENDING.clear()
    if platform == "win32":
        import msvcrt

        # Only Windows defines them.
        while getattr(msvcrt, "kbhit")():  # noqa: B009
            getattr(msvcrt, "getwch")()  # noqa: B009
        return
    import termios

    try:
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except (termios.error, OSError):
        return


def _windows_key() -> str:
    """Read one key from the console of Windows, and return it.

    An arrow or a function key comes as two keys. Read the second, and
    return Escape, which ends the wait as any other key does.
    """
    import msvcrt

    # Only Windows defines it.
    getwch = getattr(msvcrt, "getwch")  # noqa: B009
    key = getwch()
    if key in ("\x00", "\xe0"):
        getwch()
        return "\x1b"
    return key


def open_source(session: Session, settings: Settings, chunk: Chunk) -> None:
    """Open *chunk* as ``editor.launch`` says, or show where it is.

    ``o N`` after an answer and ``/open N`` of the line chat both open
    a source here. A command that uses the terminal runs in it, and the
    caller goes on when the command ends. A source whose original is a web
    page opens in the browser. When nothing opens, say why on stderr, and
    write the address of the page or the link of the source on stdout, or its
    path and lines when it has no link. Write the note of the opening on
    stderr, such as why a copy holds the lines of the source alone.
    """
    from ish.interfaces import editor
    from ish.interfaces.format import display_path

    found = session.opening(chunk)
    if found.note:
        sys.stderr.write(f"{plain(found.note)}\n")
    plan = editor.launch(
        found, editor=settings.editor, environ=os.environ, terminal=True
    )
    target = plan.target
    if target is None:
        sys.stderr.write(f"{plain(plan.reason)}\n")
        where = plan.address or session.link(chunk)
        if not where:
            path = display_path(chunk.path, files=session.files)
            where = f"{path}{chunk.location.render()}"
        sys.stdout.write(f"{plain_line(where)}\n")
        return
    try:
        if plan.foreground and plan.words:
            subprocess.run(programs.started(plan.words), check=False)
        else:
            started = editor.start(plan.words, target)
            if started is not None:
                # The terminal has nothing else to do, so it waits for the
                # program to fail or to settle.
                sys.stderr.write(f"{plain(started.failure() or started.said)}\n")
    except (OSError, editor.EditorError) as exc:
        sys.stderr.write(f"{plain_line(f'Cannot open {target}: {exc}')}\n")


def wait(
    settings: Settings,
    session: Session,
    markdown: str,
    cited: Sequence[Chunk],
    *,
    kept: bool,
    key: Callable[[], str] | None = None,
    opener: Callable[[Session, Settings, Chunk], None] | None = None,
) -> str:
    """Show ``LINE`` on stderr, and do what each key names until one ends the wait.

    ``c`` goes on in a chat when the answer is *kept*. ``o`` reads the
    number of a source of *cited* and opens it, and ``y`` copies
    *markdown*. The line then waits again. Enter or any other key ends
    the wait. Return ``GO_ON``, ``DONE``, or ``STOPPED`` for Ctrl-C.
    Read each key with *key*, and open a source with *opener*. By
    default, drop the keys typed before the line shows, then read each
    key with ``read_key``, and open a source with ``open_source``.
    """
    if key is None:
        drop_typeahead()
        key = read_key
    opener = opener or open_source
    color = resolve_color(settings.color, sys.stderr)
    while True:
        _show(LINE, color=color)
        try:
            pressed = _pressed(key)
            _show("")
            if pressed == "c" and kept:
                return GO_ON
            if pressed == "c":
                _say(_not_kept(settings))
            elif pressed == "y":
                copy_answer(settings, markdown)
            elif pressed == "o":
                _open(settings, session, cited, key, opener)
            else:
                return DONE
        except KeyboardInterrupt:
            _show("")
            return STOPPED


def _pressed(key: Callable[[], str]) -> str:
    """Return the next key in lower case. Raise KeyboardInterrupt for Ctrl-C."""
    pressed = key()
    if pressed == _CTRL_C:
        raise KeyboardInterrupt
    return pressed.lower()


def _open(
    settings: Settings,
    session: Session,
    cited: Sequence[Chunk],
    key: Callable[[], str],
    opener: Callable[[Session, Settings, Chunk], None],
) -> None:
    """Read the number of a source of *cited*, and open it with *opener*.

    With fewer than 10 sources, one digit names a source. With more,
    Enter ends the number. Another key gives the number up. An unknown
    number says so.
    """
    count = len(cited)
    if not count:
        _say("The answer names no source.")
        return
    _show(f"open source 1 to {count}: ")
    typed = ""
    while True:
        pressed = _pressed(key)
        if pressed.isascii() and pressed.isdigit():
            typed += pressed
            _write(pressed)
            if count < 10:
                break
        elif pressed in _ERASE:
            if typed:
                typed = typed[:-1]
                _write("\b \b")
        else:
            typed = typed if pressed in _ENTER else ""
            break
    _show("")
    if not typed:
        return
    number = int(typed)
    if not 1 <= number <= count:
        _say(f"No source {number}. Give a number from 1 to {count}.")
        return
    opener(session, settings, cited[number - 1])


def _not_kept(settings: Settings) -> str:
    """Return why no chat goes on with the answer."""
    if not settings.keep_chats:
        return "No chat goes on with this answer: keep_chats is off."
    return "No chat goes on with this answer: the store did not keep it."


def _show(text: str, *, color: bool = False) -> None:
    """Write *text* on the line of the cursor in place of what it held."""
    if color and text:
        from ish.interfaces.cli.terminal import grey

        text = grey(text)
    _write(f"{_CLEAR}{text}")


def _say(text: str) -> None:
    """Write *text* as a line of its own."""
    _write(f"{_CLEAR}{text}\n")


def _write(text: str) -> None:
    """Write *text* on stderr at once, with no newline of its own."""
    sys.stderr.write(text)
    sys.stderr.flush()

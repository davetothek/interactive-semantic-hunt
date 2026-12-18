"""Read the source a chunk points at.

The index stores where a chunk is, not what it says. Keeping the text
out of the index means the index holds no readable copy of the source,
and a preview always shows the file as it is now rather than as it was
when it was indexed.
"""

import logging
import math
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ish.application.files import Files
from ish.domain.chunk import Chunk
from ish.domain.text import decode

log = logging.getLogger(__name__)

# The time a warm-up waits after the last read of a question. A question
# reads its chunks one after another, and the warm-up must not take a
# turn in the short gap between two of them.
QUIET_SECONDS = 0.5

# The lines of the file a preview shows above and below a chunk, so a
# reader sees where the chunk starts and ends.
CONTEXT_LINES = 3


class Reader:
    """Read the text of a chunk, and let a question read before a warm-up.

    Run one read at a time, so every read shares the cache of *read*. A
    question reads through a call. A warm-up reads through ``idle``: it
    waits while a question reads or waits to read, and for *quiet*
    seconds after the last read of a question. A question then waits for
    the one read of the warm-up in progress at most. Each read of a tree
    from a server can hold a fetch of seconds, so this order matters.

    A question that reads several chunks names them first through
    ``prefetch``, which calls *prefetch* in the turn of a question, so
    a tree from a server sends their files in a few requests.
    """

    def __init__(
        self,
        read: Callable[[Chunk], str | None],
        quiet: float = QUIET_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        prefetch: Callable[[Sequence[Chunk]], None] | None = None,
    ) -> None:
        self._read = read
        self._prefetch = prefetch
        self._quiet = quiet
        self._clock = clock
        self._turn = threading.Condition()
        self._reading = False
        self._questions = 0
        self._last = -math.inf

    def __call__(self, chunk: Chunk) -> str | None:
        """Read *chunk* for a question, before the next read of a warm-up."""
        return self._question(self._read, chunk)

    def prefetch(self, chunks: Sequence[Chunk]) -> None:
        """Get the files of *chunks* for a question, which reads them next."""
        if self._prefetch is not None and chunks:
            self._question(self._prefetch, chunks)

    def _question[T, R](self, call: Callable[[T], R], given: T) -> R:
        """Run *call* with *given* in the turn of a question."""
        with self._turn:
            self._questions += 1
            try:
                while self._reading:
                    self._turn.wait()
            except BaseException:
                # Stop counting a question that no longer waits, so the
                # warm-up does not wait for it.
                self._questions -= 1
                self._turn.notify_all()
                raise
            self._reading = True
        try:
            return call(given)
        finally:
            with self._turn:
                self._reading = False
                self._questions -= 1
                self._last = self._clock()
                self._turn.notify_all()

    def idle(self, chunk: Chunk) -> str | None:
        """Read *chunk* for a warm-up, when no question reads or will soon."""
        with self._turn:
            # Look again each quiet time, because the quiet time ends with
            # no read to wake this thread.
            while (
                self._reading
                or self._questions
                or self._clock() < self._last + self._quiet
            ):
                self._turn.wait(self._quiet or None)
            self._reading = True
        try:
            return self._read(chunk)
        finally:
            with self._turn:
                self._reading = False
                self._turn.notify_all()


def read_lines(
    chunk: Chunk, encodings: Sequence[str] = (), files: Files | None = None
) -> str | None:
    """Return the text a chunk covers, or None when it cannot be read.

    Return the chunk's own text when it carries some. Read the file
    otherwise, in the first of *encodings* that reads it when it is not
    UTF-8. Return None when the file is gone, unreadable, or shorter than
    the chunk, so a caller that needs the real text can leave the chunk
    out. Read through *files*, so a tree from a source reads from there.
    """
    if chunk.text:
        return chunk.text
    # A chunk with a place, such as a slide, is in a file with no lines.
    # Only its parser can give its text again.
    if chunk.place is not None:
        return None
    try:
        lines = decode((files or Files()).read_bytes(chunk.path), encodings).splitlines(
            keepends=True
        )
    except (OSError, UnicodeDecodeError):
        return None
    if chunk.start_line > len(lines):
        return None
    return "".join(lines[chunk.start_line - 1 : chunk.end_line])


def load_text(
    chunk: Chunk, encodings: Sequence[str] = (), files: Files | None = None
) -> str:
    """Return the lines a chunk covers, read from the file.

    Return the chunk's own text when it already carries some, which is
    the case for a chunk that has just been parsed. Read a file that is
    not UTF-8 in the first of *encodings* that reads it. Explain the problem
    in place of the source when the file cannot be read, so a preview
    shows a reason rather than nothing. Read through *files*, so a tree
    from a source reads from there.
    """
    if chunk.text:
        return chunk.text
    lines = _file_lines(chunk, encodings, files)
    if isinstance(lines, str):
        return lines
    return "".join(lines[chunk.start_line - 1 : chunk.end_line])


@dataclass(frozen=True, slots=True)
class Around:
    """The text a preview shows of a chunk, and where the chunk is in it.

    ``first`` is the number of the first line of ``text``. ``marked``
    holds the numbers of the lines of the chunk, and is empty when the
    text is a message in place of the source.
    """

    text: str
    first: int
    marked: range


def load_around(
    chunk: Chunk,
    encodings: Sequence[str] = (),
    files: Files | None = None,
    context: int = CONTEXT_LINES,
) -> Around:
    """Return the lines of a chunk with *context* lines of its file on each side.

    A reader sees where the chunk starts and ends in its file. Read as
    ``load_text`` reads. A chunk that carries its own text shows that
    text alone, all of it marked. A file that cannot be read shows the
    message of ``load_text``, with nothing marked.
    """
    lines_of_chunk = range(chunk.start_line, chunk.end_line + 1)
    if chunk.text:
        return Around(chunk.text, chunk.start_line, lines_of_chunk)
    lines = _file_lines(chunk, encodings, files)
    if isinstance(lines, str):
        return Around(lines, chunk.start_line, range(0))
    start = max(1, chunk.start_line - context)
    text = "".join(lines[start - 1 : chunk.end_line + context])
    return Around(text, start, lines_of_chunk)


def _file_lines(
    chunk: Chunk, encodings: Sequence[str], files: Files | None
) -> list[str] | str:
    """Return the lines of the file of *chunk*, or a message that says why not."""
    if chunk.place is not None:
        return (
            f"{chunk.path}{chunk.location.render()} is in a file that is not "
            f"text, and its text could not be read again."
        )

    try:
        lines = decode((files or Files()).read_bytes(chunk.path), encodings).splitlines(
            keepends=True
        )
    except FileNotFoundError:
        return f"{chunk.path} no longer exists.\nRe-index to drop it from results."
    except (OSError, UnicodeDecodeError) as exc:
        return f"Cannot read {chunk.path}: {exc}"

    if chunk.start_line > len(lines):
        return (
            f"{chunk.path} has changed since it was indexed.\n"
            f"Re-index to refresh the line numbers."
        )
    return lines

"""Read the source a chunk points at.

The index stores where a chunk is, not what it says. Keeping the text
out of the index means the index holds no readable copy of the source,
and a preview always shows the file as it is now rather than as it was
when it was indexed.
"""

import codecs
import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import BinaryIO

from ish.application.files import Files, read_all
from ish.domain.chunk import Chunk
from ish.domain.text import decode, lines_of, split_lines

log = logging.getLogger(__name__)

# The time a warm-up waits after the last read of a question. A question
# reads its chunks one after another, and the warm-up must not take a
# turn in the short gap between two of them.
QUIET_SECONDS = 0.5

# The lines of the file a preview shows above and below a chunk, so a
# reader sees where the chunk starts and ends.
CONTEXT_LINES = 3

# The largest file that opens whole from a private copy, in bytes. A
# file of a tree on a server has no file on this machine, so it opens
# from a copy, and a server sends the text of the copy in one reply. A
# larger file is mostly one that a program wrote, such as a register
# map, and the lines of the chunk alone then open.
MAX_WHOLE_BYTES = 4 * 1024 * 1024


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


# The most bytes of files that one search reads for the order of its results,
# and the most of one file. A larger file is one that a program wrote.
RANKED_BYTES = 8 * 1024 * 1024
RANKED_FILE_BYTES = 1024 * 1024


def texts_for_ranking(
    chunks: Sequence[Chunk],
    most: int,
    encodings: Sequence[str] = (),
    files: Files | None = None,
) -> dict[Chunk, str]:
    """Return the first *most* characters of each of *chunks* that reads at once.

    Read each file once. Leave out a chunk of a tree on a server, of a document
    such as a PDF, of a large file, and of a file that does not read. A search
    judges such a chunk by its name alone, so it never waits for a server.
    """
    files = files or Files()
    texts = {chunk: chunk.text[:most] for chunk in chunks if chunk.text}
    by_file: dict[Path, list[Chunk]] = {}
    for chunk in chunks:
        if not chunk.text and chunk.place is None:
            by_file.setdefault(chunk.path, []).append(chunk)
    left = RANKED_BYTES
    on_a_server = files.virtual if files.roots else lambda _path: False
    for path, held in by_file.items():
        if left <= 0 or on_a_server(path):
            continue
        try:
            data = files.read_bytes(path, min(left, RANKED_FILE_BYTES))
            text = decode(data, encodings)
        except (OSError, ValueError) as exc:
            log.debug("Cannot read %s for the order of a search: %s", path, exc)
            continue
        left -= len(data)
        # An encoding that takes each byte also reads a file that is no text.
        if "\0" in text:
            continue
        lines = split_lines(text)
        for chunk in held:
            texts[chunk] = _start_of(lines, chunk, most)
    return texts


def _start_of(lines: Sequence[str], chunk: Chunk, most: int) -> str:
    """Return the first *most* characters of *chunk*, a part of *lines*."""
    text = ""
    for at in range(chunk.start_line - 1, min(chunk.end_line, len(lines))):
        text += lines[at][: most - len(text)]
        if len(text) == most:
            break
    return text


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
        text = decode((files or Files()).read_bytes(chunk.path), encodings)
    except (OSError, UnicodeDecodeError):
        return None
    return lines_of(text, chunk.start_line, chunk.end_line)


@dataclass(frozen=True, slots=True)
class Whole:
    """The text of a whole file, or the reason that it does not open whole.

    *text* is None when the file cannot open whole, and *reason* then
    says why in one sentence. *unheld* is True when no file that the
    caller may read has that name: no index holds it, or its place is
    outside what a server over HTTP serves. *document* is True for a file
    that is a document, such as a PDF, which opens in its own program.
    *credit* is the credit that the text asks for, and *page* the address of
    the web page that is the original of the file. Both are for a caller that
    knows the name of the file and not its path.
    """

    text: str | None
    reason: str = ""
    unheld: bool = False
    document: bool = False
    credit: str = ""
    page: str = ""


def read_whole(
    path: Path,
    encodings: Sequence[str] = (),
    files: Files | None = None,
    *,
    shown: str = "",
) -> Whole:
    """Return the text of the whole file at *path*, read through *files*.

    Read a file of a tree of git or Subversion at the version that its
    index holds, when *files* read that way, so the lines of each chunk
    are where the index says. A file on the disk gives its text now.
    Refuse a file of more than ``MAX_WHOLE_BYTES``, a file that cannot
    be read, and a file that no encoding reads. Name the file in a
    reason as *shown*, or else by the name that *files* gives it.

    Refuse a large file by its stamp before the read, so it never fills
    the memory. A stamp that names a version of a server, as a git blob
    does, holds no count of bytes, so the read measures that file.
    """
    files = files or Files()
    shown = shown or files.name_of(path) or str(path)
    try:
        stamp = files.version(path)
        blob = files.mount_of(path) is not None and stamp and stamp.version
        if stamp and not blob and stamp.size > MAX_WHOLE_BYTES:
            return _too_large(shown, stamp.size)
        raw = files.read_bytes(path)
    except OSError as exc:
        return Whole(None, f"Cannot read {shown}: {exc}")
    if len(raw) > MAX_WHOLE_BYTES:
        return _too_large(shown, len(raw))
    try:
        return Whole(decode(raw, encodings))
    except UnicodeDecodeError:
        return Whole(None, f"{shown} is not text in an encoding that ish reads.")


def _too_large(shown: str, size: int) -> Whole:
    """Return the refusal of a file of *size* bytes, over ``MAX_WHOLE_BYTES``."""
    return Whole(
        None,
        f"{shown} holds {size:,} bytes, more than the {MAX_WHOLE_BYTES:,} "
        "that open whole.",
    )


def read_heads(
    path: Path,
    heads: Sequence[tuple[int, int]],
    encodings: Sequence[str] = (),
    files: Files | None = None,
) -> list[str | None]:
    """Return the text of each head of *path*, or None where it cannot be read.

    A head is a first line, 1-based, and a count of lines. Read the file
    of the disk once, and only up to the last line a head needs. Read at
    most ``HEAD_LINE_BYTES`` of a line, and end a head at a line that is
    longer, so one long line of a minified file costs no more than a
    short one. A head whose first line is longer gives None. Decode only
    the lines of each head, so a large file costs a pass over its bytes
    and not a decode of all of it. A file with a
    UTF-16 or UTF-32 byte order mark, or with a lone CR as a line end,
    has no lines in bytes as the parser counts them, so decode it whole.
    Open the file through *files*, which can refuse a file outside a tree.
    """
    if not heads:
        return []
    try:
        with (files or Files()).open(path) as handle:
            start = handle.read(LINE_END_PROBE_BYTES)
            if start.startswith(WIDE_MARKS) or _lone_cr(start):
                handle.seek(0)
                return _heads_of_text(decode(read_all(handle), encodings), heads)
            handle.seek(0)
            raw = _raw_heads(handle, heads)
    except (OSError, UnicodeDecodeError):
        return [None] * len(heads)
    found: list[str | None] = []
    for lines in raw:
        try:
            found.append(decode(b"".join(lines), encodings) if lines else None)
        except UnicodeDecodeError:
            found.append(None)
    return found


# The byte order marks of UTF-16 and UTF-32. UTF-32 little endian starts
# with the mark of UTF-16 little endian, so the one test takes both.
WIDE_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE, codecs.BOM_UTF32_BE)

# The bytes at the start of a file that show how its lines end.
LINE_END_PROBE_BYTES = 64 * 1024

# The bytes of one line that a head reads. A summary shows one line of at
# most a few hundred characters, so the rest of a longer line is no use.
HEAD_LINE_BYTES = 4096

# The bytes that one read takes while it skips the rest of a long line.
SKIP_BYTES = 64 * 1024


def _lone_cr(raw: bytes) -> bool:
    """Return True when *raw* ends a line with a CR that no LF follows."""
    return raw.count(b"\r") > raw.count(b"\r\n")


def _raw_heads(handle: BinaryIO, heads: Sequence[tuple[int, int]]) -> list[list[bytes]]:
    """Return the lines in bytes of each head, in the order of *heads*.

    Read the heads in the order of their first line. Skip the lines
    between two heads at the speed of the file object, and keep each
    line only while a head can still need it.
    """
    order = sorted(range(len(heads)), key=lambda index: heads[index][0])
    found: list[list[bytes]] = [[] for _ in heads]
    seen: dict[int, tuple[bytes, bool]] = {}
    # The number of the last line read, and whether the read stopped in it.
    position = 0
    inside = False
    for index in order:
        first, count = heads[index]
        for number in range(first, first + count):
            if number not in seen:
                if number <= position:
                    break  # an earlier head found the end of the file here
                # Drop the rest of the line the last read stopped in, then
                # the lines before *number*, without a loop in Python.
                if inside:
                    _skip_line(handle)
                deque(islice(handle, number - position - 1), maxlen=0)
                line, inside = _read_line(handle)
                position = number
                if not line:
                    break
                seen[number] = (_whole_characters(line) if inside else line, inside)
            line, cut = seen[number]
            if cut and number == first:
                # Each chunk of a minified file starts in the one long
                # line, so its start tells nothing of the chunk.
                found[index] = []
                break
            found[index].append(line)
            if cut:
                break
    return found


def _read_line(handle: BinaryIO) -> tuple[bytes, bool]:
    """Return the next line, up to the cut, and whether the cut ended it.

    A line with no LF that is shorter than the cut ends at the end of the
    file, so it is whole. A line as long as the cut is whole when the end
    of the file or an LF follows it. Take that LF into the line, so the
    next read starts on the next line. This covers a line that ends in CR
    when LF follows. Any other byte after the cut means the cut ended the
    line.
    """
    line = handle.readline(HEAD_LINE_BYTES)
    if not line or line.endswith(b"\n") or len(line) < HEAD_LINE_BYTES:
        return line, False
    ahead = handle.read(1)
    if not ahead:
        return line, False
    if ahead == b"\n":
        return line + ahead, False
    handle.seek(-1, 1)
    return line, True


def _skip_line(handle: BinaryIO) -> None:
    """Read to the end of the line the last read stopped in."""
    while True:
        part = handle.readline(SKIP_BYTES)
        if not part or part.endswith(b"\n"):
            return


def _whole_characters(line: bytes) -> bytes:
    """Return *line* without a UTF-8 character that the cut split."""
    end = len(line)
    while end > 0 and line[end - 1] & 0xC0 == 0x80:
        end -= 1
    if end > 0 and line[end - 1] >= 0xC0:
        return line[: end - 1]
    return line


def _heads_of_text(text: str, heads: Sequence[tuple[int, int]]) -> list[str | None]:
    """Return the text of each head of *text*, whose lines end in LF alone."""
    return [lines_of(text, start, start + count - 1) for start, count in heads]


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
    return load_around(chunk, encodings, files, context=0).text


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
    text, problem = _file_text(chunk, encodings, files)
    if problem:
        return Around(problem, chunk.start_line, range(0))
    start = max(1, chunk.start_line - context)
    above = lines_of(text, start, chunk.start_line - 1)
    rest = lines_of(text, chunk.start_line, chunk.end_line + context)
    if above is None or rest is None:
        problem = (
            f"{chunk.path} has changed since it was indexed.\n"
            f"Re-index to refresh the line numbers."
        )
        return Around(problem, chunk.start_line, range(0))
    return Around(above + rest, start, lines_of_chunk)


def shown_around(
    chunk: Chunk,
    parsed: str | None,
    encodings: Sequence[str] = (),
    files: Files | None = None,
    context: int = CONTEXT_LINES,
) -> Around:
    """Return what a preview shows of *chunk*, with *context* lines around it.

    *parsed* is the text that the parser gives again for a chunk with a
    place, such as a slide, which has no lines of its file. That text is
    the whole result, so each of its lines is marked. Any other chunk
    shows its lines, as ``load_around()`` gives them. A message in place
    of the source has no marked line.
    """
    if parsed:
        first = chunk.start_line
        return Around(parsed, first, range(first, first + len(split_lines(parsed))))
    return load_around(chunk, encodings, files, context)


def is_source(
    chunk: Chunk,
    shown: str,
    sent: str | None = None,
    encodings: Sequence[str] = (),
    files: Files | None = None,
) -> bool:
    """Return True when *shown*, the text a view shows of *chunk*, is a source.

    A chunk that carries its own text, a text that a front end *sent*, and
    a file that reads show a source. Otherwise the text is a source only
    when it is not the message that the loader writes for the chunk. A
    slide whose file is gone shows that message, and a slide that its
    parser reads again shows its text.
    """
    if chunk.text or sent:
        return True
    around = load_around(chunk, encodings, files, context=0)
    return bool(around.marked) or shown != around.text


def _file_text(
    chunk: Chunk, encodings: Sequence[str], files: Files | None
) -> tuple[str, str]:
    """Return the text of the file of *chunk*, and a message when it has none."""
    if chunk.place is not None:
        return "", (
            f"{chunk.path}{chunk.location.render()} is in a file that is not "
            f"text, and its text could not be read again."
        )
    try:
        return decode((files or Files()).read_bytes(chunk.path), encodings), ""
    except FileNotFoundError:
        return (
            "",
            f"{chunk.path} no longer exists.\nRe-index to drop it from results.",
        )
    except (OSError, UnicodeDecodeError) as exc:
        return "", f"Cannot read {chunk.path}: {exc}"

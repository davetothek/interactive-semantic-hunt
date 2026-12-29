"""Decode the bytes of a source file into text, and find the code of a text.

Every reader of a source file decodes through ``decode()``: the scan,
the preview, and the reader of an answer. Each reader must get the same
text, or a line number from the index points at another line.

Every reader of the Markdown of an answer finds its fenced blocks of
code through ``fences()``: the reply of a model, the layout of an
answer, the terminal, and the window. Each must see the same blocks, or
a line of code reads as prose in one place and as code in another.
"""

import codecs
import re
from collections.abc import Sequence
from dataclasses import dataclass

# Check UTF-32 before UTF-16, because the UTF-32 little-endian mark
# starts with the UTF-16 little-endian mark.
_MARKS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def check_encodings(encodings: Sequence[str]) -> None:
    """Raise ``ValueError`` when a name in *encodings* is not a known codec."""
    for name in encodings:
        try:
            codecs.lookup(name)
        except LookupError as exc:
            raise ValueError(
                f"The 'encodings' option names an unknown encoding {name!r}."
            ) from exc


def decode(raw: bytes, encodings: Sequence[str] = (), *, cut: bool = False) -> str:
    """Return the text of *raw*, with each line ending as one newline.

    Use the encoding that a UTF-16 or UTF-32 byte order mark names.
    Without one, try strict UTF-8, then each name of *encodings* in
    order. Drop a UTF-8 byte order mark too. The marks of UTF-16 and
    UTF-32 never reach the text, the mark is no text, and a parser such
    as ``ast`` rejects it. The mark is not a line, so a line number does
    not change. Raise the ``UnicodeDecodeError`` of UTF-8 when no
    encoding reads *raw*.

    Translate CRLF and CR to LF, as a read in text mode does, so the
    text of a chunk does not change with the encoding of its file.

    With *cut*, *raw* is the start of a file. Leave out the character at
    its end that the cut divides.
    """
    text = _decode(raw, encodings, cut)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _decode(raw: bytes, encodings: Sequence[str], cut: bool) -> str:
    def read(name: str) -> str:
        if cut:
            return codecs.getincrementaldecoder(name)().decode(raw)
        return raw.decode(name)

    for mark, name in _MARKS:
        if raw.startswith(mark):
            return read(name)
    try:
        return read("utf-8-sig")
    except UnicodeDecodeError as exc:
        error = exc
    for name in encodings:
        try:
            return read(name)
        except UnicodeDecodeError:
            continue
    raise error


def storable(text: str) -> str:
    """Return *text* with each half of a character joined, or marked.

    A JSON or a YAML text writes a character past U+FFFF as two escapes,
    and PyYAML reads each one as a character of its own. The name of a
    file that is not UTF-8 holds such halves too. UTF-8 holds no half, so
    a hash, a database, and a request refuse the text. Join two halves
    into their character, and put U+FFFD for one alone. Return *text*
    itself when UTF-8 holds it.
    """
    try:
        text.encode()
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def split_lines(text: str) -> list[str]:
    """Return the lines of *text*, each with its newline, split on LF alone.

    The parsers count a line by LF. ``str.splitlines()`` also splits on a
    form feed, a vertical tab, the separators of the files, NEL, and the
    two Unicode separators, so its numbers differ from the parsers in a
    file that holds one of them. Use this function for each line number
    that a chunk gives. Pass text from ``decode()``, which ends each line
    in LF.
    """
    lines = text.split("\n")
    last = lines.pop()
    found = [f"{line}\n" for line in lines]
    if last:
        found.append(last)
    return found


def lines_of(text: str, first: int, last: int) -> str | None:
    """Return the lines *first* to *last* of *text*, or None with no line *first*.

    The numbers start at 1, and a line ends as ``split_lines()`` ends it.
    A line past the end of the text adds nothing. Use this function for a
    few lines of a file, because a list of short lines takes about 37
    times the size of the file.
    """
    start = _after(text, first - 1, 0)
    if start == len(text):
        return None
    return text[start : _after(text, last - first + 1, start)]


# The characters that ``_after()`` counts the lines of at once.
_COUNTED = 64 * 1024


def _after(text: str, lines: int, start: int) -> int:
    """Return where *text* goes on after *lines* line ends from *start*."""
    while start < len(text):
        ends = text.count("\n", start, start + _COUNTED)
        if ends >= lines:
            for _ in range(lines):
                start = text.index("\n", start) + 1
            return start
        lines -= ends
        start += _COUNTED
    return len(text)


# A code span of Markdown on one line: a whole run of backticks, text
# that neither starts nor ends with a backtick, and a run of the same
# length. Join it to another pattern as one alternative. It holds one
# group, named run.
CODE_SPAN = r"(?<!`)(?P<run>`+)[^`\n](?:[^\n]*?[^`\n])??(?P=run)(?!`)"

# The quote markers that start a line of Markdown, with the spaces between.
_QUOTE = re.compile(r"^(?: *>)*")

# A fence of a block of code in Markdown, after the quote markers of its
# line: three or more backticks or tildes, and the rest of its line.
# Spaces may come first, because a block in an item of a list, such as
# step 10, stands in by the width of its number.
_FENCE = re.compile(r"^ *(`{3,}|~{3,})(.*)$")


@dataclass(frozen=True, slots=True)
class Fence:
    """One fenced block of code of a Markdown text.

    Attributes:
        start: The first character of its opening line.
        end: The end of its closing line, or the end of the text when no
            line closes it.
        mark: The run of backticks or tildes that opens it.
        closed: True when a line closes it.
    """

    start: int
    end: int
    mark: str
    closed: bool = True


def fences(text: str) -> list[Fence]:
    """Return each fenced block of code of *text*, in order.

    Read a fence as CommonMark reads it. The info string of a fence of
    backticks holds no backtick. A closing line holds the character of
    the opening fence, at least as many times, and nothing else. A fence
    may stand inside a blockquote, after the ``>`` of each line. Its
    closing line is in the same quote, and a line with fewer ``>`` ends
    the block, closed or not.
    """
    found: list[Fence] = []
    opened: tuple[int, int, str, int] | None = None
    last_end = 0
    at = 0
    for line in text.split("\n"):
        end = at + len(line)
        quote = _QUOTE.match(line)
        depth = quote[0].count(">") if quote else 0
        fence = _FENCE.match(line[quote.end() if quote else 0 :])
        if opened is not None and depth < opened[3]:
            found.append(Fence(opened[0], last_end, opened[2], closed=False))
            opened = None
        if opened is None:
            if fence and not (fence[1][0] == "`" and "`" in fence[2]):
                opened = (at, end, fence[1], depth)
        elif (
            fence
            and depth == opened[3]
            and fence[1][0] == opened[2][0]
            and len(fence[1]) >= len(opened[2])
            and not fence[2].strip()
        ):
            found.append(Fence(opened[0], end, opened[2]))
            opened = None
        last_end = end
        at = end + 1
    if opened is not None:
        found.append(Fence(opened[0], len(text), opened[2], closed=False))
    return found


def in_fence(at: int, found: Sequence[Fence]) -> bool:
    """Return True when the character at *at* is in one of the blocks *found*."""
    return any(fence.start <= at < fence.end for fence in found)


def fenced_lines(text: str) -> list[bool]:
    """Return, for each line of *text* split at LF, True when it is a line of code.

    A line of code is a line of a fenced block, its fences included. The blocks
    are in order, so read each one once: a text can be nothing but fences.
    """
    blocks = iter(fences(text))
    block = next(blocks, None)
    flags: list[bool] = []
    at = 0
    for line in text.split("\n"):
        while block is not None and block.end <= at:
            block = next(blocks, None)
        flags.append(block is not None and block.start <= at)
        at += len(line) + 1
    return flags

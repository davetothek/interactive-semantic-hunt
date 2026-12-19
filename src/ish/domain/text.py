"""Decode the bytes of a source file into text.

Every reader of a source file decodes through ``decode()``: the scan,
the preview, and the reader of an answer. Each reader must get the same
text, or a line number from the index points at another line.
"""

import codecs
from collections.abc import Sequence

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


def decode(raw: bytes, encodings: Sequence[str] = ()) -> str:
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
    """
    text = _decode(raw, encodings)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _decode(raw: bytes, encodings: Sequence[str]) -> str:
    for mark, name in _MARKS:
        if raw.startswith(mark):
            return raw.decode(name)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        error = exc
    for name in encodings:
        try:
            return raw.decode(name)
        except UnicodeDecodeError:
            continue
    raise error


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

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
    order. Keep a UTF-8 byte order mark in the text, as a UTF-8 read
    keeps it. Raise the ``UnicodeDecodeError`` of UTF-8 when no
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
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        error = exc
    for name in encodings:
        try:
            return raw.decode(name)
        except UnicodeDecodeError:
            continue
    raise error

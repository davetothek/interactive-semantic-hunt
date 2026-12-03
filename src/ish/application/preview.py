"""Read the source a chunk points at.

The index stores where a chunk is, not what it says. Keeping the text
out of the index means the index holds no readable copy of the source,
and a preview always shows the file as it is now rather than as it was
when it was indexed.
"""

import logging
from collections.abc import Sequence

from ish.application.files import Files
from ish.domain.chunk import Chunk
from ish.domain.text import decode

log = logging.getLogger(__name__)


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
    return "".join(lines[chunk.start_line - 1 : chunk.end_line])

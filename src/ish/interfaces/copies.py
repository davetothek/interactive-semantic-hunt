"""Where a source opens: its file, its program, its web page, or a copy of its text.

A text file opens whole, at the first line of the chunk. A file of this
machine, such as source code, opens itself, and never as a copy. A
document that is not text, such as a PDF, Word, PowerPoint, or Excel
file, opens in its own program, because an editor cannot read it. The
language of the chunk decides: a language whose parser reads the bytes
of a document, as ``bootstrap.build_documents()`` lists them. A chunk
with a place, such as a page, is of a document too.

A file of a tree on a server has no file on this machine: a tree of a
git or Subversion repository that this machine reads through its file
source, or the tree of an ish server. Its whole text opens from a copy
that only this user can read, at the line of the chunk. When the whole
text does not read, the copy holds the text of the chunk alone, and the
opening says why. A document of such a tree opens as the text of its
chunk.

A file can also be the text of a web page, such as a page of a wiki. The
page is then the original, so it opens in the browser, and no copy of the
text does. The file source says so, and ``Session.page_of()`` gives the
address.

Any other page that a server links to asks for the token of the user, and a
browser does not hold it. So no interface opens the link of a source because
it has one.

Each interface that opens a source asks ``opening`` where it goes, so
the CLI, the TUI, the window, and the MCP server agree.
"""

import hashlib
import os
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

from ish.application.preview import Whole
from ish.domain.address import web_address
from ish.domain.chunk import Chunk
from ish.domain.text import split_lines
from ish.runtime import runtime_dir

# What an interface says when the server sent no text of a source.
NO_TEXT = "The server sent no text of this source, so there is nothing to open."

# What an interface says when a copy holds the lines of the chunk alone.
PART_ONLY = "Only lines {lines} of {name} open. {reason}"

# What a window says while it reads a source to open it. A file of a
# tree on a server reads from the server, which can take seconds.
OPENING = "Reading the source to open it..."

# The most bytes of a stem and of a suffix in the name of a copy. A file
# system takes 255 bytes, and the lines and the hash need some of them.
STEM_BYTES = 120
SUFFIX_BYTES = 20

# A character that the name of a copy does not keep. A server chose the
# name of the source, so a letter, a digit, and a few signs alone stay.
_UNSAFE = re.compile(r"[^\w.+ -]")


@dataclass(frozen=True, slots=True)
class Opening:
    """Where a source opens.

    *file* opens at *line* in an editor, or in its own program when
    *own_program* is set. With an *address*, the original is a web page,
    which opens in the browser, and there is no file. With neither, *missing*
    says why nothing opens. *note* is one line that an interface shows beside the file,
    such as why a copy holds the lines of the chunk alone. *lines* are
    the first and the last line of the chunk in a copy, and None for a
    file of this machine. *document* says that the copy holds the text of
    a document, such as a PDF, so it is plain text under any name.
    """

    file: Path | None = None
    line: int = 1
    own_program: bool = False
    missing: str = ""
    note: str = ""
    lines: tuple[int, int] | None = None
    document: bool = False
    address: str = ""


def opening(
    chunk: Chunk,
    *,
    remote: bool,
    documents: Collection[str],
    text: str | Callable[[], str | None] | None = None,
    whole: Callable[[], Whole] | None = None,
    origin: str = "",
    page: str = "",
) -> Opening:
    """Return where *chunk* opens.

    *page* is the address of the web page that is the original of the file,
    or "" for none. It opens in the browser, so nothing reads a text and
    nothing writes a copy. ``web_address()`` decides whether a browser may
    get it. *remote* says that the file of the chunk is not on this machine.
    *whole* reads the whole text of its file. *text* is the text of the
    chunk, or a function that reads it, which runs only when the whole
    text does not open. *documents* names each language whose parser
    reads a document that is not text. *origin* is the address of the
    server that holds the file, for ``copy_of()``. When neither opens,
    say why the whole text did not open too.
    """
    address = web_address(page)
    if address:
        return Opening(address=address)
    document = chunk.is_document(documents)
    if not remote:
        if document:
            return Opening(chunk.path, own_program=True)
        return Opening(chunk.path, chunk.start_line)
    note = reason = ""
    if whole is not None and not document:
        found = whole()
        if found.text is not None:
            return Opening(
                copy_of(chunk, found.text, whole=True, origin=origin),
                chunk.start_line,
                lines=(chunk.start_line, chunk.end_line),
            )
        reason = found.reason
        lines = f"{chunk.start_line}-{chunk.end_line}"
        note = PART_ONLY.format(lines=lines, name=chunk.path.name, reason=reason)
    said = text if text is None or isinstance(text, str) else text()
    if not said:
        return Opening(missing=f"{NO_TEXT} {reason}".rstrip())
    # The text of a document is plain text, under any name.
    suffix = ".txt" if document else ""
    held = (1, max(1, len(split_lines(said))))
    copy = copy_of(chunk, said, suffix, origin=origin)
    return Opening(copy, note=note, lines=held, document=document)


def copy_of(
    chunk: Chunk,
    text: str,
    suffix: str = "",
    *,
    whole: bool = False,
    origin: str = "",
) -> Path:
    """Write *text* of *chunk* to a file only this user can read, and return it.

    The file sits in the run-time directory of the user, which the system
    clears, and keeps the name and suffix of the source, so an editor
    colors it. The lines in the name say where the text sits in the
    source. A copy of the *whole* file has no lines in its name, so it
    differs from a copy of a chunk of the file. A short hash of the
    whole path and of *origin*, the address of the server, keeps apart
    two files of one name, and one path on two servers. An address can
    hold a secret, so the name shows only the hash. *suffix* names the
    copy otherwise, such as ``.txt`` for the text of an Office file,
    which no program reads with the suffix of the file.

    A server chose the path, so ``_safe`` cleans and bounds the stem and
    the suffix. No path leads out of the directory. A character that no
    encoding holds becomes a question mark in the text.
    """
    folder = runtime_dir() / "open"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    # No address and no path holds a NUL, so no two pairs give one text.
    source = f"{origin}\0{chunk.path.as_posix()}".encode("utf-8", "surrogatepass")
    tag = hashlib.sha256(source).hexdigest()[:8]
    lines = "" if whole else f"-{chunk.start_line}-{chunk.end_line}"
    name = f"{_safe(chunk.path.stem, STEM_BYTES)}{lines}-{tag}"
    name += _safe(suffix or chunk.path.suffix, SUFFIX_BYTES)
    copy = folder / name
    descriptor = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", errors="replace") as out:
        out.write(text)
    copy.chmod(0o600)
    return copy


def _safe(text: str, most: int) -> str:
    """Return *text* as a part of a file name, in at most *most* bytes of UTF-8.

    Write an underscore for each character that an editor, a shell, or a
    file system can read as more than a name.
    """
    return _UNSAFE.sub("_", text).encode()[:most].decode(errors="ignore")

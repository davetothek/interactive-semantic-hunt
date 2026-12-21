"""Where a source opens: its file, its own program, or a copy of its text.

A text file of this machine, such as source code, opens whole, at the
first line of the chunk. It never opens as a copy of the chunk. A
document that is not text, such as a PDF, Word, PowerPoint, or Excel
file, opens in its own program, because an editor cannot read it. The
language of the chunk decides: a language whose parser reads the bytes
of a document, as ``bootstrap.build_documents()`` lists them. A chunk
with a place, such as a page, is of a document too. A chunk of a
server has no file here. It opens from a copy of the text the
server sent, which only this user can read.
The page that the server links to asks for the token of the user, and a
browser does not hold it, so no interface opens that page for a source.

Each interface that opens a source asks ``opening`` where it goes, so
the CLI, the TUI, the window, and the MCP server agree.
"""

import hashlib
import os
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from ish.domain.chunk import Chunk
from ish.runtime import runtime_dir

# What an interface says when the server sent no text of a source.
NO_TEXT = "The server sent no text of this source, so there is nothing to open."


@dataclass(frozen=True, slots=True)
class Opening:
    """Where a source opens.

    *file* opens at *line* in an editor, or in its own program when
    *own_program* is set. With no *file*, *missing* says why nothing
    opens.
    """

    file: Path | None = None
    line: int = 1
    own_program: bool = False
    missing: str = ""


def opening(
    chunk: Chunk,
    *,
    remote: bool,
    documents: Collection[str],
    text: str | None = None,
) -> Opening:
    """Return where *chunk* opens.

    *remote* says that the chunk is of a server, and *text* is the text
    the server sent of it. *documents* names each language whose parser
    reads a document that is not text.
    """
    document = chunk.is_document(documents)
    if not remote:
        if document:
            return Opening(chunk.path, own_program=True)
        return Opening(chunk.path, chunk.start_line)
    if not text:
        return Opening(missing=NO_TEXT)
    # The text of a document is plain text, under any name.
    suffix = ".txt" if document else ""
    return Opening(copy_of(chunk, text, suffix))


def copy_of(chunk: Chunk, text: str, suffix: str = "") -> Path:
    """Write *text* of *chunk* to a file only this user can read, and return it.

    The file sits in the run-time directory of the user, which the system
    clears, and keeps the name and suffix of the source, so an editor
    colors it. The lines in the name say where the text sits in the source,
    and a short hash of the whole path keeps two files of one name apart.
    *suffix* names the copy otherwise, such as ``.txt`` for the text of an
    Office file, which no program reads with the suffix of the file.
    """
    folder = runtime_dir() / "open"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    tag = hashlib.sha256(chunk.path.as_posix().encode()).hexdigest()[:8]
    name = f"{chunk.path.stem}-{chunk.start_line}-{chunk.end_line}-{tag}"
    name += suffix or chunk.path.suffix
    copy = folder / name
    descriptor = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        out.write(text)
    copy.chmod(0o600)
    return copy

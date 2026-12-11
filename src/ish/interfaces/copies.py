"""A copy of the text of a source, for an editor to open.

A chunk of a server has no file on this machine. The CLI chat and the
GUI open the text the server sent from a copy instead, which only this
user can read.
"""

import os
from pathlib import Path

from ish.domain.chunk import Chunk
from ish.runtime import runtime_dir


def copy_of(chunk: Chunk, text: str, suffix: str = "") -> Path:
    """Write *text* of *chunk* to a file only this user can read, and return it.

    The file sits in the run-time directory of the user, which the system
    clears, and keeps the name and suffix of the source, so an editor
    colors it. The lines in the name say where the text sits in the source.
    *suffix* names the copy otherwise, such as ``.txt`` for the text of an
    Office file, which no program reads with the suffix of the file.
    """
    folder = runtime_dir() / "open"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    name = f"{chunk.path.stem}-{chunk.start_line}-{chunk.end_line}"
    name += suffix or chunk.path.suffix
    copy = folder / name
    descriptor = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        out.write(text)
    copy.chmod(0o600)
    return copy

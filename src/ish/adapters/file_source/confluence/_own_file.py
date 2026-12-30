"""Keep what a source knows of one tree in a file of the user.

Each refresh builds a new source, often in a new process, so only a file joins
two of them. No other user can write it, because it decides which pages ish
reads with the token.
"""

import contextlib
import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from ish.adapters import _http
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._api import Reply
from ish.application.ports.file_source import FileSourceError

log = logging.getLogger(__name__)

# The form of the file. A file of another form counts as none.
FORMAT = 1
# The user alone enters the directory. The names in it are the trees of a wiki.
DIRECTORY_MODE = 0o700


class OwnFile:
    """One JSON object about one tree, in a directory that only the user can enter.

    No parser reads a file with a *suffix* of ish's own. ``cache_dir`` can be a
    folder of a tree, and the titles of a wiki do not belong in its index.
    """

    def __init__(self, directory: Path, tree: Tree, suffix: str = ".kept") -> None:
        self._tree = tree.address
        name = hashlib.sha256(tree.address.encode()).hexdigest()[:32]
        self.path = directory / f"{name}{suffix}"

    def read(self) -> tuple[Reply, float] | None:
        """Return what the file holds, and its time. Return None for no valid file.

        A file of another user is not valid. ``cache_dir`` can name a place
        where any user makes the directory first.
        """
        try:
            with self.path.open("rb") as handle:
                status = os.fstat(handle.fileno())
                if hasattr(os, "getuid") and status.st_uid != os.getuid():
                    return None
                data = handle.read()
        except OSError:
            return None
        try:
            held = Reply(_http.decoded(data), "the kept file")
            if held.count("format") == FORMAT and held.text("tree") == self._tree:
                return held, status.st_mtime
        except (_http.NotJson, FileSourceError) as exc:
            self.refuse(exc)
        return None

    def refuse(self, exc: Exception) -> None:
        """Log why the file is not valid."""
        log.info("What ish keeps of %s is not valid: %s", self._tree, exc)

    def write(self, held: dict[str, Any], when: float | None = None) -> None:
        """Keep *held*, with *when* as the time of the file. A failure is no error.

        Write a new file, then put it in place, so no reader sees half.
        """
        try:
            self._write({"format": FORMAT, "tree": self._tree, **held}, when)
        except OSError as exc:
            self._cannot(exc)

    def touch(self, when: float) -> None:
        """Give the file the time *when*, and keep what it holds."""
        try:
            os.utime(self.path, (when, when))
        except OSError as exc:
            self._cannot(exc)

    def _cannot(self, exc: OSError) -> None:
        log.info("Cannot keep what ish knows of %s: %s", self._tree, exc)

    def _write(self, held: dict[str, Any], when: float | None) -> None:
        folder = self.path.parent
        folder.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
        # Only its owner can change the mode, so this fails for the directory of
        # another user.
        folder.chmod(DIRECTORY_MODE)
        # The file gets the mode 0600.
        handle, part = tempfile.mkstemp(dir=folder, suffix=".part")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(held, out, separators=(",", ":"))
            if when is not None:
                os.utime(part, (when, when))
            os.replace(part, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(part)
            raise

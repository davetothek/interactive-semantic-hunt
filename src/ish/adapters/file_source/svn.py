"""Read a tree of a Subversion repository through the ``svn`` command.

``svn info`` settles the revision, ``svn list -R --xml`` lists every file
with the revision that last changed it, and ``svn cat`` reads one file.
A symbolic link is left out. Subversion keeps it as a file that holds
its target, and the target is in the listing when it is in the tree.
Nothing is checked out. The command keeps its own credentials, and runs
with ``--non-interactive``, so a tree that needs a password nobody saved
fails at once rather than waiting on a prompt nobody sees.
"""

import logging
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from urllib.parse import quote, unquote

from ish.application.ports.file_source import FileSourceError
from ish.application.ports.vector_store import FileStamp

log = logging.getLogger(__name__)

# How long one command may take. A listing of a large tree takes
# minutes on a slow server. A read of one file takes seconds.
LIST_SECONDS = 1800
READ_SECONDS = 300

# The codes of a path the revision does not hold.
_NOT_FOUND = ("W160013", "E160013", "E200009", "W200009")

Run = Callable[[Sequence[str], float], subprocess.CompletedProcess[bytes]]


def _run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Run *argv* and return what it wrote. Raise ``OSError`` when it cannot start."""
    return subprocess.run(list(argv), capture_output=True, timeout=timeout, check=False)


class SvnSource:
    """List and read the files of one Subversion URL at one revision."""

    def __init__(
        self, url: str, revision: str = "", *, command: str = "svn", run: Run = _run
    ) -> None:
        self._url = url.rstrip("/")
        # A revision number, HEAD, or a date in braces. HEAD follows the
        # newest commit.
        self._revision = revision or "HEAD"
        self._command = command
        self._run = run
        # The revision of the last listing, a number. Reads use it, so a
        # run reads every file at the revision it listed.
        self._settled: str | None = None

    @property
    def url(self) -> str:
        """Return the URL of the tree."""
        return self._url

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file with the revision that last changed it and its size."""
        revision, canonical = self._info()
        links = self._links(revision, canonical)
        found: dict[str, FileStamp] = {}
        root = self._xml("list", "-R", "--xml", f"{self._url}@{revision}")
        for entry in root.iter("entry"):
            if entry.get("kind") != "file" or entry.findtext("name") in links:
                continue
            name = entry.findtext("name")
            commit = entry.find("commit")
            if not name or commit is None:
                raise FileSourceError(
                    f"svn listed an entry of {self._url} with no name or commit"
                )
            found[name] = FileStamp(
                mtime_ns=int(commit.get("revision", "0")),
                size=int(entry.findtext("size") or 0),
            )
        self._settled = revision
        log.info("Listed %d files of %s at r%s", len(found), self._url, revision)
        return found

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        """Return the content of *path* at the settled revision.

        Read the revision that last changed the file, as *stamp* holds
        it, when *stamp* is given. Name the file at the settled revision
        and go back from there, so a file that a copy brought into the
        tree is found as well.
        """
        revision = self._settled or self._revision
        target = f"{self._url}/{quote(path)}@{revision}"
        back = ["-r", str(stamp.mtime_ns)] if stamp is not None else []
        done = self._svn("cat", *back, target, timeout=READ_SECONDS)
        if done.returncode != 0:
            error = done.stderr.decode("utf-8", "replace").strip()
            if any(code in error for code in _NOT_FOUND):
                raise FileNotFoundError(f"{target} is not in the repository")
            raise FileSourceError(f"svn cannot read {target}: {error}")
        return done.stdout

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Do nothing. ``svn cat`` reads one file a call."""

    def prefetch(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Do nothing. ``svn cat`` reads one file a call, so a read costs the same."""

    def _info(self) -> tuple[str, str]:
        """Return the number of the revision the tree is read at, and its URL.

        Subversion writes the URL in its own form, which the paths of
        other answers start with.
        """
        root = self._xml("info", "--xml", f"{self._url}@{self._revision}")
        entry = root.find("entry")
        revision = None if entry is None else entry.get("revision")
        if entry is None or not revision:
            raise FileSourceError(f"svn named no revision of {self._url}")
        return revision, (entry.findtext("url") or self._url).rstrip("/")

    def _links(self, revision: str, canonical: str) -> set[str]:
        """Return the path of each symbolic link in the tree."""
        root = self._xml(
            "propget", "-R", "--xml", "svn:special", f"{self._url}@{revision}"
        )
        prefix = canonical + "/"
        return {
            unquote(path.removeprefix(prefix))
            for target in root.iter("target")
            if (path := target.get("path", "")).startswith(prefix)
        }

    def _xml(self, *args: str) -> ET.Element:
        """Run svn with *args* and return the XML it wrote."""
        done = self._svn(*args, timeout=LIST_SECONDS)
        if done.returncode != 0:
            error = done.stderr.decode("utf-8", "replace").strip()
            raise FileSourceError(f"svn {args[0]} of {self._url} failed: {error}")
        try:
            return ET.fromstring(done.stdout)
        except ET.ParseError as exc:
            raise FileSourceError(
                f"svn {args[0]} of {self._url} wrote XML that does not parse: {exc}"
            ) from exc

    def _svn(self, *args: str, timeout: float) -> subprocess.CompletedProcess[bytes]:
        """Run one svn command. Raise ``FileSourceError`` when it cannot run.

        A command that is not installed raises ``FileNotFoundError``,
        which would read as a file that is gone. Report it as the source
        failing instead.
        """
        argv = [self._command, "--non-interactive", *args]
        try:
            return self._run(argv, timeout)
        except subprocess.TimeoutExpired as exc:
            raise FileSourceError(
                f"svn {args[0]} of {self._url} took more than {timeout:.0f} s"
            ) from exc
        except OSError as exc:
            raise FileSourceError(f"Cannot run {self._command}: {exc}") from exc

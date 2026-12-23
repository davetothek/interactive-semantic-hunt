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
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from urllib.parse import quote, unquote

from ish import programs
from ish.adapters.file_source._names import is_name
from ish.adapters.file_source._silence import Silence, SourceTimeout
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import shown_url, words_of
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)

# How long one command may take. A listing of a large tree takes
# minutes on a slow server. A read of one file takes seconds.
LIST_SECONDS = 1800
READ_SECONDS = 300

# The codes of a path the revision does not hold.
_NOT_FOUND = ("W160013", "E160013", "E200009", "W200009")

# The words of svn, and of the ssh that it starts, for a server that did not
# answer in time. E175012 is the code of svn, for a silent HTTP server too.
# The others are ETIMEDOUT of Linux, macOS, and Windows.
_TIMED_OUT = re.compile(
    rb"^(?:svn: E(?:175012|000110|000060|730060|731460): |"
    rb"ssh: connect to host .*: (?:Connection|Operation) timed out)",
    re.MULTILINE,
)

# A revision or a size. The index holds an integer of 64 bits.
_NUMBER = re.compile(r"[0-9]{1,18}")

Run = Callable[[Sequence[str], float], subprocess.CompletedProcess[bytes]]


def _run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Run *argv* and return what it wrote. Raise ``OSError`` when it cannot start."""
    return programs.run(argv, capture_output=True, timeout=timeout, check=False)


class SvnSource:
    """List and read the files of one Subversion URL at one revision."""

    def __init__(
        self,
        url: str,
        revision: str = "",
        *,
        command: str = "svn",
        run: Run = _run,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url.rstrip("/")
        # The address in a message.
        self._shown = shown_url(self._url)
        # A revision number, HEAD, or a date in braces. HEAD follows the
        # newest commit.
        self._revision = revision or "HEAD"
        self._command = command
        self._run = run
        self._silence = Silence(f"the other files of {self._shown}", clock)
        # The revision of the last listing, a number. Reads use it, so a
        # run reads every file at the revision it listed.
        self._settled: str | None = None

    @property
    def url(self) -> str:
        """Return the URL of the tree, with no user name, for a message."""
        return self._shown

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file with the revision that last changed it and its size."""
        revision, canonical = self._info()
        links = self._links(revision, canonical)
        found: dict[str, FileStamp] = {}
        root = self._xml("list", "-R", "--xml", f"{self._url}@{revision}")
        if root.find("list") is None:
            raise FileSourceError(f"svn listed no tree at {self._shown}")
        for entry in root.iter("entry"):
            kind = entry.get("kind")
            if kind not in ("file", "dir"):
                raise FileSourceError(
                    f"svn listed an entry of {self._shown} that is no file or folder"
                )
            name = entry.findtext("name")
            if kind == "dir" or name in links:
                continue
            commit = entry.find("commit")
            if not name or commit is None:
                raise FileSourceError(
                    f"svn listed an entry of {self._shown} with no name or commit"
                )
            changed = commit.get("revision", "0")
            size = entry.findtext("size") or "0"
            if (
                name in found
                or not all(is_name(part) for part in name.split("/"))
                or not _NUMBER.fullmatch(changed)
                or not _NUMBER.fullmatch(size)
            ):
                raise FileSourceError(
                    f"svn listed a damaged entry of {self._shown}: {words_of(name)}"
                )
            found[name] = FileStamp(mtime_ns=int(changed), size=int(size))
        self._settled = revision
        log.info("Listed %d files of %s at r%s", len(found), self._shown, revision)
        return found

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        """Return the content of *path* at the settled revision.

        Read the revision that last changed the file, as *stamp* holds
        it, when *stamp* is given. Name the file at the settled revision
        and go back from there, so a file that a copy brought into the
        tree is found as well.
        """
        revision = self._settled or self._revision
        place = f"{quote(path)}@{revision}"
        back = ["-r", str(stamp.mtime_ns)] if stamp is not None else []
        try:
            done = self._svn("cat", *back, f"{self._url}/{place}", timeout=READ_SECONDS)
        except SourceTimeout:
            self._silence.warn()
            raise
        if done.returncode != 0:
            error = done.stderr.decode("utf-8", "replace").strip()
            if any(code in error for code in _NOT_FOUND):
                raise FileNotFoundError(
                    f"{self._shown}/{place} is not in the repository"
                )
            raise FileSourceError(
                f"svn cannot read {self._shown}/{place}: {words_of(error)}"
            )
        return done.stdout

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """End a silence, so a new run asks the server again.

        Fetch nothing. ``svn cat`` reads one file a call.
        """
        self._silence.end()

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
        if entry is None or revision is None or not _NUMBER.fullmatch(revision):
            raise FileSourceError(f"svn named no revision of {self._shown}")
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
            raise FileSourceError(
                f"svn {args[0]} of {self._shown} failed: {words_of(error)}"
            )
        try:
            return ET.fromstring(done.stdout)
        except (ET.ParseError, LookupError, ValueError) as exc:
            # An encoding that the parser does not know raises one of the
            # last two. A traceback shows the cause, which quotes the
            # server, so leave the cause out.
            raise FileSourceError(
                f"svn {args[0]} of {self._shown} wrote XML that does not parse: "
                f"{words_of(str(exc))}"
            ) from None

    def _svn(self, *args: str, timeout: float) -> subprocess.CompletedProcess[bytes]:
        """Run one svn command. Raise ``FileSourceError`` when it cannot run.

        Raise ``SourceTimeout`` when the server does not answer in time,
        and at once during a silence. A command that is not installed
        raises ``FileNotFoundError``, which would read as a file that is
        gone. Report it as the source failing instead.
        """
        with self._silence.guard():
            return self._timed(args, timeout)

    def _timed(
        self, args: Sequence[str], timeout: float
    ) -> subprocess.CompletedProcess[bytes]:
        """Run one svn command, and tell a timeout from another failure."""
        argv = [self._command, "--non-interactive", *args]
        try:
            done = self._run(argv, timeout)
        except subprocess.TimeoutExpired:
            # The cause holds the command line, with the password that a
            # URL can have.
            raise SourceTimeout(
                f"svn {args[0]} of {self._shown} took more than {timeout:.0f} s"
            ) from None
        except OSError as exc:
            raise FileSourceError(f"Cannot run {self._command}: {exc}") from exc
        if done.returncode != 0 and _TIMED_OUT.search(done.stderr):
            error = done.stderr.decode("utf-8", "replace").strip()
            raise SourceTimeout(
                f"svn {args[0]} of {self._shown} failed: {words_of(error)}"
            )
        return done

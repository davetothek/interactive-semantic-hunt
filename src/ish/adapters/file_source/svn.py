"""Read a tree of a Subversion repository through the ``svn`` command.

``svn info`` settles the revision, ``svn list -R --xml`` lists every file
with the revision that last changed it, and ``svn cat`` reads one file.
A symbolic link is left out. Subversion keeps it as a file that holds
its target, and the target is in the listing when it is in the tree.
Nothing is checked out. The command keeps its own credentials, and runs
with ``--non-interactive``, so a tree that needs a password nobody saved
fails at once rather than waiting on a prompt nobody sees.

The server decides how much a command writes. ``_run()`` stops a command
that writes more than ``OUTPUT_BYTES``, or that runs too long.
"""

import atexit
import contextlib
import io
import logging
import os
import re
import signal
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Mapping, Sequence
from threading import Event, Thread
from typing import IO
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

# The most bytes that one command may write. It is the largest file that
# ish reads, the same as for git. It also holds the listing of 2 million
# files, at about 170 bytes for each file and 90 for its path. Such a
# listing takes about 1 GB of memory.
OUTPUT_BYTES = 512 * 1024 * 1024
# The most bytes that ish keeps of the errors of one command.
ERROR_BYTES = 64 * 1024
# The most bytes of one read of a pipe, which holds as many on Linux.
_PART_BYTES = 64 * 1024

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


_POSIX = os.name == "posix"

# The commands that run now. Each runs in a session of its own, so the
# interrupt of a terminal does not reach it.
_running: "set[subprocess.Popen[bytes]]" = set()
_exiting = Event()


class _PastLimit(Exception):
    """A command wrote more than ``OUTPUT_BYTES``."""


class _Reader(Thread):
    """Read one pipe of a command to its end, and keep its first *most* bytes.

    Drop the bytes after them, so the command never waits for a reader.
    With *stops*, end at the first of them instead. A process that left
    the session of the command can hold the pipe open. The thread then
    ends with that process, and nothing waits for it.
    """

    def __init__(self, pipe: IO[bytes], most: int, *, stops: bool = False) -> None:
        super().__init__(daemon=True)
        self._pipe = pipe
        self._most = most
        self._stops = stops
        self._kept = io.BytesIO()
        self._error: Exception | None = None
        self.is_full = False

    def run(self) -> None:
        """Read until the end of the pipe, or keep the error for ``kept()``."""
        try:
            with self._pipe:
                while part := self._pipe.read(_PART_BYTES):
                    room = self._most - self._kept.tell()
                    self._kept.write(part[:room])
                    self.is_full = self.is_full or len(part) > room
                    if self.is_full and self._stops:
                        return
        except (OSError, MemoryError) as exc:
            self._error = exc

    def kept(self) -> bytes:
        """Return what the thread kept, with no copy. Raise the error that ended it."""
        if self._error is not None:
            raise self._error
        return self._kept.getvalue()


def _run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Run *argv* and return what it wrote, with the start of its errors.

    Raise ``OSError`` when it cannot start, ``_PastLimit`` when it writes
    too much, and ``TimeoutExpired`` when it does not end in time. No
    process that it started stays behind, after any exception too.
    """
    deadline = time.monotonic() + timeout
    # A new session has no terminal, so an ssh cannot wait for a password.
    child = subprocess.Popen(
        programs.started(argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=_POSIX,
    )
    _running.add(child)
    try:
        assert child.stdout is not None
        assert child.stderr is not None
        out = _Reader(child.stdout, OUTPUT_BYTES, stops=True)
        err = _Reader(child.stderr, ERROR_BYTES)
        out.start()
        err.start()
        if _exiting.is_set():
            raise InterruptedError("ish exits")
        for reader in (out, err):
            reader.join(max(0.0, deadline - time.monotonic()))
            if reader.is_alive():
                raise subprocess.TimeoutExpired(argv, timeout)
            if out.is_full:
                raise _PastLimit
        wrote, said = out.kept(), err.kept()
        # Wait for the command last. Its number then belongs to no other
        # process while ``_stop()`` can still use it.
        code = child.wait(max(0.0, deadline - time.monotonic()))
        return subprocess.CompletedProcess(argv, code, wrote, said)
    except BaseException:
        _stop(child)
        raise
    finally:
        _running.discard(child)


def _stop(child: "subprocess.Popen[bytes]") -> None:
    """Kill *child*, and on POSIX each process of its session, such as an ssh.

    An ssh on Windows ends when the pipe to its *child* closes.
    """
    # macOS refuses a signal to a group whose processes all ended.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if _POSIX:
            os.killpg(child.pid, signal.SIGKILL)
        else:
            child.kill()
    child.wait()


@atexit.register
def _stop_all() -> None:
    """Stop each command as ish exits, and let no thread start another."""
    _exiting.set()
    for child in list(_running):
        _stop(child)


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
        # The files of the last listing that no read can hold.
        self._large: set[str] = set()

    @property
    def url(self) -> str:
        """Return the URL of the tree, with no user name, for a message."""
        return self._shown

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file with the revision that last changed it and its size."""
        revision, canonical = self._info()
        links = self._links(revision, canonical)
        found: dict[str, FileStamp] = {}
        is_tree = False
        for entry in self._elements(
            ("entry", "list"), "list", "-R", "--xml", f"{self._url}@{revision}"
        ):
            if entry.tag == "list":
                is_tree = True
                continue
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
        if not is_tree:
            raise FileSourceError(f"svn listed no tree at {self._shown}")
        self._settled = revision
        self._large = {
            name for name, stamp in found.items() if stamp.size > OUTPUT_BYTES
        }
        log.info("Listed %d files of %s at r%s", len(found), self._shown, revision)
        return found

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        """Return the content of *path* at the settled revision.

        Read the revision that last changed the file, as *stamp* holds
        it, when *stamp* is given. Name the file at the settled revision
        and go back from there, so a file that a copy brought into the
        tree is found as well. Fail with no command for a file that the
        listing gives as too large.
        """
        if path in self._large if stamp is None else stamp.size > OUTPUT_BYTES:
            raise FileSourceError(
                f"{self._shown}/{quote(path)} is larger than {OUTPUT_BYTES >> 20} MB, "
                f"the most that ish reads of one file"
            )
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
        entries = [
            (entry.get("revision"), entry.findtext("url"))
            for entry in self._elements(
                ("entry",), "info", "--xml", f"{self._url}@{self._revision}"
            )
        ]
        revision, url = entries[0] if entries else (None, None)
        if revision is None or not _NUMBER.fullmatch(revision):
            raise FileSourceError(f"svn named no revision of {self._shown}")
        return revision, (url or self._url).rstrip("/")

    def _links(self, revision: str, canonical: str) -> set[str]:
        """Return the path of each symbolic link in the tree."""
        targets = self._elements(
            ("target",),
            "propget",
            "-R",
            "--xml",
            "svn:special",
            f"{self._url}@{revision}",
        )
        prefix = canonical + "/"
        return {
            unquote(path.removeprefix(prefix))
            for target in targets
            if (path := target.get("path", "")).startswith(prefix)
        }

    def _elements(self, names: Sequence[str], *args: str) -> Iterator[ET.Element]:
        """Run svn with *args*, and yield each element of its XML with one of *names*.

        Empty each element once the caller is done with it, because the
        elements of a long listing take many times the memory of its text.
        """
        done = self._svn(*args, timeout=LIST_SECONDS)
        if done.returncode != 0:
            error = done.stderr.decode("utf-8", "replace").strip()
            raise FileSourceError(
                f"svn {args[0]} of {self._shown} failed: {words_of(error)}"
            )
        try:
            for _event, element in ET.iterparse(io.BytesIO(done.stdout)):
                if element.tag in names:
                    yield element
                    element.clear()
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
        and at once during a silence. A command that writes too much is
        another failure, because its server answers. A command that is not
        installed raises ``FileNotFoundError``, which would read as a file
        that is gone. Report it as the source failing instead.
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
        except _PastLimit:
            raise FileSourceError(
                f"svn {args[0]} of {self._shown} wrote more than "
                f"{OUTPUT_BYTES >> 20} MB, the most that ish reads of one command"
            ) from None
        except OSError as exc:
            raise FileSourceError(f"Cannot run {self._command}: {exc}") from exc
        if done.returncode != 0 and _TIMED_OUT.search(done.stderr):
            error = done.stderr.decode("utf-8", "replace").strip()
            raise SourceTimeout(
                f"svn {args[0]} of {self._shown} failed: {words_of(error)}"
            )
        return done

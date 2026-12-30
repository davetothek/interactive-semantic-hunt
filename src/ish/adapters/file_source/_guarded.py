"""Read a tree through the file source of a package that the user named.

A package gives a source through an entry point in the group
``ish.file_sources``. The name of the entry is the kind, which the scheme
of a URL names. ish imports the package only when a source of that kind is
listed or read.

ish did not write that source, so ``GuardedSource`` holds it to the port. A
refresh goes on past a ``FileSourceError`` alone, and a listing that is not
whole prunes the files it leaves out.
"""

import logging
import re
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import cache, partial
from threading import Lock
from typing import TYPE_CHECKING, Any

from ish.adapters._extensions import NotLoaded, already_given, entry_points, shown
from ish.adapters.file_source._names import is_name
from ish.adapters.file_source._silence import Silence, SourceTimeout
from ish.application.ports.file_source import FileSource, FileSourceError
from ish.domain.address import shown_url, words_of
from ish.domain.stamp import FileStamp
from ish.domain.text import storable

if TYPE_CHECKING:
    from importlib.metadata import EntryPoint

log = logging.getLogger(__name__)

GROUP = "ish.file_sources"

_KIND = re.compile(r"[a-z][a-z0-9.-]*")
# The kinds of ish, and the schemes of the URLs that git reads. A package
# with one of these would take the trees of a source that is built in.
RESERVED = frozenset({"svn", "git", "confluence", "http", "https"})

# The index holds an integer of 64 bits.
_MOST = 2**63 - 1


@cache
def extension_sources(
    names: tuple[str, ...],
) -> Mapping[str, Callable[[str, str], FileSource]]:
    """Return what builds a source of each kind that the packages *names* give.

    Import no package. Report and skip an entry whose name is no kind. Keep
    the answer for the process, so each such entry gives one warning.
    """
    found: dict[str, Callable[[str, str], FileSource]] = {}
    for entry in read_kinds(names):
        if isinstance(entry, NotLoaded):
            log.warning("%s", entry)
        elif entry.name in found:
            log.warning(
                "Two file sources in the extensions claim the kind %r. "
                "Keeping the first.",
                entry.name,
            )
        else:
            found[entry.name] = partial(GuardedSource, entry)
    return found


def read_kinds(names: Sequence[str]) -> "Iterator[EntryPoint | NotLoaded]":
    """Yield each entry of the packages *names* that names a kind, or why it cannot."""
    for entry in entry_points(names, GROUP):
        if entry.name in RESERVED:
            yield NotLoaded(
                f"{shown(entry)} gives a file source of the kind {entry.name!r}, "
                f"which ish reads itself. ish does not use it."
            )
        elif not _KIND.fullmatch(entry.name):
            yield NotLoaded(
                f"{shown(entry)} gives a file source of the kind {entry.name!r}. A "
                f"kind starts with a lowercase letter and holds lowercase letters, "
                f"digits, '.', and '-'."
            )
        else:
            yield entry


def describe_kinds(
    name: str, used: Collection[str], taken: dict[str, str]
) -> tuple[list[str], list[str]]:
    """Return each kind that the package *name* gives, and each problem.

    Import what gives a kind of *used* alone, because a run imports no other.
    *taken* names the package that gave each kind before. Add the kinds of
    *name* to it, also one that fails to load, because ish chooses by name.
    """
    kinds: list[str] = []
    problems: list[str] = []
    for entry in read_kinds((name,)):
        if isinstance(entry, NotLoaded):
            problems.append(str(entry))
            continue
        if entry.name in taken:
            problems.append(
                already_given(name, f"source kind {entry.name!r}", taken[entry.name])
            )
            continue
        taken[entry.name] = name
        try:
            if entry.name in used:
                entry.load()
            kinds.append(entry.name)
        except Exception as exc:
            problems.append(f"The source in {shown(entry)} failed to load: {exc}")
    return kinds, problems


class GuardedSource:
    """Hold the source of a package to the ``FileSource`` port.

    Build the source on the first call that needs it, once. After a call
    that timed out, fail each later one at once, as ``Silence`` says. Any
    number of threads can call it at one time.
    """

    def __init__(self, entry: "EntryPoint", url: str, revision: str = "") -> None:
        """Read the tree at *url* through what *entry* names."""
        self._entry = entry
        self._url = url
        self._revision = revision
        self._shown = shown_url(url)
        self._source: FileSource | None = None
        self._lock = Lock()
        self._silence = Silence(f"the other files of {self._shown}")
        # What the package answered for each optional member, by its name. And
        # each member that a warning said the package does not give.
        self._answers: dict[str, Any] = {}
        self._warned: set[str] = set()

    @property
    def url(self) -> str:
        """Return the URL of the tree, with no user name, for a message."""
        return self._shown

    @property
    def credit(self) -> str:
        """Return the credit that the package gives, or "" for none.

        The text is the one of the package: ``Files.credit_of()`` cleans it.
        """
        return self._optional("credit", "")

    @property
    def web_original(self) -> bool:
        """Return what the package says of its originals, or False for nothing.

        A search asks it for each result. So a package that gave no source
        counts as False, with no new try, until another call builds the source.
        """
        if self._source is None and "web_original" in self._warned:
            return False
        return self._optional("web_original", False)

    def _optional[T: (str, bool)](self, member: str, without: T) -> T:
        """Return the optional *member* of the source, or *without* it.

        Build the source when no call built it, which imports the package. A
        read of a text has built it already.

        A member that fails takes no text away. So log it once, count it as
        *without*, and start no silence after a timeout. Ask again only when the
        package gave no source to ask.
        """
        if member in self._answers:
            return self._answers[member]
        asked, given = False, without
        try:
            source = self._built()
            asked = True
            with self._errors():
                answer = getattr(source, member, without)
            if not isinstance(answer, type(without)):
                raise self._bad(f"a {member} of the type {type(answer).__name__}")
            given = answer
        except FileSourceError as exc:
            if member not in self._warned:
                self._warned.add(member)
                log.warning("Cannot get the %s of %s: %s", member, self._shown, exc)
        if asked:
            self._answers[member] = given
        return given

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file with its stamp, or fail when one entry is damaged."""
        source = self._built()
        with self._call():
            listed = source.listing()
            found = dict(listed) if isinstance(listed, Mapping) else None
        if found is None:
            raise self._bad(f"a listing of the type {type(listed).__name__}")
        for path, stamp in found.items():
            if not _is_path(path):
                raise self._bad(f"a listing with the path {words_of(repr(path))}")
            if not _is_stamp(stamp):
                raise self._bad(f"a listing with no valid stamp of {words_of(path)}")
        return found

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        """Return the content of *path*, at the version of *stamp* when it is given."""
        try:
            source = self._built()
            with self._call(reads=True):
                data = source.read(path, stamp)
        except SourceTimeout:
            self._silence.warn()
            raise
        if not isinstance(data, bytes):
            raise self._bad(
                f"a text of the type {type(data).__name__} for {words_of(path)}"
            )
        return data

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Tell the source which files the next reads ask for.

        End a silence first, so a new run asks the server again.
        """
        self._silence.end()
        source = self._built()
        with self._call():
            source.prepare(paths, stamps)

    def prefetch(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Let the source get files ahead. Log a failure, because a read tries again."""
        try:
            source = self._built()
            with self._call():
                source.prefetch(paths, stamps)
        except SourceTimeout:
            self._silence.warn()
        except FileSourceError as exc:
            log.warning("Cannot get files of %s ahead: %s", self._shown, exc)

    def _built(self) -> FileSource:
        """Return the source of the package. Import and build it on the first call.

        A ``FileNotFoundError`` of the package itself says nothing about a
        file of the tree, so it is a failure of the source too.
        """
        with self._lock:
            if self._source is None:
                with self._call():
                    source = self._entry.load()(self._url, self._revision)
                if not isinstance(source, FileSource):
                    raise self._bad("something that is not a file source")
                self._source = source
            return self._source

    @contextmanager
    def _call(self, reads: bool = False) -> Iterator[None]:
        """Guard one call that asks the server, in the silence of the source.

        *reads* is the one of ``_errors()``.
        """
        with self._silence.guard(), self._errors(reads):
            yield

    @contextmanager
    def _errors(self, reads: bool = False) -> Iterator[None]:
        """Raise only the errors of the port from one call of the package.

        With *reads*, a ``FileNotFoundError`` says that the tree does not
        hold the file. Leave out the cause of each error. A traceback shows
        the cause, which can hold a URL with a password.
        """
        try:
            yield
        except FileNotFoundError as exc:
            if reads:
                raise FileNotFoundError(words_of(str(exc))) from None
            raise self._failure(exc) from None
        except Exception as exc:
            raise self._failure(exc) from None

    def _failure(self, exc: Exception) -> FileSourceError:
        """Return *exc* as an error of the source, with no secret of a URL.

        The package can put a URL with a password in the text, so clean its
        own ``FileSourceError`` too. A timeout stays one, because a reader
        asks a silent server only once.
        """
        kind = SourceTimeout if isinstance(exc, TimeoutError) else FileSourceError
        said = words_of(str(exc))
        if isinstance(exc, FileSourceError):
            return kind(said)
        return kind(
            f"The {self._entry.name!r} source of {self._shown} failed: "
            f"{type(exc).__name__}{f': {said}' if said else ''}"
        )

    def _bad(self, what: str) -> FileSourceError:
        """Return the error of a source that gave *what*, against the port."""
        return FileSourceError(
            f"The {self._entry.name!r} source of {self._shown} gave {what}"
        )


def _is_path(path: object) -> bool:
    """Return True when *path* names a file by its relative POSIX path in the tree."""
    return isinstance(path, str) and all(is_name(part) for part in path.split("/"))


def _is_stamp(stamp: object) -> bool:
    """Return True when the index can hold *stamp* and give it back as it is.

    A negative number is the stamp of a file that waits, and a version can
    hold no mark of a scan.
    """
    return (
        isinstance(stamp, FileStamp)
        and all(
            type(number) is int and 0 <= number <= _MOST
            for number in (stamp.mtime_ns, stamp.size)
        )
        and isinstance(stamp.version, str)
        and storable(stamp.version) == stamp.version
        and stamp.unmarked() == stamp
    )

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
from itertools import islice
from threading import Lock
from typing import TYPE_CHECKING, Any

from ish.adapters._extensions import NotLoaded, already_given, entry_points, shown
from ish.adapters.file_source._names import is_name
from ish.adapters.file_source._silence import Silence, SourceTimeout
from ish.application.ports.file_source import FileSource, FileSourceError
from ish.domain.address import shown_url, words_of
from ish.domain.labels import is_label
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

# A person types a label, and each list of labels shows it on one line.
LABEL_CHARS = 64
# The different labels that ish takes from one source. A person reads the whole
# list in a window, and a model reads it in a reply.
MOST_LABELS = 1_000
# The files and labels that ish reads in one answer of ``labels()``, each one
# counted. A person can wait for such an answer at each key. The largest public
# tree tried lists 526,157 files, so two labels for each file still fit.
MOST_LABELED = 2_000_000
# How many seconds ish leaves ``labels()`` alone after it failed. A failure can
# take long, and the next key would wait for it again. A window that stays open
# still gets the labels soon after the package gives them again.
LABELS_REST = 60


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
        # The rest of ``labels()``. It is no silence of the server, because the
        # labels come from this machine.
        self._unlabeled = Silence(f"the labels of {self._shown}", seconds=LABELS_REST)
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

    def labels(self) -> Mapping[str, tuple[str, ...]]:
        """Return the labels that the package gives its files, or none.

        Ask the package each time, because a refresh of another process can
        bring new labels.

        Labels that fail take no search away. So count a failure as no label, and
        leave the package alone for ``LABELS_REST`` seconds. Log the first
        failure, and the first one after each good answer.
        """
        try:
            with self._unlabeled.guard():
                source = self._built()
                with self._errors():
                    ask = getattr(source, "labels", None)
                    given = {} if ask is None else ask()
                if not isinstance(given, Mapping):
                    raise self._bad(f"labels of the type {type(given).__name__}")
                found = self._valid_labels(given)
            self._warned.discard("labels")
            return found
        except FileSourceError as exc:
            self._unlabeled.begin(str(exc))
            if "labels" not in self._warned:
                self._warned.add("labels")
                log.warning("Cannot get the labels of %s: %s", self._shown, exc)
            return {}

    def _valid_labels(
        self, given: Mapping[object, object]
    ) -> dict[str, tuple[str, ...]]:
        """Return what *given* holds of paths and labels that ish can use.

        Leave out the rest, with one warning that counts it. An answer with
        nothing to leave out lets the next warning come. Raise
        ``FileSourceError`` when *given* holds too much.
        """
        taken = _LabelsTaken()
        with self._errors():
            for path, labels in given.items():
                taken.add(path, labels)
        if not taken.wrong:
            self._warned.discard("names of labels")
        elif "names of labels" not in self._warned:
            self._warned.add("names of labels")
            log.warning(
                "ish leaves out %d of the labels that the %r source of %s gives, such "
                "as %s. A label is one word of at most %d letters, digits, '_', '.', "
                "and '-'. ish takes the first %d different labels of a source.",
                taken.wrong,
                self._entry.name,
                self._shown,
                taken.first,
                LABEL_CHARS,
                MOST_LABELS,
            )
        return taken.files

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
        self._unlabeled.end()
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


class _LabelsTaken:
    """What ish takes of the labels that a package gives, and what it leaves out.

    *wrong* counts what it leaves out. A label counts once there, whatever number
    of files has it. *first* shows the first one, for a message.
    """

    def __init__(self) -> None:
        """Start with no file."""
        self.files: dict[str, tuple[str, ...]] = {}
        self.wrong = 0
        self.first = ""
        self._read = 0
        # Each different label, or "" for one that ish leaves out, so ish judges
        # each one once.
        self._judged: dict[str, str] = {}
        self._different = 0

    def add(self, path: object, labels: object) -> None:
        """Take the *labels* of the file at *path* that ish can use.

        Raise ``FileSourceError`` past ``MOST_LABELED`` files and labels. Read no
        label past it, because a sequence can have no end, or give a wrong length.
        """
        self._read += 1
        given: tuple[object, ...] = ()
        # A text is a sequence too, with one label for each letter.
        if isinstance(labels, Sequence) and not isinstance(labels, str):
            given = tuple(islice(labels, MOST_LABELED + 1 - self._read))
            self._read += len(given)
        else:
            self._leave("labels of the type", labels)
        if self._read > MOST_LABELED:
            raise FileSourceError(
                f"the package gave more than {MOST_LABELED} files and labels"
            )
        if not isinstance(path, str):
            self._leave("a path of the type", path)
            return
        kept = tuple([label for each in given if (label := self._taken(each))])
        if kept:
            self.files[_plain(path)] = kept

    def _taken(self, label: object) -> str:
        """Return *label* when ish takes it, or count it and return ""."""
        if not isinstance(label, str):
            self._leave("a label of the type", label)
            return ""
        text = _plain(label)
        known = self._judged.get(text)
        return self._judge(text) if known is None else known

    def _judge(self, label: str) -> str:
        """Return what ``_taken()`` does for a *label* that no file gave before."""
        takes = (
            self._different < MOST_LABELS
            and len(label) <= LABEL_CHARS
            and is_label(label)
        )
        self._judged[label] = label if takes else ""
        if takes:
            self._different += 1
        else:
            self.wrong += 1
            self.first = self.first or _shown_label(label)
        return self._judged[label]

    def _leave(self, what: str, given: object) -> None:
        """Count *given*, a thing of a wrong type, which a message shows as *what*."""
        self.wrong += 1
        self.first = self.first or f"{what} {type(given).__name__}"


def _plain(text: str) -> str:
    """Return the value of *text* as a ``str`` and no class below it.

    A member of an enum can be a text whose value is ``brakes``, and it writes
    itself as ``Chapter.BRAKES``. A list then shows a name that no search finds.
    """
    return text if type(text) is str else str.__str__(text)


def _shown_label(label: str) -> str:
    """Return *label*, which ish leaves out, as a message shows it.

    Show no text of a label that is too long. A part of it can hold a password of
    a URL and not the "@" after it, and ``words_of()`` then finds no password.
    """
    if len(label) > LABEL_CHARS:
        return f"a label of {len(label)} characters"
    return words_of(repr(label))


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

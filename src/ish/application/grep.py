"""Implement the grep use case: find an exact text in the files of a tree.

A client of a server has no file of the tree to grep, so the server does it.
It reads the files that an index holds, and the files that a grepable entry keeps
out of the index. ``candidates()`` decides which files those are.

The text is literal and no regular expression, because Python can take minutes
for a pattern, and every user of a server shares its processor. Each step over
the text of a file runs in C, and its time grows with the length of the text
alone. Python counts only the lines that a reply shows.
"""

import logging
import queue
import re
import threading
import time
from collections import OrderedDict
from collections.abc import (
    Callable,
    Collection,
    Hashable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

from ish.application.files import Files, Holders
from ish.application.ports.parser import MAX_TEXT_BYTES
from ish.domain.stamp import FileStamp
from ish.domain.text import decode

log = logging.getLogger(__name__)

# The fewest characters of a text that are not blank, and the most characters.
# One letter is in every file. A text of 200 characters holds any name.
MIN_TEXT_CHARS = 2
MAX_TEXT_CHARS = 200

# The matching lines that a grep shows, and the most that one can ask for.
LINES = 50
MAX_LINES = 500

# The most lines around a matching line, on each side.
MAX_CONTEXT = 20

# The characters that a grep shows of one line.
LINE_CHARS = 300
CUT = "…"

# The characters after which a grep shows no further matching line. JSON inside
# JSON takes at most 13 bytes for one, so a reply stays within what a client reads.
REPLY_CHARS = 4 * 1024**2

# How long one grep reads files. A client waits 60 s for a reply.
SECONDS = 20.0

# How many greps of one program read at one time. Each one can keep a processor
# busy, and a server answers its other users beside them.
AT_ONCE = 2

# How many files a source on a server gets in one request.
BATCH = 64

# How long the listing of the grepable files of a source stays in use, and how
# long a grep waits for a new one.
LISTING_SECONDS = 300.0
LISTING_WAIT = SECONDS / 2

# How often a server tries to get the files for the greps to come, each time for
# ``SECONDS``. The bound ends it when a source sends nothing. Between two tries a grep
# of a user gets its turn. A try that lacks only a listing waits longer for it.
WARM_ROUNDS = 15
WARM_PAUSE = 1.0
WARM_LISTING_PAUSE = LISTING_WAIT

# The most bytes of the files of servers that the greps of one program keep.
KEPT_BYTES = 256 * 1024**2

# The bytes of a file that a grep decodes at once. Python holds a text with one
# emoji in four bytes for each character, and a copy with no case beside it.
PIECE_BYTES = 4 * 1024**2

# The sign of the unit kelvin. Its small letter is the k of ASCII.
KELVIN = "\u212a"

# The characters at the start of a file in which a NUL says that it is no text.
_HEAD_CHARS = 8192


class NoTurn(ValueError):
    """Report a grep that did not start, because others took its time."""


@dataclass(frozen=True, slots=True)
class Asked:
    """What one grep looks for, and how much of it the reply shows.

    Attributes:
        text: The literal text. It is a part of one line.
        case: Whether a capital letter differs from a small one.
        word: Whether the text must stand as a whole word.
        limit: The most matching lines to show.
        context: The lines to show before and after each of them.
        each: The most matching lines to show of one file, or None for no bound.
    """

    text: str
    case: bool = False
    word: bool = False
    limit: int = LINES
    context: int = 0
    each: int | None = None

    def __post_init__(self) -> None:
        """Raise ``ValueError`` for a text or a count that no grep takes."""
        if "\n" in self.text or "\r" in self.text:
            raise ValueError("The text to find must be one line.")
        if len("".join(self.text.split())) < MIN_TEXT_CHARS:
            raise ValueError(
                f"The text to find needs at least {MIN_TEXT_CHARS} characters "
                "that are not blank."
            )
        if len(self.text) > MAX_TEXT_CHARS:
            raise ValueError(
                f"The text to find holds {len(self.text)} characters. "
                f"A grep takes at most {MAX_TEXT_CHARS}. Send a shorter one."
            )
        if not 1 <= self.limit <= MAX_LINES:
            raise ValueError(f"A grep shows from 1 to {MAX_LINES} lines.")
        if not 0 <= self.context <= MAX_CONTEXT:
            raise ValueError(
                f"A grep shows from 0 to {MAX_CONTEXT} lines around each line."
            )


@dataclass(frozen=True, slots=True)
class Part:
    """One tree that a search reads, and how its index reads its files.

    Attributes:
        tree: The root of the tree.
        encodings: The encodings to try for a file that is not UTF-8.
        documents: The suffixes of the files that are no text, such as ``.pdf``.
        grepable: Each file that a grepable entry of the tree keeps out of the
            index, with its stamp in the listing of a server, or None on the disk.
    """

    tree: Path
    encodings: tuple[str, ...] = ()
    documents: frozenset[str] = frozenset()
    grepable: Mapping[Path, FileStamp | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Candidate:
    """One file that a grep may read.

    *stamp* is the version to read of a file on a server. It is None for a file of
    the disk, and for a file on a server whose index names no version.
    """

    path: Path
    encodings: tuple[str, ...] = ()
    document: bool = False
    mounted: bool = False
    stamp: FileStamp | None = None


@dataclass(frozen=True, slots=True)
class Line:
    """One line of a reply: *hit* says that it holds the text."""

    path: Path
    number: int
    text: str
    hit: bool


@dataclass(frozen=True, slots=True)
class Grepped:
    """What a grep found, and what it did not read.

    Attributes:
        groups: The lines to show. The lines of one group follow each other.
        hits: How many files hold the text, of those that were read.
        read: How many files were read.
        left: How many files the time did not reach.
        unread: How many files could not be read.
        no_text: How many files hold no lines, such as a PDF or an image.
        unlisted: How many sources gave no listing of their grepable files.
        more: Whether more lines hold the text than the groups show.
        undecoded: How many files of *no_text* can be text, in an encoding that no
            option names.
        closed: How many trees have an index that this ish cannot read.
        further: Whether a later call can read further, because a server sent new
            files or can still send them.
        full: Whether the size of the reply left lines out, and not the limit.
        directories: How many directories, which can hold grepable files, gave no
            listing.
    """

    groups: tuple[tuple[Line, ...], ...] = ()
    hits: int = 0
    read: int = 0
    left: int = 0
    unread: int = 0
    no_text: int = 0
    unlisted: int = 0
    more: bool = False
    undecoded: int = 0
    closed: int = 0
    further: bool = False
    full: bool = False
    directories: int = 0


def candidates(
    held: Sequence[Path],
    parts: Sequence[Part],
    *,
    stamps: Mapping[Path, FileStamp],
    mounted: Callable[[Path], bool],
    passes: Callable[[Path], bool],
) -> list[Candidate]:
    """Return each file that a grep reads: those of the disk first, then by path.

    *held* is each file of an index that a search reads, chunks or none. The
    innermost of *parts* that holds a file says how to read it, and whether it is
    grepable, because the index of an inner tree has rules of its own. *stamps*
    gives the version that an index holds of a file on a server, for which
    *mounted* is true. *passes* is every other test: the filters of the call, the
    trees of the search, and the gate of a server over HTTP.
    """
    inner = sorted(parts, key=lambda part: -len(part.tree.parts))
    by_tree = {part.tree: part for part in reversed(inner)}
    holders = Holders(part.tree for part in inner)
    nowhere = Part(Path())

    def part_of(path: Path) -> Part:
        tree = holders.of(path)
        return nowhere if tree is None else by_tree[tree]

    versions: dict[Path, tuple[Part, FileStamp | None]] = {
        path: (part_of(path), stamps.get(path)) for path in held
    }
    for part in inner:
        for path, stamp in part.grepable.items():
            if path not in versions and part_of(path) is part:
                versions[path] = part, stamp
    found = [
        Candidate(
            path,
            part.encodings,
            path.suffix.lower() in part.documents,
            mounted(path),
            stamp,
        )
        for path, (part, stamp) in versions.items()
        if passes(path)
    ]
    return sorted(found, key=lambda file: (file.mounted, file.path))


class Kept:
    """Keep the bytes of files of servers, so that the same grep goes on faster.

    A grep reads its files in one order. So a full store drops no file that the
    grep asks for, because it would drop the one that the next call reads first. It
    drops a file that the grep does not ask for, and a narrower call then goes on.
    """

    def __init__(self, most: int = KEPT_BYTES) -> None:
        """Keep at most *most* bytes."""
        self._most = most
        self._held = 0
        # The files that no recent grep asked for come first.
        self._files: OrderedDict[Path, tuple[FileStamp, bytes]] = OrderedDict()
        self._lock = threading.Lock()
        self._fetching: dict[Path | None, threading.Lock] = {}

    def ask(self, paths: Iterable[Path]) -> None:
        """Note that a grep asks for *paths*, so each other file goes before them."""
        with self._lock:
            for path in paths:
                if path in self._files:
                    self._files.move_to_end(path)

    def get(self, file: Candidate) -> bytes | None:
        """Return the bytes of *file* at its version, or None."""
        with self._lock:
            stamp, raw = self._files.get(file.path, (None, None))
        return raw if stamp is not None and stamp == file.stamp else None

    def put(
        self, file: Candidate, raw: bytes, asked: Collection[Path] | None = None
    ) -> bool:
        """Keep *raw*, the bytes of *file*, and return whether there was room.

        Keep no file without a version. When the store is full, drop the files
        that are not in *asked*, and none without *asked*.
        """
        with self._lock:
            self._drop(file.path)
            if file.stamp is None or len(raw) > self._most:
                return False
            while self._held + len(raw) > self._most:
                first = next(iter(self._files))
                if asked is None or first in asked:
                    return False
                self._drop(first)
            self._files[file.path] = file.stamp, raw
            self._held += len(raw)
            return True

    @property
    def count(self) -> int:
        """Return how many files are here."""
        with self._lock:
            return len(self._files)

    def clear(self) -> None:
        """Drop every file."""
        with self._lock:
            self._files.clear()
            self._held = 0

    def fetching(self, source: Path | None) -> threading.Lock:
        """Return the lock that the one fetch from *source* holds while it runs.

        A fetch can outlast its grep. The next grep waits for it, and does not ask
        the server for the same files again.
        """
        with self._lock:
            return self._fetching.setdefault(source, threading.Lock())

    def _drop(self, path: Path) -> None:
        """Drop the version of *path* that is here. The caller holds the lock."""
        _stamp, raw = self._files.pop(path, (None, b""))
        self._held -= len(raw)


class Listings:
    """Keep the grepable files of each source on a server for a time.

    No index holds the version of such a file, so only a listing gives it. A
    listing of a large tree can take minutes, so make each one on a thread, and
    wait a bounded time for it. A later grep then finds it ready.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Read the time from *clock*."""
        self._clock = clock
        self._lock = threading.Lock()
        self._ready: dict[Hashable, tuple[float, Mapping[Path, FileStamp]]] = {}
        self._under_way: dict[Hashable, tuple[float, threading.Thread]] = {}

    def of[K: Hashable](
        self,
        asked: Mapping[K, Callable[[], Mapping[Path, FileStamp]]],
        until: float = float("inf"),
    ) -> dict[K, Mapping[Path, FileStamp]]:
        """Return what each of *asked* lists, without one that fails or takes long.

        Start all of them at once, and wait ``LISTING_WAIT`` seconds from the start
        of each one, but not past the time *until*.
        """
        running = [self._start(key, make) for key, make in asked.items()]
        for thread, end in filter(None, running):
            thread.join(max(0.0, min(end, until) - self._clock()))
        with self._lock:
            return {key: self._ready[key][1] for key in asked if self._is_fresh(key)}

    def _is_fresh(self, key: Hashable) -> bool:
        """Return True while the listing of *key* is in use. The caller locks."""
        ready = self._ready.get(key)
        return ready is not None and self._clock() - ready[0] < LISTING_SECONDS

    def _start(
        self, key: Hashable, make: Callable[[], Mapping[Path, FileStamp]]
    ) -> tuple[threading.Thread, float] | None:
        """Return the thread that lists *key* and the end of the wait, or None."""
        with self._lock:
            if self._is_fresh(key):
                return None
            if key not in self._under_way:
                thread = threading.Thread(
                    target=self._list, args=(key, make), name="ish-grep", daemon=True
                )
                self._under_way[key] = self._clock(), thread
                thread.start()
            started, thread = self._under_way[key]
            return thread, started + LISTING_WAIT

    def _list(
        self, key: Hashable, make: Callable[[], Mapping[Path, FileStamp]]
    ) -> None:
        """Keep what *make* lists, or log why it lists nothing."""
        listed = None
        try:
            listed = make()
        except OSError as exc:
            log.warning("Cannot list the grepable files of a source: %s", exc)
        finally:
            with self._lock:
                del self._under_way[key]
                self._ready.pop(key, None)
                if listed is not None:
                    self._ready[key] = self._clock(), listed


class Common:
    """What the greps of one program share, for each tree that they read.

    A server has one session for each directory that a call names. Each of them
    reads the same sources, so one store of their files serves them all.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Read the time from *clock*."""
        self.kept = Kept()
        self.listings = Listings(clock)
        self._clock = clock
        self._turns = threading.BoundedSemaphore(AT_ONCE)
        self._lock = threading.Lock()
        self._files: tuple[Files, Files] | None = None

    @contextmanager
    def turn(self, until: float) -> Iterator[None]:
        """Let ``AT_ONCE`` greps run at one time, and wait for a turn.

        Raise ``NoTurn`` when none comes before the time *until*.
        """
        if not self._turns.acquire(timeout=max(0.0, until - self._clock())):
            raise NoTurn(
                "Too many greps run now, so this one did not start. Send the call "
                "again in a minute."
            )
        try:
            yield
        finally:
            self._turns.release()

    def files(self, build: Callable[[], Files]) -> tuple[Files, Files]:
        """Return the files that read the sources, and those that list them.

        *build* makes files with sources of their own. A listing holds each later
        read of its source object at one commit, so the two share no source. A
        request can outlast its grep, and its source object keeps what it brought.
        """
        with self._lock:
            if self._files is None:
                self._files = build(), build()
            return self._files

    def clear(self) -> None:
        """Give back the memory of each file that a grep got from a server."""
        self.kept.clear()
        with self._lock:
            self._files = None


class _Matcher:
    """Find a literal text, and the lines of a file that hold it."""

    def __init__(self, asked: Asked) -> None:
        self._case = asked.case
        self._text = asked.text if asked.case else _folded(asked.text)
        self.length = len(self._text)
        # Its bytes, when a byte of each character tells the two cases apart.
        self._bytes = self._text.encode() if self._text.isascii() else b""
        # Test the end of the text and then the character before its start. The
        # pattern then starts with the literal text, which ``re`` finds in C.
        self._word = (
            re.compile(
                rf"{re.escape(self._text)}(?!\w)(?<!\w.{{{self.length}}})", re.DOTALL
            )
            if asked.word
            else None
        )

    def searched(self, text: str) -> str:
        """Return *text* as ``find()`` compares it. Each character keeps its place."""
        return text if self._case else _folded(text)

    def misses(self, text: str) -> bool:
        """Return True when *text* is known not to hold the text in any case.

        ``_folded()`` takes two to three times as long for a text past ASCII, and most
        files do not hold the text. Two letters past ASCII have a small letter of
        ASCII, so let ``find()`` judge a text with one of them.
        """
        if self._case or not self._bytes or text.isascii():
            return False
        if "İ" in text or KELVIN in text:
            return False
        return self._bytes not in text.encode("utf-8", "surrogatepass").lower()

    def find(self, searched: str, start: int = 0) -> int:
        """Return where the text is at or after *start*, or -1."""
        if self._word is None:
            return searched.find(self._text, start)
        found = self._word.search(searched, start)
        return -1 if found is None else found.start()


def _folded(text: str) -> str:
    """Return *text* with no case, one character for each character of *text*.

    ``lower()`` gives two characters for one letter alone, the capital I with a
    dot. It gives a sigma at the end of a word another form.
    """
    return text.replace("İ", "i").lower().replace("ς", "σ")


@dataclass(frozen=True, slots=True)
class _Hit:
    """One line that holds the text: where it starts and ends, and the text in it."""

    number: int
    start: int
    end: int
    at: int


@dataclass(frozen=True, slots=True)
class _Piece:
    """A part of a file to search, with some lines around it to show.

    Its own lines are those from *start* to *end* of *text*. *number* is the number
    of the first line of *text*.
    """

    text: str
    start: int
    end: int
    number: int = 1


def _pieces(raw: bytes, encodings: Sequence[str], around: int) -> Iterator[_Piece]:
    """Return the text of *raw* in pieces that end at a line end, in order.

    Give each piece *around* lines more on each side. Divide only a large file in
    UTF-8, because a line end of another encoding can have other bytes. A file with
    one long line stays whole. Raise ``UnicodeDecodeError`` as ``decode()`` does.
    """
    ends = _ends_of(raw)
    if len(ends) == 1 or not _is_utf8(raw, ends):
        text = decode(raw, encodings)
        return iter([_Piece(text, 0, len(text))])
    return _divided(raw, ends, around)


def _ends_of(raw: bytes) -> list[int]:
    """Return where each piece of *raw* ends."""
    ends = [0]
    while len(raw) - ends[-1] > PIECE_BYTES:
        end = raw.find(b"\n", ends[-1] + PIECE_BYTES) + 1
        if not end:
            break
        ends.append(end)
    if ends[-1] < len(raw) or len(ends) == 1:
        ends.append(len(raw))
    return ends[1:]


def _is_utf8(raw: bytes, ends: Sequence[int]) -> bool:
    """Return True when UTF-8 decodes *raw*. Hold the text of one piece at a time."""
    view = memoryview(raw)
    try:
        for start, end in zip([0, *ends], ends, strict=False):
            str(view[start:end], "utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _divided(raw: bytes, ends: Sequence[int], around: int) -> Iterator[_Piece]:
    """Give each piece of *raw*, a text in UTF-8, with *around* lines beside it."""
    number = 1
    for start, end in zip([0, *ends], ends, strict=False):
        first, last = start, end
        for _ in range(around):
            first = raw.rfind(b"\n", 0, max(0, first - 1)) + 1
            last = raw.find(b"\n", last) + 1 or len(raw)
        above, own = decode(raw[first:start]), decode(raw[start:end])
        text = above + own + decode(raw[end:last])
        yield _Piece(
            text, len(above), len(above) + len(own), number - above.count("\n")
        )
        number += own.count("\n")


class _Fetch:
    """Get files of one source on a thread, for a grep that waits a bounded time.

    A server can take minutes for one request. The request then goes on, and the
    next grep finds what it brought.
    """

    def __init__(
        self,
        files: Files,
        wanted: Sequence[Candidate],
        kept: Kept,
        asked: Collection[Path],
        lock: threading.Lock,
        source: Path | None,
    ) -> None:
        """Get *wanted*, all of *source*, and release *lock* at the end."""
        self._files = files
        self._source = source
        self._wanted = wanted
        self._kept = kept
        self._asked = asked
        self._lock = lock
        # Read one file ahead of the grep, so the files take no more memory.
        self._ready: queue.Queue[bytes | Exception] = queue.Queue(maxsize=1)
        self._left = threading.Event()
        # Whether the store has a file that it did not have before.
        self.added = False
        threading.Thread(target=self._run, name="ish-grep-fetch", daemon=True).start()

    def next(self, seconds: float) -> bytes | Exception | None:
        """Return the next file, or why it does not read, or None after *seconds*."""
        try:
            return self._ready.get(timeout=max(0.0, seconds))
        except queue.Empty:
            return None

    def leave(self) -> None:
        """Say that nobody waits, so the thread ends after its request."""
        self._left.set()
        with suppress(queue.Empty):
            self._ready.get_nowait()

    def _run(self) -> None:
        try:
            try:
                self._files.prefetch([file.path for file in self._wanted])
            except Exception as exc:
                # Each read asks for its file again, and gives its own error.
                log.warning("Cannot get the files of a source ahead: %r", exc)
            for file in self._wanted:
                if self._left.is_set():
                    break
                self._ready.put(self._read(file))
            else:
                # The store took or refused each file, so hold none of them twice.
                self._files.drop_fetched(self._source)
        finally:
            self._lock.release()

    def _read(self, file: Candidate) -> bytes | Exception:
        """Return the bytes of *file*, or the error of its read."""
        try:
            raw = self._files.read_bytes(file.path, MAX_TEXT_BYTES)
        except Exception as exc:
            return exc
        if self._kept.put(file, raw, self._asked):
            self.added = True
        return raw


class Grep:
    """Read files in turn, and collect the lines that hold a text."""

    def __init__(
        self,
        files: Files,
        kept: Kept,
        clock: Callable[[], float] = time.monotonic,
        sources: Files | None = None,
    ) -> None:
        """Read the disk through *files*, and each source through *sources*.

        Without *sources*, read a source through *files* too. Keep the bytes of the
        files of servers in *kept*.
        """
        self._files = files
        self._sources = sources or files
        self._kept = kept
        self._clock = clock

    def run(
        self,
        wanted: Sequence[Candidate],
        asked: Asked,
        *,
        until: float,
        unlisted: int,
        closed: int = 0,
        directories: int = 0,
    ) -> Grepped:
        """Look for *asked* in each of *wanted*, and stop at the time *until*.

        Read the files of the disk first, so no server makes them wait. Look at the
        clock before each file. *unlisted*, *closed*, and *directories* go to the
        result as they are.
        """
        texts = [file for file in wanted if not file.document]
        run = _Run(_Matcher(asked), asked)
        turn = _Turn(until)
        read = unread = binary = undecoded = 0
        for file, raw in self._contents(texts, turn):
            if isinstance(raw, Exception):
                log.info("Cannot grep %s: %s", file.path, raw)
                unread += 1
                continue
            try:
                pieces = _pieces(raw, file.encodings, asked.context)
            except UnicodeDecodeError:
                binary += 1
                undecoded += b"\0" not in raw[:_HEAD_CHARS]
                continue
            first = next(pieces)
            if "\0" in first.text[:_HEAD_CHARS]:
                binary += 1
                continue
            read += 1
            run.look(file.path, chain([first], pieces))
        left = len(texts) - read - unread - binary
        return Grepped(
            tuple(run.groups),
            run.hits,
            read,
            left,
            unread,
            len(wanted) - len(texts) + binary,
            unlisted,
            run.more,
            undecoded,
            closed,
            left > 0 and turn.further,
            run.full,
            directories,
        )

    def fetch(self, wanted: Sequence[Candidate], *, until: float) -> bool:
        """Get the files of servers among *wanted*, and search none of them.

        Stop at the time *until*, and when what is kept has no room for a file. Return
        whether the time ended first, so a later call can get more.
        """
        texts = [
            file
            for file in wanted
            if file.mounted and not file.document and file.stamp is not None
        ]
        given = 0
        for file, raw in self._contents(texts, _Turn(until)):
            if isinstance(raw, bytes) and self._kept.get(file) is None:
                return False
            given += 1
        return given < len(texts)

    def _contents(
        self, texts: Sequence[Candidate], turn: "_Turn"
    ) -> Iterator[tuple[Candidate, bytes | Exception]]:
        """Give each of *texts* with its bytes, or its error, until the time ends.

        Each source gets an equal part of the time that is left. So a server that
        sends nothing leaves time for the next one.
        """
        if self._clock() >= turn.until:
            return
        for file in texts:
            if file.mounted:
                continue
            if self._clock() >= turn.until:
                return
            try:
                # Read no text that the scan refuses for its size.
                raw: bytes | Exception = self._files.read_bytes(
                    file.path, MAX_TEXT_BYTES
                )
            except OSError as exc:
                raw = exc
            yield file, raw
        by_source: dict[Path | None, list[Candidate]] = {}
        for file in texts:
            if file.mounted:
                source = self._sources.mount_of(file.path)
                by_source.setdefault(source, []).append(file)
        asked = {file.path for mine in by_source.values() for file in mine}
        self._kept.ask(asked)
        for done, (source, mine) in enumerate(by_source.items()):
            now = self._clock()
            end = now + (turn.until - now) / (len(by_source) - done)
            yield from self._of_a_source(source, mine, asked, turn, end)

    def _of_a_source(
        self,
        source: Path | None,
        texts: Sequence[Candidate],
        asked: Collection[Path],
        turn: "_Turn",
        end: float,
    ) -> Iterator[tuple[Candidate, bytes | Exception]]:
        """Give each of *texts*, all of *source*, until the time *end*.

        Take a file from what is kept, and get the others of a batch at once.
        """
        files = self._sources.at(
            {file.path: file.stamp for file in texts if file.stamp is not None}
        )
        lock = self._kept.fetching(source)
        for start in range(0, len(texts), BATCH):
            batch = texts[start : start + BATCH]
            if self._clock() >= end:
                return
            fetch = None
            here = [self._kept.get(file) for file in batch]
            if None in here:
                if not lock.acquire(timeout=max(0.0, end - self._clock())):
                    turn.further = True
                    return
                # The fetch that ended can have brought them.
                here = [self._kept.get(file) for file in batch]
                missing = [f for f, raw in zip(batch, here, strict=True) if raw is None]
                fetch = _Fetch(files, missing, self._kept, asked, lock, source)
            try:
                for file, raw in zip(batch, here, strict=True):
                    given: bytes | Exception | None = raw
                    if raw is None and fetch is not None:
                        given = fetch.next(end - self._clock())
                    if given is None or self._clock() >= end:
                        turn.further = turn.further or given is None
                        return
                    yield file, given
            finally:
                if fetch is not None:
                    fetch.leave()
                    turn.further = turn.further or fetch.added


@dataclass(slots=True)
class _Turn:
    """The end of the time of one grep, and whether a later one can read further."""

    until: float
    further: bool = False


class _Run:
    """What one grep found so far."""

    def __init__(self, matcher: _Matcher, asked: Asked) -> None:
        self._matcher = matcher
        self._context = asked.context
        self._lines = asked.limit
        self._each = asked.each
        self._chars = REPLY_CHARS
        self.groups: list[tuple[Line, ...]] = []
        self.hits = 0
        self.more = False
        self.full = False

    def look(self, path: Path, pieces: Iterable[_Piece]) -> None:
        """Add the lines of the file at *path* that the reply has room for.

        *pieces* is its text in order.
        """
        holds, shown, taken = False, 0, 0
        group: list[Line] = []
        for piece in pieces:
            text = piece.text
            if self._matcher.misses(text):
                continue
            searched = self._matcher.searched(text)
            at = self._matcher.find(searched, piece.start)
            if not holds and 0 <= at < piece.end:
                holds = True
                self.hits += 1
            number, counted = piece.number, 0
            while (
                0 <= at < piece.end
                and taken != self._each
                and self._lines
                and self._chars > 0
            ):
                start = text.rfind("\n", 0, at) + 1
                number += text.count("\n", counted, start)
                counted = start
                hit = _Hit(number, start, _end_of(text, at), at)
                at = self._matcher.find(searched, hit.end)
                line = self._cut(text[start : hit.end], hit.at - start)
                taken += 1
                # Past the bound of the file, a line that holds the text is context.
                following = -1 if taken == self._each else at
                lines = [
                    *self._before(path, text, hit, shown),
                    Line(path, number, line, True),
                    *self._after(path, text, hit, following),
                ]
                if group and lines[0].number > shown + 1:
                    self.groups.append(tuple(group))
                    group = []
                group += lines
                shown = lines[-1].number
                self._lines -= 1
                self._chars -= sum(len(str(path)) + len(line.text) for line in lines)
            if 0 <= at < piece.end:
                self.more = True
                self.full = self._chars <= 0
                break
        if group:
            self.groups.append(tuple(group))

    def _before(self, path: Path, text: str, hit: _Hit, shown: int) -> list[Line]:
        """Return the context above *hit*, below the line *shown*."""
        lines: list[Line] = []
        end = hit.start - 1
        above = max(shown, hit.number - 1 - self._context)
        for number in range(hit.number - 1, above, -1):
            start = text.rfind("\n", 0, end) + 1
            lines.append(Line(path, number, self._cut(text[start:end]), False))
            end = start - 1
        return lines[::-1]

    def _after(self, path: Path, text: str, hit: _Hit, following: int) -> list[Line]:
        """Return the context below *hit*, above the line that holds *following*."""
        lines: list[Line] = []
        start = hit.end + 1
        for number in range(hit.number + 1, hit.number + 1 + self._context):
            if start >= len(text):
                break
            end = _end_of(text, start)
            if start <= following <= end:
                break
            lines.append(Line(path, number, self._cut(text[start:end]), False))
            start = end + 1
        return lines

    def _cut(self, line: str, at: int = 0) -> str:
        """Return *line*, or the part of a long one around the text at *at*."""
        if len(line) <= LINE_CHARS:
            return line
        start = at - (LINE_CHARS - self._matcher.length) // 2
        start = max(0, min(start, len(line) - LINE_CHARS))
        end = start + LINE_CHARS
        return (
            (CUT if start else "") + line[start:end] + (CUT if end < len(line) else "")
        )


def _end_of(text: str, start: int) -> int:
    """Return where the line of *text* that holds *start* ends."""
    end = text.find("\n", start)
    return len(text) if end < 0 else end

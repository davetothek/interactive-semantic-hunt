"""Implement the index use case — keep the vector store current.

Refresh only what changed. Compare a cheap stamp per file to decide what
to parse, embed only the chunk texts the store has never seen, and drop
files that no longer exist.
"""

import hashlib
import logging
import math
import os
import secrets
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ish.application.attempts import Attempts
from ish.application.division import (
    UNFINISHED,
    IndexLeft,
    division_of,
    reason_to_leave,
)
from ish.application.ports.embedder import Embedder
from ish.application.ports.vector_store import VectorStore
from ish.application.progress import (
    DISCOVER,
    EMBED,
    READ,
    READY,
    WAIT,
    Progress,
    ProgressCallback,
)
from ish.application.scan import Scan
from ish.application.windows import windows
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp

log = logging.getLogger(__name__)


# Store vectors this many at a time, and write the rows of every file
# whose vectors are all stored right after. A first index of a large
# tree runs for hours, and a coarser batch loses more when it is
# stopped: indexing a real project at one document per second wrote
# nothing at all before the first batch of 256 completed. Rows that
# landed only at the end left a reader seeing 0 files for a 2 h 43 m
# run.
EMBED_BATCH = 64

# Parse for at most this many seconds before the run embeds and writes
# the files it parsed. The run also writes them before each file of a
# parser that sets ``slow``. A tree that parses inside the bound runs as
# one parse and one embedding. The progress line then knows the whole
# total and the time left. 10,000 files of a firmware tree parse in
# 14 s. docling reads a PDF at 2 to 3 s a page. A run writes one
# transaction for each file and one for each batch of vectors. Each
# write before the bound or a slow file can add one more, for a partial
# batch of vectors.
PARSE_SECONDS = 30.0

# Hold at most this many characters of parsed text before the run embeds
# and writes them. A parser can read gigabytes in ``PARSE_SECONDS``, and a
# run holds what it parsed until it writes it. The bound counts the text of
# the last file only after its parse.
BATCH_CHARS = 64 * 1024 * 1024

# Report a read step before the next parse after this many seconds without one.
# A program that follows the run takes a long silence for a run that hangs, so
# at most one file, however slow, lies between two steps.
SIGN_SECONDS = 10.0


def embed_text(chunk: Chunk) -> str:
    """Render a chunk as the text to embed.

    Prefix the language, kind, and symbol so the vector carries the
    naming context, not only the body.
    """
    return f"{_heading(chunk)}{chunk.text}"


def window_texts(chunk: Chunk) -> list[str]:
    """Render the windows of a chunk as texts to embed, each under the chunk's heading.

    A window without the heading path of its section would lose what
    the section is about, so each carries the prefix the chunk carries.
    """
    return [f"{_heading(chunk)}{window}" for window in windows(chunk.text)]


def window_digests(chunk: Chunk) -> list[tuple[str, str]]:
    """Return each window of a chunk with the hash its vector is stored under."""
    heading = _heading(chunk)
    return [
        (window, content_hash(f"{heading}{window}")) for window in windows(chunk.text)
    ]


def _heading(chunk: Chunk) -> str:
    """Return the line that names a chunk before its text is embedded."""
    return f"{chunk.language} {chunk.kind} {chunk.symbol}:\n"


def _no_windows(chunk: Chunk) -> bool:
    """Embed no chunk in windows, for a caller that names no kind to window."""
    return False


def _any_path(path: Path) -> bool:
    """Store every file, for a store that holds any path."""
    return True


def content_hash(text: str) -> str:
    """Return a stable identity for embedded text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class IndexStats:
    """Report what one refresh did.

    *left* says why the refresh left the index as it is, or is None.
    """

    files_seen: int = 0
    files_parsed: int = 0
    files_removed: int = 0
    chunks_indexed: int = 0
    vectors_embedded: int = 0
    left: IndexLeft | None = None

    @property
    def changed(self) -> bool:
        """Return True when the refresh altered the store."""
        return bool(self.files_parsed or self.files_removed)


class _Batch:
    """The files a run has parsed and not yet written.

    Hold each text once. The chunks on one line share the text of that
    line, but each has a name of its own, so each has another text to
    embed. Keep the chunk of each hash, and render the text of a hash
    when its vector is due.
    """

    def __init__(self, windowed: Callable[[Chunk], bool]) -> None:
        self.files: dict[Path, list[tuple[Chunk, str]]] = {}
        # The window hashes of each chunk hash. The file of a chunk is
        # written only once its windows are stored too.
        self.windows: dict[str, tuple[str, ...]] = {}
        # The characters that the files hold: each text once, and each name.
        self.chars = 0
        self._windowed = windowed
        # The chunk of each hash, and which of its windows, or None.
        self._origins: dict[str, tuple[Chunk, int | None]] = {}

    @property
    def digests(self) -> Collection[str]:
        """Return the hash of each text that a vector stands for."""
        return self._origins.keys()

    def add(self, path: Path, chunks: Sequence[Chunk]) -> None:
        """Hold *chunks* as the rows of *path*, each with its content hash."""
        entries: list[tuple[Chunk, str]] = []
        for chunk in chunks:
            digest = content_hash(embed_text(chunk))
            self._origins[digest] = (chunk, None)
            entries.append((chunk, digest))
            if self._windowed(chunk):
                hashes = tuple(content_hash(window) for window in window_texts(chunk))
                self._origins.update(
                    (window, (chunk, number)) for number, window in enumerate(hashes)
                )
                if hashes:
                    self.windows[digest] = hashes
        self.files[path] = entries
        shared = {id(chunk.text): len(chunk.text) for chunk in chunks}
        names = sum(len(chunk.symbol or "") for chunk in chunks)
        self.chars += sum(shared.values()) + names

    def text(self, digest: str) -> str:
        """Render the text to embed for *digest*."""
        chunk, window = self._origins[digest]
        return embed_text(chunk) if window is None else window_texts(chunk)[window]

    def needed(self, path: Path) -> list[str]:
        """Return each hash the rows of *path* need: chunks and windows."""
        digests = []
        for _chunk, digest in self.files[path]:
            digests.append(digest)
            digests.extend(self.windows.get(digest, ()))
        return digests


def _folded(stamps: Mapping[str, FileStamp]) -> Mapping[str, FileStamp]:
    """Return *stamps* by path text as the platform compares paths.

    A platform that folds the case of a path gets a copy. Any other keeps
    the mapping it has, so a large index costs nothing here.
    """
    if os.path.normcase("A") == "A":
        return stamps
    return {os.path.normcase(text): stamp for text, stamp in stamps.items()}


class Index:
    """Keep a vector store in step with a directory tree."""

    def __init__(
        self,
        *,
        scan: Scan,
        embedder: Embedder,
        vector_store: VectorStore,
        rebuild: bool = False,
        chunking: str = "",
        extensions: Sequence[str] = (),
        tree: Path | None = None,
        on_a_server: bool = False,
        windowed: Callable[[Chunk], bool] = _no_windows,
        holds: Callable[[Path], bool] = _any_path,
        after_refresh: Callable[[Path, Collection[Path]], None] | None = None,
        attempts: Attempts | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._scanner = scan
        self._embedder = embedder
        self._store = vector_store
        # Read every file again on the first refresh. Vectors stay, keyed
        # by content, so a rebuild costs parsing rather than embedding.
        self._rebuild = rebuild
        # How the parsers divide a file today. A refresh of a store read
        # under another stamp reads every file again, the same way. Empty
        # means the caller does not track it.
        self._chunking = chunking
        # The packages that the settings take parsers from. The stamp names
        # those that this install has.
        self._extensions = extensions
        # The tree that the store describes, when a refresh can name a folder
        # of it, and whether a server holds that tree. A message names both.
        self._tree = tree
        self._on_a_server = on_a_server
        # What the store holds as its stamp while this run reads every file
        # again under a new one. Empty when it does not.
        self._pass = ""
        # Which chunks also get a vector for each window of a few lines.
        # A long section of a document stands for its topic, and a window
        # stands for one of its sentences.
        self._windowed = windowed
        # Which paths the store can hold. The path is the key of a file in
        # the store, and a database holds no name that is not UTF-8.
        self._holds = holds
        # Called after a refresh that changed the store, with the root and
        # every path the store holds. A parser that keeps what it read of
        # a file uses it to forget the files the store let go.
        self._after_refresh = after_refresh
        # Which files to leave, and who wants to know what the run parses.
        self._attempts = attempts or Attempts()
        # Measure how long the run has parsed since it last embedded.
        self._clock = clock
        # The wall clock, for the time of a check that another process reads.
        self._now = now
        # The vectors this run embedded, the texts it had to embed, and
        # the texts it reused, over every batch of files so far.
        self._embedded = self._to_embed = self._reused = 0
        self._report: ProgressCallback = lambda _step: None

    def refresh(
        self,
        root: Path,
        on_progress: ProgressCallback | None = None,
        *,
        wait: bool = False,
    ) -> IndexStats:
        """Bring the store in step with *root* and report what changed.

        Be the one writer of the store from the first read of the stamps
        to the last write. Raise ``StoreBusy``, and change nothing, when
        another writer holds the store. With *wait*, wait for that writer
        and report the wait.

        Report progress as it goes. A first index of a large tree runs
        for minutes, and an interface with nothing to show cannot be
        told apart from one that has hung.

        A rebuild, or a new chunking stamp, reads every file again. Each
        file keeps its rows until its new rows are ready, so a search
        during the pass finds every file, in the old division or the
        new. Record the stamp when the pass reaches its end. Until then
        the store holds a stamp that matches no settings, so a pass that
        stops starts again on the next refresh. A file that nobody
        could read, decode, or parse here does not stop the pass. It
        stays stale on its own, and the next refresh asks about it alone.

        Change nothing in a store that this run must not divide, as
        ``division.reason_to_leave()`` decides. Walk nothing then, and give
        the reason in ``left``.

        Read a file again too when the store has no vector of the model of
        this run for one of its chunks. A change of the model then embeds
        each text once, and the vectors of the other model stay.

        *root* can be a folder of the tree that the store describes. A
        pass under a new stamp then reads the files of the folder, and
        leaves each other stored file stale. The next refresh that
        reaches such a file reads it.

        Drop the files that are gone only after the new rows are written.
        A moved file then stays at its old place until its new place is
        ready, and a refresh that stops leaves a stale entry, not a hole.
        A server can list the new place and not give its text. The old place
        then stays while both have one stamp, so the text is the same.

        Record the time in the store when a pass over the whole tree of the
        store reaches its end. A pass over a folder says nothing about the
        files outside it, so it records none. A pass that could not list the
        tree, or did not get a changed file from a server, records none
        either, as ``Scan.answered`` says.
        """
        report = on_progress or (lambda _step: None)
        with self._store.writing(wait=wait, on_wait=lambda: report(Progress(WAIT))):
            # A refresh of another thread that holds the store reports to
            # its own caller until it ends.
            self._report = report
            stats = self._refresh(root)
            whole = root == (self._tree or root) and self._scanner.answered
            if stats.left is None and whole:
                self._store.record_check(self._now())
            return stats

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _refresh(self, root: Path) -> IndexStats:
        """Do the work of ``refresh()`` while no other writer is in the store."""
        tree = self._tree or root
        why = reason_to_leave(
            self._chunking,
            self._store.chunking(),
            tree,
            extensions=self._extensions,
            asked=self._rebuild,
            on_a_server=self._on_a_server,
        )
        if why:
            return IndexStats(left=IndexLeft(why, tree))
        self._store.renew_words()
        every = self._rechunks(root) or self._rebuild
        self._report(Progress(DISCOVER))
        found = self._scanner.stamps(self._scanner.discover(root))
        stored = self._store.file_stamps()
        # A path is stored as text. Look it up as the platform compares
        # paths, so a root written in another letter case finds its files.
        stamps = _folded(stored)

        # A file whose vectors another model made is unchanged, and yet no
        # search finds it. Read it again, so this run embeds its text.
        lacking = {
            os.path.normcase(text) for text in self._store.paths_without_vectors()
        }
        if lacking and not every:
            log.info("Index: %d files have no vector of the model", len(lacking))

        stale = [
            path
            for path, stamp in found.items()
            if every
            or (key := os.path.normcase(str(path))) in lacking
            or not self._scanner.fresh(stamps.get(key), stamp)
        ]

        # The stored files that this walk did not find: outside *root*, gone,
        # or in a directory that nobody can read now. Keep the text, because
        # the index of a large tree holds many files outside a folder.
        known = {os.path.normcase(str(path)) for path in found}
        absent = [text for text in stored if os.path.normcase(text) not in known]

        log.info("Index: %d files found, %d stale", len(found), len(stale))
        if not stale:
            removed = self._prune(absent, root)
            self._report(Progress(READY, total=len(found)))
            self._finish_pass(absent)
            return self._told(
                root, IndexStats(files_seen=len(found), files_removed=removed)
            )

        parsed, embedded = self._reindex(stale, found)
        # A file with no parse result stays stale on its own and is read
        # on a later refresh. It must not hold the stamp back, or every
        # refresh reads every file again.
        waiting = [path for path in stale if path not in parsed]
        # A file that moves with no new version keeps its stamp. So the stamp of
        # a file that a server listed and did not give names its old place. No
        # other file stays, or one file that always fails would keep each one.
        late = set() if self._scanner.answered else {found[p] for p in waiting}
        moving = {text for text in absent if late and stored[text].unmarked() in late}
        removed = self._prune(absent, root, moving)
        # A waiting file whose stored stamp describes the file as it is now
        # keeps its chunks but not its stamp: under the new stamp it would
        # never be stale again, and its chunks would stay those of the old
        # division. Any other waiting file is stale already. Leave it, so
        # a file of a server keeps the version its chunks were read at.
        held = [
            p
            for p in waiting
            if self._scanner.fresh(stamps.get(os.path.normcase(str(p))), found[p])
        ]
        self._store.forget_stamps(held)
        self._finish_pass(absent)
        return self._told(
            root,
            IndexStats(
                files_seen=len(found),
                files_parsed=len(parsed),
                files_removed=removed,
                chunks_indexed=sum(parsed.values()),
                vectors_embedded=embedded,
            ),
        )

    def _told(self, root: Path, stats: IndexStats) -> IndexStats:
        """Tell ``after_refresh`` of a refresh that changed the store."""
        if self._after_refresh is not None and stats.changed:
            self._after_refresh(
                root, [Path(text) for text in self._store.file_stamps()]
            )
        return stats

    def _rechunks(self, root: Path) -> bool:
        """Return True when the chunking has changed, so every file is read again.

        A cap or a parser that divides files differently leaves the
        stored chunks describing the old division, and staleness is per
        file, so an unchanged file would keep them for ever. Applying the
        size cap of 0.1.0 to an existing index meant `--reindex`, 5,632
        new chunks on one tree. The pass reuses every vector, so it costs
        parsing, which is seconds, and the embedding of new texts only.
        A store with no stamp holds nothing to read again.

        Mark the store before the first row of the pass. A pass that stops
        leaves chunks of both divisions, and a refresh under either stamp
        must then read every file. Keep the mark of another pass under the
        same stamp, so two such passes do not hold each other back.
        """
        self._pass = ""
        if not self._chunking:
            return False
        stored = self._store.chunking()
        if stored == self._chunking:
            return False
        if not stored:
            self._store.set_chunking(self._chunking)
            return False
        log.info(
            "The chunking changed from %s to %s. Reading every file under %s "
            "again. Vectors are reused.",
            stored,
            self._chunking,
            root,
        )
        if division_of(stored) == self._chunking:
            self._pass = stored
        else:
            self._pass = f"{UNFINISHED}:{secrets.token_hex(4)}:{self._chunking}"
            self._store.set_chunking(self._pass)
        return True

    def _finish_pass(self, absent: Collection[str]) -> None:
        """Record that a refresh reached its end, and with it a pass under a new stamp.

        The stamp stands for the whole store. Mark each file of *absent* as
        stale first, because it keeps the chunks of the old division and the
        pass did not read it. A rebuild under the same stamp marks none.

        Record the stamp only while the store holds the mark of this pass. A
        run with other parsers that began a pass since then replaced it.
        """
        self._rebuild = False
        if self._pass:
            self._store.forget_stamps([Path(text) for text in absent])
            self._store.set_chunking(self._chunking, expected=self._pass)

    def _divides(self, stamp: str) -> bool:
        """Return whether *stamp* names the division of this run.

        Another process can change the stamp while this run embeds. The rows
        of this run would then hold the old division under the new stamp, so
        the store leaves each file that it writes after that stale.
        """
        return not self._chunking or division_of(stamp) == self._chunking

    def _prune(
        self, absent: Collection[str], root: Path, moving: Collection[str] = ()
    ) -> int:
        """Drop the files of *absent* that are gone or no longer wanted.

        A file of *moving* is gone from its place, and its new place is not
        ready. Drop it only when it is no longer wanted.

        Never drop a file merely because this scan did not reach it. An
        unreadable directory, a race, or a narrower root all cause
        absence without meaning deletion, and removing on absence alone
        discards an index that is still valid.

        Leave entries for other trees alone, so indexing one subdirectory
        never discards another.
        """
        orphans = [
            path
            for text in absent
            if self._within(path := Path(text), root)
            and not (
                (text in moving or self._scanner.present(path))
                and self._scanner.accepts(path)
            )
        ]
        if orphans:
            log.info("Removing %d files from the index", len(orphans))
            self._store.remove_files(orphans)
        return len(orphans)

    @staticmethod
    def _within(path: Path, root: Path) -> bool:
        """Return True when *path* sits inside the scanned tree."""
        return path == root or root in path.parents

    def _reindex(
        self, stale: Sequence[Path], found: dict[Path, FileStamp]
    ) -> tuple[dict[Path, int], int]:
        """Parse stale files, embed unseen texts, and write the result.

        Return how many chunks each parsed file has, and how many vectors
        the run embedded.

        Before each parse, embed and write the files parsed so far when
        the run has parsed for ``PARSE_SECONDS``, or holds ``BATCH_CHARS``.
        Also write them before the parse of a file whose parser is slow.
        No parse then holds back a file parsed before it. A search finds
        each batch as it lands, a run that stops keeps every batch it
        wrote, and a run holds the text of one batch at a time.

        Stamp a file that yields no chunks, so that a file holding
        nothing to index is read once rather than on every refresh.
        Skip only a file that could not be read, because nothing was
        learned about it and the next run must ask again, a file whose
        parse ended the process before, and a file whose path the store
        cannot hold.
        """
        from ish.application.ports.indexer import Attempt

        parsed: dict[Path, int] = {}
        batch = _Batch(self._windowed)
        self._embedded = self._to_embed = self._reused = 0
        self._scanner.prepare(stale)
        began, told = self._clock(), -math.inf

        for number, path in enumerate(stale, 1):
            now = self._clock()
            due = (
                now - began >= PARSE_SECONDS
                or batch.chars >= BATCH_CHARS
                or self._scanner.slow(path)
            )
            wrote = bool(batch.files) and due
            if wrote:
                self._embed_and_write(batch, found)
                batch = _Batch(self._windowed)
                began = now = self._clock()
            # Report a read step after each write too, so the busy line
            # does not count the next parse as time spent to embed.
            silent = now - told >= SIGN_SECONDS
            if wrote or silent or number % 25 == 0 or number == len(stale):
                self._report(Progress(READ, done=number, total=len(stale)))
                told = now
            if not self._holds(path):
                self._scanner.skip_name(path)
                continue
            attempt = Attempt(path, found[path], self._chunking)
            if attempt in self._attempts.leave:
                log.info("Leave %s: its parse ended the process before", path)
                continue
            self._attempts.tell(attempt)
            chunks = self._scanner.parse_file(path)
            self._attempts.tell(None)
            if chunks is not None:
                batch.add(path, chunks)
                parsed[path] = len(chunks)
                found[path] = self._scanner.parsed_stamp()

        if batch.files:
            self._embed_and_write(batch, found)
        self._scanner.report_unparsed()
        self._scanner.report_refused()
        return parsed, self._embedded

    def _embed_and_write(self, files: _Batch, found: Mapping[Path, FileStamp]) -> None:
        """Embed the texts the store has never seen, and write as it goes.

        Store each batch of vectors as it completes, and write the rows
        of every file whose vectors are all stored right after. A first
        index of a large tree runs for hours. Rows that landed only at
        the end left a reader seeing 0 files and 0 chunks for the whole
        of a 2 h 43 m run, and one failed request discarded every row
        the run had earned. Count the vectors in ``_embedded``, and
        report the counts of every batch of files of the run so far.
        """
        waiting = self._store.missing_vectors(files.digests)
        reused = len(files.digests) - len(waiting)
        self._to_embed += len(waiting)
        self._reused += reused
        if waiting:
            log.info("Embedding %d new chunks (%d reused)", len(waiting), reused)
            self._report(self._embed_step())

        batch: list[str] = []
        unwritten: list[Path] = []
        queued: set[str] = set()

        def embed(digests: list[str]) -> None:
            vectors = self._embedder.embed_documents([files.text(d) for d in digests])
            self._store.add_vectors(dict(zip(digests, vectors, strict=True)))
            waiting.difference_update(digests)
            self._embedded += len(digests)
            if self._to_embed > EMBED_BATCH:
                log.info("  embedded %d of %d", self._embedded, self._to_embed)
            self._report(self._embed_step())

        def write_ready() -> None:
            still: list[Path] = []
            for path in unwritten:
                if any(digest in waiting for digest in files.needed(path)):
                    still.append(path)
                    continue
                entries = files.files[path]
                held = {
                    digest: files.windows[digest]
                    for _chunk, digest in entries
                    if digest in files.windows
                }
                self._store.set_file(path, found[path], entries, held, self._divides)
            unwritten[:] = still

        for path in files.files:
            for digest in files.needed(path):
                if digest in waiting and digest not in queued:
                    queued.add(digest)
                    batch.append(digest)
            unwritten.append(path)
            while len(batch) >= EMBED_BATCH:
                embed(batch[:EMBED_BATCH])
                del batch[:EMBED_BATCH]
                write_ready()
        if batch:
            embed(batch)
        write_ready()

    def _embed_step(self) -> Progress:
        """Return the embedding step, counted over every batch of the run."""
        return Progress(
            EMBED, done=self._embedded, total=self._to_embed, reused=self._reused
        )

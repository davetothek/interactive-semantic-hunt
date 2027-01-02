"""Implement the scan use case — discover files, parse, return chunks."""

import logging
import os
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

from ish.application.files import Confined, Files, FileTooLarge, is_link
from ish.application.globs import SourceGlobs, glob_pattern
from ish.application.ports.parser import (
    MAX_TEXT_BYTES,
    BinaryParser,
    ParseError,
    Parser,
    ParserUnavailable,
    is_binary,
    is_slow,
    one_chunk,
)
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from ish.domain.text import check_encodings, decode, storable

log = logging.getLogger(__name__)


def _compile(patterns: Sequence[str], option: str) -> list[re.Pattern[str]]:
    """Compile path filters, naming the option when one is malformed."""
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error as exc:
            raise ValueError(
                f"The {option!r} option has an invalid regular expression "
                f"{pattern!r}: {exc}"
            ) from exc
    return compiled


# Directories to skip when the caller names none.
DEFAULT_IGNORED_DIRS = frozenset({".git", ".venv", "venv", "__pycache__"})

# The docs of a tree and of its parts, which ``about.Docs`` reads. They describe
# the files and are none of them, so no search finds one.
_ABOUT = ".ish/about"
_DOC_OF_A_TREE = re.compile(r"(?:\A|/)\.ish/about(?:\.md\Z|/)")

# A file of a folder that no pattern names: right in the folder, and one deeper. A
# pattern that takes both takes the folder as a whole.
_ANY_FILE = ("x0x0x", "x0x0x/x0x0x")
# The same with a suffix and with no digit. A pattern that leaves out these too
# leaves out the folder as a whole, and not only each file of one form.
_ANY_FORM = (*_ANY_FILE, "xqxqx.xqx", "xqxqx/xqxqx.xqx")


def _storable_chunk(chunk: Chunk) -> Chunk:
    """Return *chunk* with a text and a symbol that UTF-8 can hold."""
    text = storable(chunk.text)
    symbol = None if chunk.symbol is None else storable(chunk.symbol)
    if text is chunk.text and symbol is chunk.symbol:
        return chunk
    return replace(chunk, text=text, symbol=symbol)


def _is(test: Callable[[], bool]) -> bool:
    """Return the answer of a type test of a listing entry, False when it fails.

    The test follows a link. A link that leads nowhere, or into a
    directory that nobody can search, is neither a directory nor a file.
    """
    try:
        return test()
    except OSError:
        return False


def _by_name(entry: os.DirEntry[str]) -> str:
    """Return the sort key of *entry*: its name, as the platform compares paths."""
    return os.path.normcase(entry.name)


class Scan:
    """Orchestrate file discovery and parsing for a directory tree.

    Accept parsers through the constructor and route each discovered
    file to the parser that claims its suffix. Call ``run()`` with a
    root path to get back every chunk found under that path.
    """

    def __init__(
        self,
        *,
        parsers: Sequence[Parser],
        ignored_dirs: Sequence[str] = (),
        include: Sequence[str] = (),
        exclude: Sequence[str] = (),
        ignored_by: Callable[[Path], bool] | None = None,
        empty_dir: Callable[[Path], bool] | None = None,
        unignore: Sequence[str] = (),
        grepable: Sequence[str] = (),
        root: Path | None = None,
        anchor: Path | None = None,
        encodings: Sequence[str] = (),
        files: Files | None = None,
        sources: Sequence[SourceGlobs] = (),
        includes: Confined | None = None,
    ) -> None:
        # Where each file is read from: the disk, or the source a tree
        # comes from.
        self._files = files or Files()
        # What the parsers read an included file through. It keeps each
        # file it refused, which a run counts at its end.
        self._includes = includes
        # The encodings to try for a file that is not UTF-8. Check the
        # names here, so a misspelled one stops the run before the walk.
        check_encodings(encodings)
        self._encodings = tuple(encodings)
        # The tree an include pattern is anchored at. Without one, a
        # pattern is matched against the whole path.
        self._root = root
        # The top of the checkout the tree belongs to. An exclude
        # pattern and an ignored name are judged from there, so a tree
        # is never rejected for where it sits. Without one, the whole
        # path is judged.
        self._anchor = anchor
        # The anchor as a path text starts the text of a path inside it.
        # A text is compared as the platform compares a path.
        self._anchor_folded = (
            None if anchor is None else os.path.normcase(anchor.as_posix())
        )
        self._anchor_prefix = (
            None
            if anchor is None
            else os.path.normcase(anchor.as_posix().rstrip("/") + "/")
        )
        self._ignored_dirs = frozenset(ignored_dirs) or DEFAULT_IGNORED_DIRS
        # The names that one segment of a path can carry. A path that
        # starts at the root also has the root as its first part, which
        # only the name "/" can match.
        self._ignored_names = self._ignored_dirs - {"", ".", "/"}
        self._ignores_root = "/" in self._ignored_dirs
        self._include = _compile(include, "include")
        self._exclude = _compile(exclude, "exclude")
        # The globs of each source, innermost root first, matched from the
        # root of the source that holds a path. A scan of a folder above
        # several sources applies each one to its own files. The include
        # globs of a source replace the include patterns for its files,
        # and its exclude globs add to the exclude patterns.
        self._sources = [
            (
                source.root,
                [glob_pattern(glob, "source_include") for glob in source.include],
                [glob_pattern(glob, "source_exclude") for glob in source.exclude],
            )
            for source in sorted(sources, key=lambda found: -len(found.root.parts))
        ]
        # Paths that join the index although the version control system
        # ignores them. One ignored tree, such as a checkout of another
        # system, is the usual case, and turning the whole predicate
        # off for it exposed 1.9 GB of build output and caches.
        self._unignore = _compile(unignore, "unignore")
        # Paths that stay out of the index for a model to grep. They are
        # judged as an exclude pattern is. The walk reports each one that
        # an ignored name or an exclude pattern also covers.
        self._grepable = _compile(grepable, "grepable")
        self._hidden: dict[str, tuple[str, str]] = {}
        # The tree that ``discover()`` walked last, and the stamp of the
        # file that ``parse_file()`` read last.
        self._walked: Path | None = None
        self._stamp = FileStamp(0, 0)
        # Whether the tree gave what this run asked it for.
        self._answered = True
        # A predicate supplied by the caller, so the application never
        # learns how a version control system is asked.
        self._ignored_by = ignored_by
        # Whether the same system shows no file below a directory. An
        # ignored file stays out of the index only without ``unignore``.
        # The walk reports a grepable entry that an ignored name hides, so
        # with ``grepable`` it must reach each directory that could do so.
        # A walk for a grep reports none, so it asks the predicate too.
        self._shows_none = None if unignore else empty_dir
        self._empty_dir = None if grepable else self._shows_none
        self._unreadable: list[Path] = []
        self._unparsed: list[Path] = []
        self._unnamed: list[Path] = []
        self._unlisted: list[Path] = []
        self._by_suffix: dict[str, Parser] = {}
        self._suffixes: tuple[str, ...] = ()
        for parser in parsers:
            for suffix in parser.suffixes:
                owner = self._by_suffix.get(suffix)
                if owner is not None:
                    raise ValueError(
                        f"The {owner.language!r} and {parser.language!r} parsers "
                        f"both claim {suffix!r}. Set the 'languages' option to "
                        f"enable only one of them."
                    )
                self._by_suffix[suffix] = parser
        # A file whose name ends with none of these has no parser.
        self._suffixes = tuple(self._by_suffix)

    def run(
        self, root: Path, *, wanted: Callable[[Path], bool] | None = None
    ) -> Sequence[Chunk]:
        """Discover parseable files under *root*, parse each, return all chunks.

        With *wanted*, parse only the files that it takes.
        Report per-file read and parse errors to stderr and continue with
        the next file.
        """
        chunks: list[Chunk] = []
        self._unreadable, self._unparsed = [], []
        files = self.discover(root)
        if wanted is not None:
            files = [path for path in files if wanted(path)]
        log.info("Found %d source files to scan under %s", len(files), root)

        for source_file in files:
            parsed = self.parse_file(source_file)
            if parsed is not None:
                chunks.extend(parsed)

        self._report_skipped()
        self.report_refused()
        log.info("Scan complete: extracted %d chunks", len(chunks))
        return chunks

    @property
    def answered(self) -> bool:
        """Return True when the tree gave what the run asked for since ``discover()``.

        Return False when nobody can list the root of a tree on the disk, or
        when a server listed a file and then did not give it. A folder or a
        file of the disk that this user cannot read does not count, because it
        can stay so for ever.
        """
        return self._answered

    def _report_skipped(self) -> None:
        """Say how many files were skipped, not which ones."""
        self._report_count("could not be read", self._unreadable)
        self.report_unparsed()

    def skip_name(self, path: Path) -> None:
        """Count *path* as a file whose name an index on disk cannot hold."""
        self._unnamed.append(path)
        log.info("Cannot index %s: its name is not valid UTF-8", ascii(str(path)))

    def report_unparsed(self) -> None:
        """Say how many files the run left out, and start the count again.

        Count apart the files that did not parse, and those with a name
        that the index cannot hold, because the cure differs.

        Call it once at the end of a run. A file that nobody could read
        is not in the count, because the next run asks about it again and
        would say so on each query.
        """
        self._report_count("could not be parsed", self._unparsed)
        self._report_count("have a name that is not valid UTF-8", self._unnamed)
        self._unparsed, self._unnamed = [], []

    @staticmethod
    def _report_count(label: str, paths: Sequence[Path]) -> None:
        """Warn with the count of *paths*, unless there are none.

        A tree of headers holds many files that declare nothing, and one
        line each buries everything else the run has to say. Keep the
        count where it will be read and the names behind -v.
        """
        if paths:
            log.warning(
                "%d file(s) %s and were skipped. Run with -v to name them.",
                len(paths),
                label,
            )

    def report_refused(self) -> None:
        """Say how many includes lead out of the tree, and name the setting.

        Call it once at the end of a run, because each document of a tree
        can include one shared file. Name the files at INFO, and start
        the count again.
        """
        if self._includes is None or not self._includes.refused:
            return
        refused = sorted(self._includes.refused)
        self._includes.refused.clear()
        for path in refused:
            log.info("The include of %s stays as written", path)
        log.warning(
            "%d included path(s) lead out of the tree, so each include stays "
            "as written. If the file exists, add its folder to the 'sources' "
            "option, and the next refresh reads it. Run with -v to name them.",
            len(refused),
        )

    def accepts(self, path: Path) -> bool:
        """Return True when this scan would index *path*.

        Answer without touching the filesystem, so a caller can ask
        about a file it cannot currently read. Index pruning asks this
        question, so every rule that decides what to index belongs here
        and nowhere else.
        """
        if path.suffix not in self._by_suffix:
            return False
        return not self._leaves_out(path) and self._joins(path)

    def is_grepable(self, path: Path) -> bool:
        """Return True when a grepable entry alone keeps *path* out of the index.

        Each other rule must take the file: the ignored names, ``include`` and
        ``exclude``, the globs of a source, and what git ignores. So a file that
        one of them leaves out stays unread. Take every suffix, because the
        operator named the files for a model to grep and not for a parser.
        """
        judged = self._judged(path)
        return (
            any(p.search(judged) for p in self._grepable)
            and not self._hides(path, judged)
            and self._joins(path)
        )

    def _joins(self, path: Path) -> bool:
        """Return True when an include takes *path* and git does not keep it out."""
        if not self._includes_path(path):
            return False
        if self._ignored_by is None or not self._ignored_by(path):
            return True
        return self._unignores(path)

    def takes(self, top: Path, folder: Path) -> bool:
        """Return True when a walk of *top* takes *folder* as a whole.

        *folder* is the top of another repository inside *top*, such as a
        submodule. Answer from the options alone, without touching the
        filesystem, so the answer holds before the first walk too.

        The walk must enter *folder*, and the ``include`` patterns must take each
        file of it. With git, the ``unignore`` patterns must take each file too,
        because git lists none of another repository, or only the few that the
        repository of *top* tracks there. A pattern of ``exclude`` or
        ``grepable`` that leaves out a part of the folder changes nothing.
        """
        inside = folder.relative_to(top).parts
        way = [top.joinpath(*inside[: end + 1]) for end in range(len(inside))]
        if any(self._excluding(part) or self._is_grepable_dir(part) for part in way):
            return False
        if all(self._leaves_out(folder / name) for name in _ANY_FORM):
            return False
        files = [folder / name for name in _ANY_FILE]
        if not all(map(self._includes_path, files)):
            return False
        return self._ignored_by is None or all(map(self._unignores, files))

    def _leaves_out(self, path: Path) -> bool:
        """Return True when a name or a pattern keeps *path* out of the index."""
        judged = self._judged(path)
        return self._hides(path, judged) or any(
            p.search(judged) for p in self._grepable
        )

    def _hides(self, path: Path, judged: str) -> bool:
        """Return True when a name or a pattern keeps *path* from the index and a grep.

        *judged* is the path as ``_judged()`` gives it.
        """
        if self._ignores_name(judged):
            return True
        if _ABOUT in judged and _DOC_OF_A_TREE.search(judged):
            return True
        held = self._source_of(path)
        if held is not None and any(p.fullmatch(held[0]) for p in held[2]):
            return True
        # Search the path from the top of the checkout, written with a
        # leading slash, so "/vendor/" matches at any depth and
        # "^/vendor/" at the top.
        return any(p.search(judged) for p in self._exclude)

    def _includes_path(self, path: Path) -> bool:
        """Return True when an include takes *path*, or when none applies to it.

        An include pattern is anchored at the root of the tree. One firmware
        tree kept fourteen worktrees, each holding a copy of the directory the
        pattern named, and a pattern that matched at any depth admitted 168,763
        files for a corpus of a tenth that.
        """
        held = self._source_of(path)
        if held is not None and held[1]:
            return any(p.fullmatch(held[0]) for p in held[1])
        if not self._include:
            return True
        inside = self._relative(path)
        return any(p.match(inside) for p in self._include)

    def _unignores(self, path: Path) -> bool:
        """Return True when *path* joins the index although git ignores it."""
        if not self._unignore:
            return False
        inside = self._relative(path)
        return any(p.match(inside) for p in self._unignore)

    def _source_of(
        self, path: Path
    ) -> tuple[str, list[re.Pattern[str]], list[re.Pattern[str]]] | None:
        """Return *path* from the innermost source that holds it, and its globs.

        Write the path from the root of that source. Return None for a
        path in no source with globs.
        """
        for root, include, exclude in self._sources:
            if root in path.parents:
                return path.relative_to(root).as_posix(), include, exclude
        return None

    def _relative(self, path: Path) -> str:
        """Return *path* written from the root of the tree, POSIX style.

        Return the whole path when no root is known or the path lies
        outside it. The root itself, scanned as a single file, is named
        by its own name.
        """
        if self._root is None:
            return path.as_posix()
        try:
            inside = path.relative_to(self._root)
        except ValueError:
            return path.as_posix()
        return path.name if inside == Path() else inside.as_posix()

    def _judged(self, path: Path) -> str:
        """Return *path* as an exclude pattern or an ignored name sees it.

        Write it from the top of the checkout, with a leading slash. A
        worktree lives under .claude/worktrees/, and the configuration
        that keeps .claude out of the main index serves the worktree
        too. Its own files must still be indexed, so nothing above the
        checkout is seen. Outside a checkout, the whole path is.
        """
        text = path.as_posix()
        if self._anchor_prefix is None:
            return text
        folded = os.path.normcase(text)
        if len(folded) != len(text):
            # A fold that changes the length of the text gives no place to
            # cut the text at, so ask the paths.
            try:
                return "/" + path.relative_to(cast(Path, self._anchor)).as_posix()
            except ValueError:
                return text
        if folded.startswith(self._anchor_prefix):
            return "/" + text[len(self._anchor_prefix) :]
        if folded == self._anchor_folded:
            return "/."
        return text

    def _ignores_name(self, judged: str) -> bool:
        """Return True when a segment of *judged* is an ignored name.

        Split the text and build no path, because the scan asks
        this about every file. A drive or a share of a whole path is not
        a segment, as it is not a segment of a path.
        """
        if self._ignores_root and judged.startswith("/"):
            return True
        _drive, rest = os.path.splitdrive(judged)
        return not self._ignored_names.isdisjoint(rest.split("/"))

    def parse_file(self, path: Path) -> Sequence[Chunk] | None:
        """Read and parse one discovered file.

        Return no chunks when the file was read but holds nothing this
        parser can use, and None when the file could not be read at
        all. The two answers differ for the index: a file that yields
        nothing is described by that answer and is stamped, while a
        file nobody could read is unknown and is asked about again. A
        parser that cannot run here now leaves the file unknown too, and
        so does a machine that is short of memory. Report the reason for
        either, and continue. Any other error of a parser counts as a file
        that does not parse, so one file never stops the run.
        """
        log.debug("Parsing %s", path)
        parser = self._by_suffix[path.suffix]
        binary = is_binary(parser)
        if self._includes is not None:
            self._includes.left = False
        try:
            raw, self._stamp = self._files.read_stamped(
                path,
                self._walked or path.parent,
                None if binary else MAX_TEXT_BYTES,
            )
            source = "" if binary else decode(raw, self._encodings)
        except FileTooLarge as exc:
            self._stamp = exc.stamp
            return self._too_large(path, parser, exc)
        except (OSError, UnicodeDecodeError) as exc:
            # A server can also say that a file it listed is not there.
            if isinstance(exc, OSError) and self._files.mount_of(path) is not None:
                self._answered = False
            self._unreadable.append(path)
            log.info("Cannot read %s: %s", path, exc)
            return None
        except MemoryError:
            return self._short_of_memory(path)

        try:
            if binary:
                chunks = cast(BinaryParser, parser).parse_bytes(path, raw)
            else:
                chunks = parser.parse(path, source)
            return [_storable_chunk(chunk) for chunk in chunks]
        except ParseError as exc:
            self._unparsed.append(path)
            log.info("Cannot parse %s: %s", path, exc)
            return ()
        except ParserUnavailable as exc:
            self._unreadable.append(path)
            log.info("Cannot parse %s now: %s", path, exc)
            return None
        except OSError as exc:
            # The parser reads a part of its own, such as the output of a
            # child process, and that failed. It says nothing about the
            # file, so the index keeps the chunks it has.
            self._unreadable.append(path)
            log.info("Cannot parse %s now: %s: %s", path, type(exc).__name__, exc)
            return None
        except MemoryError:
            return self._short_of_memory(path)
        except Exception as exc:  # noqa: BLE001 - one file never stops the run
            # A hostile file, or a defect of a parser or of a plugin, can
            # raise any error, a RecursionError included. The same bytes
            # give the same error, so the file is stamped.
            self._unparsed.append(path)
            log.info("Cannot parse %s: %s: %s", path, type(exc).__name__, exc)
            log.debug("The parser of %s raised", path, exc_info=True)
            return ()

    def _short_of_memory(self, path: Path) -> None:
        """Count *path* as a file that nobody could read now.

        Another program can hold the memory, so the error says nothing
        about the file. The index keeps the chunks it has and asks again.
        """
        self._unreadable.append(path)
        log.info("Cannot parse %s now: the machine is short of memory", path)

    def _too_large(
        self, path: Path, parser: Parser, large: FileTooLarge
    ) -> Sequence[Chunk]:
        """Return the one chunk of a file that is too large to read, or none.

        The chunk holds the start of the text under the name of the file,
        so a search still finds it. A file that is not text has none. The
        file was judged by its size, so the caller stamps it.
        """
        head = self._head(large.head)
        chunk = None if head is None else one_chunk(parser, path, head)
        if chunk is None:
            log.warning("%s is not indexed. %s.", path, large)
            return ()
        log.warning("%s is indexed as one chunk. %s.", path, large)
        return [_storable_chunk(chunk)]

    def _head(self, raw: bytes) -> str | None:
        """Return the text of *raw*, the start of a file, or None.

        The cut can divide a character, of at most four bytes. Try UTF-8
        with each cut first, because an encoding of one byte a character
        reads any bytes.
        """
        for encodings in ((), self._encodings):
            for cut in range(4):
                try:
                    return decode(raw[: len(raw) - cut], encodings)
                except UnicodeDecodeError:
                    continue
        return None

    def parsed_stamp(self) -> FileStamp:
        """Return the stamp to store for the file parsed last.

        It is the stamp of the file that the parse read, because a link
        can replace a file after ``stamps()`` asked about it. The text of
        a file whose include leads out of the tree depends on the
        ``sources`` option. Add the mark of what the include could read,
        so a change of that option makes this file stale and no other
        file.
        """
        if self._includes is None or not self._includes.left:
            return self._stamp
        return self._stamp.marked(self._includes.mark)

    def fresh(self, stored: FileStamp | None, stamp: FileStamp) -> bool:
        """Return True when *stored* describes a file whose stamp is *stamp* now.

        A stored stamp with a mark is fresh while the mark is the mark of
        this run.
        """
        if stored == stamp:
            return True
        return self._includes is not None and stored == stamp.marked(
            self._includes.mark
        )

    def slow(self, path: Path) -> bool:
        """Return True when a parse of *path* can take many seconds.

        Ask the parser that claims the suffix of *path*.
        """
        return is_slow(self._by_suffix[path.suffix])

    def discover(self, root: Path) -> list[Path]:
        """Recursively find parseable files, skipping ignored directories.

        Return the discovered paths sorted, so results stay stable. List
        a tree that comes from a source, and walk any other tree.
        """
        self._walked, self._answered = root, True
        self._hidden = {}
        found = self._found(root, grepable=False)
        self._report_hidden()
        return found

    def grepable_files(self, root: Path) -> list[Path]:
        """Return the files under *root* that ``is_grepable()`` takes, sorted.

        Find them as ``discover()`` does, but enter a directory that a grepable
        entry names. Warn of nothing, because an index run does. ``unlisted`` then
        gives each directory that can hold more of them.
        """
        return self._found(root, grepable=True)

    @property
    def unlisted(self) -> Sequence[Path]:
        """Return each directory that the last walk of the disk could not list."""
        return self._unlisted

    def _found(self, root: Path, *, grepable: bool) -> list[Path]:
        """Return each file to index under *root*, or each *grepable* one, sorted.

        List a tree that comes from a source, and walk any other tree.
        """
        takes = self.is_grepable if grepable else self.accepts
        mount = self._files.mount_of(root)
        if mount is not None:
            listed = self._files.listing(mount)
            return sorted(
                path
                for path in listed
                if (path == root or root in path.parents) and takes(path)
            )
        if root.is_file():
            return [root] if takes(root) else []

        result: list[Path] = []
        if grepable:
            self._walk(root, result, grepable=True)
        else:
            self._walk(root, result)
        result.sort()
        return result

    def stamps(self, paths: Sequence[Path]) -> dict[Path, FileStamp]:
        """Return the stamp of each of *paths*. Leave out a file that vanished."""
        stamps: dict[Path, FileStamp] = {}
        for path in paths:
            try:
                stamps[path] = self._files.stamp(path)
            except OSError as exc:
                log.warning("Cannot stat %s: %s", path, exc)
        return stamps

    def present(self, path: Path) -> bool:
        """Return True unless *path* is known to be gone.

        A permission error, or a source that is down, means "cannot
        tell" and keeps the file.
        """
        return self._files.exists(path)

    def prepare(self, paths: Sequence[Path]) -> None:
        """Note the files the next calls of ``parse_file()`` read, in order."""
        self._files.prepare(paths)

    def _walk(
        self, directory: Path, result: list[Path], *, grepable: bool = False
    ) -> None:
        """Add each accepted file below *directory*, depth first, each level sorted.

        With *grepable*, add each grepable file, which can have any suffix.

        Keep the rest of each open directory in a list, so the depth of a
        tree is not bound by the call stack. Take the type of an entry
        from the listing, and build a ``Path`` only for a directory that
        the walk may enter and for a file that a parser may claim.
        """
        takes = self.is_grepable if grepable else self.accepts
        enters = self._enters_for_a_grep if grepable else self._enters
        suffixes = ("",) if grepable else self._suffixes
        top = self._entries_of(directory)
        self._answered = top is not None
        self._unlisted = [] if self._answered else [directory]
        open_dirs = [(directory, top or iter(()))]
        while open_dirs:
            here, entries = open_dirs[-1]
            for entry in entries:
                if _is(entry.is_dir):
                    found = here / entry.name
                    if enters(found):
                        below = self._entries_of(found)
                        if below is None:
                            self._unlisted.append(found)
                        open_dirs.append((found, below or iter(())))
                        break
                elif entry.name.endswith(suffixes) and _is(entry.is_file):
                    found = here / entry.name
                    if takes(found):
                        result.append(found)
            else:
                open_dirs.pop()

    @staticmethod
    def _entries_of(directory: Path) -> Iterator[os.DirEntry[str]] | None:
        """Return the sorted entries of *directory*, or None if nobody can list it.

        Sort by name, which is the order of the paths of one directory.
        A listing of a directory that nobody can search names its entries
        but gives no type for any of them, so nobody can list that one either.
        """
        try:
            if not os.access(directory, os.X_OK):
                return None
            with os.scandir(directory) as listing:
                return iter(sorted(listing, key=_by_name))
        except OSError:
            return None

    def _enters(self, directory: Path) -> bool:
        """Return True unless an ignored name or a pattern prunes *directory*.

        Skip a link to a directory, a junction of Windows included, to
        prevent cycles and duplicate files. Ask the path as the walk enters
        it, because a directory can become a link after its parent was
        listed.
        """
        if is_link(directory):
            log.debug("Skip linked directory %s", directory)
        elif directory.name in self._ignored_dirs:
            self._note_hidden(directory, "ignore", directory.name)
        elif pattern := self._excluding(directory):
            self._note_hidden(directory, "exclude", pattern)
        elif self._is_grepable_dir(directory):
            log.debug("Skip grepable directory %s", directory)
        elif self._empty_dir is not None and self._empty_dir(directory):
            log.debug("Skip directory %s: its files are all ignored", directory)
        else:
            return True
        return False

    def _enters_for_a_grep(self, directory: Path) -> bool:
        """Return True unless a rule other than ``grepable`` prunes *directory*."""
        return not (
            is_link(directory)
            or directory.name in self._ignored_dirs
            or self._excluding(directory)
            or (self._shows_none is not None and self._shows_none(directory))
        )

    def _excluding(self, directory: Path) -> str:
        """Return the exclude pattern that rejects the whole directory, or "".

        Test the path with a trailing slash, the way it opens every path
        beneath it. A walk that visited what it was going to throw away
        cost 5.5 times the query: 589,968 files, 272,364 of them under
        one excluded directory.
        """
        text = self._judged(directory) + "/"
        for p in self._exclude:
            if p.search(text):
                log.debug("Skip excluded directory %s", directory)
                return p.pattern
        return ""

    def _is_grepable_dir(self, directory: Path) -> bool:
        """Return True when a grepable entry names the whole directory."""
        text = self._judged(directory) + "/"
        return any(p.search(text) for p in self._grepable)

    def _note_hidden(self, directory: Path, option: str, value: str) -> None:
        """Keep each grepable entry that *option* hides at *directory*.

        Only a pattern that names the directory itself is seen. A pattern
        for files deeper in it is not, because the walk stops here.
        """
        text = self._judged(directory) + "/"
        for p in self._grepable:
            if p.search(text):
                self._hidden.setdefault(p.pattern, (option, value))

    def _report_hidden(self) -> None:
        """Warn once for each grepable entry that an ignore or exclude hides.

        A grepable entry keeps its files out of the index by itself. An
        ignore or exclude entry that also covers them is not necessary,
        and a grep that obeys the filters of ish cannot reach them.
        """
        for pattern, (option, value) in self._hidden.items():
            log.warning(
                "The %r option entry %r hides the grepable path %r. "
                "Remove it from %r. A grepable path stays out of the index "
                "without it.",
                option,
                value,
                pattern,
                option,
            )

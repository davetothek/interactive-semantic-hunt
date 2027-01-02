"""Search for the words of the documents beside the words that a person uses.

A wordbook is a text file, ``.ish/words.txt`` of a tree or ``words.txt`` beside the
config file of the user. Each line holds words that mean the same:

    leak = seal failure

A search for one also looks for the others. ish reads the book and no model does,
so a book costs an agent no token, however long it is.

A query with no word of the book is searched as it is. Otherwise ``Wordbook.widened()``
puts the other words beside the one it holds, and the search takes that text. A bad
line can move a good result down, so ish adds no line by itself, and each front end
shows what ``said()`` tells.
"""

import logging
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from ish.application.beneath import open_beneath, open_regular, real_path
from ish.domain.words import nfc

log = logging.getLogger(__name__)

FILE_NAME = "words.txt"
JOINS = "="

# The bounds of one book. A person writes it, and a client sends a part of one.
MAX_BOOK_BYTES = 256 * 1024
MAX_GROUPS = 2_000
MAX_WORDS = 8
MAX_WORD_CHARS = 80
# How many groups widen one query. Each one takes it further from what was asked.
MAX_USED = 4
# A longer query is a pasted text, and holds the words of its subject already.
MAX_WIDENED_CHARS = 1_000

_TOKEN = re.compile(r"\w+|[^\w\s]")

_ROUND = str.maketrans("[]", "()")

HEAD = (
    "# Words that mean the same, one group on each line.\n"
    "# A search for one also looks for the others.\n"
)


class WordbookError(ValueError):
    """Words that a book cannot hold, or a book that cannot be read."""


@dataclass(frozen=True, slots=True)
class _Entry:
    """One word of a book, and the number of its group."""

    group: int
    word: str


def _tokens(text: str) -> list[re.Match[str]]:
    return list(_TOKEN.finditer(text))


@dataclass(frozen=True)
class Wordbook:
    """Groups of words that mean the same."""

    groups: tuple[tuple[str, ...], ...] = ()
    # The entries by their tokens, and the lengths to try after a first token.
    _by_tokens: Mapping[tuple[str, ...], Sequence[_Entry]] = field(
        init=False, repr=False, compare=False
    )
    _sizes: Mapping[str, Sequence[int]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Find a word by its tokens in one lookup, so a long book is no slow query."""
        entries: dict[tuple[str, ...], list[_Entry]] = {}
        sizes: dict[str, set[int]] = {}
        for number, group in enumerate(self.groups):
            for word in group:
                tokens = tuple(found[0].casefold() for found in _tokens(word))
                entries.setdefault(tokens, []).append(_Entry(number, word))
                sizes.setdefault(tokens[0], set()).add(len(tokens))
        longest = {start: sorted(held, reverse=True) for start, held in sizes.items()}
        object.__setattr__(self, "_by_tokens", entries)
        object.__setattr__(self, "_sizes", longest)

    def __bool__(self) -> bool:
        return bool(self.groups)

    def joined(self, other: "Wordbook") -> "Wordbook":
        """Return the groups of this book, then those of *other*, each once."""
        return Wordbook(tuple(dict.fromkeys((*self.groups, *other.groups))))

    def _used(self, query: str) -> dict[int, tuple[int, list[str]]]:
        """Return each group that *query* names: where to add, and the words to add.

        Take the longest word at each place, so "pump house" is no "pump". A word in
        capitals, such as ``RPM``, matches capitals alone. Two books can hold one
        group in another order, so add each word once.
        """
        if not self.groups or len(query) > MAX_WIDENED_CHARS:
            return {}
        held = _tokens(nfc(query))
        folded = [found[0].casefold() for found in held]
        ends: dict[int, int] = {}
        named: dict[int, set[str]] = {}
        at = 0
        while at < len(held):
            step = 1
            for size in self._sizes.get(folded[at], ()):
                if at + size > len(held):
                    continue
                capitals = all(t[0] == t[0].upper() for t in held[at : at + size])
                found = [
                    entry
                    for entry in self._by_tokens.get(tuple(folded[at : at + size]), ())
                    if capitals or not entry.word.isupper()
                ]
                if found:
                    step = size
                    for entry in found:
                        ends.setdefault(entry.group, held[at + size - 1].end())
                        named.setdefault(entry.group, set()).add(entry.word)
                    break
            at += step
        used: dict[int, tuple[int, list[str]]] = {}
        known = _folded(word for words in named.values() for word in words)
        for group, end in ends.items():
            more = [word for word in self.groups[group] if word.casefold() not in known]
            if more and len(used) < MAX_USED:
                used[group] = (end, more)
                known |= _folded(more)
        return used

    def also(self, query: str) -> tuple[str, ...]:
        """Return the words that a search of *query* also looks for, each once."""
        used = self._used(query).values()
        return tuple(dict.fromkeys(word for _end, more in used for word in more))

    def part_for(self, query: str) -> "Wordbook":
        """Return the groups that *query* names, which is all that a server needs."""
        return Wordbook(tuple(self.groups[group] for group in self._used(query)))

    def widened(self, query: str) -> str:
        """Return *query* with the other words of each group beside the one it holds.

        Return an empty text when it holds no word of the book.
        """
        used = self._used(query)
        if not used:
            return ""
        text = nfc(query)
        for end, more in sorted(used.values(), reverse=True):
            text = f"{text[:end]} ({', '.join(more)}){text[end:]}"
        return text

    @cached_property
    def lines(self) -> tuple[str, ...]:
        """Each group as a line of a book."""
        return tuple(line_of(group) for group in self.groups)

    def holding(self, words: Iterable[str]) -> tuple[tuple[str, ...], ...]:
        """Return each group with a word that holds one of *words*, in any case."""
        wanted = [nfc(word).strip().casefold() for word in words]
        return tuple(
            group
            for group in self.groups
            if any(w in word.casefold() for w in wanted if w for word in group)
        )


NO_WORDS = Wordbook()


def line_of(group: Sequence[str]) -> str:
    """Return *group* as a line of a book."""
    return f" {JOINS} ".join(group)


def group_of(words: Iterable[str]) -> tuple[str, ...]:
    """Return *words* as a group of a book, each once.

    Raise ``WordbookError`` when they are no group.
    """
    shown = (" ".join(nfc(word).split()) for word in words)
    group = tuple({word.casefold(): word for word in shown if word}.values())
    if len(group) < 2:
        raise WordbookError("A group needs two words that differ.")
    if len(group) > MAX_WORDS:
        raise WordbookError(f"A group holds at most {MAX_WORDS} words.")
    for word in group:
        if len(word) > MAX_WORD_CHARS:
            raise WordbookError(f"A word has at most {MAX_WORD_CHARS} characters.")
        if JOINS in word or word.startswith("#") or not word.isprintable():
            raise WordbookError(f"A word cannot hold {JOINS!r} or start with '#'.")
    return group


def parse(text: str) -> tuple[Wordbook, list[int]]:
    """Return the book that *text* writes, and the number of each line that is no group.

    A line that starts with ``#`` is a comment.
    """
    groups: dict[tuple[str, ...], None] = {}
    bad: list[int] = []
    for number, line in enumerate(text.split("\n"), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            group = group_of(line.split(JOINS))
        except WordbookError:
            bad.append(number)
            continue
        if len(groups) == MAX_GROUPS:
            bad.append(number)
            break
        groups[group] = None
    return Wordbook(tuple(groups)), bad


def _group_in(line: str) -> tuple[str, ...]:
    """Return the group that *line* writes, or an empty one for any other line."""
    return next(iter(parse(line)[0].groups), ())


def _folded(words: Iterable[str]) -> set[str]:
    return {word.casefold() for word in words}


def added(text: str, words: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    """Return *text*, a book, with *words* as one group, and the group it then holds.

    Add to the first group that holds one of *words*, and keep each other line as a
    person wrote it.
    """
    group = group_of(words)
    lines = (text or HEAD).rstrip("\n").split("\n")
    for at, line in enumerate(lines):
        held = _group_in(line)
        if _folded(held) & _folded(group):
            # The words of the file come last, so each keeps the case it has there.
            case = {word.casefold(): word for word in (*group, *held)}
            keys = dict.fromkeys(word.casefold() for word in (*held, *group))
            group = group_of(case[key] for key in keys)
            lines[at] = line_of(group)
            break
    else:
        lines.append(line_of(group))
    return "\n".join(lines) + "\n", group


def removed(text: str, words: Sequence[str]) -> tuple[str, list[str]]:
    """Return *text*, a book, without *words*, and each word that it held.

    A group with one word left says nothing, so its line goes too.
    """
    gone = _folded(" ".join(nfc(word).split()) for word in words)
    lines: list[str] = []
    found: list[str] = []
    for line in text.split("\n"):
        held = _group_in(line)
        left = [word for word in held if word.casefold() not in gone]
        if len(left) == len(held):
            lines.append(line)
            continue
        found += [word for word in held if word.casefold() in gone]
        if len(left) > 1:
            lines.append(line_of(left))
    return "\n".join(lines), found


@dataclass(frozen=True, slots=True)
class BookFile:
    """Where a wordbook is, or can be."""

    path: Path
    # The tree that holds the book, or None for the book of the user.
    tree: Path | None = None

    def real(self) -> Path:
        """Return the file to read and to write, with no link in its path.

        A person can keep their own book behind a link. Another person can have
        written the tree, and a link in it can lead to any file of this machine. So
        raise ``WordbookError`` for a link below the tree.
        """
        real = real_path(self.path)
        if self.tree is None:
            return real
        if real != real_path(self.tree) / self.path.relative_to(self.tree):
            raise WordbookError(f"{self.path} is a link, which ish does not follow.")
        return real


def read_book(file: BookFile) -> str:
    """Return the text of the book *file*, or an empty one when there is none.

    Raise ``WordbookError`` for a file that is no book, and for a link in a tree.
    """
    path, real = file.path, file.real()
    try:
        # A link can take the place of a file after the test of its path.
        with (
            open_regular(real)
            if file.tree is None
            else open_beneath(real_path(file.tree), real)
        ) as opened:
            data = opened.read(MAX_BOOK_BYTES + 1)
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError as exc:
        raise WordbookError(f"Cannot read {path}: {exc.strerror or exc}.") from exc
    if len(data) > MAX_BOOK_BYTES:
        raise WordbookError(f"{path} is larger than {MAX_BOOK_BYTES // 1024} KiB.")
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise WordbookError(f"{path} is not in UTF-8.") from exc


class Books:
    """The books of a tree as one, read again when a file changes.

    A resident server and a picker keep one, so a word that a person adds counts in
    the next search.
    """

    def __init__(self, files: Sequence[BookFile]) -> None:
        """Read the books *files*, the nearest to the tree first."""
        self.files = tuple(files)
        self._lock = threading.Lock()
        self._stamps: list[object] | None = None
        self._book = NO_WORDS

    def book(self) -> Wordbook:
        """Return the groups of each file. Warn once about a bad file or line."""
        stamps = [_stamp(file.path) for file in self.files]
        with self._lock:
            if stamps != self._stamps:
                self._book = self._read()
                self._stamps = stamps
            return self._book

    def _read(self) -> Wordbook:
        book = NO_WORDS
        for file in self.files:
            try:
                held, bad = parse(read_book(file))
            except WordbookError as exc:
                log.warning("%s A search goes on without it.", exc)
                continue
            if bad:
                log.warning(
                    "%s: line %d is no group of words. Write: word = other word",
                    file.path,
                    bad[0],
                )
            book = book.joined(held)
        return book


def _stamp(path: Path) -> object:
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_mtime_ns, found.st_ctime_ns, found.st_size, found.st_ino


def sent(lines: Sequence[str]) -> Wordbook:
    """Return the book that a call writes as *lines*, each one a group.

    Raise ``WordbookError`` for more groups than one query uses, and for a bad line.
    """
    if len(lines) > MAX_USED:
        raise WordbookError(f"A call gives at most {MAX_USED} groups of words.")
    return Wordbook(tuple(group_of(line.split(JOINS)) for line in lines))


def said(words: Sequence[str]) -> str | None:
    """Return the line that tells which *words* a search looked for too, or None.

    A model reads the line, and takes a number in square brackets for a citation. So
    write them as round ones.
    """
    if not words:
        return None
    return f"Also searched: {', '.join(words).translate(_ROUND)}."

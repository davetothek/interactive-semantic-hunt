"""Find, add, and remove the words of a wordbook, for ``ish words`` and its MCP tool.

A reply holds only the lines that a call asks about, so an agent never reads a whole
book to change one line.
"""

import contextlib
import os
import stat
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path

from ish import bootstrap
from ish.application.glossary import definitions
from ish.application.ports.channel import Unreachable
from ish.application.wordbook import (
    MAX_BOOK_BYTES,
    MAX_GROUPS,
    BookFile,
    Wordbook,
    WordbookError,
    added,
    group_of,
    line_of,
    parse,
    read_book,
    removed,
)

FIND, ADD, REMOVE, SUGGEST = ACTIONS = ("find", "add", "remove", "suggest")

# How many suggestions one call gives. Each is for a person or an agent to judge.
SUGGESTED = 10


def book_to_change(tree: Path | None) -> BookFile:
    """Return the wordbook that an added group goes to: that of *tree*, or the user.

    Take the nearest book at or above *tree*, then the nearest ``.ish`` folder. A tree
    with neither gets no folder that nobody asked for, so take the book of the user.
    """
    *of_trees, of_user = bootstrap.wordbook_files(tree)
    for file in of_trees:
        if os.path.lexists(file.path):
            return file
    return next((file for file in of_trees if file.path.parent.is_dir()), of_user)


# How long a change waits for another program that changes a book.
LOCK_SECONDS = 5.0


@contextlib.contextmanager
def _alone() -> Iterator[None]:
    """Let no other program of this user change a book meanwhile.

    Each host of an agent runs an ish of its own, and two of them can add a word at
    one time. Each reads the book and writes it whole, so one would lose its word.
    """
    lock = bootstrap.build_wordbook_lock()
    try:
        taken = lock.take(LOCK_SECONDS)
    except Unreachable as exc:
        raise WordbookError(f"Cannot lock the wordbook at {exc.path}.") from exc
    if not taken:
        raise WordbookError("Another program changes a wordbook. Try again.")
    try:
        yield
    finally:
        lock.free()


def _write(book: BookFile, text: str) -> None:
    """Write *text* to *book*, whole or not at all, and keep who may read it."""
    data = text.encode()
    if len(data) > MAX_BOOK_BYTES:
        limit = MAX_BOOK_BYTES // 1024
        raise WordbookError(f"{book.path} would be larger than {limit} KiB.")
    file = book.real()
    file.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(file.stat().st_mode) if file.exists() else None
    partial = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    try:
        # A file of a program that died can have this name.
        partial.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(partial, flags, mode or 0o666), "wb") as opened:
            opened.write(data)
        if mode is not None:
            partial.chmod(mode)
        os.replace(partial, file)
    finally:
        partial.unlink(missing_ok=True)


def add(tree: Path | None, words: Sequence[str]) -> str:
    """Add *words* as one group, and return what the book holds now."""
    with _alone():
        file = book_to_change(tree)
        text, group = added(read_book(file), words)
        if group not in parse(text)[0].groups:
            raise WordbookError(f"{file.path} holds {MAX_GROUPS} groups, the most.")
        _write(file, text)
    return f"{file.path}: {line_of(group)}"


def remove(tree: Path | None, words: Sequence[str]) -> str:
    """Take *words* out of each book that a search of *tree* reads.

    Name each book that cannot be read, and go on with the others. Raise
    ``WordbookError`` when no book holds one of them.
    """
    said, unread = [], []
    with _alone():
        for file in bootstrap.wordbook_files(tree):
            try:
                text, found = removed(read_book(file), words)
            except WordbookError as exc:
                unread.append(str(exc))
                continue
            if found:
                _write(file, text)
                said.append(f"{file.path}: removed {', '.join(found)}")
    if not said:
        nowhere = f"No wordbook holds {', '.join(words)}."
        raise WordbookError(" ".join([nowhere, *unread]))
    return "\n".join([*said, *unread])


def find(tree: Path | None, words: Sequence[str]) -> str:
    """Return each line with one of *words*, below its file. With no word, each line.

    Name each book that cannot be read, and go on with the others.
    """
    said, unread = [], []
    for file in bootstrap.wordbook_files(tree):
        try:
            book = parse(read_book(file))[0]
        except WordbookError as exc:
            unread.append(str(exc))
            continue
        groups = book.holding(words) if words else book.groups
        if groups:
            said += [f"{file.path}:", *(f"  {line_of(group)}" for group in groups)]
    if not said:
        what = f"No wordbook holds {', '.join(words)}." if words else "No wordbook."
        said = [f"{what} Add words that mean the same: ish words add WORD OTHER"]
    return "\n".join([*said, *unread])


def suggest(
    texts: Iterable[str], words: Sequence[str], held: Wordbook, count: int = SUGGESTED
) -> str:
    """Return the abbreviations that *texts* spell out and *held* does not hold.

    Give the ones that hold one of *words*, or the ones written most often. Add none:
    an abbreviation can have another meaning in another part of a tree.
    """
    times: dict[str, dict[str, int]] = {}
    for text in texts:
        for short, meaning in definitions(text):
            meanings = times.setdefault(short, {})
            meaning = " ".join(meaning.split())
            key = next((m for m in meanings if m.casefold() == meaning.casefold()), "")
            meanings[key or meaning] = meanings.get(key, 0) + 1
    known = {word.casefold() for group in held.groups for word in group}
    found: list[tuple[int, tuple[str, ...]]] = []
    for short, meanings in times.items():
        if short.casefold() in known:
            continue
        meaning = max(meanings, key=lambda meaning: meanings[meaning])
        try:
            found.append((meanings[meaning], group_of((short, meaning))))
        except WordbookError:
            continue
    book = Wordbook(tuple(group for _times, group in found))
    chosen = set(book.holding(words) if words else book.groups)
    best = sorted((f for f in found if f[1] in chosen), key=lambda f: (-f[0], f[1]))
    if not best:
        return "The documents spell out no other abbreviation."
    lines = [line_of(group) for _times, group in best[:count]]
    more = len(best) - len(lines)
    return "\n".join(
        [*lines, *([f"{more} more. Name a word to see it."] if more else [])]
    )


def run(
    action: str,
    words: Sequence[str],
    *,
    tree: Path | None,
    texts: Callable[[], Iterable[str]],
) -> str:
    """Do *action* with *words*, and return what to show.

    *texts* gives the documents of the tree, which only ``suggest`` reads. Raise
    ``WordbookError`` for words that a book cannot hold, and for a file that is no
    book.
    """
    try:
        if action == FIND:
            return find(tree, words)
        if action == SUGGEST:
            return suggest(texts(), words, bootstrap.build_wordbook(tree).book())
        if not words:
            raise WordbookError(f"Name the words to {action}.")
        return (add if action == ADD else remove)(tree, words)
    except OSError as exc:
        raise WordbookError(f"Cannot write the wordbook: {exc}") from exc

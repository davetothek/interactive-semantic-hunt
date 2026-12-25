"""Match a path against a glob, and give labels and types to the paths a glob names.

A glob is easier to read than a regular expression, so the options that
name paths inside a source take one. ``*`` matches inside one directory,
``**`` matches across directories, ``?`` matches one character, and
every other character stands for itself. A glob with no ``*`` or ``?``
names one file or directory, and everything under a directory too.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ish.domain.words import nfc

SEPARATOR = "="


def glob_pattern(glob: str, option: str) -> re.Pattern[str]:
    """Return *glob* as an expression that matches a whole path from its root.

    Raise ``ValueError`` that names *option* for an empty glob.
    """
    text = glob.strip().strip("/")
    if not text:
        raise ValueError(f"The {option!r} option has an empty glob.")
    parts: list[str] = []
    index = 0
    while index < len(text):
        if text.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif text.startswith("**", index):
            parts.append(".*")
            index += 2
        elif text[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif text[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(text[index]))
            index += 1
    # A glob that names a directory also names what the directory holds.
    return re.compile("".join(parts) + "(?:/.*)?")


@dataclass(frozen=True, slots=True)
class SourceGlobs:
    """The include and exclude globs of one source, matched from its *root*."""

    root: Path
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()


def glob_rules(
    entries: Sequence[str], option: str
) -> list[tuple[str, re.Pattern[str]]]:
    """Return each ``VALUE=GLOB`` of *entries* as its value and its expression.

    Raise ``ValueError`` that names *option* for an entry with no value
    or no glob.
    """
    rules: list[tuple[str, re.Pattern[str]]] = []
    for entry in entries:
        value, equals, glob = entry.partition(SEPARATOR)
        if not equals or not value.strip():
            raise ValueError(
                f"The {option!r} option needs the form 'VALUE{SEPARATOR}GLOB', "
                f"not {entry!r}."
            )
        rules.append((value.strip(), glob_pattern(nfc(glob), option)))
    return rules


def ends_with(pattern: re.Pattern[str], path: str) -> bool:
    """Return True when *pattern* matches *path* from one of its directories.

    Try the whole path, then the path after each ``/``. A path of a
    source is ``NAME/path``, so a glob that starts with the name of the
    source matches it from its root, and a glob of a tree on the disk
    needs no prefix for the directories above the tree.
    """
    text = nfc(path).strip("/")
    while True:
        if pattern.fullmatch(text):
            return True
        _head, slash, text = text.partition("/")
        if not slash:
            return False


def path_labels(
    entries: Sequence[str],
    named: Callable[[Path], str | None] | None = None,
) -> Callable[[Path], frozenset[str]]:
    """Return what gives the labels of a path from ``LABEL,LABEL=GLOB`` entries.

    Match a glob against the path as *named* gives it, ``NAME/path`` for
    a file of a source, and against the whole path for any other file.
    Raise ``ValueError`` for an entry that is not of that form, or for a
    label that is not one word.
    """
    rules = [
        (_label_words(value), pattern)
        for value, pattern in glob_rules(entries, "path_labels")
    ]
    name_of = named or (lambda _path: None)

    def labels_of(path: Path) -> frozenset[str]:
        if not rules:
            return frozenset()
        shown = name_of(path) or path.as_posix()
        found: set[str] = set()
        for labels, pattern in rules:
            if ends_with(pattern, shown):
                found |= labels
        return frozenset(found)

    return labels_of


_WORD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def _label_words(value: str) -> frozenset[str]:
    """Return each label of *value*, a list joined by commas.

    Raise ``ValueError`` for a label that is not one word.
    """
    words = [word.strip() for word in value.split(",") if word.strip()]
    for word in words:
        if not _WORD.fullmatch(word):
            raise ValueError(
                f"The 'path_labels' option has a label that is not one word: "
                f"{word!r}. A label holds letters, digits, '_', '.', and '-'."
            )
    return frozenset(words)

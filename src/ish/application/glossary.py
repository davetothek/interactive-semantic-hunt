"""Collect what the acronyms of a tree stand for, from the text of the tree.

An answer uses acronyms that the few chunks it reads never spell out, while
a glossary or another section of the same tree does. Read every text that
passes through an answer, and every chunk a server parses at start, and
keep each definition found in it with the chunk that holds it. A meaning
comes from the documents alone, so nothing is invented.

A definition is accepted in four shapes: ``Auto Exposure (AE)``,
``AE (Auto Exposure)``, a table row ``| AE | Auto Exposure |`` or one
split over two lines, and a description list ``AE:: Auto Exposure``. Each
must pass the test of Schwartz and Hearst (2003): the letters of the
acronym appear in the long form in order, the first at the start of a
word. ``the block (AE)`` is not a definition of AE.
"""

import functools
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass

from ish.domain.chunk import Chunk
from ish.domain.definition import Definition
from ish.domain.words import nfc

_NEXT_CELL = re.compile(r"^\|\s*([^|\n]{3,120}?)\s*$")

# Where a meaning ends and an explanation of it starts.
_STOP = re.compile(r"[.;] | - | – ")

# The end of a clause. A long form before ``(AE)`` never reaches back past one.
_CLAUSE_END = re.compile(r"[(),:;]")

# Markup that wraps words in AsciiDoc and Markdown, and is not the meaning.
_MARKUP = re.compile(r"[*_`+#]")


@dataclass(frozen=True, slots=True)
class _Shapes:
    """The expressions that find an acronym in a text."""

    forward: re.Pattern[str]
    backward: re.Pattern[str]
    row: re.Pattern[str]
    cell: re.Pattern[str]
    defined: re.Pattern[str]
    # An acronym as a text uses it: one that stands as a word of its own.
    used: re.Pattern[str]


@functools.lru_cache(maxsize=64)
def _shapes_of(capitals: str) -> _Shapes:
    """Return the expressions for the capitals A to Z and *capitals*."""
    # An acronym: a capital letter, then capitals, digits, or a few joiners.
    short = f"[A-Z{capitals}][A-Z{capitals}0-9&/-]{{1,9}}"
    return _Shapes(
        forward=re.compile(rf"\(({short})\)"),
        backward=re.compile(rf"(?<![\w-])({short})\s*\(([^()\n]{{3,80}})\)"),
        row=re.compile(rf"^\|\s*({short})\s*\|\s*([^|\n]{{3,120}}?)\s*(?:\||$)"),
        cell=re.compile(rf"^\|\s*({short})\s*$"),
        defined=re.compile(rf"^({short})::\s*(\S.{{2,120}})?$"),
        used=re.compile(rf"(?<![\w-]){short}(?![\w-])"),
    )


def _shapes(text: str) -> _Shapes:
    """Return the expressions that read the acronyms of *text*, of any script."""
    if text.isascii():
        return _shapes_of("")
    return _shapes_of(
        "".join(sorted(c for c in set(text) if not c.isascii() and c.isupper()))
    )


def long_form(short: str, text: str) -> str | None:
    """Return the end of *text* that *short* abbreviates, or None.

    Walk the letters of *short* from the last, and find each in *text*
    from the end, the first letter at the start of a word. Return the
    words from that start on. The last letter must fall in the last word,
    so every word takes part: ``brightness levels`` does not spell BIN.
    """
    s, ell = len(short) - 1, len(text) - 1
    last_word = text.rstrip().rfind(" ") + 1
    first_match = True
    while s >= 0:
        letter = short[s].lower()
        if not letter.isalnum():
            s -= 1
            continue
        while ell >= 0 and (
            text[ell].lower() != letter
            or (s == 0 and ell > 0 and text[ell - 1].isalnum())
        ):
            ell -= 1
        if ell < 0 or (first_match and ell < last_word):
            return None
        first_match = False
        ell -= 1
        s -= 1
    found = text[ell + 1 :].strip()
    return found if _sound(short, found) else None


def _sound(short: str, meaning: str) -> bool:
    """Return True for words that spell an acronym out, not another code.

    A meaning is longer than its acronym, holds a lowercase letter, and
    neither starts with the acronym nor holds it as a word, so
    ``HDR (HDR-RAW)`` names a mode and does not define HDR.
    """
    folded = meaning.casefold()
    return (
        len(meaning) > len(short)
        and any(c.islower() for c in meaning)
        and "|" not in meaning
        and not folded.startswith(short.casefold())
        and short.casefold() not in folded.split()
    )


def _clean(meaning: str) -> str:
    """Return *meaning* without markup, extra spacing, or what follows a stop.

    A glossary row often adds a sentence after the meaning. Keep the
    meaning alone.
    """
    words = " ".join(_MARKUP.sub("", meaning).split())
    return _STOP.split(words, maxsplit=1)[0].strip(" .,;:")


# How far before an acronym its long form can start. A file can hold one acronym after
# another on a line of megabytes, and each would read the whole line again.
BEFORE = 1_000


def acronyms(text: str) -> list[str]:
    """Return each acronym that *text* uses, once, in the order of first use."""
    text = nfc(text)
    return list(dict.fromkeys(_shapes(text).used.findall(text)))


def definitions(text: str) -> list[tuple[str, str]]:
    """Return each acronym that *text* defines, with its meaning, in order."""
    found: list[tuple[str, str]] = []
    text = nfc(text)
    shapes = _shapes(text)
    for match in shapes.forward.finditer(text):
        short = match.group(1)
        before = text[max(0, match.start() - BEFORE) : match.start()].rstrip()
        line = _CLAUSE_END.split(before.split("\n")[-1])[-1]
        # The long form is at most a few words longer than the acronym.
        words = line.split()[-min(len(short) + 5, len(short) * 2) :]
        meaning = long_form(short, " ".join(words))
        if meaning:
            found.append((short, _clean(meaning)))
    for match in shapes.backward.finditer(text):
        short, inside = match.groups()
        meaning = _clean(inside)
        if long_form(short, meaning) == meaning:
            found.append((short, meaning))
    lines = text.split("\n")
    for n, line in enumerate(lines):
        row = shapes.row.match(line) or shapes.defined.match(line)
        pair = row.groups() if row else None
        if pair is None or pair[1] is None:
            # A cell takes the next cell as its meaning, and a term of a
            # description list the next line.
            following = lines[n + 1] if n + 1 < len(lines) else ""
            cell, term = shapes.cell.match(line), shapes.defined.match(line)
            after = _NEXT_CELL.match(following) if cell else None
            meaning = after.group(1) if after else following.strip() if term else ""
            head = cell or term
            short = head.group(1) if head else ""
            pair = (short, meaning) if short and meaning else None
        if pair is not None:
            short, meaning = pair[0], _clean(pair[1] or "")
            # The acronym spells the whole meaning, from its first word.
            if meaning and long_form(short, meaning) == meaning:
                found.append((short, meaning))
    return found


class Glossary:
    """Keep the definitions of acronyms found in a tree, safe across threads.

    A server fills it on a thread while answers read it on another, so one
    lock guards every add and every lookup.
    """

    def __init__(self) -> None:
        self._by_short: dict[str, list[Definition]] = {}
        self._seen: set[tuple[Chunk, str]] = set()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_short)

    def add(self, chunk: Chunk, text: str | None) -> None:
        """Keep every definition the *text* of *chunk* writes."""
        if not text:
            return
        found = definitions(text)
        with self._lock:
            for short, meaning in found:
                if (chunk, short) in self._seen:
                    continue
                self._seen.add((chunk, short))
                self._by_short.setdefault(short, []).append(
                    Definition(short, meaning, chunk)
                )

    def keep(self, definition: Definition) -> None:
        """Keep a *definition* that another glossary found in its tree.

        A client of a server holds no file of the tree, so the server
        sends each meaning with the chunk that writes it.
        """
        with self._lock:
            if (definition.chunk, definition.short) in self._seen:
                return
            self._seen.add((definition.chunk, definition.short))
            self._by_short.setdefault(definition.short, []).append(definition)

    def lookup(self, short: str, near: Sequence[Chunk] = ()) -> Definition | None:
        """Return the meaning of *short* the tree gives, or None.

        Prefer a definition in a file the answer read, then one in the
        same directory, then the meaning the tree writes most often, so an
        acronym with two meanings takes the one of the documents at hand.
        """
        with self._lock:
            candidates = list(self._by_short.get(short, ()))
        if not candidates:
            return None
        files = {chunk.path for chunk in near}
        directories = {chunk.path.parent for chunk in near}
        for test in (
            lambda d: d.chunk.path in files,
            lambda d: d.chunk.path.parent in directories,
        ):
            close = [d for d in candidates if test(d)]
            if close:
                return close[0]
        counts: dict[str, int] = {}
        for d in candidates:
            counts[d.meaning.casefold()] = counts.get(d.meaning.casefold(), 0) + 1
        best = max(counts, key=lambda meaning: counts[meaning])
        return next(d for d in candidates if d.meaning.casefold() == best)

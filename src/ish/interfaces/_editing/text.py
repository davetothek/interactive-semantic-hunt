"""The characters, the lines, and the words of the text of a field.

The rules take the characters of a text as a list, one string for each
character with its marks. A position counts those characters. The line
feed at the end of a line is a position too, and so is the end of the
text.
"""

import unicodedata
from collections.abc import Sequence

# The blank characters, which ``editing.js`` holds too. A language has its
# own set, so neither file asks its language.
BLANKS = frozenset(
    "\t\n\v\f\r \u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff"
    + "".join(map(chr, range(0x2000, 0x200B)))
)


def split(text: str) -> list[str]:
    """Return the characters of *text*, each with its combining marks."""
    parts: list[str] = []
    for character in text:
        mark = unicodedata.category(character).startswith("M")
        if mark and parts and parts[-1] != "\n":
            parts[-1] += character
        else:
            parts.append(character)
    return parts


def index_of(parts: Sequence[str], cursor: int) -> int:
    """Return which of *parts* holds the code point *cursor*."""
    for index, part in enumerate(parts):
        cursor -= len(part)
        if cursor < 0:
            return index
    return len(parts)


def offset(parts: Sequence[str], index: int) -> int:
    """Return the code point where the part *index* starts."""
    return sum(map(len, parts[:index]))


def line_start(text: Sequence[str], at: int) -> int:
    """Return where the line of *at* starts."""
    while at > 0 and text[at - 1] != "\n":
        at -= 1
    return at


def line_end(text: Sequence[str], at: int) -> int:
    """Return where the line of *at* ends, at its line feed."""
    while at < len(text) and text[at] != "\n":
        at += 1
    return at


def on_character(text: Sequence[str], at: int) -> int:
    """Return *at* as the normal mode holds it: on a character of its line."""
    at = max(0, min(at, len(text)))
    return max(line_start(text, at), min(at, line_end(text, at) - 1))


def kind(text: Sequence[str], at: int, big: bool = False) -> int:
    """Return the class at *at*: blank, a part of a word, or a sign.

    With *big*, as W reads a text, a sign is a part of a word too.
    """
    if at >= len(text) or text[at][0] in BLANKS:
        return 0
    return 1 if big or text[at][0].isalnum() or text[at][0] == "_" else 2


def is_end(text: Sequence[str], at: int) -> bool:
    """Return True at the end of a line."""
    return at >= len(text) or text[at] == "\n"


def is_line_start(text: Sequence[str], at: int) -> bool:
    """Return True at the start of a line."""
    return not at or text[at - 1] == "\n"


def is_empty_line(text: Sequence[str], at: int) -> bool:
    """Return True where an empty line stands, which is a word to w and b."""
    return is_end(text, at) and is_line_start(text, at)


def after_blanks(text: Sequence[str], at: int) -> int:
    """Return the first position at or after *at* that is not blank in the line."""
    while not is_end(text, at) and not kind(text, at):
        at += 1
    return at


def first_word(text: Sequence[str], at: int) -> int:
    """Return the first character of the line of *at* that is not blank."""
    return on_character(text, after_blanks(text, line_start(text, at)))


def next_word(
    text: Sequence[str], at: int, count: int, big: bool, operator: bool
) -> int:
    """Return where w puts the cursor from *at*, after *count* words.

    For an *operator*, stop at the end of the line that the last word leaves.
    """
    for left in range(count - 1, -1, -1):
        found = kind(text, at, big)
        moved = False
        while at < len(text):
            here = kind(text, at, big)
            if moved:
                # Past the word, pass the blanks after it.
                found = found if here == found else 0
                if not found and (here or is_empty_line(text, at)):
                    break
            over = is_end(text, at)
            at, moved = at + 1, True
            if operator and not left and (over or is_end(text, at)):
                return at
    return at


def previous_word(
    text: Sequence[str], at: int, count: int, big: bool
) -> tuple[int, bool]:
    """Return where b puts the cursor from *at*, and whether it had a way to go."""
    for _ in range(count):
        if not at:
            return at, False
        at -= 1
        while at and not kind(text, at) and not is_empty_line(text, at):
            at -= 1
        found = kind(text, at, big)
        while found and at and kind(text, at - 1, big) == found:
            at -= 1
        if not at and not is_empty_line(text, at):
            break
    return at, True


def word_end(
    text: Sequence[str],
    at: int,
    count: int,
    big: bool,
    *,
    stay: bool = False,
    empty: bool = False,
) -> int | None:
    """Return where e puts the cursor from *at*, or None past the last word.

    With *stay*, as cw does, the last character of a word is its own end.
    With *empty*, as a text object does, an empty line is a word.
    """
    for _ in range(count):
        if at >= len(text):
            return None
        found = kind(text, at, big)
        at += 1
        if not (found and kind(text, at, big) == found):
            if not (stay and found):
                while not kind(text, at):
                    if empty and is_empty_line(text, at):
                        break
                    if at >= len(text):
                        return None
                    at += 1
                found = kind(text, at, big)
                if not found:
                    continue
        while found and kind(text, at, big) == found:
            at += 1
        at -= 1
        stay = False
    return at


def previous_end(
    text: Sequence[str], at: int, count: int, big: bool
) -> tuple[int, bool]:
    """Return where ge puts the cursor from *at*, and whether it had a way to go."""
    for _ in range(count):
        if not at:
            return at, False
        found = kind(text, at, big)
        at -= 1
        while found and kind(text, at, big) == found:
            if not at:
                return at, True
            at -= 1
        while not kind(text, at) and not is_empty_line(text, at):
            if not at:
                return at, True
            at -= 1
    return at, True

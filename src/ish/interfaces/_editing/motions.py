"""The motions of the normal mode: where each one puts the cursor.

``MOTIONS`` is the one table. A new motion is one entry in it, and then
moves the cursor, takes a count, and works after each operator.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ish.interfaces._editing import text as t

# The key of a find, such as f, and the character that it looks for.
Find = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Asked:
    """What a motion reads: the text, the cursor, and what the keys said."""

    text: Sequence[str]
    at: int
    count: int = 1
    # The operator that takes the motion, or empty.
    operator: str = ""
    # The character of f, F, t, or T.
    character: str = ""
    # True for a find that ; or , repeats.
    again: bool = False


@dataclass(frozen=True, slots=True)
class Place:
    """Where a motion ends."""

    at: int
    # Whether an operator takes the character there too.
    inclusive: bool = False
    # Whether an operator takes whole lines.
    by_line: bool = False
    # The lines that the motion goes past the last one, or, as a negative
    # number, past the first one. The window moves that far.
    beyond: int = 0
    # Whether an operator can use it. The cursor goes there in each case.
    reached: bool = True


Motion = Callable[[Asked], Place | None]


def _left(asked: Asked) -> Place:
    return Place(max(t.line_start(asked.text, asked.at), asked.at - asked.count))


def _right(asked: Asked) -> Place:
    return Place(min(t.line_end(asked.text, asked.at), asked.at + asked.count))


def _start(asked: Asked) -> Place:
    return Place(t.line_start(asked.text, asked.at))


def _first_word(asked: Asked) -> Place:
    return Place(t.first_word(asked.text, asked.at))


def _lines(asked: Asked, step: int) -> tuple[int, int]:
    """Return the start of the line *step* lines on, and the lines it lacks."""
    text, start = asked.text, t.line_start(asked.text, asked.at)
    while step > 0 and (end := t.line_end(text, start)) < len(text):
        start, step = end + 1, step - 1
    while step < 0 and start:
        start, step = t.line_start(text, start - 1), step + 1
    return start, step


def _line(asked: Asked, step: int) -> Place:
    """Go *step* lines down, in the column of the cursor.

    An operator takes the lines that there are, when there is one.
    """
    start, beyond = _lines(asked, step)
    column = asked.at - t.line_start(asked.text, asked.at)
    at = min(start + column, t.line_end(asked.text, start))
    reached = not beyond or beyond != step
    return Place(at, by_line=True, beyond=beyond, reached=reached)


def whole_lines(asked: Asked) -> Place:
    """Take the line of the cursor and the ones below it, as 2dd does."""
    return _line(asked, asked.count - 1)


def _end(asked: Asked) -> Place | None:
    """Go to the end of the line, or of the line *count* - 1 lines down."""
    place = whole_lines(asked)
    if not place.reached:
        return None
    end = t.on_character(asked.text, t.line_end(asked.text, place.at))
    return Place(end, inclusive=True)


def _on_text(asked: Asked, at: int, inclusive: bool) -> Place:
    """Return the place of a word motion that can end past a line.

    As Vim, take the last character of the line then, and not its end.
    """
    text = asked.text
    if at > asked.at and t.is_end(text, at) and at > t.line_start(text, at):
        return Place(at - 1, inclusive=True)
    return Place(at, inclusive)


def _to_end(asked: Asked, big: bool, stay: bool = False) -> Place:
    at = t.word_end(asked.text, asked.at, asked.count, big, stay=stay)
    return _on_text(asked, len(asked.text) if at is None else at, True)


def _word(big: bool) -> Motion:
    def move(asked: Asked) -> Place:
        text, at = asked.text, asked.at
        # cw changes to the end of the word, as in Vim.
        if asked.operator == "c" and not t.is_end(text, at) and text[at] not in " \t":
            return _to_end(asked, big, stay=True)
        there = t.next_word(text, at, asked.count, big, bool(asked.operator))
        return _on_text(asked, there, False)

    return move


def _word_end(big: bool) -> Motion:
    return lambda asked: _to_end(asked, big)


def _previous_word(big: bool) -> Motion:
    def move(asked: Asked) -> Place:
        at, reached = t.previous_word(asked.text, asked.at, asked.count, big)
        return Place(at, reached=reached)

    return move


def _previous_end(big: bool) -> Motion:
    def move(asked: Asked) -> Place:
        at, reached = t.previous_end(asked.text, asked.at, asked.count, big)
        return Place(at, inclusive=True, reached=reached)

    return move


def _find(step: int, till: bool) -> Motion:
    """Return the motion to a character of the line, or *till* the one before it."""

    def move(asked: Asked) -> Place | None:
        text, at = asked.text, asked.at
        # A repeat of t leaves the character that the last one stopped at.
        skips = asked.again and till and asked.count == 1
        first, end = t.line_start(text, at), t.line_end(text, at)
        for _ in range(asked.count):
            while True:
                at += step
                if not first <= at < end:
                    return None
                if text[at].startswith(asked.character) and not skips:
                    break
                skips = False
        return Place(at - step * till, inclusive=step > 0)

    return move


# The finds. Each waits for a character, and ; and , repeat the last one.
FINDS: dict[str, Motion] = {
    "f": _find(1, till=False),
    "F": _find(-1, till=False),
    "t": _find(1, till=True),
    "T": _find(-1, till=True),
}
AGAIN = (";", ",")

MOTIONS: dict[str, Motion] = {
    "h": _left,
    "l": _right,
    "j": lambda asked: _line(asked, asked.count),
    "k": lambda asked: _line(asked, -asked.count),
    "w": _word(big=False),
    "W": _word(big=True),
    "b": _previous_word(big=False),
    "B": _previous_word(big=True),
    "e": _word_end(big=False),
    "E": _word_end(big=True),
    "ge": _previous_end(big=False),
    "gE": _previous_end(big=True),
    "0": _start,
    "^": _first_word,
    "$": _end,
    **FINDS,
}


def repeated(last: Find, key: str) -> Find:
    """Return the find that ; or , makes of the *last* one."""
    name, character = last
    return (name if key == ";" else name.swapcase()), character

"""The operators ``d``, ``c``, and ``y``: each takes one region of the text.

``region()`` makes the region from the span of a motion or an object, by
the rules of Vim. An operator reads the region alone, so it works with
every motion and every object.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from ish.interfaces._editing import text as t
from ish.interfaces._editing.objects import Span
from ish.interfaces._editing.state import Editing, Move, Register, changed, insert, kept


@dataclass(frozen=True, slots=True)
class Region:
    """The part of the text from *first* up to *stop*, and if it is whole lines.

    The line feed of the last line is no part of the region.
    """

    first: int
    stop: int
    lines: bool = False


def region(text: Sequence[str], span: Span, operator: str) -> Region:
    """Return what *operator* takes of *span*, as Vim decides it."""
    first, last, inclusive = span.first, span.last, span.inclusive
    lines = Region(t.line_start(text, first), t.line_end(text, last), lines=True)
    if span.by_line:
        return lines
    indented = first <= t.after_blanks(text, t.line_start(text, first))
    # As Vim, a span that ends at the start of a later line ends on the
    # line before, and takes whole lines from the indent of the first.
    if not inclusive and t.line_start(text, last) == last > t.line_end(text, first):
        last -= 1
        if indented:
            return replace(lines, stop=last)
        if last > t.line_start(text, last):
            last, inclusive = last - 1, True
    stop = min(last + inclusive, t.line_end(text, last))
    # As Vim, a delete over lines that leaves blanks alone takes the lines.
    if (
        operator == "d"
        and indented
        and lines.first != t.line_start(text, last)
        and t.is_end(text, t.after_blanks(text, stop))
    ):
        return lines
    return Region(first, stop)


# An operator gets the start of the span, where it leaves or looks for the
# cursor, and the region.
Operator = Callable[[Editing, list[str], int, Region], Move]


def _taken(state: Editing, text: Sequence[str], taken: Region) -> Editing:
    """Return *state* with the text of the region in its register."""
    held = "".join(text[taken.first : taken.stop])
    return replace(state, register=Register(held, taken.lines))


def _delete(state: Editing, text: list[str], at: int, taken: Region) -> Move:
    first, stop = taken.first, taken.stop
    if not text or (first == stop and not taken.lines):
        return Move(state, text, at)
    before = kept(text, at)
    if not taken.lines:
        after = text[:first] + text[stop:]
        there = t.on_character(after, first)
    elif stop < len(text):
        after = text[:first] + text[stop + 1 :]
        there = t.first_word(after, first)
    else:
        after = text[: max(0, first - 1)]
        there = t.first_word(after, len(after))
    state = changed(_taken(state, text, taken), before, "".join(after))
    return Move(state, after, there)


def _change(state: Editing, text: list[str], at: int, taken: Region) -> Move:
    if taken.first < taken.stop or (taken.lines and text):
        state = _taken(state, text, taken)
    after = text[: taken.first] + text[taken.stop :]
    return insert(state, kept(text, at), after, taken.first)


def _yank(state: Editing, text: list[str], at: int, taken: Region) -> Move:
    return Move(_taken(state, text, taken), text, t.on_character(text, at))


OPERATORS: dict[str, Operator] = {"d": _delete, "c": _change, "y": _yank}

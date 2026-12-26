"""The text objects: what ``iw``, ``a"``, or ``i(`` takes around the cursor.

``OBJECTS`` is the one table. A new object is one entry in it, and then
works after each operator.

A pasted text can hold one very long line. So no loop here looks for an
end of the line at each of its steps.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from ish.interfaces._editing import text as t


@dataclass(frozen=True, slots=True)
class Span:
    """What an operator takes: two ends, and whether it takes the last one."""

    first: int
    last: int
    inclusive: bool = False
    # Whether it takes the whole lines of both ends.
    by_line: bool = False


TextObject = Callable[[Sequence[str], int, int], Span | None]

BLANK = (" ", "\t")


def _forward(text: Sequence[str], at: int) -> int | None:
    """Return the next character, past the end of a line, or None at the last."""
    if at < len(text) and text[at] != "\n":
        at += 1
        if not t.is_end(text, at):
            return at
    return at + 1 if at < len(text) else None


def _back(text: Sequence[str], at: int) -> int:
    """Return the character before *at*, past the end of a line.

    An empty line is a place too.
    """
    if at and text[at - 1] == "\n" and not t.is_line_start(text, at - 1):
        return at - 2
    return max(0, at - 1)


def _run_start(text: Sequence[str], at: int, big: bool) -> int:
    """Return where the run of one class that holds *at* starts in its line."""
    found, start = t.kind(text, at, big), t.line_start(text, at)
    while at > start and t.kind(text, at - 1, big) == found:
        at -= 1
    return at


def _word(big: bool, around: bool) -> TextObject:
    """Return the word or the blanks, or with *around* the word and blanks."""

    def one(text: Sequence[str], at: int) -> tuple[int, bool] | None:
        """Return the end of the object that starts at *at*, and if it is taken."""
        if (not t.kind(text, at)) == around:
            end = t.word_end(text, at, 1, big, stay=True, empty=True)
            return None if end is None else (end, True)
        there = t.next_word(text, at, 1, big, operator=True)
        if not t.is_line_start(text, there):
            return there - 1, True
        return there, False

    def take(text: Sequence[str], at: int, count: int) -> Span | None:
        first = _run_start(text, at, big)
        found = one(text, first)
        if found is None:
            return None
        last, inclusive = found
        if not inclusive:
            last, inclusive = max(first, _back(text, last)), True
        for _ in range(count - 1):
            after = _forward(text, last)
            found = None if after is None else one(text, after)
            if found is None:
                return None
            last, inclusive = found
        # As Vim, take the blanks before the word when none comes after it,
        # but not the indent of the line.
        if around and t.kind(text, first) and (t.kind(text, last) or not inclusive):
            start = t.line_start(text, first)
            blanks = _run_start(text, max(start, first - 1), big)
            if not t.kind(text, blanks) and blanks > start:
                first = blanks
        return Span(first, last, inclusive)

    return take


def _next_quote(
    text: Sequence[str], at: int, end: int, quote: str, escapes: bool = False
) -> int | None:
    """Return the next *quote* from *at* on, before the *end* of the line.

    With *escapes*, pass each one that has a backslash before it.
    """
    while at < end:
        if escapes and text[at] == "\\":
            at += 1
        elif text[at] == quote:
            return at
        at += 1
    return None


def _quote_before(text: Sequence[str], at: int, quote: str) -> int | None:
    """Return the last *quote* of the line before *at* with no backslash."""
    start = t.line_start(text, at)
    for there in range(at - 1, start - 1, -1):
        if text[there] == quote and not _escaped(text, there):
            return there
    return None


def _pair(text: Sequence[str], at: int, quote: str) -> tuple[int, int] | None:
    """Return the two quotes that the cursor is in, else the next two."""
    start, end = t.line_start(text, at), t.line_end(text, at)
    on_quote = at < end and text[at] == quote
    # On a quote, count from the start of the line, to know which one opens.
    first = None if on_quote else _quote_before(text, at, quote)
    if first is None:
        # As Vim, take a quote with a backslash too, also one before *at*.
        first = _next_quote(text, start, end, quote)
    while first is not None:
        last = _next_quote(text, first + 1, end, quote, escapes=True)
        if last is None:
            return None
        if last >= at or not on_quote:
            return first, last
        first = _next_quote(text, last + 1, end, quote)
    return None


def _quotes(quote: str, around: bool) -> TextObject:
    """Return the text in *quote* on the line, or with *around* the quotes too."""

    def take(text: Sequence[str], at: int, count: int) -> Span | None:
        found = _pair(text, at, quote)
        if found is None:
            return None
        first, last = found
        if not around:
            # As Vim, 2i" takes the quotes too, and no blank.
            return Span(first + 1, last) if count == 1 else Span(first, last + 1)
        last += 1
        if last < len(text) and text[last] in BLANK:
            while last < len(text) and text[last] in BLANK:
                last += 1
        else:
            while first and text[first - 1] in BLANK:
                first -= 1
        return Span(first, last)

    return take


def _escaped(text: Sequence[str], at: int) -> bool:
    """Return True for a character after an odd count of backslashes."""
    start = at
    while at and text[at - 1] == "\\":
        at -= 1
    return (start - at) % 2 == 1


def _has_pairs(text: Sequence[str], at: int) -> bool:
    """Return True when the line of *at* holds an even count of double quotes."""
    count = 0
    for there in range(t.line_start(text, at), t.line_end(text, at)):
        if text[there] == '"' and not _escaped(text, there):
            count += text[there - 1 : there + 2] != ["'", '"', "'"]
    return count % 2 == 0


def _quoted(text: Sequence[str], start: int) -> set[int]:
    """Return the places after *start* in quotes, which hold no bracket to Vim.

    Double quotes count on a line that holds pairs of them. Single quotes
    count around one character.
    """
    found: set[int] = set()
    at, inside, pairs = start + 1, False, _has_pairs(text, start)
    while at < len(text):
        if text[at] == "\n":
            inside, pairs = False, _has_pairs(text, at + 1)
        elif text[at] == '"' and pairs and not _escaped(text, at):
            inside = not inside
        elif text[at] == "'":
            closed = at + (3 if text[at + 1 : at + 2] == ["\\"] else 2)
            if "\n" not in text[at:closed] and text[closed : closed + 1] == ["'"]:
                found.update(range(at, closed))
                at = closed
        elif inside:
            found.add(at)
        at += 1
    return found


def _bracket(
    text: Sequence[str],
    at: int,
    step: int,
    wanted: str,
    other: str,
    quoted: Collection[int] = (),
) -> int | None:
    """Return the next *wanted* after *at* that no *other* on the way pairs with.

    Pass a bracket with a backslash, and each one in *quoted*.
    """
    depth = 0
    at += step
    while 0 <= at < len(text):
        sign = text[at]
        if sign in (wanted, other) and at not in quoted and not _escaped(text, at):
            if sign == other:
                depth += 1
            elif not depth:
                return at
            else:
                depth -= 1
        at += step
    return None


def _indent_end(text: Sequence[str], at: int) -> int:
    """Return where the indent of the line of *at* ends."""
    at = t.line_start(text, at)
    while at < len(text) and text[at] in BLANK:
        at += 1
    return at


def _inside(text: Sequence[str], opened: int, closed: int) -> Span:
    """Return the text between two brackets.

    As Vim, leave the line feed after the first one, and the indent of a
    line that holds nothing before the second one.
    """
    first = opened + 1
    if first < closed and text[first] == "\n":
        first += 1
    last = closed
    if _indent_end(text, closed) == closed:
        last = t.line_start(text, closed)
    return Span(first, max(first, last))


def _brackets(opening: str, closing: str, around: bool) -> TextObject:
    """Return the text in the brackets, or with *around* the brackets too."""

    def take(text: Sequence[str], at: int, count: int) -> Span | None:
        if opening == "{":
            at = max(at, _indent_end(text, at))
        # The brackets around the cursor, else the next ones after it.
        inside = at + 1 if at < len(text) and text[at] == opening else at
        step = -1
        if _bracket(text, inside, step, opening, closing) is None:
            step = 1
        first: int | None = inside
        for _ in range(count):
            if first is not None:
                first = _bracket(text, first, step, opening, closing)
        if first is None:
            return None
        last = _bracket(text, first, 1, closing, opening, _quoted(text, first))
        if last is None:
            return None
        return (
            Span(first, last, inclusive=True) if around else _inside(text, first, last)
        )

    return take


def _table() -> dict[str, TextObject]:
    """Return each object by its two keys, with every name of each bracket."""
    found: dict[str, TextObject] = {}
    for key, around in (("i", False), ("a", True)):
        found[key + "w"] = _word(big=False, around=around)
        found[key + "W"] = _word(big=True, around=around)
        for quote in "\"'`":
            found[key + quote] = _quotes(quote, around)
        for opening, closing, *more in ("()b", "[]", "{}B", "<>"):
            taken = _brackets(opening, closing, around)
            for name in (opening, closing, *more):
                found[key + name] = taken
    return found


OBJECTS = _table()

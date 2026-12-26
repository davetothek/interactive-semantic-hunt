"""The keys that edit the text with no motion: ``r``, ``~``, ``p``, ``P``, ``u``.

``EDITS`` is the one table of them. ``.`` runs a whole command again, so it
is not here.
"""

from collections.abc import Callable
from dataclasses import replace

from ish.interfaces._editing import text as t
from ish.interfaces._editing.state import (
    Command,
    Editing,
    Move,
    changed,
    kept,
    times,
)

Edit = Callable[[Editing, list[str], int, Command], Move | None]


def _written(state: Editing, text: list[str], at: int, after: list[str]) -> Editing:
    """Return *state* after *text*, with the cursor at *at*, became *after*."""
    return changed(state, kept(text, at), "".join(after))


def _replace(state: Editing, text: list[str], at: int, command: Command) -> Move | None:
    """Write the character over the next ones, or nothing when there are too few."""
    stop = at + command.times
    if stop > t.line_end(text, at):
        return None
    after = text[:at] + [command.character] * command.times + text[stop:]
    return Move(_written(state, text, at, after), after, stop - 1)


def _other_case(part: str) -> str:
    """Return *part* in the other case, when that is one character too."""
    letter = part[0]
    for other in (letter.upper(), letter.lower()):
        if other != letter and len(other) == 1:
            return other + part[1:]
    return part


def _swap_case(
    state: Editing, text: list[str], at: int, command: Command
) -> Move | None:
    stop = min(at + command.times, t.line_end(text, at))
    if stop == at:
        return None
    after = text[:at] + [_other_case(part) for part in text[at:stop]] + text[stop:]
    return Move(_written(state, text, at, after), after, t.on_character(after, stop))


def _put(behind: bool) -> Edit:
    """Return the edit that writes the register, *behind* the cursor or before it."""

    def put(state: Editing, text: list[str], at: int, command: Command) -> Move:
        held = state.register
        if not held.text and not held.lines:
            return Move(state, text, at)
        count = times(len(held.text), command.times)
        if held.lines:
            return _put_lines(state, text, at, count, behind)
        block = t.split(held.text) * count
        at_end = t.is_end(text, at)
        there = at + 1 if behind and not at_end else at
        after = text[:there] + block + text[there:]
        cursor = there if "\n" in block else there + len(block) - 1
        cursor = t.on_character(after, cursor)
        return Move(_written(state, text, at, after), after, cursor)

    return put


def _put_lines(
    state: Editing, text: list[str], at: int, count: int, behind: bool
) -> Move:
    """Write the lines of the register below the line of *at*, or above it.

    A field of one line has no other line, so the text goes to its end or
    its start with no line feed.
    """
    feed = [] if state.single else ["\n"]
    block = t.split(state.register.text)
    lines = block + (feed + block) * (count - 1)
    if behind:
        end = t.line_end(text, at)
        after = text[:end] + feed + lines + text[end:]
        there = end + len(feed)
    else:
        there = t.line_start(text, at)
        after = text[:there] + lines + feed + text[there:]
    cursor = t.first_word(after, there) if feed else there
    return Move(_written(state, text, at, after), after, cursor)


def _undo(state: Editing, text: list[str], at: int, command: Command) -> Move:
    back = state.undo[-command.times :]
    if not back:
        return Move(state, text, at)
    was, there = back[0]
    parts = t.split(was)
    state = replace(state, undo=state.undo[: -len(back)])
    return Move(state, parts, t.on_character(parts, t.index_of(parts, there)))


EDITS: dict[str, Edit] = {
    "r": _replace,
    "~": _swap_case,
    "p": _put(behind=True),
    "P": _put(behind=False),
    "u": _undo,
}

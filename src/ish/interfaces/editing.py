"""The keys of the normal mode of Vim, as pure rules on the text of a field.

A field is the insert mode. Esc goes to the normal mode, where a letter is
a command and types nothing. Each rule takes the text, the cursor, and one
key, and gives the text and the cursor after it. A key that acts on the
window, such as ``gg``, gives the name of an action, and the window runs
it. ``j`` and ``k`` move between the lines of the text. From the last or
the first line they give an action such as ``move(3)`` or ``move(-1)``,
with the lines that the text lacks.

This module runs a command. The package ``_editing`` beside it holds the
tables of the motions, the objects, the operators, and the edits.

``assets/editing.js`` holds the same rules for a browser, in the same
order. The cases of ``tests/unit/interfaces/editing_cases.json`` hold both
to one answer. A cursor counts characters from 0. In the normal mode it
stands on a character, and on an empty line it stands at the start of that
line.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from os.path import commonprefix

from ish.interfaces._editing import text as t
from ish.interfaces._editing.edits import EDITS
from ish.interfaces._editing.keys import INSERTS, NORMAL, REPEAT, read
from ish.interfaces._editing.motions import (
    AGAIN,
    FINDS,
    MOTIONS,
    Asked,
    Place,
    repeated,
    whole_lines,
)
from ish.interfaces._editing.objects import OBJECTS, Span
from ish.interfaces._editing.operators import OPERATORS, region
from ish.interfaces._editing.state import (
    UNDO_DEPTH,
    Change,
    Command,
    Editing,
    Move,
    changed,
    insert,
    kept,
    times,
)

__all__ = [
    "NORMAL",
    "UNDO_DEPTH",
    "Editing",
    "Step",
    "filled",
    "leave_insert",
    "pause_insert",
    "press",
    "sent",
]


@dataclass(frozen=True, slots=True)
class Step:
    """What one key gives: the state, the field after it, and an action."""

    state: Editing
    text: str
    cursor: int
    action: str | None = None


def _place(
    state: Editing, text: Sequence[str], at: int, command: Command
) -> tuple[Editing, Place | None]:
    """Return the state and the place of the motion of *command*, or None.

    A find leaves its key and its character in the state, for ; and ,.
    """
    key, character, again = command.key, command.character, command.key in AGAIN
    if again:
        if state.find is None:
            return state, None
        key, character = repeated(state.find, key)
    elif key in FINDS:
        state = replace(state, find=(key, character))
    motion = whole_lines if key == command.operator else MOTIONS[key]
    asked = Asked(text, at, command.times, command.operator, character, again)
    return state, motion(asked)


def _move(state: Editing, text: list[str], at: int, command: Command) -> Move:
    """Return the step of a motion with no operator."""
    state, place = _place(state, text, at, command)
    if place is None:
        return Move(state, text, at)
    action = f"move({place.beyond})" if place.beyond else None
    return Move(state, text, t.on_character(text, place.at), action)


def _between(at: int, place: Place) -> Span | None:
    """Return the span from *at* to *place*, or None when it was not reached."""
    if not place.reached:
        return None
    first, last = sorted((at, place.at))
    return Span(first, last, place.inclusive, place.by_line)


def _operate(state: Editing, text: list[str], at: int, command: Command) -> Move:
    """Return the step of an operator with its motion, its object, or its lines."""
    if command.key in OBJECTS:
        span = OBJECTS[command.key](text, at, command.times)
    else:
        state, place = _place(state, text, at, command)
        span = None if place is None else _between(at, place)
        if place is not None and span is None:
            # As Vim, the cursor goes where the motion stopped.
            at = place.at
    if span is None:
        return Move(state, text, at)
    taken = region(text, span, command.operator)
    done = OPERATORS[command.operator](state, text, span.first, taken)
    if command.operator == "y":
        return done
    return replace(done, state=replace(done.state, last=Change(command)))


def _insert(state: Editing, text: list[str], at: int, command: Command) -> Move:
    """Return the step of a key that goes to the insert mode."""
    at = max(0, min(at, len(text)))
    end = t.line_end(text, at)
    there = {
        "a": min(end, at + 1),
        "A": end,
        "I": t.after_blanks(text, t.line_start(text, at)),
    }.get(command.key, at)
    state = replace(state, last=Change(command))
    return insert(state, kept(text, there), text, there)


def _edit(state: Editing, text: list[str], at: int, command: Command) -> Move:
    """Return the step of an edit, or of nothing when it has nothing to act on."""
    done = EDITS[command.key](state, text, at, command)
    if done is None:
        return Move(state, text, at)
    if command.key == "u":
        return done
    return replace(done, state=replace(done.state, last=Change(command)))


def _repeat(state: Editing, text: list[str], at: int, count: int) -> Move:
    """Return the step of ``.``: the last change again, with its typed text.

    A *count* takes the place of the count of the change. The find of ; and
    , stays the one that the person typed.
    """
    if state.last is None:
        return Move(state, text, at)
    command, typed = state.last.command, state.last.typed
    command = replace(command, count=count or command.count)
    done = _obey(state, text, at, command)
    if done.action == "insert":
        after = "".join([*done.text[: done.at], typed, *done.text[done.at :]])
        cursor = t.offset(done.text, done.at) + len(typed)
        step = leave_insert(done.state, after, cursor)
        parts = t.split(step.text)
        done = Move(step.state, parts, t.index_of(parts, step.cursor))
    return replace(done, state=replace(done.state, find=state.find))


def _obey(state: Editing, text: list[str], at: int, command: Command) -> Move:
    """Return the step of a whole command of the field or of the window."""
    if command.key in INSERTS and not command.operator:
        return _insert(state, text, at, command)
    here = t.on_character(text, at)
    if command.operator:
        return _operate(state, text, here, command)
    if command.key == REPEAT:
        return _repeat(state, text, here, command.count)
    if command.key in EDITS:
        return _edit(state, text, here, command)
    if command.key in MOTIONS or command.key in AGAIN:
        return _move(state, text, here, command)
    return Move(state, text, at, _action(command))


def _action(command: Command) -> str:
    """Return the action of a key of the window. A count moves that many rows."""
    action = NORMAL[command.key]
    if action.startswith("move("):
        return action.replace("1", str(command.times))
    return action


def press(
    state: Editing, text: str, cursor: int, key: str, *, typing: bool = True
) -> Step:
    """Return what one key of the normal mode gives.

    *typing* is False while another widget than the field has the focus.
    A key then edits nothing and moves no cursor, apart from a key that
    goes to the insert mode.

    Keep the keys of a command until its last key. Esc cancels them, and so
    does another key after an operator, as in Vim. Another key that ends no
    chord drops the first key, and acts alone: g then j moves.
    """
    command = read(state.pending, key, typing)
    if not isinstance(command, Command):
        return Step(replace(state, pending=command or ""), text, cursor)
    state = replace(state, pending="")
    if not typing and command.key not in INSERTS:
        return Step(state, text, cursor, _action(command))
    parts = t.split(text)
    at = t.index_of(parts, cursor)
    move = _obey(state, parts, at, command)
    # A key that leaves the cursor keeps it, inside a character too.
    there = cursor
    if move.text is not parts or move.at != at:
        there = t.offset(move.text, move.at)
    return Step(move.state, "".join(move.text), there, move.action)


def _typed(began: tuple[str, int], text: str) -> str:
    """Return what the person typed since *began*, the text and the cursor then.

    When the person also changed the text around it, return the part that
    is new.
    """
    before, cursor = began
    head, tail = before[:cursor], before[cursor:]
    if not (len(text) >= len(before) and text.startswith(head) and text.endswith(tail)):
        head = commonprefix([before, text])
        rest = min(len(before), len(text)) - len(head)
        ends = [part[::-1][:rest] for part in (before, text)]
        tail = commonprefix(ends)
    return text[len(head) : len(text) - len(tail)]


def pause_insert(state: Editing, text: str) -> Editing:
    """Return the normal mode of a field that the person left, with its cursor.

    Keep the change of the insert mode as one step of ``u``, and the typed
    text for ``.``.
    """
    if not state.normal and state.since is not None:
        command = Command("i") if state.last is None else state.last.command
        last = Change(command, _typed(state.began, text))
        state = replace(changed(state, state.since, text), last=last)
    return replace(state, normal=True, pending="", since=None)


def leave_insert(state: Editing, text: str, cursor: int) -> Step:
    """Return the step of Esc in the insert mode, with the cursor one back.

    After a count and a key such as i, write the typed text that often.
    """
    inserting, state = not state.normal, pause_insert(state, text)
    if inserting and state.last is not None:
        command, typed = state.last.command, state.last.typed
        if command.key in INSERTS and not command.operator:
            more = typed * (times(len(typed), command.times) - 1)
            text = text[:cursor] + more + text[cursor:]
            cursor += len(more)
    parts = t.split(text)
    at = t.index_of(parts, cursor)
    if inserting:
        at = max(t.line_start(parts, at), at - 1)
    return Step(state, text, t.offset(parts, t.on_character(parts, at)))


def filled(state: Editing, text: str, cursor: int) -> Editing:
    """Return *state* for a field whose text the program wrote.

    ``u`` starts again from that text, so it cannot bring back a text that
    the field held before. ``.`` in the insert mode does too. The register
    and the last find stay.
    """
    return replace(
        state,
        pending="",
        undo=(),
        since=None if state.normal else (text, cursor),
        began=(text, cursor),
        last=state.last if state.normal else None,
    )


def sent(state: Editing) -> Editing:
    """Return *state* for the empty field after its text was sent."""
    return filled(state, "", 0)

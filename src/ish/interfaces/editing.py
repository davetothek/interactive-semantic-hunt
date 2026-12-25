"""The keys of the normal mode of Vim, as pure rules on the text of a field.

A field is the insert mode. Esc goes to the normal mode, where a letter is
a command and types nothing. Each rule takes the text, the cursor, and one
key, and gives the text and the cursor after it. A key that acts on the
window, such as ``gg``, gives the name of an action, and the window runs
it. ``j`` and ``k`` move between the lines of the text, and give
``move(1)`` or ``move(-1)`` from the last or the first line.

``assets/editing.js`` holds the same rules for a browser. The cases of
``tests/unit/interfaces/editing_cases.json`` hold both to one answer. A
cursor counts characters from 0. In the normal mode it stands on a
character, and on an empty line it stands at the start of that line.
"""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, replace

# The action of each key and each chord of the window in the normal mode.
# A letter is its character, and another key is its name in Textual.
NORMAL = {
    "j": "move(1)",
    "k": "move(-1)",
    "gg": "top",
    "G": "bottom",
    "ctrl+d": "page(1)",
    "ctrl+u": "page(-1)",
    "J": "aside(1)",
    "K": "aside(-1)",
    "]f": "file(1)",
    "[f": "file(-1)",
    "o": "open",
    "yy": "copy",
    "i": "insert",
    "a": "insert",
    "I": "insert",
    "A": "insert",
    "/": "insert",
    "q": "quit",
    "escape": "cancel",
    "?": "keys",
}

# The motions that ``d`` and ``c`` take.
TARGETS = ("w", "b", "e", "$", "0")

# The chords of two keys. A chord of ``d`` or ``c`` edits the text.
CHORDS = ("gg", "yy", "]f", "[f")
OPERATORS = ("d", "c")

# The count of changes that ``u`` can take back.
UNDO_DEPTH = 100

# Where the cursor goes after a delete of whole lines.
COLUMN = "column"
WORD = "word"

# The blank characters, which ``editing.js`` holds too. A language has its
# own set, so neither file asks its language.
BLANKS = frozenset(
    "\t\n\v\f\r \u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff"
    + "".join(map(chr, range(0x2000, 0x200B)))
)


@dataclass(frozen=True, slots=True)
class Editing:
    """The state of the field between two keys."""

    normal: bool = False
    # The first key of a chord, such as the g of gg, until the next key.
    pending: str = ""
    # The text and the cursor before each change, the last change last.
    undo: tuple[tuple[str, int], ...] = ()
    # The text and the cursor where the insert mode started, or None.
    since: tuple[str, int] | None = ("", 0)


@dataclass(frozen=True, slots=True)
class Step:
    """What one key gives: the state, the field after it, and an action."""

    state: Editing
    text: str
    cursor: int
    action: str | None = None


def _split(text: str) -> list[str]:
    """Return the characters of *text*, each with its combining marks."""
    parts: list[str] = []
    for character in text:
        mark = unicodedata.category(character).startswith("M")
        if mark and parts and parts[-1] != "\n":
            parts[-1] += character
        else:
            parts.append(character)
    return parts


def _index(parts: Sequence[str], cursor: int) -> int:
    """Return which of *parts* holds the code point *cursor*."""
    for index, part in enumerate(parts):
        cursor -= len(part)
        if cursor < 0:
            return index
    return len(parts)


def _offset(parts: Sequence[str], index: int) -> int:
    """Return the code point where the part *index* starts."""
    return sum(map(len, parts[:index]))


# The rules below take the characters of a text as a list, one string for
# each character with its marks. A position counts those characters.


def _line_start(text: Sequence[str], at: int) -> int:
    """Return where the line of *at* starts."""
    while at > 0 and text[at - 1] != "\n":
        at -= 1
    return at


def _line_end(text: Sequence[str], at: int) -> int:
    """Return where the line of *at* ends, at its line feed."""
    while at < len(text) and text[at] != "\n":
        at += 1
    return at


def _on_character(text: Sequence[str], at: int) -> int:
    """Return *at* as the normal mode holds it: on a character of its line."""
    at = max(0, min(at, len(text)))
    return max(_line_start(text, at), min(at, _line_end(text, at) - 1))


def _kind(text: Sequence[str], at: int) -> int:
    """Return the class at *at*: blank, a part of a word, or a sign."""
    if at >= len(text) or text[at][0] in BLANKS:
        return 0
    return 1 if text[at][0].isalnum() or text[at][0] == "_" else 2


def _is_end(text: Sequence[str], at: int) -> bool:
    """Return True at the end of a line."""
    return at >= len(text) or text[at] == "\n"


def _is_empty_line(text: Sequence[str], at: int) -> bool:
    """Return True where an empty line stands, which is a word to w and b."""
    return _line_start(text, at) == at and _is_end(text, at)


def _next_word(text: Sequence[str], at: int, operator: bool) -> int:
    """Return where w puts the cursor from *at*.

    For an *operator*, stop at the end of the line that the word leaves.
    """
    kind = _kind(text, at)
    if at >= len(text):
        return at

    def step(there: int) -> tuple[int, bool]:
        over = text[there] == "\n"
        return there + 1, operator and (over or _is_end(text, there + 1))

    at, stop = step(at)
    while not stop and kind and _kind(text, at) == kind:
        at, stop = step(at)
    while not stop and not _kind(text, at):
        if at >= len(text) or _is_empty_line(text, at):
            break
        at, stop = step(at)
    return at


def _previous_word(text: Sequence[str], at: int) -> int:
    """Return where b puts the cursor from *at*."""
    at -= 1
    while at > 0 and not _kind(text, at) and not _is_empty_line(text, at):
        at -= 1
    if at <= 0:
        return 0
    if kind := _kind(text, at):
        while at > 0 and _kind(text, at - 1) == kind:
            at -= 1
    return at


def _word_end(text: Sequence[str], at: int, stay: bool = False) -> int:
    """Return where e puts the cursor from *at*.

    With *stay*, as cw does, the last character of a word is its own end.
    """
    if at >= len(text):
        return at
    kind = _kind(text, at)
    at += 1
    if not (kind and _kind(text, at) == kind):
        if stay and kind:
            return at - 1
        while not _kind(text, at):
            if at >= len(text):
                return at
            at += 1
        kind = _kind(text, at)
    while _kind(text, at) == kind:
        at += 1
    return at - 1


def _after_blanks(text: Sequence[str], at: int) -> int:
    """Return the first position at or after *at* that is not blank in the line."""
    while not _is_end(text, at) and not _kind(text, at):
        at += 1
    return at


def _first_word(text: Sequence[str], at: int) -> int:
    """Return the first character of the line of *at* that is not blank."""
    return _on_character(text, _after_blanks(text, _line_start(text, at)))


def _motion(text: Sequence[str], at: int, key: str) -> int | None:
    """Return where the motion *key* puts the cursor, or None for another key."""
    start, end = _line_start(text, at), _line_end(text, at)
    match key:
        case "h":
            return max(start, at - 1)
        case "l":
            return _on_character(text, min(end, at + 1))
        case "w":
            return _on_character(text, _next_word(text, at, False))
        case "b":
            return _on_character(text, _previous_word(text, at))
        case "e":
            return _on_character(text, _word_end(text, at))
        case "0":
            return start
        case "^":
            return _first_word(text, at)
        case "$":
            return _on_character(text, end)
    return None


def _line_move(text: Sequence[str], at: int, down: bool) -> int | None:
    """Return *at* a line down or up, or None from the last or the first line."""
    start, end = _line_start(text, at), _line_end(text, at)
    if (down and end == len(text)) or (not down and start == 0):
        return None
    other = end + 1 if down else _line_start(text, start - 1)
    return _on_character(text, min(other + at - start, _line_end(text, other)))


def _span(
    text: Sequence[str], at: int, operator: str, target: str
) -> tuple[int, int, bool]:
    """Return the two ends of *target*, and whether it takes the last one."""
    start, end = _line_start(text, at), _line_end(text, at)
    if target == "0":
        return start, at, False
    if target == "$":
        return at, max(at, end - 1), True
    if target == "b":
        return _previous_word(text, at), at, False
    # cw changes to the end of the word, as in Vim.
    blank = _is_end(text, at) or text[at] in (" ", "\t")
    inclusive = target == "e" or (operator == "c" and not blank)
    if target == "e":
        there = _word_end(text, at)
    elif inclusive:
        there = _word_end(text, at, stay=True)
    else:
        there = _next_word(text, at, True)
    if there > at and _is_end(text, there) and there > _line_start(text, there):
        return at, there - 1, True
    return at, there, inclusive


def _region(
    text: Sequence[str], at: int, operator: str, target: str
) -> tuple[int, int, str]:
    """Return what *operator* takes: its start, its end, and how.

    The third value is empty for characters. For whole lines it says where
    the cursor goes, as in Neovim: ``column`` or ``word``.
    """
    if target == operator:
        return _line_start(text, at), _line_end(text, at), WORD
    first, last, inclusive = _span(text, at, operator, target)
    indented = first <= _after_blanks(text, _line_start(text, first))
    # As Vim, a motion that ends at the start of a later line ends on the
    # line before, and takes whole lines from the indent of the first.
    if not inclusive and _line_start(text, last) == last > _line_end(text, first):
        last -= 1
        if indented:
            return _line_start(text, first), last, WORD
        if last > _line_start(text, last):
            last, inclusive = last - 1, True
    stop = min(last + inclusive, _line_end(text, last))
    # As Vim, a delete over lines that leaves blanks alone takes the lines.
    if (
        operator == "d"
        and indented
        and _line_start(text, first) != _line_start(text, last)
        and _is_end(text, _after_blanks(text, stop))
    ):
        return _line_start(text, first), _line_end(text, last), COLUMN
    return first, stop, ""


def _changed(state: Editing, before: tuple[str, int], text: str) -> Editing:
    """Return *state* with *before* to undo to, when the text changed."""
    if text == before[0]:
        return state
    return replace(state, undo=(*state.undo, before)[-UNDO_DEPTH:])


def _kept(text: Sequence[str], at: int) -> tuple[str, int]:
    """Return the text and the cursor as ``u`` keeps them."""
    return "".join(text), _offset(text, at)


# A step inside the rules holds the list and a position in it. ``press()``
# gives the text and the cursor of the field.


@dataclass(frozen=True, slots=True)
class _Move:
    state: Editing
    text: list[str]
    at: int
    action: str | None = None


def _insert(state: Editing, before: tuple[str, int], text: list[str], at: int) -> _Move:
    """Return the step that starts the insert mode, which undoes to *before*."""
    inserting = replace(state, normal=False, since=before)
    return _Move(inserting, text, at, "insert")


def _operate(
    state: Editing, text: list[str], at: int, operator: str, target: str
) -> _Move | None:
    """Return the step of the chord *operator* and *target*, or None."""
    if target != operator and target not in TARGETS:
        return None
    if target == "b" and not at:
        # b has nowhere to go, so the chord does nothing.
        return _Move(state, text, at)
    before = _kept(text, at)
    first, last, lines = _region(text, at, operator, target)
    if operator == "c":
        return _insert(state, before, text[:first] + text[last:], first)
    if not lines:
        after = text[:first] + text[last:]
        there = _on_character(after, first)
    else:
        if last < len(text):
            after = text[:first] + text[last + 1 :]
        else:
            after = text[: max(0, first - 1)]
        line = _line_start(after, min(first, len(after)))
        # A motion that takes lines goes where Neovim puts the cursor.
        if lines == WORD:
            there = _first_word(after, line)
        else:
            column = at - _line_start(text, at)
            there = _on_character(after, min(line + column, _line_end(after, line)))
    return _Move(_changed(state, before, "".join(after)), after, there)


def _command(state: Editing, text: list[str], at: int, key: str) -> _Move | None:
    """Return the step of a key that edits the text or moves the cursor, or None."""
    at = _on_character(text, at)
    if (moved := _motion(text, at, key)) is not None:
        return _Move(state, text, moved)
    start, end = _line_start(text, at), _line_end(text, at)
    before = _kept(text, at)

    def cut(after: list[str]) -> _Move:
        changed = _changed(state, before, "".join(after))
        return _Move(changed, after, _on_character(after, at))

    match key:
        case "j" | "k":
            moved = _line_move(text, at, key == "j")
            return None if moved is None else _Move(state, text, moved)
        case "x":
            return cut(text[:at] + text[at + 1 :] if start < end else text)
        case "D":
            return cut(text[:at] + text[end:])
        case "C":
            return _insert(state, before, text[:at] + text[end:], at)
        case "u":
            if not state.undo:
                return _Move(state, text, at)
            was, there = state.undo[-1]
            back = replace(state, undo=state.undo[:-1])
            parts = _split(was)
            return _Move(back, parts, _on_character(parts, _index(parts, there)))
    return None


def _enter(state: Editing, text: list[str], at: int, key: str) -> _Move:
    """Return the step of a key that goes to the insert mode."""
    at = max(0, min(at, len(text)))
    end = _line_end(text, at)
    there = {
        "a": min(end, at + 1),
        "A": end,
        "I": _after_blanks(text, _line_start(text, at)),
    }.get(key, at)
    return _insert(state, _kept(text, at), text, there)


def _run(state: Editing, text: list[str], at: int, key: str, typing: bool) -> _Move:
    """Return what ``press()`` gives, on the list of characters."""
    first = state.pending
    state = replace(state, pending="")
    same = _Move(state, text, at)
    if first and key == "escape":
        return same
    chord = first + key
    if first in OPERATORS:
        here = _on_character(text, at)
        return _operate(state, text, here, first, key) or same
    if chord in CHORDS:
        return replace(same, action=NORMAL[chord])
    starts = any(name.startswith(chord) for name in CHORDS)
    if starts or (typing and chord in OPERATORS):
        return replace(same, state=replace(state, pending=chord))
    if first:
        return _run(state, text, at, key, typing)
    action = NORMAL.get(chord)
    if action == "insert":
        return _enter(state, text, at, key)
    if typing and (move := _command(state, text, at, key)) is not None:
        return move
    return replace(same, action=action)


def press(
    state: Editing, text: str, cursor: int, key: str, *, typing: bool = True
) -> Step:
    """Return what one key of the normal mode gives.

    *typing* is False while another widget than the field has the focus.
    A key then edits nothing and moves no cursor, apart from a key that
    goes to the insert mode.

    Keep the first key of a chord until the next key ends it. Esc cancels
    the chord, and so does another key after ``d`` or ``c``, as in Vim.
    Another key that ends no chord drops the first key, and acts alone:
    g then j moves.
    """
    parts = _split(text)
    move = _run(state, parts, _index(parts, cursor), key, typing)
    # A key that leaves the cursor keeps it, inside a character too.
    if move.text is parts and move.at == _index(parts, cursor):
        there = cursor
    else:
        there = _offset(move.text, move.at)
    return Step(move.state, "".join(move.text), there, move.action)


def pause_insert(state: Editing, text: str) -> Editing:
    """Return the normal mode of a field that the person left, with its cursor.

    Keep the change of the insert mode as one step of ``u``.
    """
    if not state.normal and state.since is not None:
        state = _changed(state, state.since, text)
    return replace(state, normal=True, pending="", since=None)


def leave_insert(state: Editing, text: str, cursor: int) -> Step:
    """Return the step of Esc in the insert mode, with the cursor one back."""
    parts = _split(text)
    at = _index(parts, cursor)
    if not state.normal:
        at = max(_line_start(parts, at), at - 1)
    there = _offset(parts, _on_character(parts, at))
    return Step(pause_insert(state, text), text, there)


def filled(state: Editing, text: str, cursor: int) -> Editing:
    """Return *state* for a field whose text the program wrote.

    ``u`` starts again from that text, so it cannot bring back a text that
    the field held before.
    """
    since = None if state.normal else (text, cursor)
    return Editing(normal=state.normal, since=since)


def sent(state: Editing) -> Editing:
    """Return *state* for the empty field after its text was sent."""
    return filled(state, "", 0)

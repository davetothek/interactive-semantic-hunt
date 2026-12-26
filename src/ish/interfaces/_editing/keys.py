"""The keys of the normal mode: which keys make a whole command.

A command is a count, an operator with a count of its own, and the keys of
a motion, an object, or an edit. The tables of the other modules say which
keys there are. ``read()`` takes the keys so far and one more.
"""

import re

from ish.interfaces._editing.edits import EDITS
from ish.interfaces._editing.motions import AGAIN, FINDS, MOTIONS
from ish.interfaces._editing.objects import OBJECTS
from ish.interfaces._editing.operators import OPERATORS
from ish.interfaces._editing.state import Command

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

# The keys that go to the insert mode.
INSERTS = tuple(key for key, action in NORMAL.items() if action == "insert")

# The key that runs the last change again.
REPEAT = "."

# The keys that stand for an operator with a motion, as in Vim. Y takes
# the line, because yy is a key of the window.
SHORT = {
    "x": ("d", "l"),
    "X": ("d", "h"),
    "D": ("d", "$"),
    "C": ("c", "$"),
    "s": ("c", "l"),
    "S": ("c", "c"),
    "Y": ("y", "y"),
}

# The keys that wait for any character.
WAITING = (*FINDS, "r")

# The most that a count says, so a long run of digits stops no program.
MAX_COUNT = 9999

# The keys that act after an operator, and the ones that act with none.
_AFTER_OPERATOR = frozenset((*MOTIONS, *AGAIN, *OBJECTS))
_ALONE = frozenset((*NORMAL, *MOTIONS, *AGAIN, *OPERATORS, *SHORT, *EDITS, REPEAT))
_OF_THE_WINDOW = frozenset(NORMAL)

# A count, an operator, a count, and the first key of a chord.
_COUNT = "([1-9][0-9]*)?"
_PENDING = re.compile(f"{_COUNT}([{''.join(OPERATORS)}]?){_COUNT}(.*)", re.DOTALL)


def _count(outer: str | None, inner: str | None) -> int:
    """Return the count of a command, the product of both, or 0 for none."""
    if not outer and not inner:
        return 0
    return min(MAX_COUNT, int(outer or 1) * int(inner or 1))


def read(pending: str, key: str, typing: bool) -> Command | str | None:
    """Return the command that *key* ends, or the keys that wait for more.

    Return None for a key that does nothing, or that cancels the keys
    before it. With *typing* False, only the keys of the window count.
    """
    found = _PENDING.fullmatch(pending)
    assert found is not None
    outer, operator, inner, first = found.groups()
    if pending and key == "escape":
        return None
    if first in WAITING:
        if len(key) != 1:
            return None
        return Command(first, _count(outer, inner), operator, key)
    digits = inner if operator else outer
    if not first and key in tuple("0123456789") and (digits or key != "0"):
        number = str(min(MAX_COUNT, int((digits or "") + key)))
        return (outer or "") + operator + number if operator else number
    count = _count(outer, inner)
    name = first + key
    if operator + name in NORMAL:
        return Command(operator + name, count)
    if operator:
        known = _AFTER_OPERATOR | {operator} if typing else frozenset()
    else:
        known = _ALONE if typing else _OF_THE_WINDOW
    waits = name in WAITING or (name in OPERATORS and not operator)
    if (waits and name in known) or _starts_a_chord(name, known):
        return pending + key
    if name in SHORT and name in known:
        operator, name = SHORT[name]
        return Command(name, count, operator)
    if name in known:
        return Command(name, count, operator)
    if typing and operator:
        return None
    # A key that ends no chord acts alone.
    return read("", key, typing) if pending else None


def _starts_a_chord(name: str, keys: frozenset[str]) -> bool:
    """Return True for the first of two keys. ``ctrl+d`` is the name of one key."""
    return any(len(chord) == 2 and chord[0] == name for chord in keys)

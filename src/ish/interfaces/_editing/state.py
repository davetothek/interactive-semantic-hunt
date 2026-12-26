"""The state of the field between two keys, and what a key does to it."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from ish.interfaces._editing import text as t
from ish.interfaces._editing.motions import Find

# The count of changes that ``u`` can take back.
UNDO_DEPTH = 100

# The most characters that a count writes, so no count fills the memory.
MAX_WRITTEN = 100_000


@dataclass(frozen=True, slots=True)
class Command:
    """One whole command."""

    key: str
    # 0 with no count.
    count: int = 0
    operator: str = ""
    # The character that f, F, t, T, or r waited for.
    character: str = ""

    @property
    def times(self) -> int:
        """Return the count, which is 1 when the person typed none."""
        return max(1, self.count)


@dataclass(frozen=True, slots=True)
class Register:
    """The text that the last ``d``, ``c``, or ``y`` took, and if it took lines.

    It stays in the state of the field. The clipboard never gets it, and
    ``repr`` leaves the text out, so no log can hold it.
    """

    text: str = field(default="", repr=False)
    lines: bool = False


@dataclass(frozen=True, slots=True)
class Change:
    """The last change, for ``.``: its command, and the text typed after it."""

    command: Command
    typed: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class Editing:
    """The state of the field between two keys."""

    normal: bool = False
    # Whether the field holds one line, so a put writes no line feed.
    single: bool = False
    # The keys of a command so far, such as d2i, until its last key.
    pending: str = ""
    # The text and the cursor before each change, the last change last.
    undo: tuple[tuple[str, int], ...] = ()
    # The text and the cursor that u goes back to after the insert mode, or
    # None in the normal mode.
    since: tuple[str, int] | None = ("", 0)
    # The text and the cursor where the person began to type.
    began: tuple[str, int] = ("", 0)
    register: Register = Register()
    # The last f, F, t, or T with its character, for ; and , to repeat.
    find: Find | None = None
    last: Change | None = None


@dataclass(frozen=True, slots=True)
class Move:
    """What a key gives inside the rules: the characters, and a position."""

    state: Editing
    text: list[str]
    at: int
    action: str | None = None


def kept(text: Sequence[str], at: int) -> tuple[str, int]:
    """Return the text and the cursor as ``u`` keeps them."""
    return "".join(text), t.offset(text, at)


def changed(state: Editing, before: tuple[str, int], text: str) -> Editing:
    """Return *state* with *before* to undo to, when the text changed."""
    if text == before[0]:
        return state
    return replace(state, undo=(*state.undo, before)[-UNDO_DEPTH:])


def insert(state: Editing, before: tuple[str, int], text: list[str], at: int) -> Move:
    """Return the step that starts the insert mode, which undoes to *before*."""
    inserting = replace(state, normal=False, since=before, began=kept(text, at))
    return Move(inserting, text, at, "insert")


def times(size: int, count: int) -> int:
    """Return how often a count writes a text of *size* characters, at least once."""
    return max(1, min(count, MAX_WRITTEN // max(1, size)))

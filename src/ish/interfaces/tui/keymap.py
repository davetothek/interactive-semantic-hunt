"""The keymaps of the picker and the chat: ``standard``, and ``vim``.

``standard`` keeps the query or the question field ready for typing at
all times. ``vim`` adds a normal mode. The field is the insert mode, and
Esc goes to the normal mode, where a letter is a command, not a
character. Both windows read the same keys, and each window gives each
action its own meaning.

``q`` quits both windows. Esc of the normal mode runs ``cancel``, apart
from ``quit``: the picker ends, as fzf ends on Esc, and the chat names
the key that quits. Esc is the key a person of Vim presses most, so it
must not end a chat.
"""

from dataclasses import replace
from enum import Enum
from typing import cast

from textual._ansi_sequences import ANSI_SEQUENCES_KEYS

from ish.interfaces import editing
from ish.interfaces.editing import NORMAL, Editing, Step
from ish.settings import KEYMAPS

__all__ = [
    "INSERT_GLYPH",
    "KEYMAPS",
    "NORMAL",
    "NORMAL_GLYPH",
    "STANDARD",
    "VIM",
    "Modes",
    "name_alt_enter",
]

STANDARD = "standard"
VIM = "vim"

# The prompt of the field in each mode. The normal mode points back.
INSERT_GLYPH = "❯"
NORMAL_GLYPH = "❮"


class Modes:
    """The keymap of a window, and the mode of the field under ``vim``."""

    def __init__(self, keymap: str, *, single: bool = True) -> None:
        """Start in the insert mode. A *single* field holds one line."""
        self.keymap = keymap
        self.state = Editing(single=single)
        # The text and the cursor where the last pending key was typed.
        self._held = ("", 0)

    @property
    def vim(self) -> bool:
        """Return True under the keymap ``vim``."""
        return self.keymap == VIM

    @property
    def normal(self) -> bool:
        """Return True in the normal mode."""
        return self.state.normal

    @normal.setter
    def normal(self, value: bool) -> None:
        self.state = replace(self.state, normal=value)

    @property
    def inserts(self) -> bool:
        """Return True in the insert mode of ``vim``, whose cursor is a beam."""
        return self.vim and not self.normal

    @property
    def pending(self) -> str:
        """Return the keys of a command that waits for its next key, such as d2i."""
        return self.state.pending

    @pending.setter
    def pending(self, value: str) -> None:
        self.state = replace(self.state, pending=value)

    def use(self, keymap: str) -> None:
        """Change to *keymap*, in the insert mode."""
        self.keymap = keymap
        self.state = Editing(single=self.state.single)

    def press(
        self,
        key: str,
        character: str | None,
        text: str = "",
        cursor: int = 0,
        *,
        typing: bool = True,
    ) -> Step:
        """Return what a key of the normal mode gives, as ``editing.press()``."""
        token = character if character and character.isprintable() else key
        # A chord goes on only where its first key was.
        if self.pending and self._held != (text, cursor):
            self.pending = ""
        step = editing.press(self.state, text, cursor, token, typing=typing)
        self.state = step.state
        self._held = (step.text, step.cursor)
        return step

    def leave(self, text: str, cursor: int) -> Step:
        """Go to the normal mode on Esc, and return what the field then holds."""
        step = editing.leave_insert(self.state, text, cursor)
        self.state = step.state
        return step

    def pause(self, text: str) -> None:
        """Go to the normal mode as the field loses the focus."""
        self.state = editing.pause_insert(self.state, text)

    def filled(self, text: str, cursor: int) -> None:
        """Start ``u`` again from *text*, which the program wrote."""
        self.state = editing.filled(self.state, text, cursor)

    def sent(self) -> None:
        """Forget what ``u`` can take back, as the field sends its text."""
        self.state = editing.sent(self.state)

    @property
    def glyph(self) -> str:
        """Return the prompt of the field in the current mode."""
        return NORMAL_GLYPH if self.normal else INSERT_GLYPH

    @property
    def label(self) -> str:
        """Return the mode as Vim names it, or nothing under ``standard``."""
        if not self.vim:
            return ""
        return "-- NORMAL --" if self.normal else "-- INSERT --"


class _Unnamed(Enum):
    """A key that the ``Keys`` of Textual do not name."""

    ALT_ENTER = "alt+enter"


def name_alt_enter() -> None:
    """Let Textual read Escape and Enter in one write as alt+enter.

    A terminal with no kitty keyboard protocol sends alt+Enter so, and tmux
    does in every terminal. The key table of Textual does not hold the two
    bytes. It then drops the alt and reads Enter, which sends a question that
    is not ready. Escape and a later Enter stay two keys.
    """
    table = cast("dict[str, tuple[Enum, ...]]", ANSI_SEQUENCES_KEYS)
    table["\x1b\r"] = (_Unnamed.ALT_ENTER,)

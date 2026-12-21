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

STANDARD = "standard"
VIM = "vim"
KEYMAPS = (STANDARD, VIM)

# The action of each key and each chord of the normal mode. A letter is
# its character, and another key is its name in Textual.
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
    "/": "insert",
    "q": "quit",
    "escape": "cancel",
    "?": "keys",
}

# The chords of two keys.
CHORDS = ("gg", "yy", "]f", "[f")

# The prompt of the field in each mode. The normal mode points back.
INSERT_GLYPH = "❯"
NORMAL_GLYPH = "❮"


class Modes:
    """The keymap of a window, and the mode of the field under ``vim``."""

    def __init__(self, keymap: str) -> None:
        self.keymap = keymap
        self.normal = False
        # The first key of a chord, such as the g of gg, until the next key.
        self.pending = ""

    @property
    def vim(self) -> bool:
        """Return True under the keymap ``vim``."""
        return self.keymap == VIM

    def use(self, keymap: str) -> None:
        """Change to *keymap*, in the insert mode."""
        self.keymap = keymap
        self.normal = False
        self.pending = ""

    def press(self, key: str, character: str | None) -> str | None:
        """Return the action of a key of the normal mode, or None.

        Keep the first key of a chord, and return None until the next
        key ends it. Esc then cancels the chord, as in Vim. Another key
        that ends no chord drops the first key, and acts alone: g then j
        moves.
        """
        token = character if character and character.isprintable() else key
        chord = self.pending + token
        waited = bool(self.pending)
        self.pending = ""
        if waited and key == "escape":
            return None
        if chord in NORMAL:
            return NORMAL[chord]
        if any(name.startswith(chord) for name in CHORDS):
            self.pending = chord
            return None
        return self.press(key, character) if waited else None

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

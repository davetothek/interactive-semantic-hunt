"""Test the keymaps of the picker and the chat, apart from any window."""

import pytest
from textual._xterm_parser import XTermParser
from textual.events import Key

from ish.interfaces.tui.keymap import (
    INSERT_GLYPH,
    NORMAL,
    NORMAL_GLYPH,
    STANDARD,
    VIM,
    Modes,
)


def pressed(modes: Modes, *keys: str) -> list[str | None]:
    """Press each key, a letter as its character, and return each action."""
    return [modes.press(key, key if len(key) == 1 else None).action for key in keys]


class TestTheNormalMode:
    @pytest.mark.parametrize(
        ("keys", "action"),
        [
            (("j",), "move(1)"),
            (("k",), "move(-1)"),
            (("g", "g"), "top"),
            (("G",), "bottom"),
            (("ctrl+d",), "page(1)"),
            (("ctrl+u",), "page(-1)"),
            (("J",), "aside(1)"),
            (("K",), "aside(-1)"),
            (("]", "f"), "file(1)"),
            (("[", "f"), "file(-1)"),
            (("o",), "open"),
            (("y", "y"), "copy"),
            (("i",), "insert"),
            (("a",), "insert"),
            (("/",), "insert"),
            (("q",), "quit"),
            (("escape",), "cancel"),
            (("?",), "keys"),
        ],
    )
    def test_each_key_names_its_action(self, keys, action) -> None:
        modes = Modes(VIM)
        assert pressed(modes, *keys)[-1] == action
        assert modes.pending == ""

    def test_the_first_key_of_a_chord_waits(self) -> None:
        modes = Modes(VIM)
        assert pressed(modes, "g") == [None]
        assert modes.pending == "g"
        assert pressed(modes, "g") == ["top"]

    def test_a_key_that_ends_no_chord_acts_alone(self) -> None:
        modes = Modes(VIM)
        assert pressed(modes, "g", "j", "j") == [None, "move(1)", "move(1)"]
        assert pressed(modes, "y", "f2") == [None, None]
        assert modes.pending == ""

    def test_esc_cancels_a_chord_and_quits_nothing(self) -> None:
        modes = Modes(VIM)
        assert pressed(modes, "g", "escape", "escape") == [None, None, "cancel"]

    def test_esc_is_an_action_apart_from_quit(self) -> None:
        """Issue #374: the chat gives Esc of the normal mode a meaning of its own.

        q quits both windows. Esc ran quit too, so the chat could not keep
        Esc from ending it without taking q away.
        """
        assert NORMAL["q"] == "quit"
        assert NORMAL["escape"] not in {"quit", "interrupt"}

    def test_a_letter_of_no_chord_waits_for_nothing(self) -> None:
        """A letter that starts the name of a key, such as e, starts no chord."""
        modes = Modes(VIM)
        assert pressed(modes, "e", "j") == [None, "move(1)"]
        assert modes.pending == ""

    def test_every_chord_has_an_action(self) -> None:
        assert {"gg", "yy", "]f", "[f"} <= set(NORMAL)


class TestTheModes:
    def test_standard_names_no_mode(self) -> None:
        modes = Modes(STANDARD)
        assert not modes.vim
        assert modes.label == ""
        assert modes.glyph == INSERT_GLYPH

    def test_vim_names_its_mode_in_the_label_and_the_glyph(self) -> None:
        modes = Modes(VIM)
        assert modes.label == "-- INSERT --"
        modes.normal = True
        assert modes.label == "-- NORMAL --"
        assert modes.glyph == NORMAL_GLYPH

    def test_a_new_keymap_starts_in_the_insert_mode(self) -> None:
        modes = Modes(VIM)
        modes.normal = True
        modes.pending = "g"
        modes.use(STANDARD)
        assert (modes.keymap, modes.normal, modes.pending) == (STANDARD, False, "")


class TestCtrlJIsNotEnter:
    """A terminal sends ctrl+j as a line feed, and Enter as a carriage return."""

    def keys(self, data: str) -> list[str]:
        parser = XTermParser()
        return [event.key for event in parser.feed(data) if isinstance(event, Key)]

    def test_a_line_feed_reads_as_ctrl_j(self) -> None:
        assert self.keys("\n") == ["ctrl+j"]

    def test_a_carriage_return_reads_as_enter(self) -> None:
        assert self.keys("\r") == ["enter"]

    def test_ctrl_k_reads_as_ctrl_k(self) -> None:
        assert self.keys("\x0b") == ["ctrl+k"]


class TestCtrlSlashReadsAsOneKey:
    """ctrl+/ lists the keys where a terminal keeps F1, as GNOME Terminal does."""

    def keys(self, data: str) -> list[str]:
        parser = XTermParser()
        return [event.key for event in parser.feed(data) if isinstance(event, Key)]

    def test_the_byte_of_a_terminal_reads_as_ctrl_underscore(self) -> None:
        assert self.keys("\x1f") == ["ctrl+underscore"]

    def test_the_keyboard_protocol_of_kitty_reads_as_ctrl_slash(self) -> None:
        assert self.keys("\x1b[47;5u") == ["ctrl+slash"]

    def test_the_two_names_type_no_character(self) -> None:
        events = [e for e in XTermParser().feed("\x1f\x1b[47;5u") if isinstance(e, Key)]
        assert [e.is_printable for e in events] == [False, False]

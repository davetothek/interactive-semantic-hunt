"""The beam: the cursor of the terminal, in the insert mode of a field.

Textual hides the cursor of the terminal and draws a block in the grid of
cells. A cell holds no thin bar, so only the cursor of the terminal can be
a beam. ``BeamDriver`` is the one place that shows it, and the window
decides when. The keymap ``standard`` never asks for a beam, and each
write of its window reaches the terminal as Textual made it.

``with_beam()`` puts the class on top of the driver that Textual chose for
the platform. ``App.get_driver_class()`` and the methods of ``Driver`` are
public, and a driver sees each way out: a quit, an error, a suspend, and a
program that gets the terminal for a while. On SIGTERM, the window quits.
"""

import re
from collections.abc import Callable
from typing import ClassVar

from textual.driver import Driver

# DECTCEM hides and shows the cursor of the terminal.
HIDE = "\x1b[?25l"
SHOW = "\x1b[?25h"
# DECSCUSR sets its shape: a steady bar, and the default of the user. A
# terminal that knows no shapes ignores both. The bar is steady, because each
# frame starts the blink again in some terminals and not in others.
BEAM = "\x1b[6 q"
DEFAULT = "\x1b[0 q"

# Each frame of Textual moves the cursor before it draws, and moves it to
# ``App.cursor_position`` last. No other write moves the cursor.
MOVE = re.compile(r"\x1b\[[\d;]*H")
LAST_MOVE = re.compile(r"\x1b\[\d+;\d+H\Z")
LONGEST_MOVE = 16


class BeamDriver(Driver):
    """A driver that shows the cursor of the terminal as a beam, after each frame.

    The cursor hides in the first write of a frame and shows in the last
    one, so it never travels over the screen while a frame draws. Textual
    writes a frame in one piece, but in several on Windows. A piece can end
    anywhere, so nothing goes in between but at an end that is a move.
    """

    # Whether the window wants the beam in the frame it writes now.
    wanted: ClassVar[Callable[[], bool]]

    # Whether the window has the terminal, whether the beam shows, and
    # whether the terminal has the shape of the beam.
    _running = False
    _lit = False
    _shaped = False

    def start_application_mode(self) -> None:
        super().start_application_mode()
        self._running = True

    def stop_application_mode(self) -> None:
        """Give the terminal back with the cursor shape that its user chose."""
        if self._shaped:
            super().write(HIDE + DEFAULT)
        self._running = self._lit = self._shaped = False
        super().stop_application_mode()

    def write(self, data: str) -> None:
        if self._running and MOVE.search(data):
            data = self._with_cursor(data)
        super().write(data)

    def _with_cursor(self, data: str) -> str:
        """Return *data*, a piece of a frame, with what the cursor needs around it."""
        wanted = self.wanted()
        before = after = ""
        if self._lit:
            before = HIDE
            self._lit = False
        if self._shaped and not wanted:
            before += DEFAULT
            self._shaped = False
        if wanted and LAST_MOVE.search(data[-LONGEST_MOVE:]):
            after = SHOW if self._shaped else BEAM + SHOW
            self._lit = self._shaped = True
        return before + data + after


def with_beam(driver: type[Driver], wanted: Callable[[], bool]) -> type[Driver]:
    """Return *driver* with a beam after each frame for which *wanted* is true."""
    return type("BeamDriver", (BeamDriver, driver), {"wanted": staticmethod(wanted)})

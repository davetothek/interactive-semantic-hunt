"""The parser of the keys that drops a late reply of the terminal.

It builds on the parser of Textual, which is a private part of that package. So
``late.py`` alone imports this module, inside its functions. ``hearing()`` goes on
without it when a release of Textual has no such parser.
"""

from collections import deque
from collections.abc import Generator
from typing import Any

from textual import constants
from textual._parser import ParseEOF, ParseTimeout
from textual._xterm_parser import XTermParser

from ish.interfaces.terminal_replies import (
    REPLY,
    REPLY_START,
    REST_SECONDS,
    UNFINISHED_REPLY,
)

ESC = "\x1b"


class ReplyParser(XTermParser):
    """The parser of Textual, without the reply to a question about the background.

    It holds an Escape back for as long as Textual itself waits after one, so the
    Escape key acts no later. When no reply follows, Textual gets each character
    that was held, in order.
    """

    def parse(self, token_callback: Any) -> Generator[Any, str, None]:
        textual = super().parse(token_callback)
        waits: Any = next(textual)
        held = ""
        ready: deque[str] = deque()
        try:
            while True:
                if not ready:
                    try:
                        ready.append((yield self._wait(held, waits)))
                    except (ParseTimeout, ParseEOF) as end:
                        for character in "" if held.startswith(REPLY_START) else held:
                            waits = textual.send(character)
                        held = ""
                        if isinstance(end, ParseEOF) or waits.timeout is not None:
                            waits = textual.throw(end)
                        continue
                character = ready.popleft()
                if not held and character != ESC:
                    waits = textual.send(character)
                elif REPLY.fullmatch(held + character):
                    held = ""
                elif UNFINISHED_REPLY.fullmatch(held + character):
                    held += character
                else:
                    # No reply. What stands after a reply that breaks off is a key.
                    ready.appendleft(character)
                    if not held.startswith(REPLY_START):
                        for kept in held:
                            waits = textual.send(kept)
                    elif held.endswith(ESC):
                        ready.appendleft(ESC)
                    held = ""
        except StopIteration:
            return

    def _wait(self, held: str, waits: Any) -> Any:
        """Return the wait for the next character, once *held* is held back."""
        if not held:
            return waits
        started = held.startswith(REPLY_START)
        return self.read1(REST_SECONDS if started else constants.ESCAPE_DELAY)

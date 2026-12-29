"""Keep a late reply of the terminal out of the field, and keep each early key.

``background_reply()`` asks the terminal for its background, and waits a tenth of
a second. Over a slow line the reply can come once the window reads the keys.
Textual knows no such reply, so it gives each character of it as a key.
``ReplyParser`` drops the reply before Textual reads it.

A person can type before the window opens. ``background_reply()`` reads these keys
with the reply, and the driver of ``hearing()`` gives them to the window once the
field can take them. A person can also type while one window of a program follows
another. The driver of the window that ends keeps that text for the next field.
"""

import itertools
import signal
import sys
import threading
from collections import deque
from collections.abc import Generator
from typing import Any

from textual import constants, events
from textual._parser import ParseEOF, ParseTimeout
from textual._xterm_parser import XTermParser
from textual.driver import Driver
from textual.message import Message

from ish.interfaces.terminal_replies import (
    REPLY,
    REPLY_START,
    REST_SECONDS,
    UNFINISHED_REPLY,
    keep_typed,
    take_typed,
)

ESC = "\x1b"

# What a person types.
TYPED = (events.Key, events.Paste)

# The keys that change a text and print nothing, and what a terminal sends for each.
EDITS = {"enter": "\r", "backspace": "\x7f"}


def types_at_once(event: Message) -> bool:
    """Return True for text that a field types as soon as it gets the event."""
    return isinstance(event, events.Paste) or (
        isinstance(event, events.Key) and event.is_printable
    )


def written(event: Message) -> str:
    """Return the text that *event* writes in a field, as a terminal sends it.

    Any other key is a command to the window that the person saw, so it is empty.
    """
    if isinstance(event, events.Paste):
        return f"\x1b[200~{event.text}\x1b[201~"
    if isinstance(event, events.Key) and event.is_printable:
        return event.character or ""
    return EDITS.get(getattr(event, "key", ""), "")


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


class NextKeys(Message):
    """Ask for the next early keys, once the ones before it have acted.

    It goes the way of a key: from the driver to the window, to the field, and,
    *returned*, back to the window. A key before it has acted by then.
    """

    def __init__(self, *, returned: bool = False) -> None:
        super().__init__()
        self.returned = returned


class EarlyKeys(Driver):
    """A driver that keeps each key until the field of a window can take it.

    Textual drops a key that comes before the window has its widgets. The first
    keys are those that ``background_reply()`` read beside the reply, or that the
    window before this one kept.
    """

    def __init__(self, *given: Any, **options: Any) -> None:
        super().__init__(*given, **options)
        # The keys to come, or None once the window takes each key at once. The
        # thread of the keys adds them, and the loop of the window takes them.
        self._early: list[Message] | None = []
        self._turn = threading.RLock()
        # What went to the window, which did not read it yet.
        self._sent: list[Message] = []
        # What came once the window ended for the next one, or None before.
        self._later: list[Message] | None = None

    def start_application_mode(self) -> None:
        if typed := take_typed():
            parser = ReplyParser()
            for event in [*parser.feed(typed), *parser.feed("")]:
                self.process_message(event)
        super().start_application_mode()

    def disable_input(self) -> None:
        """Stop the thread that reads the keys.

        Textual then drops what the terminal still holds. Before another window,
        do the steps of Textual without that one, and set the event that makes
        Textual do no step again.
        """
        thread = getattr(self, "_key_thread", None)
        if self._later is not None and thread is not None:
            driver: Any = self
            signal.signal(signal.SIGWINCH, signal.SIG_DFL)
            driver._disable_mouse_support()
            driver.exit_event.set()
            thread.join()
        super().disable_input()

    def ends_for_another(self) -> None:
        """Keep the text that a person types from now on for the next window."""
        with self._turn:
            self._later = []

    def hand_over(self) -> None:
        """Give the text that was kept to the next window, once this one is gone.

        The window reads its last messages after the driver stopped. An Enter with
        no text before it was for the window that ended, so leave it out.
        """
        if self._later is None:
            return
        # Keys from before this window can still wait for it when it ends soon. A
        # window that ends reads no key that came to its loop too late.
        kept = [*(self._early or ()), *self._sent, *self._later]
        kept.sort(key=lambda message: message.time)
        keep_typed("".join(map(written, kept)).lstrip("".join(EDITS.values())))

    def keeps(self, message: Message) -> bool:
        """Keep *message* for the next window. Return False while this one goes on.

        Textual reads the keys on a thread and hands them to the window and then
        to the field, so each of them asks here.
        """
        with self._turn:
            self._sent = [sent for sent in self._sent if sent is not message]
            if self._later is None or not isinstance(message, TYPED):
                return False
            self._later.append(message)
            return True

    def process_message(self, message: Message) -> None:
        with self._turn:
            if self.keeps(message):
                return
            if self._early is None or not isinstance(message, TYPED):
                self._send(message)
            else:
                self._early.append(message)

    def _send(self, message: Message) -> None:
        """Give *message* to the window. Remember a key until the window reads it."""
        if isinstance(message, TYPED):
            self._sent.append(message)
        super().process_message(message)

    def give_early_keys(self) -> None:
        """Give the window each key that was kept, and then each new key at once.

        A field types a character as it comes, but another key, such as Backspace,
        goes on to the window before it acts. It would then act on the text that
        came after it. So each such key goes alone, and ``NextKeys`` follows it.
        """
        with self._turn:
            early = self._early
            if not early:
                self._early = None
                return
            together = list(itertools.takewhile(types_at_once, early)) or early[:1]
            del early[: len(together)]
            for message in together:
                self._send(message)
            self._send(NextKeys())


def hearing(driver: type[Driver]) -> type[Driver]:
    """Return *driver* with ``ReplyParser`` for its keys, and with ``EarlyKeys``.

    A driver of Textual builds its parser from a name of its module, and takes no
    other one. A driver with no such name reads no terminal.
    """
    module = sys.modules[driver.__module__]
    if hasattr(module, "XTermParser"):
        setattr(module, "XTermParser", ReplyParser)  # noqa: B010
    return type("EarlyKeys", (EarlyKeys, driver), {})

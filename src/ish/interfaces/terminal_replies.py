"""The reply of a terminal to a question about its background, and the keys beside it.

A terminal answers a question where its keys arrive, so the reply and the keys of
the person share one stream. ``split()`` tells them apart. The code that asks
keeps the keys with ``keep_typed()``, because a terminal takes no key back. The
window that opens next reads them with ``take_typed()``.

This module imports no toolkit of a window.
"""

import re

# The question: OSC 11 with a question mark.
ASK_BACKGROUND = b"\x1b]11;?\x1b\\"

# How the reply starts. No key and no paste of a person starts so.
REPLY_START = "\x1b]11;"

# A color, such as rgb:1d1d/2020/2121. The bound is far above the longest form.
_COLOR = r"[\w:/#]{0,64}"

# The reply ends with BEL or with ST, which is Escape and a backslash.
REPLY = re.compile(rf"\x1b\]11;{_COLOR}(?:\x07|\x1b\\)", re.ASCII)

# What can still become a reply when more of the stream comes.
UNFINISHED_REPLY = re.compile(
    rf"\x1b(?:\](?:1(?:1(?:;(?:{_COLOR}\x1b?)?)?)?)?)?", re.ASCII
)

# How long the rest of a reply that started may take, in seconds.
REST_SECONDS = 1.0

_typed: list[str] = []


def split(stream: str) -> tuple[str | None, str]:
    """Return the first reply in *stream*, or None, and the keys around it."""
    found = REPLY.search(stream)
    if found is None:
        return None, stream
    return found.group(), stream[: found.start()] + stream[found.end() :]


def is_unfinished(stream: str) -> bool:
    """Return True when a reply has started in *stream*, and has no end yet."""
    start = stream.rfind(REPLY_START)
    return start >= 0 and UNFINISHED_REPLY.fullmatch(stream, start) is not None


def keep_typed(keys: str) -> None:
    """Keep *keys*, which a person typed before a window reads them."""
    if keys:
        _typed.append(keys)


def take_typed() -> str:
    """Return the keys that were kept, in the order of the typing, and keep none."""
    keys = "".join(_typed)
    _typed.clear()
    return keys

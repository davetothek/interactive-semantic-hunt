"""Take the control characters out of a text before a terminal shows it.

A file, a file name, a heading, a server, and a language model each give
ish a text that ish did not write. A terminal obeys a control character
in it: an escape sequence can clear the screen, set the clipboard, or
hide a line. Clean the text first, and add the colors of ish after, so
the colors stay. A program opens the path that it reads, so JSON output, a
reply of MCP, and a line for an editor in a pipe keep the exact text.

This module imports the standard library alone, because the logging of
each program uses it.
"""

import re

# The C0 and C1 control characters and DEL, without the tab and the
# newline, which only lay out a text.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def plain(text: str) -> str:
    """Return *text* without control characters, with its newlines and tabs."""
    return _CONTROL.sub("", text)


def plain_line(text: str) -> str:
    """Return *text* on one line, without control characters.

    Use it for a name, a path, or a heading. A newline in a file name
    then starts no line that reads as a line of ish. Each line break is
    one space, so the words on its two sides stay apart.
    """
    joined = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return plain(joined)

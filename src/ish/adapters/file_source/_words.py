"""Write what a server says, and its address, into a message that is safe to show.

A message of a source reaches a terminal, a log, and the reply of a tool.
A server chooses its own words, so they can hold control characters. They
can also quote the address of a request, and an address can hold a
password.
"""

import re

# The most characters of the words of a server in one message. It holds
# each error of a real server that names what to do.
WORDS = 500

# The user part of a URL, with a password when it has one.
_USER = re.compile(r"(?<=://)[^\s/]*@")
# Where the query or the fragment of a URL starts. A query can hold a token.
_QUERY = re.compile(r"[?#]")


def words_of(text: str) -> str:
    """Return *text* on one line, with no control character and no user of a URL.

    Cut a text of more than ``WORDS`` characters.
    """
    line = _USER.sub("", " ".join(text.split()))
    if len(line) > WORDS:
        line = f"{line[:WORDS]}..."
    return "".join(
        char if char.isprintable() else "\N{REPLACEMENT CHARACTER}" for char in line
    )


def shown_url(url: str) -> str:
    """Return *url* with no user, no query, and no fragment."""
    return words_of(_QUERY.split(_USER.sub("", url), maxsplit=1)[0])


def is_name(name: str) -> bool:
    """Return True when *name* can name one file or folder in its folder.

    A name of another form gives a path that leaves its folder, or that
    another file has too.
    """
    return name not in ("", ".", "..") and "/" not in name

"""Split a name into the words a lexical index holds.

The SQLite store and the in-memory store index the same words, so a
lexical search matches a word inside a name in either.
"""

import re

_WORD = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def split_identifier(name: str) -> str:
    """Split an identifier into the words it is built from.

    Turn ``PythonParser.parse`` into ``Python Parser parse`` so a lexical
    search matches a word inside a name, not only the whole name.
    """
    words: list[str] = []
    for part in _WORD.findall(name or ""):
        words.extend(_CAMEL.findall(part))
    return " ".join(words)

"""Split a name into the words a lexical index holds, and give a row its key.

The SQLite store and the in-memory store index the same words, so a
lexical search matches a word inside a name in either. They also hold the
same key for the name of a row.
"""

import hashlib

from ish.domain.words import camel_words, nfc, words_in


def split_identifier(name: str) -> str:
    """Split an identifier into the words it is built from.

    Turn ``PythonParser.parse`` into ``Python Parser parse`` so a lexical
    search matches a word inside a name, not only the whole name.
    """
    words: list[str] = []
    for part in words_in(name or ""):
        words.extend(camel_words(part))
    return " ".join(words)


def row_key(name: str) -> int:
    """Return the number that stands for *name*, the name of a row of a table.

    Spellings that differ in case alone have one key. A key of 64 bits keeps the
    index small, whatever the length of the name, and no reader of the index sees
    the name.
    """
    digest = hashlib.blake2b(name.casefold().encode("utf-8", "replace"), digest_size=8)
    return int.from_bytes(digest.digest(), signed=True)


def terms_of(name: str) -> str:
    """Return the ``terms`` that the lexical index holds for *name*.

    The index also reads the name as the parser gives it. For a name that
    is not in form NFC, add the name in form NFC, so a typed query finds
    the whole name too.
    """
    composed = nfc(name)
    if composed == name:
        return split_identifier(name)
    return f"{split_identifier(composed)} {composed}"

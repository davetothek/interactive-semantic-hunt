"""Split a name into the words a lexical index holds.

The SQLite store and the in-memory store index the same words, so a
lexical search matches a word inside a name in either.
"""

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

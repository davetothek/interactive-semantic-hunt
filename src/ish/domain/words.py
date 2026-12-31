"""What a word is, for every place that reads a name or a query.

A letter of any script is a letter, and a digit of any script is a digit.
A combining mark belongs to the letter before it. An ASCII text takes a
short path through a plain expression.
"""

import re
import unicodedata

# Chinese characters and Japanese kana. A text in these scripts puts no
# space before or after a word of another script, so a word ends where
# one of them meets another letter or a digit.
_UNSPACED = (
    "\u3005-\u3007\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
    "\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff"
)

# The words of a query that hold no meaning of their own, because nearly every
# text holds one. A short word that names a thing, such as ``id`` or ``db``, is
# not here.
FILLER = frozenset(
    "a about an and are as at be been but by can could did do does for from had has "
    "have how i if in into is it its just me my no not of off on one only or our out "
    "over should so than that the their them then there these they this those to up "
    "was we were what when where which who why will with would you your".split()
)

# The combining mark that stands for each one of a text.
_MARK = "\u0301"

_ASCII_WORD = re.compile(r"[A-Za-z0-9]+")
_ASCII_NAME = re.compile(r"[A-Za-z0-9_]+")

# The words of an identifier in camel case, over the ASCII letters or over
# the shape that ``_shape`` gives any other word.
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def nfc(text: str) -> str:
    """Return *text* in Unicode form NFC.

    A file system can give a name in form NFD, and a person types form
    NFC. Compare the two in one form.
    """
    return text if text.isascii() else unicodedata.normalize("NFC", text)


def marks_in(text: str) -> str:
    """Return each combining mark that *text* holds, once, in order."""
    if text.isascii():
        return ""
    return "".join(
        sorted(
            char
            for char in set(text)
            if not char.isascii() and unicodedata.category(char).startswith("M")
        )
    )


def words_in(text: str, *, underscores: bool = False) -> list[str]:
    """Return each run of letters and digits of *text*, in order, in form NFC.

    With *underscores*, an underscore is part of a word.
    """
    if text.isascii():
        return (_ASCII_NAME if underscores else _ASCII_WORD).findall(text)
    text = nfc(text)
    # ``re`` counts no combining mark as part of a word. So put one mark in the place
    # of each mark of the text, and name that one. An expression with the marks of the
    # text takes 3 ms to compile, and a table can have thousands of such names.
    shape = text.translate(dict.fromkeys(map(ord, marks_in(text)), _MARK))
    spaced = f"(?:[^\\W_{_UNSPACED}]|{_MARK})+"
    unspaced = f"(?:(?![\\W_])[{_UNSPACED}]|{_MARK})+"
    run = f"(?:{spaced}|{unspaced})"
    if underscores:
        run = f"_*{run}(?:_+{run})*_*|_+"
    return [text[slice(*found.span())] for found in re.finditer(run, shape)]


def is_identifier(word: str) -> bool:
    """Return True when *word* names something, and is no word of prose.

    *word* is one result of ``words_in()`` with underscores, from its first letter
    or underscore. An identifier has an underscore, is a capital word of three
    letters or more, or mixes its case, such as IshApp or HTTPServer. A short
    capital word stays ordinary prose. A letter of any script counts.
    """
    return (
        "_" in word
        or (len(word) > 2 and word.isupper())
        or (not word.isupper() and any(char.isupper() for char in word[1:]))
    )


def camel_words(word: str) -> list[str]:
    """Return the words that the camel case of *word* joins.

    *word* is one result of ``words_in()`` with no underscore. An
    upper-case letter of any script starts a word.
    """
    if word.isascii():
        return _CAMEL.findall(word)
    starts: list[int] = []
    shape: list[str] = []
    for index, char in enumerate(word):
        if not unicodedata.category(char).startswith("M"):
            starts.append(index)
            shape.append(_shape(char))
    starts.append(len(word))
    return [
        word[starts[found.start()] : starts[found.end()]]
        for found in _CAMEL.finditer("".join(shape))
    ]


def _shape(char: str) -> str:
    """Return the ASCII letter or digit that divides a word as *char* does.

    A letter with no case divides a word as a digit does.
    """
    if char.isupper() or char.istitle():
        return "A"
    return "a" if char.islower() else "0"

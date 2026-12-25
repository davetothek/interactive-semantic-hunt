"""Test the marks of a hit and the completion with letters past ASCII."""

import unicodedata
from pathlib import Path

from ish.interfaces.completion import candidates, complete
from ish.interfaces.results import hit_lines, query_words
from ish.settings import Settings


def nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


def test_the_words_of_a_query_are_in_lower_case_and_form_nfc() -> None:
    assert query_words(nfd("Måle Straße ÅR")) == ["måle", "straße", "år"]


def test_marks_a_line_of_either_form() -> None:
    text = f"ingen\n{nfd('def måleRåde():')}\nx = måle\nxmåle"
    for query in ("måle", nfd("måle")):
        assert hit_lines(text, query) == [2, 3]
    assert hit_lines("STRASSE\nStraße", "straße") == [1, 2]


def test_completes_a_directory_that_the_disk_names_in_form_nfd(
    tmp_path: Path,
) -> None:
    (tmp_path / nfd("måling")).mkdir()
    (tmp_path / nfd("måne")).mkdir()
    settings = Settings()
    for typed in ("under:/må", nfd("under:/må")):
        assert candidates(typed, settings, tmp_path) == ["/måling/", "/måne/"]
    assert complete(nfd("under:/måli"), settings, tmp_path) == "under:/måling/ "

"""Test the gate, the filters, and the glossary with letters past ASCII."""

import unicodedata
from pathlib import Path

import pytest

from ish.application.categories import compile_categories
from ish.application.filters import Filters, build_result_filter
from ish.application.globs import path_labels
from ish.application.glossary import acronyms, definitions
from ish.application.ranking import identifiers_in, is_code_like
from ish.domain.chunk import Chunk


def nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


def chunk(path: str) -> Chunk:
    return Chunk(
        path=Path(path),
        symbol="f",
        kind="function",
        language="python",
        start_line=1,
        end_line=2,
        text="",
    )


class TestGate:
    """Verify that a name of any script names something, and prose does not."""

    @pytest.mark.parametrize(
        ("query", "names"),
        [
            ("hvor er måleRåde", "måleRåde"),
            (nfd("hvor er måleRåde"), "måleRåde"),
            ("les særlige_tilfeller nå", "særlige_tilfeller"),
            ("ÆØÅ koden", "ÆØÅ"),
            ("найти ОткрытьФайл", "ОткрытьФайл"),
            ("parse_queryの使い方", "parse_query"),
            ("12måleRåde", "måleRåde"),
        ],
    )
    def test_names(self, query: str, names: str) -> None:
        assert identifiers_in(query) == names

    @pytest.mark.parametrize(
        "query",
        ["hvordan måle røyk på Ås", "Größe der Datei", "§ 14-9", "検索機能", "٣"],
    )
    def test_prose(self, query: str) -> None:
        assert not is_code_like(query)


class TestPathsOfAnotherForm:
    """Verify that a path in form NFD matches a value in form NFC, and back."""

    @pytest.mark.parametrize("path", ["/t/måling/a.py", nfd("/t/måling/a.py")])
    @pytest.mark.parametrize("value", ["t/måling", nfd("t/måling")])
    def test_under(self, path: str, value: str) -> None:
        keep = build_result_filter(Filters(under=value))
        assert keep is not None
        assert keep(chunk(path))

    @pytest.mark.parametrize("path", ["/t/måling/a.py", nfd("/t/måling/a.py")])
    @pytest.mark.parametrize("glob", ["måling", nfd("måling")])
    def test_label_and_type(self, path: str, glob: str) -> None:
        assert path_labels([f"m={glob}"])(Path(path)) == {"m"}
        assert compile_categories([], globs=[f"m={glob}"])(chunk(path)) == "m"
        assert compile_categories([f"m:/{glob}/"])(chunk(path)) == "m"


class TestGlossary:
    """Verify that an acronym can hold a capital letter of any script."""

    @pytest.mark.parametrize(
        "text",
        [
            "Årlig Ønsket Avkastning (ÅØA)",
            "ÅØA (Årlig Ønsket Avkastning)",
            "| ÅØA | Årlig Ønsket Avkastning |",
            "ÅØA:: Årlig Ønsket Avkastning",
            nfd("Årlig Ønsket Avkastning (ÅØA)"),
        ],
    )
    def test_defines(self, text: str) -> None:
        assert definitions(text) == [("ÅØA", "Årlig Ønsket Avkastning")]
        assert acronyms(text) == ["ÅØA"]

    def test_leaves_a_word_with_a_small_letter(self) -> None:
        assert acronyms("Øre and ÆrE are no acronyms, and Å is one letter") == []

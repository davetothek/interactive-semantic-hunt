"""Test what a word is, for names and queries of any script."""

import time
import unicodedata

import pytest

from ish.domain.words import camel_words, nfc, words_in

NFD = unicodedata.normalize("NFD", "måleRåde")


class TestWordsIn:
    """Verify that a letter of any script is a letter."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("særlige tilfeller", ["særlige", "tilfeller"]),
            ("zażółć gęślą", ["zażółć", "gęślą"]),
            ("Привет, мир", ["Привет", "мир"]),
            ("検索機能", ["検索機能"]),
            (NFD, ["måleRåde"]),
            ("x² ٣٤", ["x²", "٣٤"]),
            ("a_b", ["a", "b"]),
            # A mark with no composed form stays in its word.
            ("हिन्दी", ["हिन्दी"]),
        ],
    )
    def test_words(self, text: str, expected: list[str]) -> None:
        assert words_in(text) == expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("måle_røyk _Å", ["måle_røyk", "_Å"]),
            ("é __ é", ["é", "__", "é"]),
            # Japanese puts no space before a Latin name.
            ("parse_queryの使い方", ["parse_query", "の使い方"]),
            ("APIを読む", ["API", "を読む"]),
            ("名前_変数", ["名前_変数"]),
        ],
    )
    def test_words_with_underscores(self, text: str, expected: list[str]) -> None:
        assert words_in(text, underscores=True) == expected

    @pytest.mark.parametrize("underscores", [False, True])
    def test_a_word_keeps_each_of_its_marks(self, underscores: bool) -> None:
        text = "q\u0302\u0316a কী \u0316b"
        words = words_in(text, underscores=underscores)
        assert words == ["q\u0316\u0302a", "কী", "\u0316b"]

    def test_names_with_marks_of_their_own_take_no_time_each(self) -> None:
        marks = [chr(code) for code in range(0x0300, 0x0341)]
        names = [f"Q{one}{other}_" for one in marks for other in marks]
        began = time.process_time()
        assert all(len(words_in(name, underscores=True)) == 1 for name in names)
        assert time.process_time() - began < 1


class TestCamelWords:
    """Verify that an upper-case letter of any script starts a word."""

    @pytest.mark.parametrize(
        ("word", "expected"),
        [
            ("måleRåde", ["måle", "Råde"]),
            ("ÅpneFil", ["Åpne", "Fil"]),
            ("HTTPØkt", ["HTTP", "Økt"]),
            ("ΆνοιγμαΑρχείου", ["Άνοιγμα", "Αρχείου"]),
            ("ОткрытьФайл", ["Открыть", "Файл"]),
            # The capital of ß is an upper-case letter.
            ("GROẞEDatei", ["GROẞE", "Datei"]),
            ("maßEinheit", ["maß", "Einheit"]),
            # Turkish: a dotless i is lower case, and a dotted I upper case.
            ("ışıkİzi", ["ışık", "İzi"]),
            # A digit of another script divides as an ASCII digit does.
            ("sürüm٣Yeni", ["sürüm٣", "Yeni"]),
            ("हिन्दी", ["हिन्दी"]),
        ],
    )
    def test_divides(self, word: str, expected: list[str]) -> None:
        assert camel_words(word) == expected


def test_nfc_composes_a_decomposed_name() -> None:
    assert nfc(NFD) == "måleRåde"

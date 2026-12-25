"""Test the words a lexical index holds for a name."""

import pytest

from ish.adapters.vector_store._words import split_identifier


class TestSplitIdentifier:
    """Verify that a name becomes the words it is built from."""

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("cosine_similarity", "cosine similarity"),
            ("PythonParser.parse", "Python Parser parse"),
            ("SCHEMA_VERSION", "SCHEMA VERSION"),
            ("HTTPServer", "HTTP Server"),
            ("IshApp._update_preview", "Ish App update preview"),
            ("plain", "plain"),
            ("", ""),
        ],
    )
    def test_splits(self, name: str, expected: str) -> None:
        assert split_identifier(name) == expected

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("særlige", "særlige"),
            ("måleRåde", "måle Råde"),
            ("ÅpneFil", "Åpne Fil"),
            ("Größe", "Größe"),
            ("Привет.検索機能", "Привет 検索機能"),
        ],
    )
    def test_splits_past_ascii(self, name: str, expected: str) -> None:
        assert split_identifier(name) == expected

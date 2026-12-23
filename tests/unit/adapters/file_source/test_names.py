"""Test which name of a server can name a file in its folder."""

import pytest

from ish.adapters.file_source._names import is_name


class TestIsName:
    """Verify only a name that stays in its folder names a file."""

    @pytest.mark.parametrize("name", ["a.md", "...", ".git", "a b", "a\\b"])
    def test_a_name(self, name) -> None:
        assert is_name(name)

    @pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/etc", "a/"])
    def test_no_name(self, name) -> None:
        assert not is_name(name)

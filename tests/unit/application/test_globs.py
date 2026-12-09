from pathlib import Path

import pytest

from ish.application.globs import ends_with, glob_pattern, glob_rules, path_labels


class TestGlobPattern:
    @pytest.mark.parametrize(
        ("glob", "path", "matches"),
        [
            ("docs/*.md", "docs/a.md", True),
            ("docs/*.md", "docs/sub/a.md", False),
            ("docs/**/*.md", "docs/a.md", True),
            ("docs/**/*.md", "docs/x/y/a.md", True),
            ("**/old/**", "a/old/b.md", True),
            ("**/old/**", "old/b.md", True),
            ("docs/**", "docs/x/y", True),
            ("a?.md", "ab.md", True),
            ("a?.md", "a/.md", False),
            ("regs", "regs/a.yaml", True),
            ("regs", "regsx/a.yaml", False),
            ("a+b.md", "a+b.md", True),
            ("/docs/", "docs/a.md", True),
        ],
    )
    def test_a_glob_matches_a_whole_path(
        self, glob: str, path: str, matches: bool
    ) -> None:
        assert bool(glob_pattern(glob, "x").fullmatch(path)) is matches

    def test_an_empty_glob_names_the_option(self) -> None:
        with pytest.raises(ValueError, match="'include' option has an empty glob"):
            glob_pattern(" / ", "include")


class TestGlobRules:
    def test_each_entry_gives_its_value_and_its_glob(self) -> None:
        [(value, pattern)] = glob_rules(["regmap = regs/**"], "path_types")
        assert value == "regmap" and pattern.fullmatch("regs/a")

    @pytest.mark.parametrize("entry", ["regs/**", "=regs/**"])
    def test_an_entry_with_no_value_names_the_form(self, entry: str) -> None:
        with pytest.raises(ValueError, match="'path_types' option needs"):
            glob_rules([entry], "path_types")


class TestEndsWith:
    def test_a_glob_matches_from_any_directory(self) -> None:
        assert ends_with(glob_pattern("tests/data", "x"), "/home/u/p/tests/data/a")

    def test_a_glob_that_matches_nowhere_is_false(self) -> None:
        assert not ends_with(glob_pattern("tests/data", "x"), "/home/u/p/src/a")


class TestPathLabels:
    def test_no_entry_gives_no_label(self) -> None:
        assert path_labels([])(Path("/p/a.md")) == frozenset()

    def test_every_matching_entry_adds_its_labels(self) -> None:
        names = {Path("/t/specs/regs/a.yaml"): "specs/regs/a.yaml"}
        labels_of = path_labels(
            ["registers,hw=specs/regs/**", "yaml=**/*.yaml", "no=other"], names.get
        )
        assert labels_of(Path("/t/specs/regs/a.yaml")) == {"registers", "hw", "yaml"}

    def test_a_path_with_no_name_is_matched_whole(self) -> None:
        labels_of = path_labels(["fixture=tests/data"])
        assert labels_of(Path("/p/tests/data/x.json")) == {"fixture"}

    def test_a_label_that_is_not_one_word_is_reported(self) -> None:
        with pytest.raises(ValueError, match="not one word"):
            path_labels(["a b=docs"])

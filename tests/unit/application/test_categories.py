"""Test how a chunk is sorted into code, doc, test, or config."""

from pathlib import Path

import pytest

from ish.application.categories import (
    TYPES,
    by_language,
    category_of,
    compile_categories,
    known_types,
)
from ish.application.filters import Filters, build_result_filter
from ish.domain.chunk import Chunk

# What the registered languages hold, as bootstrap reads it off them.
HOLDS = {
    "markdown": "doc",
    "asciidoc": "doc",
    "yaml": "config",
    "json": "config",
    "python": "code",
    "cpp": "code",
}

sort_by_language = by_language(HOLDS)


def make_chunk(path: str, language: str = "python") -> Chunk:
    return Chunk(
        path=Path(path),
        text="x",
        kind="function",
        language=language,
        symbol="x",
        start_line=1,
        end_line=1,
    )


class TestCategories:
    """Verify how a chunk is sorted into code, doc, test, or config."""

    @pytest.mark.parametrize(
        ("path", "language", "expected"),
        [
            ("/p/src/a.py", "python", "code"),
            ("/p/src/a.cpp", "cpp", "code"),
            ("/p/README.md", "markdown", "doc"),
            ("/p/doc/guide.adoc", "asciidoc", "doc"),
            ("/p/deploy.yaml", "yaml", "config"),
            ("/p/package.json", "json", "config"),
            ("/p/tests/test_a.py", "python", "test"),
            ("/p/test/a.py", "python", "test"),
            ("/p/src/a_test.py", "python", "test"),
            ("/p/conftest.py", "python", "test"),
            ("/p/spec/a.py", "python", "test"),
            ("/p/fixtures", "python", "test"),
            ("/p/src/a.test.ts", "python", "test"),
            ("/p/src/test_a.b.py", "python", "test"),
            # A marker needs a stem before it and an extension after it.
            ("/p/src/test_.py", "python", "code"),
            ("/p/src/_test.py", "python", "code"),
            ("/p/src/.test.py", "python", "code"),
            ("/p/src/a_test.", "python", "code"),
            ("/p/src/test_a", "python", "code"),
            ("/p/src/testing/a.py", "python", "code"),
            ("/p/src/latest.py", "python", "code"),
            ("/p/src/conftest.pyc", "python", "code"),
        ],
    )
    def test_category(self, path: str, language: str, expected: str) -> None:
        assert sort_by_language(make_chunk(path, language)) == expected

    def test_a_fixture_counts_as_a_test_not_config(self) -> None:
        """A YAML fixture belongs with the tests that read it."""
        assert sort_by_language(make_chunk("/p/tests/data/case.yaml", "yaml")) == "test"

    def test_a_doc_inside_tests_counts_as_a_test(self) -> None:
        assert sort_by_language(make_chunk("/p/tests/README.md", "markdown")) == "test"

    def test_a_language_nothing_says_anything_about_holds_code(self) -> None:
        """A user parser that declares no category reads as code."""
        assert sort_by_language(make_chunk("/p/src/a.toy", "toy")) == "code"

    def test_with_no_registry_only_the_path_speaks(self) -> None:
        """All a caller with no registry can know."""
        assert category_of(make_chunk("/p/README.md", "markdown")) == "code"
        assert category_of(make_chunk("/p/tests/a.py")) == "test"

    def test_every_category_is_listed(self) -> None:
        assert set(TYPES) == {"code", "doc", "test", "config"}


class TestConfigurableCategories:
    """Verify a repository can say what its own paths mean.

    A naming convention belongs to a repository, not to a language, so
    it is written down rather than guessed.
    """

    def test_no_patterns_keeps_the_built_in_reading(self) -> None:
        assert compile_categories(()) is category_of

    def test_a_pattern_sorts_a_path(self) -> None:
        """The case that the built-in rule misses."""
        sort_into = compile_categories(("test:/[0-9_]*(Tests|Verification)/",), HOLDS)
        chunk = make_chunk("/p/2_Tests/3_Verification/case.yaml", "yaml")
        assert sort_by_language(chunk) == "config"
        assert sort_into(chunk) == "test"

    def test_the_first_match_wins(self) -> None:
        sort_into = compile_categories(("doc:/spec/", "test:/spec/"))
        assert sort_into(make_chunk("/p/spec/a.py")) == "doc"

    def test_an_unmatched_path_falls_back(self) -> None:
        sort_into = compile_categories(("test:/nothing/",), HOLDS)
        assert sort_into(make_chunk("/p/README.md", "markdown")) == "doc"

    def test_the_filter_uses_the_patterns(self) -> None:
        sort_into = compile_categories(("test:Tests/",), HOLDS)
        chunk = make_chunk("/p/2_Tests/case.yaml", "yaml")
        keep = build_result_filter(Filters(type=("test",)), sort_into)
        assert keep is not None and keep(chunk)
        # Without the pattern the same chunk is configuration.
        plain = build_result_filter(Filters(type=("test",)), sort_by_language)
        assert plain is not None and not plain(chunk)

    def test_a_malformed_rule_names_itself(self) -> None:
        with pytest.raises(ValueError, match="type:regex"):
            compile_categories(("justtext",))

    def test_a_rule_names_a_type_of_its_own(self) -> None:
        sort_into = compile_categories(("regmap:/regs/",))
        assert sort_into(make_chunk("/p/regs/a.yaml", "yaml")) == "regmap"

    def test_a_type_that_is_not_one_word_is_reported(self) -> None:
        with pytest.raises(ValueError, match="not one word"):
            compile_categories(("two words:/x/",))

    def test_an_invalid_expression_is_reported(self) -> None:
        with pytest.raises(ValueError, match="invalid regular expression"):
            compile_categories(("test:(unclosed",))

    def test_the_type_name_is_case_insensitive(self) -> None:
        sort_into = compile_categories(("TEST:/x/",))
        assert sort_into(make_chunk("/p/x/a.py")) == "test"


class TestTheTypeOfAFileIsReadOnce:
    """A search filtered by type asked about each of 89,126 chunks it walked.

    The type depends on the path and the language alone, and the chunks
    of one file share both. Reading it again for each chunk took 0.87 s
    of a search of 1.7 s on a firmware tree.
    """

    def _chunk(self, path: str, language: str = "c", line: int = 1) -> Chunk:
        return Chunk(Path(path), "", "function", language, "f", line, line)

    def test_each_path_and_language_is_judged_once(self, monkeypatch) -> None:
        from ish.application import categories

        judged: list[str] = []
        original = categories._is_test_path

        def counted(path: str) -> bool:
            judged.append(path)
            return original(path)

        monkeypatch.setattr(categories, "_is_test_path", counted)
        categorize = compile_categories([], {"markdown": "doc"})
        chunks = [self._chunk("/t/src/a.c", line=n) for n in range(5)]
        assert {categorize(c) for c in chunks} == {"code"}
        assert categorize(self._chunk("/t/src/a.c", "markdown")) == "doc"
        assert judged == ["/t/src/a.c", "/t/src/a.c"]

    def test_a_rule_of_the_tree_is_read_once_a_path(self) -> None:
        categorize = compile_categories(["test:/[0-9]+\\.verify/"])
        first = self._chunk("/t/07.verify/x.c")
        assert categorize(first) == categorize(self._chunk("/t/07.verify/x.c", line=9))
        assert categorize(first) == "test"
        assert categorize(self._chunk("/t/03.source/x.c")) == "code"


class TestTypeGlobs:
    """A ``type=glob`` rule sorts a path by the name a person sees."""

    def test_a_glob_matches_the_name_of_a_source(self) -> None:
        names = {Path("/t/hw/regs/a.yaml"): "hw/regs/a.yaml"}
        sort_into = compile_categories(
            (), HOLDS, globs=("regmap=hw/regs/**/*.yaml",), named=names.get
        )
        assert sort_into(make_chunk("/t/hw/regs/a.yaml", "yaml")) == "regmap"
        assert sort_into(make_chunk("/t/hw/a.yaml", "yaml")) == "config"

    def test_a_glob_matches_the_end_of_a_path_on_the_disk(self) -> None:
        sort_into = compile_categories((), HOLDS, globs=("fixture=tests/data",))
        assert sort_into(make_chunk("/p/tests/data/x.json", "json")) == "fixture"

    def test_a_glob_wins_over_a_regex(self) -> None:
        sort_into = compile_categories(("test:/regs/",), globs=("regmap=regs",))
        assert sort_into(make_chunk("/p/regs/a.yaml", "yaml")) == "regmap"

    def test_a_glob_that_misses_falls_to_the_regex(self) -> None:
        sort_into = compile_categories(("test:/regs/",), globs=("regmap=other",))
        assert sort_into(make_chunk("/p/regs/a.yaml", "yaml")) == "test"

    def test_a_glob_with_no_type_is_reported(self) -> None:
        with pytest.raises(ValueError, match="VALUE=GLOB"):
            compile_categories((), globs=("regs/**",))


class TestKnownTypes:
    def test_the_built_in_types_come_first_then_each_rule_once(self) -> None:
        found = known_types(("regmap:/r/", "test:/t/"), ("regmap=r", "fixture=f"))
        assert found == ("code", "doc", "test", "config", "regmap", "fixture")

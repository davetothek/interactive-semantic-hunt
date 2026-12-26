"""Test the parsers that an installed package gives."""

from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.parser import available_parsers
from ish.adapters.parser._plugins import describe_languages, extension_parsers
from ish.settings import Settings
from tests.unit.packages import PARSER, Packages

GROUP = "ish.parsers"
NAMED = replace(Settings(), extensions=("ish-wiki",))


def of_user(body: str) -> None:
    """Write *body* as a parser of the user."""
    directory = bootstrap.plugin_dir()
    directory.mkdir(parents=True)
    (directory / "mine.py").write_text(body)


class TestTheRegistry:
    """Verify a parser of a package meets each reader of the registry."""

    def test_it_joins_the_registry_only_when_the_user_names_it(
        self, packages: Packages
    ) -> None:
        packages.install_wiki()
        assert "wikitext" not in bootstrap.all_parsers(Settings())
        found = bootstrap.all_parsers(NAMED)
        assert found["wikitext"].category == "doc"
        assert "python" in found

    def test_plugins_does_not_gate_it(self, packages: Packages) -> None:
        packages.install_wiki()
        assert "wikitext" in bootstrap.all_parsers(replace(NAMED, plugins=False))

    def test_its_alias_reaches_a_search(self, packages: Packages) -> None:
        packages.install_wiki()
        words = bootstrap.build_vocabulary(NAMED)
        assert words.resolve("wt") == "wikitext"

    def test_its_chunks_keep_to_the_size_cap(self, packages: Packages) -> None:
        packages.install_wiki()
        (parser,) = bootstrap.build_parsers(replace(NAMED, languages=("wt",)))
        source = "\n".join(f"line {number}" for number in range(4000))
        chunks = parser.parse(Path("a.wiki"), source)
        assert len(chunks) > 1
        assert max(len(chunk.text) for chunk in chunks) <= 8000

    def test_a_parser_of_bytes_is_a_document(self, packages: Packages) -> None:
        body = PARSER.replace(
            "    def parse(self",
            "    binary = True\n    parse_bytes = None\n\n    def parse(self",
        )
        packages.install(
            "ish-wiki",
            {GROUP: {"w": "wiki_bytes:WikitextParser"}},
            {"wiki_bytes": body},
        )
        assert "wikitext" in bootstrap.build_documents(NAMED)


class TestPrecedence:
    """Verify a package replaces a built-in language, and the user replaces both."""

    PYTHON = PARSER.replace('language = "wikitext"', 'language = "python"')

    def test_each_replaces_the_one_before(self, packages: Packages) -> None:
        packages.install(
            "ish-wiki",
            {GROUP: {"p": "other_python:WikitextParser"}},
            {"other_python": self.PYTHON},
        )
        built_in = bootstrap.all_parsers(Settings())["python"].build()
        assert built_in.suffixes != frozenset({".wiki"})
        assert bootstrap.all_parsers(NAMED)["python"].build().suffixes == {".wiki"}

        of_user(self.PYTHON.replace(".wiki", ".mine") + "\n\nparser = WikitextParser\n")
        assert bootstrap.all_parsers(NAMED)["python"].build().suffixes == {".mine"}

    def test_of_two_packages_the_first_wins_with_a_warning(
        self, packages: Packages, caplog
    ) -> None:
        packages.install_wiki()
        packages.install(
            "ish-other",
            {GROUP: {"w": "other_wiki:WikitextParser"}},
            {"other_wiki": PARSER.replace(".wiki", ".other")},
        )
        found = available_parsers(extensions=("ish-other", "ish-wiki"))
        assert found["wikitext"].build().suffixes == {".other"}
        assert "claim the language 'wikitext'" in caplog.text


class TestABadEntry:
    """Verify an entry that gives no parser warns once, and the rest load."""

    @pytest.mark.parametrize(
        ("body", "said"),
        [
            ("raise RuntimeError('boom')", "failed to load: boom"),
            ("x = 1", "failed to load"),
            ("parser = 42", "could not be built"),
            ("def parser(): raise ValueError('nope')", "could not be built: nope"),
            ("def parser(): return 42", "not a parser"),
            (
                PARSER.replace('"wikitext"\n', '""\n') + "parser = WikitextParser",
                "no language",
            ),
            (
                PARSER.replace('language = "wikitext"', "language = ['w']")
                + "parser = WikitextParser",
                "no language",
            ),
            (
                PARSER.replace('{".wiki"}', "") + "parser = WikitextParser",
                "no suffix",
            ),
            (
                PARSER.replace('".wiki"', '"wiki"') + "parser = WikitextParser",
                "leading dot",
            ),
            (
                PARSER.replace('frozenset({"wt"})', "5") + "parser = WikitextParser",
                "cannot be read",
            ),
        ],
    )
    def test_it_warns_once(self, packages: Packages, caplog, body, said) -> None:
        packages.install_wiki()
        packages.install(
            "ish-broken", {GROUP: {"b": "ish_broken:parser"}}, {"ish_broken": body}
        )
        names = ("ish-broken", "ish-absent", "ish-wiki")
        for _ in range(2):
            assert set(extension_parsers(names)) == {"wikitext"}
        broken = [r.getMessage() for r in caplog.records if "ish-broken" in r.message]
        assert len(broken) == 1
        assert said in broken[0]
        assert "ish-broken (ish_broken:parser)" in broken[0]

        languages, problems = describe_languages("ish-broken", {})
        assert (languages, problems) == ([], broken)

    def test_a_parser_that_no_longer_builds_fails_as_one_of_the_user(
        self, packages: Packages
    ) -> None:
        body = PARSER + (
            "\nmade = []\n\n\ndef parser():\n    made.append(1)\n"
            "    if len(made) > 1:\n        raise ValueError('twice')\n"
            "    return WikitextParser()\n"
        )
        packages.install("ish-wiki", {GROUP: {"w": "once:parser"}}, {"once": body})
        with pytest.raises(ValueError, match="no longer be loaded"):
            bootstrap.all_parsers(NAMED)["wikitext"].build()

"""Every language ish reads, and how to add one.

A parser turns one file into chunks. It is a class with three things:

    class TomlParser:
        language = "toml"                   # stamped on every chunk
        suffixes = frozenset({".toml"})     # the files it claims

        def parse(self, path: Path, source: str) -> Sequence[Chunk]:
            ...                             # raise ParseError when nothing parses

That is the whole contract, ``ish.application.ports.parser.Parser``.

To add a language to ish:

1. Write the parser in a module named after the language, beside the
   others. A language that needs a second file is a subpackage of that
   name, whose ``__init__.py`` exports the parser, as ``asciidoc/`` does.
2. Add one line to ``PARSERS`` below, keyed by the language name. It names
   the class, or a function that returns the parser, as ``module:name``.

That line carries everything else ish needs to know about the language:
the other names a reader may type for it, and whether what it reads is
code, prose, or configuration. Nothing outside this file needs editing.
Discovery takes the suffixes from the parser, the ``languages`` option
selects by the key, ``SizeLimited`` caps chunk size for every parser
alike, and ``tests/unit/adapters/parser/test_registry.py`` checks the
new entry against the port.

A parser that belongs to one user rather than to ish goes in
``~/.config/ish/parsers/`` as a module exposing ``parser()``. A parser
of a package of its own has an entry point in the group ``ish.parsers``,
and the user names the package in the ``extensions`` option. See
``_plugins.py`` for both. Each joins the same table at run time and may
replace a built-in entry of the same language. Such a parser may declare
``aliases`` and a ``category`` of its own, and reads as code otherwise.

Only a language carries a plain name in this package. The machinery
beside them is prefixed with an underscore, so a listing says which is
which. ``tests/unit/adapters/test_layout.py`` holds the package to it.

A search imports no parser, because ``Deferred`` imports one when the
language is built. Keep heavy imports out of module scope as well. Import a
grammar or a library inside the method that needs it.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from ish.adapters._deferred import Deferred
from ish.application.ports.parser import Parser, is_binary

CODE = "code"
DOC = "doc"
CONFIG = "config"
"""What a language holds. A chunk under a test path is a test whatever it holds."""

CHUNKING_VERSION = "16"
"""How the parsers divide a file into chunks, as a version.

Raise it when a parser, or a cap that wraps one, changes where a file
divides. Raise it too when a store takes more from the text of a chunk,
as ``row_names()`` does, because an index holds no text. The next
refresh reads every file again under the new division and embeds only
the text it has never seen.
"""


@dataclass(frozen=True, slots=True)
class Language:
    """One registered language: how to build its parser, and what to call it.

    Keep every fact about a language on the line that registers it, so
    adding one never means editing a table somewhere else.
    """

    build: Callable[[], Parser]
    """Return the parser. Called once, when the language is enabled."""

    aliases: frozenset[str] = field(default_factory=frozenset)
    """Other names a reader may type, such as ``yml`` for ``yaml``."""

    category: str = CODE
    """What this language holds: ``code``, ``doc``, or ``config``."""


# Name what builds a parser, as ``module:name`` in this package.
_parser = partial(Deferred, __name__)

PARSERS: dict[str, Language] = {
    "python": Language(_parser("python:PythonParser"), frozenset({"py", "python3"})),
    # One parser owns C and C++, so every spelling of either names it.
    "cpp": Language(
        _parser("cpp:cpp_parser"), frozenset({"c", "c++", "cc", "cxx", "h", "hpp"})
    ),
    # One parser owns Verilog and SystemVerilog, so either name selects it.
    "systemverilog": Language(
        _parser("systemverilog:systemverilog_parser"),
        frozenset({"sv", "svh", "verilog", "v", "vh"}),
    ),
    "markdown": Language(
        _parser("markdown:markdown_parser"), frozenset({"md", "mdown"}), DOC
    ),
    "asciidoc": Language(
        _parser("asciidoc:AsciiDocParser"), frozenset({"adoc", "asc"}), DOC
    ),
    # An Office file is a zip of XML. Each parser reads its bytes.
    "docx": Language(_parser("docx:DocxParser"), frozenset({"word"}), DOC),
    "pptx": Language(_parser("pptx:PptxParser"), frozenset({"powerpoint"}), DOC),
    "xlsx": Language(_parser("xlsx:XlsxParser"), frozenset({"excel"}), CONFIG),
    # A PDF is read as text by default, or through docling: pdf_parser.
    "pdf": Language(_parser("pdf:PdfParser"), category=DOC),
    "yaml": Language(_parser("yaml:yaml_parser"), frozenset({"yml"}), CONFIG),
    "json": Language(_parser("json:json_parser"), category=CONFIG),
}
"""Every language ish reads, by the name it is registered under."""


def available_parsers(
    plugins: Path | None = None, extensions: Sequence[str] = ()
) -> dict[str, Language]:
    """Return every language available: built in, of a package, and of the user.

    Read the parsers of the packages *extensions*, and the parsers of the
    user from the directory *plugins*, or none when it is None. For one
    language, a parser of a package replaces the built-in one, and a
    parser of the user replaces both. That is how a project teaches ish
    about its own dialect of a format.
    """
    found = dict(PARSERS)
    # Import here, so a run that loads no plugin never reads the loader,
    # and so the loader may name Language without an import cycle.
    if extensions:
        from ish.adapters.parser._plugins import extension_parsers

        found.update(extension_parsers(tuple(extensions)))
    if plugins is not None:
        from ish.adapters.parser._plugins import load_parsers

        found.update(load_parsers(plugins))
    return found


def spellings(parsers: Mapping[str, Language]) -> dict[str, str]:
    """Map every name a reader may type to the language it means.

    A language answers to its own name and to each of its aliases.
    """
    names = {name: name for name in parsers}
    for name, language in parsers.items():
        names.update(dict.fromkeys(language.aliases, name))
    return names


def categories(parsers: Mapping[str, Language]) -> dict[str, str]:
    """Map each language to what it holds."""
    return {name: language.category for name, language in parsers.items()}


def documents(parsers: Mapping[str, Language]) -> frozenset[str]:
    """Return each language whose parser reads a document that is not text.

    Such a parser reads the bytes of a file, such as a PDF or a Word
    file. An editor cannot read that file, so it opens in its own program.
    """
    return frozenset(
        name for name, language in parsers.items() if is_binary(language.build())
    )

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
2. Add one line to ``PARSERS`` below, keyed by the language name.

That line carries everything else ish needs to know about the language:
the other names a reader may type for it, and whether what it reads is
code, prose, or configuration. Nothing outside this file needs editing.
Discovery takes the suffixes from the parser, the ``languages`` option
selects by the key, ``SizeLimited`` caps chunk size for every parser
alike, and ``tests/unit/adapters/parser/test_registry.py`` checks the
new entry against the port.

A parser that belongs to one user rather than to ish goes in
``~/.config/ish/parsers/`` as a module exposing ``parser()``; see
``_plugins.py``. It joins the same table at run time and may replace a
built-in entry of the same language. Such a parser may declare
``aliases`` and a ``category`` of its own, and reads as code otherwise.

Only a language carries a plain name in this package. The machinery
beside them is prefixed with an underscore, so a listing says which is
which. ``tests/unit/adapters/test_layout.py`` holds the package to it.

Keep heavy imports out of module scope. Import a grammar or a library
inside the method that needs it, so listing the languages costs nothing.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ish.adapters.parser.asciidoc import AsciiDocParser
from ish.adapters.parser.cpp import cpp_parser
from ish.adapters.parser.docx import DocxParser
from ish.adapters.parser.json import json_parser
from ish.adapters.parser.markdown import markdown_parser
from ish.adapters.parser.pdf import PdfParser
from ish.adapters.parser.pptx import PptxParser
from ish.adapters.parser.python import PythonParser
from ish.adapters.parser.systemverilog import systemverilog_parser
from ish.adapters.parser.xlsx import XlsxParser
from ish.adapters.parser.yaml import yaml_parser
from ish.application.ports.parser import Parser, is_binary

CODE = "code"
DOC = "doc"
CONFIG = "config"
"""What a language holds. A chunk under a test path is a test whatever it holds."""

CHUNKING_VERSION = "14"
"""How the parsers divide a file into chunks, as a version.

Raise it when a parser, or a cap that wraps one, changes where a file
divides. The next refresh reads every file again under the new
division and embeds only the text it has never seen.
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


PARSERS: dict[str, Language] = {
    "python": Language(PythonParser, frozenset({"py", "python3"})),
    # One parser owns C and C++, so every spelling of either names it.
    "cpp": Language(cpp_parser, frozenset({"c", "c++", "cc", "cxx", "h", "hpp"})),
    # One parser owns Verilog and SystemVerilog, so either name selects it.
    "systemverilog": Language(
        systemverilog_parser, frozenset({"sv", "svh", "verilog", "v", "vh"})
    ),
    "markdown": Language(markdown_parser, frozenset({"md", "mdown"}), DOC),
    "asciidoc": Language(AsciiDocParser, frozenset({"adoc", "asc"}), DOC),
    # An Office file is a zip of XML. Each parser reads its bytes.
    "docx": Language(DocxParser, frozenset({"word"}), DOC),
    "pptx": Language(PptxParser, frozenset({"powerpoint"}), DOC),
    "xlsx": Language(XlsxParser, frozenset({"excel"}), CONFIG),
    # A PDF is read as text by default, or through docling: pdf_parser.
    "pdf": Language(PdfParser, category=DOC),
    "yaml": Language(yaml_parser, frozenset({"yml"}), CONFIG),
    "json": Language(json_parser, category=CONFIG),
}
"""Every language ish reads, by the name it is registered under."""


def available_parsers(plugins: Path | None = None) -> dict[str, Language]:
    """Return every language available: built in, and written by the user.

    Read the parsers of the user from the directory *plugins*, or none
    when it is None. A user parser replaces a built-in one of the same
    language, which is how a project teaches ish about its own dialect
    of a format.
    """
    if plugins is None:
        return dict(PARSERS)

    # Import here, so a run that loads no plugin never reads the loader,
    # and so the loader may name Language without an import cycle.
    from ish.adapters.parser._plugins import load_parsers

    return {**PARSERS, **load_parsers(plugins)}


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

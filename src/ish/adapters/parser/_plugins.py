"""Load the parsers that the user chose: of a package, and of a directory.

The ``Parser`` protocol is the whole contract, so a parser needs no
registration beyond being found. A callable with no argument that returns
something with a language, its suffixes, and a ``parse`` method gives a
parser. It may also name ``aliases`` and a ``category``, the way a
registered language does, and reads as code when it does not. Read those
two tolerantly, because such a parser is written to a documented minimum
rather than to this table.

A parser is code, and code that arrives with a checked-out repository is
code nobody chose to run. So ish reads two places alone:

- The entry points in the group ``ish.parsers`` of each package that the
  ``extensions`` option names. A config file in a tree cannot set it.
- The configuration directory of the user. Each module there gives its
  parser through ``parser()``.
"""

import importlib.util
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING

from ish.adapters._extensions import (
    NotLoaded,
    already_given,
    entry_points,
    shown,
    version_of,
)
from ish.adapters.parser import CODE, Language
from ish.application.ports.parser import Parser

if TYPE_CHECKING:
    from importlib.metadata import EntryPoint

log = logging.getLogger(__name__)

FACTORY_NAME = "parser"
GROUP = "ish.parsers"


def load_parsers(directory: Path) -> dict[str, Language]:
    """Return every parser found, keyed by the language it reads.

    Read the modules of *directory*. Report and skip a module that cannot
    be loaded or does not satisfy the protocol, so one broken parser
    cannot stop the tool.
    """
    if not directory.is_dir():
        return {}
    return _joined(
        (
            _described(partial(_from_module, path), str(path))
            for path in sorted(directory.glob("*.py"))
            if not path.name.startswith("_")
        ),
        str(directory),
    )


@cache
def extension_parsers(names: tuple[str, ...]) -> Mapping[str, Language]:
    """Return every parser that the packages *names* give, keyed by its language.

    Report and skip an entry that gives no parser. Keep the answer for the
    process, so each such entry gives one warning.
    """
    return _joined(read_extensions(names), "the extensions")


def read_extensions(
    names: Sequence[str],
) -> Iterator[tuple[str, Language] | NotLoaded]:
    """Yield the language of each parser of the packages *names*, or why it has none."""
    for entry in entry_points(names, GROUP):
        yield _described(partial(_from_entry, entry), shown(entry))


@cache
def parser_versions(names: tuple[str, ...]) -> tuple[str, ...]:
    """Return ``NAME==VERSION`` of each package of *names* that gives a parser.

    Leave out a package whose parsers all fail to load, so its files are
    read again once it works.
    """
    return tuple(
        f"{name}=={version_of(name)}"
        for name in dict.fromkeys(names)
        if any(not isinstance(read, NotLoaded) for read in read_extensions((name,)))
    )


def describe_languages(name: str, taken: dict[str, str]) -> tuple[list[str], list[str]]:
    """Return each language that the package *name* gives, and each problem.

    *taken* names the package that gave each language before. Add the
    languages of *name* to it.
    """
    languages: list[str] = []
    problems: list[str] = []
    for read in read_extensions((name,)):
        if isinstance(read, NotLoaded):
            problems.append(str(read))
        elif read[0] in taken:
            what = f"language {read[0]!r}"
            problems.append(already_given(name, what, taken[read[0]]))
        else:
            taken[read[0]] = name
            languages.append(read[0])
    return languages, problems


def _joined(
    parsers: Iterator[tuple[str, Language] | NotLoaded], place: str
) -> dict[str, Language]:
    """Return *parsers* by language. Warn for each that *place* cannot give."""
    found: dict[str, Language] = {}
    for parser in parsers:
        if isinstance(parser, NotLoaded):
            log.warning("%s", parser)
            continue
        name, language = parser
        if name in found:
            log.warning(
                "Two parsers in %s claim the language %r. Keeping the first.",
                place,
                name,
            )
            continue
        found[name] = language
    return found


def _described(
    build: Callable[[], Parser], where: str
) -> tuple[str, Language] | NotLoaded:
    """Return the language that *build* gives a parser of, or why it gives none.

    *where* names the place of the code in a message.
    """
    try:
        parser = build()
        language = Language(
            build=_factory(build, where),
            aliases=frozenset(str(name) for name in getattr(parser, "aliases", ())),
            category=str(getattr(parser, "category", CODE)),
        )
        log.debug(
            "Loaded parser %r from %s for %s",
            parser.language,
            where,
            sorted(parser.suffixes),
        )
        return parser.language, language
    except NotLoaded as exc:
        return exc
    except Exception as exc:
        return NotLoaded(f"{where} returned a parser that cannot be read: {exc}")


def _factory(build: Callable[[], Parser], where: str) -> Callable[[], Parser]:
    """Return a callable that builds the parser of *where* on demand."""

    def again() -> Parser:
        try:
            return build()
        except NotLoaded as exc:
            raise ValueError(
                f"The parser in {where} could no longer be loaded. {exc}"
            ) from exc

    return again


def _from_entry(entry: "EntryPoint") -> Parser:
    """Import what *entry* names and take the parser it offers."""
    where = shown(entry)
    try:
        factory = entry.load()
    except Exception as exc:
        raise NotLoaded(f"The parser in {where} failed to load: {exc}") from exc
    return _built(factory, where)


def _from_module(path: Path) -> Parser:
    """Import one module and take the parser it offers."""
    try:
        spec = importlib.util.spec_from_file_location(f"ish_parser_{path.stem}", path)
        if spec is None or spec.loader is None:
            raise NotLoaded(f"Cannot load a parser from {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except NotLoaded:
        raise
    except Exception as exc:
        raise NotLoaded(f"The parser in {path} failed to load: {exc}") from exc

    factory = getattr(module, FACTORY_NAME, None)
    if not callable(factory):
        raise NotLoaded(
            f"{path} defines no {FACTORY_NAME}() function, so it offers no parser."
        )
    return _built(factory, str(path))


def _built(factory: Callable[[], object], where: str) -> Parser:
    """Return the parser that *factory* builds, when it satisfies the port."""
    try:
        parser = factory()
    except Exception as exc:
        raise NotLoaded(f"The parser in {where} could not be built: {exc}") from exc
    if not isinstance(parser, Parser):
        raise NotLoaded(
            f"{where} returned something that is not a parser. It needs a language, "
            f"suffixes, and a parse method."
        )
    if not isinstance(parser.language, str) or not parser.language:
        raise NotLoaded(f"{where} returned a parser with no language.")
    suffixes = parser.suffixes
    if not suffixes:
        raise NotLoaded(f"{where} returned a parser that claims no suffix.")
    if not all(str(s).startswith(".") for s in suffixes):
        raise NotLoaded(
            f"{where} claims a suffix without a leading dot: {sorted(suffixes)}"
        )
    return parser

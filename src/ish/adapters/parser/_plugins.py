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

import hashlib
import importlib.util
import logging
import os
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from functools import cache, lru_cache, partial
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import CodeType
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

# The characters of the digest that the chunking stamp carries.
DIGEST_CHARS = 12

# Held while a module of a parsers directory loads or is forgotten. A
# server refreshes each tree on a thread of its own, and an import fails
# when another thread forgets the module that it reads.
_LOADING = threading.RLock()

# The digest of each module of a directory when this process last loaded it.
# The first load of a process finds none here, so it also deletes the bytecode
# that another process left.
_seen: dict[Path, dict[Path, bytes]] = {}


def load_parsers(directory: Path) -> dict[str, Language]:
    """Return every parser found, keyed by the language it reads.

    Read the modules of *directory*. Report and skip a module that cannot
    be loaded or does not satisfy the protocol, so one broken parser
    cannot stop the tool.
    """
    return _joined((parser for _path, parser in _read(directory)), str(directory))


def parsers_digest(directory: Path) -> str:
    """Return a short digest of the modules of *directory*, or "" for none.

    Cover the name and the bytes of each, also of a module that starts with
    an underscore, because a parser can read it. A module that nobody can
    read counts with its name alone, so its bytes change the digest later.

    Also cover which parsers fail to load, so the files are read again once
    a parser works with no edit, such as after the install of a library.
    Read the bytes before the load, so the digest is never newer than the
    code.
    """
    held = _digests(directory)
    if not held:
        return ""
    whole = hashlib.sha256()
    for path, digest in held.items():
        whole.update(os.fsencode(path.name) + b"\0" + digest)
    for path, parser in _read(directory):
        if isinstance(parser, NotLoaded):
            whole.update(b"\0failed\0" + os.fsencode(path.name))
    return whole.hexdigest()[:DIGEST_CHARS]


def _digests(directory: Path) -> dict[Path, bytes]:
    """Return the digest of each Python file of *directory*, in a fixed order.

    Leave out a name that starts with a dot. An editor keeps the lock of an
    unsaved file under such a name.
    """
    # This test raises no error for a folder that does not open.
    if not os.path.isdir(directory):
        return {}
    held: dict[Path, bytes] = {}
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("."):
            continue
        try:
            held[path] = hashlib.sha256(path.read_bytes()).digest()
        except OSError:
            held[path] = b""
    return held


def _read(directory: Path) -> list[tuple[Path, tuple[str, Language] | NotLoaded]]:
    """Return what each module of *directory* gives, or why it gives nothing.

    A module that starts with an underscore is a helper and gives no parser.
    """
    with _LOADING:
        held = _digests(directory)
        before = _seen.get(directory, {})
        if held != before:
            # A helper can import another one, so forget all of them.
            for path in {**before, **held}:
                _forget(path)
            _seen[directory] = held
        return [
            (path, _described(partial(_from_module, path), str(path)))
            for path in held
            if not path.name.startswith("_")
        ]


def _forget(path: Path) -> None:
    """Make the next import of *path* read its source.

    Drop the module that an import made of it, and its bytecode file. Python
    uses that file while the size of the source and the whole second of its
    time stay, and an edit can keep both.
    """
    made = getattr(sys.modules.get(path.stem), "__file__", None)
    if made is not None and Path(made).resolve() == path.resolve():
        sys.modules.pop(path.stem, None)
    with suppress(OSError):
        Path(importlib.util.cache_from_source(path)).unlink()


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


class _FromSource(SourceFileLoader):
    """Compile a module from its source, and never from a bytecode file.

    Python uses a bytecode file while the size of the source and the whole
    second of its time stay. An edit can keep both, and the old code would
    then make chunks under the digest of the new source.
    """

    def get_code(self, fullname: str) -> CodeType:
        """Return the code of the source as it is now."""
        return _compiled(self.get_data(self.path), self.path)


@lru_cache(maxsize=64)
def _compiled(source: bytes, path: str) -> CodeType:
    """Compile *source* once for the process, which loads it many times."""
    return compile(source, path, "exec", dont_inherit=True)


def _from_module(path: Path) -> Parser:
    """Import one module and take the parser it offers."""
    with _LOADING:
        return _imported(path)


def _imported(path: Path) -> Parser:
    """Run the module at *path* and take the parser it offers."""
    name = f"ish_parser_{path.stem}"
    try:
        spec = importlib.util.spec_from_file_location(
            name, path, loader=_FromSource(name, str(path))
        )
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

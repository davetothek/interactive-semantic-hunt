"""Compose the application — the single place that wires adapters into use cases.

Every interface builds its object graph through ``Ish``, which calls
this module. It is the only module allowed to import both application
code and concrete adapters.

The registries live beside what they register: ``adapters/parser``
lists every parser, ``adapters/embedder`` every embedding backend, and
``adapters/language_model`` every language model backend, each with the
recipe for adding one. This module only selects from them.
"""

import hashlib
import logging
import os
import sys
from collections.abc import (
    Callable,
    Collection,
    Mapping,
    Sequence,
)
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ish import programs
from ish.adapters.embedder import EMBEDDERS
from ish.adapters.embedder._prefixes import stored_name
from ish.adapters.language_model import LANGUAGE_MODELS
from ish.adapters.link.base_url import BaseUrl
from ish.adapters.link.file_uri import FileUri
from ish.adapters.link.tree_page import TreePage, page_template
from ish.adapters.parser import (
    CHUNKING_VERSION,
    PARSERS,
    Language,
    available_parsers,
    categories,
    documents,
    spellings,
)
from ish.adapters.vector_store._catalog import IndexCatalog
from ish.application import stored
from ish.application.attempts import Attempts
from ish.application.categories import DOC, Categorizer, compile_categories
from ish.application.files import (
    Confined,
    Files,
    LabelsGiven,
    Served,
    Within,
    find_served,
    includes_within,
)
from ish.application.filters import Filters
from ish.application.filters import build_result_filter as make_result_filter
from ish.application.globs import SourceGlobs, glob_rules, path_labels
from ish.application.grepable import listing, parse_grepable
from ish.application.index import Index
from ish.application.languages import LanguageResolver, resolve_with
from ish.application.named_sources import (
    NamedSource,
    parse_sources,
    parse_texts,
    server_of,
)
from ish.application.ports.embedder import Embedder, ModelUnavailable
from ish.application.ports.index_catalog import IndexEntry, RepositoryCheckout
from ish.application.ports.link import LinkResolver
from ish.application.ports.parser import FileReader, Parser, is_binary
from ish.application.ports.vector_store import (
    STALE,
    ResultFilter,
    StoreUnreadable,
    VectorReader,
    VectorStore,
)
from ish.application.preview import Reader, read_lines, texts_for_ranking
from ish.application.progress import Progress, ProgressCallback
from ish.application.ranking import rank
from ish.application.scan import Scan
from ish.application.search import Search
from ish.application.select_stores import select_stores
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from ish.domain.text import check_encodings, storable
from ish.paths import config_dir, data_dir, on_windows, state_dir
from ish.runtime import runtime_dir
from ish.settings import (
    LDAP_PASSWORD_ENV_VAR,
    LDAP_PASSWORD_FILE_ENV_VAR,
    MCP_TOKEN_ENV_VAR,
    ConfigError,
    ModelOfATree,
    Settings,
    choices_of,
    config_names,
    config_stamp,
    include_root,
    index_settings,
    may_be_config,
    user_config_path,
)

if TYPE_CHECKING:
    # For the type checker alone. A local search loads no authentication code,
    # no channel, no indexer, no service manager, and no code of an answer.
    from ish.adapters.channel._daemon_lock import DaemonLock
    from ish.adapters.language_model._calls import CallOptions
    from ish.adapters.language_model._prompts import Prompts
    from ish.application.access import Access
    from ish.application.ports.channel import Channel, DaemonRecord, Doorway
    from ish.application.ports.chunk_source import ChunkSource
    from ish.application.ports.daemon import Daemon
    from ish.application.ports.indexer import Indexer
    from ish.application.ports.language_model import LanguageModel
    from ish.application.ports.login import Login
    from ish.application.ports.service_manager import ServiceManager
    from ish.application.ports.watch_list import WatchList
    from ish.application.starting import DaemonStarter
    from ish.application.wordbook import BookFile, Books

log = logging.getLogger(__name__)


def plugin_dir() -> Path:
    """Return the directory that holds the parsers the user wrote."""
    return config_dir() / "parsers"


def all_parsers(settings: Settings) -> dict[str, Language]:
    """Return every language the settings allow.

    A language is built in, of a package of ``extensions``, or the user's own.
    """
    return available_parsers(
        plugin_dir() if settings.plugins else None, settings.extensions
    )


@dataclass(frozen=True, slots=True)
class Extension:
    """What one package of the ``extensions`` option gives, and what failed."""

    name: str
    languages: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()


def describe_extensions(settings: Settings) -> list[Extension]:
    """Return what each package of ``extensions`` gives, in its order.

    Import the parsers of each package. Import a file source only when an
    entry of ``sources`` uses its kind, as a refresh does. A language or a
    kind that an earlier package gives is a problem of the later one.
    """
    if not settings.extensions:
        return []
    from ish.adapters._extensions import problem_of
    from ish.adapters.file_source import available_sources
    from ish.adapters.file_source._guarded import describe_kinds
    from ish.adapters.parser._plugins import describe_languages

    known = available_sources(settings.extensions)
    # Check no prefix of a URL. A package that did not load leaves its kind
    # unknown, and this has to say why it did not.
    used = {
        server_of(tree.url, known)[0]
        for tree in parse_sources(settings.sources)
        if tree.url
    }
    taken_languages: dict[str, str] = {}
    taken_kinds: dict[str, str] = {}
    found = []
    for name in dict.fromkeys(settings.extensions):
        missing = problem_of(name)
        languages, unparsed = describe_languages(name, taken_languages)
        kinds, unread = describe_kinds(name, used, taken_kinds)
        problems = (*([missing] if missing else ()), *unparsed, *unread)
        found.append(Extension(name, tuple(languages), tuple(kinds), problems))
    return found


@dataclass(frozen=True, slots=True)
class Vocabulary:
    """What the registered languages are called, and what they hold.

    Read the registry once and carry the answers, because a long-lived
    interface narrows on every keystroke and the registry may read the
    user's plugin directory to answer.
    """

    resolve: LanguageResolver
    """Turn any spelling of a language into the name it is registered under."""

    categorize: Categorizer
    """Sort a chunk into code, doc, test, or config."""

    spellings: tuple[str, ...] = ()
    """Every name a reader may type for a language, sorted."""


def build_vocabulary(settings: Settings) -> Vocabulary:
    """Read the registry and the configured type rules into one value."""
    parsers = all_parsers(settings)
    names = spellings(parsers)
    return Vocabulary(
        resolve=resolve_with(names),
        categorize=compile_categories(
            settings.type_patterns,
            categories(parsers),
            globs=settings.path_types,
            named=source_names(settings).name_of,
        ),
        spellings=tuple(sorted(names)),
    )


def build_parsers(
    settings: Settings, files: FileReader | None = None, *, answering: bool = False
) -> list[Parser]:
    """Return the enabled source parsers.

    Build every registered parser when the ``languages`` option is empty.
    Otherwise build only the languages it names, in that order. A parser
    that reads other files reads them through *files*, so a tree from a
    source reads its includes from there. Pass a ``Confined``, because an
    include can name any file of the machine. With no *files*, a parser
    reads no other file. A parser *answering* a question converts no PDF.
    """
    available = all_parsers(settings)
    # Accept the same spellings the query line accepts, so `--languages c`
    # and `lang:c` name one parser.
    resolve = resolve_with(spellings(available))
    wanted = tuple(resolve(name) for name in settings.languages) or tuple(available)

    unknown = [name for name in wanted if name not in available]
    if unknown:
        valid = ", ".join(sorted(available))
        raise ValueError(
            f"Unknown language(s): {', '.join(unknown)}. Valid languages: {valid}"
        )

    from ish.adapters.parser._limits import CountLimited, SizeLimited, chars_for

    # Wrap here, so every language and every plugin keeps its chunks
    # inside what the embedding model can read, and a generated file
    # that yields thousands of them costs one.
    cap = chars_for(settings.context_tokens)
    parsers: list[Parser] = []
    for name in wanted:
        built = available[name].build()
        # A parser that divides by size itself reads the same cap. The
        # port does not name the attribute, so the write is a cast.
        if hasattr(built, "limit"):
            cast(Any, built).limit = cap
        # A parser that reads files of its own, such as the includes of
        # AsciiDoc, reads them in the encodings the scan uses.
        if hasattr(built, "encodings"):
            cast(Any, built).encodings = settings.encodings
        if files is not None and hasattr(built, "files"):
            cast(Any, built).files = files
        # A PDF is read as the pdf_parser option says, and docling keeps
        # what it made of each PDF beside the indexes.
        if hasattr(built, "pdf_parser"):
            cast(Any, built).pdf_parser = settings.pdf_parser
        if hasattr(built, "kept"):
            cast(Any, built).kept = kept_documents(settings)
        if answering and hasattr(built, "converts"):
            cast(Any, built).converts = False
        parsers.append(
            CountLimited(
                SizeLimited(built, limit=cap), limit=settings.max_chunks, head=cap
            )
        )
    return parsers


def check_rules(settings: Settings) -> None:
    """Raise ``ValueError`` when no file can be read again with *settings*."""
    check_encodings(settings.encodings)
    build_parsers(settings, answering=True)


def kept_documents(settings: Settings) -> Any:
    """Return the documents docling made of each PDF, or None to keep none.

    Keep them only when docling reads a PDF. They sit beside the
    indexes, because a document is read again for each answer.
    """
    if settings.pdf_parser != "docling":
        return None
    from ish.adapters.parser.pdf._kept import KeptDocuments

    return KeptDocuments(index_dir(settings) / "docling")


def build_reader(
    settings: Settings,
    files: Files | None = None,
    within: Callable[[Path], Within] | None = None,
    rules_of: Callable[[Chunk], Sequence[Settings]] | None = None,
) -> Reader:
    """Return the reader of the text of a chunk as it was indexed.

    A parser may give a chunk text that the file does not hold line for
    line: an AsciiDoc section has its includes resolved. Parse the file
    again with the same parser and return the text of the same chunk, or
    else of a chunk with the same lines, so a model reads what the index
    embedded. Read the lines of the file when the parse fails or no chunk
    has those lines, as when the file changed after it was indexed.

    Keep the chunks of the last ``ask_files`` files parsed. An answer reads
    ten chunks, most of them from a few files, and a follow-up search adds
    five more. A server keeps more, because an AsciiDoc file with large
    includes takes seconds to parse. The ``Reader`` runs one read at a
    time, so a warm-up on one thread and a question on another share the
    cache, and a question reads before the warm-up. Read through *files*,
    so a tree from a source reads from there.

    *within* gives what the includes of a file may read. It gives the
    same ``Within`` for each file of one tree. Without it, an include
    reads from the sources alone. The parsers and the chunks kept for one
    ``Within`` are never used for another, because each file that a
    parser read stays in it. The same holds for the settings that a parser
    read a file with.

    *rules_of* gives the settings to read a chunk with, those of the index
    that gave it first. One search reads several indexes, and the config files
    of each tree decide how its files became chunks. Try the next settings when
    no parse with the ones before them gives the chunk: an index can be older
    than the config of its tree. A chunk that has only the same lines counts
    after that, because it can be another part of the file. Without *rules_of*,
    *settings* decide for every file.

    The ``prefetch`` of the reader gets the files of a question from a
    tree on a server: the files of its chunks that no parse holds, in
    one request, then their includes, one level a request.
    """
    from collections import OrderedDict

    from ish.domain.text import decode

    reader = files or Files()
    sources = includes_within((), reader)
    built: dict[tuple[Within, Settings], dict[str, Parser]] = {}
    parsed: OrderedDict[
        tuple[Path, object, Within, Settings], dict[tuple[int | str | None, ...], str]
    ] = OrderedDict()
    keep = max(1, settings.ask_files)

    def bounds_of(path: Path) -> Within:
        return sources if within is None else within(path)

    def each_of(chunk: Chunk) -> Sequence[Settings]:
        return (settings,) if rules_of is None else rules_of(chunk)

    def parsers_in(bounds: Within, rules: Settings) -> dict[str, Parser]:
        if (bounds, rules) not in built:
            confined = Confined(reader, bounds)
            built[bounds, rules] = {
                parser.language: parser
                for parser in build_parsers(rules, files=confined, answering=True)
            }
        return built[bounds, rules]

    def read(chunk: Chunk) -> str | None:
        try:
            stamp = reader.version(chunk.path)
        except OSError:
            return None
        each = each_of(chunk)
        for way in (from_same_chunk, from_same_lines, from_place_or_lines):
            for rules in each:
                text = way(chunk, stamp, bounds_of(chunk.path), rules)
                if text is not None:
                    return text
        return None

    def from_same_chunk(
        chunk: Chunk, stamp: object, bounds: Within, rules: Settings
    ) -> str | None:
        return parse(chunk, stamp, bounds, rules).get(chunk.identity)

    def from_same_lines(
        chunk: Chunk, stamp: object, bounds: Within, rules: Settings
    ) -> str | None:
        return parse(chunk, stamp, bounds, rules).get(chunk.identity[:2])

    def parse(
        chunk: Chunk, stamp: object, bounds: Within, rules: Settings
    ) -> dict[tuple[int | str | None, ...], str]:
        # Keep each text under its chunk and under its lines.
        parser = parsers_in(bounds, rules).get(chunk.language)
        key = (chunk.path, stamp, bounds, rules)
        texts = parsed.get(key)
        if texts is None and parser is not None:
            try:
                raw = reader.read_bytes(chunk.path)
                found = (
                    cast(Any, parser).parse_bytes(chunk.path, raw)
                    if is_binary(parser)
                    else parser.parse(chunk.path, decode(raw, rules.encodings))
                )
                texts = {
                    name: c.text for c in found for name in (c.identity[:2], c.identity)
                }
            except Exception:
                log.debug("Could not parse %s again", chunk.path, exc_info=True)
                texts = {}
            parsed[key] = texts
            if len(parsed) > keep:
                parsed.popitem(last=False)
        return texts or {}

    def from_place_or_lines(
        chunk: Chunk, _stamp: object, bounds: Within, rules: Settings
    ) -> str | None:
        parser = parsers_in(bounds, rules).get(chunk.language)
        if chunk.place is not None and parser is not None:
            # A file with no lines whose parse has no such chunk, such as
            # a PDF with no kept docling document: its parser may still
            # read the text at the place of the chunk.
            text = _read_place(parser, chunk, reader)
            if text is not None:
                return text
        return read_lines(chunk, rules.encodings, reader)

    def prefetch(chunks: Sequence[Chunk]) -> None:
        # Get the files of a tree on a server that no parse holds, then
        # what their includes read, so a question waits for a few
        # requests and not for one a file.
        by_parser: dict[tuple[Within, Settings, str], list[Path]] = {}
        for path, chunk in {c.path: c for c in chunks}.items():
            if reader.mount_of(path) is None:
                continue
            bounds, rules = bounds_of(path), each_of(chunk)[0]
            try:
                if (path, reader.version(path), bounds, rules) in parsed:
                    continue
            except OSError:
                continue
            by_parser.setdefault((bounds, rules, chunk.language), []).append(path)
        reader.prefetch([path for paths in by_parser.values() for path in paths])
        for (bounds, rules, language), paths in by_parser.items():
            parser = parsers_in(bounds, rules).get(language)
            ahead = getattr(parser, "prefetch", None)
            if ahead is None:
                continue
            # A prefetch is a hint. A file its parser cannot read fails
            # in the read of the question, which falls back to the lines.
            try:
                ahead(paths)
            except Exception:
                log.debug("Could not prefetch the includes of %s", paths, exc_info=True)

    return Reader(read, prefetch=prefetch)


def _read_place(parser: Parser, chunk: Chunk, files: Files) -> str | None:
    """Return the text *parser* reads at the place of *chunk*, or None."""
    reader = getattr(parser, "read_place", None)
    if reader is None or chunk.place is None:
        return None
    try:
        return reader(chunk.path, files.read_bytes(chunk.path), chunk.place)
    except Exception:
        log.debug("Could not read %s at its place", chunk.path, exc_info=True)
        return None


def context_window(settings: Settings) -> int | None:
    """Return the window to ask the backend for, or None at the default.

    The default is what the backend already does, so asking for it
    changes nothing and is not asked. A wider window is passed through.
    """
    from ish.adapters.parser._limits import DEFAULT_CONTEXT_TOKENS

    if settings.context_tokens == DEFAULT_CONTEXT_TOKENS:
        return None
    return settings.context_tokens


def document_languages(settings: Settings) -> frozenset[str]:
    """Return each language that holds documents, such as Markdown.

    The language alone decides, so a document in a directory of tests is a
    document too. The ``type:`` filter reads its path first.
    """
    return frozenset(
        name for name, held in categories(all_parsers(settings)).items() if held == DOC
    )


def windowed(settings: Settings) -> Callable[[Chunk], bool]:
    """Return which chunks get a vector for each window of a few lines.

    With ``doc_windows``, the chunks of documents. A section of prose says
    many things, and a window finds one of them. Code divides into
    definitions that each say one thing, so a chunk of code keeps its one
    vector. Windows are off by default: on this repository they gave the
    documents more chances than the code and cost 8 points of conceptual
    top-1.
    """
    if not settings.doc_windows:
        return _no_windows
    documents = document_languages(settings)

    def is_document(chunk: Chunk) -> bool:
        return chunk.language in documents

    return is_document


def _no_windows(chunk: Chunk) -> bool:
    """Give no chunk windows."""
    return False


def chunking_stamp(settings: Settings) -> str:
    """Name how the settings divide a file into chunks.

    Carry every input to the division: the parsers' version, the size
    cap, the count cap, the reader of a PDF, the version of each package
    of ``extensions`` that gives a parser, and a digest of the parsers
    directory of the user. A refresh of an index that holds another stamp
    reads every file that it finds, and leaves the others stale.

    Take the stamp before you load the parsers. A stamp older than the code
    that made the chunks costs one more pass. A newer one keeps the old
    chunks for ever.
    """
    from ish.adapters.parser._limits import chars_for

    cap = chars_for(settings.context_tokens)
    stamp = f"{CHUNKING_VERSION}:{cap}:{settings.max_chunks}"
    # docling divides a PDF where text does not, so a change of reader
    # reads every file again. The default keeps the stamp it had.
    if settings.pdf_parser != "text":
        stamp = f"{stamp}:pdf={settings.pdf_parser}"
    # A package can replace a built-in parser, and a new version of it can
    # divide a file in another way.
    if settings.extensions:
        from ish.adapters.parser._plugins import parser_versions

        if packages := parser_versions(tuple(settings.extensions)):
            stamp = f"{stamp}:extensions={','.join(packages)}"
    # A parser of the user can replace a built-in one, and has no version.
    if settings.plugins:
        from ish.adapters.parser._plugins import parsers_digest

        if digest := parsers_digest(plugin_dir()):
            stamp = f"{stamp}:parsers={digest}"
    # Windows are more vectors of the same chunks, so turning them on or
    # off reads every file again, as a new division would.
    return f"{stamp}:windows" if settings.doc_windows else stamp


def build_embedder(settings: Settings, *, for_a_person: bool = True) -> Embedder:
    """Construct the selected embedding backend.

    A person waits for its queries, so each one holds back the documents that
    another process embeds. Give *for_a_person* as False when nobody waits.

    A model has to be on the machine already when only a file of a tree
    names it or its backend, so a tree does not choose what ish downloads.
    Raise ``ModelUnavailable`` when this machine lacks the package of the
    backend, or such a model.
    """
    try:
        backend = EMBEDDERS[settings.embedder]
    except KeyError:
        valid = ", ".join(sorted(EMBEDDERS))
        raise ValueError(
            f"Unknown embedder {settings.embedder!r}. Valid backends: {valid}"
        ) from None

    of_a_tree = isinstance(settings.model, ModelOfATree)
    try:
        return backend.from_option(
            settings.model,
            context_tokens=context_window(settings),
            pull=settings.ollama_pull,
            runtime=runtime_dir() if for_a_person else None,
            **({"local_only": True} if of_a_tree else {}),
            **({"host": settings.ollama_host} if settings.ollama_host else {}),
        )
    except ModuleNotFoundError as exc:
        raise ModelUnavailable(
            f"Embedder backend {settings.embedder!r} is not installed: {exc}. "
            "Install the matching optional dependency."
        ) from exc


def build_language_model(
    settings: Settings, *, brief: bool = False, tree: Path | None = None
) -> "LanguageModel":
    """Construct the language model that writes answers.

    Build a backend only when ``allowed_language_models`` names it. A
    backend receives the text of the documents, so there is no default
    and no fallback: an unset, unknown, or disallowed backend raises.
    With *brief*, its instructions ask for the short answer alone. With
    *tree* and ``answer_tools``, a backend that can read files reads the
    files of that tree before it answers. A brief answer reads none.
    """
    reads = tree if settings.answer_tools and not brief else None
    return _language_model(settings, settings.answer_model, brief=brief, tree=reads)


# The rerank model that turns the rerank off.
NO_RERANK = "none"


def build_reranker(settings: Settings) -> "LanguageModel | None":
    """Construct the model that picks which chunks an answer reads, or None.

    Run ``rerank_model`` on the same backend as the answer, behind the
    same allowlist, so choosing sends text nowhere that answering does
    not. With no rerank model set, take the default of the backend, and
    return None when it has none or the setting says ``none``.
    """
    backend = LANGUAGE_MODELS.get(settings.language_model)
    model = settings.rerank_model or getattr(backend, "default_rerank_model", "")
    if not model or model == NO_RERANK:
        return None
    return _language_model(settings, model)


def _language_model(
    settings: Settings, model: str, *, brief: bool = False, tree: Path | None = None
) -> "LanguageModel":
    from ish.application.ports.language_model import LanguageModelError

    name = settings.language_model
    if not name:
        raise LanguageModelError(
            "No language model is set. Set language_model to answer questions."
        )
    if name not in settings.allowed_language_models:
        allowed = ", ".join(settings.allowed_language_models) or "none"
        raise LanguageModelError(
            f"Language model {name!r} is not allowed. "
            f"allowed_language_models: {allowed}"
        )
    try:
        backend = LANGUAGE_MODELS[name]
    except KeyError:
        valid = ", ".join(sorted(LANGUAGE_MODELS)) or "none"
        raise LanguageModelError(
            f"Unknown language model {name!r}. Valid backends: {valid}"
        ) from None
    prompts = build_prompts(settings)
    return backend(
        model,
        prompts=prompts.briefly() if brief else prompts,
        tree=tree,
        options=call_options(settings),
    )


def call_options(settings: Settings) -> "CallOptions":
    """Return what each call of a language model may do, from *settings*."""
    from ish.adapters.language_model._calls import CallOptions

    trace = Path(settings.ask_trace).expanduser() if settings.ask_trace else None
    return CallOptions(
        prompt_cache=settings.prompt_cache,
        read_usd=settings.ask_read_usd,
        trace=trace,
        answer_effort=settings.answer_effort,
        rerank_effort=settings.rerank_effort,
        check_effort=settings.check_effort,
        fallback_model=settings.claude_fallback_model,
        claude=settings.claude_command,
        ollama_host=settings.ollama_host,
        timeout=settings.answer_timeout,
        budget_chars=settings.ask_chars,
        resume=settings.resume_turns,
        autocompact=settings.autocompact,
    )


def build_prompts(settings: Settings) -> "Prompts":
    """Read the instructions, from ``prompt_dir`` where it holds a file, with notes."""
    from ish.adapters.language_model._prompts import load

    directory = Path(settings.prompt_dir).expanduser() if settings.prompt_dir else None
    return load(
        directory,
        answer_notes=settings.answer_notes,
        rerank_notes=settings.rerank_notes,
        grepable=listing(parse_grepable(settings.grepable)),
        searches_a_turn=settings.ask_searches,
    )


# The file in the data directory where a server keeps the logins it gave.
LOGIN_FILE = "logins.jsonl"


def login_file() -> Path:
    """Return the file where a server keeps the logins it gave.

    Keep it in the data directory of the user that runs the server. A
    `cache_dir` that the user sets moves the indexes and never the
    logins.
    """
    return data_dir() / LOGIN_FILE


# The file beside the user config where a client keeps its login tokens.
TOKEN_FILE = "logins.json"

# Seconds in a day, for `login_days`.
DAY_SECONDS = 86_400


def build_chat_store(settings: Settings) -> Any:
    """Construct the store of the chats of the user, or None with ``keep_chats`` off.

    Keep the chats in the data directory of the user, beside the
    indexes, and not in the cache: a person reads them again.
    """
    if not settings.keep_chats:
        return None
    from ish import paths
    from ish.adapters.chat_store import ChatFolder

    return ChatFolder(paths.data_dir() / "chats")


def build_access(settings: Settings) -> "Access":
    """Construct what admits the requests of a server over HTTP.

    Build each method that ``auth`` names. A method that admits a bearer
    token checks each request, and a method that checks a password signs
    users in for ``login_days``. Keep the logins in a file beside the
    indexes. Import the methods here, so a run that serves no HTTP loads
    none of them. Raise ``ValueError`` when ``auth`` names no method or
    an unknown one, and when a method lacks a value it needs.
    """
    from ish.adapters.authenticator import AUTHENTICATORS
    from ish.adapters.login_store import LoginFile
    from ish.application.access import Access
    from ish.application.ports.authenticator import Authenticator, SignIn

    if not settings.auth:
        raise ValueError(
            "Set auth to the ways the server admits a request, "
            'such as auth = ["token"].'
        )
    unknown = [name for name in settings.auth if name not in AUTHENTICATORS]
    if unknown:
        valid = ", ".join(sorted(AUTHENTICATORS))
        raise ValueError(f"Unknown auth method {unknown[0]!r}. Valid methods: {valid}")
    # What the methods may read. Each one reads only its own keys.
    options = {
        "token": os.environ.get(MCP_TOKEN_ENV_VAR, ""),
        "token_variable": MCP_TOKEN_ENV_VAR,
        "ldap_url": settings.ldap_url,
        "ldap_user_dn": settings.ldap_user_dn,
        "ldap_bind_dn": settings.ldap_bind_dn,
        # Only a server with a service account reads its password.
        "ldap_bind_password": _ldap_password() if settings.ldap_bind_dn else "",
        "ldap_base": settings.ldap_base,
        "ldap_user_filter": settings.ldap_user_filter,
        "ldap_group": settings.ldap_group,
        "ldap_starttls": "true" if settings.ldap_starttls else "",
    }
    methods = {
        name: AUTHENTICATORS[name](options) for name in dict.fromkeys(settings.auth)
    }
    return Access(
        [method for method in methods.values() if isinstance(method, Authenticator)],
        {
            name: method
            for name, method in methods.items()
            if isinstance(method, SignIn)
        },
        LoginFile(login_file()),
        settings.login_days * DAY_SECONDS,
    )


def token_file() -> Path:
    """Return the file where this machine keeps its login tokens.

    Keep it beside the config file of the user, which no tree can name.
    """
    return user_config_path().parent / TOKEN_FILE


def _ldap_password() -> str:
    """Return the password of the LDAP service account, or an empty text.

    Read ``ISH_LDAP_BIND_PASSWORD``, or else the file that
    ``ISH_LDAP_BIND_PASSWORD_FILE`` names, as Docker mounts a secret.
    Drop one line break at the end of the file. Raise ``ValueError``
    when the file cannot be read, and name the variable, not the file
    content.
    """
    password = os.environ.get(LDAP_PASSWORD_ENV_VAR, "")
    named = os.environ.get(LDAP_PASSWORD_FILE_ENV_VAR, "")
    if password or not named:
        return password
    try:
        text = Path(named).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(
            f"Cannot read the file {LDAP_PASSWORD_FILE_ENV_VAR} names: "
            f"{type(exc).__name__}"
        ) from None
    return text.removesuffix("\n").removesuffix("\r")


def build_chunk_source(settings: Settings) -> "ChunkSource":
    """Construct the source that reads the chunks of the server at ``remote``.

    Read the token from ``ISH_MCP_TOKEN``, or from ``ISH_MCP_TOKEN_NAME``
    for a server with a name, or else the login token that ``ish remote
    login`` kept for that URL. Import the adapter here, so a run that reads
    no server loads no client. Raise ``ChunkSourceError`` for a name that
    no server has, for a URL that is not http or https, for no token, for
    a login token that has expired, and for a token file that ish refuses.
    """
    import datetime
    import time

    from ish.adapters._logins import TokenFile, TokenFileError
    from ish.adapters.chunk_source.mcp import McpChunkSource
    from ish.application import named_servers
    from ish.application.ports.chunk_source import ChunkSourceError

    why = named_servers.problem(settings.remote, settings.remotes)
    if why:
        raise ChunkSourceError(why)
    name = named_servers.name_of(settings.remote, settings.remotes)
    variable = named_servers.token_variable(MCP_TOKEN_ENV_VAR, name)
    sign_in = named_servers.login_line(name)
    token = os.environ.get(variable, "")
    if token:
        return McpChunkSource(settings.remote, token, variable, sign_in=sign_in)
    try:
        saved = TokenFile(token_file()).get(settings.remote)
    except (OSError, TokenFileError) as exc:
        raise ChunkSourceError(str(exc)) from exc
    if saved is not None and saved.expires <= time.time():
        ended = datetime.datetime.fromtimestamp(saved.expires, datetime.UTC)
        raise ChunkSourceError(
            f"Your login to {settings.remote} ended on "
            f"{ended:%Y-%m-%d %H:%M} UTC. Run: {sign_in}"
        )
    return McpChunkSource(
        settings.remote,
        saved.token if saved else "",
        variable,
        login=saved is not None,
        sign_in=sign_in,
    )


def read_json(request: Any, most: int, seconds: float) -> Any:
    """Send *request* over HTTP and return the JSON of its reply.

    An interface that asks a service of its own sends the request here,
    with the bounds that every adapter has. Read at most *most* bytes. Give
    the head of the reply *seconds*, and its body the same time again.
    Raise ``OSError`` when no whole reply arrives,
    ``http.client.HTTPException`` for a reply that breaks HTTP, and
    ``ValueError`` for a body that is too long or no JSON.
    """
    from ish.adapters._http import NotJson, decoded, open_request, read_within

    try:
        with open_request(request, seconds) as response:
            return decoded(read_within(response, most, seconds))
    except NotJson as exc:
        raise ValueError(str(exc)) from exc


def build_login(settings: Settings) -> "Login":
    """Construct what signs this machine in to the server at ``remote``.

    Import the adapter here, so a run that signs nobody in loads none of
    it. Raise ``LoginError`` for a name that no server has, and for a URL
    that it refuses.
    """
    from ish.adapters._logins import TokenFile
    from ish.adapters.login import HttpLogin
    from ish.application import named_servers
    from ish.application.ports.login import LoginError

    why = named_servers.problem(settings.remote, settings.remotes)
    if why:
        raise LoginError(why)

    return HttpLogin(settings.remote, TokenFile(token_file()))


# The files in the data directory of the user that belong to the daemon.
DAEMON_LOCK = "daemon.lock"
DAEMON_FILE = "daemon.json"

# The log of a daemon that a host started, in the state directory of the user.
DAEMON_LOG = "daemon.log"


def daemon_socket() -> Path:
    """Return the socket file of the daemon of this data directory.

    Linux and macOS have one. On Windows the daemon opens a pipe, and no file.
    The name holds a digest of the data directory. Two data directories of
    one user then never share a socket. Only a daemon that starts calls
    this: a program finds the daemon through ``read_daemon()``.
    """
    digest = hashlib.sha256(os.fsencode(data_dir().resolve())).hexdigest()[:12]
    return runtime_dir().absolute() / f"daemon-{digest}.sock"


def build_daemon_lock() -> "DaemonLock":
    """Construct the lock that a daemon holds for its life. Take nothing."""
    from ish.adapters.channel._daemon_lock import DaemonLock

    return DaemonLock(data_dir() / DAEMON_LOCK)


def closed_to_a_daemon() -> Path | None:
    """Return the directory that no daemon of this user can write in, or None.

    A daemon makes its lock and its record in the data directory. Make nothing.
    """
    directory = data_dir().absolute()
    # A drive of Windows that is not there has no parent but itself.
    while not os.path.exists(directory) and directory != directory.parent:
        directory = directory.parent
    return None if os.access(directory, os.W_OK | os.X_OK) else directory


def daemon_log_file() -> Path:
    """Return the log file of a daemon that ish starts. It can be missing."""
    return state_dir() / DAEMON_LOG


def daemon_log() -> "tuple[Path, DaemonLock]":
    """Return the log file of the daemon, and the lock of its one writer.

    Two data directories of one user can each have a daemon, and they share the
    file. Make the directory, which only this user can enter. Raise ``Unreachable``
    when that is not possible. Open and take nothing.
    """
    from ish.adapters.channel._daemon_lock import DaemonLock

    path = daemon_log_file()
    if not on_windows():
        from ish.adapters.channel.unix import make_private

        make_private(path.parent)
    return path, DaemonLock(path.with_name(f"{DAEMON_LOG}.lock"))


def build_doorway(lock: "DaemonLock") -> "Doorway":
    """Open the place where programs reach the daemon that holds *lock*.

    Take the lock when *lock* does not hold it. Raise ``DoorwayTaken`` when
    another daemon holds it. Raise ``Unreachable`` when the doorway does not
    open. On Windows the doorway is a pipe, whose name and key are new each time.
    """
    if on_windows():
        from ish.adapters.channel import pipe

        return pipe.open_doorway(lock)
    from ish.adapters.channel import unix

    return unix.open_doorway(daemon_socket(), lock)


def build_channel(address: str) -> "Channel":
    """Connect to the daemon at *address*, as ``read_daemon()`` gives it.

    Raise ``Unreachable`` when nobody listens there. On Windows, read the key of
    the pipe from the record, so no caller holds it. A record of another address
    says that the daemon at *address* is gone. A record with no key names no pipe.
    """
    if on_windows():
        from ish.adapters.channel import pipe
        from ish.application.ports.channel import Unreachable

        record = read_daemon()
        if record is None or record.address != address or not record.key:
            raise Unreachable("absent", Path(address))
        return pipe.connect(address, record.key)
    from ish.adapters.channel import unix

    return unix.connect(Path(address))


def read_daemon() -> "DaemonRecord | None":
    """Return what the daemon says of itself, or None when none said it.

    The record of a daemon that died stays. The lock says whether one runs.
    """
    from ish.adapters.channel._daemon_file import read_record

    return read_record(data_dir() / DAEMON_FILE)


def write_daemon(record: "DaemonRecord") -> None:
    """Say to the other programs where the daemon is. Hold the daemon lock."""
    from ish.adapters.channel._daemon_file import write_record

    write_record(data_dir() / DAEMON_FILE, record)


def forget_daemon(lock: "DaemonLock") -> None:
    """Delete the record of the daemon that holds *lock*, and no other record."""
    from ish.adapters.channel._daemon_file import delete_record

    if lock.held():
        delete_record(data_dir() / DAEMON_FILE)


def load_readers() -> None:
    """Load each module that ish imports only when a read or an answer needs it.

    A program that stays open can wait for hours before its first call, and an
    update can move a module in that time.
    """
    for language in PARSERS.values():
        import_module(language.build.__module__)
    list(LANGUAGE_MODELS.values())
    for name in ("asking", "sources"):
        import_module(f"ish.application.{name}")
    for name in (
        "_extensions",
        "parser._plugins",
        "vcs.git",
        "vector_store.federated",
    ):
        import_module(f"ish.adapters.{name}")


def build_daemon(
    settings: Settings | None = None, *, starter: "DaemonStarter | None" = None
) -> "Daemon":
    """Construct what a program asks of the daemon of the user. Call nothing.

    With *settings*, each call raises ``NoDaemon`` when the daemon writes the
    indexes in another directory than *settings* name. With None, take the
    daemon that runs, whatever directory it writes. With *starter*, a call that
    finds no daemon starts one, and a call that finds one of an older ish replaces
    it, unless the option ``daemon`` is ``never``. A program that only looks gives
    none.

    The program keeps the version that the disk held at its first call of this
    function, and the modules that a call needs. So a program that stays open makes
    that call as it starts, before an update can change the disk.
    """
    from ish.adapters._mcp import VERSION
    from ish.adapters.daemon.mcp import McpDaemon

    for name in ("_daemon_file", "pipe" if on_windows() else "unix"):
        import_module(f"ish.adapters.channel.{name}")

    runs = build_daemon_lock().taken
    index = None if settings is None else index_dir(settings).resolve()
    start = None if starter is None else starter.start
    return McpDaemon(
        read_daemon,
        build_channel,
        runs,
        index,
        start=start,
        version=VERSION,
        replaces=starter is not None and starter.allowed,
    )


SERVICE_SECONDS = 2.0
"""How long the service manager has for one command of a program that needs a daemon.

After a command with no answer, the program starts the daemon itself. A manager
that answers each command just in time can need longer than the program looks for
the daemon.
"""


def build_starter(settings: Settings) -> "DaemonStarter":
    """Construct what starts the daemon for ``build_daemon()``. Start nothing.

    The daemon reads its own settings. *settings* only say whether to start one.
    Raise ``ConfigError`` when they say it with a word that ish does not know, so
    ``daemon = false`` starts none.
    """
    from ish.adapters.starter.detached import DetachedStarter
    from ish.application.starting import DaemonStarter

    words = choices_of("daemon")
    if settings.daemon not in words:
        raise ConfigError(
            f"Option 'daemon' has an invalid value {settings.daemon!r}. It takes "
            f"{' or '.join(words)}"
        )

    def free() -> bool:
        """Take the lock as a daemon would, and free it at once."""
        lock = build_daemon_lock()
        try:
            return lock.take()
        finally:
            lock.free()

    return DaemonStarter(
        build_service_manager(seconds=SERVICE_SECONDS),
        DetachedStarter([*daemon_command(console=True), "--detached"]),
        free,
        allowed=settings.daemon != "never",
    )


def kept_from_the_daemon(environ: Mapping[str, str]) -> list[str]:
    """Return each variable with an address that a daemon of a program does not get.

    Its value holds a user, a password, a query, or a fragment.
    """
    from ish.adapters.starter._environment import kept_back

    return kept_back(environ)


# The program that keeps the indexes current.
DAEMON = "ish.interfaces.daemon"


def daemon_command(platform: str = sys.platform, *, console: bool = False) -> list[str]:
    """Return the command line of the daemon.

    ``-P`` runs no module of the directory that the daemon starts in. *console* is
    the one of ``programs.python()``, for a caller that hides the console.
    """
    return [programs.python(platform, console=console), "-P", "-m", DAEMON]


def build_service_manager(
    platform: str = sys.platform, *, seconds: float | None = None
) -> "ServiceManager":
    """Construct the manager of the service on *platform*. Call no program.

    A system with no manager of its own gets the one of Linux. Each command of the
    system has *seconds* to answer, or the time of the adapter with None.
    """
    from ish.adapters.service_manager import SERVICE_MANAGERS

    chosen = SERVICE_MANAGERS.get(platform, SERVICE_MANAGERS["linux"])
    return chosen(daemon_command(platform), seconds=seconds)


def build_watch_list() -> "WatchList":
    """Construct the list of the paths that the daemon keeps: ``watch_trees``.

    A change goes to the config file of the user. A variable or a named config
    file wins over that file, so each change then raises ``ConfigError``.
    """
    from ish.adapters.watch_list.config_file import ConfigFileList
    from ish.settings import ConfigError, load_settings

    option, file = "watch_trees", user_config_path()

    def check() -> None:
        # Only a change loads the library that keeps the comments. Load it before
        # the read, so another program has little time to write in between.
        from ish import config_file

        above = config_file.overridden_by(Path.cwd(), option)
        if above is not None:
            raise ConfigError(
                f"{above} sets {option}, which wins over {file}. "
                "Change the paths there."
            )

    def write(trees: list[str]) -> None:
        from ish import config_file

        config_file.write(file, option, trees)

    return ConfigFileList(
        lambda: load_settings(projects=False).watch_trees, write, check
    )


def build_documents(settings: Settings) -> frozenset[str]:
    """Return each language whose parser reads a document that is not text.

    A chunk of such a language opens in its own program, and its link
    names no lines.
    """
    return documents(all_parsers(settings))


def document_suffixes(settings: Settings) -> frozenset[str]:
    """Return each suffix of a document that is not text, such as ``.pdf``.

    Name one that no enabled language reads too, because its file holds no lines.
    """
    parsers = (language.build() for language in all_parsers(settings).values())
    return frozenset(
        suffix for parser in parsers if is_binary(parser) for suffix in parser.suffixes
    )


def build_link_resolver(settings: Settings, root: Path) -> LinkResolver:
    """Link chunks under *root* to ``link_base``, or to their files on disk.

    Link a chunk of a tree on a server to the web page of its file: the
    ``link`` of its entry, or the page of a host that ``page_template()``
    knows. A tree with neither gives its chunks no link.
    """
    found = build_documents(settings)
    links: LinkResolver = (
        BaseUrl(settings.link_base, root, documents=found)
        if settings.link_base
        else FileUri(documents=found)
    )
    trees = source_roots(settings)
    if not trees:
        return links
    templates = {
        place: tree.link or page_template(tree.address, tree.kind, tree.revision)
        for place, tree in trees.items()
    }
    return TreePage(templates, links, found)


def model_id(settings: Settings, embedder: Embedder) -> str:
    """Identify the model that produced a vector.

    Read the identity the adapter reports, so changing a backend default
    invalidates the vectors it produced. Name the window when it is not
    the default, because a model given more of a text produces another
    vector for it, and the two must never mix. ``stored_name()`` keeps
    the vectors of a model with and without its task prefixes apart.
    """
    name = stored_name(embedder.model_name) or "default"
    window = context_window(settings)
    suffix = "" if window is None else f"@{window}"
    return f"{settings.embedder}:{name}{suffix}"


def index_dir(settings: Settings) -> Path:
    """Return the directory that holds the persistent indexes.

    Use the data directory rather than the cache directory. An index of
    a large tree costs hours to build, and a cache directory may be
    deleted at any time by the system.
    """
    if settings.cache_dir:
        return Path(settings.cache_dir)
    return data_dir()


def count_index(path: Path) -> int:
    """Return how many chunks the one index file at *path* holds."""
    from ish.adapters.vector_store.sqlite import count_chunks

    return count_chunks(path)


def catalog(settings: Settings) -> IndexCatalog:
    """Return the catalog of stored indexes the settings point at."""
    return IndexCatalog(index_dir(settings))


def named_sources(settings: Settings) -> tuple[NamedSource, ...]:
    """Return each entry of the ``sources`` option, with the kinds it can name.

    A package of ``extensions`` gives a kind by the name of an entry point,
    so this imports no package.
    """
    kinds: Collection[str] = ()
    # Import here, so a run with no source on a server loads no client of one.
    if settings.sources and settings.extensions:
        from ish.adapters.file_source import available_sources

        kinds = frozenset(available_sources(settings.extensions))
    return parse_sources(settings.sources, kinds)


def source_roots(settings: Settings) -> dict[Path, NamedSource]:
    """Return each source of the ``sources`` option by the root of its tree here.

    The root is a directory beside the indexes, named after the tree. It
    stays empty: it gives each file of the tree a path, and the index a
    tree to describe. A run that leaves no index reads no tree.
    """
    if settings.no_cache or not settings.sources:
        return {}
    base = tree_base(settings)
    return {
        base / source.name: source for source in named_sources(settings) if source.url
    }


def source_places(settings: Settings) -> dict[Path, str]:
    """Return the name of each directory of the ``sources`` option, by its path.

    ish indexes such a directory where it is, as any tree on the disk.
    """
    return {
        Path(source.path).resolve(): source.name
        for source in named_sources(settings)
        if source.path
    }


def source_labels(settings: Settings) -> dict[Path, tuple[str, ...]]:
    """Return the labels of each source with labels, by its root on this machine."""
    base = tree_base(settings)
    return {
        Path(source.path).resolve() if source.path else base / source.name: (
            source.labels
        )
        for source in named_sources(settings)
        if source.labels
    }


def source_credits(settings: Settings) -> dict[Path, str]:
    """Return the credit that the user gave each source, by its root here."""
    credits = parse_texts(settings.source_credit)
    named = source_places(settings) | {
        root: tree.name for root, tree in source_roots(settings).items()
    }
    return {root: credits[name] for root, name in named.items() if name in credits}


def source_names(settings: Settings) -> Files:
    """Return Files that name each path of a source and reach no server.

    A rule of ``path_types`` or ``path_labels`` matches the name of a
    path, and the registry that reads the rules builds no file source.
    """
    base = tree_base(settings)
    named = source_places(settings) | {
        root: tree.name for root, tree in source_roots(settings).items()
    }
    return Files(base=base, places=named)


def source_globs(settings: Settings) -> list[SourceGlobs]:
    """Return the include and exclude globs of each source that has some.

    Give each by the root of its tree on this machine. A scan applies
    the globs of a source to its files, wherever the scan starts.
    Raise ``ValueError`` for a glob of a name that no source has.
    """
    trees = {tree.name for tree in named_sources(settings)}
    globs: dict[str, tuple[list[str], list[str]]] = {}
    for option, entries in (
        ("source_include", settings.source_include),
        ("source_exclude", settings.source_exclude),
    ):
        # Check the form of each entry, then keep its glob as written.
        for (name, _pattern), entry in zip(
            glob_rules(entries, option), entries, strict=True
        ):
            if name not in trees:
                raise ValueError(
                    f"The {option!r} option names {name!r}, which no source has."
                )
            glob = entry.partition("=")[2].strip()
            globs.setdefault(name, ([], []))[option == "source_exclude"].append(glob)
    named = source_places(settings) | {
        place: tree.name for place, tree in source_roots(settings).items()
    }
    return [
        SourceGlobs(place, tuple(globs[name][0]), tuple(globs[name][1]))
        for place, name in named.items()
        if name in globs
    ]


def tree_base(settings: Settings) -> Path:
    """Return the directory that holds the root of each tree on a server.

    The path of a root under it is the name of the tree, so a folder
    of the name is a directory here.
    """
    return index_dir(settings).resolve() / "trees"


def of_no_source(settings: Settings, files: Files, tree: Path) -> bool:
    """Return True for the root of a source that *files* does not name.

    Such a root is an empty directory beside the indexes. A refresh that reads
    it as a tree of the disk finds no file, and drops every chunk of the index.
    """
    base = tree_base(settings)
    return (tree == base or base in tree.parents) and not files.virtual(tree)


def not_a_source(tree: Path) -> str:
    """Return what a refresh of *tree* says when ``of_no_source()`` is True."""
    return (
        f"{tree} is the directory of a source that your config file does not "
        "name. ish leaves its index as it is. To refresh it, name the source "
        f"in sources in {user_config_path()}."
    )


def locate(
    settings: Settings, path: Path, *, within: Sequence[Path] | None = None
) -> Path | None:
    """Return the path a person gave, on the disk or by the name of a source.

    The user file names the sources of a stored index. A scan of the disk and
    an index in memory also take a source from a flag or a variable, so look
    there after the user file.

    With *within*, the trees that a server over HTTP serves, return the
    path resolved, and only when ``served()`` allows it, as
    ``find_served()`` decides. A server serves the sources of the user file
    alone, because its searches read those.
    """
    files = build_files(index_settings(settings, None))
    if within is not None:
        return find_served(path, trees=within, files=files)
    return files.find(path) or build_files(settings).find(path)


def build_served(settings: Settings, trees: Sequence[Path]) -> Served:
    """Return the gate of what a server over HTTP sends: *trees* and the sources."""
    return Served(trees, build_files(index_settings(settings, None)))


def build_files(settings: Settings, *, indexed: bool = False) -> Files:
    """Return what reads the files of a session: the disk, and each tree on a server.

    Build each file source from the registry by the kind of its URL. A
    source reaches its server only when it lists or reads. With
    *indexed*, read a file of a tree at the version its index holds, so
    a preview and an answer read the text the chunks were made from. A
    refresh must read the newest version, so it never asks for that.
    Name each directory of the ``sources`` option too. A source that keeps
    its listing for the next one gets a directory beside the indexes, because
    the listing protects them and must live as long.
    """
    roots = source_roots(settings)
    places = source_places(settings)
    base = tree_base(settings)
    labels = source_labels(settings)
    credits = source_credits(settings)
    if not roots and not places:
        return Files()
    named = partial(Files, base=base, places=places, labels=labels, credits=credits)
    if not roots:
        return named()
    from ish.adapters.file_source import available_sources
    from ish.application.ports.file_source import Keeping

    registry = available_sources(settings.extensions)
    sources = {
        root: registry[tree.kind](tree.address, tree.revision)
        for root, tree in roots.items()
    }
    for source in sources.values():
        if isinstance(source, Keeping):
            source.keep_in(index_dir(settings) / "listings")
    if not indexed:
        return named(sources)
    from ish.adapters.vector_store.sqlite import SqliteVectorStore

    indexes = {root: catalog(settings).path_for(root) for root in sources}

    def stamp_in_index(path: Path) -> FileStamp | None:
        # Files ask only about a file under the root of a tree.
        root = next(root for root in indexes if root in path.parents)
        stamp = SqliteVectorStore.read_stamp(indexes[root], path)
        # A file that waits to be read again holds no version to ask for.
        # The mark of a scan is no part of the version a server knows.
        return None if stamp is None or stamp == STALE else stamp.unmarked()

    return named(sources, stamp_in_index)


def indexed_versions(
    settings: Settings, trees: Sequence[Path]
) -> dict[Path, FileStamp]:
    """Return the version that the index of each of *trees* holds of each file.

    A reader of many files of a source on a server asks here once. The files of
    ``build_files()`` ask the index again for each read.
    """
    from ish.adapters.vector_store.sqlite import SqliteVectorStore

    indexes = catalog(settings)
    found: dict[Path, FileStamp] = {}
    for tree in trees:
        found |= SqliteVectorStore.read_stamps(indexes.path_for(tree))
    return found


def build_stores(
    settings: Settings,
    root: Path,
    embedder: Embedder,
    identity: RepositoryCheckout | None = None,
    files: Files | None = None,
    *,
    create: bool = False,
    reads: bool = False,
    entries: Sequence[IndexEntry] | None = None,
    takes: stored.Takes | None = None,
    on_unread: Callable[[StoreUnreadable], None] = lambda _exc: None,
) -> tuple[VectorStore | None, VectorReader]:
    """Build what a search of *root* reads, and what a refresh of it writes.

    Return the writable index of the named tree, or None when no index
    may be written, beside the reader a search consults. Persist to disk
    unless the caller asked for a run that leaves none. Otherwise
    ``select_stores()`` decides which indexes to open, over the
    catalog, git, and SQLite stores. *identity* is the repository and
    the checkout of *root*, when the caller knows them. *files* names the
    trees on a server. Build a new index only with *create*, and with *reads*
    write to none. *entries* is a listing of the catalog the caller already
    holds. *takes* is the ``OuterTrees`` of the caller, or None for a new one.
    *on_unread* gets the error of each index that the reader leaves out.
    """
    if settings.no_cache:
        from ish.adapters.vector_store.pure_python import PurePythonVectorStore

        store = PurePythonVectorStore(ranker=rank)
        return store, store

    return select_stores(
        catalog(settings),
        root.resolve(),
        files if files is not None else Files(),
        repository_identity,
        _SqliteStores(model_id(settings, embedder)),
        identity=identity,
        federate=settings.federate,
        create=create,
        reads=reads,
        takes=takes or OuterTrees(),
        known=entries,
        on_unread=on_unread,
    )


class _SqliteStores:
    """Open each index as a SQLite store, and read several through one reader."""

    def __init__(self, model: str) -> None:
        self.model = model

    def open(
        self,
        path: Path,
        tree: Path,
        scope: RepositoryCheckout,
        shared: Path | None,
        siblings: Sequence[Path],
    ) -> VectorStore:
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        repository, checkout = scope
        return SqliteVectorStore(
            path,
            model_id=self.model,
            root=tree,
            repository=repository,
            checkout=checkout,
            shared=shared,
            siblings=list(siblings),
            ranker=rank,
        )

    def read(self, path: Path, tree: Path, shared: Path | None) -> VectorReader:
        from ish.adapters.vector_store.sqlite import SqliteReader

        return SqliteReader(
            path, model_id=self.model, root=tree, shared=shared, ranker=rank
        )

    def federate(
        self,
        readers: Sequence[VectorReader],
        scopes: Sequence[RepositoryCheckout],
        *,
        disjoint: bool,
    ) -> VectorReader:
        from ish.adapters.vector_store.federated import FederatedReader

        return FederatedReader(list(readers), disjoint=disjoint, scopes=list(scopes))


def build_prune(settings: Settings) -> stored.Prune:
    """Return what deletes the vectors of a shared store that no index names.

    Open the store through the index of *keeper*, which names the store
    it uses, and ask each of *others* first.
    """

    def prune(keeper: IndexEntry, others: Sequence[IndexEntry]) -> int:
        from ish.adapters.vector_store.sqlite import SqliteVectorStore

        store = SqliteVectorStore(
            keeper.path,
            model_id=model_id(settings, build_embedder(settings)),
            root=keeper.tree,
            repository=keeper.repository,
            checkout=keeper.checkout,
            siblings=[e.path for e in others],
            ranker=rank,
        )
        try:
            return store.prune_vectors()
        finally:
            store.close()

    return prune


def repository_identity(root: Path) -> RepositoryCheckout:
    """Return the repository *root* belongs to and the checkout it is in.

    Return a pair of None outside a repository, or when git cannot run.
    The application never learns what git is: the answer travels as two
    paths, and the index records them.
    """
    from ish.adapters.vcs.git import repository_of

    found = repository_of(root)
    if found is None:
        return None, None
    return found.common_dir, found.checkout


def build_visible(settings: Settings, root: Path, checkout: Path | None = None):
    """Return the filter that knows which files a repository shows.

    *checkout* is the top of the checkout *root* sits in, when the
    caller has already asked git for it. The filter then asks git only
    for the files it shows. Return None when the ``git`` option is off.
    """
    if not settings.git:
        return None

    from ish.adapters.vcs.git import GitVisibleFiles

    return GitVisibleFiles(root, checkout=checkout)


def build_ignored_by(settings: Settings, root: Path, checkout: Path | None = None):
    """Return the predicate that skips files a repository ignores."""
    visible = build_visible(settings, root, checkout)
    return None if visible is None else visible.ignores


def build_scan(
    settings: Settings,
    root: Path,
    identity: RepositoryCheckout | None = None,
    files: Files | None = None,
    within: Within | None = None,
    tree: Path | None = None,
    *,
    parses: bool = True,
) -> Scan:
    """Wire the scan use case.

    *tree* is the tree of the index that the scan fills, which can hold
    *root*. Without it, *root* is that tree. *settings* are those of the
    index of *tree*, and each pattern of a file is matched from there. A
    folder of the tree then reads the same files as the whole tree does.

    An exclude pattern and an ignored name are judged from the top of
    the checkout *tree* belongs to, so a tree is never rejected for
    where it sits. *identity* is the repository and the checkout of *tree*,
    when the caller knows them. They are asked of git otherwise, and a pair
    of None means a tree outside any repository. Such a tree can hold a
    repository, and git then hides no file of it.

    *files* reads each file. A tree on a server is judged from its root,
    and git is not asked about it, because it lists only what its
    repository holds.

    An include pattern is matched from the folder of the config file
    that set it, so a tree inside that folder reads the same files.

    *within* says what the include of a file may read. Without it, an
    include stays in *root* and the sources.

    Without *parses*, the scan finds the grepable files alone, so it loads no
    parser.
    """
    tree = tree or root
    files = files if files is not None else build_files(settings)
    includes = Confined(files, within or includes_within([root], files))
    mount = files.mount_of(root.resolve())
    if mount is not None:
        identity = (None, mount)
    elif identity is None:
        identity = repository_identity(tree)
    _repository, checkout = identity
    # Without a checkout, the filter asks git itself, so ask about the tree. git
    # runs in a directory, and with no answer of git no file is ignored. So ask
    # about the directory of a root that is one file.
    asked = tree if checkout is None else root
    if mount is None and asked.is_file():
        asked = asked.parent
    visible = None if mount else build_visible(settings, asked, checkout)
    return Scan(
        parsers=build_parsers(settings, files=includes) if parses else (),
        **_scan_rules(settings, tree, checkout, on_a_server=mount is not None),
        ignored_by=None if visible is None else visible.ignores,
        empty_dir=None if visible is None else visible.empty,
        encodings=settings.encodings,
        files=files,
        includes=includes,
    )


def _scan_rules(
    settings: Settings, tree: Path, checkout: Path | None, *, on_a_server: bool = False
) -> dict[str, Any]:
    """Return the names and the patterns by which a scan of *tree* takes a path.

    *checkout* is the top of the checkout that *tree* belongs to.
    """
    within = None if on_a_server else include_root(tree, settings.include)
    return {
        "ignored_dirs": settings.ignore,
        "include": settings.include,
        "exclude": settings.exclude,
        "unignore": settings.unignore,
        "grepable": [entry.path for entry in parse_grepable(settings.grepable)],
        "root": within or tree,
        "anchor": checkout,
        "sources": source_globs(settings),
    }


class OuterTrees:
    """Say whether the index of a tree describes another repository inside it.

    It is the ``Takes`` of ``application/stored.py``. The options of the outer tree
    decide, as ``index_settings()`` reads them for that tree. Read its config files
    when the first caller asks, and again only when one of them changed. So give
    all decisions of one session the same object.

    A config that nobody can read or use takes nothing, so it stops no work in the
    other repository. After a change to such a config, keep the last answer that a
    usable one gave.
    """

    def __init__(self) -> None:
        # The scan of each tree and its checkout, or None with no config of use so
        # far, with the stamp of the config files.
        self._scans: dict[tuple[Path, Path | None], tuple[object, Scan | None]] = {}

    def __call__(self, tree: Path, checkout: Path | None, folder: Path) -> bool:
        """Return True when a walk of *tree*, in *checkout*, takes *folder*."""
        asked, stamp = (tree, checkout), config_stamp(tree)
        known, scan = self._scans.get(asked, (None, None))
        if known != stamp:
            scan = self._scan_of(tree, checkout) or scan
            self._scans[asked] = (stamp, scan)
        return scan is not None and scan.takes(tree, folder)

    @property
    def stamps(self) -> dict[Path, object]:
        """Return the stamp of the config files of each tree that a caller asked about.

        An answer can change once ``config_stamp()`` gives another one.
        """
        return {tree: stamp for (tree, _top), (stamp, _scan) in self._scans.items()}

    @staticmethod
    def _scan_of(tree: Path, checkout: Path | None) -> Scan | None:
        """Return the scan of *tree* with no parser, or None for a config of no use."""
        try:
            settings = index_settings(Settings(), tree)
            return Scan(
                parsers=(),
                **_scan_rules(settings, tree, checkout),
                # The scan must know that git chooses the files. It asks git
                # nothing about another repository.
                ignored_by=(lambda _path: True) if settings.git else None,
            )
        except (ConfigError, ValueError):
            return None


def build_search(
    settings: Settings,
    root: Path,
    identity: RepositoryCheckout | None = None,
    files: Files | None = None,
    *,
    create: bool = False,
    reads: bool = False,
    entries: Sequence[IndexEntry] | None = None,
    takes: stored.Takes | None = None,
    served: Callable[[Path], bool] | None = None,
    on_unread: Callable[[StoreUnreadable], None] = lambda _exc: None,
    on_change: Callable[[], None] = lambda: None,
    attempts: Attempts | None = None,
    reading: Files | None = None,
) -> Search:
    """Wire the full search use case for one scanned tree.

    Ask git once for the repository and the checkout *root* belongs to,
    unless the caller names them, and hand the answer to the scan and
    to the stores. *files* reads each file, and names the trees on a
    server that a search reads beside its own. *create* lets the search
    build the index of *root* when none is stored. With *reads*, the search
    writes to no stored index and refreshes none. *entries* is a listing of
    the catalog the caller already holds, which the search and its
    stores share. Without it, list the catalog once here. *takes* is the
    ``OuterTrees`` of the caller, or None for a new one.

    A search of a path in a tree on a server reads that tree alone,
    narrowed to the path. A search of a folder of names reads each
    source and place in it. With *served*, the gate of a server over
    HTTP, a read gives only a chunk of a path that the gate passes. Such a
    search looks up no name of a row in the index of a tree above what the
    server serves.
    *on_unread* gets the error of each index that the search leaves out.
    *on_change* is called after an index run that changed the index, before
    the search closes. *attempts* says which files such a run leaves.
    A search reads the text of its best candidates through *reading*, which is
    *files* when the caller gives none. A server over HTTP gives files that
    judge each path again.

    The includes of an index run stay in the tree of the index that it
    writes, and in the sources. That index can belong to a tree above
    *root*. One file then gives the same chunks to each run that writes
    the index, whatever path the run was asked for. So *settings* are those
    of the owner of *root*, as ``index_settings()`` gives them.
    """
    embedder = build_embedder(settings)
    resolved = root.resolve()
    files = files if files is not None else build_files(settings)
    virtual = files.virtual(resolved)
    if virtual:
        identity = (None, None)
    elif identity is None:
        identity = repository_identity(resolved)
    repository, checkout = identity
    # The filter of each call hides the hidden types, and a call that
    # names one must still reach it.
    keep = build_result_filter(
        settings, settings_filters(settings), files=files, hide=False, root=resolved
    )

    # An index that belongs to a tree above this one holds more than was
    # asked for, so keep the answers inside the path, or in a source
    # the search reads beside it.
    inside = None
    cover = None
    takes = takes or OuterTrees()
    if not settings.no_cache:
        if entries is None:
            entries = catalog(settings).entries()
        known = entries
        above = stored.covering(
            known, resolved, checkout, repository=repository, takes=takes
        )
        if virtual or above is not None:
            beside = stored.sources_beside(
                known, resolved, files, federate=settings.federate
            )
            inside = _inside(resolved, list(beside))
        cover = stored.covered_by(
            known, resolved, identity, files, federate=settings.federate, takes=takes
        )
    # What the index holds follows from its own tree and its own repository.
    tree, scope = resolved, identity
    if cover is not None:
        tree = cover.tree
        # A tree above a path that is in no repository is in none either.
        if (cover.repository, identity[0]) != (None, None):
            scope = stored.recorded_scope(cover, repository_identity)

    primary, reader = build_stores(
        settings,
        root,
        embedder,
        identity=identity,
        files=files,
        create=create,
        reads=reads,
        entries=entries,
        takes=takes,
        on_unread=on_unread,
    )
    index = None
    if primary is not None:
        # Take the stamp before the scan loads the parsers, because a parser
        # of the user can change between the two.
        chunking = chunking_stamp(settings)
        index = Index(
            scan=build_scan(
                settings,
                root,
                identity=scope,
                files=files,
                within=includes_within([tree], files),
                tree=tree,
            ),
            embedder=embedder,
            vector_store=primary,
            rebuild=settings.reindex,
            chunking=chunking,
            extensions=settings.extensions,
            tree=tree,
            on_a_server=virtual,
            windowed=windowed(settings),
            holds=lambda path: settings.no_cache or storable(str(path)) == str(path),
            after_refresh=_after_refresh(settings, on_change),
            attempts=attempts,
        )
    return Search(
        embedder=embedder,
        reader=reader,
        index=index,
        hybrid=not settings.no_hybrid,
        keep=keep,
        scope=_both(inside, served),
        kind_of=build_vocabulary(settings).categorize,
        texts_of=partial(
            texts_for_ranking,
            encodings=settings.encodings,
            files=reading or files,
        ),
        # A chunk of a served file has the rows of what the file includes, and the
        # includes stay in the tree of the index. From a tree above what a server
        # serves, the place of such a chunk tells a client whether a file that the
        # server does not serve has a row of a name.
        rows=cover is None or served is None or served(cover.tree),
    )


def _after_refresh(
    settings: Settings, on_change: Callable[[], None]
) -> Callable[[Path, Collection[Path]], None]:
    """Return what calls *on_change* and drops the kept documents no PDF names.

    With the text reader no PDF of the tree names one, so the prune
    drops every kept document of the tree. A document holds the text of
    its PDF, and stays on disk no longer than docling reads that PDF.
    """
    from ish.adapters.parser.pdf._kept import KeptDocuments

    kept = KeptDocuments(index_dir(settings) / "docling")
    docling = settings.pdf_parser == "docling"

    def changed(root: Path, stored: Collection[Path]) -> None:
        on_change()
        kept.prune(root, stored if docling else ())

    return changed


def _inside(root: Path, trees: Sequence[Path] = ()) -> Callable[[Path], bool]:
    """Return what tells a path under *root* or under one of *trees*."""
    places = (root, *trees)

    def within(path: Path) -> bool:
        return any(path == place or place in path.parents for place in places)

    return within


def _both(
    first: Callable[[Path], bool] | None, second: Callable[[Path], bool] | None
) -> Callable[[Path], bool] | None:
    """Return what passes a path that *first* and *second* pass, or None for none.

    Ask *first* first, so a cheap test before a resolve saves it.
    """
    if first is None:
        return second
    if second is None:
        return first
    return lambda path: first(path) and second(path)


def refresh_indexes(
    settings: Settings,
    root: Path,
    on_progress: ProgressCallback | None = None,
    overrides: Mapping[str, Any] | None = None,
    *,
    create: bool = False,
    whole: bool = False,
    wait: bool = False,
) -> list[Path]:
    """Bring every stored index at or below *root* up to date.

    Return the trees refreshed, in order. ``application/refresh.py``
    decides which trees a refresh visits and in what order. Build an
    index only with *create*, and with *whole* also the one of *root*
    beside those below it. Wait for another program that refreshes an
    index only with *wait*. Pass by that index otherwise, and report the
    step ``HELD`` for it.

    Read the configuration beside each tree rather than the one beside
    the parent. An index-scope option decides what belongs in an index,
    so refreshing a tree under the parent's options would prune
    everything those options reject: a tree that git ignores, kept by a
    ``git = false`` of its own, would lose every chunk it holds.

    Take each index-scope option from the config files of the tree alone,
    through ``index_settings()``, and warn of a flag or a variable that
    has no effect. The other options of
    *overrides* and of the environment survive.

    Visit no tree of a source that the user file does not name. The root
    of such a source is an empty directory here, so a refresh would read
    it as a tree with no file and drop every chunk.

    Leave out a tree whose config file nobody can read, or with an option
    that has a wrong value, *root* too, and refresh the others. The user file
    alone names the sources, so no file of a tree stops them.
    """
    from ish.application import refresh

    trees, identities = plan_refresh(
        settings, root, overrides, create=create, whole=whole
    )
    files = build_files(index_settings(settings, None))

    def open_search(tree: Path, identity: RepositoryCheckout | None) -> Search:
        return _open_to_refresh(settings, tree, identity, files, overrides, create)

    return refresh.refresh_trees(
        trees, identities, files, open_search, on_progress, wait=wait
    )


def trees_for_the_daemon(
    settings: Settings, root: Path, overrides: Mapping[str, Any] | None = None
) -> list[Path]:
    """Return the trees whose indexes the daemon refreshes for *root*.

    They are those of ``refresh_indexes()`` with *create*, and with *whole* when
    a search reads no index below its path. The daemon reads the config files
    alone, so warn of each option of *overrides* and of the environment that does
    not count. The daemon reports a wrong config itself.
    """
    from ish.application.refresh import Misconfigured

    whole = not settings.federate
    trees, _identities = plan_refresh(
        settings, root, overrides, create=True, whole=whole
    )
    for tree in trees:
        with suppress(Misconfigured):
            _settings_of_index(tree, overrides)
    return trees


def plan_refresh(
    settings: Settings,
    root: Path,
    overrides: Mapping[str, Any] | None = None,
    *,
    create: bool = False,
    whole: bool = False,
) -> tuple[list[Path], dict[Path, RepositoryCheckout]]:
    """Return the trees that ``refresh_indexes()`` visits, and what each index records.

    Open no index, and refresh none.
    """
    from ish.application import refresh
    from ish.settings import NOT_FROM_A_TREE, warn_of_unheeded

    resolved = root.resolve()
    decided = index_settings(settings, None)
    # Say so before the sources are built, because they can name a package
    # of an ``extensions`` that has no effect. An option that a tree may set
    # is for each tree to name, with the file of that tree.
    warn_of_unheeded(settings, decided, resolved, overrides, among=NOT_FROM_A_TREE)
    files = _files_to_refresh(decided)
    if of_no_source(decided, files, resolved):
        refresh.note_left_out(resolved, not_a_source(resolved))
        return [], {}
    return refresh.plan(
        catalog(settings),
        resolved,
        files,
        repository_identity,
        lambda tree: any(may_be_config(path) for path in config_names(tree)),
        create=create,
        takes=OuterTrees(),
        whole=whole,
        unnamed=partial(of_no_source, decided, files),
    )


def refresh_index(
    settings: Settings,
    tree: Path,
    identity: RepositoryCheckout | None,
    on_progress: ProgressCallback,
    *,
    create: bool = False,
    reindex: bool = False,
    on_change: Callable[[], None] = lambda: None,
    attempts: Attempts | None = None,
) -> Progress | None:
    """Bring the index of *tree*, one of ``plan_refresh()``, up to date.

    Return None, or the step that says why the index stays as it is. Call
    *on_change* once the refresh changed the index. *attempts* says which files
    the refresh leaves, and who gets the name of each file. With *reindex*, read
    every file again. The rest is as ``refresh_indexes()`` does it for one tree of
    several. Raise the error of its model or of its server, which says what kind of
    failure it is.
    """
    from ish.application import refresh
    from ish.application.ports.embedder import ModelUnavailable
    from ish.application.ports.file_source import FileSourceError

    overrides = {"reindex": True} if reindex else None

    files = _files_to_refresh(index_settings(settings, None))
    return refresh.refresh_tree(
        tree,
        files,
        lambda: _open_to_refresh(
            settings, tree, identity, files, overrides, create, on_change, attempts
        ),
        on_progress,
        raises=(ModelUnavailable, FileSourceError),
    )


def _files_to_refresh(decided: Settings) -> Files:
    """Return what a refresh reads. Raise ``Misconfigured`` for a wrong source."""
    from ish.application.refresh import Misconfigured

    try:
        return build_files(decided)
    except ValueError as exc:
        raise Misconfigured(str(exc)) from exc


def _open_to_refresh(
    settings: Settings,
    tree: Path,
    identity: RepositoryCheckout | None,
    files: Files,
    overrides: Mapping[str, Any] | None,
    create: bool,
    on_change: Callable[[], None] = lambda: None,
    attempts: Attempts | None = None,
) -> Search:
    """Open the search that refreshes the index of *tree* alone.

    Raise ``Misconfigured`` when its config gives nothing to refresh it with.
    """
    from dataclasses import replace

    from ish.application.refresh import Misconfigured

    # Each tree writes to its own index, so federation must be off, and no index
    # around the tree counts: ``refresh.plan()`` chose the owner. The text of
    # the tree goes to the Ollama that the queries of *settings* use, and its
    # index to the directory that they read.
    per_tree = replace(
        _settings_of_index(tree, overrides),
        federate=False,
        refresh=False,
        ollama_host=settings.ollama_host,
        cache_dir=settings.cache_dir,
    )
    try:
        if files.mount_of(tree) is None:
            if not tree.exists():
                # It holds no file now, so a refresh would drop each chunk.
                raise ValueError("it is not a directory.")
            return build_search(
                per_tree,
                tree,
                identity=identity,
                create=create,
                takes=stored.takes_none,
                on_change=on_change,
                attempts=attempts,
            )
        from ish.adapters.vector_store.sqlite import make_directory

        make_directory(index_dir(per_tree))
        tree.mkdir(parents=True, exist_ok=True)
        return build_search(
            per_tree,
            tree,
            files=files,
            create=create,
            on_change=on_change,
            attempts=attempts,
        )
    except ValueError as exc:
        # An option that a file holds and that nobody can use, such as a
        # pattern of ``exclude`` that is no regular expression.
        raise Misconfigured(str(exc)) from exc


def _settings_of_index(tree: Path, overrides: Mapping[str, Any] | None) -> Settings:
    """Return the settings that decide the index of *tree*, and warn of others.

    Raise ``Misconfigured`` for a config file that nobody can read.
    """
    from ish.application.refresh import Misconfigured
    from ish.settings import ConfigError, load_settings, warn_of_unheeded

    try:
        given = load_settings(overrides or {}, start=tree)
        of_index = index_settings(given, tree)
    except ConfigError as exc:
        raise Misconfigured(str(exc)) from exc
    warn_of_unheeded(given, of_index, tree, overrides)
    return of_index


# The program that refreshes one index at a time for another program.
INDEXER = "ish.interfaces.indexer"


def indexer_command(verbosity: int = 0, *, for_a_file: bool = False) -> list[str]:
    """Return the command line of the process that ``build_indexer()`` starts.

    ``-P`` runs no module of the working directory.
    """
    more = ["--for-a-file"] * for_a_file
    return [sys.executable, "-P", "-m", INDEXER, *["-v"] * verbosity, *more]


def build_indexer(verbosity: int = 0, *, for_a_file: bool = False) -> "Indexer":
    """Construct the indexer that works in a process of its own. Start nothing.

    The process logs as much as *verbosity* says. With *for_a_file*, its log goes to
    a file, so it says less of an error.
    """
    from ish.adapters.indexer.process import ChildIndexer

    return ChildIndexer(indexer_command(verbosity, for_a_file=for_a_file))


# The lock of the one program that changes a wordbook, in the data directory.
WORDBOOK_LOCK = "words.lock"


def wordbook_files(
    tree: Path | None, within: "Within | None" = None
) -> "list[BookFile]":
    """Return where the wordbooks of *tree* can be, the nearest first.

    The one of the user is for every tree, and comes last. Without *tree*, give it
    alone: the book of a tree is for that tree, so its words go to no server.

    *within* is the rule of a server over HTTP. Each client can read a word of a book
    there. So leave out the folders that the server does not serve, and the book of
    the person who runs it.
    """
    from ish.application.wordbook import FILE_NAME, BookFile
    from ish.paths import config_dir
    from ish.settings import CONFIG_DIRNAME

    above = [] if tree is None else [tree, *tree.parents]
    books = [
        BookFile(folder / CONFIG_DIRNAME / FILE_NAME, folder)
        for folder in above
        if within is None or within(folder) is not None
    ]
    return books if within is not None else [*books, BookFile(config_dir() / FILE_NAME)]


def build_wordbook(tree: Path | None, within: "Within | None" = None) -> "Books":
    """Construct the reader of the books that ``wordbook_files()`` gives."""
    from ish.application.wordbook import Books

    return Books(wordbook_files(tree, within))


def build_wordbook_lock() -> "DaemonLock":
    """Construct the lock of the one program that changes a wordbook. Take nothing."""
    from ish.adapters.channel._daemon_lock import DaemonLock

    return DaemonLock(data_dir() / WORDBOOK_LOCK)


def extensions_outdated() -> bool:
    """Return True when the disk holds another version of an extension in use."""
    from ish.adapters._extensions import outdated

    return outdated()


def build_result_filter(
    settings: Settings,
    filters: Filters,
    vocabulary: Vocabulary | None = None,
    files: Files | None = None,
    *,
    hide: bool = True,
    root: Path | None = None,
) -> ResultFilter:
    """Build the result filter from the registry and the configured types.

    Take a *vocabulary* that was read once, so a session narrowing every
    keystroke does not read the registry again. *files* names the trees
    on a server, so ``under`` matches a file of a tree by the path a
    person sees, ``/NAME/path``, and never by its root on this machine.
    It also gives the labels ``label`` matches. *root* is the tree a
    search reads, so ``under:/src/`` names the ``src`` at its top.

    With *hide*, leave out the types of ``hidden_types``. A count of what
    the tree holds passes False, so it counts those types too.
    """
    known = vocabulary or build_vocabulary(settings)
    shown = None if files is None and root is None else shown_by(files, root)
    labels_of = build_labels(settings, files)
    return make_result_filter(
        filters,
        known.categorize,
        known.resolve,
        shown,
        labels_of,
        settings.hidden_types if hide else (),
    )


def build_labels(
    settings: Settings, files: Files | None = None
) -> Callable[[Path], frozenset[str]]:
    """Return what gives the labels of a file: of its source, and of each glob.

    *files* names the sources and gives the labels of each one. Without
    it, a file has only the labels of ``path_labels``, matched against
    the whole path.

    Build it for one search or one list. A source answers it once, on the first
    file that it holds, so a later search sees the labels that a refresh of
    another process brought.
    """
    by_path = path_labels(
        settings.path_labels, None if files is None else files.name_of
    )
    if files is None:
        return by_path
    by_source = files.labels_of
    given: LabelsGiven = {}

    def labels_of(path: Path) -> frozenset[str]:
        return by_path(path) | by_source(path, given)

    return labels_of


def given_labels(settings: Settings, files: Files) -> frozenset[str]:
    """Return each label that a source of *files* gives itself to an indexed file.

    A completion and a notice about an unknown label ask here. It opens no search, so
    a person who types waits for no model.
    """
    return files.labels_given(catalog(settings).chunk_paths)


def shown_by(files: Files | None, root: Path | None) -> Callable[[Path], str]:
    """Return the path that ``under`` matches for a file, from a slash.

    A file of a source or a place shows as ``/NAME/path``, a file of the
    tree *root* as ``/path`` from its top, and any other file as its
    whole path.
    """
    top = None if root is None else root.as_posix().rstrip("/")

    def shown(path: Path) -> str:
        name = None if files is None else files.name_of(path)
        if name is not None:
            return f"/{name}"
        whole = path.as_posix()
        if top is not None and whole.startswith(f"{top}/"):
            return whole[len(top) :]
        return whole if whole.startswith("/") else f"/{whole}"

    return shown


def settings_filters(settings: Settings) -> Filters:
    """Return the result filters the configuration asks for."""
    return Filters(settings.lang, settings.under, settings.type, settings.label)

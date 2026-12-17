"""Compose the application — the single place that wires adapters into use cases.

Every interface builds its object graph through ``Ish``, which calls
this module. It is the only module allowed to import both application
code and concrete adapters.

The registries live beside what they register: ``adapters/parser``
lists every parser, ``adapters/embedder`` every embedding backend, and
``adapters/language_model`` every language model backend, each with the
recipe for adding one. This module only selects from them.
"""

import logging
import os
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ish.adapters.embedder import EMBEDDERS
from ish.adapters.language_model import LANGUAGE_MODELS
from ish.adapters.language_model._calls import CallOptions
from ish.adapters.language_model._prompts import Prompts
from ish.adapters.language_model._prompts import load as load_prompts
from ish.adapters.link.base_url import BaseUrl
from ish.adapters.link.file_uri import FileUri
from ish.adapters.link.tree_page import TreePage, page_template
from ish.adapters.parser import (
    CHUNKING_VERSION,
    Language,
    available_parsers,
    categories,
    spellings,
)
from ish.adapters.vector_store._catalog import IndexCatalog, IndexEntry
from ish.application.categories import DOC, Categorizer, compile_categories
from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.filters import build_result_filter as make_result_filter
from ish.application.globs import SourceGlobs, glob_rules, path_labels
from ish.application.grepable import listing, parse_grepable
from ish.application.index import Index, no_index
from ish.application.languages import LanguageResolver, resolve_with
from ish.application.named_sources import NamedSource, parse_sources
from ish.application.ports.chunk_source import ChunkSource
from ish.application.ports.embedder import Embedder
from ish.application.ports.language_model import LanguageModel, LanguageModelError
from ish.application.ports.link import LinkResolver
from ish.application.ports.parser import Parser
from ish.application.ports.vector_store import (
    STALE,
    FileStamp,
    ResultFilter,
    StoreBusy,
    VectorReader,
    VectorStore,
)
from ish.application.preview import Reader, read_lines
from ish.application.progress import REFRESH, Progress, ProgressCallback
from ish.application.ranking import rank
from ish.application.scan import Scan
from ish.application.search import Search
from ish.domain.chunk import Chunk
from ish.paths import config_dir, data_dir
from ish.runtime import runtime_dir
from ish.settings import (
    LDAP_PASSWORD_ENV_VAR,
    LDAP_PASSWORD_FILE_ENV_VAR,
    MCP_TOKEN_ENV_VAR,
    Settings,
    config_names,
    include_root,
    user_config_path,
)

if TYPE_CHECKING:
    # For the type checker alone. A local search loads no authentication code.
    from ish.application.access import Access
    from ish.application.ports.login import Login

log = logging.getLogger(__name__)

# The repository a tree belongs to and the checkout it is in, as git
# names them, or None for each when it is in none or git cannot run.
Identity = tuple[Path | None, Path | None]


def plugin_dir() -> Path:
    """Return the directory that holds the parsers the user wrote."""
    return config_dir() / "parsers"


def all_parsers(settings: Settings) -> dict[str, Language]:
    """Return every language the settings allow: built in, and the user's own."""
    return available_parsers(plugin_dir() if settings.plugins else None)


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
    settings: Settings, files: Files | None = None, *, answering: bool = False
) -> list[Parser]:
    """Return the enabled source parsers.

    Build every registered parser when the ``languages`` option is empty.
    Otherwise build only the languages it names, in that order. A parser
    that reads other files reads them through *files*, so a tree from a
    source reads its includes from there. A parser *answering* a
    question converts no PDF.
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


def kept_documents(settings: Settings) -> Any:
    """Return the documents docling made of each PDF, or None to keep none.

    Keep them only when docling reads a PDF. They sit beside the
    indexes, because a document is read again for each answer.
    """
    if settings.pdf_parser != "docling":
        return None
    from ish.adapters.parser.pdf._kept import KeptDocuments

    return KeptDocuments(index_dir(settings) / "docling")


def build_reader(settings: Settings, files: Files | None = None) -> Reader:
    """Return the reader of the text of a chunk as it was indexed.

    A parser may give a chunk text that the file does not hold line for
    line: an AsciiDoc section has its includes resolved. Parse the file
    again with the same parser and return the text of the chunk with the
    same lines, so a model reads what the index embedded. Read the lines
    of the file when the parse fails or no chunk has those lines, as when
    the file changed after it was indexed.

    Keep the chunks of the last ``ask_files`` files parsed. An answer reads
    ten chunks, most of them from a few files, and a follow-up search adds
    five more. A server keeps more, because an AsciiDoc file with large
    includes takes seconds to parse. The ``Reader`` runs one read at a
    time, so a warm-up on one thread and a question on another share the
    cache, and a question reads before the warm-up. Read through *files*,
    so a tree from a source reads from there.

    The ``prefetch`` of the reader gets the files of a question from a
    tree on a server: the files of its chunks that no parse holds, in
    one request, then their includes, one level a request.
    """
    from collections import OrderedDict

    from ish.application.ports.parser import is_binary
    from ish.domain.text import decode

    reader = files or Files()
    parsers = {
        parser.language: parser
        for parser in build_parsers(settings, files=reader, answering=True)
    }
    parsed: OrderedDict[tuple[Path, object], dict[tuple[int, int], str]] = OrderedDict()
    keep = max(1, settings.ask_files)

    def read(chunk: Chunk) -> str | None:
        parser = parsers.get(chunk.language)
        try:
            stamp = reader.version(chunk.path)
        except OSError:
            return None
        key = (chunk.path, stamp)
        texts = parsed.get(key)
        if texts is None and parser is not None:
            try:
                raw = reader.read_bytes(chunk.path)
                found = (
                    cast(Any, parser).parse_bytes(chunk.path, raw)
                    if is_binary(parser)
                    else parser.parse(chunk.path, decode(raw, settings.encodings))
                )
                texts = {(c.start_line, c.end_line): c.text for c in found}
            except Exception:
                log.debug("Could not parse %s again", chunk.path, exc_info=True)
                texts = {}
            parsed[key] = texts
            if len(parsed) > keep:
                parsed.popitem(last=False)
        text = (texts or {}).get((chunk.start_line, chunk.end_line))
        if text is not None:
            return text
        if chunk.place is not None and parser is not None:
            # A file with no lines whose parse has no such chunk, such as
            # a PDF with no kept docling document: its parser may still
            # read the text at the place of the chunk.
            text = _read_place(parser, chunk, reader)
            if text is not None:
                return text
        return read_lines(chunk, settings.encodings, reader)

    def prefetch(chunks: Sequence[Chunk]) -> None:
        # Get the files of a tree on a server that no parse holds, then
        # what their includes read, so a question waits for a few
        # requests and not for one a file.
        by_language: dict[str, list[Path]] = {}
        for path, language in {c.path: c.language for c in chunks}.items():
            if reader.mount_of(path) is None:
                continue
            try:
                if (path, reader.version(path)) in parsed:
                    continue
            except OSError:
                continue
            by_language.setdefault(language, []).append(path)
        reader.prefetch([path for paths in by_language.values() for path in paths])
        for language, paths in by_language.items():
            ahead = getattr(parsers.get(language), "prefetch", None)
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
    documents = frozenset(
        name for name, held in categories(all_parsers(settings)).items() if held == DOC
    )

    def is_document(chunk: Chunk) -> bool:
        return chunk.language in documents

    return is_document


def _no_windows(chunk: Chunk) -> bool:
    """Give no chunk windows."""
    return False


def chunking_stamp(settings: Settings) -> str:
    """Name how the settings divide a file into chunks.

    Carry every input to the division: the parsers' version, the size
    cap, the count cap, and the reader of a PDF. An index read under
    another stamp is read again in full on its next refresh.
    """
    from ish.adapters.parser._limits import chars_for

    cap = chars_for(settings.context_tokens)
    stamp = f"{CHUNKING_VERSION}:{cap}:{settings.max_chunks}"
    # docling divides a PDF where text does not, so a change of reader
    # reads every file again. The default keeps the stamp it had.
    if settings.pdf_parser != "text":
        stamp = f"{stamp}:pdf={settings.pdf_parser}"
    # Windows are more vectors of the same chunks, so turning them on or
    # off reads every file again, as a new division would.
    return f"{stamp}:windows" if settings.doc_windows else stamp


def build_embedder(settings: Settings) -> Embedder:
    """Construct the selected embedding backend."""
    try:
        backend = EMBEDDERS[settings.embedder]
    except KeyError:
        valid = ", ".join(sorted(EMBEDDERS))
        raise ValueError(
            f"Unknown embedder {settings.embedder!r}. Valid backends: {valid}"
        ) from None

    return backend.from_option(
        settings.model,
        context_tokens=context_window(settings),
        pull=settings.ollama_pull,
        runtime=runtime_dir(),
    )


def build_language_model(
    settings: Settings, *, brief: bool = False, tree: Path | None = None
) -> LanguageModel:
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


def build_reranker(settings: Settings) -> LanguageModel | None:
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
) -> LanguageModel:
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


def call_options(settings: Settings) -> CallOptions:
    """Return what each call of a language model may do, from *settings*."""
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
        timeout=settings.answer_timeout,
        budget_chars=settings.ask_chars,
        resume=settings.resume_turns,
        autocompact=settings.autocompact,
    )


def build_prompts(settings: Settings) -> Prompts:
    """Read the instructions, from ``prompt_dir`` where it holds a file, with notes."""
    directory = Path(settings.prompt_dir).expanduser() if settings.prompt_dir else None
    return load_prompts(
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
    `cache_dir` that a config file sets moves the indexes and never the
    logins, so no file in a tree decides where they are read from.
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


def build_chunk_source(settings: Settings) -> ChunkSource:
    """Construct the source that reads the chunks of the server at ``remote``.

    Read the token from ``ISH_MCP_TOKEN``, or else the login token that
    ``ish remote login`` kept for that URL. Import the adapter here, so a
    run that reads no server loads no client. Raise ``ChunkSourceError``
    for a URL that is not http or https, for no token, for a login token
    that has expired, and for a token file that ish refuses.
    """
    import datetime
    import time

    from ish.adapters._logins import TokenFile, TokenFileError
    from ish.adapters.chunk_source.mcp import McpChunkSource
    from ish.application.ports.chunk_source import ChunkSourceError

    token = os.environ.get(MCP_TOKEN_ENV_VAR, "")
    if token:
        return McpChunkSource(settings.remote, token, MCP_TOKEN_ENV_VAR)
    try:
        saved = TokenFile(token_file()).get(settings.remote)
    except (OSError, TokenFileError) as exc:
        raise ChunkSourceError(str(exc)) from exc
    if saved is not None and saved.expires <= time.time():
        ended = datetime.datetime.fromtimestamp(saved.expires, datetime.UTC)
        raise ChunkSourceError(
            f"Your login to {settings.remote} ended on "
            f"{ended:%Y-%m-%d %H:%M} UTC. Run: ish remote login"
        )
    return McpChunkSource(
        settings.remote,
        saved.token if saved else "",
        MCP_TOKEN_ENV_VAR,
        login=saved is not None,
    )


def build_login(settings: Settings) -> "Login":
    """Construct what signs this machine in to the server at ``remote``.

    Import the adapter here, so a run that signs nobody in loads none of
    it. Raise ``LoginError`` for a URL that it refuses.
    """
    from ish.adapters._logins import TokenFile
    from ish.adapters.login import HttpLogin

    return HttpLogin(settings.remote, TokenFile(token_file()))


def build_link_resolver(settings: Settings, root: Path) -> LinkResolver:
    """Link chunks under *root* to ``link_base``, or to their files on disk.

    Link a chunk of a tree on a server to the web page of its file: the
    ``link`` of its entry, or the page of a host that ``page_template()``
    knows. A tree with neither gives its chunks no link.
    """
    links: LinkResolver = (
        BaseUrl(settings.link_base, root) if settings.link_base else FileUri()
    )
    trees = source_roots(settings)
    if not trees:
        return links
    templates = {
        place: tree.link or page_template(tree.address, tree.kind, tree.revision)
        for place, tree in trees.items()
    }
    return TreePage(templates, links)


def model_id(settings: Settings, embedder: Embedder) -> str:
    """Identify the model that produced a vector.

    Read the identity the adapter reports, so changing a backend default
    invalidates the vectors it produced. Name the window when it is not
    the default, because a model given more of a text produces another
    vector for it, and the two must never mix.
    """
    name = embedder.model_name or "default"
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


def catalog(settings: Settings) -> IndexCatalog:
    """Return the catalog of stored indexes the settings point at."""
    return IndexCatalog(index_dir(settings))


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
        base / source.name: source
        for source in parse_sources(settings.sources)
        if source.url
    }


def source_places(settings: Settings) -> dict[Path, str]:
    """Return the name of each directory of the ``sources`` option, by its path.

    ish indexes such a directory where it is, as any tree on the disk.
    """
    return {
        Path(source.path).resolve(): source.name
        for source in parse_sources(settings.sources)
        if source.path
    }


def source_labels(settings: Settings) -> dict[Path, tuple[str, ...]]:
    """Return the labels of each source with labels, by its root on this machine."""
    base = tree_base(settings)
    return {
        Path(source.path).resolve() if source.path else base / source.name: (
            source.labels
        )
        for source in parse_sources(settings.sources)
        if source.labels
    }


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
    trees = {tree.name for tree in parse_sources(settings.sources)}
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


def locate(settings: Settings, path: Path) -> Path | None:
    """Return the path a person gave, on the disk or by the name of a source.

    A path on the disk comes first. A relative path that starts with the
    name of a source names a place in it, such as ``specs/docs``, and a
    folder of names, such as ``hwe``, names every source in it. Return
    None for a path that is neither.
    """
    if path.exists():
        return path
    return build_files(settings).locate(path)


def build_files(settings: Settings, *, indexed: bool = False) -> Files:
    """Return what reads the files of a session: the disk, and each tree on a server.

    Build each file source from the registry by the kind of its URL. A
    source reaches its server only when it lists or reads. With
    *indexed*, read a file of a tree at the version its index holds, so
    a preview and an answer read the text the chunks were made from. A
    refresh must read the newest version, so it never asks for that.
    Name each directory of the ``sources`` option too.
    """
    roots = source_roots(settings)
    places = source_places(settings)
    base = tree_base(settings)
    labels = source_labels(settings)
    if not roots:
        return Files(base=base, places=places, labels=labels) if places else Files()
    from ish.adapters.file_source import FILE_SOURCES

    sources = {
        root: FILE_SOURCES[tree.kind](tree.address, tree.revision)
        for root, tree in roots.items()
    }
    if not indexed:
        return Files(sources, base=base, places=places, labels=labels)
    from ish.adapters.vector_store.sqlite import SqliteVectorStore

    indexes = {root: catalog(settings).path_for(root) for root in sources}

    def stamp_in_index(path: Path) -> FileStamp | None:
        # Files ask only about a file under the root of a tree.
        root = next(root for root in indexes if root in path.parents)
        stamp = SqliteVectorStore.read_stamp(indexes[root], path)
        # A file that waits to be read again holds no version to ask for.
        return None if stamp == STALE else stamp

    return Files(sources, stamp_in_index, base=base, places=places, labels=labels)


def build_stores(
    settings: Settings,
    root: Path,
    embedder: Embedder,
    identity: Identity | None = None,
    kept: Collection[Path] = (),
    files: Files | None = None,
    *,
    create: bool = False,
) -> tuple[VectorStore | None, VectorReader]:
    """Build what a search of *root* reads, and what a refresh of it writes.

    Return the writable index of the named tree, or None when no index
    may be written, beside the reader a search consults. The reader
    holds the writable index too when there is one, so closing the
    reader releases everything.

    Persist to disk unless the caller asked for a run that leaves none.
    *identity* is the repository and the checkout *root* belongs to,
    when the caller knows them. They are asked of git otherwise. *kept*
    names the trees that another process keeps current, so a read of
    several warns only of the others. *files* names the trees on a server. A
    search of the disk reads the stored index of each beside its own.

    Open the index of the named tree only when it exists, unless
    *create* asks for a new one. A read of a tree with no index then
    writes no file, and its reader holds nothing.
    """
    if settings.no_cache:
        from ish.adapters.vector_store.pure_python import PurePythonVectorStore

        store = PurePythonVectorStore(ranker=rank)
        return store, store

    from ish.adapters.vector_store.sqlite import SqliteVectorStore

    files = files if files is not None else Files()
    model = model_id(settings, embedder)
    resolved = root.resolve()
    indexes = catalog(settings)
    known = indexes.entries()
    checkout = None if identity is None else identity[1]
    entries = (
        indexes_for(indexes, resolved, known, identity=identity)
        if settings.federate
        else []
    )
    existing = {entry.tree: entry.path for entry in entries}
    recorded = {entry.tree: entry for entry in known}
    beside = {
        tree: path
        for tree, path in sources_beside(settings, resolved, files, known).items()
        if tree not in existing
    }
    # A tree on a server belongs to no repository of this machine, so
    # git is never asked about its root.
    scopes: dict[Path, tuple[Path | None, Path | None]] = dict.fromkeys(
        [t for t in [resolved, *beside, *existing] if files.mount_of(t)],
        (None, None),
    )

    def identity_of(tree: Path) -> tuple[Path | None, Path | None]:
        # An index records the repository and the checkout it belongs
        # to. Ask git only for a tree that has not recorded them.
        entry = recorded.get(tree)
        if entry is not None and entry.repository is not None:
            return entry.repository, entry.checkout
        return repository_identity(tree)

    def open_index(path: Path, tree: Path) -> SqliteVectorStore:
        # The vectors of a repository live in one shared store, which
        # every index of the repository attaches, and a sweep of that
        # store asks every sibling index before it deletes anything.
        if tree not in scopes:
            scopes[tree] = identity_of(tree)
        repository, checkout = scopes[tree]
        shared = None
        siblings: list[Path] = []
        if repository is not None:
            shared = indexes.shared_store_for(repository)
            siblings = [
                e.path for e in known if e.repository == repository and e.path != path
            ]
        return SqliteVectorStore(
            path,
            model_id=model,
            root=tree,
            repository=repository,
            checkout=checkout,
            shared=shared,
            siblings=siblings,
            ranker=rank,
        )

    def opened(places: Mapping[Path, Path]) -> list[tuple[Path, VectorReader]]:
        # One index under a writer must not stop a search of the others.
        # Name it: fewer results otherwise read as an index that holds
        # less than it does.
        found = []
        for tree, db in places.items():
            try:
                found.append((tree, open_index(db, tree)))
            except StoreBusy as exc:
                log.warning("%s Leaving it out of this search.", exc)
        return found

    # Write to the index of the named tree. Build one only when the
    # caller asks and nothing below already covers the search, so asking
    # about a parent of several indexes reads them rather than starting
    # a new one. A folder of names is no tree, so it has no index of its
    # own.
    primary = None
    folder = files.virtual(resolved) and files.mount_of(resolved) is None
    if folder and not existing and not beside:
        # Nothing in the folder holds an index yet. Say so, as an
        # empty answer otherwise reads as a search that found nothing.
        log.warning("%s", no_index(resolved, on_a_server=True))
        return None, _joined([], scopes, federated=True)
    if not folder and (resolved in existing or not existing):
        covering = None if existing else indexes.covering(resolved, checkout)
        if covering is not None:
            tree, db_path = covering
            log.info(
                "Reading the index for %s, which already covers %s", tree, resolved
            )
            store = open_index(db_path, tree)
            return store, _joined([(tree, store), *opened(beside)], scopes)
        own = indexes.path_for(resolved)
        if create or own.exists():
            primary = open_index(own, resolved)

    others = opened({t: db for t, db in existing.items() if t != resolved})
    others += opened(beside) if folder else []
    if primary is None and not others and (existing or folder):
        # Every index this search was going to read is held.
        raise StoreBusy(f"Another process holds every index under {resolved}.")
    stale = [tree for tree, _reader in others if tree not in kept]
    if primary is None and stale and not settings.refresh:
        # Nothing here may be written, so a search reads whatever the
        # indexes below already hold. Say so: a stale answer and a fresh
        # one look the same. Stay quiet when a refresh has just run,
        # which is the very thing the warning asks for, and name only
        # the trees that no server keeps current.
        log.warning(
            "Reading %d stored indexes under %s that no ish-serve keeps "
            "current, without refreshing them: %s. "
            "Pass --refresh to bring them up to date first.",
            len(stale),
            resolved,
            named_trees(stale),
        )
    mine = [] if primary is None else [(resolved, primary)]
    readers = [*mine, *others, *([] if folder else opened(beside))]
    if others:
        log.info("Searching %d indexes under %s", len(readers), resolved)
    # A search of the indexes below a tree always reads them as one, so
    # it keeps the scope of each even when only one index is left.
    return primary, _joined(readers, scopes, federated=bool(others))


# How many trees a warning names before it counts the rest.
NAMED_TREES = 3


def named_trees(trees: Sequence[Path]) -> str:
    """Return the first trees of *trees* by name, and a count of the rest."""
    shown = ", ".join(str(tree) for tree in trees[:NAMED_TREES])
    rest = len(trees) - NAMED_TREES
    return f"{shown}, and {rest} more" if rest > 0 else shown


def stored_trees(
    settings: Settings, root: Path, identity: Identity | None = None
) -> dict[Path, Path | None]:
    """Return each stored tree a search of *root* reads, with its repository.

    Take the stored indexes a search of *root* reads. With none, take
    *root* itself, whose index a search reads or a build writes. A
    caller asks which of them a server keeps current.
    """
    resolved = root.resolve()
    own = {resolved: None if identity is None else identity[0]}
    if settings.no_cache or not settings.federate:
        return own
    indexes = catalog(settings)
    entries = indexes_for(indexes, resolved, indexes.entries(), identity=identity)
    found = {entry.tree: entry.repository for entry in entries}
    return found or own


def sources_beside(
    settings: Settings,
    resolved: Path,
    files: Files,
    known: Sequence[IndexEntry],
) -> dict[Path, Path]:
    """Return the index of each named source that a search of *resolved* adds.

    Map the tree of each source to its index file. A search of the disk
    reads each source and place of *files* that has an index, beside
    its own, except a place that holds *resolved*: the search asked for
    a part of it. A search of a folder of names reads each source and
    place in the folder. A search inside a tree on a server reads that
    tree alone, and a search with federation off reads no index but its
    own. The search, its status, and its filter all ask here, so they
    name the same indexes.
    """
    if not settings.federate or files.mount_of(resolved) is not None:
        return {}
    if files.virtual(resolved):
        wanted = set(files.held_by(resolved))
    else:
        wanted = {
            root
            for root in files.named
            if not (root == resolved or root in resolved.parents)
        }
    return {e.tree: e.path for e in known if e.present and e.tree in wanted}


def _joined(
    readers: Sequence[tuple[Path, VectorReader]],
    scopes: Mapping[Path, tuple[Path | None, Path | None]],
    *,
    federated: bool = False,
) -> VectorReader:
    """Return the one reader of *readers*, or a reader of them all as one.

    With *federated*, return a reader of them all even for one reader.
    """
    from ish.adapters.vector_store.federated import FederatedReader

    if len(readers) == 1 and not federated:
        return readers[0][1]
    read = [tree for tree, _store in readers]
    return FederatedReader(
        [store for _tree, store in readers],
        disjoint=not _nests(read),
        scopes=[scopes.get(tree, (None, None)) for tree in read],
    )


def indexes_for(
    indexes: IndexCatalog,
    path: Path,
    known: Sequence[IndexEntry] | None = None,
    identity: Identity | None = None,
) -> list[IndexEntry]:
    """Return the stored indexes a search of *path* reads.

    Take every index whose tree sits at or below *path*, except the
    indexes of another checkout of the same repository. A worktree kept
    under the main checkout, as ``.claude/worktrees/`` keeps them, would
    otherwise join every search of the main tree and answer with the
    same chunk once more for each checkout. An index of another
    repository inside the tree, such as a submodule, stays: it holds
    other text. A path inside no checkout reads them all, and the reader
    shows each chunk once.

    *identity* is the repository and the checkout *path* belongs to,
    when the caller knows them. They are asked of git otherwise.
    """
    resolved = path.resolve()
    entries = indexes.entries() if known is None else known
    below = [
        e
        for e in entries
        if e.present and (e.tree == resolved or resolved in e.tree.parents)
    ]
    repository, checkout = (
        repository_identity(resolved) if identity is None else identity
    )
    if checkout is None:
        return below
    return [
        e
        for e in below
        if e.checkout is None or e.checkout == checkout or e.repository != repository
    ]


def forget_index(settings: Settings, path: Path) -> dict[Path, list[Path]]:
    """Remove the stored index of every tree at or under *path*.

    Return the files removed, by tree. A worktree indexes the subtrees
    that matter, not its top, so the path of a worktree has to reach the
    indexes below it. Raise ``LookupError`` when no index describes a
    tree there. Leave the vectors where they are. A checkout at an older
    commit still needs the vectors of text the main checkout has since
    changed, and a vector costs a second of embedding to make again.
    Sweeping is a separate act, through ``sweep_vectors()``.
    """

    resolved = path.resolve()
    indexes = catalog(settings)
    known = indexes.entries()
    entries = sorted(
        (e for e in known if e.tree.is_relative_to(resolved)), key=lambda e: e.tree
    )
    if not entries:
        raise LookupError(f"No stored index describes {resolved} or a tree under it.")
    removed: dict[Path, list[Path]] = {}
    for entry in entries:
        removed[entry.tree] = indexes.forget(entry)
        log.info(
            "Removed the index of %s: %d file(s).",
            entry.tree,
            len(removed[entry.tree]),
        )
    for repository in sorted({e.repository for e in entries if e.repository}):
        log.info(
            "The vectors stay in %s. Sweep them on purpose with --sweep.",
            indexes.shared_store_for(repository),
        )
    return removed


def sweep_vectors(settings: Settings, path: Path) -> int:
    """Delete the vectors no index of the repository of *path* references.

    Return how many went. Raise ``LookupError`` when no index belongs to
    that repository, or, outside one, when no index describes the tree.
    Every index of the repository is asked first, those whose tree is
    gone included, so nothing an index still names is taken. Measured
    on one firmware tree, the vectors no index referenced were what a
    worktree at an older commit reused: sweeping them took its reuse
    from 100 % to 87 %. Hence a sweep happens only when asked for.
    """
    from ish.adapters.vector_store.sqlite import SqliteVectorStore

    resolved = path.resolve()
    indexes = catalog(settings)
    known = indexes.entries()
    repository, _checkout = repository_identity(resolved)
    if repository is None:
        members = [e for e in known if e.tree == resolved]
        if not members:
            raise LookupError(
                f"No stored index describes {resolved}, and it is in no repository."
            )
    else:
        members = [e for e in known if e.repository == repository]
        if not members:
            raise LookupError(
                f"No stored index belongs to the repository of {resolved}."
            )
    # The keeper names the store it uses, so none is passed.
    keeper, *others = members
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
        swept = store.prune_vectors()
    finally:
        store.close()
    log.info("Swept %d vector(s) no index references.", swept)
    return swept


def _nests(trees: Sequence[Path]) -> bool:
    """Return True when one of *trees* sits inside another.

    Only then can two indexes hold the same chunk, which is what makes
    a count of the lot cost a listing of the lot.
    """
    return any(
        inner != outer and outer in inner.parents for inner in trees for outer in trees
    )


def repository_identity(root: Path) -> tuple[Path | None, Path | None]:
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


def build_ignored_by(settings: Settings, root: Path, checkout: Path | None = None):
    """Return the predicate that skips files a repository ignores.

    *checkout* is the top of the checkout *root* sits in, when the
    caller has already asked git for it. The filter then asks git only
    for the files it shows.
    """
    if not settings.git:
        return None

    from ish.adapters.vcs.git import GitVisibleFiles

    return GitVisibleFiles(root, checkout=checkout).ignores


def build_scan(
    settings: Settings,
    root: Path,
    identity: Identity | None = None,
    files: Files | None = None,
) -> Scan:
    """Wire the scan use case.

    An exclude pattern and an ignored name are judged from the top of
    the checkout *root* belongs to, so a tree is never rejected for
    where it sits. *identity* is the repository and the checkout, when
    the caller knows them. They are asked of git otherwise, and a pair
    of None means a tree outside any repository.

    *files* reads each file. A tree on a server is judged from its root,
    and git is not asked about it, because it lists only what its
    repository holds.

    An include pattern is matched from the folder of the config file
    that set it, so a tree inside that folder reads the same files.
    """
    files = files if files is not None else build_files(settings)
    mount = files.mount_of(root.resolve())
    if mount is not None:
        identity = (None, mount)
    elif identity is None:
        identity = repository_identity(root)
    _repository, checkout = identity
    return Scan(
        parsers=build_parsers(settings, files=files),
        ignored_dirs=settings.ignore,
        include=settings.include,
        exclude=settings.exclude,
        ignored_by=None if mount else build_ignored_by(settings, root, checkout),
        unignore=settings.unignore,
        grepable=[entry.path for entry in parse_grepable(settings.grepable)],
        root=root if mount else include_root(root, settings.include) or root,
        anchor=checkout,
        encodings=settings.encodings,
        files=files,
        sources=source_globs(settings),
    )


def build_search(
    settings: Settings,
    root: Path,
    identity: Identity | None = None,
    kept: Collection[Path] = (),
    files: Files | None = None,
    *,
    create: bool = False,
) -> Search:
    """Wire the full search use case for one scanned tree.

    Ask git once for the repository and the checkout *root* belongs to,
    unless the caller names them, and hand the answer to the scan and
    to the stores. *kept* names the trees that another process keeps
    current. *files* reads each file, and names the trees on a server
    that a search reads beside its own. *create* lets the search build
    the index of *root* when none is stored.

    A search of a path in a tree on a server reads that tree alone,
    narrowed to the path. A search of a folder of names reads each
    source and place in it.
    """
    embedder = build_embedder(settings)
    resolved = root.resolve()
    files = files if files is not None else build_files(settings)
    virtual = files.virtual(resolved)
    if virtual:
        identity = (None, None)
    elif identity is None:
        identity = repository_identity(resolved)
    _repository, checkout = identity
    # The filter of each call hides the hidden types, and a call that
    # names one must still reach it.
    keep = build_result_filter(
        settings, settings_filters(settings), files=files, hide=False
    )

    # An index that belongs to a tree above this one holds more than was
    # asked for, so keep the answers inside the path, or in a source
    # the search reads beside it.
    if not settings.no_cache:
        indexes = catalog(settings)
        if virtual or indexes.covering(resolved, checkout) is not None:
            beside = sources_beside(settings, resolved, files, indexes.entries())
            keep = _inside(resolved, keep, list(beside))

    primary, reader = build_stores(
        settings,
        root,
        embedder,
        identity=identity,
        kept=kept,
        files=files,
        create=create,
    )
    index = None
    if primary is not None:
        index = Index(
            scan=build_scan(settings, root, identity=identity, files=files),
            embedder=embedder,
            vector_store=primary,
            rebuild=settings.reindex,
            chunking=chunking_stamp(settings),
            windowed=windowed(settings),
            after_refresh=_kept_prune(settings),
        )
    return Search(
        embedder=embedder,
        reader=reader,
        index=index,
        hybrid=not settings.no_hybrid,
        keep=keep,
    )


def _kept_prune(settings: Settings) -> Callable[[Path, Collection[Path]], None]:
    """Return what drops the kept documents that no indexed PDF names.

    With the text reader no PDF of the tree names one, so the prune
    drops every kept document of the tree. A document holds the text of
    its PDF, and stays on disk no longer than docling reads that PDF.
    """
    from ish.adapters.parser.pdf._kept import KeptDocuments

    kept = KeptDocuments(index_dir(settings) / "docling")
    docling = settings.pdf_parser == "docling"

    def prune(root: Path, stored: Collection[Path]) -> None:
        kept.prune(root, stored if docling else ())

    return prune


def _inside(root: Path, keep: ResultFilter, trees: Sequence[Path] = ()) -> ResultFilter:
    """Return a filter that also requires a chunk to sit under *root* or a tree."""
    places = (root, *trees)

    def within(chunk: Chunk) -> bool:
        path = chunk.path
        inside = any(path == place or place in path.parents for place in places)
        return inside and (keep is None or keep(chunk))

    return within


def refresh_indexes(
    settings: Settings,
    root: Path,
    on_progress: ProgressCallback | None = None,
    overrides: Mapping[str, Any] | None = None,
    *,
    checkouts: bool = False,
    create: bool = False,
    kept: Collection[Path] = (),
) -> list[Path]:
    """Bring every stored index at or below *root* up to date.

    A search of a parent reads the indexes beneath it and writes to
    none, because choosing one to write to would be wrong. Refreshing
    therefore means visiting each tree in turn. Return the trees
    refreshed, in order.

    Read the configuration beside each tree rather than the one beside
    the parent. An index-scope option decides what belongs in an index,
    so refreshing a tree under the parent's options would prune
    everything those options reject: a tree that git ignores, kept by a
    ``git = false`` of its own, would lose every chunk it holds.

    With *checkouts*, visit the indexes of every other checkout of the
    repository *root* belongs to as well, wherever on disk they are. One
    server then keeps a repository current, its worktrees included.

    Visit each place of the ``sources`` option next, and the tree of each
    source on a server last, because a search reads each of them beside
    its own. A folder of names visits the sources and places in it
    alone. Leave out of the result a tree whose server could not be
    reached, and a place that is not there.

    Refresh only the indexes that are stored, and build none, unless
    *create* asks: a tree with no index is not visited otherwise. Only
    an explicit build passes it.

    Visit no tree of *kept*: another process keeps it current, and a
    second walk beside it would embed the same files again.
    """
    from dataclasses import replace

    from ish.settings import load_settings

    resolved = root.resolve()
    files = build_files(settings)
    identities: dict[Path, Identity] = {}
    if files.virtual(resolved) and files.mount_of(resolved) is None:
        trees = files.held_by(resolved)
    else:
        indexes = catalog(settings)
        known = indexes.entries()
        identity = repository_identity(resolved)
        entries = indexes_for(indexes, resolved, known, identity=identity)
        if checkouts and identity[0] is not None:
            visited = {e.tree for e in entries}
            entries += [
                e
                for e in known
                if e.present and e.repository == identity[0] and e.tree not in visited
            ]
        identities = {e.tree: (e.repository, e.checkout) for e in entries}
        local = sorted(t for t in identities if files.mount_of(t) is None)
        # A tree with a config file of its own is a tree, not a folder of
        # indexes, so it keeps an index of its own beside those below it.
        if create and (
            not local
            or (
                resolved not in local
                and any(path.is_file() for path in config_names(resolved))
            )
        ):
            local = sorted([resolved, *local])
        elif not local and indexes.covering(resolved, identity[1]) is not None:
            # The search of the tree refreshes the index above it.
            local = [resolved]
        trees = [
            *local,
            *(t for t in files.places if t not in local),
            *(t for t in files.roots if t not in local),
        ]
        if not create:
            stored = {e.tree for e in known if e.present}
            trees = [t for t in trees if t in local or t in stored]
    left = [tree for tree in trees if tree in kept]
    if left:
        log.info("ish-serve keeps %s current. Leaving them out.", named_trees(left))
        trees = [tree for tree in trees if tree not in kept]
    refreshed: list[Path] = []
    for number, tree in enumerate(trees, start=1):
        if tree in files.places and not tree.is_dir():
            log.warning("Cannot refresh %s: it is not a directory.", tree)
            continue
        log.info("Refreshing the index for %s", tree)
        within = None
        if on_progress is not None:
            within = _placed(on_progress, tree, number, len(trees))
            within(Progress(REFRESH))
        # Each tree writes to its own index, so federation must be off.
        per_tree = replace(
            load_settings(overrides or {}, start=tree),
            federate=False,
            refresh=False,
        )
        if files.mount_of(tree) is None:
            search = build_search(
                per_tree, tree, identity=identities.get(tree), create=create
            )
        else:
            # A server that is down, or an index another process
            # fills, stops this tree alone. The trees of this machine
            # and the other servers still come up to date.
            tree.mkdir(parents=True, exist_ok=True)
            try:
                search = build_search(per_tree, tree, files=files, create=create)
            except StoreBusy as exc:
                log.warning("Cannot refresh %s: %s", files.url_of(tree), exc)
                continue
        try:
            search.build_index(tree, within)
        except OSError as exc:
            if files.mount_of(tree) is None:
                raise
            log.warning("Cannot refresh %s: %s", files.url_of(tree), exc)
            continue
        finally:
            search.close()
        refreshed.append(tree)
    return refreshed


def _placed(
    report: ProgressCallback, tree: Path, number: int, count: int
) -> ProgressCallback:
    """Return *report*, told which tree of how many each step belongs to.

    A count of files says nothing about which tree they are in, and a
    refresh walks several.
    """

    def within(step: Progress) -> None:
        report(step.within(tree, number, count))

    return within


def build_result_filter(
    settings: Settings,
    filters: Filters,
    vocabulary: Vocabulary | None = None,
    files: Files | None = None,
    *,
    hide: bool = True,
) -> ResultFilter:
    """Build the result filter from the registry and the configured types.

    Take a *vocabulary* that was read once, so a session narrowing every
    keystroke does not read the registry again. *files* names the trees
    on a server, so ``under`` matches a file of a tree by the path a
    person sees, ``/NAME/path``, and never by its root on this machine.
    It also gives the labels ``label`` matches.

    With *hide*, leave out the types of ``hidden_types``. A count of what
    the tree holds passes False, so it counts those types too.
    """
    known = vocabulary or build_vocabulary(settings)
    shown = None if files is None else _shown_by(files)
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
    """
    by_path = path_labels(
        settings.path_labels, None if files is None else files.name_of
    )
    if files is None:
        return by_path
    by_source = files.labels_of

    def labels_of(path: Path) -> frozenset[str]:
        return by_path(path) | by_source(path)

    return labels_of


def _shown_by(files: Files) -> Callable[[Path], str]:
    """Return the path a person sees for a file: ``/NAME/path`` in a tree."""

    def shown(path: Path) -> str:
        name = files.name_of(path)
        return path.as_posix() if name is None else f"/{name}"

    return shown


def settings_filters(settings: Settings) -> Filters:
    """Return the result filters the configuration asks for."""
    return Filters(settings.lang, settings.under, settings.type, settings.label)

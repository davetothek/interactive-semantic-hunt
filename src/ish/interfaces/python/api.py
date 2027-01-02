"""Expose the public Python API, and the session every interface shares.

Offer the same things every interface offers — search a tree, list what
is indexed, scan what is on disk, and report what the index holds —
without a process start between calls. A long-lived `Ish` keeps its
index open, so a second query costs a search rather than an interpreter.

The CLI, the TUI, and the MCP server are thin skins over this class.
Filter precedence, index lifetime, and the join between settings and
use cases live here once, so the four interfaces cannot drift.

Import this module rather than the package root: `ish` itself must stay
free of layer imports, and `tests/unit/test_package.py` enforces that.

    from ish.interfaces.python.api import Ish

    with Ish("src/") as ish:
        for chunk, score in ish.search("parse the config", limit=5):
            print(score, chunk.path, chunk.symbol)
"""

import logging
import math
import os
import re
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, closing, contextmanager, suppress
from dataclasses import dataclass, replace
from functools import cache, partial, wraps
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any

from ish import bootstrap
from ish.application import following, stored
from ish.application.division import IndexLeft
from ish.application.files import (
    Files,
    Holders,
    Served,
    Within,
    held_file,
    includes_within,
    readable,
)
from ish.application.filters import Filters, parse_query, under_reaches
from ish.application.freshness import (
    HEARD_SECONDS,
    Freshness,
    Heard,
    State,
    age_alone,
    converted_now,
    daemon_writes,
    failed_in_the_daemon,
    freshness_of,
    is_watched,
    last_check,
    no_index,
    not_indexed,
    old_service,
)
from ish.application.glossary import Glossary
from ish.application.grepable import parse_grepable
from ish.application.named_sources import parse_texts
from ish.application.ports.daemon import (
    Absence,
    Daemon,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    StateCallback,
    TreeState,
)
from ish.application.ports.index_catalog import IndexEntry
from ish.application.ports.link import LinkResolver
from ish.application.ports.vector_store import (
    FileTest,
    StoreBusy,
    StoreTooNew,
    StoreTooOld,
    StoreUnreadable,
    file_test,
)
from ish.application.preview import Reader, Whole, load_text, read_whole
from ish.application.problems import text_of
from ish.application.progress import LEFT, Progress, ProgressCallback
from ish.application.refresh import (
    NotRefreshed,
    cannot_refresh,
    note_left_out,
)
from ish.application.scan import Scan
from ish.application.search import Search
from ish.application.wordbook import Wordbook, said, sent
from ish.domain.address import shown_url, web_address
from ish.domain.chunk import Chunk
from ish.domain.labels import label_groups, leaves_out
from ish.domain.match import Match
from ish.domain.stamp import FileStamp
from ish.domain.stop import Stop
from ish.domain.text import decode, lines_of, split_lines
from ish.interfaces import completion
from ish.interfaces.installed import version
from ish.interfaces.nothing import Offered, beside_results
from ish.interfaces.python.session import Reach, Reread, joined
from ish.settings import (
    ConfigError,
    Settings,
    config_stamp,
    index_settings,
    load_settings,
    to_unignore,
    user_labels,
    warn_of_the_daemon,
    warn_of_unheeded,
)

if TYPE_CHECKING:
    # For the type checker alone. A search loads no code of an answer or a chat.
    from ish.application.about import About, Docs
    from ish.application.answer import Answer, AnswerBlock, AnswerCallback
    from ish.application.asking import Fetched
    from ish.application.chat import Reading, Turn
    from ish.application.grep import (
        Asked,
        Candidate,
        Common,
        Grep,
        Grepped,
        Part,
    )
    from ish.application.overview import Contents
    from ish.application.ports.chunk_source import ChunkText, Sources
    from ish.application.ports.language_model import LanguageModel
    from ish.interfaces.copies import Opening

log = logging.getLogger(__name__)

# How often a session tells the daemon at most that somebody reads.
USE_SECONDS = 60.0

# How long ``close()`` waits at most until the daemon knows of a read.
TELL_SECONDS = 2.0

# Lines one citation of a file may name. A model that reads the tree cites
# the lines it read, and a citation of a whole file would let a quote of any
# of its lines stand for a claim about one part of it.
MAX_CITED_LINES = 400

# A citation of lines of a file: the path from the top of the tree, then
# the first line and the last.
_CITED = re.compile(r"(?P<path>[^:]+):(?P<first>\d+)(?:-(?P<last>\d+))?")


def sizes(settings: Settings) -> dict[str, object]:
    """Return how much an answer reads, as keywords of ``AnswerQuestion``.

    More chunks find more, and the model reads each of them in every turn.
    """
    return {
        "pick": settings.ask_chunks,
        "budget_chars": settings.ask_chars,
        "search_chunks": settings.ask_search_chunks,
        "searches_a_turn": settings.ask_searches,
        "preview_chars": settings.rerank_preview_chars,
        "check_context_chars": settings.check_context_chars,
    }


def answer_parts(
    settings: Settings,
    model: "LanguageModel",
    reranker: "LanguageModel | None",
    brief: bool,
    **given: Any,
) -> dict[str, Any]:
    """Return the keywords of ``asking.ask()`` that the settings decide.

    *given* adds the keywords of one call, such as the glossary and the
    reading. Both sessions call it, so an answer reads the same values
    from the same settings on this machine and from a server.
    """
    return {
        "model": model,
        "reranker": reranker,
        "rerank_candidates": settings.rerank_candidates,
        "ask_chunks": settings.ask_chunks,
        "hidden": settings.hidden_types,
        "default_turns": settings.ask_turns,
        **sizes(settings),
        **checks(settings, model, reranker, brief),
        **given,
    }


def model_names(
    model: "LanguageModel", reranker: "LanguageModel | None"
) -> tuple[str, ...]:
    """Return the models that an answer may use: *model* first, then the rerank model.

    The settings name both models, on one backend that the allowlist
    names, so a choice between them sends a text nowhere that the
    settings do not send it already.
    """
    names = [model.model_name]
    if reranker is not None and reranker.model_name not in names:
        names.append(reranker.model_name)
    return tuple(names)


class Uses:
    """When a program last told the daemon of each index.

    The sessions of one program share it, because two of them can read one index.
    """

    def __init__(self) -> None:
        self._last: dict[Path, float] = {}
        self._lock = threading.Lock()

    def take(self, trees: Sequence[Path]) -> list[Path]:
        """Return each of *trees* with no use in ``USE_SECONDS``, and count one now."""
        now = time.monotonic()
        with self._lock:
            due = [
                t for t in trees if now - self._last.get(t, -math.inf) >= USE_SECONDS
            ]
            self._last.update(dict.fromkeys(due, now))
        return due


class Titles:
    """Write the title of a chat with a rerank model of its own.

    Both sessions hold one. The title runs on a thread beside the next
    answer, and a backend such as ``claude-cli`` keeps the state of its
    last call on its instance, so the title never shares the instance
    that reranks. Build that instance at the first title, from the
    settings that built the rerank model, so it sends a text to no other
    place. Build no answer model, so a brief chat builds no full one.
    """

    def __init__(self) -> None:
        self._model: LanguageModel | None = None
        self._lock = threading.Lock()

    def write(
        self, settings: Settings, reranker: "LanguageModel | None", turn: "Turn"
    ) -> str:
        """Return the title of a chat whose first turn is *turn*, or empty.

        *reranker* is the rerank model of the session, built from
        *settings*. With none, ask no model, and the first question names
        the chat.
        """
        from ish.application.chat import title_of

        if reranker is None:
            return ""
        with self._lock:
            if self._model is None:
                self._model = bootstrap.build_reranker(settings)
        return title_of(self._model, turn)


def chosen_model(
    built: "dict[bool, LanguageModel]",
    others: "dict[tuple[bool, str], LanguageModel]",
    reranker: "LanguageModel | None",
    settings: Settings,
    brief: bool,
    name: str,
    tree: Path | None = None,
) -> "LanguageModel":
    """Return the model that writes an answer: the one *built* holds, or *name*.

    Build the model *name* once into *others*, on the backend of the
    settings, and only when ``model_names()`` gives it. Raise
    ``LanguageModelError`` for another name. Both sessions call it, so a
    chat chooses a model the same way on this machine and for a server.
    """
    model = built[brief]
    if not name or name == model.model_name:
        return model
    names = model_names(model, reranker)
    if name not in names:
        # Only a chat names a model, so a search does not load the chat.
        from ish.application.chat import no_such_model
        from ish.application.ports.language_model import LanguageModelError

        raise LanguageModelError(no_such_model(name, names))
    if (brief, name) not in others:
        others[brief, name] = bootstrap.build_language_model(
            replace(settings, answer_model=name), brief=brief, tree=tree
        )
    return others[brief, name]


def checks(
    settings: Settings,
    model: "LanguageModel",
    reranker: "LanguageModel | None",
    brief: bool,
) -> dict[str, object]:
    """Return how an answer checks its claims, as keywords of ``AnswerQuestion``.

    A brief answer cites no source, so it has no claim to check, and it
    writes no draft to search against. The rerank model checks only when
    the settings ask for it and one is set.
    """
    if brief:
        return {}
    found: dict[str, object] = {"challenge": settings.challenge}
    if not settings.check_claims:
        return found
    cheap = settings.check_model == "rerank" and reranker is not None
    return found | {
        "judge": reranker if cheap else model,
        "repairs": max(settings.repair_turns, 0),
    }


LISTINGS = ("sources", "labels", "types")
"""What ``Ish.listing()`` lists. A listing of chunks is ``Ish.chunks()``."""


# The files where a tree spells out its abbreviations, and the most bytes of one.
DOCUMENTS = (".adoc", ".asciidoc", ".md", ".markdown")
MAX_DOCUMENT_BYTES = 4 * 1024 * 1024


def _each(_chunk: Chunk) -> bool:
    """Keep each chunk. A search takes no filter at all for the one of the settings."""
    return True


def _trees_of(unread: Sequence[StoreUnreadable]) -> set[Path]:
    """Return the tree of each index that *unread* is about."""
    return {tree for exc in unread for tree in exc.reasons}


def _text_of(unread: Sequence[StoreUnreadable]) -> str | None:
    """Return the text of *unread* as one, or None for none."""
    return str(stored.together(unread)) if unread else None


@dataclass(frozen=True, slots=True)
class _ToGrep:
    """What a grep reads, and the counts of what gives no file to it.

    *held* is each file of an index. ``Grepped`` says what the counts are.
    """

    reader: "Grep"
    wanted: "Sequence[Candidate]"
    held: frozenset[Path]
    unlisted: int
    closed: int
    directories: int


def _one_listing[**P, R](method: Callable[P, R]) -> Callable[P, R]:
    """Make *method* of ``Ish`` share one listing of the catalog for its call."""

    @wraps(method)
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        session = args[0]
        assert isinstance(session, Ish)
        with session._listing_shared():
            return method(*args, **kwargs)

    return call


class Ish:
    """Search one tree by meaning.

    Hold the index open for as long as the object lives. Close it with
    `close()`, or use the object as a context manager.

    A read answers from what is stored, and writes nothing. It then tells
    the ish daemon on a thread, at most once a minute, that somebody uses
    the indexes, and the daemon brings them up to date. `close()` waits a
    short time for that thread, so a program that ends without it can tell
    nobody. `reach()` says how old they are. Call `refresh()` to wait until
    they are current.

    Only `index()` builds a stored index. An index in memory is the work of
    this process alone: the first question fills it, unless a caller marked
    a refresh with `refresh_pending()`.

    The config files of the ``owner`` decide what a stored index holds,
    and a flag, a variable, or a keyword does not. The session says so once
    for each such option, as it opens the index. An index in memory and
    `scan()` belong to this session alone, so they take every option.
    """

    def __init__(
        self,
        path: str | Path = ".",
        *,
        settings: Settings | None = None,
        served: Served | None = None,
        flags: Mapping[str, Any] | None = None,
        tells: bool = True,
        uses: Uses | None = None,
        greps: "Common | None" = None,
        **overrides: object,
    ) -> None:
        """Open *path* for searching.

        Resolve settings the way the command line does — defaults, then
        the configuration files, then the environment — unless a caller
        passes its own. Keyword arguments override single options, so a
        script can ask for one embedder without building a whole
        `Settings`.

        *flags* are the options of a command line, which *settings* hold
        already. They tell which flag set an option that changes nothing,
        and a refresh in this process gives them to each tree that it visits.

        *served* is the gate of a server over HTTP. With it, every chunk,
        path, and count the session gives comes from a path it passes, and
        an include reads only a file it passes.

        With *tells* off, no read tells the daemon of the use. The caller then
        calls `use()` itself. A program with several sessions gives them one *uses*,
        and one *greps*, which holds what `grep()` keeps. The program clears it.
        """
        self.path = Path(path).expanduser().resolve()
        base = settings if settings is not None else load_settings(start=self.path)
        # The settings as the caller gave them. ``settings`` holds what the
        # owner of the index makes of them.
        self._given = replace(base, **overrides) if overrides else base
        self._flags = dict(flags or {})
        self._keywords = frozenset(overrides)
        self._decided: tuple[Path, Settings] | None = None
        # The stamp of the catalog when the owner was decided.
        self._decided_on: frozenset[str] = frozenset()
        # It says whether a tree around this path takes another repository in it.
        # Below it, each answer that the owner was decided on, by its question.
        self._takes = bootstrap.OuterTrees()
        self._taken: dict[tuple[Path, Path | None, Path], bool] = {}
        # The settings of each other index that a read takes a text from, or
        # None for a config of no use, with the stamp of the config files.
        self._rules: dict[Path, tuple[object, Settings | None]] = {}
        # The trees whose stamp was compared since the last use of the search.
        self._compared: set[Path] = set()
        self._served = served
        self._search: Search | None = None
        # The stamp of the catalog when the search was built: the name
        # and the inode of each index file. A file that appears, goes,
        # or is built again in place changes it, and the search is then
        # built again.
        self._stamp: frozenset[str] = frozenset()
        # Why the open search leaves out each index that this ish cannot read.
        self._unread: list[StoreUnreadable] = []
        # The mark of each of those index files, and of each index file that
        # named no tree yet, from before the search opened.
        self._unread_marks: dict[Path, str | None] = {}
        # The searches out of use that another thread still reads.
        self._dropped: weakref.WeakSet[Search] = weakref.WeakSet()
        self._building = threading.Lock()
        # The listing of the catalog that one call of this thread shares.
        self._call = threading.local()
        self._indexed = False
        # The refreshes that a caller marked as under way on a thread.
        self._pending = 0
        self._pending_lock = threading.Lock()
        # True once a caller refreshes this session on a thread of its own,
        # so a question never fills an index in memory on its way.
        self._behind = False
        # Whether a read tells the daemon, when one last did, and what the
        # daemon last said.
        self._tells = tells
        self._uses = Uses() if uses is None else uses
        self._told = -math.inf
        self._telling: threading.Thread | None = None
        self._heard: Heard | None = None
        # When a tree with no index can ask the daemon again who builds it.
        self._deaf_until = 0.0
        # The clients of the daemon that a call uses now.
        self._daemons: set[Daemon] = set()
        # Whether a program beside the daemon wrote the index at the last
        # ``index()``, so the next one shows that it waits for that program.
        self._held = False
        # Why the last refresh that a caller marked failed, or None.
        self._failed: str | None = None
        # Why the last refresh left the index as it is on purpose, or None.
        self._left: str | None = None
        self._vocabulary: bootstrap.Vocabulary | None = None
        self._identity: bootstrap.RepositoryCheckout | None = None
        self._models: dict[bool, LanguageModel] = {}
        # The models a chat chose in place of the one of the settings.
        self._others: dict[tuple[bool, str], LanguageModel] = {}
        # The language of each suffix, for each settings that read a file.
        self._suffixes: dict[Settings, dict[str, str]] = {}
        self._built = False
        self._reranker: LanguageModel | None = None
        self._titles = Titles()
        self._reader: Reader | None = None
        # The trees the open indexes describe, or None until a read of a
        # text asks, and what the includes of each tree may read. The lock is
        # one of its own, because an open holds ``_building`` for as long as a
        # model loads, and a preview must not wait for that.
        self._text_trees: list[Path] | None = None
        self._listing_trees = threading.Lock()
        self._bounds: dict[Path, Within] = {}
        # What the acronyms of the tree stand for, from every text read.
        self._glossary = Glossary()
        self._books = bootstrap.build_wordbook(
            self.path, None if served is None else served.within
        )
        self._links: LinkResolver | None = None
        self._files: Files | None = None
        # The same files, guarded by *served* when there is one.
        self._shown_files: Files | None = None
        # What the greps keep, and whether another session keeps it too. The
        # owner of a store that several sessions share gives its memory back.
        self._greps = greps
        self._shares_greps = greps is not None

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    @property
    def settings(self) -> Settings:
        """Return the settings of this session, with those of the owner in them.

        Each option that decides what an index holds comes from the config
        files of the ``owner``. Every other option comes from the caller. An
        index in memory takes them all from the caller.
        """
        return self._decision()[1]

    @settings.setter
    def settings(self, settings: Settings) -> None:
        """Take *settings* as the caller gives them, such as those of a chat."""
        self._given = settings
        self._decided = None
        self._rules = {}

    @property
    def owner(self) -> Path:
        """Return the tree whose index holds the text of this path.

        It is the path itself, or the indexed tree above it, as
        ``stored.owner()`` decides.
        """
        return self._decision()[0]

    def _decision(self) -> tuple[Path, Settings]:
        """Return the owner and its settings, decided once until an index appears."""
        decided = self._decided
        if decided is None:
            self._decided_on = self._catalog_stamp()
            decided = self._decided = self._decide()
        return decided

    def _decide(self) -> tuple[Path, Settings]:
        """Return the owner that the stored indexes give now, and its settings.

        An invalid entry of ``sources`` stops each read, which says why. It
        does not stop this, so a window opens and shows that text.
        """
        if self._given.no_cache:
            return self.path, self._given
        taken: dict[tuple[Path, Path | None, Path], bool] = {}

        def takes(tree: Path, checkout: Path | None, folder: Path) -> bool:
            answer = taken[tree, checkout, folder] = self._takes(tree, checkout, folder)
            return answer

        entries = self._entries()
        owner = self.path
        # Ask git only when an index above this path can hold it.
        if stored.above(entries, self.path):
            with suppress(ValueError):
                owner = stored.owner(
                    entries,
                    self.path,
                    self.identity,
                    self._index_files,
                    federate=self._given.federate,
                    takes=takes,
                )
        settings = index_settings(self._given, owner)
        self._taken = taken
        return owner, settings

    def outer_configs(self) -> dict[Path, object]:
        """Return the stamp of the config files of each tree that decided the owner.

        It is empty for a path in no other repository than the trees around it. Once
        ``config_stamp()`` gives another one, this path can have another owner. A
        front end takes them before it reads what it shows of this path.
        """
        self._decision()
        return {tree: self._takes.stamps[tree] for tree, *_asked in self._taken}

    def _owner_moved(self) -> bool:
        """Return True when the options of a tree around this path decide otherwise now.

        They decide whether the index of that tree describes the repository of this
        path, and an edit of them changes no index file. Ask only what the last
        decision asked, which is nothing for a path in no other repository. A config
        that nobody can read now changes nothing, as in a folder of the tree.
        """
        return any(
            self._takes(*asked) is not before for asked, before in self._taken.items()
        )

    def _decide_again(self, before: Path) -> None:
        """Take the owner that the stored indexes give now, in place of *before*.

        An index above this path can appear while the session lives, and its
        tree then decides how a text is read. A config file of the new owner
        that nobody can read raises ``ConfigError``, and the next call decides
        again.
        """
        stamp = self._catalog_stamp()
        self._decided, self._decided_on = self._decide(), stamp
        if self.owner != before:
            log.info("The index of %s now holds %s.", self.owner, self.path)

    def _rules_for(self, path: Path, chunk: Chunk | None = None) -> list[Settings]:
        """Return the settings to read *path* with, those of its index first.

        A search reads several indexes, and the config files of each tree
        decide how its files became chunks. ``stored.rules_trees()`` orders the
        trees, by the index that holds *chunk* or another chunk of the file. The
        settings of this session come last. They read a file that the index
        of a tree still holds and the config of that tree no longer takes.
        """
        trees = stored.holding(self._trees_of_texts(), path)
        rules = {tree: self._rules_of(tree) for tree in trees}
        if len(set(rules.values())) > 1:
            trees = stored.rules_trees(
                bootstrap.catalog(self._given), trees, path, chunk
            )
        return list(dict.fromkeys([*(rules[tree] for tree in trees), self.settings]))

    def _rules_of(self, tree: Path) -> Settings:
        """Return the settings of the index of *tree*, from its config files.

        Read the files of another tree again when a person changed one before
        the last search. The owner keeps the settings that this session opened
        its index with, because its own refresh writes with them. Take the
        settings of this session for a tree whose config nobody can read or
        use, so one bad file stops no read of the other trees. Warn of it once,
        until a person edits a config file.
        """
        if tree == self.owner:
            return self.settings
        kept = self._rules.get(tree)
        if kept is not None and tree in self._compared:
            return kept[1] or self.settings
        stamp = config_stamp(tree)
        if kept is None or kept[0] != stamp:
            found = None
            try:
                found = index_settings(self._given, tree)
                bootstrap.check_rules(found)
            except (ConfigError, ValueError) as exc:
                log.warning(
                    "ish reads the files of %s without its config: %s", tree, exc
                )
                found = None
            kept = self._rules[tree] = (stamp, found)
        self._compared.add(tree)
        return kept[1] or self.settings

    def encodings_of(self, path: Path, chunk: Chunk | None = None) -> tuple[str, ...]:
        """Return the encodings to read *path* in, those of its index first.

        Of several indexes that hold the file, take the one that gave *chunk*.
        """
        each = self._rules_for(path, chunk)
        return tuple(dict.fromkeys(name for rules in each for name in rules.encodings))

    # ------------------------------------------------------------------
    # Lifetime
    # ------------------------------------------------------------------

    def __enter__(self) -> "Ish":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Release the index. Using the object again reopens it.

        Wait at most ``TELL_SECONDS`` until the daemon knows of the last read. Do
        not wait after a refresh on a thread of the caller, which told the daemon
        already. Then end each call to the daemon, whose refresh goes on.
        """
        if self._telling is not None and not self._behind:
            self._telling.join(TELL_SECONDS)
        self._telling = None
        self.hang_up()
        self.release()
        self._indexed = False

    def release(self) -> None:
        """Close the searches and their stores, and keep what the session knows.

        Using the object again reopens the stores. Drop the files that a grep keeps,
        because they take much memory and only make the next grep faster. Leave
        those that this session shares, because another one can read them now.
        """
        if self._greps is not None and not self._shares_greps:
            self._greps.clear()
        with self._building:
            if self._search is not None:
                self._search.close()
                self._search = None
            for search in list(self._dropped):
                search.close()

    @property
    def _words(self) -> bootstrap.Vocabulary:
        """Return what the registered languages are called, read once.

        Every keystroke narrows, and reading the registry each time
        would read the user's plugin directory each time.
        """
        if self._vocabulary is None:
            self._vocabulary = bootstrap.build_vocabulary(self.settings)
        return self._vocabulary

    @property
    def identity(self) -> bootstrap.RepositoryCheckout:
        """Return the repository and the checkout this tree is in, asked once.

        Asking git costs a process start, and the answer decides which
        indexes a search reads. A tree on a server is in no repository of this
        machine, so git is not asked about it.
        """
        if self._identity is None and self.files.virtual(self.path):
            self._identity = (None, None)
        if self._identity is None:
            self._identity = bootstrap.repository_identity(self.path)
        return self._identity

    @property
    def files(self) -> Files:
        """Return what reads the files of this session: the disk and each tree.

        Every reader of a file in the session shares it, so a preview of
        a tree on a server reads from that server. With the gate of a
        server over HTTP, a read of the disk stays in what it serves.
        """
        if self._shown_files is None:
            built = self._index_files
            self._shown_files = (
                built if self._served is None else built.guarded(self._served.within)
            )
        return self._shown_files

    @property
    def _index_files(self) -> Files:
        """Return the files of this session with no guard.

        An index run that writes a stored index reads through them, so a
        server writes the same index as any other process.
        """
        if self._files is None:
            self._files = bootstrap.build_files(
                index_settings(self._given, None), indexed=True
            )
        return self._files

    @property
    def scan_files(self) -> Files:
        """Return what names the files of ``scan()``: the sources of the caller.

        A scan reads no index, so it takes ``sources`` from a flag or a
        variable too. A server over HTTP names only what it serves.
        """
        if self._served is not None or self._given.sources == self.settings.sources:
            return self.files
        return bootstrap.build_files(self._given)

    @property
    def _on_a_server(self) -> bool:
        """Return True when no refresh of this session reads the path from the disk.

        The path is in a source on a server, or in the directory of a source
        that the user file does not name.
        """
        return self.files.virtual(self.path) or self._of_no_source

    @property
    def _of_no_source(self) -> bool:
        """Return True for the directory of a source that the user file does not name.

        An index in memory is this session alone, so its scan drops nothing.
        """
        return not self._given.no_cache and bootstrap.of_no_source(
            self._given, self._index_files, self.path
        )

    @property
    def _use_case(self) -> Search:
        """Return the use case that reads, building it on first use."""
        return self._opened()

    def _opened(self) -> Search:
        """Return the use case, building it on first use. It writes no stored index.

        Build it again when ``_outdated()`` says that the indexes changed
        since. The search reads the indexes the catalog held when it was
        built, and a server that outlives a refresh of a new source must
        read it.
        """
        self._compared.clear()
        with self._building:
            self._notice_new_indexes()
            if self._search is None:
                # An index in memory holds the text of each chunk, and only
                # this session reads it, so its run keeps to the guard.
                in_memory = self._given.no_cache
                if not in_memory:
                    self._warn_of_unheeded()
                self._unread, self._unread_marks = [], {}
                # Look before the open, so a change during it is seen.
                stamp = self._catalog_stamp()
                entries = None if in_memory else self._entries()
                self._search = bootstrap.build_search(
                    self.settings,
                    self.path,
                    identity=self.identity,
                    files=self.files if in_memory else self._index_files,
                    reads=not in_memory,
                    entries=entries,
                    takes=self._takes,
                    served=self._served,
                    on_unread=self._unread.append,
                    reading=self.files,
                )
                trees = _trees_of(self._unread)
                self._unread_marks = {
                    e.path: e.mark for e in entries or () if e.tree in trees
                }
                if entries is not None:
                    indexes = bootstrap.catalog(self._given)
                    self._unread_marks |= dict.fromkeys(indexes.unnamed(entries))
                with self._listing_trees:
                    self._text_trees = None
                self._stamp = stamp
            return self._search

    def _notice_new_indexes(self) -> None:
        """Drop the search and the owner that older stored indexes gave.

        The caller holds ``_building``.
        """
        stamp, moved = self._catalog_stamp(), self._owner_moved()
        if self._search is not None and (moved or self._outdated(self._search, stamp)):
            log.info("The stored indexes changed. Opening them again.")
            self._drop(self._search)
        if self._decided is not None and (moved or stamp != self._decided_on):
            self._decide_again(self._decided[0])

    def _warn_of_unheeded(self) -> None:
        """Name each option of the caller that does not change the stored index."""
        warn_of_unheeded(
            self._given,
            self.settings,
            self.owner,
            self._flags,
            keywords=self._keywords,
            start=self.path,
        )

    @contextmanager
    def _listing_shared(self) -> Iterator[None]:
        """Share one listing of the catalog across the decisions of one call.

        Each entry of the catalog costs one read of an index file, and
        a search or a status makes several decisions. The listing lives
        until the outermost call of this thread returns. Each thread
        keeps its own, so a refresh on one thread and a search on
        another share nothing.
        """
        depth = getattr(self._call, "depth", 0)
        self._call.depth = depth + 1
        try:
            yield
        finally:
            self._call.depth = depth
            if depth == 0:
                self._call.listing = None

    def _entries(self) -> list[IndexEntry]:
        """Return every stored index, listed once in a call of the session.

        Outside a call, list the catalog each time. Inside one, keep the
        listing only while the stamp of the catalog holds. An index that
        appears in the call, such as one that another program builds, then
        gets a new listing, and no decision misses it.
        """
        indexes = bootstrap.catalog(self._given)
        if not getattr(self._call, "depth", 0):
            return indexes.entries()
        stamp = indexes.stamp()
        kept = getattr(self._call, "listing", None)
        if kept is None or kept[0] != stamp:
            kept = (stamp, indexes.entries())
            self._call.listing = kept
        return kept[1]

    def _catalog_stamp(self) -> frozenset[str]:
        """Return the name and the inode of each stored index file.

        Return none without a cache. A change of the stamp makes
        ``_opened()`` build the search again.
        """
        if self._given.no_cache:
            return frozenset()
        return bootstrap.catalog(self._given).stamp()

    def _marks_of(self, files: Iterable[Path]) -> dict[Path, str | None]:
        """Return ``IndexEntry.mark`` of each of *files*, the index files, now.

        No session holds an index open that this ish cannot read, so the next
        file can get its inode, and the stamp of the catalog then stays.
        """
        indexes = bootstrap.catalog(self._given)
        return {file: indexes.mark(file) for file in files}

    def marks(self, trees: Iterable[Path]) -> dict[Path, str | None]:
        """Return what changes with each write to the stored index of each of *trees*.

        A check of a tree that finds no change writes nothing, so its mark stays.
        """
        return self._marks_of(map(bootstrap.catalog(self._given).path_for, trees))

    @_one_listing
    def index_stamp(self) -> tuple[frozenset[str], frozenset[tuple[Path, str | None]]]:
        """Return what changes once this ish can read an index that it could not.

        A front end compares it before it reads the tree again. It covers the
        indexes that the open search leaves out, or all with no search. Another
        index can change with each write of a server.
        """
        files = list(self._unread_marks)
        if self._search is None:
            entries = self._entries()
            read = stored.text_trees(
                entries,
                self.path,
                self.identity,
                self._index_files,
                federate=self._given.federate,
                takes=self._takes,
            )
            trees = {self.owner, *read}
            files = [entry.path for entry in entries if entry.tree in trees]
        return self._catalog_stamp(), frozenset(self._marks_of(files).items())

    def _outdated(self, search: Search, stamp: frozenset[str]) -> bool:
        """Return True when *search* no longer reads what is stored.

        *stamp* is that of the catalog now. An index file appeared, went, or was
        built again under its name. Or a newer ish made its tables in a file
        that the search holds open. Or an index changed that the search leaves
        out.
        """
        marks = self._unread_marks
        return (
            stamp != self._stamp or search.outgrown() or self._marks_of(marks) != marks
        )

    # ------------------------------------------------------------------
    # Indexing
    # ------------------------------------------------------------------

    def forget(self) -> dict[Path, list[Path]]:
        """Remove the stored index of every tree at or under the path.

        Return the files removed, by tree. Raise ``LookupError`` when no
        index describes a tree there. The vectors stay: see ``sweep()``.
        Wait for another program that writes one of the indexes. Raise
        ``StoreBusy``, and remove nothing, for the index of a path that the
        daemon always keeps current, because it builds the index again.
        """
        catalog = bootstrap.catalog(self._given)
        gone = [e.tree for e in catalog.entries() if e.tree.is_relative_to(self.path)]
        self._end_use(gone, below=True)
        return stored.forget_index(catalog, self.path)

    def _end_use(self, trees: Sequence[Path], *, below: bool = False) -> None:
        """Let the daemon use none of *trees*, whose indexes go now.

        Raise ``StoreBusy`` when one of them is the index of a path of
        ``watch_trees``. With *below*, no index below this path stays, so the
        list must name no path there.
        """
        if not trees:
            return
        entries = self._entries()
        for path in bootstrap.build_watch_list().trees():
            tree = path.resolve()
            own = any(entry.tree == tree for entry in entries)
            above = None if own else self._above(entries, tree)
            goes = (tree if above is None else above.tree) in trees
            if goes or tree == self.path or (below and self.path in tree.parents):
                raise StoreBusy(is_watched(path))
        with suppress(NoDaemon), closing(bootstrap.build_daemon(self._given)) as daemon:
            daemon.unwatch(trees)

    def _above(self, entries: Sequence[IndexEntry], tree: Path) -> IndexEntry | None:
        """Return the entry of the index above *tree* that describes it, or None.

        Ask git about *tree* only when an index above it can describe it.
        """
        if not stored.above(entries, tree):
            return None
        repository, checkout = bootstrap.repository_identity(tree)
        return stored.covering(
            entries, tree, checkout, repository=repository, takes=self._takes
        )

    def has_own_index(self) -> bool:
        """Return True when a stored index describes this tree itself.

        An index below the tree or above it does not count. Only the
        index of the tree itself is the one ``forget_own()`` removes.
        """
        return self.index_exists(self.path)

    def index_exists(self, path: Path) -> bool:
        """Return True when the index file of the tree at *path* is stored.

        Read the catalog alone, so it holds for a folder that is gone and
        for an index that cannot be read.
        """
        if self._given.no_cache:
            return False
        return bootstrap.catalog(self._given).path_for(path).exists()

    def index_chunks(self, path: Path) -> int:
        """Return how many chunks the index of the tree at *path* holds.

        Count that one index file and no index beside it. Return 0 for a
        tree with no index file. Raise an error for a file that cannot
        be read.
        """
        if not self.index_exists(path):
            return 0
        return bootstrap.count_index(bootstrap.catalog(self._given).path_for(path))

    def own_chunks(self) -> int:
        """Return how many chunks the index of this tree itself holds.

        Count that one index file. The chunks of an index below the tree
        or above it are not part of it. Return 0 for a tree with no
        index of its own.
        """
        return self.index_chunks(self.path)

    def forget_own(self) -> dict[Path, list[Path]]:
        """Remove the stored index of this tree alone, and no index below it.

        Close the searches first, so no store stays open on the files
        that go. Return the files removed, by tree. Raise
        ``LookupError`` when no index describes the tree itself. The
        vectors stay: see ``sweep()``. Raise ``StoreBusy`` as ``forget()``
        does, and when another program writes the index. A window asks, and a
        person there can end no wait.
        """
        self.release()
        self._end_use([self.path] if self.has_own_index() else [])
        return stored.forget_own_index(bootstrap.catalog(self._given), self.path)

    def sweep(self) -> int:
        """Delete the vectors no index of the repository of the path references.

        Return how many went. Raise ``LookupError`` when no index
        belongs to that repository, or, outside one, to the tree. Wait
        for another program that writes one of those indexes.
        """
        return stored.sweep_vectors(
            bootstrap.catalog(self._given),
            self.path,
            bootstrap.repository_identity,
            bootstrap.build_prune(self.settings),
        )

    def index(
        self,
        on_progress: ProgressCallback | None = None,
        *,
        here: bool = False,
        wait: bool = True,
    ) -> int:
        """Build or refresh the index of this tree. Return the chunks it holds.

        The daemon does the work, and this call starts one when none runs. A
        search of a parent reads the indexes below it and the sources beside
        it, so refresh each of these too. A path inside an indexed tree means
        the whole index of that tree. With ``federate`` off, a search reads no
        index below this tree, so build the one of this tree beside those. Report
        progress through *on_progress*, since a first index of a large tree runs
        for minutes.

        With *here*, or with the option of that name, do the work in this
        process. ish refuses that while a daemon answers that writes the same
        indexes. An index in memory is always the work of this process.

        Warn of each other index that stays as it is. Raise the reason of the
        index that holds this path: ``NotRefreshed``, also when no daemon can
        start, or ``IndexLeft`` and ``StoreUnreadable`` for one that this ish
        must not write. Raise it too when nothing got a refresh.

        Wait for a program beside the daemon that writes the index. Without
        *wait*, raise ``StoreBusy`` then. What is stored still answers. A window
        asks that way, because a person there can end no wait of this call.
        """
        if self._given.no_cache:
            return self.refresh(on_progress)
        report = on_progress or (lambda _step: None)
        self._failed = self._left = None
        try:
            if here or self._given.here:
                self._index_here(report)
            else:
                self._index_in_daemon(report, wait)
        except StoreUnreadable:
            # An open search can hold the tables that a newer ish replaced.
            if (search := self._search) is not None:
                self._retire(search)
            raise
        except StoreBusy:
            self._held = True
            raise
        self._indexed, self._held = True, False
        return self.held()

    def _index_here(self, report: ProgressCallback) -> None:
        """Refresh each index in this process, unless a daemon writes them."""
        with suppress(NoDaemon), closing(bootstrap.build_daemon(self._given)) as daemon:
            daemon.status([])
            raise NotRefreshed(daemon_writes(self.path))
        errors: dict[Path, Exception] = {}

        def note(step: Progress) -> None:
            for why in step.left.values():
                assert step.tree is not None
                errors[step.tree] = self._error_of(
                    step.tree, why, left=step.stage == LEFT, said=True
                )
            report(step)

        flags = self._flags | ({"reindex": True} if self._given.reindex else {})
        done = bootstrap.refresh_indexes(
            self._given,
            self.path,
            note,
            flags,
            create=True,
            whole=not self._given.federate,
            wait=True,
        )
        self._report(done, errors)

    def _index_in_daemon(self, report: ProgressCallback, wait: bool) -> None:
        """Let the daemon refresh each index, and start one when none runs."""
        trees = self._trees_to_index()
        with self._indexing() as daemon:
            problems = following.refreshed(
                daemon,
                trees,
                report,
                reindex=self._given.reindex,
                wait=wait,
                held=self._held,
                on_wait=lambda said: log.warning("%s Waiting until it ends.", said),
            )
        if daemon.old_service is not None:
            log.warning("%s", old_service(daemon.old_service, version()))
        errors = {t: self._error_in_daemon(t, p) for t, p in problems.items()}
        self._report([tree for tree in trees if tree not in problems], errors)

    def _trees_to_index(self) -> list[Path]:
        """Return the trees that the daemon refreshes for ``index()``.

        Name each option of this program that the daemon does not read.
        """
        warn_of_the_daemon(self._given, self._flags, keywords=self._keywords)
        trees = bootstrap.trees_for_the_daemon(self._given, self.path, self._flags)
        if self.owner in trees:
            self._warn_of_unheeded()
        return trees

    @contextmanager
    def _indexing(self) -> Iterator[Daemon]:
        """Give the daemon to index with. Raise ``NotRefreshed`` when none answers."""
        daemon = self._build_daemon()
        try:
            with self._talking(daemon):
                yield daemon
        except NoDaemon as exc:
            log_file = bootstrap.daemon_log_file()
            raise NotRefreshed(not_indexed(exc, self.path, log_file)) from exc

    def ask_index(self) -> list[Path]:
        """Ask the daemon for the work of ``index()``, and wait for none of it.

        Return the trees that it refreshes. Raise ``NotRefreshed`` when it
        refreshes none, also when no daemon can start.
        """
        trees = self._trees_to_index()
        if not trees:
            raise NotRefreshed(bootstrap.not_a_source(self.path))
        with self._indexing() as daemon:
            states = daemon.index(trees, wait=False)
        self._heard = Heard(time.time(), {state.tree: state for state in states})
        return trees

    def _error_in_daemon(self, tree: Path, problem: Problem) -> Exception:
        """Return the error of *problem*, which kept the index of *tree* as it is."""
        why, kind = text_of(problem), problem.kind
        if kind is ProblemKind.LOCK:
            return StoreBusy(why)
        if kind in (ProblemKind.EMBEDDER, ProblemKind.SOURCE):
            why = failed_in_the_daemon(why)
        return self._error_of(tree, why, left=kind is ProblemKind.LEFT)

    def _error_of(
        self, tree: Path, why: str, *, left: bool, said: bool = False
    ) -> Exception:
        """Return the error of a refresh that kept the index of *tree* as it is.

        *why* is the text of the error that the refresh met. An index that a newer
        ish wrote raises the same error here as a read of it.
        """
        if left:
            newer = StoreTooNew(tree)
            return newer if str(newer) == why else IndexLeft(why, tree)
        return NotRefreshed(cannot_refresh(tree, self._index_files, why), said=said)

    def _report(self, done: Sequence[Path], errors: Mapping[Path, Exception]) -> None:
        """Raise the error of the index that holds this path, and warn of the others.

        Raise the first one too when no index got a refresh, *done*.
        """
        raised = errors.get(self.owner)
        if raised is None and not done:
            raised = next(iter(errors.values()), None)
        for tree in done:
            note_left_out(tree, None)
        for tree, exc in errors.items():
            if exc is not raised and not getattr(exc, "said", False):
                note_left_out(tree, str(exc))
        if raised is not None:
            raise raised
        if self._heard is not None:
            # What the daemon said of them, and a refresh that it did not do, are
            # older than this one. The marks of the checks count whole seconds.
            states = {t: s for t, s in self._heard.states.items() if t not in done}
            self._heard = replace(self._heard, states=states, missed=None)

    def _build_daemon(self) -> Daemon:
        """Return a client of the daemon, which starts one when none runs."""
        starter = bootstrap.build_starter(self._given)
        return bootstrap.build_daemon(self._given, starter=starter)

    def _daemon_of_a_read(self) -> Daemon | None:
        """Return the client that a read tells, or None for a wrong option ``daemon``.

        What is stored still answers then, so keep the error for ``reach()``.
        """
        try:
            return self._build_daemon()
        except ConfigError as exc:
            self._no_answer(NoDaemon(Absence.UNSTARTED, {"said": str(exc)}))
            return None

    def _no_answer(self, absent: NoDaemon) -> None:
        """Keep why the daemon gave no answer, and which refresh it did not do."""
        missed = None if self._heard is None else self._heard.missed
        self._heard = Heard(time.time(), absent=absent, missed=missed)

    @contextmanager
    def _talking(self, daemon: Daemon) -> Iterator[None]:
        """Close *daemon* after the context, or at ``hang_up()``."""
        with self._pending_lock:
            self._daemons.add(daemon)
        try:
            yield
        finally:
            with self._pending_lock:
                self._daemons.discard(daemon)
            daemon.close()

    def hang_up(self) -> None:
        """End each call of this session to the daemon now, from any thread.

        A refresh that the daemon runs goes on.
        """
        with self._pending_lock:
            daemons = list(self._daemons)
        for daemon in daemons:
            daemon.close()

    def refresh(self, on_progress: ProgressCallback | None = None) -> int:
        """Bring the indexes that this path reads up to date, and build none.

        Return the chunks the index holds, 0 for a tree with no index. The
        daemon does the work, and this call starts one when none runs. Follow
        each round through *on_progress* until it ends. A tree on a server that
        the daemon just checked gets no round, and neither does an index that
        waits after a failure.

        What stops a refresh raises nothing, because what is stored still
        answers. ``reach()`` says why, and how old the index is.

        An index in memory is the work of this process, and asks no daemon.
        """
        if self._given.no_cache:
            held = self._use_case.build_index(self.path, on_progress)
            self._indexed = True
            self._failed = self._left = None
            return held
        self._failed = self._left = None
        trees = self.trees_in_use()
        if trees:
            self._told, asked = time.monotonic(), time.time()
            daemon = self._daemon_of_a_read()
            if daemon is not None:
                with self._talking(daemon):
                    self._hear(
                        daemon,
                        lambda note: following.used(
                            daemon,
                            trees,
                            self._due(trees),
                            on_progress or (lambda _step: None),
                            note,
                        ),
                    )
            if self._heard is not None and self._heard.absent is not None:
                self._heard = replace(self._heard, missed=asked)
        return self.held()

    def use(self, seconds: float | None = None, *, now: bool = False) -> None:
        """Tell the daemon that somebody reads the indexes of this path.

        The daemon then refreshes each one that is due, and builds none. This
        call starts a daemon when none runs. Wait at most *seconds* for the
        answer, or for as long as the client of the daemon does. An answer that
        comes later counts too. ``reach()`` says what the daemon answered. With
        *now*, ask for a round of each index, due or not.
        """
        thread = self._start_use(now=now)
        if thread is not None:
            thread.join(seconds)

    @property
    def heard(self) -> Heard | None:
        """Return what the daemon said last to this session, or None."""
        return self._heard

    @property
    def in_the_daemon(self) -> Mapping[Path, TreeState]:
        """Return what the daemon said last of each index, empty with no answer."""
        return {} if self._heard is None else self._heard.states

    def _start_use(
        self, *, now: bool = False, uses: Uses | None = None
    ) -> threading.Thread | None:
        """Send the call of ``use()`` on a thread, and return the thread.

        With *uses*, name only the indexes that these say are due. Return None for
        no index to name, and when the option ``daemon`` has a wrong word.
        """
        self._told = time.monotonic()
        trees = self.trees_in_use()
        if uses is not None:
            trees = uses.take(trees)
        daemon = self._daemon_of_a_read() if trees else None
        if daemon is None:
            return None
        older = _trees_of([e for e in self._unread if isinstance(e, StoreTooOld)])

        def watch(note: StateCallback) -> None:
            if now:
                states = daemon.index(trees, create=False, wait=False)
            else:
                states = daemon.watch(trees)
                # The search left these out, also while no check of them is due. One
                # whose last round failed keeps its wait.
                old = [s.tree for s in states if s.tree in older and not s.problem]
                if old:
                    states += daemon.index(old, create=False, wait=False)
            for state in states:
                note(state)

        def run() -> None:
            with self._talking(daemon):
                self._hear(daemon, watch)

        thread = threading.Thread(target=run, name="ish-use", daemon=True)
        thread.start()
        return thread

    def used(self) -> None:
        """Tell the daemon of a read, on a thread, at most once a minute.

        A search and a listing call it. Call it for a read that goes past the index.
        """
        if self._tells and time.monotonic() - self._told >= USE_SECONDS:
            self._telling = self._start_use(uses=self._uses)

    def _hear(self, daemon: Daemon, call: Callable[[StateCallback], None]) -> None:
        """Keep what the daemon says during *call*, or why it does not answer."""
        states: dict[Path, TreeState] = {}

        def note(state: TreeState) -> None:
            states[state.tree] = state
            self._heard = Heard(time.time(), dict(states), service=service())

        def service() -> str | None:
            older = daemon.old_service
            return None if older is None else old_service(older, version())

        try:
            call(note)
        except NoDaemon as exc:
            if exc.kind is not Absence.CLOSED:
                self._no_answer(exc)

    @_one_listing
    def trees_in_use(self) -> list[Path]:
        """Return the tree of each stored index that a read of this path takes.

        A folder inside an indexed tree means that tree. The sources beside the
        path are among them. An index in memory is not stored, so give none for it.
        """
        if self._given.no_cache:
            return []
        own = [self.owner] if self.index_exists(self.owner) else []
        read = stored.text_trees(
            self._entries(),
            self.path.resolve(),
            self.identity,
            self._index_files,
            federate=self._given.federate,
            takes=self._takes,
        )
        return list(dict.fromkeys([*own, *read]))

    def _due(self, trees: Sequence[Path]) -> set[Path]:
        """Return each of *trees* that a refresh now must read again.

        A round of a tree on a server costs that server a listing. So leave such
        a tree out while its last complete check is younger than the interval of
        the daemon.
        """
        indexes = bootstrap.catalog(self._given)
        oldest = time.time() - self.settings.refresh_seconds

        def recent(tree: Path) -> bool:
            if not self._index_files.virtual(tree):
                return False
            at = indexes.checked(indexes.path_for(tree))
            return at is not None and at >= oldest

        return {tree for tree in trees if not recent(tree)}

    @_one_listing
    def freshness(self) -> Freshness | None:
        """Return how fresh the indexes of this tree are, or None when unknown.

        The state is that of the tree. The text can be about a source beside it,
        because a read gives the chunks of each. It is unknown for an index in
        memory, when no index is stored, and for a session that told no daemon of
        its reads and must not. A client over HTTP reads the age alone: no tree, no
        process, and no reason.
        """
        if self._given.no_cache or (not self._tells and self._told == -math.inf):
            return None
        found = self._checks_of(self.trees_in_use())
        if not found:
            return None
        own, now, heard = self.checks(), time.time(), self._heard
        if self._served is not None and heard is not None:
            # The service of an older ish is for the operator, and is no age.
            heard = replace(heard, service=None)
        fresh = freshness_of(
            own,
            heard,
            beside={tree: at for tree, at in found.items() if tree not in own},
            now=now,
            interval=self.settings.refresh_seconds,
            log=bootstrap.daemon_log_file(),
            text_of=text_of,
        )
        if self._served is None or fresh.text is None:
            return fresh
        return replace(fresh, text=age_alone(found.values(), now))

    @property
    def refresh_waits(self) -> bool:
        """Return True when the last refresh found another program at the index.

        That program can have read the tree before the last edits. A caller that
        refreshes on a thread refreshes again until this is False.
        """
        states = () if self._heard is None else self._heard.states.values()
        return any(
            state.problem is not None and state.problem.kind is ProblemKind.LOCK
            for state in states
        )

    def convert(self, old: StoreTooOld, seconds: float | None = None) -> str | None:
        """Ask the daemon for the tables that *old* misses, and return what to say.

        A read converts nothing. When the last refresh in the daemon failed, give
        its reason, and ask for no other one. Return None when no daemon answers in
        *seconds*.
        """
        self.use(seconds)
        for state in self.in_the_daemon.values():
            if state.problem is not None:
                return text_of(state.problem)
        if not self.in_the_daemon:
            return None
        self.use(seconds, now=True)
        return converted_now(", ".join(map(str, old.reasons)))

    def _retire(self, search: Search) -> None:
        """Take *search* out of use, so the next call opens the indexes again."""
        with self._building:
            if self._search is search:
                self._drop(search)

    def _drop(self, search: Search) -> None:
        """Take the open *search* out of use. The caller holds ``_building``.

        Another thread can still read it. So it closes once that thread lets
        go, or with the session. A session can stay open for days while other
        programs build indexes again, so it must not keep each one open.
        """
        search.close_unused()
        self._dropped.add(search)
        self._search = None

    def held(self) -> int:
        """Return how many chunks the index of this tree holds, without refreshing.

        Return 0 for a tree with no index, whatever a source beside it holds.
        """
        if not self._has_index():
            return 0
        return self._use_case.held()

    def _has_index(self) -> bool:
        """Return True when the tree has an index: in memory, or ``stored()``."""
        return self._given.no_cache or self.stored()

    def stored(self) -> bool:
        """Return True when a stored index reaches this tree.

        Read the catalog alone: the index of the tree, one below it, or
        one above it that a search would read.
        """
        if self._given.no_cache:
            return False
        if self.has_own_index():
            return True
        entries = self._entries()
        above = stored.covered_by(
            entries,
            self.path,
            self.identity,
            self._index_files,
            federate=False,
            takes=self._takes,
        )
        return bool(stored.below(entries, self.path)) or above is not None

    def no_index(self) -> str | None:
        """Return the text that says this tree has no index, or None.

        Ask ``stored()``: the index of the tree, one below it, or one
        above it. An indexed source beside the tree is not an index of
        the tree, so a search that reads only such a source still gets
        the text. A run that keeps no index on disk always has one.
        Say when the ish daemon builds the index now.
        """
        if self._has_index():
            return None
        if self._on_a_server:
            return no_index(self.path, on_a_server=True)
        return no_index(self.path, building=self._built_now())

    def _built_now(self) -> bool:
        """Return True while a daemon that runs builds an index that holds this tree.

        Start no daemon. Ask none whose record says that no program can call it.
        After one that gives no answer, ask none for a time, because a window asks
        this again and again, and each such call waits.
        """
        if time.time() < self._deaf_until:
            return False
        # Import here, because a search of a tree with an index does not need it.
        from ish.application.ports.channel import Unreachable

        with suppress(Unreachable):
            record = bootstrap.read_daemon()
            if record is not None and record.obstacle is not None:
                return False
        try:
            with closing(bootstrap.build_daemon(self._given)) as daemon:
                states = daemon.status().trees
        except NoDaemon as exc:
            if exc.kind is not Absence.NONE:
                self._deaf_until = time.time() + HEARD_SECONDS
            return False

        return any(
            state.phase is not Phase.IDLE
            and state.checked is None
            and self.path.is_relative_to(state.tree)
            and stored.describes(
                state.tree,
                bootstrap.repository_identity(state.tree),
                self.identity,
                self._takes,
            )
            for state in states
        )

    @_one_listing
    def checks(self) -> dict[Path, float | None]:
        """Return when the last complete check of each index of this tree ended.

        Take each stored index that a search of this tree reads, and none of a
        source beside it. It leaves out the index of a newer ish, as a search
        does. The time is in seconds of the wall clock. It is None for an index
        with no complete check on record. The result is empty for a tree with
        no stored index, and for an index in memory.
        """
        if self._given.no_cache:
            return {}
        entries = self._entries()
        trees = stored.stored_trees(
            entries,
            self.path,
            self.identity,
            self._index_files,
            federate=self._given.federate,
            takes=self._takes,
        )
        return self._checks_of(trees)

    def _checks_of(self, trees: Collection[Path]) -> dict[Path, float | None]:
        """Return when the last complete check of the index of each of *trees* ended.

        Leave out the index of a newer ish.
        """
        indexes = bootstrap.catalog(self._given)
        return {
            e.tree: indexes.checked(e.path)
            for e in self._entries()
            if e.tree in trees and not e.newer
        }

    def read_below(self) -> list[Path]:
        """Return the trees whose indexes a search reads in place of one of this tree.

        It is empty for a tree with an index of its own, and for one that an
        index above it holds. ``index()`` refreshes each of them.
        """
        if self._given.no_cache or not self._given.federate or self.has_own_index():
            return []
        entries = stored.indexes_for(self._entries(), self.path, self.identity)
        return [entry.tree for entry in entries]

    def left_out(self, found: Sequence[Chunk] = ()) -> str | None:
        """Return the text that says the index above holds nothing of this folder.

        Return None for a tree with an index of its own, and when the index
        holds a file of the folder. *found* is what a search or a listing
        gave. A chunk of the folder in it saves the look into the index. An
        empty result alone reads as a search that found nothing. Name
        ``unignore`` only where git can hide the folder: ish asks git about no
        tree of a source on a server. A client over HTTP does not learn
        which tree the server indexes.
        """
        owner = self.owner
        if owner == self.path or any(
            chunk.path.is_relative_to(self.path) for chunk in found
        ):
            return None
        catalog = bootstrap.catalog(self._given)
        if catalog.holds_below(owner, self.path, self._served):
            return None
        if self._served is not None:
            return f"The index holds nothing of {self.path}."
        said = f"The index of {owner} holds nothing of {self.path}."
        if not self.settings.git or self._on_a_server:
            return said
        cure = to_unignore(owner, self.path, self.settings.include)
        return f"{said} If git ignores it, {cure}."

    def reads_beside(self) -> bool:
        """Return True when a search reads the index of a source beside the tree."""
        if self._given.no_cache:
            return False
        entries = self._entries()
        return bool(
            stored.sources_beside(
                entries, self.path, self.files, federate=self._given.federate
            )
        )

    @_one_listing
    def reach(self) -> Reach:
        """Return what a read of this tree reaches, for every interface.

        A tree with an index gives a full answer. A tree with none gives
        a partial answer from the indexed sources beside it, or nothing.
        Both carry the text of ``no_index()``. The reach names each index
        that this ish cannot read. Only an open finds a damaged one, so call
        ``unread()`` for all before the first read. While a refresh that
        ``refresh_pending()`` marked runs, the reach is stale. After such
        a refresh failed, or left the index as it is, the reach names why. It
        carries ``freshness()`` too.
        """
        missing = self.no_index()
        beside = missing is not None and self.reads_beside()
        unread = self._unread_now()
        fresh, left = self.freshness(), self._left
        if fresh is not None and fresh.state is State.LEFT:
            fresh, left = None, fresh.text
        return Reach(
            missing,
            beside,
            stale=self.refreshing,
            failed=self._failed,
            left=left,
            unread=_text_of(unread),
            own_unread=self._own_among(unread),
            freshness=fresh,
        )

    def unread(self) -> str | None:
        """Open the indexes, and name each one that a search leaves out, or None.

        Raise ``StoreUnreadable`` when no other index answers.
        """
        self._opened()
        return _text_of(self._unread_now())

    def _own_among(self, unread: Sequence[StoreUnreadable]) -> bool:
        """Return True when *unread* leaves no index of the tree itself to answer.

        That is the index of the owner, or each index below a tree with none.
        """
        left = _trees_of(unread)
        if not left or self.owner in left:
            return bool(left)
        own = stored.stored_trees(
            self._entries(),
            self.path,
            self.identity,
            self._index_files,
            federate=self._given.federate,
            takes=self._takes,
        )
        return left.issuperset(own)

    def _unread_now(self) -> Sequence[StoreUnreadable]:
        """Return why a search leaves out each index that this ish cannot read.

        An open search knows them. A listing of the catalog for each reply
        would cost one read of every index file. Without a search, that listing
        names the indexes of a newer ish.
        """
        if self._given.no_cache:
            return []
        found, search = self._unread, self._search
        if search is None or self._outdated(search, self._catalog_stamp()):
            newer = stored.newer_trees(
                self._entries(),
                self.path,
                self.identity,
                self.files,
                federate=self._given.federate,
                takes=self._takes,
            )
            found = [StoreTooNew(tree) for tree in newer]
        return found

    def refresh_pending(self) -> AbstractContextManager[None]:
        """Mark a refresh of this session as under way, until the context ends.

        Call this before the thread that refreshes starts, and run the
        refresh inside the context on that thread. From now on a
        question fills no index in memory on its way, also after a refresh
        that failed. ``reach()`` says that the refresh runs, or why it failed.
        """
        with self._pending_lock:
            self._pending += 1
            self._behind = True
        return self._marked()

    @contextmanager
    def _marked(self) -> Iterator[None]:
        """Keep why the refresh in the context failed, and end its mark."""
        try:
            yield
        except IndexLeft as exc:
            self._failed, self._left = None, str(exc)
            raise
        except Exception as exc:
            self._failed, self._left = str(exc) or type(exc).__name__, None
            raise
        finally:
            with self._pending_lock:
                self._pending -= 1

    @property
    def refreshing(self) -> bool:
        """Return True while a refresh that ``refresh_pending()`` marked runs."""
        return self._pending > 0

    def warm(self) -> None:
        """Load the model before the first query waits on it.

        Call it once the index is open and nothing is waiting, so a
        model the daemon had unloaded costs the wait here and not on
        the first keystroke.
        """
        self._use_case.warm()

    @property
    def filled(self) -> bool:
        """Return True once a refresh filled the index in memory to its end."""
        return self._indexed

    def _fill(self) -> None:
        """Fill an index in memory once, before the first question.

        Do nothing once a caller marked a refresh through ``refresh_pending()``.
        That caller fills it on a thread of its own.
        """
        if self._given.no_cache and not self._indexed and not self._behind:
            self.refresh()

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def filters_of(
        self,
        query: str = "",
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
    ) -> Filters:
        """Return the filters a question will run under.

        A filter typed into the query wins over one passed as an
        argument, which wins over the configured one. Every interface
        resolves them here, so they all rank the three the same way.
        """
        _text, typed = parse_query(query)
        asked = Filters(tuple(lang), under, tuple(type), tuple(label))
        return typed.or_else(asked.or_else(bootstrap.settings_filters(self.settings)))

    def beside_results(
        self,
        query: str,
        *,
        label: Sequence[str] = (),
        offered: Offered | None = None,
        wordbook: Sequence[str] = (),
    ) -> str | None:
        """Return what to show beside the results of *query*, or None for nothing.

        It names the words that the search also looked for, as ``also_searched()``
        does, and each label to leave out that no file has. Ask for a search that
        found something: ``nothing_found()`` gives the reason of an empty list. A
        window that keeps the values of a filter gives them as *offered*.

        The user file is for every tree, and most trees do not have each of its
        labels. So name a label of that file only when this search gives it too.
        """
        also = self.also_searched(query, wordbook)
        used = self.filters_of(query, label=label)
        if not leaves_out(used.label):
            return also
        chosen = label_groups((*parse_query(query)[1].label, *label))
        everywhere = set(label_groups(user_labels())).difference(chosen)
        checked = tuple(group for group in used.label if group not in everywhere)
        unknown = beside_results(replace(used, label=checked), offered or self.values)
        return joined(also, unknown)

    def also_searched(self, query: str, wordbook: Sequence[str] = ()) -> str | None:
        """Return the line that names the words a search of *query* adds, or None.

        The words come from the wordbooks of this tree and of the user, and from
        *wordbook*, the lines that a client of a server sends.
        """
        text, _typed = parse_query(query)
        return said(self._book(text, wordbook).also(text))

    def documents(self) -> Iterator[str]:
        """Give the text of each AsciiDoc and Markdown file of the index on the disk.

        They are where a tree spells out its abbreviations. A tree on a server is
        left out, because a read of each file there takes a request.
        """
        for path in self._use_case.indexed_paths():
            if path.suffix.lower() not in DOCUMENTS or self.files.virtual(path):
                continue
            # A file can go, or stop to be one that ish reads, after the last refresh.
            text = ""
            with suppress(OSError, UnicodeError):
                held = self.files.read_bytes(path, MAX_DOCUMENT_BYTES)
                text = decode(held, self.settings.encodings)
            if text:
                yield text

    def _book(self, words: str, wordbook: Sequence[str]) -> Wordbook:
        """Return the wordbook for a search of *words*, with the lines of a call in it.

        The book of a server can be long. So join the lines of a call to the groups
        that *words* name, and not to the whole book.
        """
        held = self._books.book()
        return held.part_for(words).joined(sent(wordbook)) if wordbook else held

    @_one_listing
    def search(
        self,
        query: str,
        limit: int | None = None,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        hybrid: bool | None = None,
        wordbook: Sequence[str] = (),
    ) -> list[Match]:
        """Return the best matching chunks, best first.

        The score of a match is its similarity. The type, the words, and the
        name of a chunk move its place too, so the scores can be out of order.

        Read `lang:`, `under:`, and `type:` out of *query* as well as
        from the arguments, so a line typed by a person works unchanged.
        Raise ``ValueError`` when nothing is left to search for once the
        filter words are taken out, or when a filter is malformed.

        Search also for the other words of each group that a wordbook has for
        *query*. *wordbook* gives more groups, each a line of such a book.
        """
        text, _typed = parse_query(query)
        if not text:
            raise ValueError("The query holds only filters. Add words to search for.")
        used = self.filters_of(query, lang=lang, under=under, type=type, label=label)
        build = partial(
            bootstrap.build_result_filter,
            self.settings,
            used,
            self._words,
            self.files,
            root=self.path,
        )
        keep = build()
        more: dict[str, Any] = {}
        if self.settings.hidden_types:
            # A hidden type still gives the row that defines a name of the query.
            more["named"] = build(hide=False) or _each
        widened = self._book(text, wordbook).widened(text)
        if widened:
            more["widened"] = widened
        self._fill()
        found = self._use_case.search(
            text,
            limit if limit is not None else self.settings.limit,
            keep=keep,
            hybrid=hybrid,
            **more,
        )
        self.used()
        return list(found)

    def ask(
        self,
        question: str,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        on_step: "AnswerCallback | None" = None,
        brief: bool = False,
        turns: int | None = None,
        reading: "Reading | None" = None,
        on_block: "Callable[[AnswerBlock], None] | None" = None,
    ) -> "Answer":
        """Answer *question* from the chunks a search of this tree returns.

        Search the way ``search`` does, filters included, then let the
        language model the settings allow write the answer. Build the
        model on the first question, so a session that only searches
        never builds one. Raise ``LanguageModelError`` when no model is
        set or allowed. Report each step to *on_step*, because a model
        call takes seconds. With *brief*, the model writes the short answer
        alone, which costs a fraction of the output. *turns* overrides
        ``ask_turns`` for this question alone.

        A chat gives a *reading*: the queries the first search runs in
        place of the question, which holds the history of the chat, and
        the chunks to offer beside the results. With its ``only``, the
        answer reads those chunks, with no search, no rerank, and no
        follow-up search. Its ``model`` names the model that writes the
        answer, one of ``models()``.

        Give *on_block* each block of the answer as the model writes it,
        when the backend streams, so a terminal can show it at once.

        A question about the tree itself opens with a table of its parts,
        as ``_contents()`` counts them.
        """
        from ish.application.asking import Fetched, ask

        self.prepare(brief)
        model = chosen_model(
            self._models,
            self._others,
            self._reranker,
            self.settings,
            brief,
            reading.model if reading is not None else "",
            tree=self.path,
        )
        read = self._reader_for_answers()
        # What to show beside the sources, once for all the searches of the answer.
        beside: dict[str | None, None] = {}

        def fetch(
            text: str, kinds: Sequence[str], count: int, *, under: str = under
        ) -> "Fetched":
            matches = self.search(
                text, count, lang=lang, under=under, type=kinds, label=label
            )
            if matches:
                beside[self.beside_results(text, label=label)] = None
            return Fetched(matches, self.left_out([c for c, _ in matches]))

        answer = ask(
            question,
            fetch=fetch,
            type=type,
            read=read,
            prefetch=read.prefetch,
            lookup=self.cited_lines,
            brief=brief,
            contents=lambda typed: self._contents(
                typed, lang=lang, under=under, type=type, label=label
            ),
            **answer_parts(
                self.settings,
                model,
                self._reranker,
                brief,
                glossary=self._glossary,
                kind_of=self.kind_of,
                turns=turns,
                reading=reading,
                on_step=on_step,
                on_block=on_block,
            ),
        )
        return replace(answer, note=joined(answer.note, *beside))

    def cited_lines(self, ref: str) -> tuple[Chunk, str] | None:
        """Return the lines that a citation such as ``docs/a.adoc:40-52`` names.

        Read them from the file, inside this tree or a tree on a server,
        which ``NAME/path`` names. Return None for a citation of another
        form, of a path outside them, of a file that cannot be read, or
        of more than ``MAX_CITED_LINES`` lines.
        """
        match = _CITED.fullmatch(ref.strip())
        if match is None:
            return None
        first = int(match["first"])
        last = int(match["last"] or first)
        if first < 1 or last < first or last - first >= MAX_CITED_LINES:
            return None
        named = Path(match["path"])
        path = (self.path / named).resolve()
        inside = self.path in path.parents
        if not inside or not (path.exists() or self.files.mount_of(path)):
            path = self.files.locate(named)
        if path is None:
            return None
        try:
            raw = self.files.read_bytes(path)
            text = lines_of(decode(raw, self.encodings_of(path)), first, last)
        except (OSError, UnicodeDecodeError):
            return None
        if text is None:
            return None
        last = first + len(split_lines(text)) - 1
        language = self._language_of(path)
        chunk = Chunk(path, text, "lines", language, ref.strip(), first, last)
        return chunk, text

    def _language_of(self, path: Path) -> str:
        """Return the language whose parser reads files of the suffix of *path*."""
        suffix = path.suffix.lower()
        for rules in self._rules_for(path):
            if rules not in self._suffixes:
                self._suffixes[rules] = {
                    each: parser.language
                    for parser in bootstrap.build_parsers(rules)
                    for each in parser.suffixes
                }
            if suffix in self._suffixes[rules]:
                return self._suffixes[rules][suffix]
        return "text"

    @property
    def place(self) -> str:
        """Return the place a chat of this session reads: the path of the tree."""
        return str(self.path)

    def chat_store(self) -> Any:
        """Return the store of the chats of the user, or None when none are kept."""
        return bootstrap.build_chat_store(self.settings)

    def query_for(self, question: str, history: str, stop: Stop | None = None) -> str:
        """Return one search query for *question* of a chat, given its *history*.

        The rerank model writes it, the cheap one, or the model of the
        answer when no rerank model is set. Raise ``LanguageModelError``
        when no model is set or allowed, or when it does not reply. A person
        ends the call through *stop*.
        """
        self.prepare()
        model = self._reranker or self._models[False]
        more = {} if stop is None else {"stop": stop}
        query = model.query(question, history, **more)
        log.info(
            "%s wrote the search query %r for %d tokens",
            model.model_name,
            query.text,
            query.input_tokens,
        )
        return query.text

    def title(self, turn: "Turn") -> str:
        """Return a short title of a chat whose first turn is *turn*, or empty.

        A rerank model of its own writes it, as ``Titles`` says. With no
        rerank model, return empty, and ask no model.
        """
        return self._titles.write(self.settings, self._reranker, turn)

    def prepare(self, brief: bool = False) -> None:
        """Build the language model of an answer, and the rerank model, now.

        A chat calls it before its first question, so a machine that
        allows no model stops before it reads any text. Raise
        ``LanguageModelError`` when no model is set or allowed.
        """
        if brief not in self._models:
            self._models[brief] = bootstrap.build_language_model(
                self.settings, brief=brief, tree=self.path
            )
        if self._reranker is None and not self._built:
            self._reranker = bootstrap.build_reranker(self.settings)
            self._built = True

    def models(self) -> tuple[str, ...]:
        """Return the models a chat may answer with, the one of the settings first.

        Build the models first. Raise ``LanguageModelError`` when no
        model is set or allowed.
        """
        self.prepare()
        return model_names(self._models[False], self._reranker)

    def sources(
        self,
        query: str,
        limit: int | None = None,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        excerpts: int = 0,
        wordbook: Sequence[str] = (),
    ) -> "Sources":
        """Return what a search of *query* finds, with the text of each chunk.

        Search the way ``search`` does, filters included. Read each chunk
        with the reader answers share, and return the meaning of each
        acronym the texts use that the tree spells out. A client with a
        model of its own writes an answer from the result, so no model is
        built here. Return at most *excerpts* excerpts that ``around_names()``
        finds for *query*. *wordbook* is that of ``search()``.
        """
        from ish.application.sources import read_sources

        matches = self.search(
            query,
            limit,
            lang=lang,
            under=under,
            type=type,
            label=label,
            wordbook=wordbook,
        )
        reader = self._reader_for_answers()
        found = read_sources(matches, reader, self._glossary, reader.prefetch)
        if not excerpts:
            return found
        near = self.around_names(
            query, excerpts, lang=lang, under=under, type=type, label=label
        )
        return replace(found, excerpts=tuple(near))

    @_one_listing
    def around_names(
        self,
        query: str,
        count: int,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
    ) -> "list[ChunkText]":
        """Return at most *count* excerpts that hold a name of *query*.

        Read the files that ``grep()`` reads, under the filters of a search. An
        answer goes on without them, so return none when other greps take the time.
        The chunk of an excerpt has the name as its symbol.
        """
        from ish.application.excerpts import SECONDS, choose, names_of
        from ish.application.grep import NoTurn
        from ish.application.ports.chunk_source import ChunkText

        names = names_of(query)
        if not names:
            return []
        used = self.filters_of(query, lang=lang, under=under, type=type, label=label)
        keep = bootstrap.build_result_filter(
            self.settings, used, self._words, self.files, hide=False, root=self.path
        )
        found: list[ChunkText] = []
        try:
            with self._grepping(used.under, used.label, SECONDS) as run:
                for excerpt in choose(names, run):
                    first, last = excerpt.lines[0], excerpt.lines[-1]
                    chunk = Chunk(
                        path=first.path,
                        text=excerpt.text,
                        kind="lines",
                        language=self._language_of(first.path),
                        symbol=excerpt.name,
                        start_line=first.number,
                        end_line=last.number,
                    )
                    if keep is None or keep(chunk):
                        found.append(ChunkText(chunk, 0.0, excerpt.text))
                    if len(found) == count:
                        break
        except NoTurn as exc:
            log.warning("Cannot look for the names of a question: %s", exc)
        return found

    def text_of(self, chunk: Chunk) -> str | None:
        """Return the text of *chunk* as the index parsed it, or None.

        A chunk of a file with no lines, such as a slide, has no lines to
        read. Its parser reads the file again and gives the text.
        """
        return self._reader_for_answers()(chunk)

    def preview(self, chunk: Chunk, sent: str | None = None) -> str:
        """Return the text a front end shows of *chunk*.

        A chunk with a place, such as a slide, has no lines of its file
        to show, so its parser reads the file again. Any other chunk shows
        its lines, read from the file. *sent* is for a server, and a tree
        here does not read it.
        """
        parsed = self.text_of(chunk) if chunk.place is not None else None
        return parsed or load_text(
            chunk, self.encodings_of(chunk.path, chunk), self.files
        )

    def reread(self, chunk: Chunk) -> Reread:
        """Read the lines of *chunk* again, as the index parses its file now.

        *chunk* comes from a kept chat, a file that anyone may write, so
        ``readable()`` decides whether its path may be read, from the
        trees a search here reads and the roots of the sources. Read the
        file through the reader that answers share, so an AsciiDoc section
        shows the rows its includes bring. Say so when the file is gone or
        cannot be read. Give the time the file last changed, so a front end
        can tell that the lines may differ from what an answer read. A file
        of a tree on a server has a stamp that is no time, so give none, and
        ask for no stamp. It can cost a list of the whole tree.
        """
        from ish.interfaces.format import display_path

        found = readable(chunk.path, trees=self._trees(), sources=self.files.roots)
        path = found.path
        shown = display_path(path, self.path, self.files, openable=False)
        if not found.allowed:
            return Reread(None, f"{shown} is outside the tree.")
        language = self._language_of(path)
        try:
            stamp = None if found.mounted else self.files.stamp(path)
            text = self.text_of(replace(chunk, path=path, language=language))
            if text is None:
                # The reader of answers gives no reason, and this read does.
                self.files.read_bytes(path)
                lines = f"{chunk.start_line}-{chunk.end_line}"
                return Reread(None, f"{shown} has no lines {lines} now.")
        except FileNotFoundError:
            return Reread(None, f"{shown} is gone from the tree.")
        except OSError as exc:
            return Reread(None, f"Cannot read {shown}: {exc}")
        changed = None if stamp is None else stamp.mtime_ns / 1e9
        return Reread(text, changed=changed, language=language, path=path)

    def opening(self, chunk: Chunk, sent: str | None = None) -> "Opening":
        """Return where *chunk* opens: its file, at its line or in its own program.

        A chunk of a tree on a server has no file here, because the root
        of the tree stays empty. Its whole file, read from the server at
        the version the index holds, opens from a private copy. A source
        whose original is a web page opens that page, with no copy. When the
        whole file cannot be read, the copy holds the text of the chunk:
        *sent*, the text a front end read already, or else the text the
        reader of answers gives.
        """
        from ish.interfaces.copies import opening

        documents = bootstrap.build_documents(self.settings)
        root = self.files.mount_of(chunk.path)
        if root is None:
            return opening(chunk, remote=False, documents=documents)
        return opening(
            chunk,
            remote=True,
            documents=documents,
            text=lambda: sent or self.text_of(chunk),
            whole=lambda: read_whole(
                chunk.path, self.encodings_of(chunk.path, chunk), self.files
            ),
            origin=self.files.url_of(root),
            page=self.page_of(chunk),
        )

    def whole(self, chunk: Chunk) -> Whole:
        """Return the whole text of the file of *chunk*, as ``opening()`` reads it.

        Read through ``files``, so a file of a tree on a server comes from
        the server at the version the index holds, and a file over
        ``MAX_WHOLE_BYTES`` or in no encoding that ish reads gives the
        reason. A document that is not text gives no text.
        """
        from ish.interfaces.format import display_path

        name = display_path(chunk.path, self.path, self.files, openable=False)
        if chunk.is_document(bootstrap.build_documents(self.settings)):
            return Whole(None, f"{name} is a document that is not text.", document=True)
        return read_whole(
            chunk.path,
            self.encodings_of(chunk.path, chunk),
            self.files,
            shown=str(name),
        )

    @_one_listing
    def whole_file(self, name: str) -> Whole:
        """Return the whole text of the file that *name* gives, if the index holds it.

        *name* is the path of a file as the ``sources`` tool gives it: from
        the tree, or from the name of a source. Give only a file that holds
        a chunk of an index a search of the tree reads, and that lies in a
        tree that the search reads once each link is followed, so a name
        reaches no other file. Refuse a document that is not text, such as a Word
        file, which opens as the text of its chunk. Read the file as
        ``read_whole()`` does, and name it as the caller gave it. A session
        of a server over HTTP also asks the gate of what it serves, so a
        file out of the served trees, or behind a link out of them, is no
        file that the index holds.
        """
        self._fill()
        held = set(self._use_case.chunk_paths())
        path = held_file(
            name, base=self.path, files=self.files, held=held, trees=self._trees()
        )
        if path is not None and self._served is not None and not self._served(path):
            path = None
        if path is None:
            return Whole(None, f"The index holds no file {name}.", unheld=True)
        documents = bootstrap.build_documents(self.settings)
        whole = Chunk(path, "", "file", self._language_of(path), None, 1, 1)
        if whole.is_document(documents):
            return Whole(None, f"{name} is a document that is not text.")
        found = read_whole(path, self.encodings_of(path), self.files, shown=name)
        if found.text is None:
            return found
        return replace(found, credit=self.credit_of(path), page=self.page_of(whole))

    @_one_listing
    def grep(
        self,
        text: str,
        *,
        case: bool = False,
        word: bool = False,
        under: str = "",
        label: Sequence[str] = (),
        limit: int | None = None,
        context: int = 0,
    ) -> "Grepped":
        """Return the lines that hold the literal *text*, from two sets of files.

        They are the files that an index holds which a search of the tree reads, and
        the files that a grepable entry keeps out of such an index. The first set has
        each file with no chunk too, such as a module of constants. *under* and
        *label* narrow both, as they narrow a search. With the gate of a server over
        HTTP, read and count only a file that it passes. Raise ``ValueError`` for a
        text or a count that ``Asked`` refuses.

        Read a file of a tree on a server at the version that its index holds, or at
        the version of a listing for a grepable file. Wait for a turn when other
        greps run, and raise ``ValueError`` when none comes in time.
        """
        from ish.application import grep

        asked = grep.Asked(text, case, word, limit or grep.LINES, context)
        with self._grepping(under, label, grep.SECONDS) as run:
            return run(asked)

    def warm_grep(self, pause: Callable[[float], bool]) -> int:
        """Get the files of servers that a grep reads, and return how many are kept.

        The first grep then asks no server for them. Get them in parts. *pause* waits
        the seconds that it gets between two parts, so that a grep of a user has its
        turn, and returns True to stop. Tell the daemon of no use.
        """
        from ish.application import grep

        for _ in range(grep.WARM_ROUNDS):
            wait = self._fetch_for_a_grep(grep.SECONDS)
            if wait is None or pause(wait):
                break
        else:
            log.warning(
                "Not every file of the other servers came before the first grep. A "
                "grep gets the files that are missing."
            )
        return 0 if self._greps is None else self._greps.kept.count

    @_one_listing
    def _fetch_for_a_grep(self, seconds: float) -> float | None:
        """Get files of servers for *seconds*.

        Return how long to wait before the next part, or None when no part can follow.
        """
        from ish.application import grep

        until = time.monotonic() + seconds
        try:
            with self._files_of_a_grep("", (), seconds, until) as found:
                if found.reader.fetch(found.wanted, until=until):
                    return grep.WARM_PAUSE
                return grep.WARM_LISTING_PAUSE if found.unlisted else None
        except grep.NoTurn:
            return grep.WARM_PAUSE

    @contextmanager
    def _grepping(
        self, under: str, label: Sequence[str], seconds: float
    ) -> "Iterator[Callable[..., Grepped]]":
        """Give what runs one grep after another, all of them within *seconds*.

        It takes what to look for, and whether to read the files of the index or the
        grepable ones. Without that, it reads both. Raise ``NoTurn`` as
        ``_files_of_a_grep()`` does.
        """
        until = time.monotonic() + seconds
        with self._files_of_a_grep(under, label, seconds, until) as found:

            def run(asked: "Asked", indexed: bool | None = None) -> "Grepped":
                files = [
                    file
                    for file in found.wanted
                    if indexed is None or (file.path in found.held) == indexed
                ]
                return found.reader.run(
                    files,
                    asked,
                    until=until,
                    unlisted=found.unlisted,
                    closed=found.closed,
                    directories=found.directories,
                )

            yield run
        self.used()

    @contextmanager
    def _files_of_a_grep(
        self, under: str, label: Sequence[str], seconds: float, until: float
    ) -> "Iterator[_ToGrep]":
        """Give the files of a grep that ends at the time *until*, and its reader.

        Find the files once, and wait for the listing of a source at most half of
        *seconds*. Hold a turn until the caller is done. Raise ``NoTurn`` when other
        greps run and no turn comes in time.
        """
        from ish.application import grep

        self._fill()
        if self._greps is None:
            self._greps = grep.Common()
        greps = self._greps
        with greps.turn(until):
            sources, listing = greps.files(self._files_to_grep)
            held = self._use_case.indexed_paths()
            passes, narrowed = self._to_grep(under, label)
            parts, unlisted, closed, directories = self._parts_to_grep(
                greps,
                listing,
                narrowed.under,
                min(until, time.monotonic() + seconds / 2),
            )
            mount_of = self.files.mount_of
            on_servers = [p.tree for p in parts if mount_of(p.tree) is not None]
            wanted = grep.candidates(
                held,
                parts,
                stamps=bootstrap.indexed_versions(self._given, on_servers),
                mounted=lambda path: mount_of(path) is not None,
                passes=passes,
            )
            reader = grep.Grep(self.files, greps.kept, sources=sources)
            yield _ToGrep(
                reader, wanted, frozenset(held), unlisted, closed, directories
            )

    def _files_to_grep(self) -> Files:
        """Return files that a grep reads or lists the sources through."""
        return bootstrap.build_files(index_settings(self._given, None))

    def _to_grep(
        self, under: str, label: Sequence[str]
    ) -> tuple[Callable[[Path], bool], Filters]:
        """Return the test of a file for a grep, and the filters that it applies."""
        used = self.filters_of(under=under, label=label)
        narrowed = Filters(under=used.under, label=used.label)
        keep = bootstrap.build_result_filter(
            self.settings, narrowed, self._words, self.files, hide=False, root=self.path
        )
        return self._in_reach(file_test(keep)), narrowed

    def _parts_to_grep(
        self, greps: "Common", listing: Files, under: str, until: float
    ) -> "tuple[list[Part], int, int, int]":
        """Return the trees of a grep, and what gives no file to it.

        That is the count of sources with no listing, of closed trees, and of
        directories that nobody can list.

        Judge the files of each tree by the settings of its index. List a tree on a
        server through *listing* before the time *until*, and walk a tree on the disk
        in each call. Do neither for a tree that *under* does not reach.

        A closed tree has an index that this ish cannot read. It still owns its
        files, so the walk of a tree around it takes none that its config leaves out.
        For the same reason, a directory counts for its innermost tree alone.
        """
        from ish.application.grep import Part

        unread = _trees_of(self._unread)
        trees = [self.path] if self._given.no_cache else self._trees_of_texts()
        shown = bootstrap.shown_by(self.files, self.path)

        def reached(tree: Path) -> bool:
            if tree == self.path or tree in self.path.parents:
                return True
            places = [place for place in self.files.places if tree in place.parents]
            return under_reaches(under, map(shown, (tree, *places)))

        served = self._served

        def counts(place: Path) -> bool:
            return reached(place) and (served is None or served(place))

        def owner(place: Path) -> Path:
            around = [t for t in trees if t == place or t in place.parents]
            return max(around, key=lambda tree: len(tree.parts))

        closed = [Part(tree) for tree in trees if tree in unread]
        rules = {tree: self._rules_of(tree) for tree in trees if tree not in unread}
        roots = {
            tree: self.path if tree in self.path.parents else tree for tree in rules
        }
        naming = {
            t: given for t, given in rules.items() if given.grepable and reached(t)
        }

        def listed(tree: Path) -> dict[Path, FileStamp]:
            # Another session can read another part of the tree from this listing.
            scan = self._scan_for_a_grep(rules[tree], tree, tree, listing)
            return scan.stamps(scan.grepable_files(tree))

        on_servers = {
            (tree, given): partial(listed, tree)
            for tree, given in naming.items()
            if listing.mount_of(tree) is not None
        }
        found = greps.listings.of(on_servers, until)
        grepable: dict[Path, Mapping[Path, FileStamp | None]] = {}
        directories = 0
        for tree, given in naming.items():
            if (tree, given) in on_servers:
                grepable[tree] = found.get((tree, given), {})
                continue
            scan = self._scan_for_a_grep(given, tree, roots[tree], self.files)
            grepable[tree] = dict.fromkeys(scan.grepable_files(roots[tree]))
            directories += sum(owner(d) == tree and counts(d) for d in scan.unlisted)
        parts = [
            Part(
                tree,
                tuple(dict.fromkeys((*given.encodings, *self.settings.encodings))),
                bootstrap.document_suffixes(given),
                grepable.get(tree, {}),
            )
            for tree, given in rules.items()
        ]
        shut = sum(counts(part.tree) for part in closed)
        return [*parts, *closed], len(on_servers) - len(found), shut, directories

    @staticmethod
    def _scan_for_a_grep(rules: Settings, tree: Path, root: Path, files: Files) -> Scan:
        """Return the scan that finds the grepable files of *tree* below *root*."""
        return bootstrap.build_scan(rules, root, files=files, tree=tree, parses=False)

    def _in_reach(self, narrowed: FileTest | None) -> Callable[[Path], bool]:
        """Return the test of a file that a grep may read.

        The file must lie in a tree that a search reads, both by its path and once
        each link is followed. It must pass *narrowed*, the filters of the call, and
        the gate of a server over HTTP.
        """
        trees = self._trees()
        named = [tree for tree in trees if self.files.virtual(tree)]
        on_disk = Served([tree for tree in trees if tree not in named], Files())
        holders = Holders(trees)
        served = self._served

        def passes(path: Path) -> bool:
            if holders.of(path) is None:
                return False
            if narrowed is not None and not narrowed(path):
                return False
            if self.files.mount_of(path) is None and not on_disk(path):
                return False
            return served is None or served(path)

        return passes

    def _trees(self) -> list[Path]:
        """Return each tree whose files a name from outside may read.

        A kept chat and a client of a server name a file. Each reads the
        tree of the session, and the tree of each index a search reads.
        """
        if self._given.no_cache:
            return [self.path]
        return [self.path, *self._indexes()]

    def excerpt(
        self, chunk: Chunk, query: str = "", wordbook: Sequence[str] = ()
    ) -> tuple[str | None, bool]:
        """Return the text of a result, and whether it is the part that matched.

        Read the chunk as the index parsed it, so an AsciiDoc section shows
        the rows its includes bring and not the directives. Give the window
        nearest *query* when the chunk has windows, because the first lines
        of a long section are seldom the ones that matched. *query* and
        *wordbook* are those of the search, whose words can name the window.
        Return None for a chunk whose file cannot be read.
        """
        text = self._reader_for_answers()(chunk)
        if text is None:
            return None, False
        words, _typed = parse_query(query)
        words = self._book(words, wordbook).widened(words) or words
        part = self._use_case.passage(replace(chunk, text=text), words)
        return (part, True) if part is not None else (text, False)

    def excerpts(
        self, chunks: Sequence[Chunk], query: str = "", wordbook: Sequence[str] = ()
    ) -> list[tuple[str | None, bool]]:
        """Return the excerpt of each of *chunks*, as ``excerpt`` gives it.

        Name the chunks to the reader first, so a tree on a server sends
        their files together and not one fetch for each result.
        """
        self._reader_for_answers().prefetch(chunks)
        return [self.excerpt(chunk, query, wordbook) for chunk in chunks]

    def _reader_for_answers(self) -> Reader:
        """Return the reader answers share, and build it on the first call.

        The reader parses each file again, so the text a model reads is
        the text the index embedded. One reader serves every question, so
        a file parsed for one is parsed for the next.
        """
        if self._reader is None:
            self._reader = bootstrap.build_reader(
                self.settings,
                self.files,
                self._includes_of,
                lambda chunk: self._rules_for(chunk.path, chunk),
            )
        return self._reader

    def _includes_of(self, path: Path) -> Within:
        """Return what the includes of *path* may read, when its text is read.

        With the gate of a server over HTTP, that is what the server
        serves. Otherwise it is the tree of the index that *path* is in,
        which ``stored.text_tree()`` picks, and the sources.
        """
        if self._served is not None:
            return self._served.within
        tree = self._text_tree_of(path)
        bounds = self._bounds.get(tree)
        if bounds is None:
            # The reader keeps its parsers by this object, so two threads
            # that ask at once get the same one.
            bounds = self._bounds.setdefault(tree, includes_within([tree], self.files))
        return bounds

    def _text_tree_of(self, path: Path) -> Path:
        """Return the tree of the index that *path* is in, or this path for none."""
        return stored.text_tree(self._trees_of_texts(), path, self.path)

    def _trees_of_texts(self) -> list[Path]:
        """Return the tree of each index that a search takes a chunk from."""
        with self._listing_trees:
            if self._text_trees is None:
                self._text_trees = (
                    []
                    if self._given.no_cache
                    else stored.text_trees(
                        self._entries(),
                        self.path,
                        self.identity,
                        self.files,
                        federate=self._given.federate,
                        takes=self._takes,
                    )
                )
            return self._text_trees

    def warm_reader_plan(self) -> list[Chunk]:
        """Return every chunk of each file the index holds, up to ``ask_files``.

        Build the reader answers share as well, so a thread can call
        ``warm_reader`` with the plan while questions arrive on another.
        """
        self._reader_for_answers()
        by_file: dict[Path, list[Chunk]] = {}
        for chunk in self._use_case.all_chunks():
            by_file.setdefault(chunk.path, []).append(chunk)
        files = list(by_file.values())[: max(0, self.settings.ask_files)]
        return [chunk for chunks in files for chunk in chunks]

    def warm_reader(self, plan: Sequence[Chunk] | None = None) -> int:
        """Parse the files of this tree for answers, and return how many.

        Read each chunk of *plan*, or of ``warm_reader_plan()``, through the
        reader every answer shares, so the first questions find their
        files parsed, and add what each defines to the glossary of the
        session. A file parses once, and its other chunks come from the
        cache. Read when no question reads, so a question does not wait
        for the warm-up. Read what is stored, and refresh nothing.
        """
        chunks = self.warm_reader_plan() if plan is None else plan
        read = self._reader_for_answers().idle
        # A server of a tree can take seconds for each request. Name the
        # files in their order, so each request fetches a batch of them.
        self.files.prepare(list(dict.fromkeys(chunk.path for chunk in chunks)))
        for chunk in chunks:
            self._glossary.add(chunk, read(chunk))
        return len({chunk.path for chunk in chunks})

    def glossary_size(self) -> int:
        """Return how many acronyms the glossary of this session defines."""
        return len(self._glossary)

    def kind_of(self, chunk: Chunk) -> str:
        """Return what *chunk* holds: code, doc, test, or config.

        Read the type the way the ``type:`` filter does, with the
        ``type_patterns`` of this tree.
        """
        return self._words.categorize(chunk)

    def credit_of(self, path: Path) -> str:
        """Return the credit that a text of *path* asks for, or "" for none.

        ``Files.credit_of()`` decides it, from the ``source_credit`` option
        and then from the source. The first question about a source of a
        package imports that package, unless a read did.
        """
        return self.files.credit_of(path)

    def page_of(self, chunk: Chunk) -> str:
        """Return the address of the web page that is the original of *chunk*, or "".

        ``Files.web_original()`` decides whether it is a page, and ``link()``
        gives the address. A file of the disk is its own original, so it needs
        no link. Work out the address before the question to a source of a
        package, which can import that package. With no address, the question
        is needless.
        """
        if self.files.mount_of(chunk.path) is None:
            return ""
        page = web_address(self.link(chunk))
        return page if page and self.files.web_original(chunk.path) else ""

    def link(self, chunk: Chunk) -> str:
        """Return a URL that opens *chunk* at its location.

        Link to ``link_base`` when it is set, with the path taken from
        this tree, and to the file on disk when it is not.
        """
        if self._links is None:
            self._links = bootstrap.build_link_resolver(self.settings, self.path)
        return self._links.link(chunk)

    def chunks(
        self,
        query: str = "",
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
    ) -> list[Chunk]:
        """Return every indexed chunk the filters allow, unranked.

        Read filter words out of *query* the way `search()` does, so a
        query line with no words left lists what it allows.
        """
        keep = bootstrap.build_result_filter(
            self.settings,
            self.filters_of(query, lang=lang, under=under, type=type, label=label),
            self._words,
            self.files,
            root=self.path,
        )
        self._fill()
        chunks = self._use_case.all_chunks(keep)
        self.used()
        return chunks

    def scan(
        self,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
    ) -> list[Chunk]:
        """Return every chunk the parsers find on disk right now, unranked.

        Read the tree rather than the index, so the answer needs no
        embedding backend and shows the files as they are. It writes no
        index, so it takes every option of the caller. Read a tree
        on a server as it is stored, because only a refresh asks the
        server. With the gate of a server over HTTP, give only a chunk
        of a path it passes: a link to a file can point out of the tree.
        """
        if self._on_a_server:
            return self.chunks(lang=lang, under=under, type=type, label=label)
        given = self._given
        served = self._served
        files = self.scan_files
        keep = bootstrap.build_result_filter(
            given,
            self.filters_of(lang=lang, under=under, type=type, label=label),
            bootstrap.build_vocabulary(given),
            files,
            root=self.path,
        )
        found = bootstrap.build_scan(
            given,
            self.path,
            identity=self.identity,
            files=None if served is None else files,
            within=includes_within([self._text_tree_of(self.path)], files)
            if served is None
            else served.within,
        ).run(self.path, wanted=file_test(keep))
        return [
            chunk
            for chunk in found
            if (keep is None or keep(chunk)) and (served is None or served(chunk.path))
        ]

    # ------------------------------------------------------------------
    # Completing
    # ------------------------------------------------------------------

    def complete(self, text: str) -> str:
        """Return *text* with its last filter word finished, or unchanged.

        Grow the word the way a shell does: one answer finishes it and
        adds a space, several grow it as far as they agree. A word that
        fits nothing is left alone, so the key is never destructive.
        """
        return completion.complete(
            text, self.settings, self.path, self._served, self._labels_given
        )

    def candidates(self, text: str) -> list[str]:
        """Return what the last word of *text* could still become.

        Empty when one answer fits or none does. A picker shows these
        beside the query when a completion could not choose.
        """
        return completion.candidates(
            text, self.settings, self.path, self._served, self._labels_given
        )

    def values(self, key: str) -> list[str]:
        """Return every value that the filter *key*, such as ``lang:``, takes.

        The folders of ``under:`` come from the disk, so do not call this where
        a person waits for a key.
        """
        return completion.values(
            key, self.settings, self.path, self._served, self._labels_given
        )

    def _labels_given(self) -> frozenset[str]:
        """Return each label that a source of this session gives to an indexed file.

        Ask the open sources, so a key costs no new one.
        """
        return bootstrap.given_labels(self._given, self.files)

    @_one_listing
    def status(self) -> dict[str, object]:
        """Report what is indexed for this tree.

        Count the chunks by language and by kind, so a caller can see
        what a search can reach without listing all of it.

        Read only. A status call that brought the index up to date
        first held the caller for as long as the index run took, and
        reported nothing while it ran. Call ``index()`` for fresh
        numbers.

        Report the tree itself. A tree with no index counts no chunk and
        no file, carries the text of ``no_index()`` in ``missing``, and
        names what the sources beside it hold in ``beside``.
        """
        missing = self.no_index()
        chunks = self._use_case.all_chunks()
        beside: dict[str, int] = {}
        if missing is not None:
            # A source beside the tree is not its index. Name what it
            # holds apart, and count nothing for the tree.
            if chunks:
                beside = {
                    "chunks": len(chunks),
                    "files": len({chunk.path for chunk in chunks}),
                }
            chunks = []
        sort_into = self._words.categorize
        languages: dict[str, int] = {}
        kinds: dict[str, int] = {}
        for chunk in chunks:
            languages[chunk.language] = languages.get(chunk.language, 0) + 1
            kind = sort_into(chunk)
            kinds[kind] = kinds.get(kind, 0) + 1
        with_chunks = {chunk.path for chunk in chunks}
        # A file read and found to hold nothing looks indexed and is
        # not searchable. Count it, so the gap has a name.
        read = set(self._use_case.indexed_paths()) if missing is None else set()
        return {
            "path": self.path,
            "chunks": len(chunks),
            "files": len(with_chunks),
            "empty_files": len(read - with_chunks),
            "indexes": self._indexes(),
            "languages": dict(sorted(languages.items())),
            "types": dict(sorted(kinds.items())),
            # The files the index leaves out for a model to grep. No
            # search returns them, so the status is where they show.
            "grepable": [
                {"path": entry.path, "holds": entry.holds}
                for entry in parse_grepable(self.settings.grepable)
            ],
            # The text of a tree with no index, which a caller shows as it is.
            "missing": missing,
            # What the indexed sources beside a tree with no index hold.
            "beside": beside,
        }

    def entries(self, kind: str) -> list[dict[str, object]]:
        """Return each source, label, or type the index holds, and start no refresh."""
        return self._counted((kind,))[kind]

    @_one_listing
    def about(
        self, query: str = "", **narrowing: Any
    ) -> "tuple[About, dict[str, list[dict[str, object]]]]":
        """Return what ``described()`` does, and each listing of its counts.

        *query* is the *line* of ``described()``. The listings are those of
        ``LISTINGS`` by their name, and with a name they count that part alone. List
        the chunks once for all of them. Start no refresh, fill no index in memory,
        and count no use of the index, as ``entries()`` does not.
        """
        docs = self._docs()
        about, chunks = self._described(docs, query, fill=False, **narrowing)
        about = self._with_age(about, chunks)
        narrowed = bool(parse_query(query)[1]) or any(narrowing.values())
        listed = self._listed(LISTINGS, chunks, docs, narrowed=narrowed)
        if about.name:
            below = {part.name for part in about.held.sources}
            listed["sources"] = [e for e in listed["sources"] if e["name"] in below]
        return about, listed

    @_one_listing
    def described(self, line: str = "", **narrowing: Any) -> "About":
        """Return what the owners say of this tree, or of the part that *line* names.

        *line* is what a person types after ``/about``: a name, filter words, both,
        or neither. A filter word wins over one of *narrowing*, as in a search.
        Raise ``NoSuchPart`` for an unknown name, with the names there are.
        """
        told = self._described(self._docs(), line, fill=True, **narrowing)
        return self._with_age(*told)

    def _with_age(self, about: "About", chunks: Sequence[Chunk]) -> "About":
        """Return *about* with the age of the indexes that give its *chunks*.

        For the whole tree, take each index that a read takes, also one that holds no
        chunk.
        """
        trees = self.trees_in_use()
        if about.name or about.held.narrowed:
            # Compare the paths as text. A large part holds ten thousand of them.
            paths = {f"{chunk.path}{os.sep}" for chunk in chunks}
            tops = {tree: os.path.join(tree, "") for tree in trees}
            trees = [t for t in trees if any(p.startswith(tops[t]) for p in paths)]
        checks = self._checks_of(trees)
        if not checks:
            return about
        return replace(about, checked=last_check(checks.values(), time.time()))

    def listing(
        self,
        kind: str,
        query: str = "",
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
    ) -> list[dict[str, object]]:
        """Return each source, label, or type, with the chunks it holds.

        *kind* is one of ``LISTINGS``. Count what the index holds,
        narrowed by the filters as a search is. Name
        each source, label, and type the configuration gives, also one
        that holds no chunk, so a rule that matches nothing shows. A
        listing that a filter narrows leaves out each one with no chunk,
        because the filter left it out. Raise ``ValueError`` for another
        kind.
        """
        narrowing = {"lang": lang, "under": under, "type": type, "label": label}
        return self._counted((kind,), query, fill=True, **narrowing)[kind]

    def _counted(
        self,
        kinds: Sequence[str],
        query: str = "",
        *,
        fill: bool = False,
        **narrowing: Any,
    ) -> dict[str, list[dict[str, object]]]:
        """Return what ``listing()`` does, for each of *kinds* by its name.

        Only with *fill*, fill an index in memory, and tell the daemon of the use.
        """
        for kind in kinds:
            if kind not in LISTINGS:
                raise ValueError(
                    f"Cannot list {kind!r}. Choose one of: {', '.join(LISTINGS)}."
                )
        chunks = self._to_count(self.filters_of(query, **narrowing), fill=fill)
        narrowed = bool(query) or any(narrowing.values())
        return self._listed(kinds, chunks, None, narrowed=narrowed)

    def _listed(
        self,
        kinds: Sequence[str],
        chunks: Sequence[Chunk],
        docs: "Docs | None",
        *,
        narrowed: bool,
    ) -> dict[str, list[dict[str, object]]]:
        """Return each listing of *kinds* over *chunks*, with what *docs* say.

        Make *docs* only for the sources, because a listing of the types needs no
        code of a doc. With *narrowed*, leave out each entry with no chunk.
        """
        # The name and the labels are those of a file, so ask once for each file.
        held = Counter(chunk.path for chunk in chunks)
        listed: dict[str, list[dict[str, object]]] = {}
        for kind in kinds:
            if kind == "sources":
                entries = self._sources_listed(held, docs or self._docs())
            elif kind == "labels":
                entries = self._labels_listed(held)
            else:
                entries = self._types_listed(chunks)
            if narrowed:
                entries = [entry for entry in entries if entry["chunks"]]
            listed[kind] = entries
        return listed

    def _docs(self) -> "Docs":
        """Return what reads the doc of each part of this tree, for one call."""
        from ish.application.about import Docs

        return Docs(
            self.path,
            self.files,
            sources=[tree.name for tree in bootstrap.named_sources(self.settings)],
            place=self.files.name_of(self.path) or "",
            encodings=self.settings.encodings,
            within=None if self._served is None else self._served.within,
        )

    def _to_count(self, filters: Filters, *, fill: bool) -> list[Chunk]:
        """Return each chunk that *filters* allow, for a count of what the tree holds.

        A count holds the hidden types too. *fill* is that of ``_counted()``.
        """
        keep = bootstrap.build_result_filter(
            self.settings,
            filters,
            self._words,
            self.files,
            root=self.path,
            hide=False,
        )
        if fill:
            self._fill()
        chunks = self._use_case.all_chunks(keep)
        if fill:
            self.used()
        return chunks

    def _contents(self, typed: str, **narrowing: Any) -> "Contents":
        """Return what this tree holds, for a question about all of it.

        *typed* holds the filters that a person wrote in the question.
        """
        # The words of the question name no part.
        line = parse_query(typed)[1].words()
        return self.described(line, **narrowing).for_answer()

    def _described(
        self, docs: "Docs", line: str, *, fill: bool, **narrowing: Any
    ) -> "tuple[About, list[Chunk]]":
        """Return what *docs* and the index say for *line*, and the chunks of it.

        *fill* is that of ``_counted()``.
        """
        from ish.application.about import describe, no_part, part_name

        wanted = part_name(parse_query(line)[0])
        filters = self.filters_of(line, **narrowing)
        chunks = self._to_count(filters, fill=fill)
        counts = Counter(chunk.path for chunk in chunks)
        if not wanted:
            held = self._with_types(self._counts_of(docs, filters, counts), chunks)
            return describe(held, docs), chunks

        @cache
        def every() -> Mapping[Path, int]:
            """Count the chunks of each file, those that the filters leave out too."""
            if not filters:
                return counts
            return Counter(c.path for c in self._to_count(Filters(), fill=False))

        part = self._part(docs, wanted, counts, every)
        if not part:
            whole = self._counts_of(docs, Filters(), every())
            raise no_part(wanted, describe(whole, docs))
        inside = self._inside(docs, part, counts)
        chunks = [chunk for chunk in chunks if chunk.path in inside]
        held = self._counts_of(docs, filters, inside, part)
        return describe(self._with_types(held, chunks), docs, name=part), chunks

    def _with_types(self, held: "Contents", chunks: Sequence[Chunk]) -> "Contents":
        """Return *held*, or the types of its *chunks* when it names no part.

        A row of other files alone says nothing. A client of a server counts so too.
        """
        if held.sources or held.folders:
            return held
        return replace(held, other=0, types=tuple(self._types_of(chunks).items()))

    def _part(
        self,
        docs: "Docs",
        wanted: str,
        counts: Mapping[Path, int],
        every: Callable[[], Mapping[Path, int]],
    ) -> str:
        """Return the part that a person calls *wanted*, or "" for none.

        A part is a source, a group of sources, a folder that holds a file of the
        index, or what has a doc. In a source, a name is first that of a folder of
        the source, as a table shows it. With a slash at the end, it is first that
        of a folder of this tree, where a source has the name too.

        *counts* gives the files that pass the filters, and *every* all of them. Try
        a name in both before the next one, so a filter never changes what it names.
        """
        from ish.application.about import can_name

        if not can_name(wanted):
            return ""
        plain = wanted.rstrip("/")
        names = [f"{docs.place}/{plain}", plain] if docs.place else [plain]
        if wanted.endswith("/") and not docs.place and docs.shares(wanted):
            names.insert(0, wanted)
        for name in names:
            if (
                docs.names_sources(name)
                or docs(name)
                or self._inside(docs, name, counts)
                or self._inside(docs, name, every())
            ):
                return name
        return ""

    def _inside(
        self, docs: "Docs", part: str, counts: Mapping[Path, int]
    ) -> dict[Path, int]:
        """Return *counts* of the files in the directory or in a source of *part*."""
        top = docs.where(part)
        return {
            path: count
            for path, count in counts.items()
            if (path != top and path.is_relative_to(top))
            or docs.holder_of(path).startswith(f"{part}/")
        }

    def _counts_of(
        self,
        docs: "Docs",
        filters: Filters,
        counts: Mapping[Path, int],
        part: str = "",
    ) -> "Contents":
        """Return *counts*, the chunks of each file that *filters* pass, by part.

        Count each chunk in one part: in the source that names its file, or
        else in its folder at the top of this tree. In a source, the parts
        are the folders below this path, and the sentence is that of the source.
        Name a source with no chunk too, as ``listing()`` does, but not when a
        filter or this path leaves it out. With *part*, count for that part as if
        a person had opened it.
        """
        from ish.application.overview import Contents, Part, folders_of

        place = part or docs.place
        top = docs.where(place)
        opened = docs.source_of(place)
        in_sources: Counter[str] = Counter()
        in_tree: dict[Path, int] = {}
        for path, count in counts.items():
            source = docs.holder_of(path)
            if source and source != opened:
                in_sources[source] += count
            else:
                in_tree[path] = count
        root = f"/{place.rstrip('/')}" if place else ""
        folders, other = folders_of(in_tree, top, root)
        whole = self._given.federate and not filters and not self._on_a_server

        def is_read(name: str) -> bool:
            held = self.files.root_of(name)
            below = held is not None and held.is_relative_to(top)
            if part and (name == opened or not (below or name.startswith(f"{part}/"))):
                return False
            return whole and self._can_read(name)

        abouts = parse_texts(self.settings.source_about)
        if opened:
            about = abouts.get(opened, "") if part in ("", opened) else ""
        else:
            # A folder of names is no part of the tree that has the sentence.
            no_tree = part or self.files.virtual(self.path)
            about = "" if no_tree else self.settings.about
        return Contents(
            about=about,
            sources=tuple(
                Part(
                    tree.name,
                    in_sources[tree.name],
                    abouts.get(tree.name, ""),
                    tuple(tree.labels),
                    f"/{tree.name}",
                )
                for tree in bootstrap.named_sources(self.settings)
                if in_sources[tree.name] or is_read(tree.name)
            ),
            folders=folders,
            other=other,
            root=root,
            under=filters.under,
            narrowed=bool(filters),
            path_of=bootstrap.shown_by(self.files, self.path),
        )

    def _can_read(self, name: str) -> bool:
        """Return True when a search of this path reads the source *name*, once indexed.

        A count of 0 then says that the source holds nothing yet. A search inside
        a source reads that part of it alone. A directory on the disk can also be
        in the index of a tree above it, and a search of another path in that tree
        leaves it out. A count of 0 says nothing of such a source.
        """
        root = self.files.root_of(name)
        if root is None or self.path.is_relative_to(root):
            return False
        if root.is_relative_to(self.path):
            return True
        if self._given.no_cache:
            return False
        entries = self._entries()
        return (
            self.files.mount_of(root) is not None
            or any(entry.tree == root for entry in entries)
            or self._above(entries, root) is None
        )

    def _sources_listed(
        self, held: Mapping[Path, int], docs: "Docs"
    ) -> list[dict[str, object]]:
        """Return each source of the configuration, with the chunks it holds.

        *held* counts the chunks of each file. The summary of a doc of *docs* takes
        the place of the sentence of the configuration.
        """
        from ish.application.about import summary_of

        chunks: Counter[str] = Counter()
        for path, count in held.items():
            chunks[docs.holder_of(path)] += count
        abouts = parse_texts(self.settings.source_about)
        found: list[dict[str, object]] = []
        for tree in bootstrap.named_sources(self.settings):
            entry: dict[str, object] = {
                "name": tree.name,
                "about": summary_of(docs(tree.name).text) or abouts.get(tree.name, ""),
                "server": tree.kind if tree.url else "disk",
                # A URL can hold a password, and a model reads the entry.
                "where": shown_url(tree.url) if tree.url else tree.path,
                "revision": tree.revision,
                "labels": list(tree.labels),
                "chunks": chunks[tree.name],
            }
            root = self.files.root_of(tree.name)
            credit = "" if root is None else self.credit_of(root)
            if credit:
                entry["credit"] = credit
            found.append(entry)
        return found

    def _labels_listed(self, held: Mapping[Path, int]) -> list[dict[str, object]]:
        """Return each label, with the chunks that hold it, sorted by name.

        *held* counts the chunks of each file. A label of the configuration shows
        with no chunk too. A label that a source alone gives shows only for a file of
        *held*, as in ``bootstrap.given_labels()``.
        """
        labels_of = bootstrap.build_labels(self.settings, self.files)
        counts = dict.fromkeys(completion.labels(self.settings), 0)
        for path, count in held.items():
            for found in labels_of(path):
                counts[found] = counts.get(found, 0) + count
        return [{"name": name, "chunks": counts[name]} for name in sorted(counts)]

    def _types_listed(self, chunks: Sequence[Chunk]) -> list[dict[str, object]]:
        """Return each type, built-in ones first, with the chunks it holds."""
        counts = self._types_of(chunks)
        return [{"name": name, "chunks": count} for name, count in counts.items()]

    def _types_of(self, chunks: Sequence[Chunk]) -> dict[str, int]:
        """Return how many of *chunks* each type holds, the built-in types first."""
        counts = dict.fromkeys(completion.types(self.settings), 0)
        for chunk in chunks:
            kind = self._words.categorize(chunk)
            counts[kind] = counts.get(kind, 0) + 1
        return counts

    def _indexes(self) -> list[Path]:
        """Return the tree of each index a search here reads.

        Name each tree on a server that the search reads beside its own,
        as the search itself decides.
        """
        known = self._entries()
        found = {
            entry.tree for entry in stored.indexes_for(known, self.path, self.identity)
        }
        found.update(
            stored.sources_beside(
                known, self.path, self.files, federate=self._given.federate
            )
        )
        return sorted(found)

    def __repr__(self) -> str:
        return f"Ish({str(self.path)!r})"

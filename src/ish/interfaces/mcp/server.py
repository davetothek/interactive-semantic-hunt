"""Expose ish over the Model Context Protocol.

This interface is long-lived, which is what makes it fast: the embedding
backend and the persistent index are opened once and reused by every
call, so a query costs a search rather than a startup.

A host keeps its server for as long as it runs, often for days. After
``mcp_idle_seconds`` with no call, the server closes its indexes and
stops its watches, and the next call opens them again.

The server refreshes each tree it is asked about on a thread of its
own, unless ``ish-daemon`` keeps the tree current. Then it reads what
that process writes, and passes a request for a refresh on to it.
"""

import gc
import json
import logging
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Any

from ish import bootstrap
from ish.application import named_servers
from ish.application.answer import Answer
from ish.application.categories import TYPES
from ish.application.chat import NothingToRead
from ish.application.files import Files
from ish.application.freshness import last_check
from ish.application.grepable import listing, parse_grepable
from ish.application.ports.chunk_source import MAX_QUERY_CHARS
from ish.application.ports.vector_store import StoreTooOld, StoreUnreadable
from ish.application.preview import MAX_WHOLE_BYTES
from ish.application.progress import HELD, Progress
from ish.application.refresh import next_look
from ish.domain.chunk import Chunk
from ish.interfaces import heartbeat
from ish.interfaces.conversation import turn_usage
from ish.interfaces.format import (
    NOT_COVERED_TEXT,
    CreditOf,
    answer_usage,
    credit_lines,
    display_path,
    format_answer,
    format_brief,
    format_chat,
    layout_data,
    number_citations,
    quotes_by_chunk,
    render,
    result_summaries,
    symbol_of,
    terms_data,
)
from ish.interfaces.log import setup_logging
from ish.interfaces.mcp.chats import ACTIONS, MAX_CHATS, Chats, Outcome
from ish.interfaces.mcp.transport import TOKEN_VARIABLE, HttpTransport, StdioTransport
from ish.interfaces.protocol import Reply, Server, Tool
from ish.interfaces.python.api import LISTINGS, Ish
from ish.interfaces.python.session import Reach, joined
from ish.interfaces.results import query_words
from ish.interfaces.signals import terminated_as_interrupt
from ish.interfaces.threads import cap_blas_threads
from ish.programs import parent_watched
from ish.settings import Settings, choices_of, load_settings

log = logging.getLogger("ish.mcp")

# How long closing waits for a watch to finish what it is doing.
# Long enough for a refresh between two checks of the flag, short
# enough that nobody notices.
WATCH_STOP_SECONDS = 5.0

# How long an idle server waits to release its indexes again, when a
# refresh ran at the time it was due.
RELEASE_RETRY_SECONDS = 30.0

# The tools that a client polls. A call of one keeps the idle time as it
# was, and starts no refresh, so a poll does not keep a server awake.
PASSIVE_TOOLS = frozenset({"index_status"})

# The most sessions that stay open once a call ends. Each one holds four
# files for each index it reads, and a thread that watches its tree.
MAX_SESSIONS = 16

# Each text of a call over HTTP whose length sets the time of the call:
# the most characters it holds, and what a person calls it. A client
# shows a refusal as it is, so the text names no argument of a tool.
BOUNDED_TEXTS = {
    "query": (MAX_QUERY_CHARS, "query or question", "Send a shorter one."),
    "under": (4_000, "under: filter", "Name fewer directories."),
}

SERVER_NAME = "ish"

# What a host gives its model before the first call. A search finds where
# an idea is. It does not prove what the source says, and an agent that
# writes a claim from a heading writes a guess as a fact.
AGENT_INSTRUCTIONS = """\
ish finds where an idea is in a tree. It does not check what the source \
says. Follow these rules before you state a fact from a result.

- A search result is a pointer: a path, a line range, and a heading. Read \
the text of a chunk before you state what it says. Call search_code with \
format "text", or open the file.
- A heading, a symbol name, or a short comment is not evidence of what the \
code does. A field that names a queue does not show that the code \
reads the queue.
- A source that is not in the top results can still be in the tree. Before \
you report that the tree does not say a thing, search again in other \
words or with a type filter.
- Search for the subject, not for your conclusion. A query that states a \
conclusion finds text that looks like the conclusion.
- Mark each statement that you infer, and do not read in a source, as an \
inference.
"""

# What a host gives its model when a tree names files that the index
# leaves out. A search never returns them, so an agent that is not told
# greps them only by chance.
GREPABLE_INSTRUCTIONS = """\
Some files of the tree are not in the index, so a search never returns \
them. Grep and read them when a question needs what they hold. Each line \
names such files with a regular expression that matches their path, and \
says what they hold, as the operator of the tree describes them:
"""


# What a host gives its model when the server reads a tree and a server.
# An agent that does not know which holds a subject searches the wrong
# one, and reports that nothing covers it.
SOURCE_INSTRUCTIONS = """\
This server reads two places: the tree on this machine, as source "here", \
and the server that the config names, as source "server". Call about when \
you do not know where a subject is. It says what each holds. Name the \
source of a call when you know it. With no source, a call reads the tree \
when it has an index, and the server when it has none. Say from which \
place each claim comes.
"""


# What a host gives its model when the config names several servers.
SERVERS_INSTRUCTIONS = """\
The config names several servers. A source can also be the name of one: \
{}. The source "server" is the one that the config chooses, if any.
"""


def agent_instructions(settings: Settings, *, over_http: bool = False) -> str:
    """Return what a host gives its model before the first call.

    Name the files that the index leaves out, except over HTTP, where the
    client is on another machine and has no file of the tree to grep.
    On stdio with a server set, say how to choose between the two.
    """
    text = AGENT_INSTRUCTIONS
    found = named_servers.servers(settings.remote, settings.remotes)
    if found and not over_http:
        text = f"{text}\n{SOURCE_INSTRUCTIONS}"
        if len(found) > 1:
            names = ", ".join(f'"{server.name}"' for server in found if server.name)
            text = f"{text}{SERVERS_INSTRUCTIONS.format(names)}"
    entries = listing(parse_grepable(settings.grepable))
    if over_http or not entries:
        return text
    return f"{text}\n{GREPABLE_INSTRUCTIONS}\n{entries}"


# How a search that found nothing begins its answer. A client that
# prints results as lines reads this as prose, not as a result.
NO_RESULTS = "No results for"

# The places a call of a tool reads, and the tools that read either one.
SOURCES = ("auto", "here", "server")
ROUTED = (
    "search_code",
    "ask",
    "chat",
    "chats",
    "list_chunks",
    "list",
    "index_status",
    "complete_filter",
)

# What a call that names the server is told when no server is set.
NO_SERVER = (
    "No server is set. Name one with remote in the config file of the user, "
    "or with ISH_REMOTE."
)

_SOURCE_PROPERTY = {
    "type": "string",
    "enum": list(SOURCES),
    "description": (
        "Where to read: 'here', the tree on this machine, 'server', the "
        "server that the config names, or 'auto', the tree when it has an "
        "index and the server when it has none. Call about to learn what "
        "each holds. Leave it out for the setting mcp_source."
    ),
}

# Where the result that ``open_source`` opens comes from.
_OPEN_SOURCE_PROPERTY = {
    "type": "string",
    "enum": ["server"],
    "description": (
        "The server that gave the result: 'server', the one that the config chooses."
    ),
}

# Return the file of this machine that holds the text of a chunk of a
# server, or nothing.
Copy = Callable[[Chunk], str]

_PATH_PROPERTY = {
    "type": "string",
    "description": (
        "Directory or file to search. Defaults to the directory the server "
        "was started in."
    ),
}

# A tool may accept only the options that narrow what a search returns.
# An option that decides what enters the index must stay out, because
# the next refresh would prune whatever a single call excluded.
_QUERY_PROPERTIES: dict[str, dict[str, Any]] = {
    "limit": {
        "type": "integer",
        "description": "How many results to return.",
        "minimum": 1,
    },
    "lang": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Return results only from these languages, such as cpp or yaml."
        ),
    },
    "under": {
        "type": "string",
        "description": (
            "Return results only at or under these directories, joined by "
            "commas, such as src/ish/,docs/. A path starts at the top of "
            "the tree, and /NAME/ names a source. No pattern: * ? | \\ "
            "and a .. step are refused."
        ),
    },
    "type": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            f"Return results only of these kinds: {', '.join(TYPES)}, or a "
            "type the tree names. Use doc for prose, test for tests and "
            "fixtures, config for YAML and JSON settings. The list tool "
            "with kind types names every type."
        ),
    },
    "label": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Return results only from sources and paths with these labels. "
            "An item such as board,specs takes either label, and each item "
            "must match. The list tool with kind labels names every label."
        ),
    },
    "format": {
        "type": "string",
        "enum": list(choices_of("format")),
        "description": (
            "Shape of each line. Use grep for an editor, which opens a "
            "result at path:line:column. Use text to get the start of the "
            "text of each chunk under its line."
        ),
    },
}


class IshTools:
    """Hold one session per scanned tree, so indexes stay warm."""

    def __init__(
        self,
        settings: Settings,
        root: Path,
        *,
        over_http: bool = False,
        clock: Callable[[], float] = time.monotonic,
        trim: Callable[[], bool] | None = None,
    ) -> None:
        """Serve the tools of the tree at *root*, on stdio or with *over_http*.

        Over HTTP a client on another machine calls the tools, so each
        call reads only what the server serves. The gate of
        ``bootstrap.build_served()`` passes each path, and every session
        reads through it.
        """
        self._settings = settings
        self._root = root
        self._over_http = over_http
        self._served = bootstrap.build_served(settings, (root,)) if over_http else None
        # The session of each tree, the one used last at the end. How many
        # calls and rounds of a watch use each one, and the trees that the
        # call on this thread took.
        self._by_root: dict[Path, Ish] = {}
        self._in_use: Counter[Path] = Counter()
        self._taken = threading.local()
        # Trees a thread is already keeping current, and what each is
        # doing, so a caller can say so while it reads stale answers.
        self._watched: dict[Path, threading.Event] = {}
        # How many calls asked to keep each tree current, and the trees
        # whose watch waits for the next call. A call wakes a waiting
        # watch, so a tree read after a long idle is refreshed at once.
        self._asked: dict[Path, int] = {}
        self._dozing: set[Path] = set()
        # The idle release. A call passes the gate to start, and a
        # release holds it, so no call runs while the indexes close.
        self._gate = threading.Lock()
        self._clock = clock
        self._trim = trim or trim_heap
        self._running = 0
        self._last_call = clock()
        # Whether a call opened something since the last release.
        self._holding = False
        self._called = threading.Event()
        self._idle: threading.Thread | None = None
        # The threads themselves, so closing can wait for them. The
        # thread of each tree, and each thread a release stopped in the
        # middle of a round, which the next watch of its tree waits for.
        self._watchers: list[threading.Thread] = []
        self._threads: dict[Path, threading.Thread] = {}
        self._stopped: dict[Path, threading.Thread] = {}
        self._progress: dict[Path, str] = {}
        # Trees whose last round passed by an index that another program
        # refreshes. The watch of each one looks again soon.
        self._passed_by: set[Path] = set()
        # Trees that refresh_index asked to build. A watch of any other
        # tree refreshes the indexes that are stored, and builds none.
        self._builds: set[Path] = set()
        # What each index holds, counted again only when it changed.
        self._status: dict[Path, tuple[tuple[int, float | None], dict[str, Any]]] = {}
        self._closing = threading.Event()
        # The chats of the host, each by the id its first reply gave.
        self._chats = Chats()
        # The servers that the config names, and the tools of each by its
        # URL, built on the first call that reads it, so a local search
        # loads no client of a server.
        self._servers = named_servers.servers(settings.remote, settings.remotes)
        self._names = tuple(server.name for server in self._servers if server.name)
        self._remote_tools: dict[str, Any] = {}
        # The host's calls and the watch threads reach these at once,
        # and a tree must get one session and one watch however many ask.
        self._lock = threading.Lock()

    def close(self) -> None:
        """Release every index this server opened, and stop watching.

        Wait briefly for each watch to notice. A thread that outlives
        this call would go on writing to wherever it last resolved the
        index directory to be, which in a test is a directory that has
        already been taken away.
        """
        self._closing.set()
        self._called.set()
        with self._lock:
            wakes = list(self._watched.values())
            watchers = [*self._watchers, *self._stopped.values()]
        for wake in wakes:
            wake.set()
        for watcher in watchers:
            watcher.join(timeout=WATCH_STOP_SECONDS)
        with self._lock:
            self._watchers.clear()
            self._watched.clear()
            self._threads.clear()
            self._stopped.clear()
        if self._idle is not None:
            self._idle.join(timeout=WATCH_STOP_SECONDS)
        self._chats.close()
        for session in self._by_root.values():
            session.close()
        self._by_root.clear()

    # ------------------------------------------------------------------
    # The idle release
    # ------------------------------------------------------------------

    @contextmanager
    def calling(self, *, active: bool = True) -> Iterator[None]:
        """Count one tool call, and start the idle release on the first one.

        Wait while a release runs, so a call meets the indexes either
        open or closed, and never half of each. A call that is not
        *active*, such as a poll of the status, keeps the idle time as
        it was: a client that polls does not keep the indexes open.

        Hold each session that the call takes until it ends, and then
        close the sessions past ``MAX_SESSIONS``.
        """
        with self._gate:
            self._running += 1
            if active:
                self._last_call = self._clock()
            self._holding = True
            self._start_idle()
        self._called.set()
        self._taken.roots = taken = []
        try:
            yield
        finally:
            self._taken.roots = None
            self._let_go(taken)
            with self._gate:
                self._running -= 1
                if active:
                    self._last_call = self._clock()
            self._called.set()

    def _let_go(self, taken: Sequence[Path]) -> None:
        """Give back the sessions of the trees *taken*, and close the spare ones.

        Close outside the lock, so no other call waits for it. No call
        can reach a session that left the table.
        """
        with self._lock:
            self._in_use -= Counter(taken)
            spare = self._spare_sessions()
        for session in spare:
            session.release()

    def _spare_sessions(self) -> list[Ish]:
        """Take the sessions past ``MAX_SESSIONS`` out of the table.

        Call it under the lock. Take the one used least recently first.
        Leave a session that a call, a round of a watch, or an open chat
        uses, and one whose watch has a refresh to run. Leave the session
        of the tree of the server, which holds the files that
        ``ask_warm`` parsed. A tree that is named again gets a new session.
        """
        if len(self._by_root) <= MAX_SESSIONS:
            return []
        chatting = self._chats.sessions()
        spare: list[Ish] = []
        for root, session in list(self._by_root.items()):
            if len(self._by_root) <= MAX_SESSIONS:
                break
            wake = self._watched.get(root)
            if root == self._root or self._in_use[root] or session in chatting:
                continue
            if wake is not None and wake.is_set():
                continue
            spare.append(self._by_root.pop(root))
            self._forget_watch(root)
        return spare

    def _forget_watch(self, root: Path) -> None:
        """End the watch of *root*, which waits, and drop what it kept.

        Call it under the lock. The watch takes the lock to start a
        round, finds that it is no longer the watch of the tree, and ends.
        """
        wake = self._watched.pop(root, None)
        if wake is not None:
            wake.set()
            self._watchers.remove(self._threads.pop(root))
        self._asked.pop(root, None)
        self._status.pop(root, None)
        self._dozing.discard(root)
        self._passed_by.discard(root)
        self._builds.discard(root)

    def _start_idle(self) -> None:
        """Start the thread of the idle release, once, when the setting asks for it.

        Start none for an index in memory, which a release would lose.
        """
        if self._idle is not None or self._settings.mcp_idle_seconds <= 0:
            return
        if self._settings.no_cache:
            return
        self._idle = threading.Thread(
            target=self._release_when_idle, name="ish-idle", daemon=True
        )
        self._idle.start()

    def _release_when_idle(self) -> None:
        """Release the indexes each time the server has been idle long enough.

        Look again when the wait is over, and when a call starts or ends.
        """
        while not self._closing.is_set():
            self._called.wait(self.release_if_idle())
            self._called.clear()

    def release_if_idle(self) -> float | None:
        """Release the indexes when no call came for ``mcp_idle_seconds``.

        Return the seconds to wait before the next look, or None when
        nothing is open until the next call. Close every session and
        stop every watch, then give the free memory back to the system.
        Keep each session object, so a chat goes on with it. Wait while
        a call or a refresh runs: a refresh writes to the index, and a
        call reads it.
        """
        with self._gate:
            if not self._holding:
                return None
            idle = float(self._settings.mcp_idle_seconds)
            left = self._last_call + idle - self._clock()
            if self._running:
                return idle
            if left > 0:
                return left
            if self._progress:
                return RELEASE_RETRY_SECONDS
            self._release()
            return None

    def _release(self) -> None:
        """Close what the calls opened, and keep the process and its tools.

        Call it under the gate. Stop each watch apart from the others,
        so a watch that outlives the wait never takes the place of the
        watch the next call starts. Keep each watch that still runs, so
        the next watch of its tree waits for it. Mark each tree a watch
        kept, so the next call refreshes it at once.

        Keep each session object with what it learned: the files that
        ``ask_warm`` parsed, the glossary, and the files of a tree on a
        server. Each of them costs seconds to minutes to read again, and
        a chat holds its session.
        """
        with self._lock:
            stopped = dict(self._threads)
            wakes = list(self._watched.values())
            self._watched.clear()
            self._watchers.clear()
            self._threads.clear()
        for wake in wakes:
            wake.set()
        for watcher in stopped.values():
            watcher.join(timeout=WATCH_STOP_SECONDS)
        with self._lock:
            for root, watcher in stopped.items():
                if watcher.is_alive():
                    self._stopped[root] = watcher
            if self._settings.refresh_seconds:
                self._dozing.update(stopped)
            # The next call refreshes what a round passed by, too.
            self._dozing.update(self._passed_by & stopped.keys())
            self._passed_by.clear()
            sessions = list(self._by_root.values())
        for session in sessions:
            session.release()
        self._holding = False
        gc.collect()
        trimmed = self._trim()
        log.info(
            "Closed %d indexes after %d s with no call%s.",
            len(sessions),
            self._settings.mcp_idle_seconds,
            ", and gave the free memory back" if trimmed else "",
        )

    def _resolve(self, raw: Any) -> Path:
        """Turn a tool argument into a path that exists.

        Read a path on the disk first, and then a place in a tree on a
        server, such as ``specs/docs``.

        Over HTTP, read only a path that the server serves: its tree,
        and the places and trees of its ``sources`` option, as
        ``served()`` decides. Refuse every other path with one text,
        whether it exists or not, and whatever error the disk gives, so
        a client learns nothing of the disk of the server. Expand no
        ``~``, which names a home of the server.
        """
        if self._over_http:
            asked = Path(str(raw)) if raw else self._root
            try:
                found = bootstrap.locate(self._settings, asked, within=(self._root,))
            except (OSError, ValueError, RuntimeError):
                found = None
            if found is None:
                raise ValueError(not_served(raw))
            return found
        given = Path(str(raw)).expanduser() if raw else self._root
        located = bootstrap.locate(self._settings, given)
        if located is None:
            raise ValueError(f"Path does not exist: {given.resolve()}")
        return located.resolve()

    def _keep_current(self, root: Path, session: Ish, *, build: bool = False) -> None:
        """Keep the index for *root* current behind the questions.

        The server outlives the files it describes, and an editor asks
        about code it is in the middle of changing. Refreshing on the
        way to an answer would put a walk of the tree in front of every
        keystroke, so refresh on a thread instead and let a search read
        whatever is there. The stored matrix notices another connection
        committing, so a search never serves what a refresh replaced.

        A parent read from the indexes below it is not writable, and
        refreshing through it did nothing at all. Refresh each tree
        beneath it, which is what brings an edit into view.

        Start nothing while ``ish-daemon`` keeps every tree under *root*
        current. A thread here would walk and embed the same files beside
        it. Start nothing for a tree with no index unless *build* asks:
        the thread refreshes with a build, and a read builds no index.

        Wake a watch that waits for a call, and start one that refreshes
        at once for a tree a release stopped. A tree read after a long
        idle then comes up to date behind this call.
        """
        if not session.keepers().unkept:
            return
        if not build and session.no_index() is not None:
            return
        with self._lock:
            self._asked[root] = self._asked.get(root, 0) + 1
            wake = self._watched.get(root)
            if wake is not None:
                if root in self._dozing:
                    wake.set()
                return
            wake = threading.Event()
            if root in self._dozing:
                wake.set()
            self._watched[root] = wake
            watcher = threading.Thread(
                target=self._refresh_forever,
                args=(root, wake, self._stopped.pop(root, None)),
                name=f"ish-refresh-{root.name}",
                daemon=True,
            )
            self._watchers.append(watcher)
            self._threads[root] = watcher
            watcher.start()

    def watch(self, root: Path) -> None:
        """Keep *root* current from now on, build its index, and look at it now."""
        with self._lock:
            self._builds.add(root)
        self._keep_current(root, self._session_for(root), build=True)
        wake = self._watched.get(root)
        if wake is not None:
            wake.set()

    def _refresh_forever(
        self,
        root: Path,
        wake: threading.Event,
        previous: threading.Thread | None = None,
    ) -> None:
        """Bring every index under *root* up to date, when asked or in time.

        Refresh on the interval only while calls come. After a round
        with no call since the round before, wait for the next call, so
        an idle server walks no tree. Stop when the watch of *root* is
        no longer this one: the server closed, or a release stopped it.
        Wait first for the *previous* watch of the tree, which a release
        stopped in the middle of a round, so two rounds never run at once.

        After a round that passed an index by, look again soon, whatever
        calls come. The request of ``refresh_index`` is then never lost.
        """
        if previous is not None:
            previous.join()
        interval = self._settings.refresh_seconds or None
        seen: int | None = None
        look: float | None = None
        while self._watching(root, wake):
            with self._lock:
                idle = interval is not None and self._asked.get(root, 0) == seen
                if idle:
                    self._dozing.add(root)
            # Wake early when something asks, otherwise on the interval.
            wake.wait(look or (None if idle else interval))
            # Hold the session from the moment the round starts, so no
            # call that ends closes it in the middle of the round.
            with self._lock:
                if not self._watching(root, wake):
                    return
                wake.clear()
                self._dozing.discard(root)
                seen = self._asked.get(root, 0)
                self._in_use[root] += 1
            try:
                self._refresh_once(root)
            finally:
                self._let_go([root])
            passed = root in self._passed_by
            look = next_look(look, interval or 0) if passed else None

    def _watching(self, root: Path, wake: threading.Event) -> bool:
        """Return True while *wake* belongs to the watch of *root* that runs."""
        return not self._closing.is_set() and self._watched.get(root) is wake

    def _refresh_once(self, root: Path) -> None:
        """Refresh each tree under *root* that no ``ish-daemon`` keeps current.

        Record what the refresh is doing as it goes. Ask again on each
        round, because a server can start or stop while the watch runs.
        Pass by an index that another program refreshes, and note it.
        Refresh an index in memory through its session, because a search
        reads no other copy of it.
        """
        self._passed_by.discard(root)
        session = self._by_root.get(root)
        kept = session.keepers() if session is not None else None
        if kept is not None and not kept.unkept:
            log.info("ish-daemon keeps %s current now. Leaving it the refresh.", root)
            return
        self._progress[root] = "starting"

        def note(step: Progress) -> None:
            self._progress[root] = str(step)
            if step.stage == HELD:
                self._passed_by.add(root)

        try:
            if session is not None and kept is not None and kept.in_memory:
                session.refresh(note)
            else:
                bootstrap.refresh_indexes(
                    self._settings,
                    root,
                    on_progress=note,
                    create=root in self._builds,
                    kept=kept.kept if kept is not None else (),
                )
            # The watch thread has nothing waiting on it, so pay the
            # model load here rather than on the next query. A watch
            # that a release stopped opens no index again.
            session = self._by_root.get(root)
            if session is not None and root in self._watched:
                session.warm()
        except StoreUnreadable as exc:
            # The refresh warned of each such index, once in this process.
            log.info("Cannot warm the backend: %s", exc)
        except Exception as exc:  # noqa: BLE001 - a watch must not die
            log.warning("Cannot refresh %s: %s", root, exc)
        finally:
            self._progress.pop(root, None)
            self._status.pop(root, None)

    def refresh(self, arguments: Mapping[str, Any]) -> str:
        """Ask for a refresh now, and return without waiting for it.

        An editor opens a picker over code it has been changing, so this
        is the moment to look, and the answers must keep coming while it
        does. Report progress through ``index_status``. Pass the request
        on to each ``ish-daemon`` that keeps a tree under the path, and
        refresh the other trees here.
        """
        root = self._resolve(arguments.get("path"))
        keepers = self._session_for(root).keepers()
        lines = [
            f"Asked ish-daemon to refresh {self._shown(status.tree)} in the background."
            for status in keepers.nudge()
        ]
        if keepers.unkept:
            self.watch(root)
            lines.append(f"Refreshing {root} in the background.")
        return "\n".join(lines)

    def warm_reader(self, root: Path | None = None) -> threading.Thread | None:
        """Parse the files of *root* for answers on a thread, with ``ask_warm``.

        Open the session and plan the files here, so a question that
        arrives at once meets one session. The thread only reads, through
        the reader every answer shares. Return the thread, or None when
        ``ask_warm`` is off.
        """
        if not self._settings.ask_warm:
            return None
        tree = root or self._root
        session = self._session_for(tree)
        plan = session.warm_reader_plan()

        def run() -> None:
            start = time.monotonic()
            try:
                count = session.warm_reader(plan)
            except Exception:
                log.warning("Could not parse %s for answers", tree, exc_info=True)
                return
            log.info(
                "Parsed %d files of %s for answers in %.1f s, %d acronyms defined",
                count,
                tree,
                time.monotonic() - start,
                session.glossary_size(),
            )

        thread = threading.Thread(target=run, name="ish-warm", daemon=True)
        thread.start()
        return thread

    def _reading(self, root: Path) -> tuple[Ish, str | None]:
        """Return the session for *root*, and the text of a partial answer.

        Keep the tree current when it has an index. Ask ``Ish.reach()``:
        raise ``ValueError`` with the text of a tree that reaches no
        index, and return the text beside the session for an answer from
        the sources beside a tree with no index. A read builds none.
        """
        session = self._session_for(root)
        self._keep_current(root, session)
        reach = session.reach()
        if reach.empty:
            raise ValueError(reach.missing)
        # Only an open finds a damaged index, so ask before the answer.
        unread = _converted(session, session.unread)
        return session, self._gaps(replace(reach, unread=unread))

    def _gaps(self, reach: Reach) -> str | None:
        """Return what an answer of *reach* leaves out, or None for a full one.

        Over HTTP, name no index that this ish cannot read, because its tree
        can lie outside what the server serves.
        """
        if self._over_http and reach.unread is not None:
            reach = replace(reach, unread=UNREAD_INDEX)
        return reach.gaps

    def _session_for(self, root: Path) -> Ish:
        """Return the session for *root*, opening it on first use.

        Hold it for the call on this thread, until ``calling()`` ends.
        """
        taken = getattr(self._taken, "roots", None)
        with self._lock:
            session = self._by_root.pop(root, None)
            if session is None:
                log.info("Opening an index for %s", root)
                session = Ish(
                    root, settings=self._settings, served=self._served, tells=False
                )
            self._by_root[root] = session
            if taken is not None:
                taken.append(root)
                self._in_use[root] += 1
            return session

    # ------------------------------------------------------------------
    # Tool handlers
    # ------------------------------------------------------------------

    def search(self, arguments: Mapping[str, Any]) -> str:
        """Rank chunks against a natural-language query."""
        query = required(arguments, "query")

        root = self._resolve(arguments.get("path"))
        limit = self._search_limit(arguments.get("limit"))

        session, note = self._reading(root)
        session.refresh_first()
        # The session reads `lang:cpp type:doc` out of the query itself,
        # so an editor can pass the line as typed.
        results = session.search(query, limit, **narrowing_of(arguments))
        # A source beside the tree can give each result.
        found = [chunk for chunk, _ in results]
        note = joined(note, session.left_out(found))
        if not results:
            return found_reply(
                [],
                note,
                nothing=f"{NO_RESULTS} {query!r} under {root}.",
                entries=[],
            )

        # Write each path from the directory asked about. A caller in
        # another directory resolves it against that one, and the
        # working directory of a shared server means nothing to it.
        shape = str(arguments.get("format") or self._settings.format)
        excerpts = (
            session.excerpts(found, query)
            if shape == "text"
            else [(None, False)] * len(found)
        )
        lines = []
        for (chunk, score), (text, matched) in zip(results, excerpts, strict=True):
            lines.append(
                render(
                    chunk,
                    shape,
                    score,
                    base=root,
                    files=session.files,
                    text=text,
                    matched=matched,
                )
            )
        # A matched part of a chunk is not its head, so only a whole text
        # stands for the read of the summary.
        texts = [None if matched else text for text, matched in excerpts]
        shown = shape == "text"
        entries = result_entries(session, results, root, texts, shown=shown)
        credits = credit_lines([c.path for c in found if shown], session.credit_of)
        return found_reply(
            lines, note, entries=entries, words=query_words(query), credits=credits
        )

    def _search_limit(self, asked: Any) -> int:
        """Return how many results a search gives, within a bound over HTTP."""
        limit = int(asked) if asked else None
        if self._over_http:
            return _limit(limit, self._settings.limit, MAX_RESULTS, "results")
        return limit or self._settings.limit

    def ask(self, arguments: Mapping[str, Any]) -> str:
        """Answer a question from the chunks a search finds, as JSON.

        Return the answer with numbered citations, and for each citation
        the path from the directory asked about, the location as data,
        and a link. A question the documents do not cover returns the
        closest sources instead of an answer.
        """
        question = required(arguments, "question")
        root = self._resolve(arguments.get("path"))
        session, note = self._reading(root)
        session.refresh_first()
        brief = bool(arguments.get("brief"))
        answer = session.ask(
            question,
            brief=brief,
            turns=turns_of(arguments.get("ask_turns")),
            **narrowing_of(arguments),
        )
        reply = answer_data(
            answer,
            question,
            brief,
            session.link,
            session.kind_of,
            base=root,
            files=session.files,
            credit_of=session.credit_of,
        )
        return json.dumps(noted(reply, joined(note, answer.note)), ensure_ascii=False)

    def _with_source(self, tool: Tool) -> Tool:
        """Return *tool* with a ``source`` argument, when it reads either place."""
        if tool.name not in ROUTED:
            return tool
        schema = dict(tool.schema)
        schema["properties"] = {
            **schema["properties"],
            "source": self._source_property(_SOURCE_PROPERTY),
        }
        return Tool(
            tool.name, tool.description, schema, self._routed(tool.name, tool.handler)
        )

    def _source_property(self, shared: Mapping[str, Any]) -> dict[str, Any]:
        """Return *shared*, the schema of ``source``, with the name of each server."""
        if not self._names:
            return dict(shared)
        named = ", ".join(repr(name) for name in self._names)
        return {
            **shared,
            "enum": [*shared["enum"], *self._names],
            "description": f"{shared['description']} The name of a server reads "
            f"that server: {named}.",
        }

    def _open_tool(self) -> Tool:
        """Return ``open_source``, which takes the name of a server when one has it."""
        tool = open_tool(self.open_source)
        if not self._names:
            return tool
        schema = dict(tool.schema)
        schema["properties"] = {
            **schema["properties"],
            "source": self._source_property(_OPEN_SOURCE_PROPERTY),
        }
        return Tool(tool.name, tool.description, schema, tool.handler)

    def about(self, arguments: Mapping[str, Any]) -> str:
        """Say what each place this server reads holds, as JSON.

        Give the tree on this machine, and the server when one is set,
        each with the sentence of its owner and what its index counts. With
        several servers, give each under its name in ``servers``. An agent
        reads it to choose where to search.
        """
        root = self._resolve(arguments.get("path"))
        reply: dict[str, Any] = {
            "default": self._settings.mcp_source,
            "answers": answers_here(self._settings),
        }
        try:
            reply["here"] = {"path": str(root), **self._held_by(root)}
        except StoreUnreadable as exc:
            # The servers still say what they hold.
            why = UNREAD_INDEX if self._over_http else str(exc)
            reply["here"] = {"path": str(root), "error": why}
        told: dict[str, Any] = {}
        for server in self._servers:
            try:
                about = self._server(server.url).about()
            except Exception as exc:
                about = {"error": str(exc)}
            told[server.name or "server"] = about
        if len(told) > 1:
            reply["servers"] = told
        elif told:
            (reply["server"],) = told.values()
        return json.dumps(reply, ensure_ascii=False)

    def about_here(self, arguments: Mapping[str, Any]) -> str:
        """Say what the tree of this server holds, as JSON, for a client over HTTP."""
        root = self._resolve(arguments.get("path"))
        return json.dumps(self._held_by(root), ensure_ascii=False)

    def _held_by(self, root: Path) -> dict[str, Any]:
        """Return the sentence of the owner of *root*, and what its index counts.

        Read what is stored, and start no index and no refresh. Over
        HTTP, count only the chunks that the gate passes. ``held()``
        counts what the store holds, and the store of a tree above this
        one holds more. Name the indexes that the counts leave out.
        """
        session = self._session_for(root)
        chunks = _converted(session, session.held)
        held: dict[str, Any] = {"about": session.settings.about, "chunks": chunks}
        if chunks:
            for kind in ("types", "labels"):
                listed = session.entries(kind)
                held[kind] = {e["name"]: e["chunks"] for e in listed if e["chunks"]}
                if kind == "types" and self._served is not None:
                    # Each chunk has one type, so the types count each once.
                    counts = (e["chunks"] for e in listed)
                    held["chunks"] = sum(c for c in counts if isinstance(c, int))
            sources = self._for_client(session.entries("sources"))
            if sources:
                held["sources"] = sources
        return noted(held, self._gaps(replace(session.reach(), missing=None)))

    def _for_client(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return the *entries* of a listing as a client may read them.

        Over HTTP, leave out where each source is. A client on another
        machine reads the tree through this server, and the address of a
        source is for its operator.
        """
        if self._over_http:
            for entry in entries:
                entry.pop("where", None)
        return entries

    def _server(self, url: str) -> Any:
        """Return the tools of the server at *url*, built on first use."""
        with self._lock:
            if url not in self._remote_tools:
                # Import it here, so a local server loads no client of a server.
                from ish.interfaces.mcp.remote import RemoteTools

                self._remote_tools[url] = RemoteTools(
                    replace(self._settings, remote=url)
                )
            return self._remote_tools[url]

    def _url_of(self, side: str) -> str:
        """Return the URL of the server that *side* names: ``server``, or a name.

        Raise ``ValueError`` for ``server`` when the config chooses none.
        """
        if side != "server":
            return next(s.url for s in self._servers if s.name == side)
        why = named_servers.problem(self._settings.remote, self._settings.remotes)
        if why:
            raise ValueError(why if self._servers else NO_SERVER)
        return self._settings.remote

    def side(self, arguments: Mapping[str, Any]) -> str:
        """Return where a call reads: ``here``, ``server``, or the name of a server.

        Take the ``source`` of the call, or the setting ``mcp_source``.
        ``auto`` reads the tree when it has an index, and the server when
        it has none and one is set. Raise ``ValueError`` for an unknown
        source, and for ``server`` when no server is set.
        """
        wanted = str(arguments.get("source") or self._settings.mcp_source)
        if wanted in self._names:
            return wanted
        if wanted not in SOURCES:
            sources = ", ".join((*SOURCES, *self._names))
            raise ValueError(f"'source' must be one of: {sources}.")
        if wanted == "here":
            return "here"
        if wanted == "server":
            self._url_of(wanted)
            return "server"
        if not self._settings.remote:
            return "here"
        session = self._session_for(self._resolve(arguments.get("path")))
        return "here" if session.held() > 0 else "server"

    def _routed(
        self, name: str, here: Callable[[Mapping[str, Any]], str]
    ) -> Callable[[Mapping[str, Any]], str]:
        """Return the handler of tool *name* that reads the place a call names."""

        def route(arguments: Mapping[str, Any]) -> str:
            given = {key: value for key, value in arguments.items() if key != "source"}
            side = self.side(arguments)
            if side == "here":
                return here(given)
            if arguments.get("source") == side and given.get("path"):
                raise ValueError(NO_PATH)
            # With auto, the path chose the side, and the server takes none.
            given.pop("path", None)
            server = self._server(self._url_of(side))
            return getattr(server, _REMOTE_HANDLERS[name])(given)

        return route

    def chat(self, arguments: Mapping[str, Any]) -> str:
        """Answer one turn of a chat about a tree, as the JSON of ``ask``.

        The reply adds ``chat``, the id that the next question passes,
        and ``searched``, the queries this turn searched for. The chat
        asks ``reach()`` itself, as every chat does: a tree that reaches
        no index fails the call, and a partial answer gives ``note``.
        ``chat_result()`` writes the reply, and its ``_meta``.
        """
        root = self._resolve(arguments.get("path"))
        session = self._session_for(root)
        self._keep_current(root, session)
        session.refresh_first()
        try:
            outcome = self._chats.turn(session, arguments, chat_narrowing(arguments))
        except NothingToRead as exc:
            raise ValueError(str(exc)) from None
        return chat_result(
            outcome,
            session.link,
            session.kind_of,
            session.text_of,
            base=root,
            files=session.files,
            credit_of=session.credit_of,
        )

    def chats(self, arguments: Mapping[str, Any]) -> str:
        """List the chats kept of a tree, give one in full, or change one, as JSON."""
        session = self._session_for(self._resolve(arguments.get("path")))
        return self._chats.kept(session, arguments)

    def sources(self, arguments: Mapping[str, Any]) -> str:
        """Return the chunks a search finds with the text of each, as JSON.

        A client that writes the answer with a model of its own reads
        this in place of ``ask``. Each chunk carries what a citation
        needs and its text. Each term carries the meaning of an acronym
        the texts use, and the chunk that spells it out.
        """
        query = required(arguments, "query")
        root = self._resolve(arguments.get("path"))
        asked = arguments.get("limit")
        limit = _limit(asked, self._settings.limit, MAX_SOURCES, SOURCES_COUNTED)
        session, note = self._reading(root)
        session.refresh_first()
        found = session.sources(query, limit, **narrowing_of(arguments))

        def described(chunk: Chunk) -> dict[str, Any]:
            entry: dict[str, Any] = {
                "path": str(display_path(chunk.path, root, session.files)),
                "name": session.files.name_of(chunk.path),
                "type": session.kind_of(chunk),
                "location": chunk.location.to_dict(),
                "kind": chunk.kind,
                "symbol": chunk.symbol,
                "language": chunk.language,
                "url": session.link(chunk),
            }
            # The lines tell the chunks of a file apart. A slide or a sheet
            # has none of its own, so send them beside its place.
            if chunk.place is not None:
                entry["lines"] = [chunk.start_line, chunk.end_line]
            return credited(entry, session.credit_of(chunk.path))

        return json.dumps(
            noted(
                {
                    "sources": [
                        described(entry.chunk)
                        | {"score": entry.score, "text": entry.text}
                        for entry in found.chunks
                    ],
                    "terms": [
                        {
                            "term": term.short,
                            "meaning": term.meaning,
                            "source": described(term.chunk),
                        }
                        for term in found.terms
                    ],
                },
                note,
            ),
            ensure_ascii=False,
        )

    def read_file(self, arguments: Mapping[str, Any]) -> str:
        """Return the whole text of one file that the index holds, as JSON.

        A client opens a source of this tree as its whole file, from a
        copy on its own machine. ``file`` names the file as ``sources``
        writes its path. Read the tree this server serves alone, and
        refuse a ``path``, as ``ish remote mcp`` does. Give only a file
        that holds a chunk of the index, as ``Ish.whole_file()`` decides,
        and refuse a file of more than ``MAX_WHOLE_BYTES``. A refusal
        fails the call with the reason. Over HTTP the file must also pass
        the gate of what the server serves.
        """
        if arguments.get("path"):
            raise ValueError(NO_PATH)
        name = required(arguments, "file")
        root = self._resolve(None)
        session, _note = self._reading(root)
        session.refresh_first()
        whole = session.whole_file(name)
        if whole.text is None:
            # Over HTTP a file out of the served trees gets the one text of
            # every other refusal, as a file that no index holds does.
            raise ValueError(
                not_served(name) if self._over_http and whole.unheld else whole.reason
            )
        reply = credited({"path": name, "text": whole.text}, whole.credit)
        return json.dumps(reply, ensure_ascii=False)

    def index_exists(self, arguments: Mapping[str, Any]) -> str:
        """Say whether a stored index holds chunks for a path, as JSON.

        Count what is stored, and start no index, no refresh, and no
        watch. A tree with no index gets no file. An editor asks before it
        chooses between this tree and a server, and an index that the
        question started would cost the hours the choice was to save. The
        index that this ish cannot read exists, and a search of it says why.
        An editor then offers to build no index.
        """
        root = self._resolve(arguments.get("path"))
        session = self._session_for(root)
        try:
            chunks = _converted(session, session.held)
        except StoreUnreadable:
            return json.dumps({"exists": True, "chunks": 0})
        return json.dumps({"exists": chunks > 0, "chunks": chunks})

    def list_chunks(self, arguments: Mapping[str, Any]) -> str:
        """List every chunk the parsers find under a path."""
        root = self._resolve(arguments.get("path"))
        session = self._session_for(root)
        chunks = session.scan(**narrowing_of(arguments))
        if not chunks:
            return f"No source files found under {root}."
        files = session.scan_files
        shape = str(arguments.get("format") or self._settings.format)
        lines = [render(chunk, shape, base=root, files=files) for chunk in chunks]
        if shape == "text":
            lines += credit_lines((c.path for c in chunks), session.credit_of)
        return "\n".join(lines)

    def listing(self, arguments: Mapping[str, Any]) -> str:
        """Return each source, label, or type, with the chunks it holds, as JSON.

        Over HTTP, leave out where each source is, as ``_for_client()``
        decides.
        """
        root = self._resolve(arguments.get("path"))
        session, note = self._reading(root)
        kind = str(arguments.get("kind") or "")
        entries = session.listing(kind, **narrowing_of(arguments))
        reply = {"kind": kind, "entries": self._for_client(entries)}
        return json.dumps(noted(reply, note), ensure_ascii=False)

    def index_status(self, arguments: Mapping[str, Any]) -> str:
        """Report what the stored index holds for a path.

        Say what ``ish-daemon`` is doing when one keeps the tree, and
        what the watch thread is doing otherwise. Report the tree itself,
        as ``Ish.status()`` does. Start no watch and no refresh: a client
        polls this, and a poll is a cheap read. Over HTTP, name a tree
        or a file only when the gate passes it.
        """
        root = self._resolve(arguments.get("path"))
        session = self._session_for(root)
        kept = session.kept_by()
        status = self._status_of(root, session, kept)

        languages: Any = status["languages"]
        breakdown = ", ".join(f"{n} {lang}" for lang, n in languages.items())
        entries: Any = status["grepable"]
        grepable = "".join(
            f"  grepable : {e['path']}"
            + (f" holds {e['holds']}" if e["holds"] else "")
            + "\n"
            for e in entries
        )

        doing = self._doing(root) if kept is None else self._step(kept)
        keeper = (
            ""
            if kept is None
            else f"  kept by  : ish-daemon {kept.pid} for {self._shown(kept.tree)}\n"
        )
        gaps = self._gaps(replace(session.reach(), missing=None))
        left_out = f"  left out : {gaps}\n" if gaps else ""
        checks = session.checks()
        checked = (
            f"  checked  : {last_check(checks.values(), time.time())}\n"
            if checks
            else ""
        )
        return (
            f"Index for {root}\n"
            f"  refreshing: {doing or 'no'}\n"
            f"{keeper}{left_out}{checked}"
            f"  chunks   : {status['chunks']}\n"
            f"  files    : {status['files']} with chunks, "
            f"{status['empty_files']} with none\n"
            f"  languages: {breakdown or 'none'}\n"
            f"{grepable}"
            f"  embedder : {session.settings.embedder}\n"
            f"{self._where(root, status)}"
        )

    def _where(self, root: Path, status: Mapping[str, Any]) -> str:
        """Return the index file of *root*, or the text of a tree with none.

        Name what the sources beside a tree with no index hold, apart.
        """
        missing = status["missing"]
        if missing is None:
            index = bootstrap.catalog(self._settings).path_for(root)
            return "" if self._hidden(index) else f"  file     : {index}"
        beside = status["beside"]
        held = (
            f"\n  beside   : {beside['chunks']} chunks in {beside['files']} files"
            if beside
            else ""
        )
        return f"  index    : {missing}{held}"

    def _hidden(self, path: Path) -> bool:
        """Return True when a reply over HTTP must not name *path*."""
        return self._served is not None and not self._served(path)

    def _doing(self, root: Path) -> str | None:
        """Return the step of the watch of *root*, or None when it does nothing.

        A watch that passed an index by waits for the other program.
        """
        waiting = str(Progress(HELD)) if root in self._passed_by else None
        return self._progress.get(root, waiting)

    def _step(self, kept: heartbeat.Status) -> str | None:
        """Return the step of the refresh of an ``ish-daemon``, as a reply shows it.

        Over HTTP, write "its tree" in place of the name of a tree that
        the gate does not pass.
        """
        text = kept.refreshing
        tree = kept.step_tree
        if not text or tree is None or not self._hidden(tree):
            return text
        return text.replace(f": {tree.name}", ": its tree", 1)

    def _shown(self, tree: Path) -> str:
        """Return the name of the tree of an ``ish-daemon`` in a reply.

        Over HTTP, write "its tree" for a tree that the gate does not
        pass, such as a tree above the served tree.
        """
        return "its tree" if self._hidden(tree) else str(tree)

    def _status_of(
        self, root: Path, session: Ish, kept: heartbeat.Status | None
    ) -> dict[str, Any]:
        """Return what the index holds, counted again only when it changed.

        Counting by language builds every chunk, which on a root over
        73,000 chunks costs about a second, and a picker asks while it
        waits. The count of chunks, and the end of the last refresh of
        ``ish-daemon``, tell a change from a repeat.
        """
        key = (
            _converted(session, session.held),
            None if kept is None else kept.last_change,
        )
        cached = self._status.get(root)
        if cached is None or cached[0] != key:
            cached = (key, session.status())
            self._status[root] = cached
        return cached[1]

    def complete_filter(self, arguments: Mapping[str, Any]) -> str:
        """Finish the filter word a query ends in, for an editor's picker.

        Return a JSON object. ``text`` is the query with its last word
        grown as far as the choices agree, unchanged when nothing fits.
        ``candidates`` names the choices when the word could still
        become several things, and is empty otherwise. An editor reads
        both in one call, so a Tab costs a round trip and no process
        start.
        """
        query = str(arguments.get("query") or "")
        session = self._session_for(self._resolve(arguments.get("path")))
        return json.dumps(
            {"text": session.complete(query), "candidates": session.candidates(query)}
        )

    def open_source(self, arguments: Mapping[str, Any]) -> str:
        """Return where one result of the server that the call names opens."""
        given = {key: value for key, value in arguments.items() if key != "source"}
        side = str(arguments.get("source") or "server")
        if side != "server" and side not in self._names:
            servers = ", ".join(("server", *self._names))
            raise ValueError(f"'source' must be one of: {servers}.")
        return self._server(self._url_of(side)).open_source(given)

    def tools(self) -> list[Tool]:
        """Describe every tool this server offers.

        Over HTTP, offer the sources tool in place of ``ask``. A client
        on another machine reads the text of the chunks and answers with
        a model of its own. A server over HTTP sends text to each client
        it admits, so it builds no model for them.
        """
        over_http = self._over_http
        offered = [
            search_tool(self.search, over_http=over_http),
            ask_tool(self.ask),
            list_tool(self.list_chunks),
            listing_tool(self.listing),
            status_tool(self.index_status),
            Tool(
                name="refresh_index",
                description=(
                    "Bring the index for a path up to date, in the background. "
                    "Returns at once; searching keeps working while it runs, "
                    "and answers improve as it goes. Call it when opening a "
                    "search over code that has been edited. Watch it finish "
                    "with index_status."
                ),
                schema={
                    "type": "object",
                    "properties": {"path": _PATH_PROPERTY},
                },
                handler=self.refresh,
            ),
            complete_tool(self.complete_filter),
        ]
        if not over_http:
            # Only an editor on this machine chooses between this tree and
            # a server, so only the server on stdio offers this tool.
            offered.append(exists_tool(self.index_exists))
            # A chat is answers of the model of this machine, as ask is.
            offered.append(chat_tool(self.chat))
            offered.append(chats_tool(self.chats))
            offered.append(about_tool(self.about, both=bool(self._servers)))
            if self._servers:
                offered = [self._with_source(tool) for tool in offered]
                # It writes a file on this machine for the person here, so
                # a server over HTTP never offers it.
                offered.append(self._open_tool())
        else:
            offered.append(about_tool(self.about_here, both=False))
        if over_http:
            offered = [tool for tool in offered if tool.name != "ask"]
            offered.append(
                Tool(
                    name="sources",
                    description=(
                        "Return the chunks a search finds with the text of "
                        "each, for a client that writes the answer with a "
                        "model of its own. Returns JSON: 'sources' lists the "
                        "ranked chunks, each with its path, type, location, "
                        "kind, symbol, language, score, link, and text, and "
                        "'terms' gives the meaning of each acronym the texts "
                        "use, with the chunk that spells it out. The text is "
                        "empty for a chunk the server cannot read." + NOTE_IN_JSON
                    ),
                    schema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "What to look for, in plain language.",
                                "maxLength": MAX_QUERY_CHARS,
                            },
                            "path": _PATH_PROPERTY,
                            "limit": {
                                "type": "integer",
                                "description": "How many chunks to return.",
                                "minimum": 1,
                                "maximum": MAX_SOURCES,
                            },
                            "lang": _QUERY_PROPERTIES["lang"],
                            "under": _QUERY_PROPERTIES["under"],
                            "type": _QUERY_PROPERTIES["type"],
                            "label": _QUERY_PROPERTIES["label"],
                        },
                        "required": ["query"],
                    },
                    handler=self.sources,
                )
            )
            offered.append(file_tool(self.read_file))
        return [self._counted(tool) for tool in offered]

    def _counted(self, tool: Tool) -> Tool:
        """Return *tool* with a handler that counts each call, for the idle release.

        A poll of ``index_status`` is a cheap read, and keeps the idle
        time as it was. Over HTTP, refuse a text past its bound, start
        each call of the gate, and give the client the text of a refusal
        alone.
        """
        handler = tool.handler
        active = tool.name not in PASSIVE_TOOLS
        served = self._served

        def counted(arguments: Mapping[str, Any]) -> str:
            with self.calling(active=active):
                if served is None:
                    return handler(arguments)
                for name, (most, called, advice) in BOUNDED_TEXTS.items():
                    held = len(str(arguments.get(name) or ""))
                    if held > most:
                        raise ValueError(
                            f"The {called} holds {held} characters. "
                            f"This server takes at most {most}. {advice}"
                        )
                # Judge each path again in each call, so a link made in a
                # tree since the last call meets the gate.
                served.forget()
                try:
                    return handler(arguments)
                except Exception as exc:
                    # A tool refuses a call with a ValueError. The text of
                    # another error can name a file or a host of the server.
                    if type(exc) is ValueError:
                        raise
                    log.error("Cannot answer %s: %s", tool.name, exc, exc_info=True)
                    raise ValueError(NOT_ANSWERED) from None

        return Tool(tool.name, tool.description, tool.schema, counted)


# What a reply says about a tree with no index, in the description of
# each tool that reads one.
NO_INDEX_TEXT = (
    " A tree with no index fails the call with a text that says how to "
    "make one. A tree with no index beside an indexed source of the "
    "'sources' option answers from that source alone, a partial answer, "
    "and says so"
)
NOTE_IN_JSON = NO_INDEX_TEXT + " in 'note'."


def search_tool(
    handler: Callable[[Mapping[str, Any]], str], *, over_http: bool = False
) -> Tool:
    """Describe ``search_code``, which *handler* answers.

    Name the bounds of a call *over_http* in the schema.
    """
    query: dict[str, Any] = {
        "type": "string",
        "description": "What to look for, in plain language.",
    }
    narrowing = dict(_QUERY_PROPERTIES)
    if over_http:
        query["maxLength"] = MAX_QUERY_CHARS
        narrowing["limit"] = {**narrowing["limit"], "maximum": MAX_RESULTS}
    return Tool(
        name="search_code",
        description=(
            "Search a codebase by meaning rather than by literal text. "
            "Returns ranked chunks (functions, classes, methods, and "
            "sections) with their file, line range, and score. Use it "
            "for questions such as 'where is authentication handled' "
            "or 'what computes the ranking', where the wording of the "
            "question will not appear in the code. A result is a "
            "pointer, not evidence: read the text of a chunk before you "
            "state what it says. Pass format 'text' to get the start of "
            "each chunk. A line that starts with 'Credit:' below such texts "
            "names whom they come from: keep it with a text that you pass on."
            + NO_INDEX_TEXT
            + " on the last line, after the results."
        ),
        schema={
            "type": "object",
            "properties": {"query": query, "path": _PATH_PROPERTY, **narrowing},
            "required": ["query"],
        },
        handler=handler,
    )


def ask_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``ask``, which *handler* answers."""
    return Tool(
        name="ask",
        description=(
            "Answer a question from the documents and code under a "
            "path, with a citation for each claim. Returns JSON: the "
            "answer with [n] markers, its layout (a short answer, "
            "sections of prose, steps, or tables, and what the "
            "documents leave open), and per citation the path, the "
            "type, the location, and a link that opens the source, and "
            "the whole answer as Markdown, and what it cost: the "
            "models, their tokens, and the seconds of each stage in "
            "'timings'. When the "
            "documents do not answer the question, 'covered' is "
            "false and 'sources' lists the closest chunks. Each claim "
            "rests on quoted words of a source, and each citation lists "
            "them in 'quotes'. A claim that starts with 'Inference:' "
            "follows from its sources but no source states it. "
            "'unconfirmed' lists the claims that failed the check: they "
            "are no fact, so do not repeat them as one. Use it "
            "for questions such as 'how is the watchdog configured'." + NOTE_IN_JSON
        ),
        schema={
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "The question, in plain language.",
                },
                "path": _PATH_PROPERTY,
                "brief": {
                    "type": "boolean",
                    "description": (
                        "Answer in a sentence or two with no citations. "
                        "Ask again without it for the sources."
                    ),
                },
                "ask_turns": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": MAX_ASK_TURNS,
                    "description": (
                        "Follow-up searches the model may ask for "
                        "before it answers. Leave it out for the "
                        "server's own setting."
                    ),
                },
                "lang": _QUERY_PROPERTIES["lang"],
                "under": _QUERY_PROPERTIES["under"],
                "type": _QUERY_PROPERTIES["type"],
                "label": _QUERY_PROPERTIES["label"],
            },
            "required": ["question"],
        },
        handler=handler,
    )


def list_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``list_chunks``, which *handler* answers."""
    return Tool(
        name="list_chunks",
        description=(
            "List every definition under a path, with its kind, "
            "qualified name, and line range. Use it to survey a file "
            "or package without reading the source."
        ),
        schema={
            "type": "object",
            "properties": {
                "path": _PATH_PROPERTY,
                "lang": _QUERY_PROPERTIES["lang"],
                "under": _QUERY_PROPERTIES["under"],
                "type": _QUERY_PROPERTIES["type"],
                "label": _QUERY_PROPERTIES["label"],
                "format": _QUERY_PROPERTIES["format"],
            },
        },
        handler=handler,
    )


def listing_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``list``, which *handler* answers."""
    return Tool(
        name="list",
        description=(
            "List the sources, the labels, or the types of the index, each "
            "with how many chunks it holds. Use it to learn which values "
            "the label and type filters take. Returns JSON: 'entries' "
            "gives each name and its count, and a source also gives its "
            "server, revision, and labels. The filters narrow the count." + NOTE_IN_JSON
        ),
        schema={
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": list(LISTINGS),
                    "description": "What to list.",
                },
                "path": _PATH_PROPERTY,
                "lang": _QUERY_PROPERTIES["lang"],
                "under": _QUERY_PROPERTIES["under"],
                "type": _QUERY_PROPERTIES["type"],
                "label": _QUERY_PROPERTIES["label"],
            },
            "required": ["kind"],
        },
        handler=handler,
    )


def status_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``index_status``, which *handler* answers."""
    return Tool(
        name="index_status",
        description=(
            "Report how many chunks the stored index holds for a path, "
            "which languages they came from, which embedding backend "
            "produced them, and whether a refresh is running."
        ),
        schema={
            "type": "object",
            "properties": {"path": _PATH_PROPERTY},
        },
        handler=handler,
    )


def complete_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``complete_filter``, which *handler* answers."""
    return Tool(
        name="complete_filter",
        description=(
            "Finish the filter word a query ends in, the way a shell "
            "finishes a path: ty becomes type:, lang:cp becomes "
            "lang:cpp, and under:/s becomes the subtree that starts "
            "with s. Returns JSON with the completed text and, when "
            "several answers fit, the candidates to choose between. "
            "For an editor's picker, which calls it on Tab."
        ),
        schema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The query as typed so far.",
                },
                "path": _PATH_PROPERTY,
            },
            "required": ["query"],
        },
        handler=handler,
    )


def exists_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``index_exists``, which *handler* answers."""
    return Tool(
        name="index_exists",
        description=(
            "Say whether a stored index holds chunks for a path, and how "
            "many. Returns JSON with 'exists' and 'chunks'. It starts no "
            "index and no refresh, unlike index_status. An editor calls it "
            "to choose between this tree and a server."
        ),
        schema={
            "type": "object",
            "properties": {"path": _PATH_PROPERTY},
        },
        handler=handler,
    )


# The handler of a routed tool on the server, by the name of the tool.
_REMOTE_HANDLERS = {
    "search_code": "search",
    "ask": "ask",
    "chat": "chat",
    "chats": "chats",
    "list_chunks": "list_chunks",
    "list": "listing",
    "index_status": "index_status",
    "complete_filter": "complete_filter",
}


def file_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe the tool that gives the whole text of one file the index holds."""
    megabytes = MAX_WHOLE_BYTES // (1024 * 1024)
    return Tool(
        name="read_file",
        description=(
            "Return the whole text of one file that the index holds, for a "
            "client that opens a source as its whole file. Returns JSON: "
            "'path', the file as the call names it, 'text', and 'credit' when "
            "the source of the file asks for one. It reads the "
            "tree the server serves, and takes no path. A file that holds no "
            f"chunk of the index, a document, or a file of more than {megabytes} "
            "MiB fails the call with the reason."
        ),
        schema={
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "description": (
                        "The path of the file, as the sources tool gives it."
                    ),
                },
            },
            "required": ["file"],
        },
        handler=handler,
    )


def open_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``open_source``, which *handler* answers."""
    return Tool(
        name="open_source",
        description=(
            "Write a private copy of the file of one search result of the "
            "server on this machine, for an editor that previews or opens "
            "it. Returns JSON: 'file', the path of the copy, 'line', where "
            "it opens, 'first' and 'last', the lines of the result in the "
            "copy, 'note', why the copy holds the result alone, or an "
            "empty text, 'document', true for the text of a document, and "
            "'credit' when the source of the file asks for one. A "
            "document, such as a PDF, gives the text of the result alone. A "
            "result that ish cannot open fails the call with the reason."
        ),
        schema={
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "description": "The path of the file, as the result gives it.",
                },
                "line": {
                    "type": "integer",
                    "description": "The first line of the result.",
                    "minimum": 1,
                },
                "last": {
                    "type": "integer",
                    "description": (
                        "The last line of the result. Without it, the first "
                        "line stands for the result."
                    ),
                    "minimum": 1,
                },
                "symbol": {
                    "type": "string",
                    "description": (
                        "The name of the result. It finds a result of a "
                        "document that holds many."
                    ),
                },
                "query": {
                    "type": "string",
                    "description": (
                        "The query that gave the result. It finds a result "
                        "of a document that holds more results than one "
                        "reply of the server."
                    ),
                },
            },
            "required": ["file", "line"],
        },
        handler=handler,
    )


def _converted[T](session: Ish, read: Callable[[], T]) -> T:
    """Return what *read* gives. Convert an index with older tables first.

    A read converts no table, and ``ish-mcp`` asks no daemon to do so. Refresh
    nothing here, because a client polls some of these reads.
    """
    with suppress(StoreTooOld):
        found = read()
        if not session.has_older_tables():
            return found
    session.convert()
    return read()


def answers_here(settings: Settings) -> bool:
    """Return True when the settings allow a language model to answer here."""
    return bool(settings.language_model) and (
        settings.language_model in settings.allowed_language_models
    )


def about_tool(handler: Callable[[Mapping[str, Any]], str], *, both: bool) -> Tool:
    """Describe ``about``, which *handler* answers.

    With *both*, the reply names the tree on this machine and the server.
    """
    where = (
        "the tree on this machine, as 'here', and the server, as 'server', or "
        "each server by its name in 'servers',"
        if both
        else "the tree of this server"
    )
    return Tool(
        name="about",
        description=(
            f"Say what {where} holds, so you know where to search. Returns "
            "JSON: for each place, 'about', a sentence of its owner, and "
            "what its index counts: 'chunks', 'types' and 'labels' with "
            "their counts, and 'sources', each named source with its own "
            "'about', labels, and count. 'answers' says whether a model "
            "may answer here. Call it when you do not know where a subject "
            "is, before you search."
        ),
        schema={"type": "object", "properties": {"path": _PATH_PROPERTY}},
        handler=handler,
    )


def chats_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``chats``, which *handler* answers."""
    return Tool(
        name="chats",
        description=(
            "List the chats this machine kept of a tree, the pinned ones "
            "first, then the one updated last first: 'chat', the id that "
            "chat takes to go on with it, 'title', 'questions', 'started', "
            "'updated', and 'pinned'. A title is the one the rerank model "
            "wrote after the first answer, else the first question. The "
            "list also gives 'commands', each command of a chat in the "
            "order a client shows them: 'name', 'argument', what it takes "
            "or empty, and 'description'. With "
            "'chat', return that chat in full: each question, its answer as "
            "Markdown, and its sources. With 'chat' and 'action', change "
            "that chat: 'pin' and 'unpin' return 'chat' and 'pinned', and "
            "'delete' returns 'chat' and 'deleted'. A pinned chat lists "
            "first, and ish never drops it for its age or its count. "
            "'delete' removes the chat from this machine, and nothing can "
            "undo it, so ask the person first."
        ),
        schema={
            "type": "object",
            "properties": {
                "path": _PATH_PROPERTY,
                "chat": {
                    "type": "string",
                    "description": (
                        "The id of a kept chat, to read it in full or to change it."
                    ),
                },
                "action": {
                    "type": "string",
                    "enum": list(ACTIONS),
                    "description": (
                        "Pin a chat, unpin it, or delete it. Needs 'chat'."
                    ),
                },
            },
        },
        handler=handler,
    )


def chat_tool(handler: Callable[[Mapping[str, Any]], str]) -> Tool:
    """Describe ``chat``, which *handler* answers."""
    return Tool(
        name="chat",
        description=(
            "Answer a question as one turn of a chat about the documents "
            "and code under a path. A follow-up is read in the light of "
            "the questions before it, so 'and its reset value?' finds "
            "what the last answer was about. Returns the JSON of ask, "
            "with 'chat', the id to pass with the next question, "
            "'searched', the queries this turn searched for, 'text', "
            "the reply as Markdown with [n] markers, and 'cited', the "
            "source of each marker by its number. Leave "
            "'chat' out to start a chat. With 'more', the reply is the "
            "full answer of the last question, from what that answer "
            "read. 'command' runs a command of a chat in place of a "
            "question. The server keeps the last "
            f"{MAX_CHATS} chats in memory, and none on disk." + NOTE_IN_JSON
        ),
        schema={
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "The question, in plain language.",
                },
                "chat": {
                    "type": "string",
                    "description": (
                        "The 'chat' of an earlier reply, to ask a follow-up. "
                        "Leave it out to start a chat."
                    ),
                },
                "more": {
                    "type": "boolean",
                    "description": (
                        "Write the full answer of the last question of the "
                        "chat. It takes no question."
                    ),
                },
                "command": {
                    "type": "string",
                    "description": COMMAND_DESCRIPTION,
                },
                "path": _PATH_PROPERTY,
                "brief": {
                    "type": "boolean",
                    "description": (
                        "Start a chat that answers in a sentence or two. "
                        "Ask with 'more' for the full answer and its sources."
                    ),
                },
                "ask_turns": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": MAX_ASK_TURNS,
                    "description": (
                        "Follow-up searches the model may ask for "
                        "before it answers. Leave it out for the "
                        "server's own setting."
                    ),
                },
                "lang": _QUERY_PROPERTIES["lang"],
                "under": _QUERY_PROPERTIES["under"],
                "type": _QUERY_PROPERTIES["type"],
                "label": _QUERY_PROPERTIES["label"],
            },
        },
        handler=handler,
    )


def chat_narrowing(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return what one turn of a chat passes to its search, as keywords of ``ask``."""
    given = narrowing_of(arguments)
    turns = turns_of(arguments.get("ask_turns"))
    if turns is not None:
        given["turns"] = turns
    return given


# What the 'command' argument of the chat tool takes.
COMMAND_DESCRIPTION = (
    "A command of a chat, in place of a question, as a person types it "
    "in ish chat. '/retry' asks the last question again with a new "
    "search, and '/edit QUESTION' answers QUESTION. Each answer takes "
    "the place of the last turn, or comes as a new turn after an answer "
    "that failed. '/edit' alone gives the question to change, as "
    "'question'. '/more' does what 'more' does. '/model NAME' answers "
    "the next questions with NAME, and '/model' alone names the model "
    "and the choices. '/type', '/label', and '/under' set a filter of "
    "the next searches, and each alone clears its filter. A command "
    "that steers gives 'said', the line to show, with 'filters' and "
    "'model'. With no 'chat', it checks the value and keeps no chat: "
    "send it again with the first question. A command that steers "
    "with a 'question' runs first, and the answer uses what it set. "
    "'/pin N' makes each next answer read source N of the last reply, "
    "whatever the search finds, '/pin' alone names the pins, and "
    "'/unpin' clears them. Each can come with a 'question', as a "
    "command that steers can. '/why' gives 'said', a line for each "
    "source the last answer read with its score, the slot that offered "
    "it, and the rerank model that chose it, and 'reasons' as data. "
    "'/fork N' starts a chat with turns 1 to N of this one, and the "
    "reply gives its 'chat'. '/edit' takes its question from 'question' "
    "too. Any other command with a 'question', and any command with "
    "'more', is refused. Every command but those that steer needs the "
    "'chat'. The tool takes no '/export': read a chat in full with the "
    "'chats' tool."
)

# The most characters of a source that the card of a citation shows.
CARD_CHARS = 1_200


def chat_result(
    outcome: Outcome,
    link: Callable[[Chunk], str],
    kind_of: Callable[[Chunk], str],
    text_of: Callable[[Chunk], str | None],
    *,
    base: Path | None = None,
    files: Files | None = None,
    copy: Copy | None = None,
    extra: Mapping[str, Any] | None = None,
    credit_of: CreditOf | None = None,
) -> Reply:
    """Return the reply of the ``chat`` tool for *outcome*, and its ``_meta``.

    The tool of this tree and the tool of ``ish remote mcp`` both reply
    here. A turn gives the JSON of ``ask`` with what a chat adds:
    ``chat``, the id of the chat, ``searched``, the queries of the turn,
    ``text``, the reply as ``ish chat`` shows it, Markdown with ``[n]``
    markers and no list of sources, and ``cited``, the source of each
    marker. A brief reply has both too, so a client shows a short reply
    and a full one the same way. A command that steers gives ``said``,
    ``filters``, and ``model``, and a turn after one gives ``said``
    too. A reply with no chat, as of a command that steers with none,
    gives no ``chat``. Add *extra* to the reply.

    ``_meta`` gives an editor client what it shows beside a turn:
    ``standing``, ``footer``, ``steps``, ``sources``, the cited ones
    first with the start of their text, and ``note`` for a partial
    answer. Every reply gives ``chat``, ``filters``, ``pinned``, and
    ``model`` there, and ``/model`` gives ``models``. ``model`` is the
    model the chat chose, else the model of the answer, else empty for
    the model of the settings. ``pinned`` is each source that the next
    answers read whatever the search finds. ``/why`` gives ``reasons``
    in the reply, one for each source the last answer read. With
    *credit_of*, each source of a turn has its ``credit``, when it has one.
    """
    chat = outcome.held
    filters = chat.filters
    turn = outcome.turn
    model = chat.model or (turn.answer.model if turn is not None else "")
    named = {"chat": outcome.chat} if outcome.chat else {}
    state: dict[str, Any] = named | {
        "filters": {
            "type": list(filters.type),
            "label": list(filters.label),
            "under": filters.under,
            "words": filters.words(),
        },
        "pinned": [
            described(chunk, link, kind_of, base, files, copy=copy)
            for chunk in chat.pins
        ],
        "model": model,
    }
    if outcome.models is not None:
        state["model"] = outcome.models.in_use
        state["models"] = list(outcome.models.choices)
    said: dict[str, Any] = {"said": outcome.said} if outcome.said else {}
    if turn is None:
        if outcome.question:
            said = {"question": outcome.question}
        else:
            said = {"said": outcome.said}
        said = named | said | {"filters": filters.words(), "model": state["model"]}
        if outcome.reasons:
            said["reasons"] = _reasons(outcome, link, kind_of, base, files, copy)
        reply = said | dict(extra or {})
        # The filters of _meta are data, and the filters of the text are words.
        return Reply(json.dumps(reply, ensure_ascii=False), said | state)
    answer = turn.answer
    data = answer_data(
        answer,
        turn.question,
        turn.brief,
        link,
        kind_of,
        base=base,
        files=files,
        copy=copy,
        credit_of=credit_of,
    )
    text, cited = format_chat(
        answer,
        turn.question,
        link,
        brief=turn.brief,
        kind_of=kind_of,
        files=files,
        sources=False,
    )

    def one(chunk: Chunk, number: int | None = None) -> dict[str, Any]:
        entry = described(chunk, link, kind_of, base, files, number, copy)
        return credited(entry, credit_of(chunk.path) if credit_of else "")

    data |= {
        "chat": outcome.chat,
        "searched": list(turn.searched),
        "text": text,
        "cited": [one(chunk, number) for number, chunk in enumerate(cited, 1)],
        **said,
        **(extra or {}),
    }
    read = [chunk for chunk in answer.sources if chunk not in cited]
    meta = (
        state
        | said
        | {
            "standing": outcome.standing,
            "footer": {
                "seconds": round(answer.seconds, 3),
                "model": answer.model,
                "read": len(answer.sources),
                "cost_usd": round(answer.cost_usd, 6),
                "line": turn_usage(answer, unread=turn.unread),
            },
            "steps": [
                {
                    "stage": step.stage,
                    "text": str(step),
                    "done": step.done,
                    "count": step.count,
                    "model": step.model,
                    "query": step.query,
                }
                for step in outcome.steps
            ],
            "sources": [
                one(chunk, number) | {"cited": True, "text": _card(text_of(chunk))}
                for number, chunk in enumerate(cited, 1)
            ]
            + [one(chunk) | {"cited": False} for chunk in read],
        }
    )
    return Reply(
        json.dumps(noted(data, turn.note), ensure_ascii=False), noted(meta, turn.note)
    )


def _reasons(
    outcome: Outcome,
    link: Callable[[Chunk], str],
    kind_of: Callable[[Chunk], str],
    base: Path | None,
    files: Files | None,
    copy: Copy | None,
) -> list[dict[str, Any]]:
    """Return why the last answer read each source, as data, best first.

    A source the reply cites carries its number, ``n``. Each gives its
    ``score``, null when no search found it, its ``slot``, and the rerank
    model that ``chosen`` it, empty when none did.
    """
    numbers = {chunk: n for n, chunk in enumerate(outcome.numbers, 1)}
    return [
        described(
            reason.chunk, link, kind_of, base, files, numbers.get(reason.chunk), copy
        )
        | {"score": reason.score, "slot": reason.slot, "chosen": reason.chosen}
        for reason in outcome.reasons
    ]


def _card(text: str | None) -> str:
    """Return the start of *text* that the card of a citation shows.

    End at a line, so the card shows no half of a line.
    """
    if not text or len(text) <= CARD_CHARS:
        return text or ""
    cut = text[:CARD_CHARS]
    end = cut.rfind("\n")
    return cut[:end] if end > 0 else cut


def found_reply(
    results: list[str],
    note: str | None,
    *,
    nothing: str = "",
    entries: list[dict[str, Any]] | None = None,
    words: list[str] | None = None,
    credits: Sequence[str] = (),
) -> Reply:
    """Return the reply of ``search_code``: the text, and the results as data.

    The text holds one entry for each result, or *nothing* when there is
    none, and the text of a partial answer as the last line, for an
    agent. ``_meta`` holds the entries as ``results`` and the text as
    ``note``, for an editor client, which reads both there and never
    guesses which line is a result. An entry of the text shape spans
    lines, so ``results`` holds entries, not lines. With *entries*,
    ``_meta`` also holds each result as data, in ``entries``, in the
    order of ``results``. With *words*, it holds the words of the query
    that mark a hit, in ``words``, so a client marks the lines that every
    other front end marks. *credits* holds the line of each credit that the
    texts of the results ask for. The text holds each one once, below the
    results and above the note.
    """
    meta: dict[str, Any] = {"results": results}
    if entries is not None:
        meta["entries"] = entries
    if words is not None:
        meta["words"] = words
    if note:
        meta["note"] = note
    shown = [*(results or [nothing]), *credits, *([note] if note else [])]
    return Reply("\n".join(shown), meta)


def result_entries(
    session: Ish,
    results: Sequence[tuple[Chunk, float]],
    base: Path,
    texts: Sequence[str | None] | None = None,
    *,
    shown: bool = False,
) -> list[dict[str, Any]]:
    """Return each result of a search as data, for a list of an editor client.

    Give where each chunk is and what it is, as ``described`` gives a
    source, with its score and the line of ``result_summaries``. Pass
    the text of a chunk in *texts* when the call already read it. *shown*
    says that the reply holds the text of each result.

    An entry gives its ``credit`` when the reply holds a text of it, the
    summary line included. A name and a place ask for none, so a search for
    lines alone imports no package to learn the credit of its source.
    """
    chunks = [chunk for chunk, _ in results]
    summaries = result_summaries(chunks, session.files, session.encodings_of, texts)
    entries = []
    for (chunk, score), summary in zip(results, summaries, strict=True):
        entry = described(chunk, session.link, session.kind_of, base, session.files)
        entry |= {"score": round(score, 4), "summary": summary}
        credit = session.credit_of(chunk.path) if shown or summary else ""
        entries.append(credited(entry, credit))
    return entries


def credited(entry: dict[str, Any], credit: str) -> dict[str, Any]:
    """Return *entry* with *credit* as ``credit``, or as it is when there is none."""
    return entry | {"credit": credit} if credit else entry


def noted(reply: dict[str, Any], note: str | None) -> dict[str, Any]:
    """Return *reply* with the text of a partial answer as ``note``, when there is one.

    A partial answer comes from the sources beside a tree with no index,
    and a client shows the note beside it.
    """
    return reply if note is None else {**reply, "note": note}


# A server searches its own tree, so a path of this machine means nothing there.
NO_PATH = (
    "The server searches its own tree, so a call takes no path. "
    "Use under to narrow a search."
)


# What a client over HTTP reads when an answer leaves an index out. The tree of
# that index can lie outside what the server serves.
UNREAD_INDEX = "This server cannot read one of its indexes. The answer leaves it out."

# What a client over HTTP reads when a tool failed for a cause other
# than the call. The log of the server holds the error.
NOT_ANSWERED = "The server could not answer this call. Its log holds the error."


def not_served(raw: Any) -> str:
    """Return the text of a call over HTTP whose path the server does not serve.

    Give one text for a path that is not there and for a path outside
    the trees of the server, so a client learns nothing of its disk.
    """
    return (
        f"No path {str(raw)!r} in the tree that this server serves or in its "
        "sources. Give a path in them, or give no path."
    )


def required(arguments: Mapping[str, Any], name: str) -> str:
    """Return the text argument *name* of a call, stripped.

    Raise ``ValueError`` for an empty text. The tools of this tree and
    the tools of a server both read a query or a question here.
    """
    text = str(arguments.get(name) or "").strip()
    if not text:
        raise ValueError(f"The {name!r} argument is required.")
    return text


def narrowing_of(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return the query-scope filters a call passed, as keyword arguments."""
    return {
        "lang": tuple(str(item) for item in arguments.get("lang") or ()),
        "under": str(arguments.get("under") or ""),
        "type": tuple(str(item) for item in arguments.get("type") or ()),
        "label": tuple(str(item) for item in arguments.get("label") or ()),
    }


def described(
    chunk: Chunk,
    link: Callable[[Chunk], str],
    kind_of: Callable[[Chunk], str],
    base: Path | None = None,
    files: Files | None = None,
    number: int | None = None,
    copy: Copy | None = None,
) -> dict[str, Any]:
    """Return one source as data: where it is, what it is, and its link.

    With *copy*, add ``copy``: a file of this machine that holds the text
    the server sent, which a client opens in place of the page of the
    server. A browser does not hold the token that page asks for.
    """
    entry: dict[str, Any] = {} if number is None else {"n": number}
    entry |= {
        "path": str(display_path(chunk.path, base, files)),
        "name": None if files is None else files.name_of(chunk.path),
        "type": kind_of(chunk),
        "location": chunk.location.to_dict(),
        "kind": chunk.kind,
        "symbol": symbol_of(chunk),
        "url": link(chunk),
    }
    written = copy(chunk) if copy is not None else ""
    if written:
        entry["copy"] = written
    return entry


def answer_data(
    answer: Answer,
    question: str,
    brief: bool,
    link: Callable[[Chunk], str],
    kind_of: Callable[[Chunk], str],
    *,
    base: Path | None = None,
    files: Files | None = None,
    copy: Copy | None = None,
    credit_of: CreditOf | None = None,
) -> dict[str, Any]:
    """Return the reply of ``ask`` for *answer*, as data for JSON.

    Give the answer with numbered citations, and for each citation the
    path from *base*, or from the name of its tree through *files*, the
    name of a file of a source or a place, the location as data, and a
    link. A question the documents do not cover
    gets the closest sources in place of an answer. With *credit_of*, a
    source has its ``credit``, when it has one.
    """

    def one(chunk: Chunk, number: int | None = None) -> dict[str, Any]:
        entry = described(chunk, link, kind_of, base, files, number, copy)
        return credited(entry, credit_of(chunk.path) if credit_of else "")

    # What the answer cost: the models, their tokens, and the seconds
    # of each stage, so a client can show where the time went.
    reply: dict[str, Any] = {
        "covered": answer.covered,
        "dropped": answer.dropped,
        **answer_usage(answer),
    }
    if brief:
        reply["answer"] = format_brief(answer)
        return reply
    if answer.covered:
        text, cited = number_citations(answer)
        layout, _ = layout_data(answer)
        terms, cited = terms_data(answer, cited)
        quoted = quotes_by_chunk(answer)
        reply["answer"] = text
        reply["layout"] = layout
        reply["terms"] = terms
        reply["citations"] = [
            one(c, n) | {"quotes": quoted.get(c, [])} for n, c in enumerate(cited, 1)
        ]
    else:
        reply["answer"] = NOT_COVERED_TEXT
        reply["sources"] = [one(c) for c in answer.sources]
    # The claims the model wrote that failed the check. They are no part
    # of the answer, and a client shows them apart, if at all.
    reply["unconfirmed"] = [
        {
            "text": part.text.strip(),
            "reason": part.note,
            "sources": [one(c) for c in part.cites],
        }
        for part in answer.unconfirmed
    ]
    # The text `ish --ask` prints, so a client in a terminal shows
    # the answer the way a local run does.
    reply["markdown"] = format_answer(
        answer,
        question,
        link,
        base=base,
        kind_of=kind_of,
        files=files,
        credit_of=credit_of,
    )
    return reply


# The most follow-up turns one call may ask for. Each turn is one more
# call to the model, which a client pays for in seconds and the server in
# tokens.
MAX_ASK_TURNS = 5


def turns_of(value: Any) -> int | None:
    """Return the turns a call asked for, or None for the server's setting.

    Raise ``ValueError`` for a value that is not a count from 0 to
    ``MAX_ASK_TURNS``, so the call fails rather than a bound being lifted.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("'ask_turns' must be a whole number.")
    if not 0 <= value <= MAX_ASK_TURNS:
        raise ValueError(f"'ask_turns' must be from 0 to {MAX_ASK_TURNS}.")
    return value


# The most chunks one call of the sources tool may return. Each chunk
# travels with its text, up to the cap a parser sets, so the bound keeps
# one reply to a few megabytes.
MAX_SOURCES = 200
SOURCES_COUNTED = "chunks, which ask_chunks or rerank_candidates sets"

# The most results one search over HTTP may return. A result travels as
# one line and one entry, so the bound is above the one for whole texts.
# The longest excerpts of this many results stay within the bytes that a
# client reads. The fusion of a search reads four times as many chunks,
# and SQLite takes no more than 32,766 values in one statement.
MAX_RESULTS = 5_000


def _limit(value: Any, default: int, most: int, what: str) -> int:
    """Return the count that a call over HTTP asked for, or *default* for none.

    *what* names what the call counts. Raise ``ValueError`` for a value
    that is not a count from 1 to *most*, so the call fails rather than a
    bound being lifted. A client shows the text to the person who set the
    limit, so it names no argument of a tool.
    """
    if value is None:
        return min(default, most)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("The limit must be a whole number.")
    if not 1 <= value <= most:
        raise ValueError(
            f"The limit is {value} {what}. This server gives from 1 to {most} "
            "for one search."
        )
    return value


def trim_heap(load: Callable[[], Any] | None = None) -> bool:
    """Give the free pages of the C heap back to the system. Return True when it did.

    glibc keeps freed memory for the next allocation, and an idle server
    holds it for days. Only glibc offers ``malloc_trim``. Another C
    library, and another platform, keeps its memory, and this returns
    False.
    """
    try:
        if load is None:
            import ctypes

            libc: Any = ctypes.CDLL(None)
        else:
            libc = load()
        trim = libc.malloc_trim
    except (OSError, AttributeError, TypeError):
        return False
    trim(0)
    return True


def installed_version() -> str:
    """Return the installed package version."""
    from ish.interfaces.installed import version

    return version()


def _parse(argv: list[str] | None, prog: str):
    import argparse

    parser = argparse.ArgumentParser(
        prog=prog,
        description="Serve the ish tools over MCP, on stdio unless told otherwise.",
    )
    parser.add_argument(
        "--http",
        metavar="HOST:PORT",
        help=(
            "Serve MCP over HTTP at /mcp on HOST:PORT instead of stdio. "
            f"Every request must carry ${TOKEN_VARIABLE} as a bearer token."
        ),
    )
    return parser.parse_args(argv)


def _warn_of_a_tree_that_sets_sign_in(root: Path) -> None:
    """Name each file in the tree that sets how the server signs users in.

    The loader ignores those options in a file of the tree, because a
    person who can commit to the tree would choose the directory that gets
    each password.
    """
    from ish.settings import tree_files_setting, user_config_path

    for path, names in tree_files_setting(root):
        kept = [name for name in names if name not in ("remote", "remotes")]
        if kept:
            log.warning(
                "Ignore %s in %s. A file in a tree does not set how a server "
                "signs users in. Set them in %s or in ISH_* variables.",
                ", ".join(kept),
                path,
                user_config_path(),
            )


def _refuse_a_password_from_the_network(
    host: str, methods: list[str], trusted: Sequence[object] = ()
) -> None:
    """Raise ``ValueError`` when a server that signs users in listens on a network.

    ish holds no certificate. A password reaches a server that signs
    users in through a reverse proxy that holds one, so the server listens
    on the loopback address only. With *trusted* networks, the networks
    of that proxy, it may listen on a network, because the transport then
    refuses each request from another address.
    """
    import ipaddress

    if not methods or host == "localhost" or trusted:
        return
    try:
        if ipaddress.ip_address(host.strip("[]")).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError(
        f"A server that signs users in with {', '.join(methods)} listens on this "
        "machine only, behind a reverse proxy that holds the certificate. "
        "Give --http 127.0.0.1:PORT, or name the networks of the proxy in "
        "trusted_proxy."
    )


def _trusted(networks: Sequence[str]) -> tuple[IPv4Network | IPv6Network, ...]:
    """Return the networks that *networks* names.

    Raise ``ValueError`` for a text that names no network.
    """
    import ipaddress

    found = []
    for text in networks:
        try:
            found.append(ipaddress.ip_network(text.strip(), strict=False))
        except ValueError:
            raise ValueError(
                f"trusted_proxy {text!r} is no network. Write one such as "
                "172.18.0.0/16."
            ) from None
    return tuple(found)


def _address(text: str) -> tuple[str, int]:
    """Split HOST:PORT, and read a bare PORT as one on the loopback address."""
    host, _, port = text.rpartition(":")
    if not port.isdigit():
        raise ValueError(f"Expected HOST:PORT for --http, got {text!r}.")
    return host or "127.0.0.1", int(port)


def client_meta(settings: Settings) -> dict[str, Any]:
    """Return what an editor on this machine reads from the handshake.

    ``keymap`` is the value of the option, which the VS Code extension
    takes while its own setting is ``auto``.
    """
    return {"keymap": settings.keymap}


def main(argv: list[str] | None = None, prog: str = "ish-mcp") -> int:
    """Run the MCP server on stdio, or over HTTP with ``--http``.

    Return an exit code. *prog* is the name the usage line shows, because
    ``ish mcp`` starts this server as well.
    """
    args = _parse(argv, prog)
    # Load numpy now with the count of threads, before any search does.
    cap_blas_threads()
    root = Path.cwd()
    # stdout carries the protocol, so every log line must go to stderr.
    setup_logging(color=False)
    settings = load_settings(start=root)
    setup_logging(verbosity=settings.verbosity, color=False)

    if args.http:
        _warn_of_a_tree_that_sets_sign_in(root)
    try:
        if args.http:
            address = _address(args.http)
            access = bootstrap.build_access(settings)
            trusted = _trusted(settings.trusted_proxy)
            _refuse_a_password_from_the_network(address[0], access.methods(), trusted)
            transport = HttpTransport(*address, access.admit, access, trusted=trusted)
        # Over HTTP, the tools read the sources option as they start.
        tools = IshTools(settings, root, over_http=bool(args.http))
        # The instructions name the files that the index leaves out.
        decided = Ish(root, settings=settings).settings
    except ValueError as exc:
        log.error("%s", exc)
        log.debug("Traceback:", exc_info=True)
        return 1

    if args.http:
        # Who called which tool shows at every verbosity.
        logging.getLogger("ish.audit").setLevel(logging.INFO)
    server = Server(
        SERVER_NAME,
        installed_version(),
        tools.tools(),
        agent_instructions(decided, over_http=bool(args.http)),
        # A client over HTTP is on another machine, with a config of its own.
        None if args.http else client_meta(settings),
    )
    # A client stops the server with SIGTERM, as the Stop of the Chat view
    # of VS Code does. The answer under way then stops the model it runs,
    # such as claude, on its way out, and the server closes its trees.
    with terminated_as_interrupt():
        try:
            tools.warm_reader()
            if args.http:
                server.serve_on(transport)
            else:
                # A server busy with an answer reads no end of its input,
                # so it also ends when its editor goes away.
                with parent_watched():
                    server.serve_on(StdioTransport(sys.stdin, sys.stdout))
        except KeyboardInterrupt:
            log.info("Interrupted")
        finally:
            tools.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

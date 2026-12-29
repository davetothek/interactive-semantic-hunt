"""The places a front end can read, and the way from one place to the next.

A place is a tree of this machine, or a server of ``remote`` or ``remotes``. The
window, the chat of the terminal, and the picker list the same places with
the same words, and remember the same trees.

``Places`` holds what a program of the terminal has open: one tree, the
client of each server it read, and the side that shows. Opening a place takes time,
so ``Places.open()`` runs on a thread and changes nothing. A program then
ends its app with a ``Switch``, and ``in_turn()`` starts the next app on
the new place in the same process. The picker and the chat of the terminal
run in turn on the same ``Places`` too, so no session closes between them.

This module imports no toolkit of a window or a terminal, and no adapter.
"""

import errno
import json
import logging
import os
import re
import stat
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from ish.application import named_servers
from ish.application.filters import Filters
from ish.application.progress import Progress, ProgressCallback
from ish.domain.address import shown_url
from ish.domain.match import Match
from ish.interfaces.format import cell_width, cut_left
from ish.interfaces.nothing import Nothing
from ish.interfaces.plain import plain_line
from ish.interfaces.refresher import Refresher
from ish.interfaces.vocabulary import THIS_MACHINE, host_of, sentence
from ish.paths import state_dir
from ish.settings import MCP_TOKEN_ENV_VAR, ConfigError, Settings

if TYPE_CHECKING:
    from ish.application.ports.chat_store import StoredChat
    from ish.application.ports.login import SignedIn
    from ish.interfaces.python.session import Reach

log = logging.getLogger(__name__)

# What a list says of the side of the server.
TEAM_SERVER = "Team server"

# The width of a path in the line that refuses it. A paste can hold any text.
REFUSED_CELLS = 200

# What a list says of a tree whose folder does not exist.
GONE = "Folder is gone"

# What a front end says when the person asks for a server and none is set.
NO_SERVER = (
    "No server is set. Set remote in the config file of the user, or ISH_REMOTE."
)

# What a front end says when several servers are set and none is chosen.
SEVERAL_SERVERS = "Several servers are set. Name one: {}."

# What a front end says of a name that no server has.
UNKNOWN_SERVER = "No server has the name {!r}. {}"

# What a chat of the server says when there is no tree to go to.
NO_TREE = "No tree is open on this machine. Open one with /tree PATH."

# The file of the trees opened last, in the state directory.
FILENAME = "trees.json"

# What /tree and /server say in a chat that a caller started on one place.
ONE_PLACE = "This chat has one place."

# How many trees the file keeps.
RECENT_TREES = 8

# How many cells the folder of a tree gets in a list.
PLACE_CELLS = 40


# ----------------------------------------------------------------------
# Words
# ----------------------------------------------------------------------


def needs_login(exc: BaseException | str) -> bool:
    """Return True when *exc* says the person must sign in to the server.

    The client of a server names ``ish remote login`` in each error that
    a sign-in mends: no token yet, and a login the server refused.
    """
    return "ish remote login" in str(exc)


def login_command(text: str) -> str:
    """Return the command that *text*, an error of a server, tells a person to run.

    Only for a text that ``needs_login`` accepts. The line of a server
    with a name holds the name.
    """
    found = re.search(r"ish remote login(?: --url [\w.-]*\w)?", text)
    return found[0] if found else "ish remote login"


def short_path(path: Path) -> str:
    """Return *path* with the home directory written as ``~``."""
    try:
        home = Path.home()
    except RuntimeError:
        # A user with no home directory, such as the one of a container.
        return str(path)
    if path == home or path.is_relative_to(home):
        return "~/" + str(path.relative_to(home)) if path != home else "~"
    return str(path)


@dataclass(frozen=True)
class Place:
    """A tree of this machine, or the server at a URL.

    *key* is the path of the tree or the URL of the server, as ``place``
    of a session gives it. *called* is the name that ``remotes`` gives the
    server. It is only a word to show, so it takes no part in a comparison.
    """

    key: str
    called: str = field(default="", compare=False)

    @property
    def host(self) -> str | None:
        """Return the name of the server, or None for a tree of this machine."""
        host = host_of(self.key)
        return host if host is None else self.called or host

    @property
    def path(self) -> Path:
        """Return the folder of a tree of this machine."""
        return Path(self.key)

    @property
    def name(self) -> str:
        """Return the name that a list shows: of the server, or of the folder."""
        return plain_line(self.host or self.path.name or self.key)

    @property
    def opening(self) -> str:
        """Return what a status line says while the place opens."""
        return f"{'opening' if self.host is None else 'connecting to'} {self.name}…"


class Placed(Protocol):
    """A session, of which this module needs the place alone."""

    @property
    def place(self) -> str:
        """Return the path of the tree, or the URL of the server."""
        ...


def of(session: Placed) -> Place:
    """Return the place that *session* reads."""
    return Place(session.place, getattr(session, "called", ""))


def servers_of(settings: Settings) -> list[Place]:
    """Return each server that *settings* names, as a place."""
    found = named_servers.servers(settings.remote, settings.remotes)
    return [Place(server.url, server.name) for server in found]


class NoServer(Exception):
    """A name chooses no server. The text says why, for a person."""


def server_among(servers: Sequence[Place], remote: str, name: str = "") -> Place:
    """Return the server of *servers* that *name* chooses.

    With no *name*, return the one at *remote*, or else the only one. Raise
    ``NoServer`` with one line for a person when that chooses none.
    """
    if not servers:
        raise NoServer(NO_SERVER)
    wanted = [place for place in servers if place.host == name]
    if not name:
        wanted = [place for place in servers if place.key == remote]
        wanted = wanted or list(servers if len(servers) == 1 else ())
    if wanted:
        return wanted[0]
    names = ", ".join(place.name for place in servers)
    if name:
        known = f"Name one of: {names}."
        raise NoServer(plain_line(UNKNOWN_SERVER.format(name, known)))
    raise NoServer(SEVERAL_SERVERS.format(names))


class NoFolder(Exception):
    """A path names no folder that this program can read. The text says why."""


def folder_at(path: str | Path) -> Path:
    """Return the folder at *path*, which can start with a ``~``, in full.

    Raise ``NoFolder`` with one line for a person when there is none. A
    typed path can hold anything, and a window must outlive each of them.
    """
    shown = cut_left(plain_line(str(path)), REFUSED_CELLS)
    try:
        folder = Path(path).expanduser().resolve()
        found = os.stat(folder)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise NoFolder(f"{shown} is no folder.") from exc
    except OSError as exc:
        why = exc.strerror or exc
        raise NoFolder(plain_line(f"Cannot read {shown}: {why}.")) from exc
    except (RuntimeError, ValueError) as exc:
        # A "~" of a user that this machine does not know, and a null character.
        why = str(exc).rstrip(".")
        raise NoFolder(plain_line(f"Cannot read {shown}: {why}.")) from exc
    if not stat.S_ISDIR(found.st_mode):
        raise NoFolder(f"{shown} is no folder.")
    if not os.access(folder, os.R_OK | os.X_OK):
        raise NoFolder(f"Cannot read {shown}: {os.strerror(errno.EACCES)}.")
    return folder


def tree_at(path: str) -> Place:
    """Return the tree at *path*, as a person types it, or raise ``NoFolder``."""
    return Place(str(folder_at(path)))


def arrival(place: Place, left: Place, *, kept: bool, list_with: str) -> str:
    """Return what a chat says first at *place*, once the person left *left*.

    *kept* says that the chat of *left* is kept, and *list_with* names
    the key or the command that lists it there.
    """
    told = f"Reading {place.name}."
    if kept:
        told += f" The chat of {left.name} is kept: {list_with} lists it there."
    return plain_line(told)


def why_not(place: Place, exc: BaseException) -> str:
    """Return why *place* did not open, as one line for a person.

    A missing login shows the text of the client, which names the command
    to run. A server that stayed silent gives a line of its own. No text
    names the user or the query of the URL.
    """
    return _told(place, exc, f"Cannot open {place.name}")


def not_searched(place: Place, exc: BaseException) -> str:
    """Return why a search of *place* failed, as one line, as ``why_not`` does."""
    return _told(place, exc, "The search failed")


def _told(place: Place, exc: BaseException, lead: str) -> str:
    """Return the text of *exc* for a person, after *lead* when it needs one."""
    text = str(exc)
    if place.host is not None:
        text = text.replace(place.key, shown_url(place.key))
        if needs_login(text):
            return plain_line(text)
        silence = _silence(exc)
        if silence:
            return plain_line(f"{place.name} did not answer: {silence}")
    return plain_line(f"{lead}: {text}")


def _silence(exc: BaseException) -> str:
    """Return the reason of the timeout that *exc* comes from, or empty."""
    cause: BaseException | None = exc
    while cause is not None:
        for one in (cause, getattr(cause, "reason", None)):
            if isinstance(one, TimeoutError):
                return str(one) or "timed out"
        cause = cause.__cause__
    return ""


# ----------------------------------------------------------------------
# The list
# ----------------------------------------------------------------------


def listed(recent: Sequence[str], watched: Sequence[Path]) -> list[Path]:
    """Return the trees of this machine once each: the recent, then the watched."""
    return list(dict.fromkeys([*map(Path, recent), *watched]))


@dataclass(frozen=True)
class Row:
    """One place of a list, and whether it is the place that shows now."""

    place: Place
    open: bool = False

    def detail(self, note: str = "", cells: int | None = None) -> str:
        """Return what the list says beside the name: the side, where, and the state.

        *note* is what ``Places.notes()`` found out about the place, or
        empty. *cells* is the width that the line has. The folder gives
        way in a narrow line, because the state says what Enter does.
        """
        state = ["open"] if self.open else []
        if note:
            state.append(plain_line(note))
        if self.place.host is not None:
            return " · ".join([TEAM_SERVER, *state])
        side = sentence(THIS_MACHINE)
        room = PLACE_CELLS
        if cells is not None:
            room = min(room, cells - cell_width(" · ".join([side, "", *state])))
        parent = cut_left(plain_line(short_path(self.place.path.parent)), room)
        return " · ".join([side, *([parent] if parent else []), *state])


def rows(trees: Sequence[Path], servers: Sequence[Place], shown: Place) -> list[Row]:
    """Return a row for each of *trees*, then one for each of *servers*.

    *shown* is the place that the front end shows now.
    """
    found = [*(Place(str(tree)) for tree in trees), *servers]
    return [Row(place, place == shown) for place in found]


# ----------------------------------------------------------------------
# The trees opened last
# ----------------------------------------------------------------------


def recent_file() -> Path:
    """Return the file of the trees opened last."""
    return state_dir() / FILENAME


def recent(path: Path | None = None) -> list[str]:
    """Return the trees opened last, newest first.

    A file that is gone or damaged gives none. The list is not worth an
    error, because a missing one costs a person one path to type.
    """
    try:
        raw = json.loads((path or recent_file()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list) or not all(isinstance(tree, str) for tree in raw):
        return []
    return raw[:RECENT_TREES]


def adopt(trees: Sequence[str], path: Path | None = None) -> list[str]:
    """Return the trees opened last, and start an absent file from *trees*.

    Raise ``OSError`` when the file cannot be written.
    """
    file = path or recent_file()
    if trees and not file.exists():
        return _write(file, trees)
    return recent(file)


def remember(tree: str | Path, path: Path | None = None) -> list[str]:
    """Put *tree* first in the trees opened last, and return them.

    Read the file again first, because another front end can have changed
    it. Raise ``OSError`` when the file cannot be written.
    """
    file = path or recent_file()
    return _write(file, [str(tree), *(t for t in recent(file) if t != str(tree))])


def forget(tree: str | Path, path: Path | None = None) -> list[str]:
    """Drop *tree* from the trees opened last, and return them.

    Raise ``OSError`` when the file cannot be written.
    """
    file = path or recent_file()
    return _write(file, [t for t in recent(file) if t != str(tree)])


def _write(file: Path, trees: Sequence[str]) -> list[str]:
    """Replace *file* whole with the first of *trees*, and return those."""
    kept = list(trees)[:RECENT_TREES]
    file.parent.mkdir(parents=True, exist_ok=True)
    # Two programs can write at once, so each has a partial file of its own.
    part = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    part.write_text(json.dumps(kept, indent=2), encoding="utf-8")
    os.replace(part, file)
    return kept


class Known(NamedTuple):
    """The trees of ``watch_trees``, and why they are missing.

    *unread* is one sentence, or empty.
    """

    watched: Sequence[Path] = ()
    unread: str = ""


def _known_trees() -> Known:
    """Return the trees of ``watch_trees``.

    A config file with a mistake must not end a chat that works. So a list that
    does not read gives none, and the result says why.
    """
    from ish.interfaces.daemon_control import watched

    try:
        return Known(watched())
    except (ConfigError, OSError, RuntimeError, ValueError) as exc:
        # A "~" of a user that this machine does not know is a RuntimeError.
        said = plain_line(f"The list has no tree of watch_trees: {exc}")
        return Known(unread=said)


# ----------------------------------------------------------------------
# A search of either side
# ----------------------------------------------------------------------


def find(
    session: Any,
    text: str,
    limit: int,
    *,
    server: bool,
    ranked: bool,
) -> tuple[list[Match], int]:
    """Return the results of *session* for *text*, and how many there are in all.

    *server* says that *session* reads a server.
    *ranked* says that *text* holds words to search for, and not filters
    alone. With filters alone, a tree lists its chunks, and a server lists
    nothing.
    """
    if server:
        found = session.find(text, limit) if ranked else []
        return found, len(found)
    if ranked:
        found = list(session.search(text, limit))
        return found, len(found)
    chunks = session.chunks(text)
    return [Match(chunk, 0.0) for chunk in chunks[:limit]], len(chunks)


# ----------------------------------------------------------------------
# The refresh of an open tree
# ----------------------------------------------------------------------


def _nothing(*_arguments: object) -> None:
    """Do nothing, for an event that the listener has no use for."""


class _Listener:
    """The callbacks of one app, called in order on a thread of their own.

    A callback waits for the loop of its app. That thread is apart from
    the refresh, so an app that ends never holds the refresh back.
    """

    def __init__(
        self,
        refresh: "Refresh",
        on_step: ProgressCallback,
        on_ready: "Callable[[Reach], None]",
        on_error: Callable[[Exception], None],
        on_model_error: Callable[[Exception], None],
        before: Callable[[], None],
        name: str,
    ) -> None:
        self.closed = False
        # Set once the app showed what is stored, or listens no more.
        self.ready = threading.Event()
        self._refresh = refresh
        self._on_step = on_step
        self._on_ready = on_ready
        self._on_error = on_error
        self._on_model_error = on_model_error
        self._before = before
        # What the app got. An app that starts late missed all of it.
        self._step: Progress | None = None
        self._ended = False
        self._told_model = False
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)

    def close(self) -> None:
        """Give no event any more. Call it with the lock of the refresh held."""
        self.closed = True
        self.ready.set()

    def _run(self) -> None:
        self._give(self._before)
        self.ready.set()
        while (event := self._refresh.next_of(self)) is not None:
            self._give(*event)
        self._refresh.forget(self)

    def _give(self, call: Callable[..., None], *arguments: object) -> None:
        """Run *call*, and give its failure to ``on_error``.

        An app that ends refuses a call, so a failure of a closed listener
        is no news.
        """
        try:
            if not self.closed:
                call(*arguments)
        except Exception as exc:
            if self.closed:
                log.debug("A listener ended during a call: %s", exc)
                return
            try:
                self._on_error(exc)
            except Exception as refused:
                log.debug("A listener refused an error: %s", refused)

    def event(self) -> tuple[Any, ...] | None:
        """Return the next event that the app has not got, or None for no new one.

        A refresh that ended makes its last step old news. An app that
        reads slowly gets the newest step alone.
        """
        now = self._refresh
        if not self._ended:
            if now.error is not None:
                self._ended = True
                return self._on_error, now.error
            if now.reach is not None:
                self._ended = True
                return self._on_ready, now.reach
            if now.step is not None and now.step is not self._step:
                self._step = now.step
                return self._on_step, now.step
        if now.model_error is not None and not self._told_model:
            self._told_model = True
            return self._on_model_error, now.model_error
        return None


class Refresh:
    """The one refresh of an open tree, which each app on the tree listens to.

    ``start()`` and ``stop()`` have the shape of ``Refresher``, so an app
    takes either one. The refresh goes on while no app listens.
    """

    def __init__(self, session: Any) -> None:
        self._refresher = Refresher(session)
        self._changed = threading.Condition()
        self._thread: threading.Thread | None = None
        self._listeners: list[_Listener] = []
        # What the refresh came to so far.
        self.step: Progress | None = None
        self.reach: Reach | None = None
        self.error: Exception | None = None
        self.model_error: Exception | None = None

    def start(
        self,
        *,
        on_step: ProgressCallback,
        on_ready: "Callable[[Reach], None]",
        on_error: Callable[[Exception], None],
        on_model_error: Callable[[Exception], None] = _nothing,
        before: Callable[[], None] = _nothing,
        name: str = "ish-index",
    ) -> None:
        """Listen to the refresh, and start it at the first call.

        The refresh waits for the end of *before*, so the app shows what
        is stored first. A later call runs *before* too, and then gives
        what the app missed.
        """
        self.stop()
        listener = _Listener(
            self,
            on_step,
            on_ready,
            on_error,
            on_model_error,
            before,
            f"{name}-events",
        )
        with self._changed:
            self._listeners.append(listener)
        listener.thread.start()
        if self._thread is None:
            self._thread = self._refresher.start(
                on_step=partial(self._note, "step"),
                on_ready=partial(self._note, "reach"),
                on_error=partial(self._note, "error"),
                on_model_error=partial(self._note, "model_error"),
                before=partial(self._wait_for, listener.ready),
                name=name,
            )

    def stop(self) -> None:
        """End the listening of the app. The refresh goes on."""
        with self._changed:
            for listener in self._listeners:
                listener.close()
            self._changed.notify_all()

    def end(self, *, wait: bool = True) -> None:
        """End the refresh at its next step, and the listening.

        With *wait*, return only once no thread of the refresh and of its
        listeners uses the session. A program that ends does not wait.
        """
        self._refresher.stop()
        self.stop()
        with self._changed:
            threads = [listener.thread for listener in self._listeners]
        if self._thread is not None:
            threads.append(self._thread)
        for thread in threads if wait else []:
            thread.join()

    def next_of(self, listener: _Listener) -> tuple[Any, ...] | None:
        """Return the next event of *listener*, or None once it closed.

        Return the event and call nothing, so no callback runs while this
        holds the lock.
        """
        with self._changed:
            while not listener.closed:
                event = listener.event()
                if event is not None:
                    return event
                self._changed.wait()
        return None

    def forget(self, listener: _Listener) -> None:
        """Drop *listener*, whose thread ends now.

        Its callbacks hold the whole app, and the refresh of an open tree
        can last as long as the program.
        """
        with self._changed:
            self._listeners.remove(listener)

    def _wait_for(self, ready: threading.Event) -> None:
        """Wait until the app of *ready* showed what is stored, or closed.

        Take the event and not the listener, because the refresh keeps
        its argument until it ends.
        """
        ready.wait()

    def _note(self, name: str, value: object) -> None:
        """Keep *value* as what the refresh came to, and wake each listener."""
        with self._changed:
            setattr(self, name, value)
            self._changed.notify_all()


# ----------------------------------------------------------------------
# What is open, and what goes along
# ----------------------------------------------------------------------


class Joinable(Protocol):
    """A worker of an app, which ends after its last call."""

    def join(self) -> None:
        """Wait for the end of the last call."""
        ...


@dataclass
class Opened:
    """A place that is open: its session, and the filters that start a chat there.

    *refresh* is the refresh of a tree, or None for a server.
    """

    session: Any
    narrowing: Mapping[str, object] = field(default_factory=dict)
    refresh: Refresh | None = None
    # The workers of each app that read the session. A call of one of them
    # can still run after its app ended.
    workers: list[Joinable] = field(default_factory=list)

    @property
    def place(self) -> Place:
        """Return the place that is open."""
        return of(self.session)

    def leave(self) -> None:
        """End each user of the session, and close it.

        A session opens its stores again for a call that comes after the
        close. So the refresh ends first, then each worker, then the
        session closes.
        """
        if self.refresh is not None:
            self.refresh.end()
        for worker in self.workers:
            worker.join()
        self.session.close()


@dataclass(frozen=True)
class Kept:
    """What a place keeps while another place shows: its chat, and what steers it."""

    chat: "StoredChat | None" = None
    filters: Filters | None = None
    model: str = ""

    @property
    def left(self) -> bool:
        """Return True once the person left a chat of the place."""
        return self.filters is not None


@dataclass(frozen=True)
class Listed:
    """The results of a search as a picker showed them, for the way back to it.

    *marked* is the index of the marked one. *count* and *filters* are the
    texts beside the query. *why* says why there is no result, when there is none.
    """

    matches: tuple[Match, ...]
    marked: int
    count: str
    filters: str
    why: Nothing = Nothing("")


@dataclass(frozen=True)
class Carried:
    """What goes along from one app to the next, whatever the place.

    A None is a choice that the person left to the settings. *notice* is
    what the next app says first. *options* are those that F2 changed, and
    *found* is what the query of *text* found in the place that shows.
    """

    text: str = ""
    theme: str = ""
    normal: bool = False
    notice: str = ""
    side_percent: float | None = None
    stack_percent: float | None = None
    list_lines: int | None = None
    short_lines: int | None = None
    grown: bool | None = None
    large: bool = False
    grouped: bool | None = None
    preview: bool | None = None
    options: tuple[tuple[str, object], ...] = ()
    found: Listed | None = None


# What the first app of a program gets.
NOTHING = Carried()


@dataclass(frozen=True)
class Switch:
    """The value of an app that ends to show another place.

    *opened* is the place, open and tested. *workers* are the workers of
    the app that ends.
    """

    opened: Opened
    carried: Carried = NOTHING
    workers: tuple[Joinable, ...] = ()


@dataclass(frozen=True)
class ToSearch:
    """The value of a chat that ends to show the picker, on the place that shows.

    *carried* is for the next chat of the program.
    """

    carried: Carried = NOTHING
    workers: tuple[Joinable, ...] = ()


class Places:
    """What a program of the terminal has open, and the side that shows.

    *open_tree* opens the tree at a path, and *open_server* builds the
    client of the server at a URL. Both can raise. *servers* are the
    servers that are set, and *remote* is the URL of the one to read when
    the person names none. It is empty when there is no such server.
    *signed_in* reads the login of the server at a URL.
    """

    def __init__(
        self,
        shown: Opened,
        *,
        open_tree: Callable[[Path], Opened],
        open_server: Callable[[str], Opened],
        remote: str = "",
        servers: Sequence[Place] = (),
        signed_in: "Callable[[str], SignedIn | None]" = lambda _url: None,
        known: Callable[[], Known] = _known_trees,
    ) -> None:
        self.remote = remote
        self.servers = list(servers) or ([Place(remote)] if remote else [])
        self.shown = shown
        here = shown.place.host is None
        self.tree: Opened | None = shown if here else None
        # The client of each server that the program read, by its URL, and
        # the server that showed last.
        self._clients: dict[str, Opened] = {} if here else {shown.place.key: shown}
        self._last_server: Place | None = None if here else shown.place
        self._open_tree = open_tree
        self._open_server = open_server
        self._signed_in = signed_in
        self._known = known
        # Why the rows of the last call lack trees of ``watch_trees``, or empty.
        self.unread = ""
        self._kept: dict[str, Kept] = {}

    @property
    def place(self) -> Place:
        """Return the place that shows."""
        return self.shown.place

    @property
    def other(self) -> Place | None:
        """Return the place on the other side, or None when there is none.

        From this machine it is the server that showed last, or else the
        one to read when the person names none. From a server it is the
        open tree, or else the tree opened last.
        """
        if self.place.host is None:
            try:
                return self._last_server or self.server_at()
            except NoServer:
                return None
        if self.tree is not None:
            return self.tree.place
        last = recent()
        return Place(last[0]) if last else None

    @property
    def no_other(self) -> str:
        """Return what to say when there is no place on the other side."""
        if self.place.host is not None:
            return NO_TREE
        try:
            self.server_at()
        except NoServer as exc:
            return str(exc)
        return ""

    def server_at(self, name: str = "") -> Place:
        """Return the server that *name* chooses, as ``server_among`` does."""
        return server_among(self.servers, self.remote, name)

    def rows(self) -> list[Row]:
        """Return each place that the person can choose, the open tree first.

        ``unread`` then says which trees the rows lack, for the front end
        to show with them.
        """
        watched, self.unread = self._known()
        first = [] if self.tree is None else [self.tree.place.key]
        trees = listed([*first, *recent()], watched)
        return rows(trees, self.servers, self.place)

    def notes(self, found: Sequence[Row]) -> dict[str, str]:
        """Return the state of each place of *found* that has one to tell, by its key.

        A folder on a slow disk can hold this for a while, so call it on
        a thread.
        """
        said: dict[str, str] = {}
        for row in found:
            place = row.place
            if place.host is not None:
                said[place.key] = self._login_note(place)
            elif not os.path.isdir(place.path):
                said[place.key] = GONE
        return said

    def _login_note(self, place: Place) -> str:
        """Return whether this machine is signed in to *place*, and until when."""
        try:
            signed = self._signed_in(place.key)
        except Exception as exc:
            return f"cannot read the login: {exc}"
        if signed is not None:
            until = time.strftime("%Y-%m-%d %H:%M", time.localtime(signed.expires))
            return f"signed in as {signed.user} until {until}"
        # A token of the environment signs in too, and names no user.
        variable = named_servers.token_variable(MCP_TOKEN_ENV_VAR, place.called)
        return "" if os.environ.get(variable) else "not signed in"

    def open(self, place: Place) -> Opened:
        """Return *place*, open and tested. Change nothing here, and run on a thread.

        A place that is open already needs no work. Raise what stopped a
        place that does not open.
        """
        if place.host is not None:
            return self._connect(place)
        if self.tree is not None and self.tree.place == place:
            return self.tree
        opened = self._open_tree(place.path)
        try:
            opened.session.reach()
            opened.session.held()
        except BaseException:
            opened.session.close()
            raise
        return opened

    def _connect(self, place: Place) -> Opened:
        """Return the client of the server *place*, once it answered one request.

        A client that the server refuses for its login is built once
        more, because the person can have signed in since.
        """
        known = self._clients.get(place.key)
        opened = known or self._open_server(place.key)
        try:
            opened.session.read("index_status", {})
        except Exception as exc:
            if known is None or not needs_login(exc):
                raise
            opened = self._open_server(place.key)
            opened.session.read("index_status", {})
        return opened

    def drop(self, opened: Opened) -> None:
        """Close *opened* when it is a tree that nobody wants."""
        if opened.place.host is None and opened is not self.tree:
            opened.leave()

    def keep(self, kept: Kept) -> None:
        """Keep *kept* for the place that shows, until the program ends."""
        self._kept[self.place.key] = kept

    @property
    def kept(self) -> Kept:
        """Return what the place that shows kept, or an empty ``Kept``."""
        return self._kept.get(self.place.key, Kept())

    def arrive(self, switch: Switch) -> Opened | None:
        """Show the place of *switch*, and return the tree that the person left.

        A change of the side leaves no tree. Remember a tree that opens.
        """
        self.shown.workers.extend(switch.workers)
        left = None
        if switch.opened.place.host is not None:
            self._last_server = switch.opened.place
            self._clients[switch.opened.place.key] = switch.opened
        elif self.tree is not switch.opened:
            # The tree that the person leaves stays in the list, below the new one.
            self.remember_tree()
            left, self.tree = self.tree, switch.opened
            self.remember_tree()
        self.shown = switch.opened
        return left

    def remember_tree(self) -> None:
        """Put the open tree first in the trees opened last.

        A program can start on one file, which is no tree to open again.
        """
        if self.tree is None or os.path.isfile(self.tree.place.path):
            return
        try:
            remember(self.tree.place.key)
        except OSError as exc:
            log.warning("Cannot remember the tree: %s", exc)

    def close(self) -> None:
        """Close the open tree, as the program ends. Wait for no thread."""
        if self.tree is not None:
            if self.tree.refresh is not None:
                self.tree.refresh.end(wait=False)
            self.tree.session.close()


def in_turn(
    places: Places, run: Callable[[Carried], Any], carried: Carried = NOTHING
) -> Any:
    """Run an app on each place in turn, until one ends with no ``Switch``.

    Return the value of the last app. *run* starts an app on the place
    that *places* shows, with what the app before it carried along. The
    first one gets *carried*. Close a tree that the person left on a
    thread, because its refresh can still wait for the embedder.
    """
    while isinstance(result := run(carried), Switch):
        left = places.arrive(result)
        if left is not None:
            threading.Thread(target=left.leave, name="ish-leave", daemon=True).start()
        carried = result.carried
    return result

"""The words and keys that the picker, the chat, and the window share.

Each front end draws its own screen. All of them take from here what to
call the state of an index and the side that a search reads, the actions
that every screen answers, and the order and the label of each. A person
who learns one screen reads the next one at once. A front end that
starts a sentence with one of these words calls ``sentence()``.
"""

import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from ish.application import named_servers
from ish.application.freshness import Freshness, State, last_check
from ish.application.ports.daemon import Phase, TreeState
from ish.application.problems import text_of
from ish.application.progress import Progress
from ish.application.stored import named_trees
from ish.interfaces import processes
from ish.settings import Settings


class Index(StrEnum):
    """The state of the index of a tree, with the one text that names it.

    ``WAITING`` is an index whose refresh by the daemon comes later.
    ``UP_TO_DATE`` is an index that a refresh just finished, or that somebody checked
    a short time ago. ``INDEXED`` is an index that exists, and that is old. ``LEFT``
    is an index that this ish must not write, and that a search still reads.
    """

    OPENING = "opening the index"
    REFRESHING = "refreshing"
    WAITING = "waiting"
    UP_TO_DATE = "up to date"
    INDEXED = "indexed"
    PARTIAL = "partial"
    LEFT = "left as it is"
    NO_INDEX = "no index"
    FAILED = "index failed"


class Reached(Protocol):
    """What a read of a tree reaches, as ``Reach`` of the session says it."""

    @property
    def partial(self) -> bool:
        """Return True for an answer from the sources beside a tree."""
        ...

    @property
    def empty(self) -> bool:
        """Return True when a read of the tree reaches no index."""
        ...

    @property
    def left(self) -> str | None:
        """Return why the refresh left the index as it is, or None."""
        ...

    @property
    def freshness(self) -> Freshness | None:
        """Return how fresh the index is, or None when nobody can tell."""
        ...


# The side of a tree that this machine holds.
THIS_MACHINE = "this machine"

# The side that a window names before the person has set a server.
A_SERVER = "server"


def index_words(state: Index) -> str:
    """Return the text of *state*, in lower case."""
    return state.value


def state_of(reach: Reached) -> Index:
    """Return the state of the index that a read reaches, once its refresh ended."""
    if reach.empty:
        return Index.NO_INDEX
    if reach.partial:
        return Index.PARTIAL
    if reach.left is not None:
        return Index.LEFT
    return (
        Index.UP_TO_DATE
        if reach.freshness is None
        else _IN_WORDS[reach.freshness.state]
    )


_IN_WORDS = {
    State.CURRENT: Index.UP_TO_DATE,
    State.BEHIND: Index.INDEXED,
    State.REFRESHING: Index.REFRESHING,
    State.LEFT: Index.LEFT,
    State.FAILED: Index.FAILED,
    State.HELD: Index.WAITING,
}


def words_of(state: State) -> str:
    """Return the text of an index that is *state*, in lower case."""
    return index_words(_IN_WORDS[state])


def state_in_daemon(state: TreeState) -> Index:
    """Return the state of an index that the daemon keeps, as *state* gives it.

    The daemon has not finished a round of an index with no check, so that index
    waits too.
    """
    if state.phase is Phase.REFRESHING:
        return Index.REFRESHING
    if state.phase is Phase.WAITING:
        return Index.WAITING
    if state.problem is not None:
        return Index.FAILED
    return Index.WAITING if state.checked is None else Index.UP_TO_DATE


def words_of_freshness(state: State) -> Index:
    """Return what to call an index whose freshness is *state*."""
    return _IN_WORDS[state]


def index_line(state: TreeState, words: Index, now: float) -> str:
    """Return one index as a line: its tree, then ``state_line()``."""
    return f"{processes.shown(state.tree)}  {state_line(state, words, now)}"


def state_line(state: TreeState, words: Index, now: float) -> str:
    """Return the state of one index, its last check, and its problem.

    *words* name the state, because only the caller knows whether a daemon runs.
    """
    said = index_words(words)
    if state.phase is Phase.REFRESHING and state.stage is not None:
        step = str(Progress(state.stage, state.done, state.total, state.reused))
        said += f" ({step})" if step else ""
    if state.behind:
        ahead = [Path(processes.shown(tree)) for tree in state.behind]
        said += f" for {named_trees(ahead)}"
    line = f"{said}, last check {last_check([state.checked], now)}"
    if state.problem is not None:
        line += f". The last refresh failed: {text_of(state.problem)}"
    return line


_STARTERS = {
    "service": "the service of the user",
    "person": "a person",
    "host": "another program",
}


def starter_words(started_by: str) -> str:
    """Return who started the daemon, from ``DaemonState.started_by``."""
    return _STARTERS.get(started_by, started_by)


# The user part of an address, with its password: ``user:secret@``.
_USER_PART = re.compile(r"(?<=//)[^/@?#]*@")


def server_name(url: str) -> str:
    """Return the name of the server at *url*: its host, and its port when it has one.

    Write an IPv6 host in brackets, as a URL does. Never include the user
    part or a password of the address. An address with no host, such as
    ``file:///tree``, or one that cannot be read, gives itself without
    its user part.
    """
    try:
        parts = urlparse(url if "://" in url else f"//{url}")
        host = parts.hostname
        try:
            port = parts.port
        except ValueError:
            port = None
    except ValueError:
        return _USER_PART.sub("", url)
    if not host:
        return _USER_PART.sub("", url)
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port}" if port else host


def name_of_server(settings: Settings) -> str:
    """Return what a person calls the server that ``remote`` chooses.

    It is the name that ``remotes`` gives the server, or else its host.
    """
    named = named_servers.name_of(settings.remote, settings.remotes)
    return named or server_name(settings.remote)


def signs_in_at(settings: Settings) -> str:
    """Return the server that ``remote`` chooses, for a line that asks a password.

    It always shows the host, so a person sees where the password goes.
    """
    host = server_name(settings.remote)
    named = name_of_server(settings)
    return host if named == host else f"{named} ({host})"


def host_of(place: str) -> str | None:
    """Return the name of the server that *place* names, or None for a path."""
    if "://" not in place:
        return None
    return server_name(place)


def side_words(host: str | None) -> str:
    """Return the name of the side that a search reads.

    *host* is the name of the server, or None for this machine.
    """
    return THIS_MACHINE if host is None else host


def sentence(words: str) -> str:
    """Return *words* with a capital letter, as a label or a pill starts."""
    return words[:1].upper() + words[1:]


class Shared(StrEnum):
    """An action that a front end may answer.

    A front end binds the actions it has. The chat of the terminal binds
    no key to finish a filter word, so its bar leaves that action out.
    """

    OPEN = "open"
    COPY = "copy"
    ASK = "ask"
    COMPLETE = "complete"
    KEYS = "keys"


# The order of the shared actions in a key bar and in the list of keys.
# A new front end reads this order and does not copy it.
SHARED = tuple(Shared)

# The keys that ask, in a terminal and in the window. A terminal sends
# ctrl+l as one byte. Some terminals and desktops keep alt+enter for
# themselves, so a terminal names ctrl+l first.
ASK_KEYS_TERMINAL = "ctrl+l, alt+enter"
ASK_KEYS_WINDOW = "alt+Enter"

# The key that makes the question field of a chat large, and small again, in
# every front end with a chat. Enter sends the question in both sizes.
LARGE_KEY = "ctrl+g"
LARGE_BAR = "large"
LARGE_HELP = "make the question field large, or small again"

# The key that goes from the chat of the terminal back to the search. ctrl+p is one
# byte in every terminal and in tmux, edits no question, and Neovim passes it on.
SEARCH_KEY = "ctrl+p"
SEARCH_COMMAND = "/search"
SEARCH_BAR = "search"
SEARCH_HELP = "go back to the search"

# What the key that asks does in a search with no words, once the person left a chat.
CHAT_BAR = "chat"
BACK_TO_CHAT_HELP = "go back to the chat that you left, from a query with no words"

# What the empty query field of a search says. It names each filter word by
# an example, so a person learns them with no list of keys.
SEARCH_PLACEHOLDER = "Search, or narrow with lang:cpp type:doc under:/src/"

# The actions whose key bar shows the first of their keys alone.
FIRST_KEY_ONLY = frozenset({Shared.ASK, Shared.KEYS})


def nothing_to_ask(keys: str) -> str:
    """Return what a front end says when a query has no word to ask about.

    *keys* names the keys that ask.
    """
    return f"Add words to the query first. {keys} asks about them."


# What a key bar says of each shared action.
BAR_LABELS = {
    Shared.OPEN: "open",
    Shared.COPY: "copy",
    Shared.ASK: "ask",
    Shared.COMPLETE: "complete",
    Shared.KEYS: "keys",
}

# What a key bar says of the key that opens a result whose original is a web page.
PAGE_BAR = "open page"

# What the list of keys says of each shared action.
HELP_LABELS = {
    Shared.OPEN: "open the highlighted result or source",
    Shared.COPY: "copy the place of the result, as path:line",
    Shared.ASK: "ask the question or the query, and read the answer in the chat",
    Shared.COMPLETE: "finish a filter word",
    Shared.KEYS: "show these keys",
}


class ChatAction(StrEnum):
    """An action of a chat, in the order of its key bar, after the shared ones.

    The value is its label in the bar and on a button.
    """

    STOP = "stop"
    COMMANDS = "commands"
    CHATS = "chats"
    NEW = "new"
    FILTERS = "filters"
    COPY_ANSWER = "copy answer"
    LARGE = LARGE_BAR


# What the list of keys says of each action of a chat.
CHAT_HELP = {
    ChatAction.STOP: "stop the answer that runs",
    ChatAction.COMMANDS: "list the commands of the chat",
    ChatAction.CHATS: "list the kept chats, to open, pin, or delete one",
    ChatAction.NEW: "start a new chat",
    ChatAction.FILTERS: "filter the next questions by type and label",
    ChatAction.COPY_ANSWER: "copy the last answer",
    ChatAction.LARGE: LARGE_HELP,
}


class HelpGroup(StrEnum):
    """The heading of a part of the list of keys, in the order of the list."""

    QUERY = "Query"
    QUESTION = "Question"
    RESULTS = "Results"
    SOURCES = "Sources"
    PREVIEW = "Preview"
    CHATS = "Chats"
    VIEW = "View"
    NORMAL = "Normal mode"


def copied(what: str) -> str:
    """Return what a front end says once *what*, such as ``rows.py:68``, is copied."""
    return f"Copied {what}"


def copies_the_command(key: str) -> str:
    """Return what a front end says of *key* below a text that names a command."""
    return f"{key} copies the command."


def counted(count: int, noun: str) -> str:
    """Return *count* with its *noun*, such as ``28 results`` or ``1 result``."""
    return f"{count:,} {noun}" if count == 1 else f"{count:,} {noun}s"


def bar_key(key: str) -> str:
    """Return *key*, as the list of keys writes it, in the short form of a key bar.

    ``ctrl+y`` becomes ``^y``, ``enter`` becomes ``↵``, and a list of keys
    such as ``f1, ctrl+/`` becomes ``f1 ^/``.
    """
    return key.replace("ctrl+", "^").replace("enter", "↵").replace(", ", " ")


def shared_bar(keys: Mapping[Shared, str]) -> list[tuple[str, str]]:
    """Return each shared action that *keys* binds, as a key and its bar label.

    *keys* gives the text of the key of each action a front end answers
    in its current mode, as the list of keys writes it. The result
    follows ``SHARED``.
    """
    return [
        (
            bar_key(
                keys[action].split(", ")[0]
                if action in FIRST_KEY_ONLY
                else keys[action]
            ),
            BAR_LABELS[action],
        )
        for action in SHARED
        if action in keys
    ]


def shared_help(keys: Mapping[Shared, str]) -> list[tuple[str, str]]:
    """Return each shared action that *keys* binds, as a key and its help text."""
    return [(keys[action], HELP_LABELS[action]) for action in SHARED if action in keys]

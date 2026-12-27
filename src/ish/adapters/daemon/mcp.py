"""Call the daemon over a channel, as MCP with one JSON message a line.

Each call has a connection of its own, so an ``index`` call of an hour holds no
other call of the program. One more connection stays open while the program
follows trees, and one thread reads it.

A call that gets no answer raises ``NoDaemon``. ``Absence`` names each reason.
"""

import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from ish.adapters._mcp import INITIALIZED, opening, request_of
from ish.application.ports import daemon as messages
from ish.application.ports.channel import (
    Channel,
    ChannelClosed,
    DaemonRecord,
    LineTooLong,
    Unreachable,
)
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    Line,
    NoDaemon,
    StateCallback,
    StopReason,
    TreeState,
)

log = logging.getLogger(__name__)

FIND_SECONDS = 5.0
"""How long to look for a daemon that holds the lock. It can be starting."""

LOOK_SECONDS = 0.1
"""The time between two such looks."""

HANDSHAKE_SECONDS = 2.0
"""How long the daemon has to answer ``initialize``."""

CALL_SECONDS = 5.0
"""How long it has to answer a call that waits for no refresh."""

INDEX_SECONDS = 30.0
"""The longest silence of an ``index`` call that waits. A daemon speaks each 5 s."""


class _Talk:
    """One connection to the daemon of *record*. It carries one call."""

    def __init__(
        self, channel: Channel, record: DaemonRecord, clock: Callable[[], float]
    ) -> None:
        self._channel = channel
        self.record = record
        self._clock = clock
        # The states that a follower gets before those that come.
        self.first: list[TreeState] = []

    def close(self) -> None:
        self._channel.close()

    def open(self) -> Path:
        """Make the handshake. Return the directory of the indexes of the daemon."""
        hello = self._ask(1, "initialize", opening(), HANDSHAKE_SECONDS)
        self._send(INITIALIZED)
        return self._part(hello, "_meta", "index", read=Path)

    def call(
        self,
        name: str,
        given: dict[str, Any],
        seconds: float,
        on_state: StateCallback | None,
    ) -> Line:
        """Return the ``_meta`` of the reply. Give *on_state* each state before it.

        Wait *seconds* from the last sign of the daemon.
        """
        params = {"name": name, "arguments": given}
        result = self._ask(2, "tools/call", params, seconds, on_state)
        if self._part(result, "isError", read=bool):
            said = self._part(result, "content", 0, "text", read=str)
            raise NoDaemon(Absence.REFUSED, {"said": said})
        return self._part(result, "_meta", read=dict)

    def states(self) -> Iterator[TreeState]:
        """Give each state of the trees that this connection watches."""
        yield from self.first
        while True:
            message = self._next(None)
            if message.get("method") == messages.STATE:
                yield self._part(message, "params", "state", read=messages.state_of)

    def states_in(self, reply: Line) -> list[TreeState]:
        """Return the state of each tree in *reply*."""
        return self._part(reply, "trees", read=_states)

    def daemon_in(self, reply: Line) -> DaemonState:
        """Return the daemon that *reply* describes, with its trees."""
        trees = self.states_in(reply)
        read = partial(messages.daemon_of, trees=trees)
        return self._part(reply, "daemon", read=read)

    def _ask(
        self,
        number: int,
        method: str,
        params: dict[str, Any],
        seconds: float,
        on_state: StateCallback | None = None,
    ) -> Line:
        self._send(request_of(number, method, params))
        end = self._clock() + seconds
        while True:
            message = self._next(end, seconds)
            if message.get("id") == number:
                return self._part(message, "result", read=dict)
            if message.get("method") == messages.PROGRESS:
                if on_state is not None:
                    keys = ("params", "_meta", "state")
                    on_state(self._part(message, *keys, read=messages.state_of))
                end = self._clock() + seconds

    def _send(self, message: Line) -> None:
        # A daemon can say why it closes before it reads. So read that first.
        with contextlib.suppress(ChannelClosed):
            self._channel.send(json.dumps(message))

    def _next(self, end: float | None, seconds: float = 0.0) -> Line:
        """Return the next message, or raise when it says that no reply comes."""
        left = None if end is None else end - self._clock()
        try:
            late = left is not None and left < 0
            line = None if late else self._channel.receive(left)
        except ChannelClosed:
            raise self._absent(Absence.LOST) from None
        except LineTooLong:
            raise self._absent(Absence.SILENT) from None
        if line is None:
            raise self._absent(Absence.SILENT, seconds=f"{seconds:g}")
        message = self._part(line, read=lambda text: dict(json.loads(text)))
        if message.get("method") == messages.STOPPING:
            reason = self._part(message, "params", "reason", read=str)
            raise NoDaemon(Absence.STOPPING, {"reason": reason})
        if "error" in message:
            error = self._part(message, "error", read=dict)
            if error.get("code") == messages.FULL:
                raise NoDaemon(Absence.FULL)
            raise NoDaemon(Absence.REFUSED, {"said": str(error.get("message"))})
        return message

    def _part[T](self, found: Any, *keys: str | int, read: Callable[[Any], T]) -> T:
        """Return what *read* makes of the part of *found* at *keys*.

        A form that ish cannot read is no reply.
        """
        try:
            for key in keys:
                found = found[key]
            return read(found)
        except (LookupError, TypeError, ValueError, AttributeError, RecursionError):
            raise self._absent(Absence.SILENT) from None

    def _absent(self, kind: Absence, **fields: str) -> NoDaemon:
        return NoDaemon(kind, {"pid": str(self.record.pid), **fields})


class McpDaemon:
    """The daemon of the user, which a program finds again for each call.

    *find* gives the record of the daemon, *connect* opens a channel to its
    address, and *runs* says whether a daemon holds the lock. With *index*, take
    only the daemon that writes the indexes in that directory.

    Any thread can make a call, also while another one waits.
    """

    def __init__(
        self,
        find: Callable[[], DaemonRecord | None],
        connect: Callable[[str], Channel],
        runs: Callable[[], bool],
        index: Path | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        pause: Callable[[float], object] | None = None,
    ) -> None:
        self._find = find
        self._connect = connect
        self._runs = runs
        self._index = index
        self._clock = clock
        self._closed = threading.Event()
        self._pause = pause or self._closed.wait
        # Guards what follows it. No thread waits or calls a program under it.
        self._lock = threading.Lock()
        self._open: set[_Talk] = set()
        self._followed: dict[Path, StateCallback] = {}
        self._link: _Talk | None = None
        self._follows = False
        # One thread at a time changes what the connection of the follower watches.
        self._turn = threading.Lock()

    def watch(
        self, trees: Sequence[Path], on_state: StateCallback | None = None
    ) -> list[TreeState]:
        """Say that somebody uses *trees*, and return the state of each."""
        if on_state is None:
            return self._call("watch", _named(trees), _Talk.states_in)
        with self._turn:
            with self._lock:
                followed = {**self._followed, **dict.fromkeys(trees, on_state)}
            # The daemon follows for a connection, so the new one watches each tree.
            named = _named(list(followed))
            talk, states = self._begin("watch", named, _Talk.states_in)
            # The new connection misses what the old one still holds.
            talk.first = [state for state in states if state.tree not in trees]
            with self._lock:
                before, self._link = self._link, talk
                self._followed = followed
                starts, self._follows = not self._follows, True
            if before is not None:
                self._drop(before)
            if starts:
                name = "ish-daemon-states"
                threading.Thread(target=self._follow, name=name, daemon=True).start()
            return [state for state in states if state.tree in trees]

    def unwatch(self, trees: Sequence[Path]) -> None:
        """End the use of *trees*, and give no more state of them."""
        with self._turn:
            link = None
            with self._lock:
                for tree in trees:
                    self._followed.pop(tree, None)
                if not self._followed:
                    link, self._link = self._link, None
            if link is not None:
                self._drop(link)
            self._call("unwatch", _named(trees), _nothing)

    def index(
        self,
        trees: Sequence[Path],
        *,
        create: bool = True,
        reindex: bool = False,
        wait: bool = True,
        on_state: StateCallback | None = None,
    ) -> list[TreeState]:
        """Refresh the index of each of *trees*, and return the state of each.

        *on_state* runs on the thread of the caller. An error of it ends the
        call, and the daemon goes on.
        """
        given = {
            **_named(trees),
            "create": create,
            "reindex": reindex,
            "wait": wait,
        }
        seconds = INDEX_SECONDS if wait else CALL_SECONDS
        states = self._call("index", given, _Talk.states_in, seconds, on_state)
        if on_state is not None:
            # The reply alone holds the end of the last round.
            for state in states:
                on_state(state)
        return states

    def status(self, trees: Sequence[Path] | None = None) -> DaemonState:
        """Return the state of the daemon and of *trees*."""
        given = {} if trees is None else _named(trees)
        return self._call("status", given, _Talk.daemon_in)

    def stop(self, reason: StopReason) -> None:
        """Ask the daemon to end now. Do nothing when it already ends."""
        try:
            # Another daemon that runs by then is not the one to stop.
            given = {"reason": reason.value}
            talk, _none = self._begin("stop", given, _nothing, again=False)
        except NoDaemon as exc:
            if exc.kind is not Absence.STOPPING:
                raise
        else:
            self._drop(talk)

    def close(self) -> None:
        """End each call and each connection."""
        self._closed.set()
        with self._lock:
            self._followed.clear()
            talks = list(self._open)
        for talk in talks:
            self._drop(talk)

    def _call[T](
        self,
        name: str,
        given: dict[str, Any],
        read: Callable[[_Talk, Line], T],
        seconds: float = CALL_SECONDS,
        on_state: StateCallback | None = None,
    ) -> T:
        """Make one call, and return what *read* finds in the reply."""
        talk, found = self._begin(name, given, read, seconds, on_state)
        self._drop(talk)
        return found

    def _begin[T](
        self,
        name: str,
        given: dict[str, Any],
        read: Callable[[_Talk, Line], T],
        seconds: float = CALL_SECONDS,
        on_state: StateCallback | None = None,
        *,
        again: bool = True,
    ) -> tuple[_Talk, T]:
        """Make one call. Return its open connection, and what *read* finds.

        When the daemon dies meanwhile, send the call once more, and only to
        another daemon. With no *again*, never do so.
        """

        def answer(talk: _Talk) -> tuple[_Talk, T]:
            return talk, self._answer(talk, name, given, read, seconds, on_state)

        talk = self._reach()
        try:
            return answer(talk)
        except NoDaemon as exc:
            if exc.kind is not Absence.LOST or not again:
                raise
            lost = exc
        try:
            other = self._reach()
        except NoDaemon:
            raise lost from None
        if other.record == talk.record:
            self._drop(other)
            raise lost
        return answer(other)

    def _answer[T](
        self,
        talk: _Talk,
        name: str,
        given: dict[str, Any],
        read: Callable[[_Talk, Line], T],
        seconds: float,
        on_state: StateCallback | None,
    ) -> T:
        """Return what the reply to one call holds. Close *talk* when there is none."""
        try:
            index = talk.open()
            if self._index is not None and index != self._index:
                fields = {"index": str(index), "own": str(self._index)}
                raise NoDaemon(Absence.ELSEWHERE, fields)
            return read(talk, talk.call(name, given, seconds, on_state))
        except BaseException as exc:
            self._drop(talk)
            if isinstance(exc, NoDaemon) and self._closed.is_set():
                raise NoDaemon(Absence.CLOSED) from None
            raise

    def _reach(self) -> _Talk:
        """Connect to the daemon that runs, or say why not.

        This only finds one. ``Absence.NONE`` is the one answer after which a
        program can start a daemon.
        """
        end = self._clock() + FIND_SECONDS
        while True:
            record, near = None, None
            try:
                record = self._find()
                if record is not None:
                    channel = self._connect(record.address)
                    return self._keep(_Talk(channel, record, self._clock))
            except Unreachable as exc:
                near = exc
            try:
                runs = self._runs()
            except Unreachable as exc:
                raise NoDaemon(Absence.BLOCKED, _obstacle(exc)) from exc
            if not runs:
                if near is not None and near.kind == "denied":
                    raise NoDaemon(Absence.BLOCKED, _obstacle(near)) from near
                raise NoDaemon(Absence.NONE)
            starting = near is None or near.kind == "absent"
            if not starting or self._clock() >= end:
                pid = {} if record is None else {"pid": str(record.pid)}
                raise NoDaemon(Absence.UNREACHABLE, {**pid, **_obstacle(near)})
            self._pause(LOOK_SECONDS)
            if self._closed.is_set():
                raise NoDaemon(Absence.CLOSED)

    def _keep(self, talk: _Talk) -> _Talk:
        """Let ``close()`` end *talk* from now on."""
        with self._lock:
            self._open.add(talk)
        if self._closed.is_set():
            self._drop(talk)
            raise NoDaemon(Absence.CLOSED)
        return talk

    def _drop(self, talk: _Talk) -> None:
        with self._lock:
            self._open.discard(talk)
        talk.close()

    def _follow(self) -> None:
        """Give each state to its callback, until nobody follows a tree."""
        while True:
            with self._lock:
                talk = self._link
                if talk is None:
                    self._follows = False
                    return
            try:
                for state in talk.states():
                    self._tell(state)
            except NoDaemon as exc:
                self._drop(talk)
                with self._lock:
                    # A new connection can be there, or nobody follows any more.
                    if self._link is talk:
                        self._link = None
                        log.info("The states of the ish daemon end: %s", exc)

    def _tell(self, state: TreeState) -> None:
        with self._lock:
            on_state = self._followed.get(state.tree)
        if on_state is None:
            return
        try:
            on_state(state)
        except Exception as exc:  # noqa: BLE001 - the other trees go on
            kind = type(exc).__name__
            log.warning("Cannot pass on a state of the ish daemon: %s", kind)


def _named(trees: Sequence[Path]) -> dict[str, Any]:
    return {"trees": [str(tree) for tree in trees]}


def _states(lines: Sequence[Line]) -> list[TreeState]:
    return [messages.state_of(line) for line in lines]


def _nothing(_talk: _Talk, _reply: Line) -> None:
    """Read a reply that says only that the call is done."""


def _obstacle(exc: Unreachable | None) -> dict[str, str]:
    return {} if exc is None else {"obstacle": exc.kind, "path": str(exc.path)}

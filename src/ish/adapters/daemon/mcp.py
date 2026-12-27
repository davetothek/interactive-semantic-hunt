"""Call the daemon over a channel, as MCP with one JSON message a line.

Each call has a connection of its own, so an ``index`` call of an hour holds no
other call of the program. One more connection stays open while the program
follows trees, and one thread reads it.

A call that finds no daemon starts one, when the program allows it. A call that
finds an older one replaces it first, as ``fit_of()`` decides. A call that gets no
answer raises ``NoDaemon``. ``Absence`` names each reason.
"""

import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future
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
    Fit,
    Greeting,
    Line,
    NoDaemon,
    StateCallback,
    StopReason,
    TreeState,
)
from ish.domain.release import newer

log = logging.getLogger(__name__)

FIND_SECONDS = 5.0
"""How long to look for a daemon that holds the lock. It can be starting."""

REPLACE_SECONDS = 10.0
"""How long an older daemon has to end. It ends itself within 7 s."""

START_SECONDS = 5.0
"""How long to look for a daemon that this program started."""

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

    def open(self) -> Greeting:
        """Make the handshake. Return what the daemon says of itself."""
        hello = self._ask(1, "initialize", opening(), HANDSHAKE_SECONDS)
        self._send(INITIALIZED)
        return self._part(hello, read=messages.greeting_of)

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
    only the daemon that writes the indexes in that directory. *start* starts a
    daemon when none runs, or raises ``NoDaemon``. With None, start none.

    *version* is the release of the program. A program that *replaces* ends an older
    daemon and starts another one, once for a call.

    Any thread can make a call, also while another one waits. The threads that need
    a daemon at the same time start one together.
    """

    def __init__(
        self,
        find: Callable[[], DaemonRecord | None],
        connect: Callable[[str], Channel],
        runs: Callable[[], bool],
        index: Path | None = None,
        *,
        start: Callable[[], None] | None = None,
        version: str = "",
        replaces: bool = False,
        clock: Callable[[], float] = time.monotonic,
        pause: Callable[[float], object] | None = None,
    ) -> None:
        self._find = find
        self._connect = connect
        self._runs = runs
        self._index = index
        self._start = start
        self._version = version
        self._replaces = replaces
        self._old_service: str | None = None
        self._clock = clock
        self._closed = threading.Event()
        self._pause = pause or self._closed.wait
        # Guards what follows it. No thread waits or calls a program under it.
        self._lock = threading.Lock()
        self._open: set[_Talk] = set()
        self._followed: dict[Path, StateCallback] = {}
        self._link: _Talk | None = None
        self._follows = False
        # The start that a thread of this program waits for.
        self._starting: Future[None] | None = None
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

    @property
    def old_service(self) -> str | None:
        """Return the version of the daemon when its service starts an older ish."""
        return self._old_service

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

        When the daemon dies meanwhile, ends because nobody used it, or gives way to
        a newer one, send the call once more, and only to another daemon. With no
        *again*, never do so, and start no daemon.
        """

        def answer(talk: _Talk, *, replaces: bool) -> tuple[_Talk, T]:
            meets = partial(self._meet, talk, replaces=replaces, to_stop=not again)
            call = partial(talk.call, name, given, seconds, on_state)
            return talk, self._answer(talk, meets, call, read)

        talk = self._reach(starts=again)
        try:
            return answer(talk, replaces=self._replaces)
        except NoDaemon as exc:
            if not again or not self._goes_on(exc, talk):
                raise
            first = exc
        replaced = first.fields.get("reason") == StopReason.REPLACED
        within = REPLACE_SECONDS if replaced else None
        try:
            other = self._reach(gone=talk.record, within=within)
        except NoDaemon:
            if replaced:
                raise
            raise first from None
        # An older program can start its daemon first. Use that one now.
        return answer(other, replaces=False)

    def _goes_on(self, exc: NoDaemon, talk: _Talk) -> bool:
        """Return whether another daemon can answer the call that *exc* ended.

        This program is a new use for a daemon that ends with no use. An older
        daemon gives way to this program, or to another one of a newer release. Each
        other end has a reason that a new daemon can meet too, or that a person gave.
        """
        if exc.kind is not Absence.STOPPING:
            return exc.kind is Absence.LOST
        if exc.fields["reason"] == StopReason.REPLACED:
            return self._replaces and newer(self._version, talk.record.version)
        return exc.fields["reason"] == StopReason.IDLE and self._start is not None

    def _meet(self, talk: _Talk, *, replaces: bool, to_stop: bool) -> None:
        """Make the handshake. Raise ``NoDaemon`` unless this program uses the daemon.

        Ask an older daemon to end when this program *replaces* it.
        """
        daemon = talk.open()
        fit = messages.fit_of(
            daemon, self._version, self._index, replaces=replaces, to_stop=to_stop
        )
        if fit is Absence.ELSEWHERE:
            fields = {"index": str(daemon.index), "own": str(self._index)}
            raise NoDaemon(fit, fields)
        if isinstance(fit, Absence):
            fields = {"version": daemon.version, "this": self._version}
            raise NoDaemon(fit, {"pid": str(talk.record.pid), **fields})
        if fit is Fit.REPLACE:
            given = {"reason": StopReason.REPLACED.value}
            talk.call("stop", given, CALL_SECONDS, None)
            raise NoDaemon(Absence.STOPPING, given)
        self._old_service = daemon.version if fit is Fit.OLD_SERVICE else None

    def _answer[T](
        self,
        talk: _Talk,
        meets: Callable[[], None],
        call: Callable[[], Line],
        read: Callable[[_Talk, Line], T],
    ) -> T:
        """Return what the reply to one call holds. Close *talk* when there is none."""
        try:
            meets()
            return read(talk, call())
        except BaseException as exc:
            self._drop(talk)
            if isinstance(exc, NoDaemon) and self._closed.is_set():
                raise NoDaemon(Absence.CLOSED) from None
            raise

    def _reach(
        self,
        gone: DaemonRecord | None = None,
        *,
        starts: bool = True,
        within: float | None = None,
    ) -> _Talk:
        """Connect to the daemon that runs, start one when none does, or say why not.

        Pass over *gone*, a daemon that died or that ends now. Name it when a program
        still holds the lock at the end, and no other daemon left a record. Look for
        ``FIND_SECONDS`` while a program holds the lock, or *within* another time.
        Only a free lock says that no daemon runs. Start one daemon at most, also when
        that one ends at once.
        """
        end = self._clock() + (FIND_SECONDS if within is None else within)
        started: Future[None] | None = None
        try:
            while True:
                if self._closed.is_set():
                    raise NoDaemon(Absence.CLOSED)
                record, near = None, None
                try:
                    record = self._find()
                    if record is not None and record != gone:
                        channel = self._connect(record.address)
                        return self._keep(_Talk(channel, record, self._clock))
                except Unreachable as exc:
                    near = exc
                try:
                    runs = self._runs()
                except Unreachable as exc:
                    raise NoDaemon(Absence.BLOCKED, _obstacle(exc)) from exc
                late = self._clock() >= end
                if runs:
                    starting = near is None or near.kind == "absent"
                    if late or not starting:
                        barrier = _barrier(record or gone, near)
                        raise NoDaemon(Absence.UNREACHABLE, barrier)
                elif started is None:
                    if near is not None and near.kind == "denied":
                        raise NoDaemon(Absence.BLOCKED, _obstacle(near)) from near
                    if self._start is None or not starts:
                        raise NoDaemon(Absence.NONE)
                    started = self._start_one(self._start)
                    end = self._clock() + START_SECONDS
                elif late:
                    seconds = {"seconds": f"{START_SECONDS:g}"}
                    raise NoDaemon(Absence.UNANSWERED, seconds)
                if started is not None and started.done():
                    # Raise what the start raised.
                    started.result()
                self._pause(LOOK_SECONDS)
        finally:
            with self._lock:
                if started is not None and self._starting is started:
                    self._starting = None

    def _start_one(self, start: Callable[[], None]) -> Future[None]:
        """Call *start*, or return the start that another thread waits for.

        The start has a thread of its own, so ``close()`` ends the wait for a service
        manager that does not answer.
        """

        def run() -> None:
            try:
                start()
            except BaseException as exc:
                done.set_exception(exc)
            else:
                done.set_result(None)

        with self._lock:
            if self._starting is None:
                done: Future[None] = Future()
                threading.Thread(
                    target=run, name="ish-daemon-start", daemon=True
                ).start()
                self._starting = done
            return self._starting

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


def _barrier(record: DaemonRecord | None, near: Unreachable | None) -> dict[str, str]:
    """Return the fields of ``UNREACHABLE`` for *record* and the connect *near*.

    When nobody listens at the address, the record can say why.
    """
    if record is None:
        return _obstacle(near)
    fields = {"pid": str(record.pid), **_obstacle(near)}
    if record.obstacle is not None and near is not None and near.kind == "absent":
        fields |= {"obstacle": record.obstacle, "path": record.obstacle_path}
    return fields

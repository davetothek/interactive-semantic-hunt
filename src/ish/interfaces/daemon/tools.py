"""Answer the calls of one program that talks to the daemon.

``application/ports/daemon.py`` gives the form of each message. A call touches no
disk and no index: it asks ``Keeping``, or reads the ``Board``. So a tree arrives
as an absolute path that the program resolved.

A state reaches a program that reads slowly late, and never in a queue: the
``Board`` keeps the last one of each tree.
"""

import logging
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports import daemon as messages
from ish.application.ports.channel import ChannelClosed, DaemonRecord
from ish.application.ports.daemon import DaemonState, Phase, StopReason, TreeState
from ish.application.problems import problem_of, text_of
from ish.interfaces.daemon._threads import on_a_thread
from ish.interfaces.protocol import Arguments, Reply, Server, Tool

log = logging.getLogger(__name__)

NAME = "ish-daemon"

PROGRESS_SECONDS = 5.0
"""The longest silence of an ``index`` call that waits.

The daemon also learns from it that the program is gone.
"""

Message = dict[str, Any]
Send = Callable[[Message], None]


class WrongArgument(ValueError):
    """Refuse an argument. The text names it, and shows no value."""


@dataclass(frozen=True, slots=True)
class Control:
    """What the calls of every connection share. *log* is the log file, if any."""

    keeping: Keeping
    board: Board
    record: DaemonRecord
    log: Path | None = None


def notification(method: str, **fields: Any) -> Message:
    """Return a message that takes no reply."""
    return {"jsonrpc": "2.0", "method": method, "params": fields}


def told(what: str, exc: Exception) -> str:
    """Log what failed, and return the text for the program.

    The text of an error that ish did not expect can hold a secret, so neither one
    gets it.
    """
    if isinstance(exc, ChannelClosed):
        # The program is gone, so nobody reads this.
        return "The channel is closed."
    if isinstance(exc, WrongArgument):
        return str(exc)
    text = text_of(problem_of(exc))
    log.error("%s: %s", what, text)
    return text


def _call(
    name: str,
    description: str,
    handler: Callable[[Arguments], Message],
    properties: Mapping[str, Any],
    required: Sequence[str] = (),
) -> Tool:
    """Return the tool whose reply holds all that *handler* returns in ``_meta``."""

    def answer(given: Mapping[str, Any]) -> str:
        if not isinstance(given, Arguments):
            raise WrongArgument("arguments must be an object.")
        return Reply("", handler(given))

    schema = {"type": "object", "properties": properties, "required": list(required)}
    return Tool(name, description, schema, answer)


class ControlTools:
    """The calls of one connection, and the states that it follows.

    One thread makes the calls. A second one sends each state of a watched tree,
    from the first ``watch`` until ``close()``.
    """

    def __init__(
        self, control: Control, send: Send, *, wall: Callable[[], float] = time.time
    ) -> None:
        self._keeping = control.keeping
        self._board = control.board
        self._record = control.record
        self._log = control.log
        self._send = send
        self._wall = wall
        self._listener = control.board.listen()
        self._following = False
        # Clear while a reply to ``watch`` is on its way. A newer state then comes
        # after the older one of the reply.
        self._replied = threading.Event()
        # The last check and the last problem of each watched tree that the program
        # heard of.
        self._checked: dict[Path, float] = {}
        self._problems: dict[Path, object] = {}
        self._after: Callable[[], None] = self._replied.set

    def server(self) -> Server:
        """Return what answers each message of the connection."""
        record = self._record
        trees = {"type": "array", "items": {"type": "string"}}
        flag = {"type": "boolean"}
        reasons = {"type": "string", "enum": list(messages.REASONS_TO_ASK)}
        tools = [
            _call(
                "watch",
                "Keep the index of each tree current for a time, and build none.",
                self._watch,
                {"trees": trees},
                ["trees"],
            ),
            _call(
                "unwatch",
                "End the use of each tree, and read the watch list again.",
                self._unwatch,
                {"trees": trees},
                ["trees"],
            ),
            _call(
                "index",
                "Refresh the index of each tree, and wait for the end.",
                self._index,
                {"trees": trees, "create": flag, "reindex": flag, "wait": flag},
                ["trees"],
            ),
            _call(
                "status",
                "Say how the daemon and each index are. Start no refresh.",
                self._status,
                {"trees": trees},
            ),
            _call("stop", "End the daemon.", self._end, {"reason": reasons}),
        ]
        meta = {
            "control": messages.CONTROL,
            "index": str(record.index),
            "pid": record.pid,
            "prefix": record.prefix,
            "started_by": record.started_by,
        }
        return Server(NAME, record.version, tools, meta=meta, on_failure=told)

    def replied(self) -> None:
        """Do what a call leaves for the time after its reply."""
        self._after()
        self._after = self._replied.set

    def close(self) -> None:
        """End the thread that follows the trees."""
        self._listener.close()
        self._replied.set()

    def _watch(self, given: Arguments) -> Message:
        trees = _trees(given)
        self._replied.clear()
        # The clock of Windows can stand still for 16 ms, and a round can end in that
        # time. So a round that ends at this moment counts too, unless the board
        # knows its end already.
        before = math.nextafter(self._wall(), -math.inf)
        for state in self._listener.follow(trees):
            self._checked.setdefault(state.tree, max(before, state.checked or before))
        self._keeping.use(trees)
        states = self._keeping.states(trees)
        for state in states:
            self._problems.setdefault(state.tree, state.problem)
        if not self._following:
            self._following = True
            on_a_thread("ish-follower", self._follow)
        return _states(states)

    def _unwatch(self, given: Arguments) -> Message:
        trees = _trees(given)
        self._listener.unfollow(trees)
        for tree in trees:
            self._checked.pop(tree, None)
            self._problems.pop(tree, None)
        self._keeping.end_use(trees)
        return {}

    def _index(self, given: Arguments) -> Message:
        """Ask for a round of each tree, and send its steps until each one ended.

        The first message comes at once, so the program knows that the daemon has
        the call. A tree waits while no plan and no round of it began.
        """
        trees = _trees(given)
        create = _flag(given, "create", True)
        reindex = _flag(given, "reindex", False)
        waits = _flag(given, "wait", True)
        token = given.meta.get("progressToken")
        with self._board.listen() as listener:
            listener.follow(trees)
            request = self._keeping.refresh(trees, create=create, reindex=reindex)
            if not waits:
                return _states(self._keeping.states(trees))
            states: list[TreeState] = []
            while waiting := request.waiting:
                for state in states or map(_waits, self._keeping.states(waiting[:1])):
                    self._send(_progress(state, token))
                states = listener.take(PROGRESS_SECONDS)
        return _states(request.ends())

    def _status(self, given: Arguments) -> Message:
        trees = _trees(given) if given.get("trees") is not None else None
        record = self._record
        daemon = DaemonState(
            version=record.version,
            pid=record.pid,
            prefix=Path(record.prefix),
            started=record.started,
            started_by=record.started_by,
            index=record.index,
            log=self._log,
        )
        return {
            "daemon": messages.daemon_line(daemon),
            **_states(self._keeping.states(trees)),
        }

    def _end(self, given: Arguments) -> Message:
        named = given.get("reason", StopReason.ASKED.value)
        if named not in messages.REASONS_TO_ASK:
            raise WrongArgument(
                f"reason must be one of {', '.join(messages.REASONS_TO_ASK)}."
            )
        reason = StopReason(named)
        # The reply comes first, and then the last message of the daemon.
        self._after = lambda: self._keeping.end(reason)
        return {}

    def _follow(self) -> None:
        """Send each new state of the trees that this connection watches."""
        while not self._listener.closed:
            states = self._listener.take()
            self._replied.wait()
            for state in states:
                try:
                    self._tell(state)
                except ChannelClosed:
                    return

    def _tell(self, state: TreeState) -> None:
        """Send *state*, and the end of a round when it shows one."""
        tree, checked, problem = state.tree, state.checked, state.problem
        line = messages.state_line(state, text_of)
        self._send(notification(messages.STATE, state=line))
        if checked is not None and checked > self._checked.get(tree, checked):
            self._checked[tree] = checked
            fields = {"checked": checked, "changed": state.chunks_changed}
            self._send(notification(messages.REFRESHED, tree=str(tree), **fields))
        # Each round that fails makes a problem of its own, and later states of the
        # tree repeat that one.
        if problem is not None and problem is not self._problems.get(tree):
            self._problems[tree] = problem
            said = line["problem"]
            self._send(notification(messages.PROBLEM, tree=str(tree), **said))


def _waits(state: TreeState) -> TreeState:
    """Return *state* of a tree whose round did not end. It is never idle."""
    if state.phase is Phase.IDLE:
        return replace(state, phase=Phase.WAITING)
    return state


def _progress(state: TreeState, token: object) -> Message:
    return notification(
        messages.PROGRESS,
        progressToken=token,
        progress=state.done,
        total=state.total,
        message=state.stage or state.phase.value,
        _meta={"state": messages.state_line(state, text_of)},
    )


def _states(states: Sequence[TreeState]) -> Message:
    return {"trees": [messages.state_line(state, text_of) for state in states]}


def _trees(given: Mapping[str, Any]) -> list[Path]:
    """Return each tree once. Ask the disk nothing about it."""
    named = given.get("trees")
    if isinstance(named, list) and all(isinstance(name, str) for name in named):
        trees = [Path(name) for name in named]
        if all(tree.is_absolute() and ".." not in tree.parts for tree in trees):
            return list(dict.fromkeys(trees))
    raise WrongArgument("trees must be a list of absolute paths with no '..' in them.")


def _flag(given: Mapping[str, Any], name: str, default: bool) -> bool:
    value = given.get(name, default)
    if not isinstance(value, bool):
        raise WrongArgument(f"{name} must be true or false.")
    return value

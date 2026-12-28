"""Write the status files of the daemon, and read the nudge files.

Each path that the daemon keeps has a status file, which ``heartbeat``
describes. A client that finds a live one refreshes nothing itself. A nudge
file beside it asks for a refresh now.

A thread does this, so the files stay new during a round of hours. It touches
no path of a tree. The plan of a path gives the resolved path and its
repository, so a path has no file before its first plan.
"""

import contextlib
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports.daemon import Phase, TreeState
from ish.application.ports.indexer import Plan
from ish.application.progress import Progress
from ish.interfaces import heartbeat
from ish.interfaces.busy import Pacer
from ish.interfaces.daemon._threads import on_a_thread

log = logging.getLogger(__name__)

NUDGE_SECONDS = 1.0
"""The longest time between two looks for a nudge. A picker asks as it opens."""

WAITING = "Waiting for another refresh"
"""What a status says while the daemon refreshes the index of another path first."""

STOP_SECONDS = 5.0
"""How long ``close()`` waits for the thread."""


def running_beside(
    index: Path, ended: Callable[[int], bool]
) -> heartbeat.Status | None:
    """Return a status of another live program that keeps the indexes in *index*.

    A program that says no directory writes the default one, so count it too. Pass
    over a process that *ended* knows to be gone, and delete its status. The record
    names the next daemon soon, and then nobody can tell that this one is gone.
    """
    for status in heartbeat.statuses():
        elsewhere = status.index is not None and status.index != index
        if status.pid == os.getpid() or elsewhere or not status.fresh():
            continue
        if heartbeat.alive(status.pid):
            if not ended(status.pid):
                return status
            # On Windows, a program that reads the file holds it. It goes stale soon.
            with contextlib.suppress(PermissionError):
                heartbeat.remove(heartbeat.named(status.tree, heartbeat.STATUS_SUFFIX))
    return None


@dataclass(slots=True)
class _File:
    """What the status file of one tree said last, and what the next one needs."""

    pacer: Pacer
    # The last status, and the clock at its write.
    said: heartbeat.Status | None = None
    written: float = -math.inf
    # The last step, and its text. The pace in it holds for that moment.
    step: Progress | None = None
    text: str | None = None


class StatusFiles:
    """Keep the status file of each path of *keeping* written, until ``close()``.

    *index* is the directory of the indexes. A state that arrives writes the
    files that it changes. With no change, each file is written every
    ``BEAT_SECONDS``.
    """

    def __init__(
        self,
        keeping: Keeping,
        board: Board,
        index: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._keeping = keeping
        self._board = board
        self._index = index
        self._clock = clock
        self._wall = wall
        self._listener = board.listen()
        self._followed: set[Path] = set()
        self._files: dict[Path, _File] = {}
        # When the last round of each index ended.
        self._ends: dict[Path, float] = {}
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Write the files on a thread from now on."""
        self._thread = on_a_thread("ish-status-files", self._run)

    def close(self) -> None:
        """Stop the thread, and take each status file away."""
        self._listener.close()
        if self._thread is not None:
            self._thread.join(timeout=STOP_SECONDS)
        for tree in self._files:
            heartbeat.remove(heartbeat.named(tree, heartbeat.STATUS_SUFFIX))

    def _run(self) -> None:
        while not self._listener.closed:
            self.turn(self._listener.take(NUDGE_SECONDS))

    def turn(self, states: Sequence[TreeState] = ()) -> None:
        """Take *states*, pass each nudge on, and write each file that is due."""
        plans = {
            plan.tree: (path, plan) for path, plan in self._keeping.plans().items()
        }
        trees = {owner.tree for _path, plan in plans.values() for owner in plan.owners}
        # A state from before the listener followed its tree reaches it here.
        new = self._listener.follow(list(trees - self._followed))
        self._followed |= trees
        for state in [*states, *new]:
            self._note(state)
        for tree in [tree for tree in self._files if tree not in plans]:
            del self._files[tree]
            heartbeat.remove(heartbeat.named(tree, heartbeat.STATUS_SUFFIX))
        for tree, (path, plan) in plans.items():
            if heartbeat.take_nudge(heartbeat.named(tree, heartbeat.NUDGE_SUFFIX)):
                log.info("Asked to refresh %s now", tree)
                self._keeping.ask(path)
            file = self._files.setdefault(tree, _File(Pacer(self._clock)))
            self._write(file, self._status(file, plan))

    def _note(self, state: TreeState) -> None:
        """Keep the end of a round. A state with no time and no problem ends none."""
        if state.phase is not Phase.IDLE:
            return
        if state.problem is not None:
            self._ends[state.tree] = self._wall()
        elif state.checked is not None:
            self._ends[state.tree] = state.checked

    def _status(self, file: _File, plan: Plan) -> heartbeat.Status:
        """Return the status of *plan* as it stands now."""
        trees = [owner.tree for owner in plan.owners]
        states = self._board.states(trees)
        phases = {state.phase for state in states}
        ends = [self._ends[tree] for tree in trees if tree in self._ends]
        # Each index has an interval of its own, so tell of the oldest check.
        checks = [
            state.checked or owner.checked or -math.inf
            for owner, state in zip(plan.owners, states, strict=True)
        ]
        oldest = min(checks, default=-math.inf)
        step = _step_of(states, None if file.step is None else file.step.tree)
        if step is not None and step != file.step:
            file.text = file.pacer.describe(step)
        file.step = step
        waiting = WAITING if Phase.WAITING in phases else None
        repository, checkout = plan.identity
        return heartbeat.Status(
            tree=plan.tree,
            pid=os.getpid(),
            updated=self._wall(),
            repository=repository,
            checkout=checkout,
            refresh_seconds=plan.interval,
            refreshing=waiting if step is None else file.text,
            last_finished=None if oldest == -math.inf else oldest,
            index=self._index,
            stage=None if step is None else step.stage,
            done=0 if step is None else step.done,
            total=0 if step is None else step.total,
            step_tree=None if step is None else step.tree,
            last_round=max(ends, default=None),
            incomplete=any(state.problem is not None for state in states),
            left=plan.left,
        )

    def _write(self, file: _File, status: heartbeat.Status) -> None:
        """Write *status* when it says something new, or after ``BEAT_SECONDS``."""
        said = file.said
        same = said is not None and replace(status, updated=said.updated) == said
        if same and self._clock() - file.written < heartbeat.BEAT_SECONDS:
            return
        file.said, file.written = status, self._clock()
        path = heartbeat.named(status.tree, heartbeat.STATUS_SUFFIX)
        try:
            heartbeat.write(path, status)
        except OSError as exc:
            log.warning("Cannot write the status to %s: %s", path, exc)


def _step_of(states: Sequence[TreeState], shown: Path | None) -> Progress | None:
    """Return the step of one of *states*, or None when no round runs.

    A status has room for one step, and two indexes of its path can refresh at a
    time. Stay with the index *shown* before until its round ends. A client then
    draws one bar, and the pace of the text belongs to one round.
    """
    steps = [
        Progress(state.stage, state.done, state.total, state.reused).within(
            state.tree, number, len(states)
        )
        for number, state in enumerate(states, start=1)
        if state.stage is not None
    ]
    return next((step for step in steps if step.tree == shown), next(iter(steps), None))

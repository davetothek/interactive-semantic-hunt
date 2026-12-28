"""Follow a refresh that the daemon runs, for a program that asked for it.

The states of the daemon become the steps of ``application.progress``, so each
interface draws them as it draws a refresh of its own process.
"""

import time
from collections.abc import Callable, Collection, Sequence
from pathlib import Path

from ish.application.ports.daemon import (
    Daemon,
    Phase,
    Problem,
    ProblemKind,
    StateCallback,
    TreeState,
)
from ish.application.problems import text_of
from ish.application.progress import (
    QUEUED,
    REFRESH,
    WAIT,
    Progress,
    ProgressCallback,
)
from ish.application.refresh import next_look

GOES_ON = "The ish daemon goes on. See: ish daemon status"
"""What a program says when a person ends its wait, and not the refresh."""


def refreshed(
    daemon: Daemon,
    trees: Sequence[Path],
    on_progress: ProgressCallback,
    *,
    reindex: bool = False,
    wait: bool = True,
    held: bool = False,
    on_wait: Callable[[str], None] = lambda _said: None,
    pause: Callable[[float], None] = time.sleep,
) -> dict[Path, Problem]:
    """Let *daemon* refresh the index of each of *trees*, and build a missing one.

    Return why the index of a tree stays as it is, for each such tree. Give each
    step to *on_progress*. An error of it ends the wait alone.

    With *wait*, ask again for an index that a program beside the daemon writes,
    until that program ends. *on_wait* gets the text of the first such problem.
    *held* says that such a program had an index at the last call of the caller.

    An interrupt ends the wait too. Its text is ``GOES_ON`` once the daemon has
    the work.
    """
    problems: dict[Path, Problem] = {}
    left, look, begun = list(trees), None, False
    # What an index waits for while the daemon has not begun its round.
    waits = WAIT if held else QUEUED

    def follow(state: TreeState) -> None:
        nonlocal begun
        begun = True
        step = _step_of(state, waits)
        if step is not None:
            on_progress(_placed(step, state.tree, trees))

    try:
        while left:
            for state in daemon.index(left, reindex=reindex, on_state=follow):
                problems.pop(state.tree, None)
                if state.problem is not None:
                    problems[state.tree] = state.problem
            left = [t for t, p in problems.items() if p.kind is ProblemKind.LOCK]
            if not left or not wait:
                break
            if look is None:
                on_wait(text_of(problems[left[0]]))
            waits = WAIT
            on_progress(_placed(Progress(waits), left[0], trees))
            look = next_look(look, 0)
            pause(look)
    except KeyboardInterrupt:
        if begun:
            raise KeyboardInterrupt(GOES_ON) from None
        raise
    return problems


def used(
    daemon: Daemon,
    trees: Sequence[Path],
    due: Collection[Path],
    on_progress: ProgressCallback,
    on_state: StateCallback,
) -> None:
    """Say that a program uses the indexes of *trees*, and follow each round to come.

    The daemon builds none of them. *due* names those that the caller wants read
    again now. Ask for a round of each of these, and of each one that waits or
    runs, because such a call says when the round ends. An index whose last round
    failed keeps its wait, so ask for no round of it.

    Give each step to *on_progress*, whose error ends the following alone. Give
    *on_state* each state, the last one of each index too.
    """
    states = daemon.status(trees).trees
    follows = [
        state.tree
        for state in states
        if state.problem is None
        and (state.tree in due or state.phase is not Phase.IDLE)
    ]
    rest = [tree for tree in trees if tree not in follows]
    for state in daemon.watch(rest) if rest else ():
        on_state(state)

    def follow(state: TreeState) -> None:
        on_state(state)
        step = _step_of(state, QUEUED)
        if step is not None:
            on_progress(_placed(step, state.tree, follows))

    if follows:
        daemon.index(follows, create=False, on_state=follow)


def doing(states: Sequence[TreeState], *, named: bool = True) -> str | None:
    """Return the step of the refresh that *states* tell of, or None for none.

    A round that runs comes first, then one that waits for the daemon, then one that
    waits for a program beside it. *named* names the tree when there are several.
    """
    trees = [state.tree for state in states]
    for phase in (Phase.REFRESHING, Phase.WAITING):
        for state in states:
            if state.phase is phase:
                step = _step_of(state, QUEUED)
                if step is None:
                    return "starting"
                return str(_placed(step, state.tree, trees) if named else step)
    held = any(s.problem and s.problem.kind is ProblemKind.LOCK for s in states)
    return str(Progress(WAIT)) if held else None


def _step_of(state: TreeState, waits: str) -> Progress | None:
    """Return the step of *state*, or None when it has nothing to show.

    *waits* is the stage of an index whose round did not begin.
    """
    if state.phase is Phase.WAITING:
        return Progress(waits)
    if state.stage in (None, REFRESH):
        return None
    return Progress(state.stage, state.done, state.total, state.reused)


def _placed(step: Progress, tree: Path, trees: Sequence[Path]) -> Progress:
    """Say which tree of how many *step* belongs to, when there are several."""
    if len(trees) == 1:
        return step
    return step.within(tree, trees.index(tree) + 1, len(trees))

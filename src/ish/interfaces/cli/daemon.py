"""``ish daemon``: keep the indexes current, or act on the daemon that does.

    ish daemon                  run the daemon in this terminal
    ish daemon status           which daemon runs, and how each index is
    ish daemon stop             end it, also when it does not answer
    ish daemon restart          end it, and start another one in the background

The last three find the daemon of the user, whoever started it, and whatever
directory it writes. ``interfaces/daemon/`` is the daemon itself.
"""

import argparse
import contextlib
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ish import bootstrap
from ish.application.freshness import (
    END_BY_HAND,
    HELD,
    ago,
    last_check,
    no_daemon,
    old_service,
)
from ish.application.ports.channel import DaemonRecord, Unreachable
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    Phase,
    StopReason,
    TreeState,
)
from ish.application.ports.service_manager import ServiceError
from ish.application.problems import text_of
from ish.application.progress import Progress
from ish.application.stored import named_trees
from ish.interfaces import processes
from ish.interfaces.cli.watch import HOW_TO_START
from ish.interfaces.installed import version
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain_line
from ish.interfaces.vocabulary import index_words, state_in_daemon
from ish.paths import on_windows
from ish.settings import ConfigError, load_settings

ACTIONS = ("status", "stop", "restart")

STOP_SECONDS = 10.0
"""How long a daemon that took the call has to end. It ends itself within 7 s."""

TERM_SECONDS = 7.0
"""How long a daemon has to end after SIGTERM."""

KILL_SECONDS = 5.0
"""How long the system has to end a process after SIGKILL."""

LOOK_SECONDS = 0.5
"""How long to wait for the lock before a look at who holds it."""

TASK_MANAGER = (
    ". Or end the process in the Task Manager, when the column Command line shows "
    "ish.interfaces.daemon or ish daemon"
)
"""The advice on Windows, where ish cannot tell what a process is, and ends none."""

SERVICE = "service"

STARTERS = {
    SERVICE: "the service of the user",
    "person": "a person",
    "host": "another program",
}

HELP = """\
status   show which daemon runs, and how each index is. The exit code is 1
         when no daemon answers.
stop     end the daemon. When it does not answer, end its process on Linux and
         macOS. The service starts a new one at the next login.
restart  end the daemon when one runs, and start one in the background, through
         the service when it is installed. With daemon = "never", start none but
         a daemon of the service. The exit code is 1 when no daemon starts.

To add a path, run: ish watch PATH. To refresh one tree once, run:
ish index PATH
"""


class CannotStop(Exception):
    """Report a daemon that still runs. The text says why."""


FAILURES = (NoDaemon, Unreachable, CannotStop, ConfigError, ServiceError)
"""What stops a program that ends or starts the daemon. ``reason_of()`` says why."""


@dataclass(frozen=True, slots=True)
class Ended:
    """A daemon that ended. *by* is the signal that ended it, or empty for the call."""

    pid: int | None
    index: Path | None
    started_by: str
    by: str


def main(argv: list[str] | None = None) -> int:
    """Run ``ish daemon`` with *argv*. Return an exit code."""
    parser = argparse.ArgumentParser(
        prog="ish daemon",
        description="Keep the indexes of the paths of watch_trees current, for "
        "every client that reads them. With no ACTION, run in this terminal "
        "until ctrl+c or SIGTERM.",
        epilog=HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=ACTIONS,
        metavar="ACTION",
        help="status, stop, or restart, for the daemon that runs.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Log more. Twice for debug output.",
    )
    parser.add_argument(
        "--detached",
        action="store_true",
        help="Write the log to a file. A program that starts the daemon and leaves "
        "gives this, with no ACTION.",
    )
    args = parser.parse_args(argv)
    if args.action is None:
        from ish.interfaces import daemon

        line = ["-v"] * args.verbose + ["--detached"] * args.detached
        return daemon.main(line, prog="ish daemon")
    if args.detached:
        parser.error("--detached starts a daemon, so it takes no ACTION")
    setup_logging(verbosity=args.verbose, color=resolve_color("auto"))
    act = {"status": _status, "stop": _stop, "restart": _restart}[args.action]
    try:
        return act()
    except FAILURES as exc:
        print(plain_line(f"ish daemon: {reason_of(exc)}"), file=sys.stderr)
        return 1


def reason_of(failure: Exception) -> str:
    """Return the text of one of ``FAILURES`` for a person."""
    if isinstance(failure, Unreachable):
        fields = {"obstacle": failure.kind, "path": str(failure.path)}
        failure = NoDaemon(Absence.BLOCKED, fields)
    return no_daemon(failure) if isinstance(failure, NoDaemon) else str(failure)


def _status() -> int:
    """Show the daemon. Return 1 when none answers, so a script can ask with it.

    Exit 3 has another meaning in ish: an answer that is partial.
    """
    daemon = bootstrap.build_daemon()
    try:
        state = daemon.status()
    except NoDaemon as exc:
        if exc.kind is not Absence.NONE:
            raise
        print(HOW_TO_START)
        return 1
    print("\n".join(status_lines(state, time.time())))
    if daemon.old_service is not None:
        print(plain_line(f"  {old_service(daemon.old_service, version())}"))
    return 0


def status_lines(state: DaemonState, now: float) -> list[str]:
    """Return the report of ``ish daemon status``: the daemon, then each index."""
    age = ago(max(0.0, now - state.started))
    lines = [
        f"ish daemon {state.version}, process {state.pid}, started {age} ago",
        f"  started by: {STARTERS.get(state.started_by, state.started_by)}",
        f"  install   : {processes.shown(state.prefix)}",
        f"  indexes in: {processes.shown(state.index)}",
    ]
    if state.log is not None:
        lines.append(f"  log       : {processes.shown(state.log)}")
    lines += [f"  {_tree_line(tree, now)}" for tree in state.trees]
    if not state.trees:
        lines.append("  It has no index to show yet.")
    lines.append(
        "  A path of watch_trees can be missing here. To see each one, run: ish watch"
    )
    return [plain_line(line) for line in lines]


def _tree_line(state: TreeState, now: float) -> str:
    """Return the state of one index, the age of its last check, and its problem."""
    said = index_words(state_in_daemon(state))
    if state.phase is Phase.REFRESHING and state.stage is not None:
        step = str(Progress(state.stage, state.done, state.total, state.reused))
        said += f" ({step})" if step else ""
    if state.behind:
        ahead = [Path(processes.shown(tree)) for tree in state.behind]
        said += f" for {named_trees(ahead)}"
    line = f"{processes.shown(state.tree)}  {said}, "
    line += f"last check {last_check([state.checked], now)}"
    if state.problem is not None:
        line += f". The last refresh failed: {text_of(state.problem)}"
    return line


def _stop() -> int:
    ended = end_daemon()
    if ended is None:
        print("No ish daemon runs.")
        return 0
    print(_ended_line(ended))
    if ended.started_by == SERVICE and ended.by == "SIGKILL":
        print(
            "The service can start a new one now, because this one did not end by "
            "itself. To see it, run: ish daemon status"
        )
    elif ended.started_by == SERVICE:
        print(
            "This is no switch: the service starts a new one at the next login. To "
            "start it now, run: ish service start. To remove the service, run: ish "
            "uninstall service"
        )
    return 0


def _restart() -> int:
    # The next daemon reads this file too. A mistake in it must not end the one
    # that runs.
    starter = bootstrap.build_starter(load_settings(projects=False))
    ended = end_daemon()
    if ended is not None:
        print(_ended_line(ended))
    if ended is not None and ended.started_by == SERVICE:
        # The process can still run for a moment after its lock is free, and a start
        # of a service that runs does nothing.
        bootstrap.build_service_manager().restart()
        # The manager took the request. It does not say whether a daemon runs.
        print(
            "Asked the service to start again. In a few seconds, run: ish daemon status"
        )
        return 0
    state = bootstrap.build_daemon(starter=starter).status()
    print(f"An ish daemon runs now (process {state.pid}). See: ish daemon status")
    return 0


def _ended_line(ended: Ended) -> str:
    line = "Stopped the ish daemon"
    if ended.pid is not None:
        line += f" (process {ended.pid})"
    if ended.index is not None:
        line += f", which wrote the indexes in {processes.shown(ended.index)}"
    if ended.by:
        line += f". No call ended it, so ish sent {ended.by}"
    return plain_line(f"{line}.")


def end_daemon(reason: StopReason = StopReason.ASKED) -> Ended | None:
    """End the daemon that runs, and wait until its lock is free.

    Return None when no daemon runs. Ask first. A daemon that does not answer or
    does not end gets SIGTERM, and then SIGKILL. On Windows it gets no signal. A
    signal ends any process at once there, and nothing shows that the process is a
    daemon. Another daemon can wait for the lock and take it, as after two programs
    start one at the same time. End that one too when it holds the lock at a look. It
    can also take the lock just after this function found it free, and then it goes
    on. Raise ``CannotStop`` when one still runs, and ``NoDaemon`` when nobody can
    tell which one, or whether one runs.
    """
    lock = bootstrap.build_daemon_lock()

    def named() -> DaemonRecord | None:
        with contextlib.suppress(Unreachable):
            return bootstrap.read_daemon()
        return None

    def ends(seconds: float) -> bool:
        while True:
            ended = lock.take(min(seconds, LOOK_SECONDS))
            lock.free()
            if ended:
                return True
            holder = named()
            if holder is not None and holder.pid != pid:
                end_daemon(reason)
                return True
            seconds -= LOOK_SECONDS
            if seconds <= 0:
                return False

    # The daemon deletes its record as it ends.
    record = named()
    pid = None if record is None else record.pid
    seconds = STOP_SECONDS
    nameless: Exception = CannotStop(HELD)
    try:
        bootstrap.build_daemon().stop(reason)
    except NoDaemon as exc:
        if exc.kind is Absence.NONE:
            return None
        if exc.kind is Absence.BLOCKED:
            raise
        seconds, nameless = 0.0, exc
    started_by = "" if record is None else record.started_by
    index = None if record is None else record.index
    if ends(seconds):
        return Ended(pid, index, started_by, "")
    for by, seconds in (("SIGTERM", TERM_SECONDS), ("SIGKILL", KILL_SECONDS)):
        # Ask again before each signal: another program can have the pid by now.
        # The answer is always no on Windows.
        if pid is None or not processes.daemon_has(pid):
            break
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, getattr(signal, by))
        if ends(seconds):
            return Ended(pid, index, started_by, by)
    if pid is None:
        raise nameless
    raise CannotStop(
        "An ish daemon still runs, and ish cannot end it. Its daemon.json names the "
        f"process {pid}. ish signals only a process that is an ish daemon of yours. "
        f"{END_BY_HAND}{TASK_MANAGER if on_windows() else ''}"
    )

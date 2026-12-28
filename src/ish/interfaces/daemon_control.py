"""End, start, and describe the daemon of the user, for the CLI and the window.

``ish daemon``, the Daemon card of the window, and each update of ish call these
functions. ``interfaces/daemon/`` is the daemon itself.
"""

import contextlib
import logging
import os
import signal
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ish import bootstrap
from ish.application.freshness import END_BY_HAND, HELD, ago, last_check, no_daemon
from ish.application.ports.channel import DaemonRecord, Unreachable
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    Phase,
    StopReason,
    TreeState,
)
from ish.application.ports.service_manager import ServiceError, ServiceManager
from ish.application.ports.starter import Starter
from ish.application.problems import text_of
from ish.application.progress import Progress
from ish.application.stored import named_trees
from ish.interfaces import processes
from ish.interfaces.plain import plain_line
from ish.interfaces.vocabulary import index_words, state_in_daemon
from ish.paths import on_windows
from ish.settings import ConfigError, load_settings

if TYPE_CHECKING:
    from ish.application.starting import DaemonStarter

log = logging.getLogger(__name__)

Say = Callable[[str], object]
"""What shows one line to the person who asked."""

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

TRIES = 3
"""How many daemons to end. Another one can take the lock just after each end."""

END_SECONDS = 2.0
"""How long a daemon has to end, when the update stopped before that end."""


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


def reason_of(failure: Exception) -> str:
    """Return the text of one of ``FAILURES`` for a person."""
    if isinstance(failure, Unreachable):
        fields = {"obstacle": failure.kind, "path": str(failure.path)}
        failure = NoDaemon(Absence.BLOCKED, fields)
    return no_daemon(failure) if isinstance(failure, NoDaemon) else str(failure)


def about_lines(state: DaemonState, now: float) -> list[str]:
    """Return what *state* says of the daemon itself, one line for each fact."""
    age = ago(max(0.0, now - state.started))
    lines = [
        f"ish daemon {state.version}, process {state.pid}, started {age} ago",
        f"  started by: {STARTERS.get(state.started_by, state.started_by)}",
        f"  install   : {processes.shown(state.prefix)}",
        f"  indexes in: {processes.shown(state.index)}",
    ]
    if state.log is not None:
        lines.append(f"  log       : {processes.shown(state.log)}")
    return lines


def index_line(state: TreeState, now: float) -> str:
    """Return the state of one index, the age of its last check, and its problem."""
    said = index_words(state_in_daemon(state))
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


def stop_daemon(say: Say) -> None:
    """End the daemon that runs, and give *say* each line for the person.

    Raise one of ``FAILURES`` when it still runs.
    """
    ended = end_daemon()
    if ended is None:
        say("No ish daemon runs.")
        return
    say(_ended_line(ended))
    if ended.started_by == SERVICE and ended.by == "SIGKILL":
        say(
            "The service can start a new one now, because this one did not end by "
            "itself. To see it, run: ish daemon status"
        )
    elif ended.started_by == SERVICE:
        say(
            "This is no switch: the service starts a new one at the next login. To "
            "start it now, run: ish daemon restart. To remove the service, run: ish "
            "uninstall service"
        )


def start_daemon(say: Say) -> None:
    """Start a daemon when none runs, and give *say* the line for the person.

    Raise one of ``FAILURES`` when none starts.
    """
    _start(bootstrap.build_starter(load_settings(projects=False)), say)


def _start(starter: "DaemonStarter", say: Say) -> None:
    with contextlib.closing(bootstrap.build_daemon(starter=starter)) as daemon:
        pid = daemon.status().pid
    say(f"An ish daemon runs now (process {pid}). See: ish daemon status")


def restart_daemon(say: Say) -> None:
    """End the daemon when one runs, start one, and give *say* each line.

    Start it through the service when it is installed. Raise one of ``FAILURES``
    when none starts.
    """
    # The next daemon reads this file too. A mistake in it must not end the one
    # that runs.
    starter = bootstrap.build_starter(load_settings(projects=False))
    ended = end_daemon()
    if ended is not None:
        say(_ended_line(ended))
    if ended is not None and ended.started_by == SERVICE:
        # The process can still run for a moment after its lock is free, and a start
        # of a service that runs does nothing.
        bootstrap.build_service_manager().restart()
        # The manager took the request. It does not say whether a daemon runs.
        say(
            "Asked the service to start again. In a few seconds, run: ish daemon status"
        )
        return
    _start(starter, say)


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


@contextlib.contextmanager
def no_daemon_meanwhile(say: Say, warn: Say) -> Iterator[None]:
    """Hold the lock of the daemon in the block, and start the daemon again after it.

    An update of ish runs in the block, so no program starts a daemon from an install
    that is half new.

    When ish cannot end the daemon or take the lock, tell *warn* and go on. A daemon
    that finds another version of ish on the disk ends by itself. Leave the daemon
    that runs alone when nothing can start the next one: the config has a mistake, or
    the option ``daemon`` is ``never`` and no service is installed.
    """
    lock = bootstrap.build_daemon_lock()
    # The update replaces the files of ish. So load now what the end needs.
    manager = bootstrap.build_service_manager()
    starter, ran = None, False
    try:
        try:
            starts = bootstrap.build_starter(load_settings(projects=False))
            if starts.allowed or _has_service(manager):
                starter = starts
                # Another ish update can hold the lock too, and start a daemon again
                # that then finds the lock held here. So count it as a daemon.
                ran = not lock.take()
                for _daemon in range(TRIES):
                    if lock.take():
                        break
                    end_daemon(StopReason.UPDATE)
                if not lock.take():
                    raise CannotStop(HELD)
                # A daemon that a signal killed leaves its record.
                bootstrap.forget_daemon(lock)
        except FAILURES as exc:
            warn(f"The update goes on with the ish daemon as it is. {reason_of(exc)}")
        yield
    finally:
        # An interrupt can come while the daemon still ends.
        ended = ran and lock.take(END_SECONDS)
        lock.free()
        if starter is not None:
            _start_again(manager, starter, ended, say, warn)


def _start_again(
    manager: ServiceManager, starter: Starter, ended: bool, say: Say, warn: Say
) -> None:
    """Start the service, or else a daemon in place of one that *ended*.

    A service can be stopped now, also when no daemon ran before the update. systemd
    can start one during the update. It finds the lock held and ends, and systemd
    starts it no more.
    """
    try:
        if not _by_service(manager):
            if not ended:
                return
            starter.start()
    except NoDaemon as exc:
        warn(reason_of(exc))
        return
    say("Asked for a start of the ish daemon. In a few seconds, run: ish daemon status")


def _has_service(manager: ServiceManager) -> bool:
    """Return whether the service is installed, and False when nobody can say."""
    try:
        return manager.state().installed
    except ServiceError as exc:
        # Such as in a cron job, or on a system with no manager.
        log.info("Cannot read the state of the ish service: %s", exc)
        return False


def _by_service(manager: ServiceManager) -> bool:
    """Return whether the service manager took the request for a start."""
    if not _has_service(manager):
        return False
    try:
        # A start does nothing while the old process still ends.
        manager.restart()
    except ServiceError as exc:
        log.info("The service does not start the ish daemon: %s", exc)
        return False
    return True

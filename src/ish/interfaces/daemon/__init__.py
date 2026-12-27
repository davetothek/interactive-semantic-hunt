"""Keep the indexes of the paths of ``watch_trees`` current, for every client.

``ish`` brings the index up to date in front of every answer, and the MCP server
does so on a thread of its own. One tree with an editor, an agent, and a shell
gets three processes walking the same files and embedding the same text, and
nothing runs at all until one of them asks. ``ish daemon`` is the one process
that fills the index. It answers no search.

``Keeping`` reads the list again while it runs, so ``ish watch`` needs no new
start. It decides what runs now. The work runs in at most ``CHILDREN`` child
processes, one index in each, through an ``Indexer`` of
``bootstrap.build_indexer()``. So this process stays small, answers a signal while
a refresh runs, and touches no path of a tree itself. The embedding backend serves
one request at a time, so a second child does not embed faster. It keeps the small
trees current while the first one works for hours.

Every client reads the index itself. It finds the status file that
``StatusFiles`` keeps written, and leaves the refreshing to the daemon. With no
daemon, each client refreshes what it reads.

A program can also call the daemon over a private socket, or over a pipe on
Windows, for a refresh or for the state of an index. ``Entrance`` keeps it open, and
``Serving`` answers each program through ``ControlTools``. A daemon that no program
can call keeps its trees.

The daemon ends when a person or a program asks, and by itself. ``Ending`` decides
the second, and ``ENDS`` holds the exit code of each reason. A daemon that a host
started has nobody at its standard error, so it keeps a log file.
"""

import argparse
import contextlib
import logging
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import NamedTuple

from ish import bootstrap
from ish.application.board import Board
from ish.application.ending import FAILED_SECONDS, IDLE_SECONDS, Ending
from ish.application.keeping import Keeping
from ish.application.ports.channel import (
    DaemonRecord,
    Doorway,
    StartedBy,
    Unreachable,
)
from ish.application.ports.daemon import StopReason
from ish.application.problems import problem_of, text_of
from ish.interfaces.daemon._files import StatusFiles, running_beside
from ish.interfaces.daemon.serving import Entrance, Serving
from ish.interfaces.installed import replaced, version
from ish.interfaces.log import setup_logging
from ish.interfaces.log_file import LogFile, all_to, said_of
from ish.interfaces.plain import plain_line
from ish.interfaces.signals import terminated_as_interrupt
from ish.paths import on_windows
from ish.settings import ConfigError, load_settings

log = logging.getLogger("ish.daemon")

CHILDREN = 2
"""How many child processes work at a time."""

LOCK_SECONDS = 1.0
"""How long to wait for the lock of a daemon that ends now, such as at a restart."""

START_AGAIN = 75
"""The exit code that makes systemd and launchd start the daemon again.

Each other code but 0 does so too. After a 0, the service stays stopped until its
next start, such as the next login.
"""


NO_PATH = (
    "watch_trees names no path. Add one: ish watch PATH. With no path, the daemon "
    f"ends {IDLE_SECONDS / 60:.0f} minutes after its last use."
)


class End(NamedTuple):
    """The exit code of one end, and what a person reads of it, if anything."""

    code: int
    why: str = ""


ENDS: Mapping[StopReason, End] = {
    StopReason.ASKED: End(0),
    StopReason.REPLACED: End(0),
    StopReason.UPDATE: End(
        START_AGAIN, "The disk holds another version of ish, or gets one now."
    ),
    StopReason.MOVED: End(
        START_AGAIN, "The config names another directory for the indexes."
    ),
    StopReason.IDLE: End(
        0,
        "watch_trees names no path, and no program used the daemon for "
        f"{IDLE_SECONDS / 60:.0f} minutes.",
    ),
    StopReason.FAILED: End(
        1, f"No refresh succeeded for {FAILED_SECONDS / 60:.0f} minutes."
    ),
}


def _ended(take: Callable[[float], bool], pid: int) -> bool:
    """Return True when *pid* is a daemon of Windows that left its status behind.

    Nobody can ask there whether a process runs. Only the holder of the lock writes
    the record, so a daemon that the record names is gone when *take* gets the lock.
    """
    if not on_windows():
        return False
    with contextlib.suppress(Unreachable):
        record = bootstrap.read_daemon()
        return record is not None and record.pid == pid and take(LOCK_SECONDS)
    return False


def _refused(index: Path, take: Callable[[float], bool]) -> str | None:
    """Return why another program keeps the indexes in *index*, or None.

    *take* takes the lock of the daemon within some seconds, or returns False. The
    caller frees it, also after a refusal.

    A status file names a program that takes no lock, such as an ``ish-serve``
    of an earlier release. A daemon that starts now has no status file yet, so
    the lock alone lets one of two start.
    """
    other = running_beside(index, partial(_ended, take))
    if other is not None:
        return (
            f"The process {other.pid} keeps {other.tree} current, and one program "
            "keeps all trees. To use this one, stop that process first."
        )
    try:
        if take(LOCK_SECONDS):
            return None
    except Unreachable as exc:
        log.warning("Cannot lock %s. Start no second ish daemon.", exc.path)
        return None
    return (
        "Another ish daemon runs, or ish update does, and one daemon keeps all trees."
    )


def _enter(
    open_doorway: Callable[[], Doorway], held: Callable[[], bool], record: DaemonRecord
) -> Doorway:
    """Open the doorway, and write *record* with its address and its key.

    Each program finds them there. Nothing else of the daemon gets the key.
    Write it with the reason when the doorway does not open, while this daemon has
    *held* the lock. A program then learns why, and ``ish daemon stop`` finds the
    process.
    """
    try:
        doorway = open_doorway()
    except Unreachable as exc:
        if held():
            why = replace(record, obstacle=exc.kind, obstacle_path=str(exc.path))
            bootstrap.write_daemon(why)
        raise
    try:
        bootstrap.write_daemon(
            replace(record, address=doorway.address, key=doorway.key)
        )
    except Unreachable:
        doorway.close()
        raise
    return doorway


def _changed(loaded: str, place: Path) -> StopReason | None:
    """Return why another daemon must do the work from now on, or None.

    *loaded* is the version of ish that this process runs, and *place* the directory
    of the indexes as the config named it. Read both from the disk again. A look
    that fails changes nothing, and the next one looks again.
    """
    try:
        if replaced(loaded):
            return StopReason.UPDATE
        now = bootstrap.index_dir(load_settings(projects=False))
    except Exception:  # noqa: BLE001 - the read of the watch list reports the config
        return None
    return None if now == place else StopReason.MOVED


@contextlib.contextmanager
def _own_log() -> Iterator[Path | None]:
    """Send the log to the file of the daemon. Give its path, or None with no log.

    Call this as the holder of the daemon lock. A second daemon then takes nothing
    from the first one.
    """
    with contextlib.ExitStack() as ends:
        try:
            path, lock = bootstrap.daemon_log()
            why = "" if lock.take() else "another daemon writes it"
            ends.callback(lock.free)
            handler = None if why else LogFile(path)
        except Unreachable as exc:
            handler, why = None, f"{exc.kind}: {exc.path}"
        except OSError as exc:
            handler, why = None, text_of(problem_of(exc))
        if handler is None:
            log.warning("This ish daemon keeps no log: %s", why)
        ends.enter_context(all_to(handler or logging.NullHandler()))
        yield path if handler else None


def main(
    argv: list[str] | None = None,
    prog: str = "ish-daemon",
    started_by: StartedBy = "person",
) -> int:
    """Run the daemon until one of ``ENDS``. Return an exit code.

    *prog* is the name the usage line shows, because ``ish daemon`` starts this
    program as well.
    """
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Keep the indexes of the paths of watch_trees current, for "
        "every client that reads them. Run until ctrl+c or SIGTERM.",
        epilog="To add a path, run: ish watch PATH. To refresh one tree "
        "once, run: ish index PATH",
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
        "gives this. The daemon still runs in the foreground.",
    )
    args = parser.parse_args(argv)
    setup_logging(color=False)
    watch_list = bootstrap.build_watch_list()
    try:
        # A file of the directory it starts in decides nothing here.
        settings = load_settings(projects=False)
        paths = watch_list.trees()
    except ConfigError as exc:
        print(plain_line(f"{prog}: {exc}"), file=sys.stderr)
        return 1
    verbosity = max(settings.verbosity, args.verbose)
    setup_logging(verbosity=verbosity, color=False)
    place = bootstrap.index_dir(settings)
    index = place.resolve()
    lock = bootstrap.build_daemon_lock()
    refused = _refused(index, lock.take)
    if refused is not None:
        lock.free()
        print(plain_line(f"{prog}: {refused}"), file=sys.stderr)
        return 0
    record = DaemonRecord(
        address=str(bootstrap.daemon_socket()),
        pid=os.getpid(),
        version=version(),
        prefix=sys.prefix,
        index=index,
        started=time.time(),
        started_by="host" if args.detached else started_by,
    )
    with contextlib.ExitStack() as held:
        held.callback(lock.free)
        log_file = held.enter_context(_own_log()) if args.detached else None
        try:
            indexers = [
                bootstrap.build_indexer(verbosity, for_a_file=args.detached)
                for _child in range(CHILDREN)
            ]
            looks = partial(_changed, record.version, place)
            ending = Ending(looks, of_host=args.detached)
            board = Board()
            keeping = Keeping(
                indexers, board, watch_list, ending=ending, said_of=said_of
            )
            serving = Serving(keeping, board, record, log_file=log_file)
            entrance = Entrance(
                partial(
                    _enter, partial(bootstrap.build_doorway, lock), lock.held, record
                ),
                serving.admit,
                partial(bootstrap.forget_daemon, lock),
            )
            if not paths:
                # A program that starts the daemon needs no path.
                log.log(logging.INFO if args.detached else logging.WARNING, NO_PATH)
            files = StatusFiles(keeping, board, index)
            return _live(keeping, paths, files, entrance, serving)
        except Exception as exc:  # noqa: BLE001 - the text can hold a secret
            # The log closes next, so no hook of Python can write this line.
            log.error("The ish daemon ends: %s", text_of(problem_of(exc)))
            return 1


def _live(
    keeping: Keeping,
    paths: Sequence[Path],
    files: StatusFiles,
    entrance: Entrance,
    serving: Serving,
) -> int:
    """Keep *paths* until the daemon ends. Say why it ends, and return the code."""

    def leaving(reason: StopReason) -> None:
        why = ENDS[reason].why
        if why:
            log.warning("The ish daemon ends. %s", why)
        else:
            log.info("Stopping")
        serving.leave(reason)

    # SIGTERM leaves as an interrupt does, so the status files go too.
    with terminated_as_interrupt():
        try:
            # The last one here ends first. A second ctrl+c can end the wait for the
            # children, and kills them.
            with contextlib.ExitStack() as ends:
                ends.callback(serving.close)
                ends.callback(entrance.close)
                ends.callback(files.close)
                files.start()
                keeping.keep(paths)
                entrance.open()
                log.info("Keeping %d paths current", len(paths))
                return ENDS[keeping.run(leaving)].code
        except KeyboardInterrupt:
            return ENDS[StopReason.ASKED].code

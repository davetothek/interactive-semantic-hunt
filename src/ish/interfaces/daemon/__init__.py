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

A program can also call the daemon over a private socket, for a refresh or for
the state of an index. ``Entrance`` keeps the socket open, and ``Serving`` answers
each program through ``ControlTools``. A daemon with no socket keeps its trees.
"""

import argparse
import contextlib
import logging
import os
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

from ish import bootstrap
from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports.channel import (
    DaemonRecord,
    Doorway,
    StartedBy,
    Unreachable,
)
from ish.application.problems import problem_of, text_of
from ish.interfaces.daemon._files import StatusFiles, running_beside
from ish.interfaces.daemon.serving import Entrance, Serving
from ish.interfaces.installed import version
from ish.interfaces.log import setup_logging
from ish.interfaces.plain import plain_line
from ish.interfaces.signals import terminated_as_interrupt
from ish.settings import ConfigError, load_settings

log = logging.getLogger("ish.daemon")

CHILDREN = 2
"""How many child processes work at a time."""

LOCK_SECONDS = 1.0
"""How long to wait for the lock of a daemon that ends now, such as at a restart."""


def _refused(index: Path, take: Callable[[float], bool]) -> str | None:
    """Return why another program keeps the indexes in *index*, or None.

    *take* takes the lock of the daemon within some seconds, or returns False.

    A status file names a program that takes no lock, such as an ``ish-serve``
    of an earlier release. A daemon that starts now has no status file yet, so
    the lock alone lets one of two start.
    """
    other = running_beside(index)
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
    return "Another ish daemon runs, and one daemon keeps all trees."


def _enter(open_doorway: Callable[[], Doorway], record: DaemonRecord) -> Doorway:
    """Open the doorway, and write *record*, where each program finds it."""
    doorway = open_doorway()
    try:
        bootstrap.write_daemon(record)
    except Unreachable:
        doorway.close()
        raise
    return doorway


def main(
    argv: list[str] | None = None,
    prog: str = "ish-daemon",
    started_by: StartedBy = "person",
) -> int:
    """Run the daemon until ctrl+c, SIGTERM, or a ``stop`` call. Return an exit code.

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
    if not paths:
        # A service that ends with 0 stays stopped until somebody starts it.
        said = "watch_trees names no path. Add one: ish watch PATH"
        print(f"{prog}: {said}", file=sys.stderr)
        return 0
    index = bootstrap.index_dir(settings).resolve()
    lock = bootstrap.build_daemon_lock()
    refused = _refused(index, lock.take)
    if refused is not None:
        print(plain_line(f"{prog}: {refused}"), file=sys.stderr)
        return 0
    board = Board()
    indexers = [bootstrap.build_indexer(verbosity) for _child in range(CHILDREN)]
    keeping = Keeping(indexers, board, watch_list)
    files = StatusFiles(keeping, board, index)
    record = DaemonRecord(
        address=str(bootstrap.daemon_socket()),
        pid=os.getpid(),
        version=version(),
        prefix=sys.prefix,
        index=index,
        started=time.time(),
        started_by=started_by,
    )
    serving = Serving(keeping, board, record)
    entrance = Entrance(
        partial(_enter, partial(bootstrap.build_doorway, lock), record),
        serving.admit,
        partial(bootstrap.forget_daemon, lock),
    )
    # SIGTERM leaves as an interrupt does, so the status files go too.
    with terminated_as_interrupt():
        try:
            # The last one here ends first. A second ctrl+c can end the wait for the
            # children, and kills them.
            with contextlib.ExitStack() as ends:
                ends.callback(lock.free)
                ends.callback(serving.close)
                ends.callback(entrance.close)
                ends.callback(files.close)
                files.start()
                keeping.keep(paths)
                entrance.open()
                log.info("Keeping %d paths current", len(paths))
                keeping.run(serving.leave)
        except KeyboardInterrupt:
            log.info("Stopping")
        except Exception as exc:  # noqa: BLE001 - the text can hold a secret
            log.error("The ish daemon ends: %s", text_of(problem_of(exc)))
            return 1
    return 0

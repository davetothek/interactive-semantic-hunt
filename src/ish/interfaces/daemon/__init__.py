"""Keep the indexes of the paths of ``watch_trees`` current, for every client.

``ish`` brings the index up to date in front of every answer, and the MCP server
does so on a thread of its own. One tree with an editor, an agent, and a shell
gets three processes walking the same files and embedding the same text, and
nothing runs at all until one of them asks. ``ish daemon`` is the one process
that fills the index, and it answers no query.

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
"""

import argparse
import logging
import sys
from collections.abc import Callable
from pathlib import Path

from ish import bootstrap
from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports.channel import Unreachable
from ish.interfaces.daemon._files import StatusFiles, running_beside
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


def main(argv: list[str] | None = None, prog: str = "ish-daemon") -> int:
    """Run the daemon until ctrl+c or SIGTERM. Return an exit code.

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
    # SIGTERM leaves as an interrupt does, so the status files go too.
    with terminated_as_interrupt():
        try:
            files.start()
            keeping.keep(paths)
            log.info("Keeping %d paths current", len(paths))
            keeping.run()
        except KeyboardInterrupt:
            log.info("Stopping")
        finally:
            # A second ctrl+c can end the wait for the children, and kills them.
            files.close()
            lock.free()
    return 0

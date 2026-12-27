"""Keep the indexes of the trees of ``serve_trees`` current, for every client.

``ish`` brings the index up to date in front of every answer, and the MCP server
does so on a thread of its own. One tree with an editor, an agent, and a shell
gets three processes walking the same files and embedding the same text, and
nothing runs at all until one of them asks. ``ish daemon`` is the one process
that fills the index, and it answers no query.

``Keeping`` decides what runs now, one index at a time, because the embedding
backend serves one request at a time. The work runs in a child process, through
the ``Indexer`` of ``bootstrap.build_indexer()``. So this process stays small,
answers a signal while a refresh runs, and touches no path of a tree itself.

Every client reads the index itself. It finds the status file that
``StatusFiles`` keeps written, and leaves the refreshing to the daemon. With no
daemon, each client refreshes what it reads.
"""

import argparse
import logging
import os
import sys
from collections.abc import Callable, Sequence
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

LOCK_SECONDS = 1.0
"""How long to wait for the lock of a daemon that ends now, such as at a restart."""


def absolute(trees: Sequence[str]) -> list[Path]:
    """Return *trees* as absolute paths, each one once.

    Ask the disk nothing, so a link stays a link here.
    """
    paths = [Path(os.path.abspath(Path(tree).expanduser())) for tree in trees]
    return list(dict.fromkeys(paths))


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
        description="Keep the indexes of the trees of serve_trees current, for "
        "every client that reads them. Run until ctrl+c or SIGTERM.",
        epilog="To add a tree, run: ish service add PATH. To refresh one tree "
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
    try:
        # A file of the directory it starts in decides nothing here.
        settings = load_settings(projects=False)
    except ConfigError as exc:
        print(plain_line(f"{prog}: {exc}"), file=sys.stderr)
        return 1
    verbosity = max(settings.verbosity, args.verbose)
    setup_logging(verbosity=verbosity, color=False)
    paths = absolute(settings.serve_trees)
    if not paths:
        # A service that ends with 0 stays stopped until somebody adds a tree.
        said = "serve_trees names no tree. Add one: ish service add PATH"
        print(f"{prog}: {said}", file=sys.stderr)
        return 0
    index = bootstrap.index_dir(settings).resolve()
    lock = bootstrap.build_daemon_lock()
    refused = _refused(index, lock.take)
    if refused is not None:
        print(plain_line(f"{prog}: {refused}"), file=sys.stderr)
        return 0
    board = Board()
    indexer = bootstrap.build_indexer(verbosity)
    keeping = Keeping(indexer, board)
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
            try:
                indexer.stop()
            finally:
                # A second ctrl+c can end the wait for the indexer.
                files.close()
                lock.free()
    return 0

"""``ish daemon``: keep the indexes current, or act on the daemon that does.

    ish daemon                  run the daemon in this terminal
    ish daemon status           which daemon runs, and how each index is
    ish daemon stop             end it, also when it does not answer
    ish daemon restart          end it, and start another one in the background

The last three find the daemon of the user, whoever started it, and whatever
directory it writes. ``interfaces/daemon_control.py`` ends it and starts it.
``interfaces/daemon/`` is the daemon itself.
"""

import argparse
import sys
import time

from ish import bootstrap
from ish.application.freshness import old_service
from ish.application.ports.daemon import Absence, DaemonState, NoDaemon
from ish.interfaces import processes
from ish.interfaces.cli.watch import HOW_TO_START
from ish.interfaces.daemon_control import (
    FAILURES,
    about_lines,
    index_line,
    reason_of,
    restart_daemon,
    stop_daemon,
)
from ish.interfaces.installed import version
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain_line

ACTIONS = ("status", "stop", "restart")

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
    try:
        if args.action == "status":
            return _status()
        act = {"stop": stop_daemon, "restart": restart_daemon}[args.action]
        act(print)
        return 0
    except FAILURES as exc:
        print(plain_line(f"ish daemon: {reason_of(exc)}"), file=sys.stderr)
        return 1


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
    lines = about_lines(state, now)
    lines += [
        f"  {processes.shown(tree.tree)}  {index_line(tree, now)}"
        for tree in state.trees
    ]
    if not state.trees:
        lines.append("  It has no index to show yet.")
    lines.append(
        "  A path of watch_trees can be missing here. To see each one, run: ish watch"
    )
    return [plain_line(line) for line in lines]

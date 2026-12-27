"""``ish watch`` and ``ish unwatch``: choose the paths that ish daemon keeps current.

    ish watch                   list the paths, with what the daemon does with each
    ish watch PATH...           add these paths
    ish unwatch PATH...         remove them, and leave their indexes

The paths are ``watch_trees`` in the config file of the user. A daemon that
runs reads them again by itself.
"""

import argparse
import sys
import time
from pathlib import Path

from ish import bootstrap
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.service import TAKES_IT, daemon_runs, describe, kept, watched
from ish.settings import ConfigError

NO_PATH = "watch_trees names no path. Add one: ish watch PATH"

HOW_TO_START = (
    "No ish daemon runs. To start one now and at each login, run: "
    "ish install service. To start one in this terminal, run: ish daemon"
)

FORGET = "To delete an index too, run ish --forget PATH after that."
"""A daemon that has not read the change yet can build a deleted index again."""


def path_lines(trees: list[Path]) -> list[str]:
    """Return one line for each of *trees*, and for each other path with a daemon."""
    now = time.time()
    return [
        plain_line(f"{item.tree}  {describe(item, now)}") for item in kept(trees, now)
    ]


def main(argv: list[str] | None = None, *, remove: bool = False) -> int:
    """Run ``ish watch``, or ``ish unwatch`` with *remove*. Return an exit code."""
    name = "unwatch" if remove else "watch"
    parser = argparse.ArgumentParser(
        prog=f"ish {name}",
        description="Remove paths from watch_trees, the list of ish daemon. Their "
        "indexes stay."
        if remove
        else "Add paths to watch_trees, which ish daemon keeps current. With no "
        "path, list them.",
    )
    parser.add_argument(
        "paths", nargs="+" if remove else "*", metavar="PATH", help="A folder."
    )
    args = parser.parse_args(argv)
    setup_logging(color=resolve_color("auto"))
    try:
        if not args.paths:
            return _list()
        change = _unwatch if remove else _watch
        # Each path is a change of its own, so say what each one did.
        changed = [change(Path(path).expanduser().resolve()) for path in args.paths]
    except (ConfigError, OSError, RuntimeError) as exc:
        # A "~" of a user that this machine does not know is a RuntimeError.
        sys.stderr.write(f"ish {name}: {plain(str(exc))}\n")
        return 1
    if not daemon_runs():
        # With no daemon, a remove has its effect now.
        print("" if remove else f"{HOW_TO_START}\n", end="")
    elif any(changed):
        print(f"{TAKES_IT}\n{FORGET}" if remove else TAKES_IT)
    return 1 if remove and not all(changed) else 0


def _list() -> int:
    trees = watched()
    lines = path_lines(trees)
    print("\n".join(lines if trees else [*lines, NO_PATH]))
    if trees and not daemon_runs():
        sys.stderr.write(f"{HOW_TO_START}\n")
    return 0


def _watch(tree: Path) -> bool:
    """Add *tree*, and say so. Return False when the list had it."""
    added = bootstrap.build_watch_list().add(tree)
    said = "Added to watch_trees" if added else "watch_trees has it already"
    print(plain_line(f"{said}: {tree}"))
    outer = next((other for other in watched() if other in tree.parents), None)
    if outer is not None:
        print(
            plain_line(
                f"{outer} is in the list too, so the daemon builds no index of its "
                f"own for this folder. The index of {outer} holds it, unless git or an "
                "option leaves it out. A worktree of its repository gets its own index."
            )
        )
    return added


def _unwatch(tree: Path) -> bool:
    """Remove *tree*, and say so. Return False when the list did not have it."""
    removed = bootstrap.build_watch_list().remove(tree)
    said = "Removed from watch_trees" if removed else "watch_trees does not have it"
    print(plain_line(f"{said}: {tree}"), file=sys.stdout if removed else sys.stderr)
    return removed

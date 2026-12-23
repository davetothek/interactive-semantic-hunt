"""``ish install`` and ``ish uninstall``: set up what works beside ish.

    ish install                     each target, and whether it is installed
    ish install TARGET...           install them
    ish install --dry-run TARGET... say what an install does, and do nothing
    ish uninstall TARGET...         remove them

The targets are the service, a launcher of the window, the completion of
the shell, and the Neovim client. Each writes below the home directory
of the user alone.
"""

import argparse
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from ish.interfaces import install as installs
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain, plain_line

Targets = Callable[[Path, str], Mapping[str, installs.Target]]


def status_lines(targets: Mapping[str, installs.Target]) -> list[str]:
    """Return one line for each target: its name, its state, and what it is."""
    width = max(len(name) for name in targets)
    return [
        f"{name:<{width}}  {target.state().said()}\n{'':<{width}}  {target.summary}"
        for name, target in targets.items()
    ]


def _parser(prog: str, remove: bool, names: list[str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Remove what ish install set up."
            if remove
            else "Set up what works beside ish. With no target, list each one."
        ),
    )
    parser.add_argument(
        "targets",
        nargs="+" if remove else "*",
        metavar="TARGET",
        help=f"One of: {', '.join(names)}.",
    )
    parser.add_argument(
        "--tree",
        default=".",
        metavar="PATH",
        help="The tree of the launcher (default: this directory).",
    )
    parser.add_argument(
        "--shell",
        default="",
        choices=installs.SHELLS,
        help="The shell of the completion (default: the shell of the user).",
    )
    if not remove:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Say what an install does, and do nothing.",
        )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    remove: bool = False,
    targets: Targets = installs.targets,
) -> int:
    """Run ``ish install``, or ``ish uninstall`` when *remove*. Return an exit code."""
    prog = "ish uninstall" if remove else "ish install"
    names = list(targets(Path("."), ""))
    parser = _parser(prog, remove, names)
    args = parser.parse_args(argv)
    unknown = [name for name in args.targets if name not in names]
    if unknown:
        parser.error(f"{unknown[0]} is no target. Name one of: {', '.join(names)}.")
    setup_logging(color=resolve_color("auto"))
    found = targets(Path(args.tree).expanduser().resolve(), args.shell)
    write = sys.stdout.write
    if not args.targets:
        write("\n".join(status_lines(found)) + "\n")
        return 0
    code = 0
    for name in dict.fromkeys(args.targets):
        target = found[name]
        try:
            if remove:
                lines = target.uninstall()
            elif args.dry_run:
                lines = target.steps()
            else:
                lines = target.install()
        except installs.InstallError as exc:
            sys.stderr.write(f"{plain(f'{prog} {name}: {exc}')}\n")
            code = 1
            continue
        write("".join(f"{plain_line(line)}\n" for line in lines))
    return code

"""``ish service``: run ish daemon as a service of the user.

    ish service                 the service, and each path it keeps
    ish service install         the same as: ish install service
    ish service uninstall       the same as: ish uninstall service
    ish service start | stop | restart
    ish service refresh [PATH...]   ask for a refresh now

``ish watch`` and ``ish unwatch`` choose the paths.
"""

import argparse
import sys
from pathlib import Path

from ish import bootstrap
from ish.application.ports.service_manager import ServiceError, ServiceManager
from ish.interfaces import heartbeat
from ish.interfaces import install as installs
from ish.interfaces.cli.watch import NO_PATH, path_lines
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.service import watched
from ish.settings import ConfigError

ACTIONS = ("status", "install", "uninstall", "start", "stop", "restart")


def status_lines(manager: ServiceManager, color: bool) -> list[str]:
    """Return the report of ``ish service``: the service, then each path."""
    state = manager.state()
    if state.running:
        said, code = "installed, running", "32"
    elif state.installed:
        said, code = "installed, stopped", "33"
    else:
        said, code = "not installed", "2"
    if state.installed and not state.enabled:
        # Install enables a service that someone disabled.
        said, code = f"{said}, does not start at login", "33"
    mark = f"\x1b[{code}m{said}\x1b[0m" if color else said
    lines = [f"service: {mark}"]
    trees = watched()
    if not trees:
        lines.append(NO_PATH)
    return [*lines, *(f"  {line}" for line in path_lines(trees))]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ish service",
        description="Run ish daemon as a service of the user. ish watch chooses "
        "its paths.",
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=[*ACTIONS, "refresh"],
        help="What to do (default: status).",
    )
    parser.add_argument("paths", nargs="*", metavar="PATH", help="Paths to refresh.")
    return parser


def main(argv: list[str] | None = None, manager: ServiceManager | None = None) -> int:
    """Run ``ish service`` with *argv*. Return an exit code."""
    args = _parser().parse_args(argv)
    setup_logging(color=resolve_color("auto"))
    manager = manager or bootstrap.build_service_manager()
    write = sys.stdout.write
    try:
        if args.action == "status":
            color = resolve_color("auto", sys.stdout)
            write("\n".join(status_lines(manager, color)) + "\n")
        elif args.action in ("install", "uninstall"):
            # Both are targets of ish install, which this spelling still runs.
            target = installs.Service(manager)
            lines = getattr(target, args.action)()
            write("".join(f"{plain_line(line)}\n" for line in lines))
            verb = args.action
            sys.stderr.write(f"ish service {verb} is also: ish {verb} service\n")
        elif args.action in ("start", "stop", "restart"):
            getattr(manager, args.action)()
        else:
            named = [Path(p).expanduser().resolve() for p in args.paths]
            for tree in named or watched():
                heartbeat.nudge(tree)
                write(f"{plain_line(f'Asked {tree} to refresh.')}\n")
    except (ServiceError, installs.InstallError, ConfigError) as exc:
        sys.stderr.write(f"ish service: {plain(str(exc))}\n")
        return 1
    return 0

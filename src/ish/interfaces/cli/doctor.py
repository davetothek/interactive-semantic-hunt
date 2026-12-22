"""``ish doctor``: check what ish needs on this machine, and print the report.

One line for each check, marked by its level, and the fix beneath a
check that is not ok. The exit code is 1 when a check fails, so a script
can run it.
"""

import argparse
import sys
from pathlib import Path

from ish.interfaces import doctor
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain
from ish.interfaces.python.api import Ish

MARKS = {doctor.OK: "ok", doctor.WARN: "warn", doctor.FAIL: "FAIL", doctor.INFO: "--"}
COLORS = {doctor.OK: "32", doctor.WARN: "33", doctor.FAIL: "31", doctor.INFO: "2"}


def render(report: list[doctor.Check], color: bool) -> str:
    """Return *report* as lines, the mark of each colored when *color* is set."""
    lines = []
    for check in report:
        mark = f"{MARKS[check.level]:>4}"
        if color:
            mark = f"\x1b[{COLORS[check.level]}m{mark}\x1b[0m"
        lines.append(f"{mark}  {plain(f'{check.area}: {check.detail}')}")
        if check.fix and check.level != doctor.OK:
            lines.append(f"      {plain(check.fix)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run ``ish doctor`` with *argv*. Return 1 when a check fails."""
    parser = argparse.ArgumentParser(
        prog="ish doctor",
        description="Check the config, the backends, the index, and the servers.",
    )
    parser.add_argument("path", nargs="?", default=".", help="The tree to check.")
    args = parser.parse_args(argv)
    setup_logging(color=resolve_color("auto"))
    tree = Path(args.path).expanduser().resolve()
    with Ish(tree) as session:
        report = doctor.run(tree, session)
    sys.stdout.write(render(report, color=resolve_color("auto", sys.stdout)) + "\n")
    return 1 if doctor.worst(report) == doctor.FAIL else 0

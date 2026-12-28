"""``ish doctor``: check what ish needs on this machine, and print the report.

One line for each check, marked by its level, and the fix beneath a
check that is not ok. The exit code is 1 when a check fails, so a script
can run it.
"""

import argparse
import sys
from contextlib import suppress
from pathlib import Path

from ish.interfaces import doctor
from ish.interfaces.doctor import OPEN_SECONDS
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.api import Ish
from ish.settings import ConfigError

MARKS = {doctor.OK: "ok", doctor.WARN: "warn", doctor.FAIL: "FAIL", doctor.INFO: "--"}
COLORS = {doctor.OK: "32", doctor.WARN: "33", doctor.FAIL: "31", doctor.INFO: "2"}

CLOSE_SECONDS = 5.0
"""How long the session has to close its indexes."""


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
        description="Check the config, the backends, the index, and the daemon.",
    )
    parser.add_argument("path", nargs="?", default=".", help="The tree to check.")
    args = parser.parse_args(argv)
    setup_logging(color=resolve_color("auto"))
    try:
        session = doctor.within(OPEN_SECONDS, lambda: Ish(args.path))
    except doctor.NoAnswer as exc:
        sys.stderr.write(f"ish doctor: {plain_line(args.path)}: {exc}.\n")
        return 1
    except ConfigError:
        # Every other check needs the settings.
        report = doctor.check_config(Path(args.path).expanduser().resolve())
    else:
        report = doctor.run(session.path, session)
        # A check that hangs can hold a lock of the session.
        with suppress(doctor.NoAnswer):
            doctor.within(CLOSE_SECONDS, session.close)
    sys.stdout.write(render(report, color=resolve_color("auto", sys.stdout)) + "\n")
    return 1 if doctor.worst(report) == doctor.FAIL else 0

"""``ish update``: install the newest ish from PyPI, the way ish was installed.

The person asks, so the program asks PyPI now, whatever the day limit
of the notice says. It runs the command of the tool that installed ish,
and shows that command first. For an install whose tool it cannot name,
it says what is out and runs nothing.

``updates.apply()`` lets no ish daemon run during the update. A daemon that ran before
runs again after it, also when the update fails. SIGTERM does not end the update in the
middle. A closed terminal ends the tool, and then the daemon runs again when the install
is still whole.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from ish.domain.release import newer
from ish.interfaces import updates
from ish.interfaces.installed import installed, version
from ish.interfaces.plain import plain_line


def main(
    argv: list[str] | None = None,
    *,
    ask: Callable[[], str | None] | None = None,
    prefix: Path | None = None,
    run: updates.Run | None = None,
) -> int:
    """Run ``ish update`` with *argv*. Return 1 when ish is not updated as asked."""
    parser = argparse.ArgumentParser(
        prog="ish update",
        description="Install the newest ish from PyPI, with the tool that "
        "installed this one: uv, pipx, or mise.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Say whether a newer ish is out, and install nothing.",
    )
    args = parser.parse_args(argv)
    current = version()
    out = updates.latest(ask=ask, every=0)
    if not out:
        sys.stderr.write("ish update: PyPI did not say which version is out.\n")
        return 1
    if not newer(out, current):
        print(f"ish {current} is the newest version.")
        return 0
    tool = installed(prefix or Path(sys.prefix))
    found = updates.Update(current, out, updates.command(tool), updates.pinned(tool))
    print(f"ish {out} is out, and this is {current}.")
    if args.check:
        print(found.advice())
        return 0
    if found.pinned:
        print(found.advice())
        return 0
    if not found.command:
        print(
            "ish cannot tell which tool installed it. Update it the way you "
            "installed it, for example with pip install --upgrade "
            f"{updates.PACKAGE}."
        )
        return 1
    print(f"Running: {found.line()}", flush=True)
    if not updates.apply(found, run, say=print, warn=_warn):
        sys.stderr.write(
            f"ish update: the update failed. Run it by hand: {found.line()}\n"
        )
        return 1
    print(
        f"Updated to {out}. A window or a server that runs keeps {current} "
        "until it starts again."
    )
    return 0


def _warn(text: str) -> None:
    print(plain_line(f"ish update: {text}"), file=sys.stderr)

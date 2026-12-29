"""The version program of ish: ``ish --version`` with no other word on the line.

It reads the version and the config files, and imports no search. A line with
more words goes to the program that it names, whose parser calls
``show_version()`` too.
"""

import sys

from ish.interfaces import installed
from ish.interfaces.log import setup_logging
from ish.interfaces.plain import plain
from ish.interfaces.updates import Update, available, notice
from ish.settings import ConfigError, load_settings


def main() -> int:
    """Print the version. Return an exit code."""
    setup_logging(color=False)
    try:
        show_version()
    except Exception as exc:
        print(plain(f"ish: {exc}"), file=sys.stderr)
        return 1
    return 0


def show_version() -> None:
    """Print the version, and the line of a newer ish that is known to be out."""
    print(f"ish {installed.version()}")
    found = _kept_update()
    if found is not None:
        print(notice(found))


def _kept_update() -> Update | None:
    """Return the update the last question to PyPI found, with no new question.

    Read ``check_updates`` from the config files. A config that cannot be
    read gives no notice, because the version is what was asked for.
    """
    try:
        enabled = load_settings().check_updates
    except ConfigError:
        return None
    return available(enabled, fresh=False)

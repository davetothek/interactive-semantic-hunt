"""Say when a newer ish is out, and update ish the way it was installed.

ish asks PyPI for its newest version at most once a day, and keeps the
answer in the state directory. A search, the picker, and a tool call of
an agent never wait for the network. The window and the picker ask on a
thread, and ``ish --version`` reads only what is kept. A network that
does not reach PyPI gives no notice and no error. ``check_updates``
turns the question off.

ish updates itself only for a tool that ``installed`` names and that
fetches ish from PyPI: uv, pipx, and the pipx backend of mise. For any
other install, ish says what is out and leaves the update to the
person, because the command of a wrong tool breaks the install. Nothing
updates without a person asking: ``ish update``, or a button in the
window.
"""

import json
import logging
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ish import paths, programs
from ish.domain.release import newer
from ish.interfaces.installed import (
    MISE,
    PACKAGE,
    PIPX,
    UV,
    Installed,
    installed,
    typed,
    version,
)
from ish.interfaces.signals import not_terminated

log = logging.getLogger(__name__)

# Where PyPI says the newest version of ish, in ``info.version``.
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"

# Seconds between two questions to PyPI, and how long one may take.
DAY = 24 * 60 * 60
TIMEOUT_SECONDS = 3.0

# The most bytes of the answer of PyPI. It lists each file of each release,
# at about 1 KB a file, so this holds about 4,000 files.
MAX_REPLY_BYTES = 4 * 1024 * 1024

STATE_FILE = "update.json"

Run = Callable[..., Any]


@dataclass(frozen=True, slots=True)
class Update:
    """A newer ish: the version that runs, the one out, and how to update."""

    current: str
    latest: str
    command: tuple[str, ...] = ()
    # The exact version the tool was installed with, which ish keeps.
    pinned: str = ""

    def line(self) -> str:
        """Return the update command as a person types it, or empty."""
        return typed(self.command)

    def advice(self) -> str:
        """Return one sentence that says how to update."""
        if self.command:
            return "Run: ish update"
        if self.pinned:
            return f"ish is pinned to {self.pinned}, so ish update leaves it."
        return "Update ish the way you installed it."


def pinned(found: Installed) -> str:
    """Return the exact version a uv tool of ish was installed with, or empty.

    A person who names one version chose it, so ish updates no such tool.
    """
    given = str((found.requirement or {}).get("specifier", ""))
    return given if found.kind == UV and given.startswith("==") else ""


def command(found: Installed) -> tuple[str, ...]:
    """Return the command that updates ish for the tool *found*, or nothing.

    Give nothing for a tool pinned to one version. ``uv tool upgrade``
    keeps a range, such as ``>=0.17``, and moves within it.
    """
    if not found.from_pypi or pinned(found):
        return ()
    if found.kind == UV:
        return ("uv", "tool", "upgrade", PACKAGE)
    if found.kind == PIPX:
        return ("pipx", "upgrade", PACKAGE)
    if found.kind == MISE:
        return ("mise", "upgrade", found.tool)
    return ()


def state_path() -> Path:
    """Return the file that keeps the last answer of PyPI."""
    return paths.state_dir() / STATE_FILE


def kept(path: Path | None = None) -> tuple[float, str]:
    """Return when PyPI was last asked, and the version it gave, or empty."""
    try:
        read = json.loads((path or state_path()).read_text(encoding="utf-8"))
        return float(read["checked"]), str(read.get("latest") or "")
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0, ""


def pypi_version(timeout: float = TIMEOUT_SECONDS) -> str | None:
    """Ask PyPI for the newest version of ish. Return None when it gives none."""
    import http.client
    import urllib.request

    from ish.bootstrap import read_json

    request = urllib.request.Request(PYPI_URL, headers={"Accept": "application/json"})
    try:
        found = read_json(request, MAX_REPLY_BYTES, timeout)["info"]["version"]
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None
    return found if isinstance(found, str) else None


def latest(
    *,
    path: Path | None = None,
    ask: Callable[[], str | None] | None = None,
    now: float | None = None,
    every: float = DAY,
) -> str:
    """Return the newest version of ish, from PyPI at most once in *every* seconds.

    Keep the time of each question, also of one that PyPI did not answer,
    so a machine with no network does not wait on each run. Return the
    version kept before when PyPI gives none, or empty.
    """
    path = path or state_path()
    moment = time.time() if now is None else now
    checked, before = kept(path)
    if checked and 0 <= moment - checked < every:
        return before
    found = (ask or pypi_version)() or before
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked": moment, "latest": found}), "utf-8")
    except OSError:
        pass
    return found


def available(
    enabled: bool,
    *,
    fresh: bool = True,
    current: str | None = None,
    prefix: Path | None = None,
    environ: Mapping[str, str] | None = None,
    path: Path | None = None,
    ask: Callable[[], str | None] | None = None,
    now: float | None = None,
) -> Update | None:
    """Return the update that is out for this ish, or None.

    With *enabled* False, ask nothing. With *fresh* False, read only
    what is kept, so the caller never waits on the network.
    """
    if not enabled:
        return None
    running = current or version()
    if fresh:
        out = latest(path=path, ask=ask, now=now)
    else:
        out = kept(path)[1]
    if not newer(out, running):
        return None
    found = installed(prefix or Path(sys.prefix), environ)
    return Update(running, out, command(found), pinned(found))


def notice(update: Update) -> str:
    """Return the one line that says an update is out."""
    return (
        f"ish {update.latest} is out, and this is {update.current}. {update.advice()}"
    )


def apply(
    update: Update,
    run: Run | None = None,
    *,
    say: Callable[[str], object] = log.info,
    warn: Callable[[str], object] = log.warning,
) -> bool:
    """Run the command of *update*, and show its output. Return True when it worked.

    End the ish daemon first, and hold its lock meanwhile, so no program starts one
    from an install that is half new. A daemon that ran before runs again after the
    update, also when the update fails. *say* and *warn* get each line about it.

    Run the command outside every tree. pipx starts pip with ``python -m``, which
    looks for pip in the working directory first.
    """
    if not update.command:
        return False
    # ``ish --version`` imports this module, and reads no index.
    from ish.interfaces.daemon_control import no_daemon_meanwhile

    with not_terminated(), no_daemon_meanwhile(say, warn):
        try:
            done = (run or programs.run)(
                list(update.command), check=False, cwd=programs.outside_every_tree()
            )
            return done.returncode == 0
        except OSError:
            return False

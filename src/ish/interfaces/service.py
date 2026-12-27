"""Run ish serve as a service of the user, which starts at login.

One service, ``ish-serve``, runs ``ish serve`` with no tree, so it keeps
the trees that ``serve_trees`` names. Each system starts it its own way,
and none needs the rights of an administrator:

- Linux: a unit of the systemd user manager.
- macOS: a LaunchAgent of launchd.
- Windows: a task of the Task Scheduler, at logon.

The service runs the module of the server through the Python that runs
ish now, so it needs no ``ish`` on the ``PATH``. On Windows that is
``pythonw.exe``, which opens no console window.

Whether the service is installed comes from the system. Whether a server
runs comes from the status files every client reads, so a server that a
shell started shows too.
"""

import os
import plistlib
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ish import programs
from ish.interfaces import heartbeat
from ish.settings import ConfigError, load_settings, user_config_path

NAME = "ish-serve"
LABEL = "io.github.davetothek.ish.serve"
MODULE = "ish.interfaces.daemon"

Run = Callable[..., subprocess.CompletedProcess]


class ServiceError(Exception):
    """Raise when the system refuses a step. The message names the command."""


@dataclass(frozen=True, slots=True)
class State:
    """Whether the service is installed, starts at login, and runs now."""

    installed: bool
    enabled: bool
    running: bool


def python(platform: str = sys.platform, executable: str = sys.executable) -> str:
    """Return the Python the service runs, with no console window on Windows."""
    if platform == "win32":
        quiet = Path(executable).with_name("pythonw.exe")
        if quiet.is_file():
            return str(quiet)
    return executable


def command(platform: str = sys.platform) -> list[str]:
    """Return the command line of the service.

    ``--service`` keeps the trees of ``serve_trees`` alone. A service
    starts in the home directory, which it must never keep. ``-P`` runs
    no module of that directory.
    """
    return [python(platform), "-P", "-m", MODULE, "--service"]


class Manager:
    """Install, start, stop, and read one service, the way one system does."""

    def __init__(self, run: Run = programs.run, home: Path | None = None) -> None:
        self._run = run
        self._home = home or Path.home()

    def _call(self, words: Sequence[str], *, check: bool = True) -> str:
        """Run *words*, and return what it printed. Raise for a failure when *check*."""
        try:
            done = self._run(
                list(words), capture_output=True, text=True, check=False, timeout=30
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ServiceError(f"Cannot run {' '.join(words)}: {exc}") from exc
        if check and done.returncode != 0:
            said = (done.stderr or done.stdout).strip()
            raise ServiceError(f"{' '.join(words)} failed: {said}")
        return done.stdout if done.returncode == 0 else ""

    def install(self, path: str) -> None:
        """Install the service with *path* as its PATH, and start it."""
        raise NotImplementedError

    def uninstall(self) -> None:
        """Stop the service, and remove it."""
        raise NotImplementedError

    def start(self) -> None:
        """Start the service now."""
        raise NotImplementedError

    def stop(self) -> None:
        """Stop the service now. It starts again at the next login."""
        raise NotImplementedError

    def restart(self) -> None:
        """Start the service again, so it reads serve_trees again."""
        self.stop()
        self.start()

    def state(self) -> State:
        """Return whether the service is installed, enabled, and running."""
        raise NotImplementedError


class Systemd(Manager):
    """A unit of the systemd user manager."""

    @property
    def unit(self) -> Path:
        """Return the file of the unit."""
        config = os.environ.get("XDG_CONFIG_HOME") or str(self._home / ".config")
        return Path(config) / "systemd" / "user" / f"{NAME}.service"

    def text(self, path: str) -> str:
        """Return the unit, which runs the server with *path* as its PATH."""
        words = " ".join(f'"{word}"' for word in command("linux"))
        return (
            "[Unit]\n"
            "Description=ish serve: keep the indexes of serve_trees current\n"
            "\n"
            "[Service]\n"
            f"ExecStart={words}\n"
            f'Environment="PATH={path}"\n'
            "Restart=on-failure\n"
            "RestartSec=10\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )

    def install(self, path: str) -> None:
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        self.unit.write_text(self.text(path), encoding="utf-8")
        self._call(["systemctl", "--user", "daemon-reload"])
        self._call(["systemctl", "--user", "enable", "--now", f"{NAME}.service"])

    def uninstall(self) -> None:
        self._call(
            ["systemctl", "--user", "disable", "--now", f"{NAME}.service"],
            check=False,
        )
        self.unit.unlink(missing_ok=True)
        self._call(["systemctl", "--user", "daemon-reload"])

    def start(self) -> None:
        self._call(["systemctl", "--user", "start", f"{NAME}.service"])

    def stop(self) -> None:
        self._call(["systemctl", "--user", "stop", f"{NAME}.service"])

    def restart(self) -> None:
        self._call(["systemctl", "--user", "restart", f"{NAME}.service"])

    def state(self) -> State:
        unit = f"{NAME}.service"
        enabled = self._call(["systemctl", "--user", "is-enabled", unit], check=False)
        active = self._call(["systemctl", "--user", "is-active", unit], check=False)
        return State(
            installed=self.unit.is_file(),
            enabled=enabled.strip() == "enabled",
            running=active.strip() == "active",
        )


class Launchd(Manager):
    """A LaunchAgent of launchd, in the domain of the user."""

    @property
    def plist(self) -> Path:
        """Return the file of the agent."""
        return self._home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    def _domain(self) -> str:
        # Only a Unix defines it.
        return f"gui/{getattr(os, 'getuid')()}"  # noqa: B009

    def text(self, path: str) -> bytes:
        """Return the agent, which runs the server with *path* as its PATH."""
        return plistlib.dumps(
            {
                "Label": LABEL,
                "ProgramArguments": command("darwin"),
                "EnvironmentVariables": {"PATH": path},
                "RunAtLoad": True,
                "KeepAlive": {"SuccessfulExit": False},
            }
        )

    def install(self, path: str) -> None:
        self.plist.parent.mkdir(parents=True, exist_ok=True)
        self.plist.write_bytes(self.text(path))
        self._call(["launchctl", "bootstrap", self._domain(), str(self.plist)])

    def uninstall(self) -> None:
        self._call(["launchctl", "bootout", f"{self._domain()}/{LABEL}"], check=False)
        self.plist.unlink(missing_ok=True)

    def start(self) -> None:
        self._call(["launchctl", "kickstart", f"{self._domain()}/{LABEL}"])

    def stop(self) -> None:
        self._call(["launchctl", "kill", "TERM", f"{self._domain()}/{LABEL}"])

    def restart(self) -> None:
        self._call(["launchctl", "kickstart", "-k", f"{self._domain()}/{LABEL}"])

    def state(self) -> State:
        said = self._call(
            ["launchctl", "print", f"{self._domain()}/{LABEL}"], check=False
        )
        return State(
            installed=self.plist.is_file(),
            enabled=bool(said),
            running="state = running" in said,
        )


class TaskScheduler(Manager):
    """A task of the Task Scheduler of Windows, which runs at logon."""

    def install(self, path: str) -> None:
        words = " ".join(f'"{word}"' for word in command("win32"))
        self._call(
            [
                "schtasks",
                "/Create",
                "/TN",
                NAME,
                "/TR",
                words,
                "/SC",
                "ONLOGON",
                "/RL",
                "LIMITED",
                "/F",
            ]
        )
        self.start()

    def uninstall(self) -> None:
        self._call(["schtasks", "/End", "/TN", NAME], check=False)
        self._call(["schtasks", "/Delete", "/TN", NAME, "/F"])

    def start(self) -> None:
        self._call(["schtasks", "/Run", "/TN", NAME])

    def stop(self) -> None:
        self._call(["schtasks", "/End", "/TN", NAME])

    def state(self) -> State:
        said = self._call(
            ["schtasks", "/Query", "/TN", NAME, "/FO", "LIST"], check=False
        )
        return State(
            installed=bool(said),
            enabled=bool(said) and "Disabled" not in said,
            running="Running" in said,
        )


def manager(
    platform: str = sys.platform, run: Run = programs.run, home: Path | None = None
) -> Manager:
    """Return the manager of services of *platform*."""
    if platform == "win32":
        return TaskScheduler(run, home)
    if platform == "darwin":
        return Launchd(run, home)
    return Systemd(run, home)


@dataclass(frozen=True, slots=True)
class Kept:
    """A tree, and the live server that keeps it current, if one does."""

    tree: Path
    status: heartbeat.Status | None


def kept(trees: Sequence[Path], now: float | None = None) -> list[Kept]:
    """Return each of *trees* with the live server that keeps it, and the others.

    A server that keeps a tree outside *trees*, such as one a shell
    started, follows them.
    """
    now = time.time() if now is None else now
    live = [s for s in heartbeat.statuses() if s.fresh(now) and heartbeat.alive(s.pid)]
    found = []
    for tree in trees:
        status = next((s for s in live if s.tree == tree), None)
        found.append(Kept(tree, status))
    found += [Kept(s.tree, s) for s in live if s.tree not in trees]
    return found


def served() -> list[Path]:
    """Return the trees ``serve_trees`` names, as absolute paths."""
    return [Path(t).expanduser().resolve() for t in load_settings().serve_trees]


def describe(item: Kept, now: float) -> str:
    """Return one line about a tree: its path, and what its server does."""
    if item.status is None:
        return f"{item.tree}  not kept current"
    doing = item.status.refreshing or "waiting"
    last = ""
    if item.status.last_finished:
        last = f", last refresh {ago(now - item.status.last_finished)} ago"
    if item.status.left:
        last += ", leaves an index as it is"
    return f"{item.tree}  ish-serve {item.status.pid}, {doing}{last}"


def ago(seconds: float) -> str:
    """Return *seconds* as a short span, such as ``40 s`` or ``3 min``."""
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.0f} h"


def change_trees(add: Sequence[str] = (), remove: Sequence[str] = ()) -> list[Path]:
    """Add and remove trees of ``serve_trees``, and return the trees it names now.

    Write the paths as the person gave them, resolved, so the file reads
    the same on the next run. Keep each tree once.
    """
    from ish.interfaces import config_file

    trees = served()
    for name in add:
        tree = Path(name).expanduser().resolve()
        if not tree.is_dir():
            raise ConfigError(f"{tree} is no folder.")
        if tree not in trees:
            trees.append(tree)
    gone = {Path(name).expanduser().resolve() for name in remove}
    trees = [tree for tree in trees if tree not in gone]
    path = user_config_path()
    if trees:
        config_file.write(path, "serve_trees", [str(tree) for tree in trees])
    else:
        config_file.remove(path, "serve_trees")
    return trees

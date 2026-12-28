"""List the processes of ish that stay, and know an ish daemon by its pid.

``ish doctor`` shows the list. ``ish daemon stop`` asks for the daemon.

Each MCP host starts an ``ish-mcp`` of its own, and keeps it while the
host runs. A machine can hold several for days. One ish daemon works for
all of them, and its indexer is a child of it. Linux reads ``/proc``,
and names the tree each server reads, its working directory. macOS asks
``ps``, which gives no working directory. Windows lists no process.
A process that cannot be read is left out, and a listing never fails.
"""

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from ish import programs

# The programs that start a program of their own. The host of a server
# is the first process above it that is none of these.
WRAPPERS = frozenset(
    {"uv", "uvx", "env", "sh", "bash", "dash", "zsh", "timeout", "nohup", "pipx"}
)

# The processes that adopt a process whose parent ended.
ADOPTERS = frozenset({"init", "systemd", "launchd"})

# How far above a server the host may be, through wrappers.
HOST_DEPTH = 4

# The host of a server that runs and that this user cannot read, as
# under ``hidepid``: a process of another user.
UNKNOWN = "unknown"


class Role(StrEnum):
    """What a process of ish is."""

    MCP = "ish-mcp"
    DAEMON = "ish daemon"
    INDEXER = "indexer"
    """The child of a daemon, which reads the trees and writes the indexes."""


@dataclass(frozen=True, slots=True)
class IshProcess:
    """One process of ish that stays: its pid, its host, and what it costs.

    *host* is the command name of the process that started it, past the
    wrappers, and *host_pid* its pid. *age* and *cpu* are seconds, and
    *rss* is bytes. *tree* is the working directory, which is the tree
    the server reads, or None where the platform does not say. *http*
    is True for a server over HTTP, which a service starts and no host
    keeps. A host that runs and that this user cannot read is
    ``UNKNOWN``, and no orphan.

    No host keeps a daemon, and an indexer ends with its daemon. So neither is an
    orphan.
    """

    pid: int
    host: str
    host_pid: int
    age: float
    rss: int
    cpu: float | None
    tree: Path | None
    http: bool = False
    role: Role = Role.MCP

    @property
    def orphan(self) -> bool:
        """Return True when the host is gone, and the system adopted the server."""
        if self.http or self.role is not Role.MCP:
            return False
        return self.host_pid <= 1 or self.host in ADOPTERS or not self.host


def is_mcp(argv: Sequence[str]) -> bool:
    """Return True when *argv* runs a local ``ish-mcp``.

    Take the script ``ish-mcp``, ``ish mcp``, and the module of the
    server. A launcher such as ``uv run ish-mcp`` is not the server, and
    ``ish remote mcp`` holds no index.
    """
    command = _command(argv)
    if command[:1] in (["ish-mcp"], ["ish.interfaces.mcp.server"]):
        return True
    return command[:2] == ["ish", "mcp"]


def is_daemon(argv: Sequence[str]) -> bool:
    """Return True when *argv* runs the ish daemon.

    Take the script ``ish-daemon``, ``ish daemon``, and the module of the
    service. ``ish daemon stop`` is a program that asks the daemon.
    """
    command = _command(argv)
    if command[:1] in (["ish-daemon"], ["ish.interfaces.daemon"]):
        return True
    flags = all(word.startswith("-") for word in command[2:])
    return command[:2] == ["ish", "daemon"] and flags


def role_of(argv: Sequence[str]) -> Role | None:
    """Return what *argv* runs, or None when it is no process of ish that stays."""
    if is_mcp(argv):
        return Role.MCP
    if is_daemon(argv):
        return Role.DAEMON
    return Role.INDEXER if _command(argv)[:1] == ["ish.interfaces.indexer"] else None


def _command(argv: Sequence[str]) -> list[str]:
    """Return the name of the program that *argv* runs, and its arguments.

    Pass over a Python before it, with its flags. macOS writes ``Python``.
    """
    words = list(argv)
    if words and Path(words[0]).name.lower().startswith("python"):
        del words[0]
        while words and words[0].startswith("-") and words[0] != "-m":
            del words[0]
        if words[:1] == ["-m"]:
            return words[1:]
    return [Path(words[0]).name, *words[1:]] if words else []


def daemon_has(
    pid: int,
    proc: Path = Path("/proc"),
    platform: str = sys.platform,
    uid: int | None = None,
    ps: Callable[[], str] | None = None,
) -> bool:
    """Return True when the process *pid* is an ish daemon of the user.

    Return False when nobody can tell, as on Windows. A caller that signals
    *pid* asks this first, because the system gives the pid of a process that
    ended to another program.
    """
    if platform.startswith("linux"):
        entry = proc / str(pid)
        try:
            owner = entry.stat().st_uid
            return owner == (os.getuid() if uid is None else uid) and is_daemon(
                _argv(entry)
            )
        except OSError:
            return False
    if platform == "darwin":
        # The listing holds the processes of this user alone.
        rows = (line.split() for line in (ps or _ps)().splitlines())
        return any(row[:1] == [str(pid)] and is_daemon(row[5:]) for row in rows)
    return False


def ish_processes(
    proc: Path = Path("/proc"),
    platform: str = sys.platform,
    uid: int | None = None,
    ps: Callable[[], str] | None = None,
    runs: Callable[[int], bool] | None = None,
) -> list[IshProcess] | None:
    """Return each process of ish that stays, or None where the platform lists none.

    *uid* is the user, this one by default. *ps* returns the output of
    ``ps`` on macOS. *runs* says whether a pid runs, for a host that
    ``/proc`` does not show.
    """
    if platform.startswith("linux"):
        return _from_proc(proc, os.getuid() if uid is None else uid, runs or _runs)
    if platform == "darwin":
        return _from_ps((ps or _ps)())
    return None


def _from_proc(proc: Path, uid: int, runs: Callable[[int], bool]) -> list[IshProcess]:
    """Read each process of ish of *uid* under *proc*."""
    try:
        uptime = float((proc / "uptime").read_text().split()[0])
        entries = [p for p in proc.iterdir() if p.name.isdigit()]
    except (OSError, ValueError, IndexError):
        return []
    tick = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    found = []
    for entry in sorted(entries, key=lambda p: int(p.name)):
        try:
            if entry.stat().st_uid != uid:
                continue
            argv = _argv(entry)
            role = role_of(argv)
            if role is None:
                continue
            stat = _stat(entry)
            host_pid, host = _host(proc, int(stat[1]), runs)
            found.append(
                IshProcess(
                    pid=int(entry.name),
                    host=host,
                    host_pid=host_pid,
                    age=max(0.0, uptime - int(stat[19]) / tick),
                    rss=int(stat[21]) * page,
                    cpu=(int(stat[11]) + int(stat[12])) / tick,
                    tree=_cwd(entry),
                    http="--http" in argv,
                    role=role,
                )
            )
        except (OSError, ValueError, IndexError):
            continue
    return found


def _argv(entry: Path) -> list[str]:
    """Return the command line of the process at *entry*."""
    raw = (entry / "cmdline").read_bytes()
    return [word.decode("utf-8", "replace") for word in raw.split(b"\0") if word]


def _stat(entry: Path) -> list[str]:
    """Return the fields of ``stat`` after the command name, from the state on."""
    text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
    return text.rsplit(")", 1)[1].split()


def _cwd(entry: Path) -> Path | None:
    """Return the working directory of the process at *entry*, or None."""
    try:
        return Path(os.readlink(entry / "cwd"))
    except OSError:
        return None


def _host(proc: Path, parent: int, runs: Callable[[int], bool]) -> tuple[int, str]:
    """Return the pid and the command name of the host above *parent*.

    Go past each wrapper, at most ``HOST_DEPTH`` steps. A parent that is
    gone gives its pid and no name. A parent that runs and that
    ``/proc`` does not show gives ``UNKNOWN``.
    """
    pid = parent
    name = ""
    for _ in range(HOST_DEPTH):
        if pid <= 1:
            return pid, _comm(proc, pid) if pid == 1 else ""
        name = _comm(proc, pid)
        if not name and runs(pid):
            return pid, UNKNOWN
        if name not in WRAPPERS:
            return pid, name
        try:
            pid = int(_stat(proc / str(pid))[1])
        except (OSError, ValueError, IndexError):
            return pid, name
    return pid, name


def _comm(proc: Path, pid: int) -> str:
    """Return the command name of *pid*, or nothing when it is gone."""
    try:
        return (proc / str(pid) / "comm").read_text(errors="replace").strip()
    except OSError:
        return ""


def _runs(pid: int) -> bool:
    """Return True when *pid* runs, though this user may not read it."""
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def shown(path: Path) -> str:
    """Return *path* as text that any output takes.

    A name that is not UTF-8 holds surrogates, which a terminal and the
    window cannot write. Show each such byte as a replacement mark.
    """
    return os.fsencode(path).decode("utf-8", "replace")


def _ps() -> str:
    """Return each process of the user as ``ps`` lists it on macOS."""
    try:
        done = programs.run(
            ["ps", "-x", "-o", "pid=,ppid=,rss=,etime=,time=,args="],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout


def _from_ps(listing: str) -> list[IshProcess]:
    """Read each process of ish in *listing*, the output of ``ps``.

    ``ps`` gives the command line as one text, so an argument with a
    space reads as two. It gives no working directory.
    """
    rows: dict[int, tuple[int, list[str]]] = {}
    parsed = []
    for line in listing.splitlines():
        words = line.split()
        try:
            pid, parent, rss = int(words[0]), int(words[1]), int(words[2])
            age, cpu = clock_seconds(words[3]), clock_seconds(words[4])
        except (ValueError, IndexError):
            continue
        argv = words[5:]
        rows[pid] = (parent, argv)
        parsed.append((pid, parent, rss, age, cpu, argv))
    found = []
    for pid, parent, rss, age, cpu, argv in parsed:
        role = role_of(argv)
        if role is None:
            continue
        host_pid, host = _host_in(rows, parent)
        found.append(
            IshProcess(
                pid=pid,
                host=host,
                host_pid=host_pid,
                age=age,
                rss=rss * 1024,
                cpu=cpu,
                tree=None,
                http="--http" in argv,
                role=role,
            )
        )
    return found


def _host_in(rows: dict[int, tuple[int, list[str]]], parent: int) -> tuple[int, str]:
    """Return the pid and the name of the host above *parent*, from a listing.

    A process of another user, such as ``launchd``, is not in the
    listing. Name pid 1 ``launchd``, and another such process by its pid
    alone.
    """
    pid = parent
    name = ""
    for _ in range(HOST_DEPTH):
        if pid <= 1:
            return pid, "launchd" if pid == 1 else ""
        row = rows.get(pid)
        if row is None:
            return pid, name or str(pid)
        name = Path(row[1][0]).name if row[1] else str(pid)
        if name not in WRAPPERS:
            return pid, name
        pid = row[0]
    return pid, name


def clock_seconds(text: str) -> float:
    """Return the seconds of a span as ``ps`` writes it: ``[[DD-]HH:]MM:SS[.CC]``."""
    days, _, clock = text.rpartition("-")
    seconds = 0.0
    for part in clock.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds + (int(days) * 86400 if days else 0)

"""Tell the clients of a tree that ``ish-daemon`` keeps its index current.

``ish-daemon`` fills the index. Every client reads the index itself, so
nothing connects the two. A client must know one thing: whether a
server is alive for the tree it asks about. A client that finds none
brings the index up to date on its own. The server says so through a
status file under the runtime directory of the user. It writes the
file every few seconds while it runs, and the file names what the
server is doing. A file nobody has written for ``STALE_SECONDS`` is a
dead server, and a client reads past it.

A client asks for a refresh now by touching a nudge file beside the
status file. The server looks for it once a second.
"""

import contextlib
import hashlib
import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ish.paths import on_windows
from ish.runtime import runtime_dir

STATUS_SUFFIX = ".status"
NUDGE_SUFFIX = ".refresh"

# How many characters of the name of the tree the file name keeps.
NAME_CHARS = 40

# How often a server writes its status while nothing changes.
BEAT_SECONDS = 5.0

# How old a status may be and still mean a live server. Six beats, so
# one slow write does not read as a death.
STALE_SECONDS = 30.0


@dataclass(frozen=True, slots=True)
class Status:
    """What a server last said about the tree it keeps current.

    *updated* is the wall clock of the write. *refreshing* names the step a
    refresh is at, or None between refreshes. *last_finished* is the time since
    which each index is checked: the end of the last complete check of the one
    that waits longest. It is None when one has no such time. *last_round* is
    the end of the last refresh of any of the indexes, also of one that failed
    or left its index out, or None. *incomplete* says that the last refresh of
    one of them did so. *stage*, *done*, *total*, and *step_tree* give the same
    step as numbers, so a client draws a bar without reading the text: the stage
    of ``Progress``, its counts, and the tree it reads when the refresh visits
    several. A status of an older server holds no numbers. *repository* and
    *checkout* are what git says of the tree, so a client can tell whether the
    refresh of the server reaches its own path. *index* is the directory of the
    indexes the server writes, or None for a server that does not say, which
    writes the default one. *left* maps the tree of each index that the server
    must not write to the reason, such as the index of a newer ish. The server
    keeps such an index of no client.
    """

    tree: Path
    pid: int
    updated: float
    repository: Path | None = None
    checkout: Path | None = None
    refresh_seconds: float = 0.0
    refreshing: str | None = None
    last_finished: float | None = None
    index: Path | None = None
    stage: str | None = None
    done: int = 0
    total: int = 0
    step_tree: Path | None = None
    last_round: float | None = None
    incomplete: bool = False
    left: Mapping[Path, str] = field(default_factory=dict)

    @property
    def last_change(self) -> float | None:
        """Return when the server last ended work that can change an index.

        A refresh that leaves one index out still changes the others. A
        server of an older release gives no *last_round*, so take the end of
        its last refresh.
        """
        return self.last_finished if self.last_round is None else self.last_round

    def fresh(self, now: float | None = None) -> bool:
        """Return True while the server that wrote this counts as alive."""
        at = time.time() if now is None else now
        return at - self.updated < STALE_SECONDS

    def covers(self, path: Path, repository: Path | None) -> bool:
        """Return True when the refresh of the server reaches *path*.

        The server refreshes every index at or below its tree, and every
        index of its own repository in any other checkout, wherever that
        checkout is. A path in another repository is reached only under
        the tree of the server. *repository* is what git says of *path*.
        """
        if repository is not None and repository == self.repository:
            return True
        return path == self.tree or self.tree in path.parents


def named(
    resolved: Path, suffix: str, environ: Mapping[str, str] | None = None
) -> Path:
    """Return the file of the tree *resolved* with *suffix*, named as its index is.

    The name of the tree, then a digest of its full path, so two trees
    of one name stay apart. The caller resolved the path, so this reads no
    disk.
    """
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    name = resolved.name[:NAME_CHARS] or "root"
    return runtime_dir(environ) / f"{name}-{digest}{suffix}"


def status_for(root: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Return where the server of *root* writes its status."""
    return named(root.resolve(), STATUS_SUFFIX, environ)


def nudge_for(root: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Return the file a client touches to ask the server of *root* for a refresh."""
    return named(root.resolve(), NUDGE_SUFFIX, environ)


def write(path: Path, status: Status) -> None:
    """Write *status* at *path* in one step, so a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.parent.chmod(0o700)
    plain = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in asdict(status).items()
    }
    plain["left"] = {str(tree): why for tree, why in status.left.items()}
    partial = path.with_name(f"{path.name}.{status.pid}.tmp")
    partial.write_text(json.dumps(plain), encoding="utf-8")
    os.replace(partial, path)


def read(path: Path) -> Status | None:
    """Return the status at *path*, or None when there is none to read.

    A file that is missing, half written, or of another shape is no
    status. The caller then acts as if no server ran.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        refreshing = raw.get("refreshing")
        finished = raw.get("last_finished")
        ended = raw.get("last_round")
        stage = raw.get("stage")
        return Status(
            tree=Path(raw["tree"]),
            pid=int(raw["pid"]),
            updated=float(raw["updated"]),
            repository=_path_or_none(raw.get("repository")),
            checkout=_path_or_none(raw.get("checkout")),
            refresh_seconds=float(raw.get("refresh_seconds", 0.0)),
            refreshing=None if refreshing is None else str(refreshing),
            last_finished=None if finished is None else float(finished),
            index=_path_or_none(raw.get("index")),
            stage=None if stage is None else str(stage),
            # A writer may give null for a count it does not know.
            done=int(raw.get("done") or 0),
            total=int(raw.get("total") or 0),
            step_tree=_path_or_none(raw.get("step_tree")),
            last_round=None if ended is None else float(ended),
            incomplete=bool(raw.get("incomplete")),
            left={Path(t): str(why) for t, why in raw.get("left", {}).items()},
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _path_or_none(value: object) -> Path | None:
    return None if value is None else Path(str(value))


def statuses(environ: Mapping[str, str] | None = None) -> list[Status]:
    """Return every status written under the runtime directory, stale ones included.

    There is one file per server, and a few servers at most, so reading
    them all costs less than asking git which one to read.
    """
    directory = runtime_dir(environ)
    if not directory.is_dir():
        return []
    found = []
    for path in sorted(directory.glob(f"*{STATUS_SUFFIX}")):
        status = read(path)
        if status is not None:
            found.append(status)
    return found


def find(
    path: Path,
    repository: Path | None = None,
    environ: Mapping[str, str] | None = None,
    now: float | None = None,
    *,
    index: Path | None = None,
    default_index: Path | None = None,
) -> Status | None:
    """Return the status of the live server whose refresh reaches *path*.

    A server of the repository *path* belongs to reaches it from any
    checkout, and a server of a tree above *path* reaches it too. When
    several do, take the one of the nearest tree. *repository* is what
    git says of *path*.

    With *index*, keep only a server that writes the indexes there. A
    server of another index directory keeps another index current, and
    a client that read it built nothing of its own. A server that names
    no directory writes *default_index*.
    """
    found = keepers(
        {path: repository},
        environ,
        now,
        index=index,
        default_index=default_index,
    )
    return found.servers[path.resolve()]


@dataclass(frozen=True, slots=True)
class Keepers:
    """The live server that keeps each tree current, or None for a tree no server keeps.

    *servers* maps each tree to its server. A caller reads ``kept`` and
    ``unkept`` to decide what it refreshes itself.

    *in_memory* says that the index is in the memory of one session. No
    server can keep such an index, so a caller refreshes it through that
    session and looks for no server later.
    """

    servers: Mapping[Path, Status | None]
    in_memory: bool = False

    @property
    def kept(self) -> frozenset[Path]:
        """Return the trees that a live server keeps current."""
        return frozenset(t for t, s in self.servers.items() if s is not None)

    @property
    def unkept(self) -> list[Path]:
        """Return the trees that no live server keeps current, in order."""
        return sorted(t for t, s in self.servers.items() if s is None)

    def nudge(self, environ: Mapping[str, str] | None = None) -> list[Status]:
        """Ask each server that keeps a tree to refresh now, once per server.

        Return the status of each server asked.
        """
        asked: dict[Path, Status] = {}
        for status in self.servers.values():
            if status is not None and status.tree not in asked:
                nudge(status.tree, environ)
                asked[status.tree] = status
        return list(asked.values())


def keepers(
    trees: Mapping[Path, Path | None],
    environ: Mapping[str, str] | None = None,
    now: float | None = None,
    *,
    index: Path | None = None,
    default_index: Path | None = None,
    index_of: Callable[[Path], Path] = lambda tree: tree,
    leaving: bool = False,
) -> Keepers:
    """Return the live server that keeps each of *trees* current.

    *trees* maps each tree to what git says of its repository. Read
    the status files once for all of them. A tree is kept on the terms
    of ``find()``: a server of its repository, or of a tree at or above
    it, that writes the index directory *index*.

    A server that leaves the index of a tree does not keep that tree, so
    each client refreshes it itself, or says why it cannot. *index_of* gives
    the tree whose index holds a path, and this asks it only for such a
    server. With *leaving*, count that server too.
    """
    live = [s for s in statuses(environ) if s.fresh(now)]
    wanted = index.resolve() if index is not None else None
    servers: dict[Path, Status | None] = {}
    for tree, repository in trees.items():
        resolved = tree.resolve()
        best: Status | None = None
        for status in live:
            if not status.covers(resolved, repository):
                continue
            served = status.index or default_index
            if wanted is not None and (served is None or served.resolve() != wanted):
                continue
            if status.left and not leaving and index_of(resolved) in status.left:
                continue
            if best is None or len(status.tree.parts) > len(best.tree.parts):
                best = status
        servers[resolved] = best
    return Keepers(servers)


def nudge(root: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Ask the server of *root* to refresh now. Return the file touched."""
    path = nudge_for(root, environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def take_nudge(path: Path) -> bool:
    """Take the nudge at *path* away. Return True when there was one."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def remove(path: Path) -> None:
    """Take the status at *path* away, when there is one."""
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def alive(pid: int) -> bool:
    """Return True when a process with *pid* runs.

    Signal 0 asks for that, and on Windows it is ctrl+c. So nobody asks there, and
    each status that is not stale counts as one of a process that runs.
    """
    if pid <= 0:
        return False
    if on_windows():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True

"""Keep the index of a tree current, for every client that reads it.

``ish`` brings the index up to date in front of every answer, and the
MCP server does so on a thread of its own. One tree with an editor, an
agent, and a shell gets three processes walking the same files and
embedding the same text, and nothing runs at all until one of them
asks. ``ish-serve`` is the one process that fills the index. It
refreshes the tree as soon as it starts, then every ``refresh_seconds``
or when a client asks, and it answers no query.

One process keeps several trees current, one refresh at a time. The
embedding backend serves one request at a time, so two processes would
only wait on each other. Each tree keeps a status file of its own, so a
client reads no difference. Every client reads the
index itself, finds the status file this process keeps written, and
leaves the refreshing to it. Without a server every client works as
before.
"""

import argparse
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from ish import bootstrap
from ish.application.ports.embedder import Embedder
from ish.application.progress import HELD, LEFT, Progress
from ish.application.refresh import next_look
from ish.application.search import WARM_QUERY
from ish.interfaces import heartbeat
from ish.interfaces.busy import Pacer
from ish.interfaces.log import setup_logging
from ish.interfaces.plain import plain_line
from ish.interfaces.python.api import Ish
from ish.interfaces.signals import terminated_as_interrupt
from ish.interfaces.threads import cap_blas_threads
from ish.settings import ConfigError, Settings, load_settings

log = logging.getLogger("ish.serve")

# How often the server looks for a nudge while it waits for the next
# cycle. A picker asks when it opens, and a second is soon enough.
NUDGE_SECONDS = 1.0

# The least time between two writes of the status while progress comes
# in. Embedding reports every batch, so this bounds the writes.
WRITE_SECONDS = 0.5

# How long closing waits for the beat thread to notice.
STOP_SECONDS = 5.0


class Keeper:
    """Refresh one tree on a schedule, and keep its status file written."""

    def __init__(
        self,
        settings: Settings,
        root: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        checkouts: bool = True,
    ) -> None:
        self._settings = settings
        self._root = root
        # Whether a refresh visits the indexes of the other checkouts of
        # the repository too. One keeper of a repository does that.
        self._checkouts = checkouts
        self._clock = clock
        self._repository, self._checkout = bootstrap.repository_identity(root)
        self.status_path = heartbeat.status_for(root)
        self._nudge_path = heartbeat.nudge_for(root)
        self._pacer = Pacer(clock)
        self._doing: str | None = None
        # The step of the refresh as numbers, which the status carries.
        self._step: Progress | None = None
        # The end of the last refresh that left no index out, and of the
        # last refresh of any result.
        self._last_finished: float | None = None
        self._last_round: float | None = None
        self._written = -math.inf
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._beat: threading.Thread | None = None
        self._embedder: Embedder | None = None
        # The settings that built it.
        self._warmed: Settings | None = None
        # When the next refresh is due: at once when the server starts.
        self._next = -math.inf
        # How long to wait before the next look at an index that another
        # program refreshes, or None when the last refresh passed none by.
        self._look: float | None = None
        # Whether the refresh that runs passed by an index that another
        # program refreshes, and the trees it left out for any reason.
        self._passed_by = False
        self._left_out: set[Path | None] = set()
        # What each tree that the refresh visits left as it is, and why: the
        # index of a newer ish, or one that needs a package.
        self._left: dict[Path | None, Mapping[Path, str]] = {}
        # Each index of the status that a refresh would leave, and why, as of
        # the last look. It can be one that this keeper never visits.
        self._to_leave: Mapping[Path, str] = {}

    @property
    def root(self) -> Path:
        """Return the tree this keeper keeps current."""
        return self._root

    @property
    def repository(self) -> Path | None:
        """Return the common directory of the repository of the tree, or None."""
        return self._repository

    def reaches(self, root: Path) -> bool:
        """Return True when a refresh of this keeper refreshes *root* too.

        A refresh brings every index at or below its tree up to date, so
        it reaches a tree inside its own. It reaches no other tree of the
        repository that has no index yet, so such a tree needs a keeper.
        """
        return root.is_relative_to(self._root)

    def other(self) -> heartbeat.Status | None:
        """Return the status of another live server that reaches this tree, or None.

        Two shells may start a server at once, and the checkouts of one
        repository need one server between them. The second one finds
        the status of the first and leaves. A status whose server has
        died is taken over.
        """
        for found in heartbeat.statuses():
            if found.pid == os.getpid() or not found.fresh():
                continue
            if not heartbeat.alive(found.pid):
                continue
            if found.covers(self._root, self._repository):
                return found
        return None

    def start(self) -> None:
        """Claim the tree, and keep the status written on a thread.

        A refresh reports nothing while the model embeds one long
        batch, so the thread writes the file on its own clock and a
        client never reads a live server as dead.
        """
        # Claim the tree first, because another server can start now.
        self.write()
        self._look_ahead()
        self.write()
        self._beat = threading.Thread(
            target=self._keep_written, name="ish-heartbeat", daemon=True
        )
        self._beat.start()

    def close(self) -> None:
        """Stop the beat, and take the status file away."""
        self._stopping.set()
        if self._beat is not None:
            self._beat.join(timeout=STOP_SECONDS)
        heartbeat.remove(self.status_path)

    def _keep_written(self) -> None:
        while not self._stopping.wait(heartbeat.BEAT_SECONDS):
            self.write()

    def status(self) -> heartbeat.Status:
        """Return the status of this tree as it stands now."""
        step = self._step
        return heartbeat.Status(
            tree=self._root,
            pid=os.getpid(),
            updated=time.time(),
            repository=self._repository,
            checkout=self._checkout,
            refresh_seconds=float(self._settings.refresh_seconds),
            refreshing=self._doing,
            last_finished=self._last_finished,
            index=bootstrap.index_dir(self._settings).resolve(),
            stage=None if step is None else step.stage,
            done=0 if step is None else step.done,
            total=0 if step is None else step.total,
            step_tree=None if step is None else step.tree,
            last_round=self._last_round,
            left={
                tree: why
                for of in (self._to_leave, *self._left.values())
                for tree, why in of.items()
            },
        )

    def _look_ahead(self) -> None:
        """Find each index that a refresh would leave, before any refresh reaches it.

        A client then refreshes that index itself, and does not wait for the
        trees before it, which can take hours. Look at each index that the
        status covers. A server of another tree of the repository covers it
        too, and never visits it. Look also at the index above the tree of the
        server that holds the files of this tree, because a refresh visits it.
        """
        status = self.status()
        try:
            owner = Ish(self._root, settings=self._settings).owner
            self._to_leave = bootstrap.indexes_to_leave(
                self._settings,
                lambda entry: (
                    entry.tree == owner or status.covers(entry.tree, entry.repository)
                ),
            )
        except Exception as exc:  # noqa: BLE001 - the refresh says why it fails
            log.info("Cannot look at the indexes of %s: %s", self._root, exc)

    def write(self) -> None:
        """Write the status now."""
        with self._lock:
            status = self.status()
            try:
                heartbeat.write(self.status_path, status)
            except OSError as exc:
                log.warning("Cannot write the status to %s: %s", self.status_path, exc)
            self._written = self._clock()

    def _note(self, step: Progress) -> None:
        """Record what the refresh is doing, and write it when enough time passed.

        Write at once that it leaves an index, which can be one that a newer
        ish took after ``_look_ahead()``.
        """
        self._passed_by = self._passed_by or step.stage == HELD
        if step.left_out:
            self._left_out.add(step.tree)
        news = step.stage == LEFT and self._left.get(step.tree) != step.left
        if news:
            # The thread that writes the status reads the one before.
            self._left = {**self._left, step.tree: step.left}
        self._doing = self._pacer.describe(step)
        self._step = step
        if news or self._clock() - self._written >= WRITE_SECONDS:
            self.write()

    def refresh(self, *, wait: bool = False) -> bool:
        """Bring every index of the tree, and of its repository, up to date now.

        Return True when the refresh left no index out, and False when it
        failed or left one out.

        A worktree of the repository is kept current too, wherever it
        is, so one server serves the main checkout and its worktrees.

        Pass by an index that another program refreshes now. The refresh
        is then not finished, so look again soon, also when nobody asks
        and no interval is set. With *wait*, wait for that program.

        A refresh that left an index out for another reason, such as a lock
        file that does not open, is not finished either. Try again on the
        interval, because the reason seldom goes by itself. The status keeps
        the time of the last refresh that left no index out, and names each
        index that this ish must not write.
        """
        self._passed_by = complete = False
        self._left_out = set()
        self._doing = "starting"
        self._step = None
        self._look_ahead()
        self.write()
        try:
            bootstrap.refresh_indexes(
                self._settings,
                self._root,
                on_progress=self._note,
                checkouts=self._checkouts,
                create=True,
                wait=wait,
            )
            complete = not self._left_out
            # The server keeps each index again that this refresh reached. One
            # that another program holds now can still be one to leave.
            self._left = {t: of for t, of in self._left.items() if t in self._left_out}
            self._warm()
        except Exception as exc:  # noqa: BLE001 - the server outlives one bad cycle
            log.warning("Cannot refresh %s: %s", self._root, exc)
        finally:
            self._last_round = time.time()
            if complete:
                self._last_finished = self._last_round
            self._doing = None
            self._step = None
            seconds = self._settings.refresh_seconds
            self._look = next_look(self._look, seconds) if self._passed_by else None
            due = self._look if self._look is not None else seconds
            self._next = math.inf if due <= 0 else self._clock() + due
            self._look_ahead()
            self.write()
        return complete

    def _warm(self) -> None:
        """Keep the model loaded, so the next query of a client pays no load.

        Take the settings of the session of the tree, as a client does. An
        index above the tree that appears can bring another model. Report a
        failure at INFO and leave it. The next query meets the same failure
        and names it to the person waiting.
        """
        try:
            decided = Ish(self._root, settings=self._settings).settings
            if self._embedder is None or decided != self._warmed:
                self._embedder = bootstrap.build_embedder(decided)
                self._warmed = decided
            self._embedder.embed_query(WARM_QUERY)
        except Exception as exc:  # noqa: BLE001 - a query reports it
            log.info("Cannot warm the backend: %s", exc)

    def due(self) -> bool:
        """Return True when the tree needs a refresh: at start, when asked, or on time.

        An interval of zero refreshes when asked alone, and again after a
        refresh that passed an index by.
        """
        if heartbeat.take_nudge(self._nudge_path):
            log.info("Asked to refresh %s now", self._root)
            return True
        return self._clock() >= self._next

    def serve_forever(self) -> None:
        """Refresh now, then on the interval or when asked, until stopped."""
        Ward([self], self._stopping).serve_forever()


class Ward:
    """Keep the trees of several keepers current, one refresh at a time."""

    def __init__(
        self, keepers: list[Keeper], stopping: threading.Event | None = None
    ) -> None:
        self.keepers = list(keepers)
        self._stopping = stopping or threading.Event()

    def stop(self) -> None:
        """Ask the loop to end after the refresh that runs."""
        self._stopping.set()

    def serve_forever(self) -> None:
        """Refresh each tree that is due, in turn, until stopped or none is left.

        Drop a tree that is gone. A server that went on would prune every
        file from its index and write its status for ever.
        """
        while not self._stopping.is_set():
            for keeper in list(self.keepers):
                if self._stopping.is_set():
                    return
                if not keeper.root.is_dir():
                    log.warning("The tree %s is gone. Stopping it.", keeper.root)
                    keeper.close()
                    self.keepers.remove(keeper)
                elif keeper.due():
                    keeper.refresh()
            if not self.keepers:
                return
            self._stopping.wait(NUDGE_SECONDS)


def _parse(argv: list[str] | None, prog: str) -> argparse.Namespace:
    """Read the lifecycle options. Everything else comes from the config."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Keep the index of a tree current for every client that reads it.",
    )
    parser.add_argument(
        "trees",
        nargs="*",
        metavar="TREE",
        help=(
            "The trees to keep current (default: serve_trees, else the working "
            "directory). The server reads the config of each tree there."
        ),
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help=(
            "Refresh once and exit. Wait for another program that refreshes one "
            "of the indexes. Exit with 1 when an index is not refreshed."
        ),
    )
    parser.add_argument(
        "--service",
        action="store_true",
        help=(
            "Keep the trees of serve_trees alone, as the service of ish service "
            "does. With none, exit."
        ),
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Log more. Twice for debug output.",
    )
    return parser.parse_args(argv)


def _settings_of(root: Path) -> Settings:
    """Return the settings that the server keeps *root* with.

    A file of the tree that nobody can read must not stop the other trees.
    Leave out the files of the tree then. Each refresh reads them again, and
    says why it leaves the tree out until they are correct.
    """
    try:
        return load_settings(start=root)
    except ConfigError:
        return load_settings(projects=False)


def main(argv: list[str] | None = None, prog: str = "ish-serve") -> int:
    """Run the server. Return an exit code.

    *prog* is the name the usage line shows, because ``ish serve`` starts
    this server as well.
    """
    args = _parse(argv, prog)
    setup_logging(color=False)
    configured = list(_settings_of(Path.cwd()).serve_trees)
    if args.service and not configured:
        # A service starts in the home directory, and keeping that would
        # embed every file of the user. It waits for a tree instead.
        print(
            "ish-serve: serve_trees names no tree. Add one: ish service add PATH",
            file=sys.stderr,
        )
        return 0
    named = configured if args.service else args.trees or configured or ["."]
    roots = [Path(tree).expanduser().resolve() for tree in named]
    missing = [root for root in roots if not root.is_dir()]
    for root in missing:
        print(plain_line(f"ish-serve: {root} is not a directory"), file=sys.stderr)
    if missing:
        return 1
    first = _settings_of(roots[0])
    setup_logging(verbosity=max(first.verbosity, args.verbose), color=False)
    cap_blas_threads()

    keepers: list[Keeper] = []
    complete = True
    for root in roots:
        mine = next((k for k in keepers if k.reaches(root)), None)
        if mine is not None:
            log.info("%s is kept with %s", root, mine.root)
            continue
        repository, _checkout = bootstrap.repository_identity(root)
        # The first keeper of a repository visits its other checkouts.
        shared = repository is not None and any(
            k.repository == repository for k in keepers
        )
        keeper = Keeper(_settings_of(root), root, checkouts=not shared)
        other = keeper.other()
        if other is not None and other.left:
            # Two servers of one tree would write one status file.
            log.warning(
                "ish-serve %d runs for %s, and leaves an index there as it is: %s "
                "Stop that server, and start this one again.",
                other.pid,
                other.tree,
                " ".join(other.left.values()),
            )
            # A run of --once says with its exit code that an index stays.
            complete = not args.once
            continue
        if other is not None:
            log.info(
                "ish-serve %d already keeps %s current, which reaches %s",
                other.pid,
                other.tree,
                root,
            )
            continue
        keeper.start()
        log.info(
            "Keeping %s current every %s s. Status in %s",
            root,
            keeper._settings.refresh_seconds,
            keeper.status_path,
        )
        keepers.append(keeper)
    if not keepers:
        return 0 if complete else 1

    # SIGTERM leaves as an interrupt does, so the status file goes too.
    with terminated_as_interrupt():
        try:
            if args.once:
                # Refresh every tree, also after one that failed.
                rounds = [keeper.refresh(wait=True) for keeper in keepers]
                complete = complete and all(rounds)
            else:
                Ward(keepers).serve_forever()
        except KeyboardInterrupt:
            log.info("Stopping")
        finally:
            for keeper in keepers:
                keeper.close()
    return 0 if complete else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

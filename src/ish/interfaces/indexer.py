"""Refresh one index at a time for the program that started this process.

The ish daemon starts it as ``python -P -m ish.interfaces.indexer``. An index
run loads parsers and vectors, and Python keeps most of that memory. So the
process leaves after a refresh that changed an index, and the daemon stays
small. It stays after a refresh that changed nothing, because a start costs
more than such a refresh.

It reads each request from its standard input. The port gives the form of the
lines. It leaves when that input closes, so it does not outlive the daemon: an
interrupt ends a refresh, and after ``GRACE_SECONDS`` the process ends itself. A
parser that lets no other thread run delays both, and only a kill ends the
process then. Each file that the refresh wrote stays, and the system frees the
lock of the index. On Windows the process ends at once, as a kill ends it.
"""

import argparse
import itertools
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from queue import Empty, SimpleQueue

from ish import bootstrap, programs
from ish.application.attempts import Attempts, tell_nobody
from ish.application.ports import indexer as lines
from ish.application.ports.embedder import Embedder, ModelUnavailable
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.indexer import (
    Attempt,
    Indexer,
    IndexerStopped,
    Job,
    Owner,
    Plan,
    Stops,
    never,
)
from ish.application.problems import text_of
from ish.application.progress import EMBED, Progress, ProgressCallback
from ish.application.search import WARM_QUERY
from ish.interfaces.installed import version
from ish.interfaces.log import message_of, on_one_line, setup_logging
from ish.interfaces.log_file import problem_for_a_person, without_text
from ish.interfaces.signals import terminated_as_interrupt
from ish.interfaces.threads import cap_blas_threads
from ish.paths import folder_gone
from ish.settings import ConfigError, Settings, load_settings

log = logging.getLogger("ish.indexer")

IDLE_SECONDS = 600.0
"""How long the process waits for a request before it leaves."""

GRACE_SECONDS = 5
"""How long a refresh has to end after the input closes."""

Send = Callable[[lines.Line], None]

# How long a model that answered stays loaded for sure. Ollama unloads an idle
# model after 5 minutes. Each request takes the slot of an index run.
WARM_SECONDS = 120.0


def settings_of(tree: Path) -> Settings:
    """Return the settings that the daemon keeps *tree* with.

    A file of the tree that nobody can read must not stop the other trees.
    Leave out the files of the tree then. Each refresh reads them again, and
    says why it leaves the tree out until they are correct.
    """
    try:
        return load_settings(start=tree)
    except ConfigError:
        return load_settings(projects=False)


class InProcess:
    """The ``Indexer`` that works in this process.

    It gives *tell* each parse of a job that asks for names, and None after it.
    """

    def __init__(
        self,
        tell: Callable[[Attempt | None], None] = tell_nobody,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._tell = tell
        self._clock = clock
        self.changed = False
        """Whether a refresh changed an index, or tried to."""
        self._version = version()
        self._embedder: Embedder | None = None
        # What decides the model that it loads.
        self._loads: tuple[object, ...] = ()
        # When each model gave its last answer.
        self._answered: dict[tuple[object, ...], float] = {}
        self._wakes = itertools.count(1)

    def outdated(self) -> bool:
        """Return True when the disk holds another ish, or another extension."""
        return version() != self._version or bootstrap.extensions_outdated()

    def plan(
        self,
        path: Path,
        *,
        create: bool = False,
        watched: bool = False,
        stops: Stops = never,
    ) -> Plan | None:
        """Return what a refresh of *path* means, or None when nothing is there.

        A path of the watch list, which is *watched*, must be a directory.
        """
        settings = settings_of(path)
        there = not folder_gone(path) or (path.is_file() and not watched)
        # The directory of a source comes with its first index.
        if not there and path not in bootstrap.source_roots(settings):
            return None
        resolved = path.resolve()
        trees, identities = bootstrap.plan_refresh(
            settings,
            resolved,
            create=create,
            # A program that wants the indexes below names each of them.
            whole=not watched,
        )
        catalog = bootstrap.catalog(settings)
        return Plan(
            tree=resolved,
            owners=tuple(
                Owner(
                    tree,
                    identities.get(tree),
                    settings_of(tree).refresh_seconds,
                    catalog.checked(catalog.path_for(tree)),
                )
                for tree in trees
            ),
            identity=bootstrap.repository_identity(resolved),
            interval=settings.refresh_seconds,
        )

    def refresh(
        self, job: Job, on_step: ProgressCallback, stops: Stops = never
    ) -> None:
        """Refresh one index, and keep its model warm when *job* asks.

        Another index of the path can have a model that works. So warm the model
        of the path also when this index cannot use its own model or its server.
        """

        def note(step: Progress) -> None:
            if stops():
                raise IndexerStopped
            if step.stage == EMBED:
                # A backend that runs the model here loads numpy next.
                self._change()
            on_step(step)

        tree = job.owner.tree
        try:
            left_out = bootstrap.refresh_index(
                settings_of(tree),
                tree,
                job.owner.identity,
                note,
                create=job.create,
                on_change=self._change,
                reindex=job.reindex,
                attempts=Attempts(job.leave, self._tell if job.names else tell_nobody),
            )
        except (ModelUnavailable, FileSourceError):
            if job.warm is not None:
                self._warm(job.warm)
            raise
        if left_out is not None:
            on_step(left_out)
        if job.warm is not None:
            self._warm(job.warm)

    def stop(self) -> None:
        """Do nothing, because no other process works here."""

    kill = stop

    def _change(self) -> None:
        """Note the change, and load numpy with few threads for what follows it."""
        self.changed = True
        cap_blas_threads()

    def _warm(self, tree: Path) -> None:
        """Keep the model of *tree* loaded, so the next query pays no load.

        Each tree asks in each of its rounds, and most trees share one model.
        So leave a model alone that answered in the last ``WARM_SECONDS``.

        Take the settings of the session of the tree, as a client does. An
        index above the tree that appears can bring another model. Report a
        failure at INFO and leave it. The next query meets the same failure
        and names it to the person waiting. Nobody waits for this one, so it
        holds back no index run.
        """
        from ish.interfaces.python.api import Ish

        try:
            decided = Ish(tree, settings=settings_of(tree)).settings
            loads = (
                decided.embedder,
                decided.model,
                bootstrap.context_window(decided),
                decided.ollama_host,
            )
            if self._clock() - self._answered.get(loads, -math.inf) < WARM_SECONDS:
                return
            if self._embedder is None or loads != self._loads:
                self._embedder = bootstrap.build_embedder(decided, for_a_person=False)
                self._loads = loads
            # An embedder sends no request for a query that it knows.
            self._embedder.embed_query(f"{WARM_QUERY} {next(self._wakes)}")
            self._answered[loads] = self._clock()
        except Exception as exc:  # noqa: BLE001 - a query reports it
            log.info("Cannot warm the backend: %s", text_of(problem_for_a_person(exc)))


class _Sender(logging.Handler):
    """Write each event, and each record of the log, as one line.

    The records of every thread come here, so one lock keeps each line whole.
    A record keeps its message alone. A traceback can hold a secret. *shown* gives
    what the message shows of each argument.
    """

    def __init__(
        self, descriptor: int, shown: Callable[[object], object] = on_one_line
    ) -> None:
        super().__init__()
        self._descriptor = descriptor
        self._shown = shown

    def send(self, line: lines.Line) -> None:
        """Write *line*. Nobody reads it once the daemon is gone."""
        data = memoryview(json.dumps(line).encode() + b"\n")
        self.acquire()
        try:
            while data:
                data = data[os.write(self._descriptor, data) :]
        except OSError:
            return
        finally:
            self.release()

    def emit(self, record: logging.LogRecord) -> None:
        self.send(
            {"log": [record.levelno, record.name, message_of(record, self._shown)]}
        )


class _Requests:
    """Read the requests on a thread, and end the process when the input closes."""

    def __init__(
        self,
        descriptor: int,
        *,
        interrupt: Callable[[], None] = programs.terminate,
        leave: Callable[[int], object] = os._exit,
    ) -> None:
        self._descriptor = descriptor
        self._interrupt = interrupt
        self._leave = leave
        self._lines: SimpleQueue[bytes | None] = SimpleQueue()
        # Whether a request runs now, and whether the process leaves by itself.
        self.working = threading.Event()
        self.done = threading.Event()
        self.thread = threading.Thread(
            target=self._read, name="ish-requests", daemon=True
        )
        self.thread.start()

    def next(self, seconds: float) -> bytes | None:
        """Return the next request, or None after *seconds* and at the end."""
        try:
            return self._lines.get(timeout=seconds)
        except Empty:
            return None

    def _read(self) -> None:
        # Read with no buffer. A thread that waits in a read then holds no lock
        # that the end of the process needs.
        with open(self._descriptor, "rb", buffering=0) as requests:
            for line in requests:
                self._lines.put(line)
        self._lines.put(None)
        # A request that is read can start after this look, so look again each
        # second. On POSIX the first interrupt is the only one that counts.
        for _second in range(GRACE_SECONDS):
            if self.working.is_set():
                self._interrupt()
            if self.done.wait(1):
                return
        self._leave(1)


def _own_streams(given: int, taken: int, errors: int) -> tuple[int, int]:
    """Return descriptors for the requests and the events that no other code has.

    A library can write to the standard output, and a program that ish starts
    can read the standard input. Give them the standard error and nothing.
    """
    requests, events = os.dup(given), os.dup(taken)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, given)
    os.close(nothing)
    os.dup2(errors, taken)
    return requests, events


def _serve(requests: _Requests, send: Send, indexer: InProcess) -> None:
    """Answer each request, until this process must leave.

    Take no request when the disk holds another ish or another extension than
    this process loaded. The next process gets that request. Leave after a
    request that failed too, because the process can hold what caused it.
    """
    while True:
        line = requests.next(IDLE_SECONDS)
        if line is None or indexer.outdated():
            return
        requests.working.set()
        try:
            answer = _answer(json.loads(line), indexer, send)
        finally:
            requests.working.clear()
        leaves = indexer.changed or "problem" in answer
        send({**answer, "leaves": leaves})
        if leaves:
            return


def _answer(request: lines.Line, indexer: Indexer, send: Send) -> lines.Line:
    """Do what *request* asks, and return the answer. Let no error leave."""
    try:
        if "plan" in request:
            plan = indexer.plan(
                Path(request["plan"]),
                create=request["create"],
                watched=request["watched"],
            )
            return lines.plan_answer(plan)
        indexer.refresh(
            lines.job_of(request), lambda step: send(lines.step_event(step))
        )
    except Exception as exc:  # noqa: BLE001 - the daemon reports it
        return lines.problem_answer(problem_for_a_person(exc))
    return {}


def main(
    argv: list[str] | None = None, streams: tuple[int, int, int] = (0, 1, 2)
) -> int:
    """Answer the requests on standard input. Return an exit code.

    *streams* are the descriptors of the input, the output, and the errors.
    """
    parser = argparse.ArgumentParser(
        prog=f"python -m {bootstrap.INDEXER}",
        description="Refresh indexes for the ish daemon, which starts this program.",
    )
    parser.add_argument("-v", "--verbose", action="count", default=0)
    parser.add_argument(
        "--for-a-file",
        action="store_true",
        help="Log less of an error, because a file keeps the log.",
    )
    args = parser.parse_args(argv)
    given, taken = _own_streams(*streams)
    sender = _Sender(taken, without_text if args.for_a_file else on_one_line)
    setup_logging(args.verbose, handler=sender)
    # The systemd manager sends SIGTERM to the daemon and to this process.
    with terminated_as_interrupt():
        requests = _Requests(given)
        try:
            indexer = InProcess(lambda parse: sender.send(lines.parse_event(parse)))
            _serve(requests, sender.send, indexer)
        except KeyboardInterrupt:
            return 1
        finally:
            requests.done.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

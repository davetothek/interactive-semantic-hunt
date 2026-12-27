"""Refresh each index in a child process, which gives its memory back.

The child reads a request on its standard input and writes each event as one
line of JSON on its standard output, as the port says. It starts with the
first request and stays for the next one. It leaves when its answer says so,
and with the status 0 when it does not take a request. A kill can also end it
between two requests. A new child then gets the request, once.

The child ends when its input closes, also when this process dies. On POSIX
it leads a session of its own, so ctrl+c of the terminal reaches this process
alone, and ``stop()`` can kill the child with each process of its group. On
Windows the child has a process group of its own for the same reason, and
``stop()`` can kill the child alone.
"""

import contextlib
import json
import logging
import os
import signal
import subprocess
import threading
from collections.abc import Sequence
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import IO, Any

from ish.application.ports import indexer as lines
from ish.application.ports.indexer import IndexerFailed, Job, Plan, StepCallback

log = logging.getLogger(__name__)

STOP_SECONDS = 6.0
"""How long a child has to end after its input closes. It takes 5 s at most."""

KILL_SECONDS = 1.0
"""How long to wait for a child that was killed. A dead disk can hold it."""

LOOK_SECONDS = 1.0
"""The longest wait for an event in one call.

An interrupt ends such a wait at once on POSIX, and after it on Windows.
"""


class _Child:
    """One child process, and the events that it sent."""

    def __init__(self, command: Sequence[str]) -> None:
        posix = os.name == "posix"
        self._process = subprocess.Popen(
            list(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=posix,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        self._kill = self._kill_group if posix else self._process.kill
        self._events: SimpleQueue[bytes | None] = SimpleQueue()
        self.silent = True
        """Whether no event came since the last request."""
        assert self._process.stdin is not None and self._process.stdout is not None
        self._input = self._process.stdin
        # A thread reads, so the child never waits for this process.
        threading.Thread(
            target=self._read,
            args=(self._process.stdout,),
            name="ish-indexer",
            daemon=True,
        ).start()

    def _read(self, output: IO[bytes]) -> None:
        with output:
            for line in output:
                self._events.put(line)
        self._events.put(None)

    def _kill_group(self) -> None:
        os.killpg(self._process.pid, signal.SIGKILL)

    def send(self, request: lines.Line) -> None:
        """Send *request*. ``event()`` gives None when the child is gone."""
        self.silent = True
        with contextlib.suppress(OSError):
            self._input.write(json.dumps(request).encode() + b"\n")
            self._input.flush()

    def event(self) -> dict[str, Any] | None:
        """Wait for the next event. Return None after the last one."""
        while True:
            try:
                line = self._events.get(timeout=LOOK_SECONDS)
            except Empty:
                continue
            if line is None:
                return None
            self.silent = False
            return json.loads(line)

    def end(self) -> int | None:
        """Close the input, and wait for the end. Kill a child that goes on.

        Return the exit status, or None when even a kill did not end it.
        """
        with contextlib.suppress(OSError):
            self._input.close()
        try:
            self._process.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            log.info("The indexer does not end. Killing it.")
        finally:
            if self._process.poll() is None:
                self._kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self._process.wait(KILL_SECONDS)
        return self._process.returncode


class ChildIndexer:
    """The ``Indexer`` that works in a child process, one child at a time."""

    def __init__(self, command: Sequence[str]) -> None:
        self._command = command
        self._child: _Child | None = None
        # What the last child that got each request warned of for it.
        self._warned: dict[tuple[str, Path], tuple[_Child, set[str]]] = {}

    def plan(
        self, path: Path, *, create: bool = False, checkouts: bool = False
    ) -> Plan | None:
        """Return what a refresh of *path* means, or None when it is no directory."""
        request = lines.plan_request(path, create=create, checkouts=checkouts)
        return lines.plan_of(self._ask(request, ("plan", path), lambda _step: None))

    def refresh(self, job: Job, on_step: StepCallback) -> None:
        """Refresh one index, and give *on_step* each step."""
        self._ask(lines.job_request(job), ("refresh", job.owner.tree), on_step)

    def stop(self) -> None:
        """End the child, when there is one."""
        self._end()

    def _end(self) -> int | None:
        child, self._child = self._child, None
        return None if child is None else child.end()

    def _ask(
        self, request: lines.Line, about: tuple[str, Path], on_step: StepCallback
    ) -> lines.Line:
        """Send *request*, and return its answer. *about* names it for the log."""
        try:
            answer = None
            while answer is None:
                new = self._child is None
                child = self._child = self._child or _Child(self._command)
                child.send(request)
                answer = self._answer(child, about, on_step)
                if answer is None:
                    status = self._end()
                    # A child that was there, and that left or died with no event,
                    # did no work on the index. A new one gets the request.
                    if new or (status != 0 and not child.silent):
                        raise IndexerFailed.crashed(status)
        except BaseException:
            # A child in the middle of a request can take no other one.
            self._end()
            raise
        if answer["leaves"]:
            self._end()
        problem = lines.problem_in(answer)
        if problem is not None:
            raise IndexerFailed(problem)
        return answer

    def _answer(
        self, child: _Child, about: tuple[str, Path], on_step: StepCallback
    ) -> lines.Line | None:
        """Handle each event of *child* until its answer. Return None without one.

        A child says some things once, and a child that comes after it says
        them again. So log such a warning at INFO.
        """
        last, warned = self._warned.get(about, (None, set()))
        known: set[str] = set() if last is child else warned
        warned = warned if last is child else set()
        self._warned[about] = (child, warned)
        while (event := child.event()) is not None:
            if "step" in event:
                on_step(lines.step_of(event))
            elif "log" in event:
                level, name, text = event["log"]
                if level == logging.WARNING:
                    level = logging.INFO if text in known else level
                    warned.add(text)
                # The child cleaned each argument, and *text* takes none.
                logging.getLogger(name).log(level, text)
            else:
                return event
        return None

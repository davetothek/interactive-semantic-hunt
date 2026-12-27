"""Refresh each index in a child process, which gives its memory back.

The child reads a request on its standard input and writes each event as one
line of JSON on its standard output, as the port says. It starts with the
first request and stays for the next one. It leaves when its answer says so,
and with the status 0 when it does not take a request. A kill can also end it
between two requests. A new child then gets the request, once.

The child ends when its input closes, also when this process dies. Only a kill
ends a child whose parser lets no other thread run. On POSIX the child leads a
session of its own, so ctrl+c of the terminal reaches this process alone, and
``stop()`` can kill the child with each process of its group. On Windows the
child has a process group of its own for the same reason, and ``stop()`` can
kill the child alone.

A child can hang, such as on a dead disk, where no kill ends it. A call waits for
it no longer than the port says. It then leaves the child, and the next call
starts another one.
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
from ish.application.ports.indexer import (
    PLAN_SECONDS,
    WALK_SECONDS,
    Attempt,
    IndexerFailed,
    IndexerStopped,
    Job,
    Plan,
    StepCallback,
    Stops,
    longest_silence,
    never,
)

log = logging.getLogger(__name__)

STOP_SECONDS = 5.5
"""How long a child has to end after its input closes. It takes 5 s at most."""

KILL_SECONDS = 1.0
"""How long to wait for a child that was killed. A dead disk can hold it."""

LOOK_SECONDS = 0.25
"""How often a call that waits for an event asks whether it must stop.

With the two times above, a call ends within 7 s after its caller wants that.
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
        self._signal = self._kill_group if posix else self._process.kill
        self._events: SimpleQueue[bytes | None] = SimpleQueue()
        self.silent = True
        """Whether no event came since the last request."""
        self.parsing: Attempt | None = None
        """The parse that the child does now, when the request asked for names."""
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

    def kill(self) -> None:
        """Kill the child, when it still runs. Any thread can call it."""
        # Another thread can find the end of the child between the two.
        with contextlib.suppress(OSError):
            if self._process.poll() is None:
                self._signal()

    def send(self, request: lines.Line) -> None:
        """Send *request*. ``event()`` gives None when the child is gone."""
        self.silent, self.parsing = True, None
        with contextlib.suppress(OSError):
            self._input.write(json.dumps(request).encode() + b"\n")
            self._input.flush()

    def event(self, longest: float, stops: Stops) -> dict[str, Any] | None:
        """Wait for the next event. Return None after the last one.

        Raise ``IndexerStopped`` once *stops* returns True, and ``IndexerFailed``
        after *longest* seconds with no event. Count the looks for that time. A
        clock can go on while the machine sleeps, and the child works on after it.
        """
        silence = 0.0
        while True:
            if stops():
                raise IndexerStopped
            if silence >= longest:
                raise IndexerFailed.hung(longest)
            try:
                line = self._events.get(timeout=LOOK_SECONDS)
            except Empty:
                silence += LOOK_SECONDS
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
            self.kill()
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
        self,
        path: Path,
        *,
        create: bool = False,
        checkouts: bool = False,
        stops: Stops = never,
    ) -> Plan | None:
        """Return what a refresh of *path* means, or None when it is no directory."""
        request = lines.plan_request(path, create=create, checkouts=checkouts)
        answer = self._ask(
            request, ("plan", path), PLAN_SECONDS, lambda _step: None, stops
        )
        return lines.plan_of(answer)

    def refresh(self, job: Job, on_step: StepCallback, stops: Stops = never) -> None:
        """Refresh one index, and give *on_step* each step."""
        about = ("refresh", job.owner.tree)
        self._ask(lines.job_request(job), about, WALK_SECONDS, on_step, stops)

    def stop(self) -> None:
        """End the child, when there is one."""
        self._end()

    def kill(self) -> None:
        """Kill the child, when there is one, also while a call waits for its end."""
        child = self._child
        if child is not None:
            child.kill()

    def _end(self) -> int | None:
        child = self._child
        if child is None:
            return None
        try:
            return child.end()
        finally:
            # Only now, so ``kill()`` finds a child that does not end.
            self._child = None

    def _ask(
        self,
        request: lines.Line,
        about: tuple[str, Path],
        longest: float,
        on_step: StepCallback,
        stops: Stops,
    ) -> lines.Line:
        """Send *request*, and return its answer.

        *about* names it for the log. *longest* is the time for its first event.
        """
        try:
            answer = None
            while answer is None:
                if stops():
                    # Start no child after ``kill()``.
                    raise IndexerStopped
                new = self._child is None
                child = self._child = self._child or _Child(self._command)
                child.send(request)
                answer = self._answer(child, about, longest, on_step, stops)
                if answer is None:
                    status = self._end()
                    # A child that was there, and that left or died with no event,
                    # did no work on the index. A new one gets the request.
                    if new or (status != 0 and not child.silent):
                        raise IndexerFailed.crashed(status, child.parsing)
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
        self,
        child: _Child,
        about: tuple[str, Path],
        longest: float,
        on_step: StepCallback,
        stops: Stops,
    ) -> lines.Line | None:
        """Handle each event of *child* until its answer. Return None without one.

        A child says some things once, and a child that comes after it says
        them again. So log such a warning at INFO.
        """
        last, warned = self._warned.get(about, (None, set()))
        known: set[str] = set() if last is child else warned
        warned = warned if last is child else set()
        self._warned[about] = (child, warned)
        while (event := child.event(longest, stops)) is not None:
            if "step" in event:
                step = lines.step_of(event)
                longest = longest_silence(step)
                on_step(step)
            elif "parse" in event:
                child.parsing = lines.parse_of(event)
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

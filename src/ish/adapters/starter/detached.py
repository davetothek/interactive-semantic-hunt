"""Start the daemon as a process that outlives the program that starts it.

The daemon gets no stream and no open file of the program, so a host that waits for
the end of a pipe does not wait for the daemon.

On Linux and macOS it leads a session of its own, so no signal to the terminal or to
the process group of the program reaches it.

Windows has no sessions of that kind. ``taskkill /T`` ends a process with each one
that it started, and each one that those started. So a first process starts the
daemon there and ends, and no process that runs is then the parent of the daemon. A
host can also put its processes in a job, and end them all with the job. The daemon
leaves a job that lets it go. A job that lets nobody go ends the daemon too.
"""

import os
import subprocess
import sys
import threading
from collections.abc import Sequence

from ish import programs
from ish.adapters.starter._environment import passed_on
from ish.application.ports.starter import CannotStart

FIRST = "ish.adapters.starter._first"
"""The program that starts the daemon and ends."""

# Only Windows has these. The daemon gets a console that nobody sees, and each
# program that it starts, such as git, uses that one. With no console at all, each
# such program opens a window of its own. A group of its own gets no ctrl+c.
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
)
LEAVE_THE_JOB = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)


class DetachedStarter:
    """Start *command* in the background, with a clean environment.

    With *in_two_steps*, a first process starts it and ends. A daemon that this one
    cannot start is then a daemon that does not answer.
    """

    def __init__(
        self, command: Sequence[str], *, in_two_steps: bool = sys.platform == "win32"
    ) -> None:
        self._command = command
        self._in_two_steps = in_two_steps

    def start(self) -> None:
        """Start the process, and wait for no sign of it."""
        words = list(self._command)
        if self._in_two_steps:
            words = [programs.python(console=True), "-P", "-m", FIRST, *words]
        try:
            try:
                process = _begin(words, QUIET | LEAVE_THE_JOB)
            except PermissionError:
                # The job of the host lets no process go. Start the daemon in it.
                process = _begin(words, QUIET)
        except OSError as exc:
            raise CannotStart(f"the system starts no process ({exc.strerror})") from exc
        # A host can live for days after the end of the daemon. Without this wait,
        # the system keeps the ended process until the host ends too.
        threading.Thread(
            target=process.wait, name="ish-daemon-end", daemon=True
        ).start()


def _begin(words: Sequence[str], flags: int) -> "subprocess.Popen[bytes]":
    return subprocess.Popen(
        programs.started(words),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=programs.outside_every_tree(),
        env=passed_on(os.environ),
        start_new_session=True,
        creationflags=flags,
    )

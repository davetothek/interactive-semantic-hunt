"""Start the daemon as a process that outlives the program that starts it.

The daemon leads a session of its own, so no signal to the terminal or to the
process group of the program reaches it. It gets no stream and no open file of the
program, so a host that waits for the end of a pipe does not wait for the daemon.
"""

import os
import subprocess
import threading
from collections.abc import Sequence

from ish import programs
from ish.adapters.starter._environment import passed_on
from ish.application.ports.starter import CannotStart


class DetachedStarter:
    """Start *command* in the background, with a clean environment."""

    def __init__(self, command: Sequence[str]) -> None:
        self._command = command

    def start(self) -> None:
        """Start the process, and wait for no sign of it."""
        try:
            process = subprocess.Popen(
                programs.started(self._command),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=programs.outside_every_tree(),
                env=passed_on(os.environ),
                start_new_session=True,
            )
        except OSError as exc:
            raise CannotStart(f"the system starts no process ({exc.strerror})") from exc
        # A host can live for days after the end of the daemon. Without this wait,
        # the system keeps the ended process until the host ends too.
        threading.Thread(
            target=process.wait, name="ish-daemon-end", daemon=True
        ).start()

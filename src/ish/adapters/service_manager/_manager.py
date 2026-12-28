"""What the manager of each system shares: the name of the service, and one call.

Each manager gets the command line that the service runs as an argument, so
no adapter names an interface.
"""

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from ish import programs
from ish.application.ports.service_manager import ServiceError

NAME = "ish-daemon"

REPLACED = "ish-serve"
"""The service of a release up to 0.29.0. Its command line starts nothing now.

``install()`` and ``uninstall()`` remove it, so no two services start at login.
"""

CALL_SECONDS = 30.0
"""How long the system has to answer one command, when the caller does not say."""

Run = Callable[..., subprocess.CompletedProcess]


class Manager:
    """Hold the command line of the service, and run the commands of one system."""

    def __init__(
        self,
        command: Sequence[str],
        run: Run = programs.run,
        home: Path | None = None,
        seconds: float | None = None,
    ) -> None:
        self._command = command
        self._run = run
        self._home = home or Path.home()
        self._seconds = CALL_SECONDS if seconds is None else seconds

    def _call(self, words: Sequence[str], *, check: bool = True) -> str:
        """Run *words*, and return what it printed. Raise for a failure when *check*."""
        try:
            # A system can print bytes that its own encoding does not hold. Only
            # a message shows them, so a mark in their place is enough.
            done = self._run(
                list(words),
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
                timeout=self._seconds,
                # A program with no console, such as the window, opens none.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ServiceError(f"Cannot run {' '.join(words)}: {exc}") from exc
        if check and done.returncode != 0:
            said = (done.stderr or done.stdout).strip()
            raise ServiceError(f"{' '.join(words)} failed: {said}")
        return done.stdout if done.returncode == 0 else ""

"""The service on macOS: a LaunchAgent of launchd."""

import os
import plistlib
from pathlib import Path

from ish.adapters.service_manager._manager import Manager
from ish.application.ports.service_manager import ServiceState

LABEL = "io.github.davetothek.ish.serve"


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
                "ProgramArguments": list(self._command),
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

    def state(self) -> ServiceState:
        said = self._call(
            ["launchctl", "print", f"{self._domain()}/{LABEL}"], check=False
        )
        return ServiceState(
            installed=self.plist.is_file(),
            enabled=bool(said),
            running="state = running" in said,
        )

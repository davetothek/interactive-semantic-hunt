"""The service on Linux: a unit of the systemd user manager."""

import os
from pathlib import Path

from ish.adapters.service_manager._manager import NAME, Manager
from ish.application.ports.service_manager import ServiceState


class Systemd(Manager):
    """A unit of the systemd user manager."""

    @property
    def unit(self) -> Path:
        """Return the file of the unit."""
        config = os.environ.get("XDG_CONFIG_HOME") or str(self._home / ".config")
        return Path(config) / "systemd" / "user" / f"{NAME}.service"

    def text(self, path: str) -> str:
        """Return the unit, which runs the server with *path* as its PATH."""
        words = " ".join(f'"{word}"' for word in self._command)
        return (
            "[Unit]\n"
            "Description=ish serve: keep the indexes of serve_trees current\n"
            "\n"
            "[Service]\n"
            f"ExecStart={words}\n"
            f'Environment="PATH={path}"\n'
            "Restart=on-failure\n"
            "RestartSec=10\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )

    def install(self, path: str) -> None:
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        self.unit.write_text(self.text(path), encoding="utf-8")
        self._call(["systemctl", "--user", "daemon-reload"])
        self._call(["systemctl", "--user", "enable", "--now", f"{NAME}.service"])

    def uninstall(self) -> None:
        self._call(
            ["systemctl", "--user", "disable", "--now", f"{NAME}.service"],
            check=False,
        )
        self.unit.unlink(missing_ok=True)
        self._call(["systemctl", "--user", "daemon-reload"])

    def start(self) -> None:
        self._call(["systemctl", "--user", "start", f"{NAME}.service"])

    def stop(self) -> None:
        self._call(["systemctl", "--user", "stop", f"{NAME}.service"])

    def restart(self) -> None:
        self._call(["systemctl", "--user", "restart", f"{NAME}.service"])

    def state(self) -> ServiceState:
        unit = f"{NAME}.service"
        enabled = self._call(["systemctl", "--user", "is-enabled", unit], check=False)
        active = self._call(["systemctl", "--user", "is-active", unit], check=False)
        return ServiceState(
            installed=self.unit.is_file(),
            enabled=enabled.strip() == "enabled",
            running=active.strip() == "active",
        )

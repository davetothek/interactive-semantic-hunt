"""Service manager protocol definition.

Satisfied by adapters that run one service of the user, which starts at
login, the way one system does. A service manager is also a ``Starter``.
"""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ish.application.ports.starter import CannotStart, Starter


class ServiceError(CannotStart):
    """Raise when the system refuses a step. The message names the command.

    It is a ``CannotStart``, so a caller that knows only the ``Starter`` gets
    the error of its port.
    """


@dataclass(frozen=True, slots=True)
class ServiceState:
    """Whether the service is installed, starts at login, and runs now."""

    installed: bool
    enabled: bool
    running: bool


@runtime_checkable
class ServiceManager(Starter, Protocol):
    """Contract for the service of one system.

    A step raises ``ServiceError`` when the system refuses its command or
    does not answer. There are two exceptions. ``uninstall()`` goes on when
    the system refuses to stop the service. ``state()`` raises it only when
    the system does not answer.

    ``install()`` and ``uninstall()`` raise an ``OSError`` when they cannot
    write or remove the file of the service. Each step, ``start()`` too,
    raises a ``UnicodeDecodeError`` when it cannot decode what the system
    prints.
    """

    def install(self, path: str) -> None:
        """Install the service with *path* as its PATH, and start it."""
        ...

    def uninstall(self) -> None:
        """Stop the service, and remove it."""
        ...

    def stop(self) -> None:
        """Stop the service now. It starts again at the next login."""
        ...

    def restart(self) -> None:
        """Start the service again, so it reads its settings again."""
        ...

    def state(self) -> ServiceState:
        """Return whether the service is installed, enabled, and running."""
        ...

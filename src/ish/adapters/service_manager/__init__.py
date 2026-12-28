"""Service managers: the one registry of what can run ish as a service of the user.

To add one, write a module beside this file with a subclass of ``Manager``
that keeps the ``ServiceManager`` port, and add an entry to
``SERVICE_MANAGERS``. The key is the ``sys.platform`` of the system. None needs
the rights of an administrator.
"""

from collections.abc import Callable

from ish.adapters.service_manager.launchd import Launchd
from ish.adapters.service_manager.systemd import Systemd
from ish.adapters.service_manager.task_scheduler import TaskScheduler
from ish.application.ports.service_manager import ServiceManager

SERVICE_MANAGERS: dict[str, Callable[..., ServiceManager]] = {
    "linux": Systemd,
    "darwin": Launchd,
    "win32": TaskScheduler,
}

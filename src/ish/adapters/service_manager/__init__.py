"""Service managers: the one registry of what can run ish as a service of the user.

To add one, write a module beside this file with a subclass of ``Manager``,
and add an entry to ``SERVICE_MANAGERS``. The key is the ``sys.platform`` of
the system. None needs the rights of an administrator.
"""

from ish.adapters.service_manager._manager import Manager
from ish.adapters.service_manager.launchd import Launchd
from ish.adapters.service_manager.systemd import Systemd
from ish.adapters.service_manager.task_scheduler import TaskScheduler

SERVICE_MANAGERS: dict[str, type[Manager]] = {
    "linux": Systemd,
    "darwin": Launchd,
    "win32": TaskScheduler,
}

"""Service managers: the one registry of what can run ish as a service of the user.

To add one, write a module beside this file with a subclass of ``Manager``
that keeps the ``ServiceManager`` port, and add an entry to
``SERVICE_MANAGERS``. The key is the ``sys.platform`` of the system, and the
entry names the class as ``module:name``. None needs the rights of an
administrator. A search asks for one manager, so it imports no other.
"""

from collections.abc import Callable

from ish.adapters._deferred import Backends
from ish.application.ports.service_manager import ServiceManager

SERVICE_MANAGERS: Backends[Callable[..., ServiceManager]] = Backends(
    __name__,
    {
        "linux": "systemd:Systemd",
        "darwin": "launchd:Launchd",
        "win32": "task_scheduler:TaskScheduler",
    },
)

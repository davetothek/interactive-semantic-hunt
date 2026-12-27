"""Decide how a program starts the daemon, and when it starts none.

The caller found no daemon. ``interfaces/daemon/`` itself lets one daemon run, so
two programs that start one at the same time do no harm.
"""

import logging
from collections.abc import Callable

from ish.application.ports.channel import Unreachable
from ish.application.ports.daemon import Absence, NoDaemon
from ish.application.ports.service_manager import ServiceManager
from ish.application.ports.starter import CannotStart, Starter

log = logging.getLogger(__name__)


class DaemonStarter:
    """Start the daemon through its service, or else as a process of its own.

    *free* returns whether a daemon can take the lock now. It raises
    ``Unreachable`` when no daemon of this user can. With no *allowed*, the user
    wants no program to start one.
    """

    def __init__(
        self,
        service: ServiceManager,
        detached: Starter,
        free: Callable[[], bool],
        *,
        allowed: bool = True,
    ) -> None:
        self._service = service
        self._detached = detached
        self._free = free
        self._allowed = allowed

    def start(self) -> None:
        """Start a daemon, and wait for no answer of it.

        Raise ``NoDaemon`` with the reason when none can start. Do nothing when
        another program was faster.
        """
        if not self._allowed:
            raise NoDaemon(Absence.NEVER)
        try:
            if self._free() and not self._by_service():
                self._detached.start()
        except Unreachable as exc:
            fields = {"obstacle": exc.kind, "path": str(exc.path)}
            raise NoDaemon(Absence.UNSTARTED, fields) from exc
        except CannotStart as exc:
            raise NoDaemon(Absence.UNSTARTED, {"said": str(exc)}) from exc

    def _by_service(self) -> bool:
        """Return whether the service manager took the request.

        A manager that refuses, or that gives no answer, such as in a cron job,
        started no daemon. So the caller can start one. A manager that says yes
        has the daemon from then on, also when that daemon ends at once.
        """
        try:
            if not self._service.state().installed:
                return False
            self._service.start()
        except CannotStart as exc:
            log.info("The service does not start the ish daemon: %s", exc)
            return False
        return True

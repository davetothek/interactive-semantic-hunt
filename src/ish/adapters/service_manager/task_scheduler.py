"""The service on Windows: a task of the Task Scheduler, at logon."""

from ish.adapters.service_manager._manager import NAME, REPLACED, Manager
from ish.application.ports.service_manager import ServiceState


class TaskScheduler(Manager):
    """A task of the Task Scheduler of Windows, which runs at logon."""

    def install(self, path: str) -> None:
        self._remove_replaced()
        words = " ".join(f'"{word}"' for word in self._command)
        self._call(
            [
                "schtasks",
                "/Create",
                "/TN",
                NAME,
                "/TR",
                words,
                "/SC",
                "ONLOGON",
                "/RL",
                "LIMITED",
                "/F",
            ]
        )
        self.start()

    def _remove_replaced(self) -> None:
        # No file says whether the task is there, so let the system say no.
        self._call(["schtasks", "/End", "/TN", REPLACED], check=False)
        self._call(["schtasks", "/Delete", "/TN", REPLACED, "/F"], check=False)

    def uninstall(self) -> None:
        self._remove_replaced()
        self._call(["schtasks", "/End", "/TN", NAME], check=False)
        self._call(["schtasks", "/Delete", "/TN", NAME, "/F"])

    def start(self) -> None:
        self._call(["schtasks", "/Run", "/TN", NAME])

    def restart(self) -> None:
        self._call(["schtasks", "/End", "/TN", NAME])
        self.start()

    def state(self) -> ServiceState:
        said = self._call(
            ["schtasks", "/Query", "/TN", NAME, "/FO", "LIST"], check=False
        )
        return ServiceState(
            installed=bool(said),
            enabled=bool(said) and "Disabled" not in said,
            running="Running" in said,
        )

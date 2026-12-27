"""Test how a program starts the daemon, with a fake of each way."""

from pathlib import Path

import pytest

from ish.application.ports.channel import Unreachable
from ish.application.ports.daemon import Absence, NoDaemon
from ish.application.ports.service_manager import ServiceError, ServiceState
from ish.application.ports.starter import CannotStart
from ish.application.starting import DaemonStarter


class World:
    """The service manager and the other starter, with what each one gives."""

    def __init__(self) -> None:
        self.installed = True
        self.free = True
        self.silent = self.refuses = self.fails = ""
        self.did: list[str] = []

    def starter(self, *, allowed: bool = True) -> DaemonStarter:
        return DaemonStarter(Service(self), Detached(self), self.look, allowed=allowed)

    def look(self) -> bool:
        self.did.append("look")
        return self.free

    def absence(self, *, allowed: bool = True) -> NoDaemon:
        with pytest.raises(NoDaemon) as absent:
            self.starter(allowed=allowed).start()
        return absent.value


class Detached:
    def __init__(self, world: World) -> None:
        self.world = world

    def start(self) -> None:
        if self.world.fails:
            raise CannotStart(self.world.fails)
        self.world.did.append("detached")


class Service:
    def __init__(self, world: World) -> None:
        self.world = world

    def state(self) -> ServiceState:
        if self.world.silent:
            raise ServiceError(self.world.silent)
        return ServiceState(self.world.installed, False, False)

    def start(self) -> None:
        if self.world.refuses:
            raise ServiceError(self.world.refuses)
        self.world.did.append("service")

    def restart(self) -> None:
        raise AssertionError("A start restarts nothing.")

    stop = install = uninstall = restart


@pytest.fixture()
def world() -> World:
    return World()


def test_an_installed_service_starts_the_daemon(world: World) -> None:
    world.starter().start()
    assert world.did == ["look", "service"]


def test_with_no_service_the_daemon_is_a_process_of_its_own(world: World) -> None:
    world.installed = False
    world.starter().start()
    assert world.did == ["look", "detached"]


@pytest.mark.parametrize("fault", ["silent", "refuses"])
def test_a_manager_that_starts_nothing_leaves_it_to_ish(
    world: World, fault: str
) -> None:
    """A cron job has no bus of the user, and a service can be masked."""
    setattr(world, fault, "systemctl failed: no bus")
    world.starter().start()
    assert world.did == ["look", "detached"]


def test_a_lock_that_another_program_took_starts_nothing(world: World) -> None:
    world.free = False
    world.starter().start()
    assert world.did == ["look"]


def test_the_option_never_starts_nothing(world: World) -> None:
    assert world.absence(allowed=False).kind is Absence.NEVER
    assert world.did == []


def test_a_disk_with_no_locks_starts_nothing(world: World, monkeypatch) -> None:
    def no_locks() -> bool:
        raise Unreachable("locks", Path("/data"))

    monkeypatch.setattr(world, "look", no_locks)
    absent = world.absence()
    assert absent.kind is Absence.UNSTARTED
    assert absent.fields == {"obstacle": "locks", "path": str(Path("/data"))}
    assert world.did == []


def test_a_process_that_does_not_start_gives_its_reason(world: World) -> None:
    world.installed, world.fails = False, "the system starts no process (No memory)"
    absent = world.absence()
    assert absent.kind is Absence.UNSTARTED
    assert absent.fields == {"said": world.fails}

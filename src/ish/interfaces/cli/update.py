"""``ish update``: install the newest ish from PyPI, the way ish was installed.

The person asks, so the program asks PyPI now, whatever the day limit
of the notice says. It runs the command of the tool that installed ish,
and shows that command first. For an install whose tool it cannot name,
it says what is out and runs nothing.

No ish daemon runs during the update, so no program starts one from an install that
is half new. A daemon that ran before runs again after it, also when the update
fails. SIGTERM does not end the update in the middle. A closed terminal ends the tool,
and then the daemon runs again when the install is still whole.
"""

import argparse
import contextlib
import logging
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

from ish import bootstrap
from ish.application.freshness import HELD
from ish.application.ports.daemon import NoDaemon, StopReason
from ish.application.ports.service_manager import ServiceError, ServiceManager
from ish.application.ports.starter import Starter
from ish.domain.release import newer
from ish.interfaces import updates
from ish.interfaces.cli.daemon import FAILURES, CannotStop, end_daemon, reason_of
from ish.interfaces.installed import installed, version
from ish.interfaces.plain import plain_line
from ish.interfaces.signals import not_terminated
from ish.settings import load_settings

log = logging.getLogger(__name__)

TRIES = 3
"""How many daemons to end. Another one can take the lock just after each end."""

END_SECONDS = 2.0
"""How long a daemon has to end, when the update stopped before that end."""


def main(
    argv: list[str] | None = None,
    *,
    ask: Callable[[], str | None] | None = None,
    prefix: Path | None = None,
    run: updates.Run | None = None,
) -> int:
    """Run ``ish update`` with *argv*. Return 1 when ish is not updated as asked."""
    parser = argparse.ArgumentParser(
        prog="ish update",
        description="Install the newest ish from PyPI, with the tool that "
        "installed this one: uv, pipx, or mise.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Say whether a newer ish is out, and install nothing.",
    )
    args = parser.parse_args(argv)
    current = version()
    out = updates.latest(ask=ask, every=0)
    if not out:
        sys.stderr.write("ish update: PyPI did not say which version is out.\n")
        return 1
    if not newer(out, current):
        print(f"ish {current} is the newest version.")
        return 0
    tool = installed(prefix or Path(sys.prefix))
    found = updates.Update(current, out, updates.command(tool), updates.pinned(tool))
    print(f"ish {out} is out, and this is {current}.")
    if args.check:
        print(found.advice())
        return 0
    if found.pinned:
        print(found.advice())
        return 0
    if not found.command:
        print(
            "ish cannot tell which tool installed it. Update it the way you "
            "installed it, for example with pip install --upgrade "
            f"{updates.PACKAGE}."
        )
        return 1
    with not_terminated(), _no_daemon():
        print(f"Running: {found.line()}", flush=True)
        updated = updates.apply(found, run)
    if not updated:
        sys.stderr.write(
            f"ish update: the update failed. Run it by hand: {found.line()}\n"
        )
        return 1
    print(
        f"Updated to {out}. A window or a server that runs keeps {current} "
        "until it starts again."
    )
    return 0


@contextlib.contextmanager
def _no_daemon() -> Iterator[None]:
    """Hold the lock of the daemon in the block, and start the daemon again after it.

    When ish cannot end the daemon or take the lock, say so and go on. A daemon that
    finds another version of ish on the disk ends by itself. Leave the daemon that
    runs alone when nothing can start the next one: the config has a mistake, or the
    option ``daemon`` is ``never`` and no service is installed.
    """
    lock = bootstrap.build_daemon_lock()
    # The update replaces the files of ish. So load now what the end needs.
    manager = bootstrap.build_service_manager()
    starter, ran = None, False
    try:
        try:
            starts = bootstrap.build_starter(load_settings(projects=False))
            if starts.allowed or _has_service(manager):
                starter = starts
                # Another ish update can hold the lock too, and start a daemon again
                # that then finds the lock held here. So count it as a daemon.
                ran = not lock.take()
                for _daemon in range(TRIES):
                    if lock.take():
                        break
                    end_daemon(StopReason.UPDATE)
                if not lock.take():
                    raise CannotStop(HELD)
                # A daemon that a signal killed leaves its record.
                bootstrap.forget_daemon(lock)
        except FAILURES as exc:
            _say(f"The update goes on with the ish daemon as it is. {reason_of(exc)}")
        yield
    finally:
        # An interrupt can come while the daemon still ends.
        ended = ran and lock.take(END_SECONDS)
        lock.free()
        if starter is not None:
            _start_again(manager, starter, ended)


def _start_again(manager: ServiceManager, starter: Starter, ended: bool) -> None:
    """Start the service, or else a daemon in place of one that *ended*.

    A service can be stopped now, also when no daemon ran before the update. systemd
    can start one during the update. It finds the lock held and ends, and systemd
    starts it no more.
    """
    try:
        if not _by_service(manager):
            if not ended:
                return
            starter.start()
    except NoDaemon as exc:
        _say(reason_of(exc))
        return
    print(
        "Asked for a start of the ish daemon. In a few seconds, run: ish daemon status"
    )


def _has_service(manager: ServiceManager) -> bool:
    """Return whether the service is installed, and False when nobody can say."""
    try:
        return manager.state().installed
    except ServiceError as exc:
        # Such as in a cron job, or on a system with no manager.
        log.info("Cannot read the state of the ish service: %s", exc)
        return False


def _by_service(manager: ServiceManager) -> bool:
    """Return whether the service manager took the request for a start."""
    if not _has_service(manager):
        return False
    try:
        # A start does nothing while the old process still ends.
        manager.restart()
    except ServiceError as exc:
        log.info("The service does not start the ish daemon: %s", exc)
        return False
    return True


def _say(text: str) -> None:
    print(plain_line(f"ish update: {text}"), file=sys.stderr)

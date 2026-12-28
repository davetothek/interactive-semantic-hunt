"""Verify what each channel and each doorway keeps of the contract of the port.

Each case runs over a Unix socket and over a pipe. On Linux and macOS the class of
the pipe runs over a Unix socket too, because the library takes the family from the
name. The pipe of Windows itself runs on Windows alone.
"""

import os
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import ModuleType

import pytest

from ish.adapters.channel import pipe, unix
from ish.adapters.channel._daemon_lock import DaemonLock
from ish.application.ports.channel import (
    MAX_LINE_FROM_DAEMON,
    MAX_LINE_TO_DAEMON,
    Channel,
    ChannelClosed,
    Doorway,
    DoorwayTaken,
    LineTooLong,
    Unreachable,
)
from tests.unit.adapters.channel.conftest import SOON, in_a_thread

# Enough lines of enough characters that the two threads meet in one of them.
LINES, LONG = 20, 300_000

no_unlink = pytest.mark.skipif(
    os.name != "posix", reason="Windows deletes no file that is open"
)


@dataclass(frozen=True)
class Kind:
    """One adapter of the port. *waits* names its wait for a peer in *module*."""

    module: ModuleType
    waits: str
    open: Callable[[DaemonLock], Doorway]
    connect: Callable[[Doorway], Channel]
    nobody: Callable[[], Channel]


@pytest.fixture(
    params=[
        pytest.param(
            "unix",
            marks=pytest.mark.skipif(
                os.name != "posix", reason="Windows has no Unix sockets for ish"
            ),
        ),
        "pipe",
    ]
)
def kind(request, short_dir, pipe_names) -> Kind:
    if request.param == "unix":
        path = short_dir / "run" / "daemon-0123456789ab.sock"
        return Kind(
            unix,
            "_wait",
            lambda lock: unix.open_doorway(path, lock),
            lambda doorway: unix.connect(Path(doorway.address)),
            lambda: unix.connect(path),
        )
    return Kind(
        pipe,
        "wait",
        pipe.open_doorway,
        lambda doorway: pipe.connect(doorway.address, doorway.key),
        lambda: pipe.connect(pipe.pipe_name(), "0" * 64),
    )


@pytest.fixture()
def doorway(kind, lock) -> Iterator[Doorway]:
    opened = kind.open(lock)
    yield opened
    opened.close()


@pytest.fixture()
def pair(kind, doorway) -> Iterator[tuple[Channel, Channel]]:
    """A program and the daemon, each with its end of one channel."""
    program = kind.connect(doorway)
    daemon = doorway.accept()
    yield program, daemon
    program.close()
    daemon.close()


@pytest.fixture()
def waits(kind, monkeypatch) -> threading.Event:
    """An event that says that a thread starts to wait for a peer."""
    started = threading.Event()
    real = getattr(kind.module, kind.waits)

    def wait(*args) -> object:
        started.set()
        return real(*args)

    monkeypatch.setattr(kind.module, kind.waits, wait)
    return started


class TestALine:
    def test_it_goes_both_ways(self, pair) -> None:
        program, daemon = pair
        assert isinstance(program, Channel)
        program.send('{"id": 1}')
        program.send("blåbær 🚀")
        assert daemon.receive(SOON) == '{"id": 1}'
        assert daemon.receive(SOON) == "blåbær 🚀"
        daemon.send("")
        assert program.receive(None) == ""

    def test_no_line_in_time_is_none(self, pair) -> None:
        program, _ = pair
        assert program.receive(0) is None

    def test_each_side_has_its_own_limit(self, pair) -> None:
        """A line of the daemon can be longer than a line of a program."""
        program, daemon = pair
        long = "x" * (MAX_LINE_TO_DAEMON + 1)
        assert len(long) < MAX_LINE_FROM_DAEMON
        sent = in_a_thread(lambda: daemon.send(long))
        assert program.receive(SOON) == long
        assert sent() is None
        sent = in_a_thread(lambda: program.send(long))
        with pytest.raises(LineTooLong) as said:
            daemon.receive(SOON)
        assert said.value.most == MAX_LINE_TO_DAEMON
        daemon.close()
        sent()

    def test_two_threads_that_send_do_not_mix_their_lines(self, pair) -> None:
        """The replies and the states of a daemon come from two threads."""
        program, daemon = pair
        together = threading.Barrier(2)

        def send(letter: str) -> None:
            together.wait(SOON)
            for _again in range(LINES):
                daemon.send(letter * LONG)

        sent = [in_a_thread(partial(send, letter)) for letter in "ab"]
        got = [program.receive(SOON) for _line in range(2 * LINES)]
        assert sorted(got) == ["a" * LONG] * LINES + ["b" * LONG] * LINES
        assert [each() for each in sent] == [None, None]


class TestTheEndOfAChannel:
    def test_what_the_peer_sent_before_it_arrives(self, pair) -> None:
        program, daemon = pair
        daemon.send("stopping")
        daemon.close()
        assert program.receive(SOON) == "stopping"
        with pytest.raises(ChannelClosed):
            program.receive(SOON)
        with pytest.raises(ChannelClosed):
            program.send("status")

    def test_a_peer_that_goes_with_a_line_unread_is_an_end(self, pair) -> None:
        """The system can report that as a reset and not as an end."""
        program, daemon = pair
        program.send("status")
        daemon.close()
        with pytest.raises(ChannelClosed):
            program.receive(SOON)

    def test_a_close_wakes_the_thread_that_receives(self, pair, waits) -> None:
        program, _ = pair
        received = in_a_thread(lambda: program.receive(None))
        assert waits.wait(SOON)
        program.close()
        assert isinstance(received(), ChannelClosed)

    def test_a_line_that_came_before_the_close_is_not_given_after_it(
        self, pair
    ) -> None:
        """A thread of the daemon would take a call from a closed channel."""
        program, daemon = pair
        program.send("one")
        program.send("two")
        assert daemon.receive(SOON) == "one"
        daemon.close()
        with pytest.raises(ChannelClosed):
            daemon.receive(SOON)

    def test_a_closed_channel_stays_closed(self, pair) -> None:
        program, _ = pair
        program.close()
        program.close()
        with pytest.raises(ChannelClosed):
            program.receive(0)
        with pytest.raises(ChannelClosed):
            program.send("status")


class TestADoorway:
    def test_nobody_answers_where_none_is(self, kind) -> None:
        with pytest.raises(Unreachable) as said:
            kind.nobody()
        assert said.value.kind == "absent"

    def test_a_second_daemon_leaves_the_doorway_of_the_first(
        self, kind, doorway, lock, monkeypatch
    ) -> None:
        assert isinstance(doorway, Doorway)
        monkeypatch.setattr(kind.module, "TAKE_SECONDS", 0.0)
        with pytest.raises(DoorwayTaken) as said:
            kind.open(DaemonLock(lock.path))
        assert said.value.path == lock.path
        assert doorway.intact()
        kind.connect(doorway).close()

    def test_a_daemon_that_starts_waits_for_a_program_that_tests_the_lock(
        self, kind, lock
    ) -> None:
        now = [0.0]
        program = DaemonLock(lock.path)
        assert program.take()

        def pause(_seconds: float) -> None:
            now[0] += 0.9
            program.free()

        starting = DaemonLock(lock.path, clock=lambda: now[0], pause=pause)
        doorway = kind.open(starting)
        assert now[0] == 0.9
        kind.connect(doorway).close()
        doorway.close()
        starting.free()

    def test_a_lost_lock_is_a_lost_doorway(self, doorway, lock) -> None:
        """The record of the next daemon is the one that counts then."""
        assert doorway.intact()
        lock.free()
        assert not doorway.intact()

    @no_unlink
    def test_a_daemon_whose_lock_file_is_gone_gives_way_to_the_next(
        self, kind, doorway, lock, monkeypatch
    ) -> None:
        """Each of the two would take the doorway back without end."""
        monkeypatch.setattr(kind.module, "TAKE_SECONDS", 0.0)
        lock.path.unlink()
        second = DaemonLock(lock.path)
        next_one = kind.open(second)
        assert not doorway.intact()
        with pytest.raises(DoorwayTaken):
            kind.open(lock)
        assert next_one.intact()
        kind.connect(next_one).close()
        next_one.close()
        second.free()

    def test_a_close_ends_the_wait_for_a_program(self, kind, doorway) -> None:
        accepted = in_a_thread(doorway.accept)
        doorway.close()
        doorway.close()
        assert isinstance(accepted(), ChannelClosed)
        assert not doorway.intact()
        with pytest.raises(ChannelClosed):
            doorway.accept()
        with pytest.raises(Unreachable) as said:
            kind.connect(doorway)
        assert said.value.kind == "absent"

    def test_the_close_leaves_each_channel_open(self, pair, doorway) -> None:
        """The daemon opens another doorway while its programs go on."""
        program, daemon = pair
        doorway.close()
        program.send("status")
        assert daemon.receive(SOON) == "status"

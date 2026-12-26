"""Verify the channel between a program and the daemon over a Unix socket."""

import errno
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

if sys.platform == "win32":
    pytest.skip("Windows has no Unix sockets for ish", allow_module_level=True)

from ish.adapters.channel import unix
from ish.adapters.channel._daemon_lock import DaemonLock
from ish.adapters.channel.unix import UnixChannel, UnixDoorway, connect, open_doorway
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
from ish.interfaces.signals import terminated_as_interrupt

# How long a test waits for a thread that must end.
SOON = 30


@pytest.fixture()
def path(short_dir) -> Path:
    return short_dir / "run" / "daemon-0123456789ab.sock"


@pytest.fixture()
def lock(short_dir) -> Iterator[DaemonLock]:
    held = DaemonLock(short_dir / "daemon.lock")
    yield held
    held.free()


@pytest.fixture()
def doorway(path, lock) -> Iterator[UnixDoorway]:
    opened = open_doorway(path, lock)
    yield opened
    opened.close()


@pytest.fixture()
def pair(path, doorway) -> Iterator[tuple[UnixChannel, UnixChannel]]:
    """A program and the daemon, each with its end of one channel."""
    program = connect(path)
    daemon = doorway.accept()
    yield program, daemon
    program.close()
    daemon.close()


def _on_a_thread(call: Callable[[], object]) -> Callable[[], object]:
    """Run *call* on a thread. Return a function that waits for its answer.

    An error of the call is its answer.
    """
    answers: list[object] = []

    def run() -> None:
        try:
            answers.append(call())
        except Exception as exc:
            answers.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def answer() -> object:
        thread.join(SOON)
        assert not thread.is_alive()
        return answers[0]

    return answer


class Waits:
    """Tell when a thread starts to wait in ``poll()``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started = threading.Event()
        real = unix._wait

        def wait(*args) -> bool:
            self.started.set()
            return real(*args)

        monkeypatch.setattr(unix, "_wait", wait)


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

    def test_a_part_of_a_line_waits_for_its_rest(self) -> None:
        raw, end = socket.socketpair()
        with raw:
            channel = UnixChannel(end, 100)
            raw.sendall(b"one\ntw")
            assert channel.receive(0) == "one"
            assert channel.receive(0) is None
            raw.sendall(b"o\n")
            assert channel.receive(0) == "two"
            channel.close()

    def test_a_peer_that_sends_byte_for_byte_does_not_move_the_end(self) -> None:
        raw, end = socket.socketpair()
        now = [0.0]

        def clock() -> float:
            now[0] += 1.0
            raw.send(b"x")
            return now[0]

        with raw:
            channel = UnixChannel(end, 100, clock=clock)
            assert channel.receive(3.0) is None
            assert now[0] == 5.0
            channel.close()

    def test_a_byte_that_is_not_utf_8_ends_no_channel(self) -> None:
        raw, end = socket.socketpair()
        with raw:
            channel = UnixChannel(end, 100)
            raw.sendall(b"a\xff\nb\n")
            assert channel.receive(0) == "a�"
            assert channel.receive(0) == "b"
            channel.close()

    def test_a_socket_that_is_not_ready_after_all_ends_no_channel(
        self, monkeypatch
    ) -> None:
        raw, end = socket.socketpair()
        ready = iter([True, False])
        monkeypatch.setattr(unix, "_wait", lambda *_args: next(ready))
        with raw:
            channel = UnixChannel(end, 100)
            assert channel.receive(1.0) is None
            channel.close()


class TestTheLimitOfALine:
    def test_the_longest_line_arrives_whole(self) -> None:
        raw, end = socket.socketpair()
        with raw:
            channel = UnixChannel(end, 10)
            raw.sendall(b"x" * 10 + b"\n")
            assert channel.receive(0) == "x" * 10
            channel.close()

    @pytest.mark.parametrize("line", [b"x" * 11, b"x" * 11 + b"\nnext\n"])
    def test_a_longer_one_ends_the_reads_and_not_the_sends(self, line) -> None:
        """The daemon says why it closes the channel."""
        raw, end = socket.socketpair()
        with raw:
            channel = UnixChannel(end, 10)
            raw.sendall(line)
            for _ in range(2):
                with pytest.raises(LineTooLong) as said:
                    channel.receive(0)
                assert said.value.most == 10
            channel.send("too long")
            channel.close()
            assert raw.recv(100) == b"too long\n"

    def test_each_side_has_its_own(self, pair) -> None:
        """A line of the daemon can be longer than a line of a program."""
        program, daemon = pair
        long = "x" * (MAX_LINE_TO_DAEMON + 1)
        assert len(long) < MAX_LINE_FROM_DAEMON
        sent = _on_a_thread(lambda: daemon.send(long))
        assert program.receive(SOON) == long
        assert sent() is None
        sent = _on_a_thread(lambda: program.send(long))
        with pytest.raises(LineTooLong) as said:
            daemon.receive(SOON)
        assert said.value.most == MAX_LINE_TO_DAEMON
        daemon.close()
        sent()


class TestAPeerThatDoesNotRead:
    LINE = "x" * 8 * 1024 * 1024

    def test_the_channel_ends_when_the_time_is_over(self) -> None:
        raw, end = socket.socketpair()
        with raw:
            channel = UnixChannel(end, 100, send_seconds=0)
            with pytest.raises(ChannelClosed):
                channel.send(self.LINE)
            # The peer holds a part of a line. No other line follows it.
            with pytest.raises(ChannelClosed):
                channel.send("next")
            with pytest.raises(ChannelClosed):
                channel.receive(0)
            channel.close()

    def test_a_peer_that_reads_too_slowly_does_not_move_the_end(self) -> None:
        raw, end = socket.socketpair()
        now = [0.0]

        def clock() -> float:
            now[0] += 2.0
            raw.setblocking(False)
            try:
                while raw.recv(1024 * 1024):
                    pass
            except BlockingIOError:
                return now[0]
            raise AssertionError("the channel ended too early")

        with raw:
            channel = UnixChannel(end, 100, clock=clock)
            with pytest.raises(ChannelClosed):
                channel.send(self.LINE)
            assert now[0] == 8.0
            channel.close()

    def test_a_socket_with_no_room_after_all_gets_another_look(
        self, monkeypatch
    ) -> None:
        raw, end = socket.socketpair()
        looks = iter([True, True, True, False])
        monkeypatch.setattr(unix, "_wait", lambda *_args: next(looks))
        with raw:
            channel = UnixChannel(end, 100)
            with pytest.raises(ChannelClosed):
                channel.send(self.LINE)
            assert next(looks, None) is None
            channel.close()

    def test_the_other_direction_goes_on(self, monkeypatch) -> None:
        """A thread of the daemon reads the next call while a line waits."""
        raw, end = socket.socketpair()
        waits = Waits(monkeypatch)
        with raw:
            channel = UnixChannel(end, 100, send_seconds=SOON)
            sent = _on_a_thread(lambda: channel.send(self.LINE))
            assert waits.started.wait(SOON)
            raw.sendall(b"call\n")
            assert channel.receive(SOON) == "call"
            channel.close()
            assert isinstance(sent(), ChannelClosed)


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

    def test_a_close_wakes_the_thread_that_receives(self, pair, monkeypatch) -> None:
        program, _ = pair
        waits = Waits(monkeypatch)
        received = _on_a_thread(lambda: program.receive(None))
        assert waits.started.wait(SOON)
        program.close()
        assert isinstance(received(), ChannelClosed)

    @pytest.mark.parametrize("call", ["receive", "send"])
    def test_the_socket_stays_open_while_a_thread_waits_on_it(
        self, monkeypatch, call
    ) -> None:
        """The system gives the number of a closed socket to the next file."""
        order: list[str] = []
        waiting, leave = threading.Event(), threading.Event()

        class Recorded(socket.socket):
            def close(self) -> None:
                order.append("the socket closes")
                super().close()

        class Gate:
            """A lock that lets the waiting thread go when ``close()`` asks for it."""

            def __init__(self) -> None:
                self.real = threading.Lock()

            def __enter__(self) -> None:
                if waiting.is_set():
                    leave.set()
                self.real.acquire()

            def __exit__(self, *_error: object) -> None:
                self.real.release()

        def wait(*_args: object) -> bool:
            waiting.set()
            assert leave.wait(SOON)
            order.append("the thread leaves")
            return True

        monkeypatch.setattr(unix, "_wait", wait)
        raw, end = socket.socketpair()
        with raw:
            channel = UnixChannel(Recorded(fileno=end.detach()), 100)
            gate = "_receiving" if call == "receive" else "_sending"
            monkeypatch.setattr(channel, gate, Gate())
            answer = _on_a_thread(
                lambda: channel.receive(None) if call == "receive" else channel.send("")
            )
            assert waiting.wait(SOON)
            channel.close()
            leave.set()
            assert isinstance(answer(), ChannelClosed)
        assert order == ["the thread leaves", "the socket closes"]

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


class TestWhoMayConnect:
    def test_the_user_alone_reaches_the_socket(self, path, doorway) -> None:
        assert isinstance(doorway, Doorway)
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_the_daemon_closes_its_own_directory_to_others(self, path, lock) -> None:
        """Another part of ish can make the directory first, open to others."""
        path.parent.mkdir()
        path.parent.chmod(0o755)
        open_doorway(path, lock).close()
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    @pytest.mark.parametrize("mode", [0o710, 0o701, 0o770])
    def test_a_program_uses_no_directory_that_others_can_enter(
        self, path, doorway, mode
    ) -> None:
        path.parent.chmod(mode)
        with pytest.raises(Unreachable) as said:
            connect(path)
        assert (said.value.kind, said.value.path) == ("shared", path.parent)

    def test_a_directory_that_stays_open_to_others_gets_no_doorway(
        self, path, lock, monkeypatch
    ) -> None:
        """A disk with no modes takes the change and keeps none."""
        path.parent.mkdir()
        path.parent.chmod(0o755)
        monkeypatch.setattr(Path, "chmod", lambda *_args: None)
        with pytest.raises(Unreachable) as said:
            open_doorway(path, lock)
        assert said.value.kind == "shared"
        assert not path.exists()

    def test_a_directory_of_another_user_is_refused_by_each_side(
        self, path, lock, monkeypatch
    ) -> None:
        path.parent.mkdir()
        path.parent.chmod(0o755)
        monkeypatch.setattr(os, "getuid", lambda: -7)
        for reach in (lambda: connect(path), lambda: open_doorway(path, lock)):
            with pytest.raises(Unreachable) as said:
                reach()
            assert (said.value.kind, said.value.path) == ("owner", path.parent)
        # The mode of a directory of another user stays as it is.
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755

    def test_a_link_is_no_directory_for_either_side(self, path, lock) -> None:
        real = path.parent.with_name("real")
        real.mkdir(mode=0o700)
        path.parent.symlink_to(real)
        for reach in (lambda: connect(path), lambda: open_doorway(path, lock)):
            with pytest.raises(Unreachable) as said:
                reach()
            assert (said.value.kind, said.value.path) == ("directory", path.parent)


class TestADoorwayThatNobodyAnswers:
    def test_no_directory(self, path) -> None:
        with pytest.raises(Unreachable) as said:
            connect(path)
        assert said.value.kind == "absent"
        assert not path.parent.exists()

    def test_no_socket_file(self, path) -> None:
        path.parent.mkdir(mode=0o700)
        with pytest.raises(Unreachable) as said:
            connect(path)
        assert (said.value.kind, said.value.path) == ("absent", path)

    def test_the_file_of_a_dead_daemon(self, path) -> None:
        _leave_a_socket(path)
        with pytest.raises(Unreachable) as said:
            connect(path)
        assert (said.value.kind, said.value.path) == ("absent", path)

    def test_a_daemon_that_accepts_nobody_does_not_hold_the_program(
        self, path, doorway
    ) -> None:
        """A blocking connect waits with no limit when the queue is full."""
        waiting = []
        try:
            with pytest.raises(Unreachable):
                for _ in range(10 * unix.BACKLOG):
                    waiting.append(connect(path))
        finally:
            for channel in waiting:
                channel.close()
        assert waiting


def _leave_a_socket(path: Path) -> None:
    """Let another process bind *path* and die with its socket file in place."""
    code = "import socket, sys; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])"
    path.parent.mkdir(mode=0o700)
    subprocess.run([sys.executable, "-c", code, str(path)], check=True)
    assert path.is_socket()


class TestOpenADoorway:
    def test_the_file_of_a_dead_daemon_is_replaced(self, path, lock) -> None:
        _leave_a_socket(path)
        doorway = open_doorway(path, lock)
        connect(path).close()
        doorway.close()

    def test_a_second_daemon_leaves_the_doorway_of_the_first(
        self, path, doorway, lock, monkeypatch
    ) -> None:
        monkeypatch.setattr(unix, "TAKE_SECONDS", 0.0)
        with pytest.raises(DoorwayTaken) as said:
            open_doorway(path, DaemonLock(lock.path))
        assert said.value.path == lock.path
        assert doorway.intact()
        connect(path).close()

    def test_a_daemon_that_starts_waits_for_a_program_that_tests_the_lock(
        self, path, lock
    ) -> None:
        now = [0.0]
        program = DaemonLock(lock.path)
        assert program.take()

        def pause(_seconds: float) -> None:
            now[0] += 0.9
            program.free()

        starting = DaemonLock(lock.path, clock=lambda: now[0], pause=pause)
        doorway = open_doorway(path, starting)
        assert now[0] == 0.9
        connect(path).close()
        doorway.close()
        starting.free()

    def test_a_daemon_whose_lock_file_is_gone_leaves_the_doorway_of_the_next(
        self, path, doorway, lock, monkeypatch
    ) -> None:
        """Each of the two would take the doorway back without end."""
        monkeypatch.setattr(unix, "TAKE_SECONDS", 0.0)
        lock.path.unlink()
        second = DaemonLock(lock.path)
        next_one = open_doorway(path, second)
        assert not doorway.intact()
        with pytest.raises(DoorwayTaken):
            open_doorway(path, lock)
        assert next_one.intact()
        next_one.close()
        second.free()

    @pytest.mark.parametrize("length", [108, 300])
    def test_a_path_that_is_too_long_says_so(self, path, lock, length) -> None:
        path.parent.mkdir(mode=0o700)
        long = path.parent / ("x" * (length - len(str(path.parent)) - 1))
        assert len(str(long)) == length
        for reach in (lambda: connect(long), lambda: open_doorway(long, lock)):
            with pytest.raises(Unreachable) as said:
                reach()
            assert (said.value.kind, said.value.path) == ("long", long)

    @pytest.mark.parametrize(
        ("number", "kind"),
        [
            (errno.EPERM, "denied"),
            (errno.EAFNOSUPPORT, "denied"),
            (errno.EMFILE, "failed"),
        ],
    )
    def test_a_sandbox_that_gives_no_socket(
        self, path, lock, monkeypatch, number, kind
    ) -> None:
        path.parent.mkdir(mode=0o700)

        def refused(*_args: object) -> None:
            raise OSError(number, "refused")

        monkeypatch.setattr(socket, "socket", refused)
        for reach in (lambda: connect(path), lambda: open_doorway(path, lock)):
            with pytest.raises(Unreachable) as said:
                reach()
            assert (said.value.kind, said.value.path) == (kind, path)
            assert isinstance(said.value.__cause__, OSError)

    def test_a_directory_that_nobody_can_make(self, path, lock) -> None:
        path.parent.write_text("a file in the way")
        below = path.parent / "run" / path.name
        with pytest.raises(Unreachable) as said:
            open_doorway(below, lock)
        assert (said.value.kind, said.value.path) == ("failed", below.parent)


class TestALockFileThatGoesWhileADoorwayOpens:
    """A person can delete the data directory at any moment of a start."""

    @pytest.fixture()
    def at_the_bind(self, monkeypatch) -> Callable[[Callable[[], object]], None]:
        """Return a function that sets what happens after the next bind."""
        real = Path.chmod
        next_ones: list[Callable[[], object]] = []

        def chmod(file: Path, mode: int) -> None:
            if file.is_socket() and next_ones:
                next_ones.pop()()
            real(file, mode)

        monkeypatch.setattr(Path, "chmod", chmod)
        return next_ones.append

    def test_the_older_daemon_does_not_take_the_file_of_the_next_for_its_own(
        self, path, lock, monkeypatch, at_the_bind
    ) -> None:
        monkeypatch.setattr(unix, "TAKE_SECONDS", 0.0)
        second = DaemonLock(lock.path)
        opened: list[UnixDoorway] = []

        def start_the_next() -> None:
            lock.path.unlink()
            opened.append(open_doorway(path, second))

        at_the_bind(start_the_next)
        with pytest.raises(DoorwayTaken):
            open_doorway(path, lock)
        (doorway,) = opened
        assert doorway.intact()
        _reach(path, doorway)
        doorway.close()
        second.free()

    def test_the_next_daemon_learns_that_the_older_one_replaced_its_file(
        self, path, lock, monkeypatch
    ) -> None:
        """The older daemon looked at its lock just before the file went."""
        assert lock.take()
        lock.path.unlink()
        second = DaemonLock(lock.path)
        doorway = open_doorway(path, second)
        takes = iter([True, False])
        monkeypatch.setattr(lock, "take", lambda _seconds: next(takes))
        with pytest.raises(DoorwayTaken):
            open_doorway(path, lock)
        assert not doorway.intact()
        again = open_doorway(path, second)
        doorway.close()
        assert again.intact()
        _reach(path, again)
        again.close()
        second.free()

    def test_the_next_daemon_does_not_take_the_file_of_the_older_for_its_own(
        self, path, lock, monkeypatch, at_the_bind
    ) -> None:
        """No program would reach a daemon that finds its doorway intact."""
        assert lock.take()
        lock.path.unlink()
        # The older daemon took its lock before the delete, and goes on after it.
        takes = iter([True, False])
        monkeypatch.setattr(lock, "take", lambda _seconds: next(takes))
        said: list[object] = []

        def let_the_older_go_on() -> None:
            with pytest.raises(DoorwayTaken) as taken:
                open_doorway(path, lock)
            said.append(taken.value)

        at_the_bind(let_the_older_go_on)
        second = DaemonLock(lock.path)
        doorway = open_doorway(path, second)
        assert len(said) == 1
        assert doorway.intact()
        _reach(path, doorway)
        doorway.close()
        second.free()

    def test_the_daemon_locks_the_next_file_when_no_other_one_did(
        self, path, lock, at_the_bind
    ) -> None:
        at_the_bind(lock.path.unlink)
        doorway = open_doorway(path, lock)
        assert DaemonLock(lock.path).taken()
        assert doorway.intact()
        _reach(path, doorway)
        doorway.close()
        assert list(path.parent.iterdir()) == []

    def test_a_daemon_that_loses_each_lock_gives_up_in_time(
        self, path, lock, at_the_bind
    ) -> None:
        now = [0.0]

        def lose() -> None:
            lock.path.unlink()
            now[0] += 0.4
            at_the_bind(lose)

        at_the_bind(lose)
        with pytest.raises(DoorwayTaken):
            open_doorway(path, lock, clock=lambda: now[0])
        assert now[0] == pytest.approx(1.2)


def _reach(path: Path, doorway: UnixDoorway) -> None:
    """Make sure that a program at *path* reaches *doorway*."""
    program = connect(path)
    accepted = _on_a_thread(doorway.accept)()
    assert isinstance(accepted, UnixChannel)
    program.send("status")
    assert accepted.receive(SOON) == "status"
    program.close()
    accepted.close()


class TestTheEndOnASignal:
    """The daemon stops on SIGTERM as on an interrupt, and then closes."""

    @pytest.mark.parametrize("call", ["accept", "receive", "send"])
    def test_a_close_after_the_interrupt_waits_for_nobody(
        self, pair, doorway, monkeypatch, call
    ) -> None:
        program, _ = pair

        def interrupted(*_args: object) -> bool:
            signal.raise_signal(signal.SIGTERM)
            return False

        monkeypatch.setattr(unix, "_wait", interrupted)
        with terminated_as_interrupt(), pytest.raises(KeyboardInterrupt):
            if call == "accept":
                doorway.accept()
            elif call == "receive":
                program.receive(None)
            else:
                program.send("status")
        assert _on_a_thread(doorway.close)() is None
        assert _on_a_thread(program.close)() is None


class TestADoorway:
    def test_a_lost_lock_is_a_lost_doorway(self, path, doorway, lock) -> None:
        """The next daemon can listen at a path of its own."""
        lock.path.unlink()
        second = DaemonLock(lock.path)
        elsewhere = path.with_name("other.sock")
        other = open_doorway(elsewhere, second)
        assert path.is_socket()
        assert not doorway.intact()
        assert other.intact()
        other.close()
        second.free()

    def test_a_close_with_no_lock_deletes_nothing(self, path, doorway, lock) -> None:
        """The next daemon can move its file to the path at that moment."""
        lock.path.unlink()
        doorway.close()
        assert path.is_socket()

    def test_it_leaves_no_part_and_deletes_the_part_of_a_dead_daemon(
        self, path, lock
    ) -> None:
        left = path.with_name(f".{path.name}.1.part")
        _leave_a_socket(left)
        open_doorway(path, lock).close()
        assert list(path.parent.iterdir()) == []

    def test_it_knows_that_its_file_is_gone(self, path, doorway, lock) -> None:
        assert doorway.intact()
        path.unlink()
        assert not doorway.intact()
        with pytest.raises(Unreachable):
            connect(path)
        # The daemon still holds the lock, so it opens the next one at once.
        again = open_doorway(path, lock)
        assert again.intact()
        assert not doorway.intact()
        doorway.close()
        assert again.intact()
        connect(path).close()
        again.close()
        assert not path.exists()

    def test_the_close_wakes_the_thread_that_accepts(
        self, path, doorway, monkeypatch
    ) -> None:
        waits = Waits(monkeypatch)
        accepted = _on_a_thread(doorway.accept)
        assert waits.started.wait(SOON)
        doorway.close()
        doorway.close()
        assert isinstance(accepted(), ChannelClosed)
        assert not doorway.intact()
        assert not path.exists()
        with pytest.raises(ChannelClosed):
            doorway.accept()

    def test_the_close_leaves_each_channel_open(self, pair, doorway) -> None:
        """The daemon opens another doorway while its programs go on."""
        program, daemon = pair
        doorway.close()
        program.send("status")
        assert daemon.receive(SOON) == "status"

    def test_a_close_during_a_close_does_nothing(
        self, path, doorway, monkeypatch
    ) -> None:
        """A daemon can close from its stop and from a ``finally`` at one time."""
        real = unix._file_at

        def look(at: Path) -> tuple[int, int] | None:
            monkeypatch.setattr(unix, "_file_at", real)
            doorway.close()
            return real(at)

        monkeypatch.setattr(unix, "_file_at", look)
        doorway.close()
        assert unix._file_at is real
        assert not path.exists()

    def test_an_error_of_the_accept_is_no_end(self, path, lock) -> None:
        class Listening:
            """A socket that gives one error of the system, then another."""

            errors = iter([ConnectionAbortedError(), OSError(errno.EMFILE, "full")])

            def __init__(self, real: socket.socket) -> None:
                self.real = real

            def accept(self) -> tuple[socket.socket, object]:
                for error in self.errors:
                    raise error
                return self.real.accept()

            def fileno(self) -> int:
                return self.real.fileno()

            def close(self) -> None:
                self.real.close()

        doorway = open_doorway(path, lock)
        waiting = connect(path)
        doorway._socket = Listening(doorway._socket)  # ty: ignore[invalid-assignment]
        with pytest.raises(Unreachable) as said:
            doorway.accept()
        assert (said.value.kind, said.value.path) == ("failed", path)
        # The program still waits, and the next call gives its channel.
        accepted = doorway.accept()
        waiting.send("status")
        assert accepted.receive(SOON) == "status"
        for each in (waiting, accepted, doorway):
            each.close()

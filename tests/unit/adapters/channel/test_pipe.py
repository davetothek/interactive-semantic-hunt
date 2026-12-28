"""Verify what only the channel over a pipe has: the key, and the threads.

``conftest.py`` gives a pipe the path of a socket on Linux and macOS, so each case
runs there too, with the same class. ``test_channels.py`` holds the shared cases.
"""

import errno
import os
import re
import threading
from collections.abc import Iterator
from multiprocessing import AuthenticationError
from multiprocessing.connection import (
    Client,
    Connection,
    Listener,
    Pipe,
    answer_challenge,
    deliver_challenge,
)

import pytest

from ish.adapters.channel import pipe
from ish.adapters.channel.pipe import (
    PipeChannel,
    PipeDoorway,
    connect,
    open_doorway,
)
from ish.application.ports.channel import (
    ChannelClosed,
    DaemonRecord,
    LineTooLong,
    Unreachable,
)
from tests.unit.adapters.channel.conftest import SOON, in_a_thread

pytestmark = pytest.mark.usefixtures("pipe_names")

WRONG = b"0" * 64


@pytest.fixture()
def doorway(lock, pipe_names) -> Iterator[PipeDoorway]:
    opened = open_doorway(lock)
    yield opened
    opened.close()


@pytest.fixture()
def ends() -> Iterator[tuple[Connection, Connection]]:
    """The two ends of one connection. The second one is for a channel."""
    raw, end = Pipe()
    yield raw, end
    raw.close()


def _is_at_its_end(raw: Connection) -> bool:
    """Wait for the end of *raw*, past each message that is still there."""
    try:
        while raw.poll(SOON):
            raw.recv_bytes()
    except (EOFError, OSError):
        return True
    return False


class Asked:
    """A program that took the question for its key, and did not answer yet."""

    def __init__(self, address: str) -> None:
        self.raw = Client(address)
        self.send_bytes = self.raw.send_bytes
        self._question = [self.raw.recv_bytes()]
        assert self._question[0].startswith(b"#CHALLENGE#")

    def recv_bytes(self, most: int) -> bytes:
        return self._question.pop() if self._question else self.raw.recv_bytes(most)

    def answers(self, key: str) -> None:
        for step in (answer_challenge, deliver_challenge):
            step(self, key.encode())  # ty: ignore[invalid-argument-type]


def _join(name: str) -> None:
    """Wait for the end of each thread with *name*."""
    for thread in threading.enumerate():
        if thread.name == name:
            thread.join(SOON)
            assert not thread.is_alive()


class TestTheKey:
    def test_each_start_makes_a_name_and_a_key_of_its_own(self, lock) -> None:
        keys, names = set(), set()
        for _start in range(2):
            doorway = open_doorway(lock)
            keys.add(doorway.key)
            names.add(doorway.address)
            doorway.close()
        assert len(keys) == len(names) == 2
        assert all(re.fullmatch("[0-9a-f]{64}", key) for key in keys)

    def test_windows_keeps_the_name_in_its_place_for_pipes(self, monkeypatch) -> None:
        monkeypatch.undo()
        names = {pipe.pipe_name() for _start in range(2)}
        assert len(names) == 2
        for name in names:
            assert re.fullmatch(r"\\\\\.\\pipe\\ish-[0-9a-f]{32}", name)

    def test_a_program_with_another_key_is_refused(self, doorway) -> None:
        with pytest.raises(Unreachable) as said:
            connect(doorway.address, WRONG.decode())
        assert said.value.kind == "absent"
        assert doorway.key not in repr(said.value)
        raw = Client(doorway.address)
        with pytest.raises(AuthenticationError):
            answer_challenge(raw, WRONG)
        assert _is_at_its_end(raw)
        raw.close()
        # The doorway gives the next one that has the key, and none of these.
        program = connect(doorway.address, doorway.key)
        accepted = doorway.accept()
        program.send("status")
        assert accepted.receive(SOON) == "status"
        program.close()
        accepted.close()

    def test_a_daemon_that_has_another_key_is_refused(self, doorway) -> None:
        """Its pipe can have the name of a daemon that ended."""
        with Listener(pipe.pipe_name()) as listener:

            def answer() -> bool:
                """Take each answer, as a program without the key can do."""
                taken = listener.accept()
                taken.send_bytes(b"#CHALLENGE#{sha256}" + b"x" * 40)
                taken.recv_bytes()
                taken.send_bytes(b"#WELCOME#")
                assert taken.recv_bytes().startswith(b"#CHALLENGE#")
                taken.send_bytes(b"{sha256}" + b"x" * 32)
                assert taken.recv_bytes() == b"#FAILURE#"
                return _is_at_its_end(taken)

            answered = in_a_thread(answer)
            with pytest.raises(Unreachable) as said:
                connect(str(listener.address), doorway.key)
            assert said.value.kind == "absent"
            assert answered() is True

    def test_no_text_of_a_record_shows_it(self, doorway, tmp_path) -> None:
        record = DaemonRecord(
            doorway.address, 1, "1", "/", tmp_path, 1.0, "person", key=doorway.key
        )
        assert doorway.key not in f"{record!r} {record} {doorway!r}"


class TestAPeerThatSaysNothing:
    def test_it_holds_no_other_program(self, doorway) -> None:
        # The daemon waits for its answer now.
        silent = Asked(doorway.address)
        connect(doorway.address, doorway.key).close()
        doorway.accept().close()
        silent.raw.close()

    def test_the_daemon_leaves_it_when_the_time_is_over(
        self, doorway, monkeypatch
    ) -> None:
        monkeypatch.setattr(pipe, "PROOF_SECONDS", 0.0)
        silent = Client(doorway.address)
        assert _is_at_its_end(silent)
        silent.close()

    def test_a_program_leaves_a_daemon_that_says_nothing(self, monkeypatch) -> None:
        monkeypatch.setattr(pipe, "PROOF_SECONDS", 0.0)
        with Listener(pipe.pipe_name()) as listener:
            accepted = in_a_thread(listener.accept)
            with pytest.raises(Unreachable) as said:
                connect(str(listener.address), WRONG.decode())
            assert said.value.kind == "absent"
            silent = accepted()
            assert not isinstance(silent, Exception)
            silent.close()

    def test_only_so_many_prove_their_key_at_a_time(self, lock, monkeypatch) -> None:
        monkeypatch.setattr(pipe, "MAX_PROOFS", 1)
        doorway = open_doorway(lock)
        first = Asked(doorway.address)
        second = Client(doorway.address)
        assert _is_at_its_end(second)
        first.answers(doorway.key)
        doorway.accept().close()
        # The place is free again.
        connect(doorway.address, doorway.key).close()
        for each in (first.raw, second, doorway):
            each.close()


class TestALine:
    def test_the_longest_one_arrives_whole(self, ends) -> None:
        raw, end = ends
        channel = PipeChannel(end, 10)
        raw.send_bytes(b"x" * 10)
        assert channel.receive(SOON) == "x" * 10
        channel.close()

    def test_a_longer_one_ends_the_reads_and_not_the_sends(self, ends) -> None:
        """The daemon says why it closes the channel."""
        raw, end = ends
        channel = PipeChannel(end, 10)
        raw.send_bytes(b"x" * 11)
        raw.send_bytes(b"next")
        for _again in range(2):
            with pytest.raises(LineTooLong) as said:
                channel.receive(SOON)
            assert said.value.most == 10
        channel.send("too long")
        assert raw.recv_bytes() == b"too long"
        channel.close()

    def test_a_byte_that_is_not_utf_8_ends_no_channel(self, ends) -> None:
        raw, end = ends
        channel = PipeChannel(end, 10)
        raw.send_bytes(b"a\xff")
        raw.send_bytes(b"b")
        assert channel.receive(SOON) == "a�"
        assert channel.receive(SOON) == "b"
        channel.close()

    def test_no_line_makes_an_object(self, ends) -> None:
        """A pickle of the peer would run its code here."""
        ran: list[object] = []
        raw, end = ends
        channel = PipeChannel(end, 1000)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("pickle.loads", ran.append)
            raw.send({"id": 1})
            assert isinstance(channel.receive(SOON), str)
        assert ran == []
        channel.close()


class TestAPeerThatDoesNotRead:
    # More than any system keeps for a peer.
    LINE = "x" * 8 * 1024 * 1024

    def test_the_channel_ends_when_the_time_is_over(self, ends) -> None:
        raw, end = ends
        channel = PipeChannel(end, 100, send_seconds=0)
        with pytest.raises(ChannelClosed):
            channel.send(self.LINE)
        # No other line follows a part of one.
        with pytest.raises(ChannelClosed):
            channel.send("next")
        with pytest.raises(ChannelClosed):
            channel.receive(0)
        channel.close()
        # The write still uses the connection, so nobody closed it. It ends with
        # the peer, and closes the connection then.
        assert not end.closed
        raw.close()
        _join("ish-write")
        assert end.closed

    def test_a_peer_that_reads_late_gets_the_line_and_then_the_end(self, ends) -> None:
        raw, end = ends
        channel = PipeChannel(end, 100, send_seconds=0)
        with pytest.raises(ChannelClosed):
            channel.send(self.LINE)
        assert raw.recv_bytes() == self.LINE.encode()
        assert _is_at_its_end(raw)
        _join("ish-write")
        assert end.closed

    def test_the_other_direction_goes_on(self, ends) -> None:
        """A thread of the daemon reads the next call while a line waits."""
        raw, end = ends
        writes = threading.Event()
        real = end.send_bytes

        def send_bytes(data: bytes) -> None:
            writes.set()
            real(data)

        end.send_bytes = send_bytes  # ty: ignore[invalid-assignment]
        channel = PipeChannel(end, 100, send_seconds=SOON)
        sent = in_a_thread(lambda: channel.send(self.LINE))
        assert writes.wait(SOON)
        raw.send_bytes(b"call")
        assert channel.receive(SOON) == "call"
        channel.close()
        assert isinstance(sent(), ChannelClosed)
        raw.close()
        _join("ish-write")

    def test_other_programs_get_their_answers(self, doorway) -> None:
        slow = connect(doorway.address, doorway.key)
        to_the_slow_one = doorway.accept()
        sent = in_a_thread(lambda: to_the_slow_one.send(self.LINE))
        other = connect(doorway.address, doorway.key)
        accepted = doorway.accept()
        accepted.send("answer")
        assert other.receive(SOON) == "answer"
        for each in (to_the_slow_one, slow, other, accepted):
            each.close()
        assert isinstance(sent(), ChannelClosed)
        _join("ish-write")


class TestAnInterrupt:
    """The daemon stops on SIGTERM as on an interrupt, and then closes."""

    def interrupted(self, *_args: object) -> bool:
        raise KeyboardInterrupt

    def test_a_close_after_the_read_waits_for_nobody(self, ends, monkeypatch) -> None:
        _raw, end = ends
        channel = PipeChannel(end, 100)
        monkeypatch.setattr(pipe, "wait", self.interrupted)
        with pytest.raises(KeyboardInterrupt):
            channel.receive(None)
        assert in_a_thread(channel.close)() is None
        assert end.closed

    def test_a_close_after_the_write_waits_for_nobody(self, ends, monkeypatch) -> None:
        raw, end = ends
        channel = PipeChannel(end, 100)
        monkeypatch.setattr(channel._state, "wait_for", self.interrupted)
        with pytest.raises(KeyboardInterrupt):
            channel.send("status")
        assert in_a_thread(channel.close)() is None
        assert raw.recv_bytes() == b"status"
        _join("ish-write")
        assert end.closed


class TestTheName:
    def test_one_that_is_taken_gives_another(self, doorway, lock, monkeypatch) -> None:
        free = pipe.pipe_name()
        names = iter([doorway.address, doorway.address, free])
        monkeypatch.setattr(pipe, "pipe_name", lambda: next(names))
        second = open_doorway(lock)
        assert second.address == free
        connect(free, second.key).close()
        second.close()

    def test_three_that_are_taken_open_no_doorway(
        self, doorway, lock, monkeypatch
    ) -> None:
        monkeypatch.setattr(pipe, "pipe_name", lambda: doorway.address)
        with pytest.raises(Unreachable) as said:
            open_doorway(lock)
        assert str(said.value.path) == doorway.address
        assert isinstance(said.value.__cause__, OSError)


class TestTheThreadsOfADoorway:
    def test_an_error_of_the_accept_is_no_end(self, lock, monkeypatch) -> None:
        monkeypatch.setattr(pipe, "REST_SECONDS", 0.0)

        class Listening:
            """A listener that gives one error of the system first."""

            def __init__(self, real: Listener) -> None:
                self.errors = iter([OSError(errno.EMFILE, "full")])
                self.address, self.real = real.address, real
                self.close = real.close

            def accept(self) -> Connection:
                for error in self.errors:
                    raise error
                return self.real.accept()

        assert lock.take()
        real = Listener(pipe.pipe_name())
        doorway = PipeDoorway(Listening(real), "00", lock)  # ty: ignore[invalid-argument-type]
        with pytest.raises(Unreachable) as said:
            doorway.accept()
        assert (said.value.kind, str(said.value.path)) == ("failed", doorway.address)
        program = connect(doorway.address, "00")
        doorway.accept().close()
        program.close()
        doorway.close()

    def test_a_system_with_no_thread_left_is_no_end(self, doorway, monkeypatch) -> None:
        monkeypatch.setattr(pipe, "REST_SECONDS", 0.0)
        begin = threading.Thread.start

        def start(thread: threading.Thread) -> None:
            if thread.name == "ish-proof":
                monkeypatch.setattr(threading.Thread, "start", begin)
                raise RuntimeError("can't start new thread")
            begin(thread)

        monkeypatch.setattr(threading.Thread, "start", start)
        with pytest.raises(Unreachable):
            connect(doorway.address, doorway.key)
        with pytest.raises(RuntimeError):
            doorway.accept()
        connect(doorway.address, doorway.key).close()
        doorway.accept().close()

    def test_a_program_that_proves_its_key_after_the_close_gets_the_end(
        self, doorway
    ) -> None:
        late = Asked(doorway.address)
        doorway.close()
        late.answers(doorway.key)
        assert _is_at_its_end(late.raw)
        late.raw.close()
        _join("ish-proof")

    def test_the_close_ends_its_thread(self, doorway) -> None:
        doorway.close()
        assert not doorway._thread.is_alive()
        with pytest.raises(OSError):
            Client(doorway.address)


@pytest.mark.skipif(os.name != "nt", reason="Only Windows has a named pipe")
def test_the_library_takes_a_named_pipe_for_the_real_name(doorway) -> None:
    assert doorway.address.startswith(pipe.NAME)
    assert type(doorway._listener._listener).__name__ == "PipeListener"

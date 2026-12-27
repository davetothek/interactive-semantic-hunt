"""Test the limits of a connection, the doorway, and the end of the daemon."""

import contextlib
import json
import os
import socket
import threading
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.channel import pipe
from ish.application.ports import daemon as messages
from ish.application.ports.channel import (
    MAX_LINE_TO_DAEMON,
    Channel,
    ChannelClosed,
    Doorway,
    DoorwayTaken,
    Unreachable,
)
from ish.application.ports.daemon import TreeState
from ish.interfaces.daemon import _threads, serving
from ish.interfaces.daemon.serving import Entrance, Serving
from tests.unit.interfaces.daemon.talking import RECORD, SOON, Held, Talking

# A path of Windows is absolute only with a drive.
ONE = Path("/p/one").absolute()
SECRET = "hunter2"

posix = pytest.mark.skipif(
    os.name != "posix", reason="Windows has a pipe, with no file and no socket"
)


class TestTheLimits:
    def test_a_program_that_sends_no_handshake_is_closed(
        self, talking: Talking, monkeypatch
    ) -> None:
        monkeypatch.setattr(serving, "HANDSHAKE_SECONDS", 0.0)
        assert talking.stranger().rest() == []

    @pytest.mark.parametrize(
        "line",
        [
            '{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}',
            '{"jsonrpc": "2.0", "method": "notifications/initialized"}',
            SECRET,
        ],
    )
    def test_another_first_message_gets_one_error(
        self, talking: Talking, line: str
    ) -> None:
        program = talking.stranger()
        program.channel.send(line)
        (error,) = program.rest()
        assert error["error"]["message"] == "The first message must be initialize."
        assert error["id"] is None

    def test_a_long_line_gets_one_error(self, talking: Talking) -> None:
        program = talking.program()
        # The daemon reads no more of it, so on a pipe the write can fail.
        with contextlib.suppress(ChannelClosed):
            program.channel.send("x" * (MAX_LINE_TO_DAEMON + 1))
        (error,) = program.rest()
        text = f"A message holds at most {MAX_LINE_TO_DAEMON} bytes."
        assert error["error"]["message"] == text

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param("[" * 60000, id="deep"),
            pytest.param('{"id": ' + "1" * 5000 + "}", id="digits"),
        ],
    )
    def test_a_line_that_breaks_the_reader_gets_an_error(
        self, talking: Talking, line: str
    ) -> None:
        program = talking.program()
        program.channel.send(line)
        assert "error" in program.next()
        assert program.call("status")["trees"] == []

    def test_a_notification_gets_no_reply(self, talking: Talking) -> None:
        program = talking.program()
        program.channel.send(
            '{"jsonrpc": "2.0", "method": "notifications/initialized"}'
        )
        assert program.call("status")["trees"] == []

    def test_one_program_too_many_hears_that_the_daemon_is_full(
        self, talking: Talking, monkeypatch
    ) -> None:
        gone = threading.Event()
        drop = talking.serving._drop

        def dropped(connection) -> None:
            drop(connection)
            gone.set()

        monkeypatch.setattr(talking.serving, "_drop", dropped)
        programs = [talking.program() for _one in range(serving.MAX_CONNECTIONS)]
        (error,) = talking.stranger().rest()
        assert (error["id"], error["error"]["code"]) == (None, messages.FULL)
        programs[0].channel.close()
        assert gone.wait(SOON)
        assert talking.program().call("status")["trees"] == []

    def test_the_log_says_once_that_the_daemon_is_full(
        self, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(serving, "MAX_CONNECTIONS", 1)
        made = Talking().serving
        made.admit(FakeChannel())
        for _again in range(3):
            made.admit(FakeChannel())
        assert len(caplog.messages) == 1
        # A program that came in makes the next refusal news.
        (first,) = made._open
        made._drop(first)
        first.close()
        made.admit(FakeChannel())
        made.admit(FakeChannel())
        assert len(caplog.messages) == 2
        made.close()


@pytest.fixture()
def silent(talking: Talking) -> socket.socket:
    """Connect a program that watches a tree and then reads nothing.

    Its channel waits no time for room, where the real one waits for seconds.
    """
    from ish.adapters.channel.unix import UnixChannel

    near, far = socket.socketpair()
    channel = UnixChannel(near, MAX_LINE_TO_DAEMON, send_seconds=0.0)
    talking.serving.admit(channel)
    calls = [("initialize", {}), ("tools/call", {"name": "watch"})]
    calls[1][1]["arguments"] = {"trees": [str(ONE)]}
    for number, (method, params) in enumerate(calls):
        message = {"jsonrpc": "2.0", "id": number, "method": method}
        far.sendall(json.dumps({**message, "params": params}).encode() + b"\n")
    said = b""
    while said.count(b"\n") < 2:
        said += far.recv(65536)
    return far


class TestAProgramThatDoesNotRead:
    @posix
    def test_it_loses_its_connection_and_holds_nobody(
        self, talking: Talking, silent: socket.socket
    ) -> None:
        other = talking.program()
        (first,) = [c for c in talking.serving._open if c._tools._following]
        number = 0
        while first in talking.serving._open:
            number += 1
            # The board waits for nobody, and it keeps the last state alone.
            talking.board.post(TreeState(ONE, stage="x" * 9000, done=number))
            assert other.call("status")["daemon"]["pid"] == 42
        silent.close()

    def test_it_does_not_hold_the_end(self, monkeypatch) -> None:
        """The last message to it waits, and the daemon goes on after its limit."""
        times = iter([0.0, serving.GOODBYE_SECONDS])

        class Full(FakeChannel):
            def send(self, line: str) -> None:
                sends.set()
                waited.append(ended.wait(SOON))
                raise ChannelClosed

        sends, ended = threading.Event(), threading.Event()
        waited: list[bool] = []
        made = Talking()
        end = Serving(made.keeping, made.board, RECORD, clock=lambda: next(times))
        channel = Full()
        end.admit(channel)
        end.leave(messages.StopReason.ASKED)
        assert sends.wait(SOON)
        end.close()
        assert channel.closed.is_set() and waited == []
        ended.set()

    @posix
    def test_half_a_line_holds_nobody(self, talking: Talking) -> None:
        near, far = socket.socketpair()
        from ish.adapters.channel.unix import UnixChannel

        talking.serving.admit(UnixChannel(near, MAX_LINE_TO_DAEMON))
        far.sendall(b'{"jsonrpc": "2.0", "id"')
        assert talking.program().call("status")["trees"] == []
        far.close()


class FakeChannel:
    """A channel to a program that says nothing until the channel closes."""

    def __init__(self) -> None:
        self.closed = threading.Event()
        self.sent: list[str] = []

    def send(self, line: str) -> None:
        self.sent.append(line)

    def receive(self, seconds: float | None) -> str | None:
        assert self.closed.wait(SOON)
        raise ChannelClosed

    def close(self) -> None:
        self.closed.set()


class TestTheEnd:
    def test_a_program_that_comes_late_hears_it_too(self) -> None:
        made = Talking()
        made.serving.leave(messages.StopReason.ASKED)
        late = FakeChannel()
        made.serving.admit(late)
        (line,) = late.sent
        assert json.loads(line)["params"] == {"reason": "asked"}
        assert late.closed.is_set()

    def test_nothing_comes_after_the_last_message(self) -> None:
        made = Talking()
        channel = FakeChannel()
        made.serving.admit(channel)
        (connection,) = made.serving._open
        connection.leave(messages.StopReason.UPDATE)
        with pytest.raises(ChannelClosed):
            connection.send({})
        assert len(channel.sent) == 1
        # Nothing follows a tree for it any more.
        assert connection._tools._listener.closed

    def test_a_program_has_time_to_take_the_last_message(self, monkeypatch) -> None:
        monkeypatch.setattr(serving, "GOODBYE_SECONDS", SOON)
        closes = threading.Event()
        times = 0

        def clock() -> float:
            nonlocal times
            times += 1
            if times == 2:
                closes.set()
            return 0.0

        class Slow(FakeChannel):
            def send(self, line: str) -> None:
                assert closes.wait(SOON)
                assert not self.closed.is_set()
                super().send(line)

        made, channel = Talking(), Slow()
        end = Serving(made.keeping, made.board, RECORD, clock=clock)
        end.admit(channel)
        end.leave(messages.StopReason.ASKED)
        end.close()
        assert len(channel.sent) == 1

    def test_the_first_reason_counts(self, talking: Talking) -> None:
        program = talking.program()
        talking.keeping.end(messages.StopReason.REPLACED)
        talking.keeping.end(messages.StopReason.UPDATE)
        assert program.rest()[-1]["params"] == {"reason": "replaced"}


class FakeDoorway:
    """A doorway that lets in what *comes* gives, and then waits for its end."""

    def __init__(self, *comes: Channel | Exception) -> None:
        self.comes = list(comes)
        self.whole = True
        self.closed = threading.Event()

    def accept(self) -> Channel:
        if self.comes:
            come = self.comes.pop(0)
            if isinstance(come, Exception):
                raise come
            return come
        assert self.closed.wait(SOON)
        raise ChannelClosed

    def intact(self) -> bool:
        return self.whole and not self.closed.is_set()

    def close(self) -> None:
        self.closed.set()


class TestTheEntrance:
    def entrance(self, *opens: FakeDoorway | Exception) -> Entrance:
        """Return an entrance that opens each of *opens* in turn."""
        self.left = list(opens)
        self.let_in: list[Channel] = []
        self.came = threading.Event()
        self.forgotten = 0

        def enter() -> FakeDoorway:
            made = self.left.pop(0)
            if isinstance(made, Exception):
                raise made
            return made

        def forget() -> None:
            self.forgotten += 1

        def admit(channel: Channel) -> None:
            self.let_in.append(channel)
            self.came.set()

        return Entrance(enter, admit, forget)

    def test_a_program_of_windows_finds_the_key_in_the_record_alone(
        self, short_runtime_dir, monkeypatch, caplog
    ) -> None:
        caplog.set_level("DEBUG")
        monkeypatch.setattr(bootstrap, "on_windows", lambda: True)
        if os.name == "posix":
            # The library takes a Unix socket for such a name.
            name = str(short_runtime_dir.parent / "0.pipe")
            monkeypatch.setattr(pipe, "pipe_name", lambda: name)
        talking = Talking()
        talking.start()
        program = talking.program()
        said = [program.hello, program.call("status")]
        record = bootstrap.read_daemon()
        assert record is not None and record.key
        assert record.key not in f"{said} {record} {caplog.text}"
        talking.close()

    @posix
    def test_a_deleted_socket_file_comes_back(self, talking: Talking) -> None:
        before = talking.program()
        bootstrap.daemon_socket().unlink()
        with pytest.raises(Unreachable):
            talking.program()
        talking.entrance.look()
        for program in (before, talking.program()):
            assert program.call("status")["trees"] == []

    @posix
    @pytest.mark.parametrize("busy", [False, True])
    def test_a_deleted_socket_file_comes_back_with_no_help(
        self, short_runtime_dir, monkeypatch, busy: bool
    ) -> None:
        """Also while nothing is due, and while a long round runs."""
        assert serving.LOOK_SECONDS == 30.0
        monkeypatch.setattr(serving, "LOOK_SECONDS", 0.001)
        talking, opened = Talking(), threading.Semaphore(0)
        enter = talking.entrance._enter

        def entered() -> Doorway:
            made = enter()
            opened.release()
            return made

        talking.entrance._enter = entered
        talking.start()
        assert opened.acquire(timeout=SOON)
        held = Held()
        if busy:
            talking.knows(ONE)
            talking.indexer.refreshes[ONE] = held
            talking.program().call("watch", trees=[str(ONE)])
            assert held.began.wait(SOON)
        bootstrap.daemon_socket().unlink()
        assert opened.acquire(timeout=SOON)
        assert "trees" in talking.program().call("status")
        assert not held.goes_on.is_set()
        held.goes_on.set()
        talking.close()

    def test_it_looks_after_the_doorway_until_the_end(self, monkeypatch) -> None:
        monkeypatch.setattr(serving, "LOOK_SECONDS", 0.0)
        first, second = FakeDoorway(), FakeDoorway(FakeChannel())
        first.whole = False
        entrance = self.entrance(first, second, FakeDoorway())
        entrance.open()
        assert self.came.wait(SOON)
        entrance.close()
        assert first.closed.is_set() and second.closed.is_set()
        assert self.forgotten == 1
        # A look that comes late opens nothing.
        entrance.look()
        assert len(self.left) == 1

    def test_a_doorway_that_does_not_open_is_said_once(self, caplog) -> None:
        path = Path("/run/ish")
        cannot = Unreachable("shared", path)
        good = FakeDoorway()
        entrance = self.entrance(cannot, DoorwayTaken(Path("/lock")), good, cannot)
        for _again in range(3):
            entrance.look()
        (line,) = caplog.messages
        assert f"No program can call this ish daemon (shared: {path})" in line
        # A doorway that programs still find stays as it is.
        entrance.look()
        assert len(self.left) == 1 and not good.closed.is_set()
        # The next failure is news.
        good.whole = False
        entrance.look()
        assert len(caplog.messages) == 2
        entrance.close()
        assert self.forgotten == 1

    def test_it_rests_after_a_program_that_cannot_come_in(
        self, caplog, monkeypatch
    ) -> None:
        """With too many open files, each try fails at once."""
        rests: list[float] = []
        fails = [Unreachable("other", ONE), RuntimeError("no thread")]
        doorway = FakeDoorway(*fails, FakeChannel(), Unreachable("other", ONE))
        entrance = self.entrance()
        monkeypatch.setattr(
            entrance._closed, "wait", lambda seconds: rests.append(seconds)
        )
        doorway.closed.set()
        entrance._let_in(doorway)
        assert rests == [serving.REST_SECONDS] * 3
        assert len(self.let_in) == 1
        assert len(caplog.messages) == 2

    def test_the_log_gives_the_cause_of_the_system(self, caplog) -> None:
        entrance = self.entrance()
        entrance._closed.set()
        error = Unreachable("other", ONE)
        error.__cause__ = OSError(24, "Too many open files")
        doorway = FakeDoorway(error)
        doorway.closed.set()
        entrance._let_in(doorway)
        assert "Cannot let a program in: " in caplog.text
        assert "Too many open files" in caplog.text

    def test_a_program_that_gets_no_thread_is_closed(self, monkeypatch) -> None:
        def none(*_given) -> None:
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(serving, "on_a_thread", none)
        made, channel = Talking(), FakeChannel()
        with pytest.raises(RuntimeError):
            made.serving.admit(channel)
        assert channel.closed.is_set() and not made.serving._open


def test_a_thread_that_fails_logs_no_text_of_its_error(capfd, caplog) -> None:
    def fails() -> None:
        raise ValueError(SECRET)

    _threads.on_a_thread("ish-test", fails).join(SOON)
    assert "The thread ish-test failed: ValueError" in caplog.text
    assert SECRET not in caplog.text + capfd.readouterr().err

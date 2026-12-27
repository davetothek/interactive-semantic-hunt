"""Test the client of the daemon: each reply that does not come, and the states."""

import itertools
import json
import os
import threading
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future
from dataclasses import replace
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import Any

import pytest

from ish import bootstrap
from ish.adapters import _mcp
from ish.adapters.daemon import mcp
from ish.adapters.daemon.mcp import McpDaemon
from ish.application.ports import daemon as messages
from ish.application.ports.channel import (
    ChannelClosed,
    DaemonRecord,
    LineTooLong,
    StartedBy,
    Unreachable,
)
from ish.application.ports.daemon import (
    Absence,
    Daemon,
    DaemonState,
    NoDaemon,
    Phase,
    StopReason,
    TreeState,
    daemon_line,
    state_line,
)
from ish.application.problems import text_of
from tests.unit.interfaces.daemon.talking import RECORD, SOON, Held, Talking

ONE, TWO = Path("/p/one"), Path("/p/two")
SOCKET = Path("/run/ish.sock")
NEXT = replace(RECORD, pid=43)
ABSENT = Unreachable("absent", SOCKET)

type Said = dict[str, Any] | str | Exception | None


def reply(number: int, result: dict[str, Any]) -> Said:
    return {"jsonrpc": "2.0", "id": number, "result": result}


def told(method: str, **params: Any) -> Said:
    return {"jsonrpc": "2.0", "method": method, "params": params}


def error(code: int, text: str) -> Said:
    return {"id": None, "error": {"code": code, "message": text}}


def state(tree: Path = ONE, **fields: Any) -> dict[str, Any]:
    return dict(state_line(TreeState(tree, **fields), text_of))


OLD, NEW = "0.29.0", "0.30.0"


def hello(
    version: str = "1.2.3", by: str = "host", control: int = messages.CONTROL
) -> Said:
    """Return the handshake of a daemon of *version*."""
    index = str(RECORD.index)
    meta = {"control": control, "index": index, "pid": 42, "started_by": by}
    return reply(1, {"serverInfo": {"version": version}, "_meta": meta})


HELLO = hello()
DONE = reply(2, {"isError": False, "_meta": {"trees": [state()]}})
STEP = told(messages.PROGRESS, _meta={"state": state(done=1)})
STOPPING = told(messages.STOPPING, reason="asked")
IDLE = told(messages.STOPPING, reason="idle")
END = ChannelClosed()
LONG = LineTooLong(5)


class FakeChannel:
    """Say each of *lines*. A None lets the whole wait pass with no line."""

    def __init__(self, world: "World", lines: Sequence[Said]) -> None:
        self.world = world
        self.lines = list(lines)
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    def send(self, line: str) -> None:
        self.sent.append(json.loads(line))
        if self.world.closes:
            raise ChannelClosed

    def receive(self, seconds: float | None) -> str | None:
        line = self.lines.pop(0)
        if isinstance(line, Exception):
            raise line
        if line is None:
            assert seconds is not None
            self.world.now += seconds
            return None
        return line if isinstance(line, str) else json.dumps(line)

    def close(self) -> None:
        self.closed = True


class World:
    """What a program finds: a record, a lock, and a channel for each connection."""

    def __init__(self) -> None:
        self.now = 0.0
        # Whether the daemon closes each connection before it reads.
        self.closes = False
        self.records: list[DaemonRecord | None] = [RECORD]
        self.held: bool | Unreachable = True
        self.answers: list[Sequence[Said] | Unreachable] = []
        self.channels: list[FakeChannel] = []
        self.looks = 0
        # What happens at each look for a daemon that holds the lock.
        self.at_look: Callable[[], object] = lambda: None
        # What starts a daemon, and how often it did.
        self.start: Callable[[], object] | None = None
        self.starts = 0
        self.version = ""

    def begin(self) -> None:
        assert self.start is not None
        self.starts += 1
        self.start()

    def come(self) -> None:
        """Let the next daemon take the lock and open its socket."""
        self.held, self.records, self.answers = True, [NEXT], [[HELLO, DONE]]

    def find(self) -> DaemonRecord | None:
        self.looks += 1
        return self.records.pop(0) if len(self.records) > 1 else self.records[0]

    def connect(self, address: str) -> FakeChannel:
        assert address == RECORD.address
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Unreachable):
            raise answer
        self.channels.append(FakeChannel(self, answer))
        return self.channels[-1]

    def runs(self) -> bool:
        if isinstance(self.held, Unreachable):
            raise self.held
        return self.held

    def pause(self, seconds: float) -> None:
        for thread in threading.enumerate():
            if thread.name == "ish-daemon-start":
                thread.join(SOON)
        self.now += seconds
        self.at_look()

    def daemon(self, index: Path | None = None) -> McpDaemon:
        return McpDaemon(
            self.find,
            self.connect,
            self.runs,
            index,
            start=None if self.start is None else self.begin,
            version=self.version,
            replaces=self.start is not None,
            clock=lambda: self.now,
            pause=self.pause,
        )

    def calls(self) -> list[str]:
        """Return the name of each call that a daemon got."""
        sent = [message for channel in self.channels for message in channel.sent]
        return [m["params"]["name"] for m in sent if m.get("method") == "tools/call"]

    def absence(self, call: Callable[[Daemon], object] | None = None) -> NoDaemon:
        """Return the error of *call*, ``watch`` at first. Each channel is closed."""
        with pytest.raises(NoDaemon) as absent:
            (call or (lambda daemon: daemon.watch([ONE])))(self.daemon())
        assert all(channel.closed for channel in self.channels)
        return absent.value


@pytest.fixture()
def world() -> World:
    return World()


class TestAReplyThatDoesNotCome:
    """Verify one outcome for each case of a daemon that gives no answer."""

    @pytest.mark.parametrize("record", [None, RECORD])
    def test_a_free_lock_means_that_no_daemon_runs(self, world, record) -> None:
        world.records, world.held, world.answers = [record], False, [ABSENT]
        absent = world.absence()
        assert (absent.kind, absent.fields) == (Absence.NONE, {})
        assert world.looks == 1

    def test_a_held_lock_with_no_socket_is_looked_at_for_a_time(self, world) -> None:
        world.answers = [ABSENT]
        absent = world.absence()
        assert absent.kind is Absence.UNREACHABLE
        named = {"pid": "42", "obstacle": "absent", "path": str(SOCKET)}
        assert absent.fields == named
        assert mcp.FIND_SECONDS <= world.now < mcp.FIND_SECONDS + 1

    @pytest.mark.parametrize(
        ("near", "said"),
        [("absent", ("denied", "/run")), ("shared", ("shared", str(SOCKET)))],
    )
    def test_the_daemon_says_why_nobody_listens(self, world, near, said) -> None:
        """What this program meets itself counts more than the word of the daemon."""
        world.records = [replace(RECORD, obstacle="denied", obstacle_path="/run")]
        world.answers = [Unreachable(near, SOCKET)]
        absent = world.absence()
        assert absent.kind is Absence.UNREACHABLE
        named = dict(zip(("obstacle", "path"), said, strict=True))
        assert absent.fields == {"pid": "42", **named}

    def test_a_held_lock_with_no_record_names_no_process(self, world) -> None:
        world.records = [None]
        absent = world.absence()
        assert (absent.kind, absent.fields) == (Absence.UNREACHABLE, {})

    def test_a_daemon_that_starts_meanwhile_answers(self, world) -> None:
        world.records = [None, RECORD]
        world.answers = [ABSENT, [HELLO, DONE]]
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert world.looks == 3

    def test_a_connect_that_is_not_permitted_ends_the_look(self, world) -> None:
        world.answers = [Unreachable("denied", SOCKET)]
        assert world.absence().kind is Absence.UNREACHABLE
        world.held = False
        absent = world.absence()
        assert absent.kind is Absence.BLOCKED
        assert absent.fields == {"obstacle": "denied", "path": str(SOCKET)}
        assert world.now == 0

    def test_a_free_lock_counts_more_than_a_directory_of_an_old_socket(
        self, world
    ) -> None:
        world.held, world.answers = False, [Unreachable("shared", SOCKET)]
        assert world.absence().kind is Absence.NONE

    def test_a_disk_with_no_locks_says_so(self, world) -> None:
        world.answers, world.held = [ABSENT], Unreachable("locks", Path("/data"))
        absent = world.absence()
        assert absent.kind is Absence.BLOCKED
        assert absent.fields == {"obstacle": "locks", "path": str(Path("/data"))}

    @pytest.mark.parametrize("first", [[], [HELLO]])
    def test_a_full_daemon(self, world, first) -> None:
        world.answers = [[*first, error(messages.FULL, "full")]]
        assert world.absence().kind is Absence.FULL

    def test_a_daemon_that_is_full_says_so_before_it_reads(self, world) -> None:
        """The program cannot send then, and the reason still waits for it."""
        world.closes, world.answers = True, [[error(messages.FULL, "full"), END]]
        assert world.absence().kind is Absence.FULL

    @pytest.mark.parametrize(
        ("lines", "seconds"),
        [([None], mcp.HANDSHAKE_SECONDS), ([HELLO, None], mcp.CALL_SECONDS)],
    )
    def test_a_silent_daemon(self, world, lines, seconds: float) -> None:
        world.answers = [lines]
        absent = world.absence()
        assert absent.kind is Absence.SILENT
        assert absent.fields == {"pid": "42", "seconds": f"{seconds:g}"}
        assert world.now == seconds

    def test_an_index_call_ends_after_a_silence(self, world) -> None:
        """Each sign of the daemon starts the wait again."""
        world.answers = [[HELLO, STEP, STEP, None]]
        steps: list[TreeState] = []

        def slow(step: TreeState) -> None:
            steps.append(step)
            world.now += 100

        absent = world.absence(lambda daemon: daemon.index([ONE], on_state=slow))
        assert absent.kind is Absence.SILENT
        assert absent.fields["seconds"] == f"{mcp.INDEX_SECONDS:g}"
        assert steps == [TreeState(ONE, done=1)] * 2
        assert world.now == 200 + mcp.INDEX_SECONDS

    def test_the_end_of_an_index_call_comes_with_the_reply(self, world) -> None:
        """The daemon can end the round with no step for it."""
        ended = reply(2, {"isError": False, "_meta": {"trees": [state(done=2)]}})
        world.answers = [[HELLO, STEP, ended]]
        steps: list[TreeState] = []
        world.daemon().index([ONE], on_state=steps.append)
        assert steps == [TreeState(ONE, done=1), TreeState(ONE, done=2)]

    def test_other_messages_do_not_make_a_wait_longer(self, world) -> None:
        """A state of a watched tree is no step of this call."""

        class Chatty(FakeChannel):
            def receive(self, seconds: float | None) -> str | None:
                world.now += 1
                return super().receive(seconds)

        noise = told(messages.STATE, state=state())
        channel = Chatty(world, [HELLO, *[noise] * 50])
        daemon = McpDaemon(
            world.find, lambda _at: channel, world.runs, clock=lambda: world.now
        )
        with pytest.raises(NoDaemon) as absent:
            daemon.index([ONE])
        assert absent.value.kind is Absence.SILENT
        assert world.now < mcp.INDEX_SECONDS + 5

    def test_an_end_after_stopping_is_wanted(self, world) -> None:
        world.answers = [[HELLO, STOPPING, END]]
        absent = world.absence()
        assert (absent.kind, absent.fields) == (Absence.STOPPING, {"reason": "asked"})
        assert (len(world.channels), world.looks) == (1, 1)

    def test_a_dead_daemon_gets_the_call_no_more(self, world) -> None:
        world.answers = [[HELLO, END], ABSENT]
        world.held = False
        absent = world.absence()
        assert (absent.kind, absent.fields) == (Absence.LOST, {"pid": "42"})
        assert world.calls() == ["watch"]

    def test_the_same_daemon_gets_the_call_no_more(self, world) -> None:
        world.answers = [[HELLO, END], [HELLO, DONE]]
        assert world.absence().kind is Absence.LOST
        assert world.calls() == ["watch"]

    def test_another_daemon_gets_the_call_once_more(self, world) -> None:
        world.records = [RECORD, NEXT]
        world.answers = [[HELLO, END], [HELLO, DONE]]
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert world.calls() == ["watch", "watch"]

    def test_the_call_is_sent_twice_at_most(self, world) -> None:
        world.records = [RECORD, NEXT]
        world.answers = [[HELLO, END]]
        assert world.absence().fields == {"pid": "43"}
        assert world.calls() == ["watch", "watch"]

    @pytest.mark.parametrize(
        "line",
        [
            LONG,
            "no JSON",
            "[" * 100_000,
            "5",
            told(messages.STOPPING),
            reply(2, {}),
            reply(2, {"isError": True, "content": []}),
            reply(2, {"isError": False}),
            reply(2, {"isError": False, "_meta": {"trees": [{}]}}),
        ],
    )
    def test_a_line_that_ish_cannot_read_is_no_reply(self, world, line) -> None:
        world.answers = [[HELLO, line]]
        absent = world.absence()
        assert (absent.kind, absent.fields) == (Absence.SILENT, {"pid": "42"})

    @pytest.mark.parametrize(
        "line",
        [
            error(-32600, "No."),
            reply(2, {"isError": True, "content": [{"type": "text", "text": "No."}]}),
        ],
    )
    def test_a_refusal_keeps_the_text_of_the_daemon(self, world, line) -> None:
        world.answers = [[HELLO, line]]
        absent = world.absence()
        assert (absent.kind, absent.fields) == (Absence.REFUSED, {"said": "No."})

    def test_a_daemon_of_another_index_directory_gets_no_call(self, world) -> None:
        world.answers = [[HELLO, DONE]]
        with pytest.raises(NoDaemon) as absent:
            world.daemon(Path("/other")).watch([ONE])
        assert absent.value.kind is Absence.ELSEWHERE
        paths = {"index": str(Path("/data/ish")), "own": str(Path("/other"))}
        assert absent.value.fields == paths
        assert world.calls() == []


class TestTheStart:
    """A program that finds no daemon starts one, and at most one a look."""

    @pytest.fixture(autouse=True)
    def none(self, world) -> None:
        """No daemon runs, and one that starts comes at once."""
        world.records, world.held, world.answers = [None], False, [ABSENT]
        world.start = world.come

    def test_a_call_starts_a_daemon_and_gets_its_answer(self, world) -> None:
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert (world.starts, world.calls()) == (1, ["watch"])

    def test_a_program_starts_one_each_time_that_none_runs(self, world) -> None:
        """A window lives for days, and its daemon can end more than once."""
        daemon = world.daemon()
        for starts in (1, 2, 3):
            assert daemon.watch([ONE]) == [TreeState(ONE)]
            assert world.starts == starts
            world.records, world.held, world.answers = [None], False, [ABSENT]

    def test_the_word_of_a_dead_daemon_stops_no_start(self, world) -> None:
        """A daemon whose doorway did not open got a kill, so its record stays."""
        world.records = [replace(RECORD, obstacle="denied", obstacle_path="/run")]
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert world.starts == 1

    def test_a_daemon_that_runs_is_enough(self, world) -> None:
        world.come()
        world.daemon().watch([ONE])
        assert world.starts == 0

    def test_a_held_lock_starts_nothing(self, world) -> None:
        world.held = True
        assert world.absence().kind is Absence.UNREACHABLE
        assert world.starts == 0

    @pytest.mark.parametrize(
        ("near", "held"),
        [
            (Unreachable("denied", SOCKET), False),
            (ABSENT, Unreachable("locks", Path("/data"))),
            (Unreachable("platform", SOCKET), Unreachable("platform", SOCKET)),
        ],
    )
    def test_what_blocks_the_look_starts_nothing(self, world, near, held) -> None:
        world.records, world.answers, world.held = [RECORD], [near], held
        assert world.absence().kind is Absence.BLOCKED
        assert world.starts == 0

    def test_a_start_that_fails_says_why_at_once(self, world) -> None:
        def never() -> None:
            raise NoDaemon(Absence.NEVER)

        world.start = never
        assert world.absence().kind is Absence.NEVER
        assert world.now <= mcp.LOOK_SECONDS

    def test_an_error_of_the_start_reaches_the_caller(self, world) -> None:
        def broken() -> None:
            raise RuntimeError("a defect")

        world.start = broken
        with pytest.raises(RuntimeError, match="a defect"):
            world.daemon().watch([ONE])

    def test_a_daemon_that_ends_at_once_is_not_started_again(self, world) -> None:
        world.start = lambda: None
        absent = world.absence()
        assert absent.kind is Absence.UNANSWERED
        assert absent.fields == {"seconds": f"{mcp.START_SECONDS:g}"}
        assert world.starts == 1
        assert mcp.START_SECONDS <= world.now < mcp.START_SECONDS + 1

    def test_the_time_to_look_starts_with_the_start(self, world) -> None:
        """A daemon that ends slowly frees its lock late in the look."""
        world.held = True

        def frees() -> None:
            if world.now >= mcp.FIND_SECONDS - 0.5 and not world.starts:
                world.held = False
            if world.starts and world.now >= mcp.FIND_SECONDS + 2:
                world.come()

        world.at_look, world.start = frees, lambda: None
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert world.starts == 1

    def test_a_daemon_that_ends_with_no_use_makes_room_for_the_next(
        self, world
    ) -> None:
        world.records, world.held = [RECORD], True
        world.answers = [[HELLO, IDLE, END]]

        def ends() -> None:
            if not world.starts:
                world.held = False

        world.at_look = ends
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert (world.starts, world.calls()) == (1, ["watch", "watch"])

    @pytest.mark.parametrize("line", [STOPPING, None])
    def test_another_end_starts_none(self, world, line) -> None:
        """A person can want the end, and a silent daemon still runs."""
        world.records, world.answers = [RECORD], [[HELLO, line, END]]
        world.absence()
        assert (world.starts, len(world.channels)) == (0, 1)

    def test_a_program_that_only_looks_starts_none(self, world) -> None:
        world.start = None
        assert world.absence().kind is Absence.NONE
        world.records, world.answers = [RECORD], [[HELLO, IDLE, END]]
        world.held = True
        assert world.absence().kind is Absence.STOPPING
        # It does not wait for the end either.
        assert (len(world.channels), world.now) == (1, 0)

    def test_a_dead_daemon_gives_way_to_a_new_one(self, world) -> None:
        world.records = [RECORD]
        world.answers = [[HELLO, END]]
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert (world.starts, world.calls()) == (1, ["watch", "watch"])

    def test_a_stop_starts_none(self, world) -> None:
        def stop(daemon: Daemon) -> None:
            daemon.stop(StopReason.ASKED)

        assert world.absence(stop).kind is Absence.NONE
        world.records, world.answers = [RECORD], [[HELLO, END]]
        assert world.absence(stop).kind is Absence.LOST
        assert world.starts == 0

    def test_the_threads_of_a_program_start_one_together(self, world) -> None:
        """Each thread needs a daemon while the first start still runs."""
        together, waits = threading.Barrier(3), threading.Barrier(4)
        waited: set[int] = set()

        def pause(_seconds: float) -> None:
            if threading.get_ident() not in waited:
                waited.add(threading.get_ident())
                waits.wait(SOON)

        def slow() -> None:
            waits.wait(SOON)
            world.held, world.records = True, [NEXT]

        world.start = slow
        daemon = McpDaemon(
            world.find,
            lambda _at: FakeChannel(world, [HELLO, DONE]),
            lambda: world.held,
            start=world.begin,
            pause=pause,
        )
        found: list[list[TreeState]] = []

        def ask() -> None:
            together.wait(SOON)
            found.append(daemon.watch([ONE]))

        threads = [threading.Thread(target=ask, daemon=True) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(SOON)
        assert found == [[TreeState(ONE)]] * 3
        assert world.starts == 1

    def test_the_close_ends_the_wait_for_a_start(self, world) -> None:
        """A service manager can give no answer."""
        began, ends = threading.Event(), threading.Event()

        def hangs() -> None:
            began.set()
            ends.wait(SOON)

        daemon = McpDaemon(world.find, world.connect, world.runs, start=hangs)
        found: list[NoDaemon] = []

        def ask() -> None:
            try:
                daemon.watch([ONE])
            except NoDaemon as exc:
                found.append(exc)

        asks = threading.Thread(target=ask, daemon=True)
        asks.start()
        assert began.wait(SOON)
        daemon.close()
        asks.join(SOON)
        ends.set()
        assert [absent.kind for absent in found] == [Absence.CLOSED]


class TestAnOlderDaemon:
    """A newer program replaces it once, and an older program never does."""

    STOPPED = reply(2, {"isError": False, "_meta": {}})
    REPLACED = told(messages.STOPPING, reason="replaced")

    @pytest.fixture(autouse=True)
    def older(self, world) -> None:
        """The daemon ends at once after a stop, and the next one is of this ish."""
        world.version = NEW
        world.records = [replace(RECORD, version=OLD)]
        world.answers = [[hello(OLD), self.STOPPED]]
        world.start = self.come(world, NEW)

        def ends() -> None:
            if not world.starts:
                world.held = False

        world.at_look = ends

    @staticmethod
    def come(world: World, version: str) -> Callable[[], None]:
        def start() -> None:
            world.come()
            world.records = [replace(NEXT, version=version)]
            world.answers = [[hello(version), DONE]]

        return start

    def test_a_newer_program_replaces_it(self, world) -> None:
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert (world.starts, world.calls()) == (1, ["stop", "watch"])
        stop = world.channels[0].sent[-1]["params"]["arguments"]
        assert stop == {"reason": "replaced"}

    def test_other_messages_do_not_hold_it(self, world) -> None:
        world.answers = [[hello(OLD, control=0), self.STOPPED]]
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert world.calls() == ["stop", "watch"]

    @pytest.mark.parametrize(
        "line", [[REPLACED], [hello(OLD), REPLACED], [hello(OLD), END]]
    )
    def test_another_program_was_faster(self, world, line) -> None:
        """The daemon of that program answers this one too."""
        world.answers = [line]
        world.at_look = self.come(world, NEW)
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert (world.starts, world.calls()[-1]) == (0, "watch")

    def test_the_next_daemon_is_used_also_when_it_is_old(self, world) -> None:
        """An older program can start its own daemon first."""
        world.start = self.come(world, OLD)
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert (world.starts, world.calls()) == (1, ["stop", "watch"])

    @pytest.mark.parametrize("deleted", [False, True])
    def test_one_that_does_not_end_gets_no_other_harm(self, world, deleted) -> None:
        """It can delete its record long before it ends, and the program names it."""
        world.at_look = lambda: None
        if deleted:
            world.records.append(None)
        absent = world.absence()
        assert absent.kind is Absence.UNREACHABLE
        assert absent.fields == {"pid": "42"}
        assert (world.starts, world.calls()) == (0, ["stop"])
        assert mcp.REPLACE_SECONDS <= world.now < mcp.REPLACE_SECONDS + 1

    def test_a_start_that_fails_after_it_says_why(self, world) -> None:
        def fails() -> None:
            raise NoDaemon(Absence.UNSTARTED, {"said": "no memory"})

        world.start = fails
        assert world.absence().fields == {"said": "no memory"}

    def test_a_program_that_starts_none_replaces_none(self, world) -> None:
        world.start, world.answers = None, [[hello(OLD), DONE]]
        assert world.daemon().watch([ONE]) == [TreeState(ONE)]
        assert world.calls() == ["watch"]

    def test_a_program_that_starts_none_waits_for_no_next_one(self, world) -> None:
        """Another program replaces the daemon, and can fail to start its own."""
        world.start, world.answers = None, [[hello(OLD), self.REPLACED]]
        assert world.absence().kind is Absence.STOPPING
        assert (world.looks, world.now) == (1, 0.0)

    @pytest.mark.parametrize("version", [OLD, "0.28.0", "unknown"])
    def test_a_program_that_is_not_newer_goes_with_its_daemon(
        self, world, version: str
    ) -> None:
        """It starts none of its own beside the program that replaces."""
        world.version, world.answers = version, [[hello(OLD), self.REPLACED]]
        absent = world.absence()
        assert absent.kind is Absence.STOPPING
        assert (world.starts, world.calls()) == (0, ["watch"])

    @pytest.mark.parametrize(
        ("greeting", "kind"),
        [
            (hello("0.31.0", control=2), Absence.NEWER),
            (hello(OLD, by="service", control=0), Absence.OLD_SERVICE),
            (hello(NEW, control=2), Absence.UNLIKE),
        ],
    )
    def test_a_daemon_that_it_cannot_use_and_only_a_stop_reaches(
        self, world, greeting, kind: Absence
    ) -> None:
        world.answers = [[greeting, self.STOPPED]]
        absent = world.absence()
        version = greeting["result"]["serverInfo"]["version"]
        assert absent.kind is kind
        assert absent.fields == {"pid": "42", "version": version, "this": NEW}
        assert (world.starts, world.calls()) == (0, [])
        world.daemon().stop(StopReason.ASKED)
        assert world.calls() == ["stop"]

    def test_an_old_service_answers_and_shows(self, world) -> None:
        world.answers = [[hello(OLD, by="service"), DONE]]
        daemon = world.daemon()
        assert daemon.old_service is None
        assert daemon.watch([ONE]) == [TreeState(ONE)]
        assert (daemon.old_service, world.calls()) == (OLD, ["watch"])
        self.come(world, NEW)()
        daemon.watch([ONE])
        assert daemon.old_service is None


class TestTheStop:
    def test_a_daemon_that_ends_already_needs_no_stop(self, world) -> None:
        world.answers = [[STOPPING, END]]
        world.daemon().stop(StopReason.ASKED)

    def test_the_next_daemon_is_not_stopped(self, world) -> None:
        world.records = [RECORD, NEXT]
        world.answers = [[HELLO, END], [HELLO, DONE]]
        absent = world.absence(lambda daemon: daemon.stop(StopReason.ASKED))
        assert absent.kind is Absence.LOST
        assert world.calls() == ["stop"]


class TestTheClose:
    def test_each_later_call_says_so(self, world) -> None:
        """The daemon answers, so only the client refuses the call."""
        home = Path("/venv")
        found = DaemonState("1.2.3", 42, home, 5.0, "person", home, None)
        told_all = {"trees": [], "daemon": daemon_line(found)}
        world.answers = [[HELLO, reply(2, {"isError": False, "_meta": told_all})]]
        assert world.daemon().status() == found
        daemon = world.daemon()
        daemon.close()
        with pytest.raises(NoDaemon) as absent:
            daemon.status()
        assert absent.value.kind is Absence.CLOSED
        assert all(channel.closed for channel in world.channels)

    def test_it_ends_a_look_for_a_daemon(self, world) -> None:
        world.answers = [ABSENT]
        daemon = world.daemon()
        world.at_look = daemon.close
        with pytest.raises(NoDaemon) as absent:
            daemon.status()
        assert absent.value.kind is Absence.CLOSED
        assert world.looks == 1

    def test_it_ends_a_connection_that_opens_meanwhile(self, world) -> None:
        channel = FakeChannel(world, [HELLO, DONE])

        def connect(_address: str) -> FakeChannel:
            daemon.close()
            return channel

        daemon = McpDaemon(world.find, connect, world.runs)
        with pytest.raises(NoDaemon) as absent:
            daemon.status()
        assert absent.value.kind is Absence.CLOSED
        assert (channel.closed, channel.sent) == (True, [])

    def test_a_later_call_starts_no_daemon(self, world) -> None:
        world.records, world.held, world.start = [None], False, world.come
        daemon = world.daemon()
        daemon.close()
        with pytest.raises(NoDaemon) as absent:
            daemon.status()
        assert (absent.value.kind, world.starts) == (Absence.CLOSED, 0)

    def test_it_wakes_a_program_that_waits_for_the_next_look(
        self, world, monkeypatch
    ) -> None:
        # ``time.sleep()`` raises for so long a time. A wait that is over returns.
        monkeypatch.setattr(mcp, "LOOK_SECONDS", 2 * threading.TIMEOUT_MAX)
        world.answers = [ABSENT]

        def runs() -> bool:
            daemon.close()
            return True

        # The clock moves, so a look that ignores ``close()`` ends too.
        clock = itertools.count().__next__
        daemon = McpDaemon(world.find, world.connect, runs, clock=clock)
        with pytest.raises(NoDaemon) as absent:
            daemon.status()
        assert absent.value.kind is Absence.CLOSED

    def test_no_state_comes_after_it(self, world) -> None:
        steps = [told(messages.STATE, state=state(done=number)) for number in (1, 2)]
        world.answers = [[HELLO, DONE, *steps, END]]
        daemon = world.daemon()
        heard = Heard()

        def closes(step: TreeState) -> None:
            heard(step)
            daemon.close()

        daemon.watch([ONE], closes)
        for thread in _followers():
            thread.join(SOON)
        assert heard.states == [TreeState(ONE, done=1)]


@pytest.fixture()
def talking(short_runtime_dir) -> Iterator[Talking]:
    """The daemon on a real socket."""
    if os.name != "posix":
        pytest.skip("Windows has no channel to the daemon")
    made = Talking()
    made.start()
    yield made
    made.close()


def _followers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "ish-daemon-states"]


@pytest.fixture()
def client(talking: Talking) -> Iterator[McpDaemon]:
    record = replace(RECORD, address=str(bootstrap.daemon_socket()))
    made = McpDaemon(lambda: record, bootstrap.build_channel, talking.lock.taken)
    yield made
    made.close()
    for thread in _followers():
        thread.join(SOON)
    assert _followers() == []


class Heard:
    """Keep each state, and wait for the one that a test needs."""

    def __init__(self) -> None:
        self.states: list[TreeState] = []
        self._came = threading.Condition()

    def __call__(self, state: TreeState) -> None:
        with self._came:
            self.states.append(state)
            self._came.notify_all()

    def until(self, wanted: Callable[[TreeState], bool]) -> TreeState:
        with self._came:
            assert self._came.wait_for(lambda: any(map(wanted, self.states)), SOON)
            return next(state for state in self.states if wanted(state))


def done(number: int) -> Callable[[TreeState], bool]:
    return lambda state: state.done == number


class TestWithADaemon:
    """Verify the calls against the daemon itself, on a real socket."""

    def test_it_is_a_daemon_of_the_port(self, client: McpDaemon) -> None:
        assert isinstance(client, Daemon)
        assert isinstance(bootstrap.build_daemon(), Daemon)

    def test_the_status(self, talking: Talking, client: McpDaemon) -> None:
        talking.board.post(TreeState(ONE, checked=5.0))
        found = client.status([ONE])
        assert (found.pid, found.version) == (42, "1.2.3")
        assert found.trees == (TreeState(ONE, checked=5.0),)
        assert client.status().trees == ()

    def test_an_index_call_gives_each_step_and_the_end(
        self, talking: Talking, client: McpDaemon
    ) -> None:
        talking.knows(ONE)
        heard = Heard()
        (ended,) = client.index([ONE], on_state=heard)
        assert ended.checked is not None
        assert heard.states[-1] == ended
        assert client.index([ONE], reindex=True)[0].tree == ONE
        assert talking.indexer.jobs[-1].reindex

    def test_an_index_call_that_waits_for_nothing(
        self, talking: Talking, client: McpDaemon
    ) -> None:
        held = Held()
        talking.knows(ONE)
        talking.indexer.refreshes[ONE] = held
        assert client.index([ONE], wait=False)[0].checked is None
        assert held.began.wait(SOON)
        held.goes_on.set()

    def test_a_long_index_call_holds_no_other_call(
        self, talking: Talking, client: McpDaemon
    ) -> None:
        """A close from another thread ends it, and the daemon goes on."""
        held = Held()
        talking.knows(ONE)
        talking.indexer.refreshes[ONE] = held
        ends: list[Absence] = []

        def index() -> None:
            with pytest.raises(NoDaemon) as absent:
                client.index([ONE])
            ends.append(absent.value.kind)

        thread = threading.Thread(target=index)
        thread.start()
        assert held.began.wait(SOON)
        assert client.status([ONE]).trees[0].phase is Phase.REFRESHING
        client.close()
        thread.join(SOON)
        held.goes_on.set()
        assert ends == [Absence.CLOSED]

    def test_an_error_of_the_callback_leaves_the_index_call(
        self, talking: Talking, client: McpDaemon
    ) -> None:
        talking.knows(ONE)

        def fails(_state: TreeState) -> None:
            raise KeyError

        with pytest.raises(KeyError):
            client.index([ONE], on_state=fails)
        assert client.index([ONE])[0].checked is not None

    def test_a_stop(self, talking: Talking, client: McpDaemon) -> None:
        client.stop(StopReason.UPDATE)
        talking.loop.join(SOON)
        assert talking.serving._reason is StopReason.UPDATE


class TestTheStatesOfAWatch:
    def test_each_later_state_arrives_until_the_end_of_the_use(
        self, talking: Talking, client: McpDaemon
    ) -> None:
        heard = Heard()
        assert client.watch([ONE], heard) == [TreeState(ONE)]
        talking.board.post(TreeState(ONE, done=1))
        heard.until(done(1))
        client.unwatch([ONE])
        for thread in _followers():
            thread.join(SOON)
        assert _followers() == []

    def test_a_second_watch_adds_a_tree_on_the_same_thread(
        self, talking: Talking, client: McpDaemon
    ) -> None:
        one, two = Heard(), Heard()
        client.watch([ONE], one)
        thread = _followers()
        talking.board.post(TreeState(ONE, done=1))
        assert client.watch([TWO], two) == [TreeState(TWO)]
        talking.board.post(TreeState(TWO, done=2))
        two.until(done(2))
        # The state that came between the two connections is not lost.
        one.until(done(1))
        assert _followers() == thread
        client.unwatch([ONE])
        talking.board.post(TreeState(TWO, done=3))
        two.until(done(3))

    def test_a_callback_that_waits_holds_no_call_and_no_close(
        self, talking: Talking, client: McpDaemon
    ) -> None:
        waits, goes_on = threading.Event(), threading.Event()

        def slow(_state: TreeState) -> None:
            waits.set()
            assert goes_on.wait(SOON)

        client.watch([ONE], slow)
        talking.board.post(TreeState(ONE, done=1))
        assert waits.wait(SOON)
        other = Heard()
        client.watch([TWO], other)
        assert client.status([ONE]).trees[0].done == 1
        assert len(_followers()) == 1
        client.close()
        goes_on.set()

    def test_a_callback_that_fails_gets_the_next_state(
        self, talking: Talking, client: McpDaemon, caplog
    ) -> None:
        heard = Heard()

        def fails(state: TreeState) -> None:
            heard(state)
            raise ValueError("hunter2")

        client.watch([ONE], fails)
        for number in (1, 2):
            talking.board.post(TreeState(ONE, done=number))
            heard.until(done(number))
        assert "ValueError" in caplog.text
        assert "hunter2" not in caplog.text

    def test_a_state_of_a_tree_that_nobody_follows_goes_nowhere(self, world) -> None:
        """The daemon can send one more after the end of the use."""
        gone = told(messages.STATE, state=state(TWO))
        last = told(messages.STATE, state=state(done=1))
        other = told(messages.REFRESHED, tree=str(ONE))
        world.answers = [[HELLO, DONE, gone, other, last, STOPPING]]
        heard = Heard()
        world.daemon().watch([ONE], heard)
        heard.until(done(1))
        for thread in _followers():
            thread.join(SOON)
        assert heard.states == [TreeState(ONE, done=1)]

    def test_the_end_of_the_daemon_ends_the_states_and_the_next_watch_goes_on(
        self, world
    ) -> None:
        both = reply(
            2,
            {
                "isError": False,
                "_meta": {"trees": [state(done=1), state(TWO)]},
            },
        )
        world.answers = [[HELLO, DONE, STOPPING], [HELLO, both, END]]
        daemon = world.daemon()
        one = Heard()
        daemon.watch([ONE], one)
        for thread in _followers():
            thread.join(SOON)
        assert _followers() == []
        assert world.channels[0].closed
        assert daemon.watch([TWO], Heard()) == [TreeState(TWO)]
        # The state that came while no daemon ran arrives too.
        one.until(done(1))
        for thread in _followers():
            thread.join(SOON)


class Releases:
    """Daemons on a real socket and a real lock, one after another."""

    def __init__(self) -> None:
        self.daemons: list[Talking] = []
        self.stops: list[StopReason] = []
        self._ends: list[threading.Thread] = []

    def start(self, version: str, by: StartedBy = "host") -> None:
        """Start a daemon, unless another one holds the lock."""
        address = str(bootstrap.daemon_socket())
        record = replace(RECORD, address=address, version=version, started_by=by)
        record = replace(record, pid=100 + len(self.daemons))
        daemon = Talking(record)
        if not daemon.lock.take():
            return
        self.daemons.append(daemon)
        end = daemon.keeping.end

        def ends(reason: StopReason = StopReason.ASKED) -> None:
            self.stops.append(reason)
            end(reason)

        daemon.keeping.end = ends
        daemon.start()
        bootstrap.write_daemon(record)

        def close() -> None:
            daemon.loop.join()
            daemon.keeping.end = end
            daemon.close()

        self._ends.append(threading.Thread(target=close, daemon=True))
        self._ends[-1].start()

    def close(self) -> None:
        for daemon in self.daemons:
            daemon.keeping.end()
        for thread in self._ends:
            thread.join(SOON)
            assert not thread.is_alive()


@pytest.fixture()
def releases(short_runtime_dir, monkeypatch) -> Iterator[Releases]:
    if os.name != "posix":
        pytest.skip("Windows has no channel to the daemon")
    limits = ("FIND", "REPLACE", "START", "HANDSHAKE", "CALL")
    for limit in limits:
        monkeypatch.setattr(mcp, f"{limit}_SECONDS", float(SOON))
    made = Releases()
    yield made
    made.close()


def _at_once(calls: Sequence[Callable[[], object]]) -> None:
    """Make each of *calls* on a thread of its own, all at one moment."""
    together = threading.Barrier(len(calls))
    done: list[Future[None]] = [Future() for _call in calls]

    def run(call: Callable[[], object], end: Future[None]) -> None:
        together.wait(SOON)
        try:
            call()
        except BaseException as exc:
            end.set_exception(exc)
        else:
            end.set_result(None)

    for call, end in zip(calls, done, strict=True):
        threading.Thread(target=run, args=[call, end], daemon=True).start()
    for end in done:
        end.result(2 * SOON)


class TestTwoReleases:
    """Programs of two releases beside a real socket and a real lock."""

    def program(self, releases: Releases, version: str) -> McpDaemon:
        return McpDaemon(
            bootstrap.read_daemon,
            bootstrap.build_channel,
            bootstrap.build_daemon_lock().taken,
            start=lambda: releases.start(version),
            version=version,
            replaces=True,
        )

    def test_four_open_programs_give_one_replacement(self, releases) -> None:
        releases.start(OLD)
        programs = [self.program(releases, NEW) for _program in range(4)]
        old = self.program(releases, OLD)
        assert old.status().version == OLD
        _at_once([program.status for program in programs])
        for program in (*programs, old):
            assert program.status().version == NEW
        assert len(releases.daemons) == 2
        assert set(releases.stops) == {StopReason.REPLACED}

    def test_an_old_service_answers_each_of_twenty_programs(self, releases) -> None:
        releases.start(OLD, by="service")
        for _search in range(20):
            program = self.program(releases, NEW)
            assert program.status().version == OLD
            assert program.old_service == OLD
        assert (len(releases.daemons), releases.stops) == (1, [])


class TestTheDaemonOfTheUser:
    """Verify what ``bootstrap.build_daemon()`` finds, with a real lock."""

    def test_it_finds_a_daemon_by_its_record(
        self, talking: Talking, build_daemon, monkeypatch
    ) -> None:
        address = str(bootstrap.daemon_socket())
        bootstrap.write_daemon(replace(RECORD, address=address))
        # A cron job has no runtime directory.
        monkeypatch.delenv("XDG_RUNTIME_DIR")
        assert build_daemon().status().pid == 42

    def test_settings_of_another_directory_get_no_daemon(
        self, talking: Talking, build_daemon, tmp_path: Path
    ) -> None:
        from ish.settings import Settings

        address = str(bootstrap.daemon_socket())
        bootstrap.write_daemon(replace(RECORD, address=address))
        with pytest.raises(NoDaemon) as absent:
            build_daemon(Settings(cache_dir=str(tmp_path))).status()
        assert absent.value.kind is Absence.ELSEWHERE
        assert absent.value.fields["own"] == str(tmp_path.resolve())

    def test_a_link_to_the_directory_of_the_daemon_is_that_directory(
        self, talking: Talking, build_daemon, tmp_path: Path
    ) -> None:
        """The daemon gives its directory with each link followed."""
        from ish.settings import Settings

        link = tmp_path / "link"
        link.symlink_to(RECORD.index)
        address = str(bootstrap.daemon_socket())
        bootstrap.write_daemon(replace(RECORD, address=address))
        assert build_daemon(Settings(cache_dir=str(link))).status().pid == 42

    @pytest.mark.parametrize(
        ("option", "version"), [("auto", "9999.0.0"), ("never", OLD)]
    )
    def test_the_option_never_replaces_no_daemon(
        self, releases, build_daemon, monkeypatch, option: str, version: str
    ) -> None:
        class Starter:
            allowed = option != "never"

            def start(self) -> None:
                releases.start("9999.0.0")

        monkeypatch.setattr(_mcp, "VERSION", "9999.0.0")
        releases.start(OLD)
        assert build_daemon(starter=Starter()).status().version == version
        # A program that only looks replaces none either.
        assert build_daemon().status().version == version

    def test_an_update_does_not_change_the_version_of_an_open_program(
        self, releases, build_daemon, monkeypatch
    ) -> None:
        """A window builds a client for each tree, also after the update.

        Its code is the older one, so it goes with the older daemon.
        """

        class Starter:
            allowed = True

            def start(self) -> None:
                releases.start(NEW)

        monkeypatch.setattr(_mcp, "VERSION", OLD)
        monkeypatch.setattr(_mcp, "version", lambda _name: NEW)
        releases.start(OLD)
        assert build_daemon(starter=Starter()).status().version == OLD
        assert releases.stops == []
        assert _mcp.opening()["clientInfo"]["version"] == OLD

    @pytest.mark.parametrize("found", [None, PackageNotFoundError("ish")])
    def test_a_program_with_no_install_has_no_version(self, monkeypatch, found) -> None:
        """Python 3.12 gives None for metadata that a tool has half written."""

        def version(_name: str) -> str | None:
            if found is not None:
                raise found
            return None

        monkeypatch.setattr(_mcp, "version", version)
        assert _mcp.installed_version() == "unknown"

    def test_a_held_lock_and_a_free_one(self, build_daemon, monkeypatch) -> None:
        monkeypatch.setattr(mcp, "FIND_SECONDS", 0.0)
        kinds = []
        lock = bootstrap.build_daemon_lock()
        for held in (False, True):
            if held:
                assert lock.take()
            with pytest.raises(NoDaemon) as absent:
                build_daemon().status()
            kinds.append(absent.value.kind)
        lock.free()
        first = Absence.NONE if os.name == "posix" else Absence.BLOCKED
        second = Absence.UNREACHABLE if os.name == "posix" else Absence.BLOCKED
        assert kinds == [first, second]

    def test_on_windows_ish_has_no_channel(self, build_daemon, monkeypatch) -> None:
        monkeypatch.setattr(bootstrap, "on_windows", lambda: True)
        with pytest.raises(NoDaemon) as absent:
            build_daemon().status()
        assert absent.value.kind is Absence.BLOCKED
        assert absent.value.fields["obstacle"] == "platform"

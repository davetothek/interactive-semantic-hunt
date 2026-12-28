"""Test each call and each notification of the daemon, over a real channel."""

import json
import queue
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.ports import daemon as messages
from ish.application.ports.daemon import (
    Phase,
    Problem,
    ProblemKind,
    TreeState,
    state_of,
)
from ish.application.progress import EMBED, Progress
from ish.interfaces.daemon import tools
from tests.unit.interfaces.daemon.talking import RECORD, SOON, Held, Talking

# A path of Windows is absolute only with a drive.
ONE, TWO = Path("/p/one").absolute(), Path("/p/two").absolute()
SECRET = "hunter2"


def test_the_handshake_says_which_daemon_answers(talking: Talking) -> None:
    hello = talking.program().hello
    assert hello["serverInfo"] == {"name": "ish-daemon", "version": "1.2.3"}
    assert hello["_meta"] == {
        "control": messages.CONTROL,
        "index": str(RECORD.index),
        "pid": 42,
        "prefix": "/venv",
        "started_by": "person",
    }


class TestWatch:
    def test_it_gives_the_state_and_then_each_later_one(self, talking: Talking) -> None:
        talking.knows(ONE)
        program = talking.program()
        (state,) = program.call("watch", trees=[str(ONE)])["trees"]
        assert state_of(state) == TreeState(ONE)
        ended = program.until(messages.REFRESHED)
        assert ended["tree"] == str(ONE) and ended["changed"] == 0
        assert {method for method, _params in program.told} == {messages.STATE}
        last = state_of(program.told[-1][1]["state"])
        assert (last.phase, last.checked) == (Phase.IDLE, ended["checked"])

    def test_a_round_that_fails_is_a_problem_told_once(self, talking: Talking) -> None:
        talking.knows(ONE)
        left = Progress("left", left={ONE: "Cannot."})
        talking.indexer.refreshes[ONE] = lambda on_step: on_step(left)
        program = talking.program()
        program.call("watch", trees=[str(ONE)])
        problem = {"tree": str(ONE), "kind": "left", "text": "Cannot."}
        assert program.until(messages.PROBLEM) == problem
        # The reply tells another program of it.
        other = talking.program()
        (told,) = other.call("watch", trees=[str(ONE)])["trees"]
        assert told["problem"] == {"kind": "left", "text": "Cannot."}
        for number in (1, 2):
            (state,) = talking.board.states([ONE])
            talking.board.post(replace(state, done=number))
            while other.until(messages.STATE)["state"]["done"] != number:
                """A state of the round can come late."""
        assert messages.PROBLEM not in [method for method, _params in other.told]
        talking.indexer.refreshes.clear()
        # The states of the next round repeat the problem of this one.
        talking.keeping.refresh([ONE])
        program.until(messages.REFRESHED)
        assert messages.PROBLEM not in [method for method, _params in program.told]

    def test_a_second_watch_adds_a_tree(self, talking: Talking) -> None:
        talking.knows(ONE, TWO)
        program = talking.program()
        program.call("watch", trees=[str(ONE)])
        program.until(messages.REFRESHED)
        program.call("watch", trees=[str(TWO), str(TWO)])
        assert program.until(messages.REFRESHED)["tree"] == str(TWO)

    def test_the_end_of_a_round_is_told_once(self, talking: Talking) -> None:
        talking.knows(ONE)
        program = talking.program()
        program.call("watch", trees=[str(ONE)])
        checked = program.until(messages.REFRESHED)["checked"]
        program.told.clear()
        for number in (1, 2):
            talking.board.post(TreeState(ONE, checked=checked, done=number))
            while program.until(messages.STATE)["state"]["done"] != number:
                """A state of the round can come late."""
        assert {method for method, _params in program.told} <= {messages.STATE}

    @pytest.mark.parametrize("known", [None, 5.0])
    def test_a_round_that_ends_in_the_tick_of_the_watch_is_told(
        self, known: float | None
    ) -> None:
        """The clock of Windows stands still for some milliseconds.

        An end that the daemon knew before the watch is no news, also in that tick.
        """
        made = Talking()
        made.board.post(TreeState(ONE, checked=known))
        control = tools.Control(made.keeping, made.board, RECORD)
        sent: queue.SimpleQueue[tools.Message] = queue.SimpleQueue()
        calls = tools.ControlTools(control, sent.put, wall=lambda: 5.0)
        calls.replied()
        watch = {"name": "watch", "arguments": {"trees": [str(ONE)]}}
        line = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": watch}
        assert calls.server().handle_line(json.dumps(line)) is not None
        calls.replied()
        news = (3,) if known else (1, 3)
        # An end before the watch is no news. The next one is, and only once.
        for number, checked in enumerate((4.9, 5.0, 5.0, 6.0)):
            made.board.post(TreeState(ONE, checked=checked, done=number))
            told = sent.get(timeout=SOON)
            assert told["params"]["state"]["done"] == number
            if number in news:
                ended = sent.get(timeout=SOON)
                assert ended["method"] == messages.REFRESHED
                assert ended["params"]["checked"] == checked
        calls.close()
        assert sent.empty()

    def test_a_state_waits_for_the_reply_and_for_nothing_after_the_end(
        self, monkeypatch
    ) -> None:
        """An older state after a newer one would be the last that a program gets."""
        made = Talking()
        control = tools.Control(made.keeping, made.board, RECORD)
        sent: list[tools.Message] = []
        threads: list[threading.Thread] = []
        begins = tools.on_a_thread
        monkeypatch.setattr(
            tools, "on_a_thread", lambda *given: threads.append(begins(*given))
        )
        calls = tools.ControlTools(control, sent.append)
        waits, held = threading.Event(), []
        real = calls._replied.wait

        def wait() -> None:
            held.append((calls._replied.is_set(), list(sent)))
            waits.set()
            assert real(SOON)

        monkeypatch.setattr(calls._replied, "wait", wait)
        # The handshake had its reply.
        calls.replied()
        watch = {"name": "watch", "arguments": {"trees": [str(ONE)]}}
        line = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": watch}
        assert calls.server().handle_line(json.dumps(line)) is not None
        made.board.post(TreeState(ONE, done=1))
        assert waits.wait(SOON)
        assert held == [(False, [])]
        # The program leaves before it gets the reply.
        calls.close()
        threads[0].join(SOON)
        assert not threads[0].is_alive()

    def test_an_unwatch_ends_the_use_and_the_notifications(
        self, talking: Talking, monkeypatch
    ) -> None:
        ends: list[list[Path]] = []
        monkeypatch.setattr(talking.keeping, "end_use", ends.append)
        talking.knows(ONE, TWO)
        program = talking.program()
        program.call("watch", trees=[str(ONE), str(TWO)])
        program.until(messages.REFRESHED)
        program.until(messages.REFRESHED)
        assert program.call("unwatch", trees=[str(ONE)]) == {}
        assert ends == [[ONE]]
        program.told.clear()
        for tree in (ONE, TWO):
            talking.board.post(TreeState(tree, chunks_changed=7))
        state = program.until(messages.STATE)["state"]
        while state["chunks_changed"] != 7:
            state = program.until(messages.STATE)["state"]
        assert state["tree"] == str(TWO)

    def test_a_watch_after_an_unwatch_tells_only_what_comes_after_it(
        self, talking: Talking
    ) -> None:
        """The reply of the second watch has the check and the problem before it."""
        talking.knows(ONE)
        program = talking.program()
        program.call("watch", trees=[str(ONE)])
        program.until(messages.REFRESHED)
        program.call("unwatch", trees=[str(ONE)])
        cannot = Problem(ProblemKind.OTHER, {"said": "Cannot."})
        ended = TreeState(ONE, checked=time.time(), problem=cannot)
        talking.board.post(ended)
        (state,) = program.call("watch", trees=[str(ONE)])["trees"]
        assert (state["checked"], state["problem"]["text"]) == (
            ended.checked,
            "Cannot.",
        )
        program.told.clear()
        talking.board.post(replace(ended, done=1))
        while program.until(messages.STATE)["state"]["done"] != 1:
            """A state of the round can come late."""
        # What an end adds comes after its state, so one more state shows it.
        talking.board.post(replace(ended, done=2))
        while program.until(messages.STATE)["state"]["done"] != 2:
            """A state of the round can come late."""
        assert {method for method, _params in program.told} <= {messages.STATE}


class TestIndex:
    def test_it_sends_its_steps_and_replies_after_the_round(
        self, talking: Talking, monkeypatch
    ) -> None:
        # Each step comes when it happens, and not after a silence.
        monkeypatch.setattr(tools, "PROGRESS_SECONDS", SOON * 2)
        talking.knows(ONE)
        step = Progress(EMBED, 3, 9)
        talking.indexer.refreshes[ONE] = held = Held()
        program = talking.program()
        number = program.start("index", token="mine", trees=[str(ONE)])
        assert held.began.wait(SOON)
        # The state of the start and this one are the same tree, so take one first.
        params = program.until(messages.PROGRESS)
        assert params["progressToken"] == "mine"
        assert state_of(params["_meta"]["state"]).tree == ONE
        state = TreeState(ONE, Phase.REFRESHING, step.stage, step.done, step.total)
        talking.board.post(state)
        while params["message"] != EMBED:
            params = program.until(messages.PROGRESS)
        assert (params["progress"], params["total"]) == (3, 9)
        held.goes_on.set()
        (end,) = program.reply(number)["result"]["_meta"]["trees"]
        assert state_of(end).checked is not None
        assert talking.indexer.jobs[0].create and not talking.indexer.jobs[0].reindex

    def test_a_call_with_no_token_gets_steps_without_one(
        self, talking: Talking
    ) -> None:
        talking.knows(ONE)
        program = talking.program()
        program.call("index", trees=[str(ONE)], create=False, reindex=True)
        assert {params["progressToken"] for _method, params in program.told} == {None}
        assert talking.indexer.jobs[0].reindex

    def test_a_tree_that_nothing_knows_gets_an_answer(self, talking: Talking) -> None:
        talking.indexer.plans[ONE] = None
        (end,) = talking.program().call("index", trees=[str(ONE)])["trees"]
        text = "It is not a directory."
        assert end["problem"] == {"kind": "other", "text": text}

    def test_it_can_return_at_once(self, talking: Talking) -> None:
        talking.knows(ONE)
        talking.indexer.refreshes[ONE] = held = Held()
        program = talking.program()
        (state,) = program.call("index", trees=[str(ONE)], wait=False)["trees"]
        # The round ends with a check or with a problem.
        assert (state["checked"], state["problem"]) == (None, None)
        assert held.began.wait(SOON)
        held.goes_on.set()

    @pytest.mark.parametrize(("seconds", "times"), [(SOON * 2, 1), (0.0, 3)])
    def test_a_tree_waits_until_its_plan(
        self, talking: Talking, monkeypatch, seconds: float, times: int
    ) -> None:
        """A program with no word could not tell that the daemon had its call.

        The first word comes at once, and each later one says the same.
        """
        monkeypatch.setattr(tools, "PROGRESS_SECONDS", seconds)
        talking.knows(ONE)
        goes_on, plan = threading.Event(), talking.indexer.plan

        def held(*given, **named):
            assert goes_on.wait(SOON)
            return plan(*given, **named)

        monkeypatch.setattr(talking.indexer, "plan", held)
        program = talking.program()
        number = program.start("index", trees=[str(ONE)])
        for _again in range(times):
            state = state_of(program.until(messages.PROGRESS)["_meta"]["state"])
            assert (state.tree, state.phase) == (ONE, Phase.WAITING)
        goes_on.set()
        (end,) = program.reply(number)["result"]["_meta"]["trees"]
        assert (state_of(end).phase, state_of(end).problem) == (Phase.IDLE, None)

    def test_it_is_never_silent_for_long(self, talking: Talking, monkeypatch) -> None:
        monkeypatch.setattr(tools, "PROGRESS_SECONDS", 0.0)
        talking.knows(ONE)
        talking.indexer.refreshes[ONE] = held = Held()
        program = talking.program()
        number = program.start("index", trees=[str(ONE)])
        assert held.began.wait(SOON)
        # One round posts few states, so most of these repeat the last one.
        for _again in range(20):
            assert program.until(messages.PROGRESS)
        held.goes_on.set()
        program.reply(number)

    def test_a_caller_that_leaves_ends_no_round(
        self, talking: Talking, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(tools, "PROGRESS_SECONDS", 0.0)
        gone = threading.Event()
        drop = talking.serving._drop

        def dropped(connection) -> None:
            drop(connection)
            gone.set()

        monkeypatch.setattr(talking.serving, "_drop", dropped)
        talking.knows(ONE)
        talking.indexer.refreshes[ONE] = held = Held()
        program = talking.program()
        program.start("index", trees=[str(ONE)])
        assert held.began.wait(SOON)
        program.channel.close()
        assert gone.wait(SOON)
        held.goes_on.set()
        other = talking.program()
        while other.call("status", trees=[str(ONE)])["trees"][0]["checked"] is None:
            """The round ends on a thread of its own."""
        assert talking.indexer.visited == [ONE]
        # A program that leaves is no failure.
        assert caplog.messages == []


class TestStatus:
    def test_it_says_which_daemon_runs_and_starts_no_round(
        self, talking: Talking
    ) -> None:
        program = talking.program()
        found = program.call("status", trees=[str(ONE)], newer="ignored")
        state = messages.daemon_of(found["daemon"], [])
        assert (state.version, state.pid, state.log) == ("1.2.3", 42, None)
        assert (state.started, state.index) == (5.5, Path("/data/ish"))
        assert [state_of(tree) for tree in found["trees"]] == [TreeState(ONE)]
        assert talking.indexer.asked == []

    def test_with_no_tree_it_gives_each_index_that_the_daemon_knows(
        self, talking: Talking
    ) -> None:
        talking.knows(ONE)
        program = talking.program()
        assert program.call("status")["trees"] == []
        program.call("index", trees=[str(ONE)])
        for given in ({}, {"trees": None}):
            (state,) = program.call("status", **given)["trees"]
            assert state["tree"] == str(ONE)


class TestAWrongArgument:
    @pytest.mark.parametrize(
        ("name", "given", "names"),
        [
            ("watch", {}, "trees"),
            ("watch", {"trees": SECRET}, "trees"),
            ("unwatch", {"trees": [7]}, "trees"),
            ("index", {"trees": [f"relative/{SECRET}"]}, "trees"),
            ("status", {"trees": [f"/p/../{SECRET}"]}, "trees"),
            ("index", {"trees": [], "create": SECRET}, "create"),
            ("index", {"trees": [], "reindex": 1}, "reindex"),
            ("index", {"trees": [], "wait": None}, "wait"),
            ("stop", {"reason": SECRET}, "reason"),
            ("stop", {"reason": [SECRET]}, "reason"),
            ("status", [SECRET], "arguments"),
        ],
    )
    def test_the_error_names_it_and_shows_no_value(
        self, talking: Talking, capfd, name: str, given: object, names: str
    ) -> None:
        program = talking.program()
        reply = program.ask("tools/call", {"name": name, "arguments": given})
        result = reply["result"]
        assert result["isError"] is True
        text = result["content"][0]["text"]
        assert text.startswith(f"{names} must ")
        assert SECRET not in text + capfd.readouterr().err
        # The connection goes on.
        assert program.call("status")["trees"] == []


def test_the_status_names_the_log_file() -> None:
    made, sent = Talking(), []
    log = Path("/state/ish/daemon.log")
    control = tools.Control(made.keeping, made.board, RECORD, log)
    assert tools.ControlTools(control, sent.append)._status({})["daemon"]["log"] == str(
        log
    )


class TestStop:
    @pytest.mark.parametrize(
        ("given", "reason"), [({}, "asked"), ({"reason": "update"}, "update")]
    )
    def test_it_replies_and_then_each_program_hears_the_reason(
        self, talking: Talking, given: dict[str, str], reason: str
    ) -> None:
        other, program = talking.program(), talking.program()
        assert program.call("stop", **given) == {}
        for each in (other, program):
            (last,) = each.rest()
            assert last["method"] == messages.STOPPING
            assert last["params"] == {"reason": reason}
        talking.loop.join(SOON)
        assert not talking.loop.is_alive()

    @pytest.mark.parametrize("reason", ["idle", "moved", "failed"])
    def test_a_reason_that_the_daemon_finds_itself_is_refused(
        self, talking: Talking, reason: str
    ) -> None:
        program = talking.program()
        asked = {"name": "stop", "arguments": {"reason": reason}}
        result = program.ask("tools/call", asked)["result"]
        (said,) = result["content"]
        assert result["isError"]
        assert said["text"] == "reason must be one of asked, update, replaced."

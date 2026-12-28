"""The daemon with a fake indexer behind a real socket, and a program that calls it."""

import json
import threading
from functools import partial
from pathlib import Path
from typing import Any

from ish import bootstrap
from ish.application.board import Board
from ish.application.keeping import Keeping
from ish.application.ports.channel import Channel, ChannelClosed, DaemonRecord
from ish.application.ports.indexer import Owner, Plan, StepCallback
from ish.interfaces.daemon import _enter
from ish.interfaces.daemon.serving import Entrance, Serving
from tests.unit.application.test_keeping import FakeIndexer, FakeWatchList

SOON = 60
"""How long a test waits for what must come. No machine needs that long."""

RECORD = DaemonRecord("", 42, "1.2.3", "/venv", Path("/data/ish"), 5.5, "person")


class Held:
    """A round that waits in the middle, until the test lets it end."""

    def __init__(self) -> None:
        self.began = threading.Event()
        self.goes_on = threading.Event()

    def __call__(self, _on_step: StepCallback) -> None:
        self.began.set()
        assert self.goes_on.wait(SOON)


class Talking:
    """What ``main()`` builds, with the loop on a thread and a fake indexer."""

    def __init__(self, record: DaemonRecord = RECORD) -> None:
        self.indexer = FakeIndexer()
        self.board = Board()
        self.keeping = Keeping([self.indexer] * 2, self.board, FakeWatchList())
        self.lock = bootstrap.build_daemon_lock()
        self.serving = Serving(self.keeping, self.board, record)
        self.entrance = Entrance(
            partial(
                _enter,
                partial(bootstrap.build_doorway, self.lock),
                self.lock.held,
                record,
            ),
            self.serving.admit,
            lambda: None,
        )
        self.loop = threading.Thread(
            target=self.keeping.run, args=[self.serving.leave], daemon=True
        )
        self.programs: list[Program] = []

    def start(self) -> None:
        self.entrance.open()
        self.loop.start()

    def knows(self, *trees: Path, checked: float | None = None) -> None:
        """Let the fake find the index of each of *trees*."""
        for tree in trees:
            owner = Owner(tree, None, 1000.0, checked)
            self.indexer.plans[tree] = Plan(tree, (owner,), interval=1000.0)

    def program(self, channel: Channel | None = None) -> "Program":
        """Connect one more program, which made its handshake."""
        made = self.stranger(channel)
        made.hello = made.ask("initialize", {})["result"]
        return made

    def stranger(self, channel: Channel | None = None) -> "Program":
        """Connect one more program, which said nothing yet."""
        if channel is None:
            record = bootstrap.read_daemon()
            assert record is not None
            channel = bootstrap.build_channel(record.address)
        self.programs.append(Program(channel))
        return self.programs[-1]

    def close(self) -> None:
        for program in self.programs:
            program.channel.close()
        self.keeping.end()
        self.loop.join(SOON)
        self.entrance.close()
        self.serving.close()
        self.lock.free()
        assert not self.loop.is_alive()


class Program:
    """A program that talks to the daemon. *told* gets each notification."""

    def __init__(self, channel: Channel) -> None:
        self.channel = channel
        self.hello: dict[str, Any] = {}
        self.told: list[tuple[str, dict[str, Any]]] = []
        self._last = 0

    def next(self) -> dict[str, Any]:
        """Return the next message, which must come."""
        line = self.channel.receive(SOON)
        assert line is not None
        return json.loads(line)

    def send(self, method: str, params: object) -> int:
        self._last += 1
        message = {"id": self._last, "method": method, "params": params}
        self.channel.send(json.dumps({"jsonrpc": "2.0", **message}))
        return self._last

    def reply(self, number: int | None) -> dict[str, Any]:
        """Return the reply with *number*. Keep each notification before it."""
        while "method" in (message := self.next()):
            self.told.append((message["method"], message["params"]))
        assert message["id"] == number
        return message

    def ask(self, method: str, params: object) -> dict[str, Any]:
        return self.reply(self.send(method, params))

    def start(self, name: str, token: object = None, **given) -> int:
        """Send a call, and wait for nothing."""
        params = {"name": name, "arguments": given}
        if token is not None:
            params["_meta"] = {"progressToken": token}
        return self.send("tools/call", params)

    def call(self, name: str, token: object = None, **given) -> dict[str, Any]:
        """Return all that the reply to one call holds."""
        result = self.reply(self.start(name, token, **given))["result"]
        assert result["isError"] is False
        return result["_meta"]

    def until(self, method: str) -> dict[str, Any]:
        """Return the next notification of *method*, and keep those before it."""
        while (message := self.next())["method"] != method:
            self.told.append((message["method"], message["params"]))
        return message["params"]

    def rest(self) -> list[dict[str, Any]]:
        """Return each message until the daemon closes the channel."""
        messages = []
        while True:
            try:
                messages.append(self.next())
            except ChannelClosed:
                return messages

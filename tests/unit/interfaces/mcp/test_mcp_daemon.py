"""Test what ``ish-mcp`` asks the daemon, and what a reply says of an old index."""

import json
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.channel import Unreachable
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.progress import EMBED, READ
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.server import NOT_ANSWERED, IshTools
from ish.interfaces.protocol import Server
from ish.interfaces.python import api
from ish.interfaces.python.api import Ish
from ish.settings import ConfigError, Settings
from tests.aged import (
    CASES,
    Case,
    age,
    arrange,
    daemon_of_the_test,
    each_text,
    indexed,
    join_uses,
    old_tree,
    write,
)
from tests.config_files import of_the_user
from tests.unit.interfaces.mcp.test_mcp_idle import Clock

__all__ = ["old_tree"]

LONG = 30


@pytest.fixture()
def here(old_tree: Path) -> Iterator[IshTools]:
    made = IshTools(Settings(), old_tree)
    yield made
    made.close()


@pytest.fixture()
def over_http(old_tree: Path) -> Iterator[IshTools]:
    made = IshTools(Settings(), old_tree, over_http=True)
    yield made
    made.close()


def _call(tools: IshTools, name: str, arguments: dict[str, object]) -> dict:
    """Return the result of a call as a client reads it."""
    reply = Server("ish", "0", tools.tools()).handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert reply is not None
    return reply["result"]


def _text(result: dict) -> str:
    return result["content"][0]["text"]


class TestTheAgeInAReply:
    @each_text
    def test_the_second_answer_says_what_the_daemon_said(
        self, case: Case, here: IshTools, old_tree: Path
    ) -> None:
        """The first one waits for no daemon, so it gives the age alone."""
        text = arrange(case, old_tree)
        first = here.search({"query": "first"})
        assert "checked 3 h ago" in first or "can be incomplete" in first
        join_uses()
        again = here.search({"query": "first"})
        assert text in again.meta["note"]
        assert again.splitlines()[-1] == again.meta["note"]
        assert again.meta["results"] == [again.splitlines()[0]]

    @each_text
    def test_over_http_each_one_is_one_text(
        self, case: Case, over_http: IshTools, old_tree: Path
    ) -> None:
        """A client reads no path, no process, no version, and no reason."""
        arrange(case, old_tree)
        said = (
            "The index was checked 3 h ago."
            if case.checked
            else "The index has no complete check on record, so it can be incomplete."
        )
        for _ in range(2):
            found = _call(over_http, "search_code", {"query": "first"})
            assert found["_meta"]["note"] == said
            for name, given in (("sources", {"query": "first"}), ("list", {})):
                given = given or {"kind": "types"}
                assert json.loads(_text(_call(over_http, name, given)))["note"] == said
            join_uses()

    @each_text
    def test_over_http_a_status_gives_no_problem(
        self, case: Case, over_http: IshTools, old_tree: Path
    ) -> None:
        arrange(case, old_tree)
        shown = _text(_call(over_http, "index_status", {}))
        assert "problem" not in shown
        kept = [f"Index for {old_tree}", "  refreshing: ", "  checked  : "]
        for line, start in zip(shown.splitlines(), kept, strict=False):
            assert line.startswith(start)
        rest = shown.replace(f"Index for {old_tree}", "")
        assert str(old_tree) not in rest
        assert "process" not in rest

    def test_over_http_an_old_service_is_no_age_of_a_current_index(
        self, over_http: IshTools, old_tree: Path
    ) -> None:
        CASES["T12"].says(daemon_of_the_test(), old_tree)
        for _ in range(2):
            found = _call(over_http, "search_code", {"query": "first"})
            assert "note" not in found["_meta"]
            join_uses()

    def test_an_answer_that_is_old_leaves_nothing_out(
        self, over_http: IshTools, old_tree: Path
    ) -> None:
        """``ish remote ask`` calls an answer partial by this field."""
        age(old_tree)
        reply = json.loads(over_http.sources({"query": "first"}))
        assert reply["note"] == "The index was checked 3 h ago."
        assert reply["complete"] is True


class TestAPoll:
    """What ``index_status`` says of the daemon."""

    @pytest.fixture()
    def source(self, old_tree: Path) -> Path:
        source = indexed(old_tree.parent / "source", "one")
        of_the_user(Settings(sources=(f"beside={source}",)))
        return source

    def test_a_refresh_of_a_source_shows(self, old_tree: Path, source: Path) -> None:
        """An editor ends its watch at ``no``."""
        runs = TreeState(source, Phase.REFRESHING, EMBED, done=3, total=9)
        daemon_of_the_test().says[source] = runs
        shown = _shown(old_tree)
        assert "  refreshing: Refreshing 2 of 2: source, Embedded 3 of 9" in shown
        assert "problem  :" not in shown

    def test_a_refresh_of_a_source_that_failed_shows(
        self, old_tree: Path, source: Path
    ) -> None:
        problem = Problem(ProblemKind.OTHER, {"said": "It went wrong."})
        daemon_of_the_test().says[source] = TreeState(source, problem=problem)
        shown = _shown(old_tree)
        assert f"  problem  : {source}: It went wrong.\n" in shown
        assert "  refreshing: no\n" in shown

    def test_a_first_index_shows_beside_a_source(
        self, old_tree: Path, source: Path
    ) -> None:
        bare = old_tree.parent / "bare"
        write(bare, "two")
        runs = TreeState(bare, Phase.REFRESHING, READ, done=3, total=9)
        daemon_of_the_test().says[bare] = runs
        shown = _shown(bare)
        assert "  refreshing: Refreshing 1 of 2: bare, Reading 3 of 9" in shown

    def test_a_parent_of_one_index_waits_for_that_one_alone(
        self, old_tree: Path
    ) -> None:
        """Nobody builds an index of the parent."""
        runs = TreeState(old_tree, Phase.REFRESHING, READ, done=3, total=9)
        daemon_of_the_test().says[old_tree] = runs
        shown = _shown(old_tree.parent)
        assert "  refreshing: Reading 3 of 9 files\n" in shown

    def test_a_source_that_changed_is_counted_again(
        self, here: IshTools, old_tree: Path, source: Path
    ) -> None:
        """The number of chunks stays, so only the index of the source tells."""
        assert "  languages: 2 python\n" in here.index_status({})
        (source / "one.py").unlink()
        (source / "one.md").write_text("# One\n\nText.\n")
        with Ish(source) as ish:
            ish.index()
        assert "  languages: 1 markdown, 1 python\n" in here.index_status({})

    def test_over_http_the_step_names_no_tree(
        self, old_tree: Path, source: Path
    ) -> None:
        runs = TreeState(source, Phase.REFRESHING, READ, done=3, total=9)
        daemon_of_the_test().says[source] = runs
        shown = _shown(old_tree, over_http=True)
        assert "  refreshing: Reading 3 of 9 files\n" in shown

    def test_no_daemon_is_no_problem(self, here: IshTools) -> None:
        """The next search starts one."""
        assert "problem  :" not in here.index_status({})

    @pytest.mark.parametrize("kind", [Absence.SILENT, Absence.UNREACHABLE])
    def test_a_daemon_that_hangs_is_asked_once_a_minute(
        self, old_tree: Path, kind: Absence, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each question takes seconds, and a search waits for it on stdio."""
        clock, daemon, polls = Clock(), daemon_of_the_test(), []
        real = daemon.status
        monkeypatch.setattr(daemon, "status", lambda t: polls.append(1) or real(t))
        daemon.absent = NoDaemon(kind, {"pid": "42"})
        tools = IshTools(Settings(), old_tree, clock=clock)
        try:
            for _ in range(3):
                assert "(process 42)" in tools.index_status({})
            assert len(polls) == 1
            clock.now += 60
            tools.index_status({})
            assert len(polls) == 2
            daemon.runs()
            # A request that it took says that it answers again.
            tools.refresh({})
            assert "problem  :" not in tools.index_status({})
            assert len(polls) == 3
        finally:
            tools.close()

    def test_another_daemon_is_asked_at_once(
        self, here: IshTools, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A search can have started it, and an editor ends its watch at ``no``."""
        records: list[object] = ["the old one"]

        def read() -> object:
            if records[0] is None:
                raise Unreachable("denied", old_tree)
            return records[0]

        monkeypatch.setattr(bootstrap, "read_daemon", read)
        daemon = daemon_of_the_test()
        daemon.absent = NoDaemon(Absence.SILENT, {"pid": "42"})
        assert "(process 42)" in here.index_status({})
        daemon.runs()
        daemon.says[old_tree] = TreeState(old_tree, Phase.WAITING)
        assert "(process 42)" in here.index_status({})
        for record in ("the new one", None):
            records[0] = record
            shown = here.index_status({})
            assert "problem  :" not in shown
            assert "refreshing: no" not in shown

    def test_a_daemon_that_starts_shows_in_the_next_poll(
        self, here: IshTools, old_tree: Path
    ) -> None:
        daemon = daemon_of_the_test()
        assert "  refreshing: no\n" in here.index_status({})
        daemon.runs()
        daemon.says[old_tree] = TreeState(old_tree, Phase.WAITING)
        assert "  refreshing: no\n" not in here.index_status({})


def _shown(tree: Path, *, over_http: bool = False) -> str:
    """Return what ``index_status`` of a new server says of *tree*."""
    daemon_of_the_test().runs()
    tools = IshTools(Settings(), tree, over_http=over_http)
    try:
        return tools.index_status({})
    finally:
        tools.close()


def test_the_answer_after_a_request_names_the_refresh(
    here: IshTools, old_tree: Path
) -> None:
    runs = TreeState(old_tree, Phase.REFRESHING, READ, done=3, total=9)
    daemon_of_the_test().says[old_tree] = runs
    here.refresh({})
    said = here.search({"query": "first"}).meta["note"]
    assert "refreshes the index" in said
    assert "reading 3 of 9 files" in said


class TestAUseOfAnIndex:
    def test_each_index_is_named_once_a_minute(
        self, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Two sessions of one server read the same index."""
        now = [1000.0]
        monkeypatch.setattr(api.time, "monotonic", lambda: now[0])
        other = indexed(old_tree.parent / "other", "one")
        write(old_tree / "inside", "two")
        daemon = daemon_of_the_test()
        tools = IshTools(Settings(), old_tree)
        try:
            for path in (old_tree, old_tree / "inside", old_tree.parent, old_tree):
                tools.search({"query": "first", "path": str(path)})
                join_uses()
            assert daemon.watched == [[old_tree], [other]]
            now[0] += 60
            tools.search({"query": "first"})
            join_uses()
            assert daemon.watched == [[old_tree], [other], [old_tree]]
        finally:
            tools.close()

    def test_a_silent_daemon_holds_back_no_answer(
        self, here: IshTools, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        daemon, answers = daemon_of_the_test(), threading.Event()
        real, threads = daemon.watch, []

        def watch(trees: Sequence[Path]) -> list[TreeState]:
            threads.append(threading.current_thread().name)
            assert answers.wait(LONG)
            return real(trees)

        monkeypatch.setattr(daemon, "watch", watch)
        try:
            assert "first.py" in here.search({"query": "first"})
            assert "first.py" in here.list_chunks({})
        finally:
            answers.set()
        join_uses()
        assert threads == ["ish-use"]

    def test_each_connection_ends_with_its_call(
        self, here: IshTools, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        daemon, opened, closed = daemon_of_the_test(), [], []
        daemon.runs()

        def build(*_given: object, **_named: object):
            opened.append(1)
            return daemon

        monkeypatch.setattr(bootstrap, "build_daemon", build)
        monkeypatch.setattr(daemon, "close", lambda: closed.append(1))
        for call in (here.search, here.index_status, here.refresh):
            call({"query": "first"})
            join_uses()
            assert opened
            assert len(opened) == len(closed)
        assert len(opened) == 3

    @pytest.mark.parametrize("tool", ["index_status", "index_exists", "about"])
    def test_a_question_about_the_index_is_no_use(
        self, here: IshTools, tool: str
    ) -> None:
        getattr(here, tool)({})
        join_uses()
        daemon = daemon_of_the_test()
        assert daemon.watched == daemon.asked == []
        assert not daemon.starts


class TestOverHttp:
    @pytest.mark.parametrize(
        ("name", "given"),
        [
            ("refresh_index", {}),
            ("search_code", {"query": "first"}),
            ("sources", {"query": "first"}),
            ("list", {"kind": "types"}),
            ("list_chunks", {}),
            ("index_status", {}),
        ],
    )
    def test_a_refused_path_reaches_no_daemon(
        self, over_http: IshTools, old_tree: Path, monkeypatch, name: str, given: dict
    ) -> None:
        outside = indexed(old_tree.parent / "outside", "secret")
        monkeypatch.setattr(
            bootstrap, "build_daemon", lambda *a: pytest.fail("A daemon hears of it.")
        )
        for path in (str(outside), "../outside", str(old_tree.parent)):
            result = _call(over_http, name, {**given, "path": path})
            assert result["isError"]
            assert _text(result) == server_module.not_served(path)

    def test_a_refresh_with_no_daemon_gives_no_reason(
        self, over_http: IshTools, caplog
    ) -> None:
        daemon_of_the_test().absent = NoDaemon(Absence.UNREACHABLE, {"pid": "42"})
        result = _call(over_http, "refresh_index", {})
        assert result["isError"]
        assert _text(result) == NOT_ANSWERED
        assert "process 42" in caplog.text


def _wrong(_settings: Settings) -> None:
    raise ConfigError("Option 'daemon' has an invalid value.")


@pytest.mark.parametrize("wrong", [False, True], ids=["right", "wrong"])
def test_the_program_keeps_its_version_as_it_starts(
    old_tree: Path, monkeypatch: pytest.MonkeyPatch, wrong: bool
) -> None:
    """An update changes the version, and the modules, while the server runs.

    A wrong word in the option ``daemon`` stops no server.
    """
    order: list[str] = []
    monkeypatch.chdir(old_tree)
    daemon = daemon_of_the_test()
    monkeypatch.setattr(
        bootstrap, "build_daemon", lambda *given: order.append("daemon") or daemon
    )
    monkeypatch.setattr(
        bootstrap,
        "build_starter",
        lambda given: order.append("starter") or (_wrong(given) if wrong else None),
    )
    monkeypatch.setattr(
        server_module.StdioTransport, "serve", lambda *given: order.append("serve")
    )
    assert server_module.main([]) == 0
    assert order == ["daemon", "starter", "serve"]


MOVED = """
import json, sys
from ish.interfaces.mcp import server

class Moved:
    def find_spec(self, name, *_given):
        if name.startswith("ish."):
            raise ModuleNotFoundError(name)

def serve(_transport, handler):
    sys.meta_path.insert(0, Moved())
    for name in ("index_status", "list_chunks"):
        call = {"name": name, "arguments": {}}
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
        print(json.dumps(handler.handle_line(json.dumps(message))))

server.StdioTransport.serve = serve
sys.exit(server.main([]))
"""


def test_an_update_before_the_first_call_moves_no_module_of_a_read(
    old_tree: Path,
) -> None:
    """A host starts the server with its session, hours before it asks."""
    done = subprocess.run(
        [sys.executable, "-c", MOVED],
        cwd=old_tree,
        capture_output=True,
        text=True,
        check=True,
    )
    replies = [json.loads(line)["result"] for line in done.stdout.splitlines()]
    assert len(replies) == 2
    assert not [reply for reply in replies if reply.get("isError")], done.stderr

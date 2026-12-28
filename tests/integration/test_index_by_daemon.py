"""Test ish index over a real daemon that it starts, with a stub embedder.

The hook of the progress line runs at a step of the refresh, so no test waits for a
time. The daemon and its child are processes of their own.
"""

import os
import signal
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.daemon import mcp
from ish.adapters.starter import detached
from ish.application.ports.daemon import NoDaemon
from ish.application.ports.service_manager import ServiceState
from ish.application.progress import EMBED, Progress
from ish.interfaces import daemon_control as control
from ish.interfaces.busy import ProgressLine
from ish.interfaces.cli import main as cli
from ish.interfaces.cli import run
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.aged import age
from tests.stub_ollama import StubOllama
from tests.unit.interfaces.daemon.talking import SOON

FILES = 3

posix = pytest.mark.skipif(os.name != "posix", reason="Windows has no such signal")


class NoService:
    def state(self) -> ServiceState:
        return ServiceState(False, False, False)


@pytest.fixture()
def ollama(monkeypatch) -> Iterator[StubOllama]:
    stub = StubOllama()
    monkeypatch.setenv("OLLAMA_HOST", stub.address)
    yield stub
    stub.close()


@pytest.fixture(autouse=True)
def programs(
    short_runtime_dir, build_daemon, build_starter, monkeypatch, ollama
) -> Iterator[None]:
    """Let each program of the test find or start a real daemon, and end it."""
    monkeypatch.delenv("ISH_DAEMON")
    monkeypatch.setattr(bootstrap, "build_daemon", build_daemon)
    monkeypatch.setattr(bootstrap, "build_starter", build_starter)
    monkeypatch.setattr(
        bootstrap, "build_service_manager", lambda **_named: NoService()
    )
    for limit in ("START_SECONDS", "FIND_SECONDS", "HANDSHAKE_SECONDS", "CALL_SECONDS"):
        monkeypatch.setattr(mcp, limit, float(SOON))
    monkeypatch.setattr(control, "STOP_SECONDS", float(SOON))
    waits: list = []
    begin = detached.threading.Thread.start

    def kept(thread) -> None:
        if thread.name == "ish-daemon-end":
            waits.append(thread)
        begin(thread)

    monkeypatch.setattr(detached.threading.Thread, "start", kept)
    yield
    control.end_daemon()
    for wait in waits:
        wait.join(SOON)
    assert not any(wait.is_alive() for wait in waits)


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    root = (tmp_path / "tree").resolve()
    (root / "sub").mkdir(parents=True)
    (root / "ish.toml").write_text('git = false\ninclude = [".*[.]py$"]\n')
    for number in range(FILES):
        (root / f"m{number}.py").write_text(f"def name_{number}():\n    pass\n")
    return root


@pytest.fixture()
def at_embedding(monkeypatch) -> Callable[[Callable[[], None]], None]:
    """Give a call that sets what happens at each step that embeds."""

    def when(act: Callable[[], None]) -> None:
        def show(line: ProgressLine, step: Progress) -> None:
            if step.stage == EMBED:
                act()

        monkeypatch.setattr(ProgressLine, "show", show)

    return when


def _pid() -> int:
    record = bootstrap.read_daemon()
    assert record is not None
    return record.pid


def _documents(ollama: StubOllama) -> list[str]:
    return [text for text in ollama.asked if text.startswith("search_document")]


def test_it_starts_a_daemon_and_prints_the_count(
    tree: Path, ollama: StubOllama, capsys
) -> None:
    assert run(["index", str(tree)]) == 0
    assert capsys.readouterr().err == f"The index of {tree} holds {FILES} chunks.\n"
    pid = _pid()
    assert pid != os.getpid()
    # A folder inside the tree has the index of the tree, and the same daemon.
    (tree / "sub" / "late.py").write_text("def late():\n    pass\n")
    assert run(["index", str(tree / "sub")]) == 0
    assert capsys.readouterr().err.splitlines() == [
        f"The index of {tree} holds {tree / 'sub'}.",
        f"The index of {tree} holds {FILES + 1} chunks.",
    ]
    assert _pid() == pid
    assert len(_documents(ollama)) == FILES + 1


def test_here_is_refused_beside_a_daemon_that_answers(
    tree: Path, tmp_path: Path, capsys
) -> None:
    assert run(["index", str(tree)]) == 0
    capsys.readouterr()
    assert run(["index", "--here", str(tree)]) == 1
    said = f"The ish daemon writes the indexes. Run: ish index {tree}"
    assert said in capsys.readouterr().err
    other = ["--cache-dir", str(tmp_path / "other")]
    assert run(["index", "--here", *other, str(tree)]) == 0
    capsys.readouterr()
    # The daemon writes no index of that directory.
    assert run(["index", *other, str(tree)]) == 1
    assert "ish index --here" in capsys.readouterr().err


def test_a_file_and_a_whole_folder_get_an_index_of_their_own(
    tree: Path, capsys
) -> None:
    """The child of the daemon plans both, and it reads no option of the line."""
    assert run(["index", str(tree / "m0.py")]) == 0
    assert "m0.py holds 1 chunk." in capsys.readouterr().err
    (tree / "ish.toml").unlink()
    assert run(["index", "--no-federate", str(tree)]) == 0
    assert f"The index of {tree} holds {FILES} chunks." in capsys.readouterr().err


def test_reindex_takes_an_index_that_a_newer_ish_divided(tree: Path, capsys) -> None:
    assert run(["index", str(tree)]) == 0
    with closing(sqlite3.connect(bootstrap.catalog(Settings()).path_for(tree))) as db:
        with db:
            db.execute("UPDATE meta SET value = '999:x' WHERE key = 'chunking'")
    capsys.readouterr()
    assert run(["index", str(tree)]) == 1
    said = capsys.readouterr().err
    assert said.count("A newer ish divided the files") == 1
    assert f"ish index --reindex {tree}" in said
    assert run(["index", "--reindex", str(tree)]) == 0
    assert run(["index", str(tree)]) == 0


def test_a_stop_of_the_program_leaves_the_run_alone(
    tree: Path, ollama: StubOllama, at_embedding, capsys
) -> None:
    def stop() -> None:
        raise KeyboardInterrupt

    at_embedding(stop)
    assert run(["index", str(tree)]) == 130
    said = capsys.readouterr().err
    assert said == "ish: The ish daemon goes on. See: ish daemon status\n"
    at_embedding(lambda: None)
    assert run(["index", str(tree)]) == 0
    assert f"holds {FILES} chunks" in capsys.readouterr().err
    # The run that nobody followed did the work, or this one joined it.
    assert len(_documents(ollama)) == FILES


@posix
def test_a_daemon_that_dies_is_started_again_once(
    tree: Path, at_embedding, capsys
) -> None:
    killed: list[int] = []

    def kill() -> None:
        if not killed:
            killed.append(_pid())
            os.kill(killed[0], signal.SIGKILL)

    at_embedding(kill)
    assert run(["index", str(tree)]) == 0
    assert f"holds {FILES} chunks" in capsys.readouterr().err
    assert killed and _pid() != killed[0]


@posix
def test_a_second_death_ends_the_line_and_names_the_log(
    tree: Path, monkeypatch, capsys
) -> None:
    """Each daemon dies before it answers the call."""
    call, killed = mcp._Talk.call, []

    def dies(talk, name: str, *given):
        if name == "index":
            killed.append(talk.record.pid)
            os.kill(talk.record.pid, signal.SIGKILL)
        return call(talk, name, *given)

    monkeypatch.setattr(mcp._Talk, "call", dies)
    assert run(["index", str(tree)]) == 1
    said = capsys.readouterr().err
    assert len(set(killed)) == 2
    assert str(bootstrap.daemon_log_file()) in said
    assert f"ish index --here {tree}" in said


def test_with_no_daemon_it_names_the_other_way(tree: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("ISH_DAEMON", "never")
    assert run(["index", str(tree)]) == 1
    assert f"ish index --here {tree}" in capsys.readouterr().err
    assert run(["index", "--here", str(tree)]) == 0
    with Ish(tree) as ish:
        assert ish.held() == FILES
    with pytest.raises(NoDaemon):
        bootstrap.build_daemon().status()


def test_a_search_starts_the_round_that_the_next_one_reads(
    tree: Path, ollama: StubOllama, monkeypatch, capsys
) -> None:
    """The first search finds no daemon. It answers, and then starts one."""
    with monkeypatch.context() as alone:
        alone.setenv("ISH_DAEMON", "never")
        assert run(["index", "--here", str(tree)]) == 0
    age(tree)
    (tree / "sub" / "late.py").write_text("def late():\n    pass\n")
    capsys.readouterr()
    # The program waits as long as the machine needs to start a daemon.
    monkeypatch.setattr(cli, "DAEMON_SECONDS", float(SOON))
    assert run(["late", str(tree / "sub")]) == 0
    first = capsys.readouterr()
    assert "late.py" not in first.out
    # The answer can come before the round begins, or during it.
    assert f"The index of {tree} was checked 3 h ago" in first.err or (
        f"The ish daemon refreshes the index of {tree}" in first.err
    )
    with closing(bootstrap.build_daemon()) as client:
        # A round that this call joins or begins ends before it returns.
        (state,) = client.index([tree], create=False)
        assert [found.tree for found in client.status().trees] == [tree]
    assert state.problem is None
    assert run(["late", str(tree / "sub")]) == 0
    second = capsys.readouterr()
    assert "late.py" in second.out
    assert second.err == ""
    assert len(_documents(ollama)) == FILES + 1

"""A tree whose index is old, and each thing that the daemon can say of it.

The texts come from one function. The tests of the CLI, the picker, and the chats
take these cases, so each front end shows each text.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.freshness import missing_packages
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.progress import READ
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.local_daemon import LocalDaemon
from tests.paused_refresh import StubEmbedder

HOURS = 3
OLD = "The index of {tree} was checked 3 h ago. "


@dataclass(frozen=True)
class Case:
    """What the daemon says, and the text that a front end shows."""

    says: Callable[[LocalDaemon, Path], None]
    text: str
    checked: bool = True


def _state(phase: Phase = Phase.IDLE, *named: object, **fields: object):
    """Return a case that gives the daemon a state of the tree."""

    def says(daemon: LocalDaemon, tree: Path) -> None:
        daemon.says[tree] = TreeState(tree, phase, *named, **fields)  # ty: ignore

    return says


def _failed(kind: ProblemKind, said: str):
    return _state(problem=Problem(kind, {"said": said}))


def _absent(kind: Absence, **fields: str):
    def says(daemon: LocalDaemon, _tree: Path) -> None:
        daemon.absent = NoDaemon(kind, fields)

    return says


def _old_service(daemon: LocalDaemon, tree: Path) -> None:
    daemon.says[tree] = TreeState(tree)
    daemon.old_service = "0.1.0"


def _left(daemon: LocalDaemon, tree: Path) -> None:
    _failed(ProblemKind.LEFT, missing_packages(tree, ["pack"]))(daemon, tree)


CASES = {
    "T2": Case(_state(), OLD + "The ish daemon checks it now."),
    "T3": Case(
        _state(Phase.REFRESHING, READ, done=120, total=800),
        "The ish daemon refreshes the index of {tree}: reading 120 of 800 files. "
        "This result comes from the index as it is now.",
    ),
    "T4": Case(_absent(Absence.NEVER), OLD + "No ish daemon runs, and the option"),
    "T5": Case(
        _failed(ProblemKind.EMBEDDER, "No model answers."),
        "The last refresh of {tree} failed: No model answers. This result comes from "
        "the index of 3 h ago. To try again from this terminal, run: "
        "ish daemon restart",
    ),
    "T7": Case(
        _state(),
        "The index of {tree} can be incomplete. The ish daemon checks it now.",
        checked=False,
    ),
    "T9": Case(
        _absent(Absence.UNREACHABLE, pid="42"),
        OLD + "An ish daemon runs (process 42), and this program cannot reach it.",
    ),
    "T10": Case(
        _absent(Absence.ELSEWHERE, index="/a", own="/b"),
        OLD + "The ish daemon writes the indexes in /a, and this program reads /b.",
    ),
    "T11": Case(
        _absent(Absence.NEWER, version="9.0", this="1.0"),
        OLD + "The ish daemon runs ish 9.0, and this program is ish 1.0",
    ),
    "T12": Case(_old_service, "The service starts ish 0.1.0, and this is ish "),
    "T17": Case(
        _absent(Absence.FULL),
        OLD + "The ish daemon serves the most programs that it takes.",
    ),
    "T18": Case(
        _state(Phase.WAITING, behind=(Path("/a"), Path("/b"))),
        f"{OLD}The ish daemon refreshes {Path('/a')}, {Path('/b')} first.",
    ),
    "T19": Case(_left, "This ish has no parser of the package pack,"),
}
"""Each text of an index that is not current, by its number in the design."""

each_text = pytest.mark.parametrize("case", CASES.values(), ids=list(CASES))


def daemon_of_the_test() -> LocalDaemon:
    """Return the daemon that each program of the test gets."""
    daemon = bootstrap.build_daemon()
    assert isinstance(daemon, LocalDaemon)
    return daemon


def join_uses() -> None:
    """Wait for each call to the daemon that runs on a thread."""
    for thread in threading.enumerate():
        if thread.name == "ish-use":
            thread.join(10)
            assert not thread.is_alive()


def mark_of(tree: Path) -> Path:
    """Return the file that says when the last check of *tree* ended."""
    index = bootstrap.catalog(Settings()).path_for(tree)
    return index.with_name(f"{index.name}.checked")


def age(tree: Path, hours: float = HOURS) -> None:
    """Make the last check of the index of *tree* older."""
    mark_of(tree).write_text(str(int(mark_of(tree).read_text()) - int(hours * 3600)))


def write(tree: Path, name: str) -> None:
    """Write a file with one definition into *tree*."""
    tree.mkdir(parents=True, exist_ok=True)
    (tree / f"{name}.py").write_text(f"def {name}():\n    return 1\n")


def indexed(tree: Path, *names: str) -> Path:
    """Write *tree* with a definition of each name, index it, and return it."""
    tree = tree.resolve()
    for name in names:
        write(tree, name)
    with Ish(tree) as ish:
        assert ish.index() == len(names)
    daemon = daemon_of_the_test()
    daemon.asked.clear()
    daemon.watched.clear()
    return tree


def arrange(case: Case, tree: Path) -> str:
    """Make the index of *tree* old, let the daemon say *case*, and give its text."""
    if case.checked:
        age(tree)
    else:
        mark_of(tree).unlink()
    case.says(daemon_of_the_test(), tree)
    return case.text.format(tree=tree)


@pytest.fixture()
def old_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An indexed tree with one definition, and a stub in place of a model."""
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: StubEmbedder())
    return indexed(tmp_path / "proj", "first")

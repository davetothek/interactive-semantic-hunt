"""Test the pill of a tree, which trees the Trees view lists, and the health count.

The state of each index is what the daemon says of it, and the times come from the
catalog, as a read of the tree gives them.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.freshness import Heard, freshness_of
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.problems import text_of
from ish.application.progress import DISCOVER, EMBED, QUEUED, READ, Progress
from ish.interfaces import doctor, places
from ish.interfaces.gui import health, pill
from ish.interfaces.gui.pill import Pill, Read

NOW = 1_000_000.0
TREE = Path("/tree")
HOUR = 3600.0


def said(*states: TreeState, **changes) -> Heard:
    return Heard(NOW, {state.tree: state for state in states}, **changes)


def read(checked: float | None = NOW - 60, **changes) -> Read:
    """Return a read of TREE whose index holds 5 chunks, checked at *checked*."""
    return replace(Read(5, {TREE: checked}, own=True), **changes)


def shown(found: Read, heard: Heard | None, tree: Path = TREE) -> Pill:
    return pill.pill_of(tree, found, heard, now=NOW, interval=30.0)


def decided(found: Read, heard: Heard | None) -> str | None:
    """Return the text that every other interface shows of the same index."""
    return freshness_of(
        found.checks,
        heard,
        now=NOW,
        interval=30.0,
        log=bootstrap.daemon_log_file(),
        text_of=text_of,
    ).text


class TestFromProgress:
    def test_an_embedding_step_counts_its_chunks(self) -> None:
        fresh = pill.from_progress(Progress(EMBED, 312, 488))
        assert fresh.label == "Embedding 312 of 488"
        assert fresh.share == 312 / 488
        assert fresh.level == doctor.WARN

    def test_a_reading_step_counts_its_files(self) -> None:
        fresh = pill.from_progress(Progress(READ, 1234, 5000))
        assert (fresh.label, fresh.done, fresh.total) == (
            "Reading 1,234 of 5,000",
            1234,
            5000,
        )

    def test_a_step_that_counts_nothing_has_no_bar(self) -> None:
        fresh = pill.from_progress(Progress(DISCOVER))
        assert fresh.label == "Looking for files"
        assert fresh.share is None

    def test_a_request_that_waits_says_so(self) -> None:
        assert pill.from_progress(Progress(QUEUED)).label == "Waiting"


class TestPill:
    """Each state shows the one decision, and a text that has one place."""

    def test_a_current_tree_names_its_last_check(self) -> None:
        fresh = shown(read(NOW - 100, chunks=12431), said(TreeState(TREE)))
        assert (fresh.level, fresh.label, fresh.detail) == (
            doctor.OK,
            "Up to date",
            "12,431 chunks · 2 min ago",
        )

    @pytest.mark.parametrize("known", [NOW - 9 * HOUR, None], ids=["old", "none"])
    def test_a_round_that_ended_since_the_read_counts(
        self, known: float | None
    ) -> None:
        fresh = shown(read(known), said(TreeState(TREE, checked=NOW - 5)))
        assert (fresh.label, fresh.detail) == ("Up to date", "5 chunks · 5 s ago")

    def test_a_waiting_tree_names_the_trees_before_it(self) -> None:
        found = read(NOW - 2 * HOUR)
        state = TreeState(TREE, Phase.WAITING, behind=(Path("/one"), Path("/two")))
        fresh = shown(found, said(state))
        assert (fresh.level, fresh.label) == (doctor.WARN, "Waiting")
        assert fresh.detail == decided(found, said(state))
        assert "/one, /two first" in fresh.detail

    def test_a_refreshing_tree_shows_a_bar_and_the_count(self) -> None:
        state = TreeState(TREE, Phase.REFRESHING, EMBED, 1, 2)
        fresh = shown(read(NOW - 2 * HOUR), said(state))
        assert (fresh.level, fresh.label, fresh.share) == (
            doctor.WARN,
            "Embedding 1 of 2",
            0.5,
        )

    def test_a_refresh_that_counts_nothing_yet_has_no_bar(self) -> None:
        state = TreeState(TREE, Phase.REFRESHING, DISCOVER)
        fresh = shown(read(NOW - 2 * HOUR), said(state))
        assert (fresh.label, fresh.share) == ("Refreshing", None)

    def test_a_round_that_only_checks_a_current_tree_moves_nothing(self) -> None:
        """A watched tree gets a round every 30 s, and most change nothing."""
        fresh = shown(read(), said(TreeState(TREE, Phase.REFRESHING, DISCOVER)))
        assert fresh.label == "Up to date"

    @pytest.mark.parametrize(
        ("tree", "index"),
        [(TREE / "sub", TREE), (TREE, TREE / "a")],
        ids=["inside", "above"],
    )
    def test_a_refresh_of_another_index_that_the_tree_reads_names_it(
        self, tree: Path, index: Path
    ) -> None:
        """A folder inside an index that embeds said Up to date."""
        found = Read(5, {index: NOW - 60, TREE / "b": NOW - 60})
        busy = TreeState(index, Phase.REFRESHING, EMBED, 3, 9)
        fresh = shown(found, said(busy, TreeState(TREE / "b")), tree)
        assert (fresh.label, fresh.share) == (f"Refreshing {index.name}", None)
        assert fresh.detail == str(Progress(EMBED, 3, 9))
        calm = shown(found, said(TreeState(index), TreeState(TREE / "b")), tree)
        assert calm.label == "Up to date"
        assert calm.detail.startswith("5 chunks of other trees")

    def test_of_two_that_refresh_the_index_of_the_tree_itself_shows(self) -> None:
        found = Read(5, {TREE / "a": NOW - 60, TREE: NOW - 60}, own=True)
        below = TreeState(TREE / "a", Phase.REFRESHING, READ, 3, 9)
        own = TreeState(TREE, Phase.REFRESHING, EMBED, 1, 2)
        assert shown(found, said(below, own)).label == "Embedding 1 of 2"

    def test_a_refresh_of_a_tree_that_this_one_does_not_read_is_no_news(self) -> None:
        busy = TreeState(Path("/other"), Phase.REFRESHING, EMBED, 1, 2)
        assert shown(read(), said(busy)).label == "Up to date"

    @pytest.mark.parametrize(
        ("kind", "level", "label"),
        [
            (ProblemKind.DISK, doctor.FAIL, "Index failed"),
            (ProblemKind.LEFT, doctor.WARN, "Left as it is"),
            (ProblemKind.LOCK, doctor.WARN, "Waiting"),
        ],
    )
    def test_a_round_that_failed_says_why(
        self, kind: ProblemKind, level: str, label: str
    ) -> None:
        problem = Problem(kind, {"said": "It went wrong."})
        heard = said(TreeState(TREE, problem=problem))
        fresh = shown(read(), heard)
        assert (fresh.level, fresh.label) == (level, label)
        assert fresh.detail == f"5 chunks · 60 s ago. {text_of(problem)}"

    @pytest.mark.parametrize("kind", [ProblemKind.EMBEDDER, ProblemKind.LOCK])
    def test_a_problem_of_another_index_names_it(self, kind: ProblemKind) -> None:
        """A parent reads the index of each tree below it."""
        below, problem = TREE / "tools", Problem(kind, {"said": "It went wrong."})
        found = Read(5, {TREE: NOW - 60, below: NOW - 2 * HOUR}, own=True)
        left = TreeState(TREE, problem=Problem(ProblemKind.LEFT, {"said": "Newer."}))
        fresh = shown(found, said(left, TreeState(below, problem=problem)))
        assert fresh.detail == f"5 chunks · 2 h ago. tools: {text_of(problem)}"

    def test_a_first_index_that_another_program_makes_has_no_result(self) -> None:
        problem = Problem(ProblemKind.LOCK, {"said": "It is busy."})
        fresh = shown(Read(missing="None."), said(TreeState(TREE, problem=problem)))
        assert (fresh.label, fresh.detail, fresh.missing) == (
            "Waiting",
            text_of(problem),
            False,
        )

    def test_a_tree_that_nobody_refreshes_is_behind_with_its_age(self) -> None:
        found = read(NOW - 2 * HOUR)
        fresh = shown(found, said())
        assert (fresh.level, fresh.label) == (doctor.INFO, "Indexed")
        assert fresh.detail == "5 chunks · 2 h ago"

    def test_an_index_with_no_full_check_says_so(self) -> None:
        fresh = shown(read(None), said())
        assert fresh.label == "Indexed"
        assert fresh.detail == f"5 chunks. {decided(read(None), said())}"
        absent = NoDaemon(Absence.NEVER)
        assert shown(read(None), said(absent=absent)).detail == (
            f"5 chunks. The index of {TREE} can be incomplete."
        )

    def test_an_idle_index_does_not_say_that_the_daemon_checks_it(self) -> None:
        """The daemon knows an index after its use ends, and does nothing for it."""
        found = read(NOW - 3 * HOUR)
        fresh = shown(found, said(TreeState(TREE, checked=NOW - 3 * HOUR)))
        assert (fresh.level, fresh.label) == (doctor.INFO, "Indexed")
        assert fresh.detail == "5 chunks · 3 h ago"
        # One that waits for its round says so.
        waits = said(TreeState(TREE, Phase.WAITING, checked=NOW - 3 * HOUR))
        assert shown(found, waits).detail == decided(found, waits)
        assert "checks it now" in shown(found, waits).detail

    def test_with_no_daemon_a_row_gives_the_age_alone(self) -> None:
        """The Daemon card says once why no daemon runs, and has the button."""
        absent = NoDaemon(Absence.NEVER)
        fresh = shown(read(NOW - 2 * HOUR), said(absent=absent))
        assert (fresh.label, fresh.detail) == ("Indexed", "5 chunks · 2 h ago")
        assert shown(read(), said(absent=absent)).label == "Up to date"

    def test_a_tree_with_no_index_offers_a_build(self) -> None:
        fresh = shown(Read(missing="No index here."), said())
        assert (fresh.label, fresh.detail, fresh.missing) == (
            "No index",
            "No index here.",
            True,
        )

    def test_a_first_build_that_failed_says_why_and_offers_a_build(self) -> None:
        problem = Problem(ProblemKind.DISK, {"said": "It went wrong."})
        heard = said(TreeState(TREE, problem=problem))
        fresh = shown(Read(missing="No index here."), heard)
        assert (fresh.level, fresh.label, fresh.detail, fresh.missing) == (
            doctor.FAIL,
            "Index failed",
            text_of(problem),
            True,
        )

    def test_an_index_that_this_ish_must_not_write_says_why(self) -> None:
        fresh = shown(read(left="A newer ish made it."), said())
        assert (fresh.level, fresh.label, fresh.detail) == (
            doctor.WARN,
            "Left as it is",
            "A newer ish made it.",
        )

    def test_an_index_that_nobody_here_reads_says_why(self) -> None:
        fresh = shown(Read(unread="It is locked."), None)
        assert (fresh.level, fresh.label, fresh.detail) == (
            doctor.FAIL,
            "Cannot read",
            "It is locked.",
        )

    def test_a_folder_that_is_gone_says_so(self) -> None:
        fresh = shown(Read(gone=True), None)
        assert (fresh.label, fresh.level, fresh.gone) == (
            "Folder is gone",
            doctor.FAIL,
            True,
        )


class TestOutdated:
    """A tick reads a tree again when a round changed what the last read counted."""

    @pytest.mark.parametrize(
        ("state", "again"),
        [
            (TreeState(TREE, checked=NOW, chunks_changed=3), True),
            (TreeState(TREE, checked=NOW), False),
            (TreeState(TREE, checked=NOW - 60, chunks_changed=3), False),
            (TreeState(TREE, Phase.REFRESHING, READ, 1, 2), False),
            (TreeState(Path("/other"), checked=NOW, chunks_changed=3), False),
        ],
        ids=["changed", "same", "known", "runs", "other"],
    )
    def test_a_round_that_changed_chunks_is_news(
        self, state: TreeState, again: bool
    ) -> None:
        found = read(rounds={TREE: NOW - 60})
        assert pill.is_outdated(TREE, found, said(state)) is again

    def test_the_first_round_of_a_tree_with_no_index_is_news(self) -> None:
        heard = said(TreeState(TREE, checked=NOW))
        assert pill.is_outdated(TREE, Read(missing="none"), heard)
        assert not pill.is_outdated(TREE, Read(missing="none"), None)


class TestListed:
    def test_each_tree_shows_once_in_the_order_it_was_found(self) -> None:
        listed = places.listed(["/a", "/b"], [Path("/b"), Path("/c")], [Path("/a")])
        assert listed == [Path("/a"), Path("/b"), Path("/c")]


class TestHealthCount:
    def test_the_worst_finding_comes_first(self) -> None:
        report = [
            doctor.Check("A", doctor.WARN, "warn"),
            doctor.Check("B", doctor.OK, "ok"),
            doctor.Check("C", doctor.FAIL, "fail"),
        ]
        assert [c.area for c in health.problems(report)] == ["C", "A"]
        assert health.counted(health.problems(report)) == "2 things to fix"
        assert health.counted([]) == "Nothing to fix"

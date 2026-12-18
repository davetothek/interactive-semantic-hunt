"""Test how fresh the Trees view says an index is, and which trees it lists.

The inputs come from ``Progress`` and from the status file that the
heartbeat writes and reads, as a server and an index run give them.
"""

from pathlib import Path

import pytest

from ish.application.progress import DISCOVER, EMBED, READ, Progress
from ish.interfaces import doctor, heartbeat
from ish.interfaces.gui import health, trees

NOW = 1_000_000.0
TREE = Path("/tree")


def written(tmp_path: Path, **status) -> heartbeat.Status:
    """Return a status as a server writes it and a client reads it back."""
    path = tmp_path / "x.status"
    status.setdefault("tree", TREE)
    heartbeat.write(path, heartbeat.Status(pid=1, updated=NOW, **status))
    back = heartbeat.read(path)
    assert back is not None
    return back


def refreshing(tmp_path: Path, step: Progress) -> heartbeat.Status:
    """Return the status of a server at *step* of its refresh of TREE."""
    return written(
        tmp_path,
        refreshing=str(step),
        stage=step.stage,
        done=step.done,
        total=step.total,
        step_tree=step.tree,
    )


def kept(status: heartbeat.Status | None) -> heartbeat.Keepers:
    return heartbeat.Keepers({TREE: status})


class TestFromProgress:
    def test_an_embedding_step_counts_its_chunks(self) -> None:
        fresh = trees.from_progress(Progress(EMBED, 312, 488))
        assert fresh.label == "Embedding 312 of 488"
        assert fresh.share == 312 / 488
        assert fresh.moving
        assert fresh.level == doctor.WARN

    def test_a_reading_step_counts_its_files(self) -> None:
        fresh = trees.from_progress(Progress(READ, 1234, 5000))
        assert (fresh.label, fresh.done, fresh.total) == (
            "Reading 1,234 of 5,000",
            1234,
            5000,
        )

    def test_a_step_that_counts_nothing_moves_with_no_bar(self) -> None:
        fresh = trees.from_progress(Progress(DISCOVER))
        assert fresh.label == "Looking for files"
        assert fresh.share is None
        assert fresh.moving


class TestServing:
    def test_a_server_refreshing_this_tree_gives_its_count(
        self, tmp_path: Path
    ) -> None:
        status = refreshing(tmp_path, Progress(EMBED, 1, 2).within(TREE, 1, 1))
        fresh = trees.freshness(TREE, 5, kept(status), NOW)
        assert (fresh.label, fresh.share) == ("Embedding 1 of 2", 0.5)

    def test_a_server_that_starts_moves_with_no_count(self, tmp_path: Path) -> None:
        status = written(tmp_path, refreshing="starting")
        fresh = trees.freshness(TREE, 5, kept(status), NOW)
        assert (fresh.label, fresh.share, fresh.moving) == ("Refreshing", None, True)

    def test_a_server_reading_another_tree_first_shows_no_count(
        self, tmp_path: Path
    ) -> None:
        other = Path("/other")
        status = refreshing(tmp_path, Progress(EMBED, 1, 2).within(other, 1, 2))
        fresh = trees.freshness(TREE, 5, kept(status), NOW)
        assert (fresh.label, fresh.share) == ("Refreshing", None)
        assert fresh.detail == "ish serve reads other first"

    def test_an_older_server_with_no_numbers_shows_its_text(
        self, tmp_path: Path
    ) -> None:
        status = written(tmp_path, refreshing="Embedded 3 of 9 chunks")
        fresh = trees.freshness(TREE, 5, kept(status), NOW)
        assert (fresh.label, fresh.detail, fresh.share) == (
            "Refreshing",
            "Embedded 3 of 9 chunks",
            None,
        )

    def test_only_the_server_of_this_tree_tells_that_it_refreshes(
        self, tmp_path: Path
    ) -> None:
        """A server of another tree of the repository moved the pill."""
        busy = refreshing(tmp_path, Progress(EMBED, 1, 2))
        idle = written(tmp_path, last_finished=NOW - 60)
        keepers = heartbeat.Keepers({TREE: idle, Path("/tree/sub"): busy})
        fresh = trees.freshness(TREE, 5, keepers, NOW)
        assert (fresh.label, fresh.moving) == ("Up to date", False)


class TestFreshness:
    def test_a_tree_with_no_chunk_has_no_index(self) -> None:
        fresh = trees.freshness(
            TREE, 0, heartbeat.Keepers({}), NOW, missing="No index here."
        )
        assert (fresh.label, fresh.detail, fresh.missing) == (
            "No index yet",
            "No index here.",
            True,
        )

    def test_a_kept_tree_is_up_to_date_since_its_last_refresh(
        self, tmp_path: Path
    ) -> None:
        status = written(tmp_path, last_finished=NOW - 120)
        fresh = trees.freshness(TREE, 12431, kept(status), NOW)
        assert (fresh.label, fresh.detail) == (
            "Up to date",
            "12,431 chunks · 2 min ago",
        )

    def test_a_kept_tree_that_never_finished_names_no_time(
        self, tmp_path: Path
    ) -> None:
        assert trees.freshness(TREE, 3, kept(written(tmp_path)), NOW).detail == (
            "3 chunks"
        )

    @pytest.mark.parametrize(
        ("served", "said"),
        [(False, "a search refreshes it"), (True, "ish serve does not run")],
    )
    def test_a_tree_no_server_keeps_says_who_refreshes_it(
        self, served: bool, said: str
    ) -> None:
        fresh = trees.freshness(TREE, 3, kept(None), NOW, served=served)
        assert (fresh.label, fresh.detail) == ("Indexed", f"3 chunks · {said}")

    def test_a_folder_that_is_gone_says_so(self) -> None:
        fresh = trees.GONE
        assert (fresh.label, fresh.level, fresh.gone) == (
            "Folder is gone",
            doctor.FAIL,
            True,
        )


class TestSignature:
    def test_a_refresh_that_ends_changes_it_and_one_that_starts_too(
        self, tmp_path: Path
    ) -> None:
        idle = written(tmp_path, last_finished=NOW - 60)
        busy = refreshing(tmp_path, Progress(EMBED, 1, 2))
        done = written(tmp_path, last_finished=NOW)
        assert trees.signature(None) is None
        assert trees.signature(idle) != trees.signature(busy)
        assert trees.signature(idle) != trees.signature(done)


class TestListed:
    def test_each_tree_shows_once_in_the_order_it_was_found(self) -> None:
        listed = trees.listed(["/a", "/b"], [Path("/b"), Path("/c")], [Path("/a")])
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

"""Test how fresh the Trees view says an index is, and which trees it lists."""

from pathlib import Path

from ish.interfaces import doctor, heartbeat
from ish.interfaces.gui import health, trees

NOW = 1_000_000.0


def kept(**status) -> heartbeat.Keepers:
    tree = Path("/tree")
    return heartbeat.Keepers(
        {tree: heartbeat.Status(tree=tree, pid=1, updated=NOW, **status)}
    )


class TestStepping:
    def test_an_embedding_step_counts_its_chunks(self) -> None:
        fresh = trees.stepping(
            "Refreshing 1 of 3: fw, Embedded 312 of 488 chunks, about 3 min left"
        )
        assert fresh.label == "Embedding 312 of 488"
        assert fresh.share == 312 / 488
        assert fresh.level == doctor.WARN

    def test_a_reading_step_counts_its_files(self) -> None:
        fresh = trees.stepping("Reading 3 of 10 files")
        assert (fresh.label, fresh.done, fresh.total) == ("Reading 3 of 10", 3, 10)

    def test_a_step_that_counts_nothing_has_no_bar(self) -> None:
        fresh = trees.stepping("Looking for source files")
        assert fresh.label == "Refreshing"
        assert fresh.detail == "Looking for source files"
        assert fresh.share is None


class TestFreshness:
    def test_a_server_that_refreshes_gives_its_step(self) -> None:
        fresh = trees.freshness(5, kept(refreshing="Embedded 1 of 2 chunks"), NOW)
        assert fresh.label == "Embedding 1 of 2"

    def test_a_tree_with_no_chunk_has_no_index(self) -> None:
        fresh = trees.freshness(0, heartbeat.Keepers({}), NOW, "No index here.")
        assert (fresh.label, fresh.detail, fresh.missing) == (
            "No index yet",
            "No index here.",
            True,
        )

    def test_a_kept_tree_is_up_to_date_since_its_last_refresh(self) -> None:
        fresh = trees.freshness(12431, kept(last_finished=NOW - 120), NOW)
        assert (fresh.label, fresh.detail) == (
            "Up to date",
            "12,431 chunks · 2 min ago",
        )

    def test_a_kept_tree_that_never_finished_names_no_time(self) -> None:
        assert trees.freshness(3, kept(), NOW).detail == "3 chunks"

    def test_a_tree_no_server_keeps_is_brought_up_to_date_by_a_search(self) -> None:
        fresh = trees.freshness(3, heartbeat.Keepers({Path("/tree"): None}), NOW)
        assert (fresh.label, fresh.detail) == (
            "Indexed",
            "3 chunks · a search refreshes it",
        )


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

"""Verify each text about the age and the state of an index."""

from pathlib import Path
from typing import get_args

import pytest

from ish.application.freshness import (
    REFRESHING,
    ago,
    last_check,
    missing_packages,
    newer_division,
    no_daemon,
    no_index,
    not_indexed,
    not_kept,
    not_refreshed,
    old_service,
)
from ish.application.ports.channel import Obstacle
from ish.application.ports.daemon import Absence, NoDaemon

TREE = Path("/tmp/tree/repo")
NOW = 1_800_000_000.0
HOUR = 3600.0


class TestTheStateOfAnIndex:
    def test_a_tree_with_no_index_names_the_command(self) -> None:
        assert no_index(TREE) == (
            f"{TREE} has no index yet. Run ish index {TREE} to make one."
        )

    def test_a_tree_on_a_server_names_the_command_that_asks_the_server(self) -> None:
        assert no_index(TREE, on_a_server=True) == (
            f"{TREE} has no index yet. Run ish --refresh {TREE} to make one."
        )

    def test_an_index_that_a_server_builds_asks_for_no_second_build(self) -> None:
        assert no_index(TREE, building=True) == (
            f"{TREE} has no index yet. ish-daemon is building it."
        )

    def test_a_refresh_that_runs(self) -> None:
        assert REFRESHING == (
            "The refresh of the index is not complete. "
            "This answer reads the index as it was before the refresh."
        )

    def test_a_refresh_that_failed_gives_the_reason_once(self) -> None:
        assert not_refreshed("The disk is full.") == (
            "The refresh of the index failed: The disk is full. This answer reads "
            "the index as it was before, which can be out of date."
        )

    def test_the_index_of_a_newer_ish(self) -> None:
        said = f"A newer ish divided the files of {TREE}. This ish leaves the index"
        assert newer_division(TREE) == (
            f"{said} as it is. Update ish, or run: ish index --reindex {TREE}"
        )
        assert newer_division(TREE, on_a_server=True).endswith(
            f"or run: ish --refresh --reindex {TREE}"
        )

    def test_an_index_that_needs_a_package(self) -> None:
        said = missing_packages(TREE, ["ish-wiki", "ish-notes"])
        assert "no parser of the package ish-wiki, ish-notes," in said
        assert f"made the index of {TREE}, so this ish leaves the index" in said


class TestTheAgeOfAnIndex:
    @pytest.mark.parametrize(
        ("seconds", "text"),
        [(0, "0 s"), (40, "40 s"), (600, "10 min"), (7200, "2 h")],
    )
    def test_a_short_span(self, seconds: float, text: str) -> None:
        assert ago(seconds) == text

    def test_one_index(self) -> None:
        assert last_check([NOW - 3 * HOUR], NOW) == "3 h ago"

    def test_of_several_the_oldest_counts(self) -> None:
        assert last_check([NOW - 5, NOW - 3 * HOUR, NOW], NOW) == "3 h ago"

    def test_one_with_no_time_counts_as_the_oldest(self) -> None:
        assert last_check([None], NOW) == "not on record"
        assert last_check([NOW, None], NOW) == "not on record"

    def test_a_clock_that_went_back_gives_no_age(self) -> None:
        assert last_check([NOW + 2 * HOUR], NOW) == "0 s ago"


class TestIndexesThatNobodyKeeps:
    def test_one(self) -> None:
        assert not_kept(TREE, {TREE / "a": NOW - 3 * HOUR}, NOW) == (
            f"Reading 1 stored index under {TREE} that no ish-daemon keeps current, "
            f"without refreshing them: {TREE / 'a'}. Last complete check: 3 h ago. "
            "Pass --refresh to bring them up to date first."
        )

    def test_several_give_the_age_of_the_oldest(self) -> None:
        checks = {TREE / "a": NOW - 60, TREE / "b": NOW - 3 * HOUR}
        said = not_kept(TREE, checks, NOW)
        assert said.startswith(f"Reading 2 stored indexes under {TREE} that no")
        assert "Last complete check of the oldest: 3 h ago." in said


class TestNoDaemonThatAnswers:
    @pytest.mark.parametrize(
        ("kind", "fields", "said"),
        [
            (Absence.NONE, {}, "No ish daemon runs."),
            (
                Absence.NEVER,
                {},
                'No ish daemon runs, and the option daemon is "never", so ish starts '
                "none. To start one in this terminal, run: ish daemon",
            ),
            (
                Absence.UNSTARTED,
                {"obstacle": "locks", "path": "/d"},
                "No ish daemon can start, because /d is on a disk that has no file "
                "locks. Set XDG_DATA_HOME to a directory on a local disk.",
            ),
            (
                Absence.UNSTARTED,
                {"said": "the system starts no process (No such file)"},
                "No ish daemon can start, because the system starts no process (No "
                "such file).",
            ),
            (
                Absence.UNANSWERED,
                {"seconds": "5"},
                "This program asked for the start of an ish daemon, and none answers "
                "after 5 s. To see why, start one in this terminal: ish daemon",
            ),
            (
                Absence.UNREACHABLE,
                {"pid": "7", "obstacle": "shared", "path": "/run"},
                "An ish daemon runs (process 7), and this program cannot reach it, "
                "because other users can enter /run. To start it again, run: ish "
                "daemon restart",
            ),
            (
                Absence.UNREACHABLE,
                {},
                "A program holds the lock of the ish daemon, and no daemon answers. "
                "ish update holds it until the update ends. When a daemon holds it, "
                "end that one where you started it, or run: ish service stop",
            ),
            (
                Absence.UNREACHABLE,
                {"obstacle": "denied", "path": "/d/daemon.json"},
                "An ish daemon runs, and this program cannot reach it, because the "
                "system does not allow the use of /d/daemon.json. End it where you "
                "started it, or run: ish service stop",
            ),
            (
                Absence.SILENT,
                {"pid": "7", "seconds": "5"},
                "An ish daemon runs (process 7), and it gave no answer in 5 s. To "
                "start it again, run: ish daemon restart",
            ),
            (
                Absence.SILENT,
                {"pid": "7"},
                "An ish daemon runs (process 7), and this program cannot read its "
                "answer. To start it again, run: ish daemon restart",
            ),
            (
                Absence.ELSEWHERE,
                {"index": "/a", "own": "/b"},
                "The ish daemon writes the indexes in /a, and this program reads /b. "
                "Set cache_dir to one directory for both.",
            ),
            (
                Absence.NEWER,
                {"pid": "7", "version": "0.30.0", "this": "0.29.0"},
                "The ish daemon (process 7) runs ish 0.30.0, and this program is ish "
                "0.29.0, which cannot use it. Start this program again, from the newer "
                "ish.",
            ),
            (
                Absence.UNLIKE,
                {"pid": "7", "version": "0.29.0", "this": "0.30.0"},
                "The ish daemon (process 7) runs ish 0.29.0, and this program is ish "
                "0.30.0, which cannot use it. To start it again, run: ish daemon "
                "restart",
            ),
            (
                Absence.REFUSED,
                {"said": "No {such} tree."},
                "The ish daemon refused the call: No {such} tree.",
            ),
        ],
    )
    def test_its_text(self, kind: Absence, fields: dict[str, str], said: str) -> None:
        assert no_daemon(NoDaemon(kind, fields)) == said

    def test_an_old_service_has_one_text_with_an_answer_and_with_none(self) -> None:
        fields = {"pid": "7", "version": "0.29.0", "this": "0.30.0"}
        said = no_daemon(NoDaemon(Absence.OLD_SERVICE, fields))
        assert said == old_service("0.29.0", "0.30.0")
        assert said == (
            "The service starts ish 0.29.0, and this is ish 0.30.0. To let it start "
            "this one, run: ish uninstall service, and then: ish install service"
        )

    def test_each_kind_has_a_text(self) -> None:
        names = ("index", "own", "said", "seconds", "version", "this")
        fields = dict.fromkeys(names, "x")
        texts = {no_daemon(NoDaemon(kind, fields)) for kind in Absence}
        assert len(texts) == len(Absence)

    def test_each_obstacle_has_a_text(self) -> None:
        texts = {
            no_daemon(NoDaemon(Absence.BLOCKED, {"obstacle": kind, "path": "/x"}))
            for kind in get_args(Obstacle)
        }
        assert len(texts) == len(get_args(Obstacle))


class TestAnIndexThatNoDaemonRefreshes:
    @pytest.mark.parametrize(
        ("absent", "why"),
        [
            (NoDaemon(Absence.STOPPING), "The ish daemon ends now"),
            (
                NoDaemon(Absence.NEVER),
                'No ish daemon runs, and the option daemon is "never", so ish starts '
                "none. To start one in this terminal, run: ish daemon",
            ),
            (
                NoDaemon(Absence.LOST, {"pid": "7"}),
                "The ish daemon (process 7) closed the connection with no answer. The "
                f"log of a daemon that ish starts is {TREE / 'log'}",
            ),
        ],
        ids=["stops", "never", "lost"],
    )
    def test_the_text_names_the_other_way(self, absent: NoDaemon, why: str) -> None:
        said = f"{why}. To index in this process, run: ish index --here {TREE}"
        assert not_indexed(absent, TREE, TREE / "log") == said

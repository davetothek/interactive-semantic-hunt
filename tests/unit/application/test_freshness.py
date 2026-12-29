"""Verify each text about the age and the state of an index."""

from pathlib import Path, PureWindowsPath
from typing import get_args

import pytest

from ish.application.freshness import (
    HEARD_SECONDS,
    REFRESHING,
    Freshness,
    Heard,
    State,
    ago,
    command_in,
    converted_now,
    freshness_of,
    last_check,
    missing_packages,
    newer_division,
    no_daemon,
    no_index,
    not_indexed,
    not_refreshed,
    old_service,
)
from ish.application.ports.channel import Obstacle
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.problems import text_of
from ish.application.progress import EMBED, READ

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
            f"{TREE} has no index yet. The ish daemon builds it now."
        )

    def test_a_path_with_a_space_is_one_word_of_the_command(self) -> None:
        """A shell read the path as two trees."""
        text = no_index(Path("/me/my docs"))
        assert text.startswith("/me/my docs has no index yet. ")
        assert command_in(text) == "ish index '/me/my docs'"

    def test_on_windows_the_command_quotes_as_its_shells_do(self) -> None:
        tree = PureWindowsPath("C:/me/my docs")
        assert command_in(no_index(tree, platform="win32")) == (
            'ish index "C:\\me\\my docs"'
        )

    def test_a_text_gives_the_command_that_it_names(self) -> None:
        assert command_in(no_index(TREE)) == f"ish index {TREE}"
        assert command_in(no_index(TREE, on_a_server=True)) == f"ish --refresh {TREE}"

    @pytest.mark.parametrize(
        "text", ["", no_index(TREE, building=True), "The index failed. Run away."]
    )
    def test_a_text_that_names_no_command_gives_none(self, text: str) -> None:
        assert command_in(text) == ""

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


def said_of(
    checked: float | None,
    state: TreeState | None = None,
    *,
    absent: NoDaemon | None = None,
    service: str | None = None,
    interval: float = 30.0,
    missed: float | None = None,
    later: float = 0.0,
) -> tuple[State, str | None]:
    """Return what a read of ``TREE`` says, *later* than an answer at NOW."""
    states = {} if state is None else {state.tree: state}
    heard = Heard(NOW, states, absent, service, missed)
    found = freshness_of(
        {TREE: checked},
        heard,
        now=NOW + later,
        interval=interval,
        log=Path("/log"),
        text_of=text_of,
    )
    return found.state, found.text


def failed(kind: ProblemKind) -> TreeState:
    return TreeState(TREE, problem=Problem(kind, {"said": "It went wrong."}))


OLD = f"The index of {TREE} was checked 3 h ago."
AS_IT_IS = "This result comes from the index as it is now."


class TestTheAgeOfAnIndexThatIsRead:
    @pytest.mark.parametrize("seconds", [0.0, 119.0, -HOUR])
    def test_a_current_one_says_nothing(self, seconds: float) -> None:
        assert said_of(NOW - seconds, TreeState(TREE)) == (State.CURRENT, None)

    def test_a_long_interval_makes_an_old_check_a_current_one(self) -> None:
        old = NOW - HOUR
        assert said_of(old, TreeState(TREE), interval=2 * HOUR)[0] is State.CURRENT
        assert said_of(old, TreeState(TREE), interval=60.0)[0] is State.BEHIND

    def test_the_daemon_checks_an_old_one_now(self) -> None:
        assert said_of(NOW - 3 * HOUR, TreeState(TREE)) == (
            State.BEHIND,
            f"{OLD} The ish daemon checks it now.",
        )

    def test_a_daemon_that_refreshes_nothing_by_itself_checks_nothing(self) -> None:
        old = NOW - 3 * HOUR
        assert said_of(old, TreeState(TREE), interval=0)[1] == OLD
        runs = TreeState(TREE, phase=Phase.REFRESHING)
        assert (
            said_of(old, runs, interval=0)[1] == f"{OLD} The ish daemon checks it now."
        )

    def test_with_no_answer_yet_it_says_the_age_alone(self) -> None:
        assert said_of(NOW - 3 * HOUR) == (State.BEHIND, OLD)
        found = freshness_of(
            {TREE: NOW - 3 * HOUR},
            None,
            now=NOW,
            interval=30.0,
            log=Path("/log"),
            text_of=text_of,
        )
        assert found == Freshness(State.BEHIND, OLD)

    @pytest.mark.parametrize(
        ("stage", "step"),
        [(READ, "reading 120 of 800 files"), (EMBED, "embedded 120 of 800 chunks")],
    )
    def test_a_refresh_that_runs_shows_its_step(self, stage: str, step: str) -> None:
        runs = TreeState(TREE, Phase.REFRESHING, stage, done=120, total=800)
        state, said = said_of(NOW - 60, runs)
        assert state is State.REFRESHING
        assert said is not None
        assert said.startswith(f"The ish daemon refreshes the index of {TREE}: {step}")
        assert said.endswith(f". {AS_IT_IS}")

    def test_a_refresh_that_ended_since_the_answer_is_no_news(self) -> None:
        runs = TreeState(TREE, Phase.REFRESHING, READ, done=1, total=8)
        assert said_of(NOW + 1, runs) == (State.CURRENT, None)

    @pytest.mark.parametrize(
        "state",
        [
            TreeState(TREE, Phase.REFRESHING, READ, done=1, total=8),
            TreeState(TREE, Phase.WAITING, behind=(Path("/a"),)),
            TreeState(TREE, problem=Problem(ProblemKind.LOCK, {"said": "Busy."})),
            TreeState(TREE),
        ],
        ids=["runs", "waits", "held", "idle"],
    )
    def test_what_the_daemon_does_is_news_for_a_short_time(
        self, state: TreeState
    ) -> None:
        """That daemon can be gone, and then no other word of it comes."""
        checked, last = NOW - 3 * HOUR, HEARD_SECONDS
        assert said_of(checked, state, later=last)[1] != OLD
        assert said_of(checked, state, later=last + 1) == (State.BEHIND, OLD)

    @pytest.mark.parametrize("missed", [None, NOW], ids=["read", "refresh"])
    def test_why_no_daemon_answered_is_news_for_a_short_time(self, missed) -> None:
        """A daemon that hung can answer again, and nobody tells this program."""
        absent, last = NoDaemon(Absence.SILENT, {"pid": "42"}), HEARD_SECONDS
        checked = NOW - 3 * HOUR
        said = said_of(checked, absent=absent, missed=missed, later=last)[1]
        assert "(process 42)" in (said or "")
        found = said_of(checked, absent=absent, missed=missed, later=last + 1)
        assert found == (State.BEHIND, OLD)

    @pytest.mark.parametrize(
        "absent",
        [
            NoDaemon(Absence.LOST, {"pid": "42"}),
            NoDaemon(Absence.UNANSWERED, {"seconds": "2"}),
            NoDaemon(Absence.UNREACHABLE, {"pid": "42"}),
            NoDaemon(Absence.UNREACHABLE, {"obstacle": "absent", "path": "/s"}),
            NoDaemon(Absence.FULL),
            NoDaemon(Absence.STOPPING),
            NoDaemon(Absence.REFUSED, {"said": "No."}),
            NoDaemon(Absence.NONE),
        ],
        ids=lambda absent: "-".join([absent.kind, *absent.fields]),
    )
    def test_a_reason_that_can_end_goes(self, absent: NoDaemon) -> None:
        checked, later = NOW - 3 * HOUR, HEARD_SECONDS + 1
        assert said_of(checked, absent=absent)[1] != OLD
        assert said_of(checked, absent=absent, later=later) == (State.BEHIND, OLD)

    @pytest.mark.parametrize(
        ("absent", "word"),
        [
            (NoDaemon(Absence.NEVER), 'the option daemon is "never"'),
            (NoDaemon(Absence.UNSTARTED, {"obstacle": "locks", "path": "/d"}), "/d"),
            (NoDaemon(Absence.BLOCKED, {"obstacle": "denied", "path": "/s"}), "/s"),
            (NoDaemon(Absence.UNREACHABLE, {"obstacle": "long", "path": "/s"}), "/s"),
            (NoDaemon(Absence.ELSEWHERE, {"index": "/a", "own": "/b"}), "/a"),
        ],
        ids=lambda value: value.kind if isinstance(value, NoDaemon) else "",
    )
    def test_a_reason_that_somebody_must_change_stays(
        self, absent: NoDaemon, word: str
    ) -> None:
        """An agent can search once an hour, and its note is all that it reads."""
        said = said_of(NOW - 3 * HOUR, absent=absent, later=float(HOUR))[1]
        assert said is not None
        assert word in said

    def test_a_refresh_that_no_daemon_did_stays_after_its_reason(self) -> None:
        """The index holds none of the edits that the refresh was for."""
        absent, later = NoDaemon(Absence.SILENT), HEARD_SECONDS + 1
        assert said_of(
            NOW - 5, absent=absent, missed=NOW, later=later, interval=600
        ) == (
            State.BEHIND,
            f"The index of {TREE} was checked 2 min ago.",
        )

    def test_a_failure_stays_until_a_check_ends(self) -> None:
        state, said = said_of(
            NOW - 2 * HOUR, failed(ProblemKind.OTHER), later=float(HOUR)
        )
        assert state is State.FAILED
        assert "It went wrong. This result comes from the index of 3 h ago." in (
            said or ""
        )

    def test_a_first_refresh_that_runs_says_so_too(self) -> None:
        runs = TreeState(TREE, Phase.REFRESHING, READ, done=1, total=8)
        said = said_of(None, runs)[1]
        assert said is not None
        assert said.startswith(
            f"The index of {TREE} can be incomplete. The ish daemon refreshes the index"
        )

    def test_one_with_no_complete_check_can_be_incomplete(self) -> None:
        assert said_of(None, TreeState(TREE)) == (
            State.BEHIND,
            f"The index of {TREE} can be incomplete. The ish daemon checks it now.",
        )

    def test_the_trees_before_it_are_named(self) -> None:
        waits = TreeState(TREE, Phase.WAITING, behind=(Path("/a"), Path("/b")))
        assert said_of(NOW - 3 * HOUR, waits) == (
            State.BEHIND,
            f"{OLD} The ish daemon refreshes /a, /b first.",
        )

    def test_with_no_daemon_it_names_the_command(self) -> None:
        absent = NoDaemon(Absence.NEVER)
        assert said_of(NOW - 60, absent=absent) == (State.CURRENT, None)
        assert said_of(NOW - 3 * HOUR, absent=absent) == (
            State.BEHIND,
            f"{OLD} {not_indexed(absent, TREE, Path('/log'))}",
        )

    @pytest.mark.parametrize("asked", [60.0, 5.0])
    def test_a_refresh_that_no_daemon_did_is_named_at_once(self, asked: float) -> None:
        absent = NoDaemon(Absence.NEVER)
        assert said_of(NOW - 60, absent=absent, missed=NOW - asked) == (
            State.BEHIND,
            f"The index of {TREE} was checked 60 s ago. "
            f"{not_indexed(absent, TREE, Path('/log'))}",
        )

    def test_a_check_after_such_a_refresh_makes_the_index_current(self) -> None:
        absent = NoDaemon(Absence.NEVER)
        found = said_of(NOW - 4, absent=absent, missed=NOW - 5)
        assert found == (State.CURRENT, None)

    def test_a_failure_gives_the_reason_and_the_age(self) -> None:
        assert said_of(NOW - 3 * HOUR, failed(ProblemKind.OTHER)) == (
            State.FAILED,
            f"The last refresh of {TREE} failed: It went wrong. "
            "This result comes from the index of 3 h ago.",
        )

    def test_a_failure_of_a_first_index(self) -> None:
        assert said_of(None, failed(ProblemKind.OTHER))[1] == (
            f"The last refresh of {TREE} failed: It went wrong. "
            "This result comes from an index that can be incomplete."
        )

    @pytest.mark.parametrize("kind", [ProblemKind.EMBEDDER, ProblemKind.SOURCE])
    def test_a_failure_of_the_environment_names_the_restart(self, kind) -> None:
        said = said_of(NOW - 3 * HOUR, failed(kind))[1]
        assert said is not None
        assert said.endswith("To try again from this terminal, run: ish daemon restart")

    def test_an_index_that_another_program_writes_waits(self) -> None:
        assert said_of(NOW - 60, failed(ProblemKind.LOCK)) == (
            State.HELD,
            f"It went wrong. {AS_IT_IS}",
        )

    def test_an_index_that_this_ish_must_not_write_keeps_its_text(self) -> None:
        left = failed(ProblemKind.LEFT)
        assert said_of(NOW - 60, left) == (State.LEFT, "It went wrong.")

    def test_a_service_of_an_older_ish_is_named_too(self) -> None:
        fresh = said_of(NOW, TreeState(TREE), service="The service is old.")
        assert fresh == (State.CURRENT, "The service is old.")
        said = said_of(NOW - 3 * HOUR, service="The service is old.")[1]
        assert said == f"{OLD} The service is old."

    def test_of_several_the_worst_one_speaks(self) -> None:
        one, two, three = Path("/one"), Path("/two"), Path("/three")
        states = {
            two: TreeState(two, problem=Problem(ProblemKind.OTHER, {"said": "x"}))
        }

        def spoken(checks: dict[Path, float | None], heard: Heard) -> str:
            found = freshness_of(
                checks,
                heard,
                now=NOW,
                interval=30.0,
                log=Path("/log"),
                text_of=text_of,
            )
            return found.text or ""

        checks = {one: NOW - 3 * HOUR, two: NOW - 60, three: NOW - 9 * HOUR}
        assert spoken(checks, Heard(NOW, states)).startswith("The last refresh of /two")
        assert spoken(checks, Heard(NOW)) == "The index of /three was checked 9 h ago."
        assert spoken({**checks, one: None}, Heard(NOW)) == (
            "The index of /one can be incomplete."
        )

    @pytest.mark.parametrize("kind", [ProblemKind.LEFT, ProblemKind.SOURCE])
    def test_a_source_never_hides_that_the_tree_is_old(self, kind) -> None:
        source = Path("/source")
        problem = Problem(kind, {"said": "It went wrong."})
        heard = Heard(NOW, {source: TreeState(source, problem=problem)}, service="Old.")

        def found(checked: float | None) -> Freshness:
            return freshness_of(
                {} if checked is None else {TREE: checked},
                heard,
                beside={source: NOW - 3},
                now=NOW,
                interval=30.0,
                log=Path("/log"),
                text_of=text_of,
            )

        assert found(NOW - 3 * HOUR) == Freshness(State.BEHIND, f"{OLD} Old.")
        for checked in (NOW - 60, None):
            one = found(checked)
            assert one.state is State.CURRENT
            assert "It went wrong." in (one.text or "")
            assert (one.text or "").endswith(" Old.")

    def test_an_index_whose_tables_are_made_anew(self) -> None:
        assert converted_now(TREE) == (
            f"An older ish wrote the index of {TREE}. The ish daemon converts it now."
        )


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
                "end that one where you started it. When the service runs it, run: ish "
                "uninstall service",
            ),
            (
                Absence.UNREACHABLE,
                {"obstacle": "denied", "path": "/d/daemon.json"},
                "An ish daemon runs, and this program cannot reach it, because the "
                "system does not allow the use of /d/daemon.json. End it where you "
                "started it. When the service runs it, run: ish uninstall service",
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

"""Test what a failed refresh says, and that no secret is in it."""

import errno

import pytest

from ish.application.ports.daemon import Problem, ProblemKind
from ish.application.ports.embedder import EmbedderFailed, ModelUnavailable
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.indexer import IndexerFailed
from ish.application.ports.vector_store import LockFailed, StoreBusy
from ish.application.problems import problem_of, text_of
from ish.application.refresh import Misconfigured

SECRET = "hunter2"


def raised(exc: Exception) -> Exception:
    """Return *exc* with the place where this function raised it."""
    try:
        raise exc
    except Exception as caught:  # noqa: BLE001 - the test reads it
        return caught


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (EmbedderFailed("The model does not answer."), ProblemKind.EMBEDDER),
        (ModelUnavailable("The model does not answer."), ProblemKind.EMBEDDER),
        (FileSourceError("The model does not answer."), ProblemKind.SOURCE),
        (Misconfigured("The model does not answer."), ProblemKind.CONFIG),
        (LockFailed("The model does not answer."), ProblemKind.LOCK),
        (StoreBusy("The model does not answer."), ProblemKind.LOCK),
    ],
)
def test_an_error_that_ish_wrote_keeps_its_text(exc, kind) -> None:
    problem = problem_of(exc)
    assert problem.kind == kind
    assert text_of(problem) == "The model does not answer."


def test_a_process_that_hangs_says_for_how_long() -> None:
    text = text_of(problem_of(IndexerFailed.hung(2700)))
    assert text == (
        "The process that refreshes the index gave no sign for 45 minutes, "
        "and ish stopped it."
    )


def test_the_query_of_an_address_is_left_out() -> None:
    said = f"No answer from https://host.example/tree?key={SECRET}."
    text = text_of(problem_of(FileSourceError(said)))
    assert SECRET not in text
    assert "host.example" in text


def test_another_error_gives_its_type_and_its_place_alone() -> None:
    problem = problem_of(raised(ValueError(f"bad value {SECRET}")))
    assert problem.kind == ProblemKind.OTHER
    text = text_of(problem)
    assert text.startswith("ValueError at test_problems.py:")
    assert SECRET not in text


def test_an_error_of_the_disk_says_why_and_leaves_the_path_out() -> None:
    exc = OSError(errno.ENOSPC, "No space left on device", f"/tmp/{SECRET}")
    problem = problem_of(raised(exc))
    assert problem.kind == ProblemKind.DISK
    text = text_of(problem)
    assert text.startswith("OSError (No space left on device) at test_problems.py:")
    assert SECRET not in text


def test_an_error_that_nothing_raised_has_no_place() -> None:
    assert text_of(problem_of(OSError(SECRET))) == "OSError at an unknown place."


def test_a_failure_of_the_indexer_gives_the_problem_that_it_carries() -> None:
    problem = Problem(ProblemKind.CRASH, {"status": "-9"})
    exc = IndexerFailed(problem)
    assert problem_of(exc) is problem
    assert str(exc) == "crash"
    assert "with the status -9" in text_of(problem)

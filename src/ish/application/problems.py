"""Say what stopped a refresh, with no secret in the text.

The text of an error can hold a secret, such as a password in an address. So
only an error that ish raises with a text for a person gives that text, through
``words_of()``. Such a text can quote the reply of a server, such as the one that
embeds. Any other error gives its type and its place.
"""

from ish.application.ports.daemon import Problem, ProblemKind
from ish.application.ports.embedder import EmbedderFailed
from ish.application.ports.file_source import FileSourceError
from ish.application.ports.vector_store import LockFailed, StoreBusy
from ish.application.refresh import Misconfigured
from ish.domain.address import words_of

# The errors whose text ish writes for a person.
_OWN_TEXT: dict[type[Exception], ProblemKind] = {
    EmbedderFailed: ProblemKind.EMBEDDER,
    FileSourceError: ProblemKind.SOURCE,
    Misconfigured: ProblemKind.CONFIG,
    LockFailed: ProblemKind.LOCK,
    StoreBusy: ProblemKind.LOCK,
}


def problem_of(exc: Exception) -> Problem:
    """Return what *exc* says of a refresh, as a kind and its fields."""
    from ish.application.ports.indexer import IndexerFailed

    if isinstance(exc, IndexerFailed):
        return exc.problem
    for known, kind in _OWN_TEXT.items():
        if isinstance(exc, known):
            return Problem(kind, {"said": words_of(str(exc))})
    error = {"error": type(exc).__name__, "at": _place_of(exc)}
    if isinstance(exc, OSError):
        # The system writes this text. The path of the file is not in it.
        reason = {"reason": exc.strerror} if exc.strerror else {}
        return Problem(ProblemKind.DISK, {**error, **reason})
    return Problem(ProblemKind.OTHER, error)


def text_of(problem: Problem) -> str:
    """Return *problem* as a text for a log line."""
    fields = problem.fields
    if "said" in fields:
        return fields["said"]
    if problem.kind == ProblemKind.CRASH:
        return (
            "The process that refreshes the index ended before the refresh did, "
            f"with the status {fields['status']}."
        )
    if problem.kind == ProblemKind.HANGS:
        minutes = float(fields["seconds"]) / 60
        return (
            "The process that refreshes the index gave no sign for "
            f"{minutes:.0f} minutes, and ish stopped it."
        )
    reason = f" ({fields['reason']})" if "reason" in fields else ""
    return f"{fields['error']}{reason} at {fields['at']}."


def _place_of(exc: Exception) -> str:
    """Return the file name and the line that raised *exc*."""
    trace = exc.__traceback__
    if trace is None:
        return "an unknown place"
    while trace.tb_next is not None:
        trace = trace.tb_next
    name = trace.tb_frame.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
    return f"{name}:{trace.tb_lineno}"

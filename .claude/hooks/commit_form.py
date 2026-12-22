"""Stop a commit whose message breaks the form of `rules/writing.md`.

``.githooks/commit-msg`` runs it after the secret scan. It checks what a
machine can check: the length of the subject, no full stop at its end,
and no line that credits an assistant. Whether the subject is
imperative stays with the writer.

Standard library only, and compatible with Python 3.11. The git hooks
run with the system ``python3``.
"""

import re
import sys
from pathlib import Path

from secret_scan import COMMENT, comment_char

#: The longest subject `rules/writing.md` allows.
SUBJECT_CHARS = 72

#: A subject that git or a tool writes, which the writer does not choose.
_GENERATED = re.compile(r"^(Merge |Revert \"|fixup! |squash! |amend! )")

#: A line that credits an assistant. The user wants none in this history.
_CREDIT = re.compile(
    r"^\s*(co-authored-by:.*(claude|anthropic)|.*generated with \[?claude code)",
    re.IGNORECASE,
)

_SCISSORS = " " + "-" * 24 + " >8 " + "-" * 24


def form_finding(text: str, comment: str = COMMENT) -> str | None:
    """Return why the message *text* breaks the form, or None."""
    lines = []
    for line in text.splitlines():
        if line == comment + _SCISSORS:
            break
        if not (comment and line.startswith(comment)):
            lines.append(line)
    written = [line for line in lines if line.strip()]
    if not written:
        return None
    subject = written[0].rstrip()
    if not _GENERATED.match(subject):
        if len(subject) > SUBJECT_CHARS:
            return f"The subject has {len(subject)} characters. Keep it to 72."
        if subject.endswith("."):
            return "The subject ends with a full stop. Remove it."
    if any(_CREDIT.match(line) for line in lines):
        return "The message credits an assistant. Remove that line."
    return None


def commit_msg(argv: list[str]) -> int:
    """Run as part of ``.githooks/commit-msg`` on the message file git names."""
    try:
        text = Path(argv[0]).read_text(encoding="utf-8", errors="replace")
        reason = form_finding(text, comment_char())
    except Exception:
        return 0
    if reason is None:
        return 0
    sys.stderr.write(f"commit-msg: {reason}\n")
    return 1

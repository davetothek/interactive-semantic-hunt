"""Find a secret or a private word in what a commit or a push adds.

The repository is public. Three callers share this scan:

- ``guard_git`` scans each commit of a branch push that ``origin/main``
  does not have.
- ``.githooks/pre-commit`` scans the index that git is about to commit.
- ``.githooks/commit-msg`` scans the message file that git gives it.
- ``poe scan-text FILE...`` scans the text of a pull request, an issue,
  or a comment before ``gh`` sends it.

``commit-msg`` and the push scan also read the name and the email address
of the author and the committer, against the private list alone. Each
caller writes one warning line to stderr when the private list is missing,
cannot be read, or holds a line that does not compile. The scan then goes
on, because a broken check must not stop the work.

A merge is read for the lines that its resolution adds beyond the
automatic merge of its parents. ``pre-commit`` reads them while the merge
is under way, and the push scan reads them in each merge commit. The
lines that a merge only brings from a parent are public already, or the
push scan reads them in their own commits.

A commit that a cherry-pick, a rebase, a revert, or a merge writes gets no
check at commit time beyond the merge case above. The push scan reads each
such commit as an ordinary commit, and ``poe scan-all`` reads the whole
history before a release.

A finding names the kind of match and the file or the commit, never the
matched text, so a deny holds no copy of the secret.

Each scan reads the added lines of a diff, the name of each added file,
and each line of a message. It searches each pattern once over the
joined text, and it stops at ``SCAN_BYTES``, ``SCAN_FILES``, or
``SCAN_TIMEOUT``. What lies past a cap is allowed. An error allows too,
because a broken check must not stop the work.

Standard library only, and compatible with Python 3.11. The git hooks
run with the system ``python3``.
"""

import bisect
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# What a secret looks like, by kind. A leading \b stops the fast search
# of re for a literal start, so each check tests the boundary by hand.
# The password check searches the folded text, as IGNORECASE is slow.
SECRETS_SOURCE = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{22,})",
    "Anthropic key": r"\bsk-ant-[A-Za-z0-9_-]{20,}",
    "OpenAI key": r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}",
    "AWS key": r"\bAKIA[0-9A-Z]{16}\b",
    "Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "JSON web token": r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.",
    "password": (
        r"(?i)\b(?:password|passwd|secret|api_?key)\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']"
    ),
}

# The words of the private list, one expression a line, matched in any
# case. ``#`` starts a comment. ISH_PRIVATE_WORDS names another file.
PRIVATE_WORDS = Path("~/.config/ish/private-words").expanduser()

# How long one scan may take, at most, before it allows.
SCAN_TIMEOUT = 20

# The most bytes of diff text a scan reads. The rest is allowed.
SCAN_BYTES = 16_000_000

# The most files a scan reads. The rest is allowed.
SCAN_FILES = 10_000

# A file in the git directory that marks a cherry-pick or a revert under
# way. The index then holds lines of a commit that is already in history,
# so the commit scans its message alone.
IN_PROGRESS = ("CHERRY_PICK_HEAD", "REVERT_HEAD")

# The file that marks a merge under way. The commit scans the lines that
# the index adds beyond the automatic merge of the two parents.
MERGING = "MERGE_HEAD"

# The options every diff runs with: no color, no external tool, no
# renames, so that each file shows each line it adds.
_DIFF = [
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "-U0",
]

# git writes a name with no octal escapes for a byte over 127.
_PLAIN_NAMES = ["-c", "core.quotePath=false"]

# The comment character of git when ``core.commentChar`` is unset.
COMMENT = "#"

# The rest of the line under which ``commit -v`` shows the diff that git
# removes. The comment character starts the line.
_SCISSORS = " " + "-" * 24 + " >8 " + "-" * 24

# The deny text ends this way. It holds no matched text.
_PUBLIC = ", and the repository is public. Remove it, then commit."


# The characters that re matches to an ASCII letter under IGNORECASE,
# but that str.lower() keeps or makes longer. ``fold()`` maps each of
# them first, so the folded text has the length of the text.
_FOLD = str.maketrans({"\u0130": "i", "\u0131": "i", "\u017f": "s"})

# The start of the header of each file of a patch, and an added line.
_FILE_HEADER = re.compile(r"^diff --git ", re.MULTILINE)
_ADDED = re.compile(r"^\+(.*)$", re.MULTILINE)

# A character that re counts as part of a word, as \b reads it.
_WORD = re.compile(r"\w")

# A character that may stand in a literal start of a private word.
_PLAIN = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_ ")


def fold(text: str) -> str:
    """Return *text* in lower case, of the same length, as IGNORECASE reads it."""
    return text.translate(_FOLD).lower()


class Check:
    """One pattern of the scan, with a fast way to rule it out.

    - ``pattern`` is the compiled expression.
    - ``needles`` holds strings of which the text must hold one for a
      match. An empty tuple reads the expression on every text.
    - ``fold_needles`` looks for the needles in the folded text.
    - ``fold_text`` reads the expression on the folded text.
    - ``boundary`` stands for a leading \b: a match must not follow a
      word character.
    """

    def __init__(
        self,
        pattern: re.Pattern[str],
        needles: tuple[str, ...] = (),
        fold_needles: bool = False,
        fold_text: bool = False,
        boundary: bool = False,
    ) -> None:
        self.pattern = pattern
        self.needles = needles
        self.fold_needles = fold_needles
        self.fold_text = fold_text
        self.boundary = boundary

    def start(self, text: str, folded: str) -> int | None:
        """Return where the first match in *text* starts, or None.

        *folded* is ``fold(text)``, which has the same length.
        """
        within = folded if self.fold_needles else text
        if self.needles and not any(needle in within for needle in self.needles):
            return None
        haystack = folded if self.fold_text else text
        position = 0
        while (found := self.pattern.search(haystack, position)) is not None:
            at = found.start()
            if not self.boundary or at == 0 or not _WORD.match(haystack[at - 1]):
                return at
            position = at + 1
        return None


def _secret(source: str, needles: tuple[str, ...], folded: bool = False) -> Check:
    """Return the check of one secret, with its leading \b tested by hand."""
    boundary = source.startswith(("\\b", "(?i)\\b"))
    body = source.replace("(?i)", "", 1) if folded else source
    if boundary:
        body = body.replace("\\b", "", 1)
    return Check(re.compile(body), needles, folded, folded, boundary)


SECRETS = {
    "private key": _secret(SECRETS_SOURCE["private key"], ()),
    "GitHub token": _secret(SECRETS_SOURCE["GitHub token"], ("gh", "github_pat_")),
    "Anthropic key": _secret(SECRETS_SOURCE["Anthropic key"], ("sk-ant-",)),
    "OpenAI key": _secret(SECRETS_SOURCE["OpenAI key"], ("sk-",)),
    "AWS key": _secret(SECRETS_SOURCE["AWS key"], ("AKIA",)),
    "Slack token": _secret(SECRETS_SOURCE["Slack token"], ("xox",)),
    "JSON web token": _secret(SECRETS_SOURCE["JSON web token"], ("eyJ",)),
    "password": _secret(
        SECRETS_SOURCE["password"],
        ("password", "passwd", "secret", "apikey", "api_key"),
        folded=True,
    ),
}


def literal_start(source: str) -> str | None:
    """Return a lower-case string that each match of a private word starts with.

    Read the plain characters at the start of the expression, after a
    ``^`` or a ``\\b``. A quantifier makes the character before it
    optional, so it drops that character. Return None for fewer than 3
    characters, or for an expression with ``|`` anywhere, because then
    a match need not hold the start.
    """
    if "|" in source:
        return None
    rest = source
    while rest.startswith(("^", "\\b")):
        rest = rest[1:] if rest.startswith("^") else rest[2:]
    plain: list[str] = []
    for char in rest:
        if char.lower() in _PLAIN and char.isascii():
            plain.append(char.lower())
            continue
        if char in "*?{":
            plain = plain[:-1]
        break
    literal = "".join(plain)
    return literal if len(literal) >= 3 else None


class Deadline:
    """The time at which a scan stops and allows."""

    def __init__(self, seconds: float) -> None:
        self.end = time.monotonic() + seconds

    def left(self) -> float:
        return self.end - time.monotonic()

    def passed(self) -> bool:
        return self.left() <= 0


def checks() -> dict[str, Check]:
    """Return every pattern a scan uses: the secrets, then the private list."""
    return {**SECRETS, **private_words()}


def private_list_path() -> Path:
    """Return the file of the private list: ``ISH_PRIVATE_WORDS``, or the default."""
    return Path(os.environ.get("ISH_PRIVATE_WORDS") or PRIVATE_WORDS)


def _expressions(path: Path) -> tuple[list[tuple[int, str]], str | None]:
    """Return ``(lines, problem)``: the numbered expressions of the list.

    *problem* names why the list cannot be read, or is None.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return [], f"the private list {path} is missing"
    except (OSError, UnicodeDecodeError):
        return [], f"the private list {path} cannot be read"
    found = []
    for number, line in enumerate(lines, start=1):
        word = line.split("#", 1)[0].strip()
        if word:
            found.append((number, word))
    return found, None


def private_list_problem() -> str | None:
    """Return why the private list gives no word or fewer words, or None.

    Name the path and the numbers of the lines. Never name the text of a
    line, because that text is a private word.
    """
    path = private_list_path()
    expressions, problem = _expressions(path)
    if problem is not None:
        return problem
    broken = []
    for number, word in expressions:
        try:
            re.compile(word, re.IGNORECASE | re.MULTILINE)
        except re.error:
            broken.append(str(number))
    if broken:
        return f"line {', '.join(broken)} of the private list {path} does not compile"
    if not expressions:
        return f"the private list {path} holds no word"
    return None


def warn_if_list_unused(caller: str) -> str | None:
    """Write one warning line to stderr when the private list is not in use.

    Return the problem, or None. The caller goes on, as a broken check
    must not stop the work.
    """
    problem = private_list_problem()
    if problem is not None:
        sys.stderr.write(f"{caller}: warning: {problem}. The scan reads fewer words.\n")
    return problem


def private_words() -> dict[str, Check]:
    """Return each expression of the private list, by the name a deny gives it."""
    path = private_list_path()
    words: dict[str, Check] = {}
    for number, word in _expressions(path)[0]:
        try:
            pattern = re.compile(word, re.IGNORECASE | re.MULTILINE)
        except re.error:
            continue
        literal = literal_start(word)
        needles = (literal,) if literal else ()
        check = Check(pattern, needles, fold_needles=True)
        words[f"word {number} of the private list {path}"] = check
    return words


def first_match(
    parts: list[tuple[str, str]],
    patterns: dict[str, Check] | dict[str, re.Pattern[str]],
) -> tuple[str, str] | None:
    """Return ``(kind, label)`` for the first pattern that a part matches.

    *parts* is a list of ``(label, text)``. Search each pattern once over
    the joined text, then find the part that holds the match.
    """
    starts: list[int] = []
    texts: list[str] = []
    offset = 0
    for _label, text in parts:
        starts.append(offset)
        texts.append(text)
        offset += len(text) + 1
    joined = "\n".join(texts)
    folded = fold(joined)
    for kind, pattern in patterns.items():
        check = pattern if isinstance(pattern, Check) else Check(pattern)
        at = check.start(joined, folded)
        if at is not None:
            index = bisect.bisect_right(starts, at) - 1
            return kind, parts[index][0]
    return None


def added_text(patch: str) -> list[str]:
    """Return the added lines of each file of a patch, in the order of the patch.

    A line counts as added only inside a hunk, so a header line such as
    ``+++ name`` is never read as text. A line that starts with
    ``diff --git`` is always a header, because each line of a hunk
    starts with ``+``, ``-``, a space, or a backslash.
    """
    files = []
    for block in _FILE_HEADER.split(patch)[1:]:
        hunks = block.find("\n@@ ")
        added = _ADDED.findall(block, hunks + 1) if hunks >= 0 else []
        files.append("\n".join(added))
    return files


def names_of(listing: str) -> list[str]:
    """Return the name of each file of ``git diff --numstat -z``."""
    names = []
    for record in listing.split("\0"):
        name = record.split("\t", 2)[-1]
        if record.count("\t") >= 2 and name:
            names.append(name)
    return names


def printable(name: str) -> str:
    """Return *name* with each control character as ``?``, for a deny text."""
    return "".join("?" if ord(c) < 32 or ord(c) == 127 else c for c in name)


def git(args: list[str], deadline: Deadline, where: str | None = None) -> str | None:
    """Return what git prints, or None when it fails, cannot run, or runs late."""
    if deadline.passed():
        return None
    command = ["git", *(["-C", where] if where else []), *args]
    try:
        found = subprocess.run(
            command,
            capture_output=True,
            timeout=max(deadline.left(), 0.1),
            check=False,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if found.returncode != 0:
        return None
    return found.stdout[:SCAN_BYTES].decode("utf-8", "replace")


def merged_tree(git_dir: str, deadline: Deadline) -> str | None:
    """Return the tree of the automatic merge of the merge under way, or None.

    Return None for a merge of more than one commit, or when git cannot
    merge. ``git merge-tree`` exits with 1 for a conflict and still names
    the tree, which holds the conflict markers.
    """
    try:
        with open(os.path.join(git_dir, MERGING), encoding="utf-8") as heads:
            merged = heads.read().split()
    except OSError:
        return None
    if len(merged) != 1:
        return None
    command = ["git", "merge-tree", "--write-tree", "--no-messages"]
    command.append("--allow-unrelated-histories")
    try:
        found = subprocess.run(
            [*command, "HEAD", merged[0]],
            capture_output=True,
            timeout=max(deadline.left(), 0.1),
            check=False,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if found.returncode not in (0, 1):
        return None
    tree = found.stdout.decode("utf-8", "replace").split("\n", 1)[0].strip()
    return tree or None


def staged_finding(deadline: Deadline | None = None) -> str | None:
    """Return why the index must not be committed, or None.

    Run where git runs a hook, so that ``GIT_INDEX_FILE`` names the index
    of a ``commit -a`` or a ``commit <path>``. Skip the scan while a
    cherry-pick or a revert is under way. Under a merge, read what the
    index adds beyond the automatic merge, so that a line a person writes
    to resolve a conflict is read and a line of a parent is not.
    """
    deadline = deadline or Deadline(SCAN_TIMEOUT)
    git_dir = git(["rev-parse", "--git-dir"], deadline)
    if git_dir is None:
        return None
    git_dir = git_dir.strip()
    if any(os.path.exists(os.path.join(git_dir, n)) for n in IN_PROGRESS):
        return None
    against: list[str] = []
    if os.path.exists(os.path.join(git_dir, MERGING)):
        tree = merged_tree(git_dir, deadline)
        if tree is None:
            return None
        against = [tree]
    # One run gives the names, then the patch, so git reads each blob
    # once. A deleted file adds nothing, and its name leaves the tree.
    diff = git(
        [*_PLAIN_NAMES, "diff", "--cached", *_DIFF, "--diff-filter=d"]
        + ["--numstat", "-z", "--patch", *against],
        deadline,
    )
    if diff is None:
        return None
    listing, _, patch = diff.partition("\0\0")
    names = names_of(listing)
    patterns = checks()
    found = first_match([(name, name) for name in names[:SCAN_FILES]], patterns)
    if found is not None:
        return f"The commit adds {found[0]} in the name of a file{_PUBLIC}"
    if deadline.passed():
        return None
    # The patch lists the files in the order of the listing. A patch cut
    # at SCAN_BYTES holds fewer files, and each keeps its name.
    texts = added_text(patch)[:SCAN_FILES]
    if len(texts) > len(names):
        labels = ["a staged file"] * len(texts)
    else:
        labels = [printable(name) for name in names]
    parts = [(label, text) for label, text in zip(labels, texts, strict=False) if text]
    found = first_match(parts, patterns)
    if found is not None:
        return f"The commit adds {found[0]} to {found[1]}{_PUBLIC}"
    return None


def message_finding(text: str, comment: str = COMMENT) -> str | None:
    """Return why a commit message must not be committed, or None.

    Skip what git removes from the message of an editor: each line that
    starts with *comment*, such as the list of untracked files, and all
    from the scissors line of ``commit -v`` on.
    """
    lines = []
    for line in text.splitlines():
        if line == comment + _SCISSORS:
            break
        if not (comment and line.startswith(comment)):
            lines.append(line)
    found = first_match([("message", "\n".join(lines))], checks())
    if found is not None:
        return f"The commit message adds {found[0]}{_PUBLIC}"
    return None


# The timestamp and the zone that end an identity line of git.
_IDENT_TIME = re.compile(r" \d+ [+-]\d{4}$")


def identity_finding(deadline: Deadline | None = None) -> str | None:
    """Return why the identity of the commit under way must not be used, or None.

    Read the author and the committer as ``git var`` gives them, so that
    ``--author`` and the environment of git count. Match the private
    list alone. The identity of a person is no secret in the sense of
    ``SECRETS``, and its name or its email address is what leaked.
    """
    words = private_words()
    if not words:
        return None
    deadline = deadline or Deadline(SCAN_TIMEOUT)
    for role in ("author", "committer"):
        ident = git(["var", f"GIT_{role.upper()}_IDENT"], deadline)
        if ident is None:
            continue
        found = first_match([(role, _IDENT_TIME.sub("", ident.strip()))], words)
        if found is not None:
            return f"The commit names {found[0]} in its {role}{_PUBLIC}"
    return None


def push_finding(repository: str, span: str) -> tuple[str, str] | None:
    """Return ``(commit, what)`` for the first commit of *span* that adds a match.

    Read each line of each message, the name of each file a commit adds
    or changes, and each line it adds.
    """
    warn_if_list_unused("push scan")
    deadline = Deadline(SCAN_TIMEOUT)
    messages = git(["log", "-z", "--format=%h%n%B", span], deadline, repository)
    name_args = [
        *_PLAIN_NAMES,
        "log",
        "-z",
        "--no-renames",
        "--name-only",
        "--diff-filter=d",
        "--format=@@commit %h",
        span,
    ]
    names = git([*name_args, "--remerge-diff"], deadline, repository)
    if names is None:
        names = git(name_args, deadline, repository)
    # ``--remerge-diff`` shows a merge commit as the lines it adds beyond
    # the automatic merge of its parents, which is what a person typed to
    # resolve a conflict. A git older than 2.36 reads each merge as empty.
    patch_args = [*_PLAIN_NAMES, "log", "-p", *_DIFF, "--format=@@commit %h", span]
    patch = git([*patch_args, "--remerge-diff"], deadline, repository)
    if patch is None:
        patch = git(patch_args, deadline, repository)
    identities = git(
        ["log", "-z", "--format=%h%n%an%n%ae%n%cn%n%ce", span], deadline, repository
    )
    if messages is None or names is None or patch is None:
        return None
    patterns = checks()
    parts = []
    for record in (identities or "").split("\0"):
        commit, _, body = record.lstrip("\n").partition("\n")
        parts.append((commit, body))
    found = first_match(parts, private_words())
    if found is not None:
        return found[1], f"{found[0]} in its author or committer"

    parts = []
    for record in messages.split("\0"):
        commit, _, body = record.lstrip("\n").partition("\n")
        parts.append((commit, body))
    found = first_match(parts, patterns)
    if found is not None:
        return found[1], found[0]

    parts = []
    commit = ""
    for token in names.split("\0"):
        if token.startswith("@@commit "):
            commit = token.split(" ", 1)[1]
        elif token.strip("\n"):
            parts.append((commit, token.lstrip("\n")))
    found = first_match(parts[:SCAN_FILES], patterns)
    if found is not None:
        return found[1], f"{found[0]} in the name of a file"

    parts = []
    for block in patch.split("\n@@commit "):
        commit, _, body = block.removeprefix("@@commit ").partition("\n")
        parts.extend((commit, text) for text in added_text(body) if text)
    found = first_match(parts, patterns)
    if found is not None:
        return found[1], found[0]
    return None


def pre_commit() -> int:
    """Run as ``.githooks/pre-commit``: return 1 to stop the commit."""
    try:
        warn_if_list_unused("pre-commit")
        reason = staged_finding()
    except Exception:
        return 0
    if reason is None:
        return 0
    sys.stderr.write(f"pre-commit: {reason}\n")
    return 1


def comment_char() -> str:
    """Return the comment character of git: ``core.commentChar``, or ``#``.

    With ``auto``, git picks a character that no line of the message
    starts with. The hook cannot see that choice, so it reads ``#``.
    """
    found = git(["config", "--get", "core.commentChar"], Deadline(SCAN_TIMEOUT))
    value = (found or "").strip()
    return value if value and value != "auto" else COMMENT


def commit_msg(argv: list[str]) -> int:
    """Run as ``.githooks/commit-msg`` on the message file git names."""
    try:
        data = Path(argv[0]).read_bytes()[:SCAN_BYTES]
        warn_if_list_unused("commit-msg")
        reason = message_finding(data.decode("utf-8", "replace"), comment_char())
        reason = reason or identity_finding()
    except Exception:
        return 0
    if reason is None:
        return 0
    sys.stderr.write(f"commit-msg: {reason}\n")
    return 1


def text_finding(text: str) -> str | None:
    """Return why *text* must not become public, or None.

    Read every line. A pull request body starts its headings with ``#``,
    so no line is a comment here.
    """
    found = first_match([("text", text)], checks())
    if found is not None:
        return f"The text adds {found[0]}, and the repository is public. Remove it."
    return None


def scan_text(argv: list[str]) -> int:
    """Run as ``poe scan-text FILE...``. Return 1 when a file holds a match.

    Unlike the git hooks, a file that cannot be read fails, because the
    caller asked for this one scan and must not read silence as a pass.
    """
    if not argv:
        sys.stderr.write("scan-text: name the files to scan\n")
        return 2
    warn_if_list_unused("scan-text")
    status = 0
    for name in argv:
        try:
            data = Path(name).read_bytes()[:SCAN_BYTES]
        except OSError as exc:
            sys.stderr.write(f"scan-text: {name}: {exc.strerror}\n")
            status = 2
            continue
        reason = text_finding(data.decode("utf-8", "replace"))
        if reason is not None:
            sys.stderr.write(f"scan-text: {printable(name)}: {reason}\n")
            status = max(status, 1)
    return status


if __name__ == "__main__":
    sys.exit(scan_text(sys.argv[1:]))

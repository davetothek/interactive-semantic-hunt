"""Stop a shell command that cannot be undone.

PreToolUse on Bash. Three groups of commands are judged:

- A push to the default branch and a forced push are denied. The first
  breaks the repository's own rule, and the second rewrites history.
- A push of a tag publishes to PyPI. It is allowed for one release tag
  ``vX.Y.Z`` alone, when its commit is on ``origin/main`` and its
  ``pyproject.toml`` declares ``X.Y.Z``. That is the last step of
  ``/release``, after its pull request merged. A tag ``vscode-vX.Y.Z``
  publishes the VS Code extension to the Marketplace. It is allowed
  alone, when its commit is on ``origin/main`` and the manifest of the
  extension declares ``X.Y.Z``. Every other tag push is denied, and so
  is one the hook cannot check.
- A push of a branch is denied when a commit it adds holds what looks
  like a secret, or a word of the private list, in an added line or in
  its message. The repository is public. The list is a file outside the
  repository, ``PRIVATE_WORDS``, so the words it holds stay private.
- A command that discards uncommitted work is denied. A model once
  reverted its own unfinished rewrite with ``git checkout -- file``.
- A command that adds a dependency asks first. The repository's ground
  rule says so.

A compound command is judged one segment at a time, so ``cd x && git
push origin main`` is still a push to main.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from _common import Decision, allow, answer, ask, deny, read_input

HOOK = "guard_git"

PROTECTED_BRANCHES = frozenset({"main", "master"})

# A push target that names a tag. Tags in this repository are versions.
_TAG_LIKE = re.compile(r"^(refs/tags/|v\d|vscode-v\d)")

# The one tag a push may carry: a release, as ``/release`` names it.
_RELEASE_TAG = re.compile(r"^(?:refs/tags/)?(v(\d+\.\d+\.\d+))$")

# The tag of a release of the VS Code extension, which ships apart.
_EXTENSION_TAG = re.compile(r"^(?:refs/tags/)?(vscode-v(\d+\.\d+\.\d+))$")

# The file where the extension declares its version.
EXTENSION_MANIFEST = "contrib/vscode/package.json"

# The version a ``pyproject.toml`` declares.
_VERSION_LINE = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)

# What a secret looks like, by kind. A match names the kind and the
# commit, never the text, so the deny holds no copy of the secret.
SECRETS = {
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{22,})"),
    "Anthropic key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    "OpenAI key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}"),
    "AWS key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "JSON web token": re.compile(r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\."),
    "password": re.compile(
        r"(?i)\b(?:password|passwd|secret|api_?key)\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']"
    ),
}

# The words of the private list, one expression a line, matched in any
# case. ``#`` starts a comment. ISH_PRIVATE_WORDS names another file.
PRIVATE_WORDS = Path("~/.config/ish/private-words").expanduser()

# How long the scan of a push may take, at most, before it gives up.
SCAN_TIMEOUT = 20

RELEASE_REMOTE = "origin"
RELEASED_FROM = "origin/main"

# Seconds one git query may take before the tag counts as unchecked.
GIT_TIMEOUT = 5

# A command that moves the shell to another directory. After it, the
# hook cannot tell which repository a tag push reads.
_MOVES = frozenset({"cd", "pushd", "popd"})

# A short option cluster that carries ``-f``, such as ``-f`` or ``-fu``.
_FORCE_SHORT = re.compile(r"^-[a-zA-Z]*f[a-zA-Z]*$")

# Where one shell command ends and the next starts.
_SEGMENT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")

# A leading ``NAME=value`` that sets an environment variable.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# A redirection is no argument of the command. Its operator holds the
# target in the same word, as in 2>&1, or stands alone before it.
_REDIRECTION = re.compile(r"^(?:\d+|&)?(?:>>?|<)")
_REDIRECTION_ALONE = re.compile(r"^(?:\d+|&)?(?:>>?|<<?)$")

DEPENDENCY_COMMANDS = (
    ("uv", "add"),
    ("uv", "remove"),
    ("uv", "pip"),
    ("pip", "install"),
    ("pip3", "install"),
    ("poetry", "add"),
)


def judge(command: str, cwd: str | None = None) -> Decision:
    """Return the decision for one Bash command line run in *cwd*."""
    where = cwd or os.getcwd()
    moved = False
    worst = allow()
    for segment in _SEGMENT.split(command):
        verdict = _judge_segment(segment, None if moved else where)
        worst = _stricter(worst, verdict)
        tokens = _tokens(segment)
        moved = moved or bool(tokens and tokens[0] in _MOVES)
    return worst


def _stricter(first: Decision, second: Decision) -> Decision:
    """Return the decision that constrains more. Deny beats ask beats allow."""
    order = {"allow": 0, "ask": 1, "deny": 2}
    return second if order[second.kind] > order[first.kind] else first


def _judge_segment(segment: str, cwd: str | None) -> Decision:
    """Judge one command. A *cwd* of None means the directory is unknown."""
    tokens = _without_redirections(_tokens(segment))
    while tokens and _ASSIGNMENT.match(tokens[0]):
        tokens = tokens[1:]
    if not tokens:
        return allow()

    for prefix in DEPENDENCY_COMMANDS:
        if tuple(tokens[: len(prefix)]) == prefix:
            return ask("ask before adding a dependency")

    if tokens[0] != "git":
        return allow()

    # Skip ``git -C dir`` and other options before the subcommand.
    rest = _after_git_options(tokens[1:])
    if not rest:
        return allow()
    subcommand, args = rest[0], rest[1:]

    if subcommand == "push":
        options = tokens[1 : len(tokens) - len(rest)]
        return _judge_push(args, _repository(options, cwd))
    if subcommand == "checkout":
        return _judge_checkout(args)
    if subcommand == "restore":
        return _judge_restore(args)
    if subcommand == "reset" and "--hard" in args:
        return deny("git reset --hard discards uncommitted work.")
    if subcommand == "stash" and args and args[0] in ("drop", "clear"):
        return deny(f"git stash {args[0]} discards stashed work.")
    if subcommand == "clean" and any(_FORCE_SHORT.match(a) for a in args):
        return deny("git clean -f deletes files that are not committed.")
    return allow()


def _judge_push(args: list[str], repository: str | None) -> Decision:
    if "--force" in args or any(_FORCE_SHORT.match(a) for a in args):
        return deny("git push --force rewrites history. Push without it.")
    if "--tags" in args or "--follow-tags" in args:
        return deny(
            "Pushing tags publishes to PyPI or to the Marketplace. "
            f"Push one release tag alone: git push {RELEASE_REMOTE} vX.Y.Z"
        )

    positional = [a for a in args if not a.startswith("-")]
    for target in positional[1:]:
        # A refspec is ``src:dst``. The destination is what is written.
        destination = target.rsplit(":", 1)[-1]
        if destination in PROTECTED_BRANCHES:
            return deny(
                f"Pushing to {destination} is not allowed. Push a branch and open a PR."
            )
        if _TAG_LIKE.match(destination):
            return _judge_tag_push(positional, repository)

    if any(a.startswith("--force-with-lease") for a in args):
        return ask("a lease push still rewrites the branch on the remote")
    if repository is not None:
        source = positional[1].split(":", 1)[0] if len(positional) > 1 else "HEAD"
        return _judge_content(repository, source or "HEAD")
    return allow()


def _judge_content(repository: str, source: str) -> Decision:
    """Deny a push whose new commits add a secret or a private word.

    Read every commit on *source* that ``RELEASED_FROM`` lacks: each
    line of its message, and the lines it adds. The messages come from a
    pass of their own, because a diff filter drops a message line that
    starts with a dash or a space. Allow when git cannot say, because a
    broken check must not stop the work.
    """
    span = f"{RELEASED_FROM}..{source}"
    messages = _log(repository, ["-z", "--format=%h%n%B", span])
    diffs = _log(repository, ["-p", "--no-color", "--format=@@commit %h", span])
    if messages is None or diffs is None:
        return allow()
    checks = {**SECRETS, **_private_words()}
    for record in messages.split("\0"):
        commit, _, body = record.lstrip("\n").partition("\n")
        for line in body.splitlines():
            kind = _match(line, checks)
            if kind is not None:
                return _deny_push(commit, kind)
    commit = ""
    for line in diffs.splitlines():
        if line.startswith("@@commit "):
            commit = line.split(" ", 1)[1]
            continue
        if line.startswith(("-", " ", "+++", "diff ", "index ", "@@")):
            continue
        kind = _match(line, checks)
        if kind is not None:
            return _deny_push(commit, kind)
    return allow()


def _log(repository: str, args: list[str]) -> str | None:
    """Return what ``git log`` prints, or None when it fails or cannot run."""
    try:
        found = subprocess.run(
            ["git", "-C", repository, "log", *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SCAN_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found.stdout if found.returncode == 0 else None


def _match(line: str, checks: dict[str, re.Pattern[str]]) -> str | None:
    """Return the kind of the first check that *line* matches, or None."""
    for kind, pattern in checks.items():
        if pattern.search(line):
            return kind
    return None


def _deny_push(commit: str, kind: str) -> Decision:
    return deny(
        f"Commit {commit} adds {kind}, and the repository is public. "
        "Remove it from the commit, then push."
    )


def _private_words() -> dict[str, re.Pattern[str]]:
    """Return each expression of the private list, by the name a deny gives it."""
    path = Path(os.environ.get("ISH_PRIVATE_WORDS") or PRIVATE_WORDS)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    words: dict[str, re.Pattern[str]] = {}
    for number, line in enumerate(lines, start=1):
        word = line.split("#", 1)[0].strip()
        if not word:
            continue
        try:
            pattern = re.compile(word, re.IGNORECASE)
        except re.error:
            continue
        words[f"word {number} of the private list {path}"] = pattern
    return words


def _judge_tag_push(positional: list[str], repository: str | None) -> Decision:
    """Allow a push of one merged release tag. Deny every other tag push."""
    if len(positional) != 2 or positional[0] != RELEASE_REMOTE:
        return deny(
            "Pushing a tag publishes to PyPI or to the Marketplace. "
            f"Push one release tag alone: git push {RELEASE_REMOTE} vX.Y.Z"
        )
    extension = _EXTENSION_TAG.match(positional[1])
    found = extension or _RELEASE_TAG.match(positional[1])
    if found is None:
        return deny(f"{positional[1]} is not a release tag vX.Y.Z or vscode-vX.Y.Z.")
    tag, version = found.groups()
    if repository is None:
        return deny("Cannot tell which repository the tag push reads. Drop the cd.")

    commit = _git(repository, "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}")
    if commit is None:
        return deny(f"Cannot find the tag {tag} in {repository}.")
    if _git(repository, "merge-base", "--is-ancestor", commit, RELEASED_FROM) is None:
        return deny(
            f"{tag} is not on {RELEASED_FROM}. Merge the release pull request, "
            "then fetch origin main."
        )
    if extension is not None:
        manifest = _git(repository, "show", f"{commit}:{EXTENSION_MANIFEST}")
        if _manifest_version(manifest) != version:
            return deny(
                f"{EXTENSION_MANIFEST} at {tag} does not declare version {version}."
            )
        return allow()
    pyproject = _git(repository, "show", f"{commit}:pyproject.toml")
    declared = _VERSION_LINE.search(pyproject or "")
    if declared is None or declared.group(1) != version:
        return deny(f"pyproject.toml at {tag} does not declare version {version}.")
    return allow()


def _manifest_version(manifest: str | None) -> str | None:
    """Return the version a ``package.json`` declares, or None when it has none."""
    try:
        declared = json.loads(manifest or "")
    except ValueError:
        return None
    version = declared.get("version") if isinstance(declared, dict) else None
    return version if isinstance(version, str) else None


def _git(repository: str, *args: str) -> str | None:
    """Return what git prints, stripped, or None when it fails or cannot run."""
    try:
        result = subprocess.run(
            ["git", "-C", repository, *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _repository(options: list[str], cwd: str | None) -> str | None:
    """Return the directory git runs in: *cwd*, moved by each ``-C``."""
    if cwd is None:
        return None
    where = cwd
    for index, option in enumerate(options[:-1]):
        if option == "-C":
            where = os.path.join(where, options[index + 1])
    return where


def _judge_checkout(args: list[str]) -> Decision:
    if "--" in args or "." in args:
        return deny(
            "git checkout -- <path> discards uncommitted work. "
            "Use git stash to keep it, or commit first."
        )
    return allow()


def _judge_restore(args: list[str]) -> Decision:
    staged = "--staged" in args or "-S" in args
    worktree = "--worktree" in args or "-W" in args
    if staged and not worktree:
        return allow()
    return deny(
        "git restore <path> discards uncommitted work. "
        "Use git stash to keep it, or commit first."
    )


def _after_git_options(tokens: list[str]) -> list[str]:
    """Return the tokens from the subcommand on."""
    index = 0
    takes_value = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
    while index < len(tokens) and tokens[index].startswith("-"):
        step = 2 if tokens[index] in takes_value else 1
        index += step
    return tokens[index:]


def _without_redirections(tokens: list[str]) -> list[str]:
    """Return the words of a command without its redirections and their targets."""
    words: list[str] = []
    skip = False
    for token in tokens:
        if skip:
            skip = False
        elif _REDIRECTION_ALONE.match(token):
            skip = True
        elif not _REDIRECTION.match(token):
            words.append(token)
    return words


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        # An unbalanced quote. Judge the words as they stand.
        return segment.split()


def main() -> int:
    data = read_input()
    if data is None or data.get("tool_name") != "Bash":
        return 0
    command = data.get("tool_input", {}).get("command", "")
    if not isinstance(command, str):
        return 0
    cwd = data.get("cwd")
    return answer(judge(command, cwd if isinstance(cwd, str) else None), HOOK)


if __name__ == "__main__":
    sys.exit(main())

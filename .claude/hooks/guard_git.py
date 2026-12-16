"""Stop a shell command that cannot be undone, or that publishes a secret.

PreToolUse on Bash. The hook judges these commands:

- A push to the default branch, and a forced push. The first breaks the
  rule of the repository. The second rewrites history.
- A push of a tag, which publishes to PyPI. One release tag ``vX.Y.Z``
  may go alone, when its commit is on ``origin/main`` and its
  ``pyproject.toml`` declares ``X.Y.Z``. This is the last step of
  ``/release``.
- A push of a tag ``vscode-vX.Y.Z``, which publishes the VS Code
  extension to the Marketplace. It may go alone, when its commit is on
  ``origin/main`` and the manifest of the extension declares ``X.Y.Z``.
  The hook denies every other tag push, and each one it cannot check.
- A push of a branch whose new commits add a secret or a word of the
  private list. ``secret_scan`` reads each message, each added line, and
  the name of each added file. The repository is public.
- A command that stops the git hooks of ``.githooks``, which scan each
  commit for a secret: ``commit --no-verify``, a ``core.hooksPath`` that
  points away from ``<top>/.githooks``, and a commit in a clone that has
  no such ``core.hooksPath``. The hook judges these only in a clone whose
  top holds ``.githooks/pre-commit``, so another repository keeps its
  own hooks.
- A command that discards uncommitted work. A model once reverted its
  own unfinished rewrite with ``git checkout -- file``.
- A command that adds a dependency. The hook asks first, as the rule of
  the repository says.

The hook judges a compound command one segment at a time, so ``cd x &&
git push origin main`` is still a push to main. When the check of one
segment fails, the hook allows that segment and still judges the others.
"""

import json
import os
import re
import shlex
import subprocess
import sys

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

# The directory of the git hooks that scan each commit for a secret,
# and the one command that sets it up in a clone.
HOOKS_DIR = ".githooks"
HOOKS_SETUP = "git config core.hooksPath .githooks"

# The short options of ``git commit`` whose value can follow in the
# next word, and the ones whose value can only follow in the same word.
_COMMIT_SHORT_VALUES = frozenset("mFCct")
_COMMIT_SHORT_OPTIONAL = frozenset("Su")

# The long options of ``git commit`` whose value can follow in the next
# word.
_COMMIT_LONG_VALUES = frozenset(
    {
        "--message",
        "--file",
        "--trailer",
        "--author",
        "--date",
        "--template",
        "--reuse-message",
        "--reedit-message",
        "--fixup",
        "--squash",
        "--cleanup",
        "--pathspec-from-file",
    }
)

# A ``git config`` word that reads a key and writes nothing.
_CONFIG_READS = frozenset({"--get", "--get-all", "--get-regexp", "get", "list"})

# A ``git config`` word that removes a key.
_CONFIG_REMOVES = frozenset({"--unset", "--unset-all", "unset", "--remove-section"})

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
        try:
            verdict = _judge_segment(segment, None if moved else where)
        except Exception:
            # A broken check must not stop the work, and the other
            # segments of the line are still judged.
            verdict = allow()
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
    sets_hooks = False
    while tokens and _ASSIGNMENT.match(tokens[0]):
        sets_hooks = sets_hooks or _sets_hooks_path(tokens[0])
        tokens = tokens[1:]
    if not tokens:
        return allow()

    for prefix in DEPENDENCY_COMMANDS:
        if tuple(tokens[: len(prefix)]) == prefix:
            return ask("ask before adding a dependency")

    if tokens[0] != "git":
        guarded = sets_hooks and _clone(cwd) is not None
        return _deny_hooks_path() if guarded else allow()

    # Skip ``git -C dir`` and other options before the subcommand.
    rest = _after_git_options(tokens[1:])
    options = tokens[1 : len(tokens) - len(rest)]
    repository = _repository(options, cwd)
    hooks = _hooks_path_option(options)
    if sets_hooks or hooks is not None:
        clone = _clone(repository)
        if clone is not None and (sets_hooks or not _at_hooks(hooks, clone[0])):
            return _deny_hooks_path()
    if not rest:
        return allow()
    subcommand, args = rest[0], rest[1:]

    if subcommand == "push":
        return _judge_push(args, repository)
    if subcommand == "commit":
        return _judge_commit(args, repository, hooks is not None)
    if subcommand == "config":
        return _judge_config(args, repository)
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

    ``secret_scan`` reads every commit on *source* that ``RELEASED_FROM``
    lacks. Allow when the scan fails, because a broken check must not
    stop the work. The other segments of the line are still judged.
    """
    try:
        import secret_scan

        found = secret_scan.push_finding(repository, f"{RELEASED_FROM}..{source}")
    except Exception:
        return allow()
    if found is None:
        return allow()
    commit, what = found
    return deny(
        f"Commit {commit} adds {what}, and the repository is public. "
        "Remove it from the commit, then push."
    )


def _judge_commit(
    args: list[str], repository: str | None, hooks_given: bool
) -> Decision:
    """Deny a commit that the git hooks of ``HOOKS_DIR`` do not scan.

    Judge only a clone whose top holds ``.githooks/pre-commit``, so a
    commit in another repository, or on an old branch of this one, is
    allowed. Allow when git cannot say, because a broken check must not
    stop the work.
    """
    clone = _clone(repository)
    if clone is None or repository is None:
        return allow()
    if _skips_hooks(args):
        return deny(
            "git commit --no-verify skips the secret scan of .githooks. "
            "Commit without it."
        )
    top, hooks = clone
    if hooks_given or _at_hooks(hooks, top, base=repository):
        return allow()
    return deny(
        "The git hooks of .githooks do not run in this clone, so nothing "
        f"scans the commit for a secret. Run this once: {HOOKS_SETUP}"
    )


def _clone(repository: str | None) -> tuple[str, str] | None:
    """Return the top of the clone and where git finds its hooks.

    Return None when git cannot say, or when the top holds no
    ``.githooks/pre-commit``. Git gives the hooks path relative to
    *repository*.
    """
    if repository is None:
        return None
    found = _git(repository, "rev-parse", "--show-toplevel", "--git-path", "hooks")
    lines = (found or "").splitlines()
    if len(lines) != 2:
        return None
    top, hooks = lines
    if not os.path.isfile(os.path.join(top, HOOKS_DIR, "pre-commit")):
        return None
    return top, hooks


def _at_hooks(path: str | None, top: str, base: str | None = None) -> bool:
    """Return True when *path* names ``HOOKS_DIR`` at the top of the clone.

    A relative *path* starts at *base*, or at *top*, where git runs a
    hook. git expands a leading ``~`` of ``core.hooksPath``.
    """
    if path is None or not path:
        return False
    where = os.path.join(base or top, os.path.expanduser(path))
    return os.path.realpath(where) == os.path.realpath(os.path.join(top, HOOKS_DIR))


def _skips_hooks(args: list[str]) -> bool:
    """Return True when the options of ``git commit`` hold ``--no-verify`` or ``-n``."""
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if word == "--":
            return False
        if word.startswith("--"):
            name, equals, _ = word.partition("=")
            if name.startswith("--no-v") and "--no-verify".startswith(name):
                return True
            if name in _COMMIT_LONG_VALUES and not equals:
                index += 1
            continue
        if not word.startswith("-"):
            continue
        for position, letter in enumerate(word[1:], start=2):
            if letter == "n":
                return True
            if letter in _COMMIT_SHORT_OPTIONAL:
                break
            if letter in _COMMIT_SHORT_VALUES:
                if not word[position:]:
                    index += 1
                break
    return False


def _judge_config(args: list[str], repository: str | None) -> Decision:
    """Deny a ``git config`` that moves ``core.hooksPath`` away from ``HOOKS_DIR``.

    Judge only a clone that holds the git hooks, so another repository
    may set its own hooks.
    """
    key = next(
        (i for i, word in enumerate(args) if word.lower() == "core.hookspath"), None
    )
    if key is None or any(word in _CONFIG_READS for word in args[:key]):
        return allow()
    clone = _clone(repository)
    if clone is None:
        return allow()
    if any(word in _CONFIG_REMOVES for word in args[:key]):
        return _deny_hooks_path()
    value = next((word for word in args[key + 1 :] if not word.startswith("-")), None)
    if value is None or _at_hooks(value, clone[0]):
        return allow()
    return _deny_hooks_path()


def _hooks_path_option(options: list[str]) -> str | None:
    """Return the ``core.hooksPath`` that a ``-c`` before the subcommand sets.

    A ``--config-env`` takes the value from the environment, which the
    hook cannot read, so it counts as a path elsewhere.
    """
    found = None
    for index, option in enumerate(options):
        given = options[index + 1] if index + 1 < len(options) else ""
        if option == "-c":
            setting = given
        elif option.startswith("-c") and option[2:3] != "-":
            setting = option[2:]
        elif option == "--config-env" or option.startswith("--config-env="):
            setting = option.partition("=")[2] or given
            if setting.partition("=")[0].lower() == "core.hookspath":
                found = ""
            continue
        else:
            continue
        name, _, value = setting.partition("=")
        if name.lower() == "core.hookspath":
            found = value
    return found


def _sets_hooks_path(assignment: str) -> bool:
    """Return True when an environment assignment gives git a ``core.hooksPath``."""
    name, _, value = assignment.partition("=")
    return name.startswith("GIT_CONFIG") and "hookspath" in value.lower()


def _deny_hooks_path() -> Decision:
    return deny(
        "core.hooksPath must point at .githooks, where the secret scan of each "
        f"commit runs. Keep it there: {HOOKS_SETUP}"
    )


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
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # A NUL or a lone surrogate in an argument raises ValueError.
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
    takes_value = {
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--config-env",
    }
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

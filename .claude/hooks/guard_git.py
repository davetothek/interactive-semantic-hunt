"""Stop a shell command that cannot be undone, or that publishes a secret.

PreToolUse on Bash. The hook judges these commands:

- A push to the default branch, and a forced push. The first breaks the
  rule of the repository. The second rewrites history.
- A ``gh api`` call that writes the refs, a merge, or a branch protection
  of the repository. Such a call can move ``main`` with no push.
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
  no such ``core.hooksPath``. In a worktree, ``.githooks`` at the top of
  the main checkout counts too. The hook judges these only in a clone whose
  top holds ``.githooks/pre-commit``, so another repository keeps its
  own hooks.
- A command that discards uncommitted work. A model once reverted its
  own unfinished rewrite with ``git checkout -- file``.
- A command that adds a dependency. The hook asks first, as the rule of
  the repository says.

The hook judges a compound command one segment at a time, so ``cd x &&
git push origin main`` is still a push to main. When the check of one
segment fails, the hook allows that segment and still judges the others.

The hook does not judge the body of a heredoc that ``git`` or ``gh``
reads as a message. This is one narrow shape, and ``_data_bodies`` names
each condition. A line with any construct that the hook cannot read
exactly keeps each body, and the hook judges each line of it as a
command.
"""

import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field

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

# The files that the hooks of the main checkout need to scan a commit
# made in a worktree: both git hooks, and the scan they run.
_MAIN_SCAN = (
    f"{HOOKS_DIR}/pre-commit",
    f"{HOOKS_DIR}/commit-msg",
    ".claude/hooks/secret_scan.py",
)

# The arguments of ``git rev-parse`` that read the top of the checkout
# and the hooks path, and the ones that read the absolute common git
# directory. ``--path-format`` needs git 2.31.
_REV_PARSE = ("rev-parse", "--show-toplevel", "--git-path", "hooks")
_COMMON_DIR = ("--path-format=absolute", "--git-common-dir")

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

# A heredoc whose delimiter has quotes. Only a line that holds one is
# read for a body that is a message.
_QUOTED_HEREDOC = re.compile(r"<<-?[ \t]*['\"]")

# One token of a line that the hook can read exactly. A character that
# no token matches, such as a ``$`` outside ``"$(``, a backslash, a
# ``#``, a ``(``, or a ``{``, keeps every body of the line.
_TOKEN = re.compile(
    r"""(?P<space>[ \t]+)
    |(?P<heredoc><<(?P<dash>-?)[ \t]*(?P<quote>['"])
        (?P<delimiter>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)(?=[ \t\n;&|<>)]|$))
    |(?P<redirect>(?:[012]?>>?|&>>?)(?:&[012](?![0-9]))?|<)
    |(?P<separator>&&|\|\||\|&|[;|&\n])
    |(?P<open>"\$\()
    |(?P<close>\)")
    |(?P<word>(?:[A-Za-z0-9_./@%+=:,~-]|'[^']*'|"[^"$`\\]*")+)""",
    re.VERBOSE,
)

# The commands that read a heredoc as a message: the subcommand, and
# the options that name the input, ``-``, as the file of the message.
_MESSAGE_INPUT = {
    ("git", "commit"): frozenset({"-F", "--file"}),
    ("git", "tag"): frozenset({"-F", "--file"}),
    ("gh", "issue"): frozenset({"-F", "--body-file"}),
    ("gh", "pr"): frozenset({"-F", "--body-file"}),
    ("gh", "api"): frozenset({"--input"}),
}

# The ``gh`` subcommands, and their options, whose whole value can be
# ``"$(cat <<'WORD' ... )"``.
_GH_TEXT = frozenset({"issue", "pr", "release"})
_GH_TEXT_OPTIONS = frozenset({"--body", "--title", "-b", "-t"})

# A git option that opens the editor: a short cluster with ``-e``, or
# with ``-c`` of ``git commit``, or a long option such as ``--edit``.
# The editor can run the message as a script.
_EDITS = re.compile(r"^-[A-Za-z]*[ec][A-Za-z]*$|^--\w*edit")

# A gh option that gives the body to an editor or to a browser: a short
# cluster with ``-e`` or ``-w``, ``--editor``, or ``--web``.
_GH_EDITS = re.compile(r"^-[A-Za-z]*[ew][A-Za-z]*$|^--(?:editor|web)(?:=|$)")


def _edits(words: list[str]) -> bool:
    """Return True when an option of the git or gh command opens an editor."""
    found = {"git": _EDITS, "gh": _GH_EDITS}.get(words[0]) if words else None
    return found is not None and any(map(found.match, words))


# The commands that change how the shell reads a later command name or
# where its output goes.
_SHELL_STATE = frozenset(
    {
        "alias",
        "builtin",
        "coproc",
        "declare",
        "enable",
        "eval",
        "exec",
        "export",
        "function",
        "hash",
        "local",
        "readonly",
        "set",
        "shopt",
        "source",
        ".",
        "trap",
        "typeset",
    }
)

# The options of ``gh api`` that take a value, the short ones as letters.
_GH_API_LONG_VALUES = frozenset(
    {
        "--method",
        "--header",
        "--raw-field",
        "--field",
        "--input",
        "--jq",
        "--template",
        "--hostname",
        "--preview",
        "--cache",
    }
)
_GH_API_SHORT_VALUES = frozenset("XHfFpqt")

# The options of ``gh api`` that add a parameter. With one of them and no
# method, gh sends a POST.
_GH_API_PARAMETERS = frozenset({"-f", "-F", "--raw-field", "--field", "--input"})

# The endpoints of the REST API that move a branch with no push: the
# refs, a merge, the merge of a pull request, and a branch protection.
_GH_API_GUARDED = re.compile(
    r"^repos/[^/]+/[^/]+/(?:git/refs?(?:/|$)|merges$|pulls/[^/]+/merge$"
    r"|branches/.+/protection(?:/|$))",
    re.IGNORECASE,
)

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
    command = _without_data_bodies(command)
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

    if tokens[:2] == ["gh", "api"] and _writes_a_branch(tokens[2:]):
        return deny(
            "gh api writes the refs, a merge, or a branch protection of the "
            "repository. Push a branch and open a PR, or merge with gh pr merge."
        )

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
        if clone is not None and (sets_hooks or not _at_hooks(hooks, clone)):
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


def _writes_a_branch(args: list[str]) -> bool:
    """Return True when ``gh api`` *args* send a write to a guarded endpoint.

    A write is any method other than GET. gh sends GET by default, and
    POST when an option adds a parameter and no option names the method.
    """
    method = None
    parameters = False
    endpoint = None
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if word.startswith("--") and len(word) > 2:
            name, equals, value = word.partition("=")
            if name not in _GH_API_LONG_VALUES:
                continue
            if not equals:
                value = args[index] if index < len(args) else ""
                index += 1
        elif word.startswith("-") and len(word) > 1:
            # A short cluster such as ``-iXPOST``: flags, then one letter
            # whose value is the rest of the word or the next word.
            letter = next((c for c in word[1:] if c in _GH_API_SHORT_VALUES), None)
            if letter is None:
                continue
            name, value = f"-{letter}", word[word.index(letter) + 1 :]
            if not value:
                value = args[index] if index < len(args) else ""
                index += 1
        else:
            endpoint = word if endpoint is None else endpoint
            continue
        if name in ("-X", "--method"):
            method = value.upper()
        parameters = parameters or name in _GH_API_PARAMETERS
    if endpoint is None:
        return False
    if (method or ("POST" if parameters else "GET")) == "GET":
        return False
    return _GH_API_GUARDED.match(_api_path(endpoint)) is not None


def _api_path(endpoint: str) -> str:
    """Return the path of a ``gh api`` endpoint, as the server reads it.

    Drop the scheme and host of a full URL, the query, the ``api/v3``
    prefix of GitHub Enterprise, and each ``.`` and ``..`` step.
    """
    path = re.sub(r"^[a-z]+://[^/]*", "", endpoint, flags=re.IGNORECASE)
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = posixpath.normpath("/" + path).lstrip("/")
    return re.sub(r"^api/v3/", "", path, flags=re.IGNORECASE)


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
    if hooks_given or _at_hooks(clone.hooks, clone, base=repository):
        return allow()
    return deny(
        "The git hooks of .githooks do not run in this clone, so nothing "
        f"scans the commit for a secret. Run this once: {HOOKS_SETUP}"
    )


@dataclass(frozen=True)
class _Clone:
    """The checkout that runs git, and the hooks that guard its commits.

    *main* is the top of the main checkout of the clone, or None when the
    hook cannot find one that holds each file of ``_MAIN_SCAN``. Claude
    Code writes the absolute path of its ``.githooks`` to the shared
    ``core.hooksPath`` when it makes a worktree. git then runs the scan
    of the main checkout in each worktree. That scan comes from the branch
    of the main checkout, which can differ from the branch of the worktree.
    """

    top: str
    hooks: str
    main: str | None


def _clone(repository: str | None) -> _Clone | None:
    """Return the checkout of *repository* and where git finds its hooks.

    Return None when git cannot say, or when the top holds no
    ``.githooks/pre-commit``. Git gives the hooks path relative to
    *repository*. One call of git reads all three paths, because the
    hook runs on every Bash command. A git older than 2.31 does not know
    ``--path-format`` and gives another count of lines. Then a second
    call reads the top and the hooks path alone, and the clone has no
    main checkout.
    """
    if repository is None:
        return None
    found = _git(repository, *_REV_PARSE, *_COMMON_DIR)
    lines = (found or "").splitlines()
    if len(lines) == 3:
        top, hooks, common = lines
        main = _main_checkout(common)
    else:
        lines = (_git(repository, *_REV_PARSE) or "").splitlines()
        if len(lines) != 2:
            return None
        (top, hooks), main = lines, None
    if not _holds_hooks(top):
        return None
    return _Clone(top, hooks, main)


def _main_checkout(common: str) -> str | None:
    """Return the top of the main checkout whose git directory is *common*.

    Only a ``.git`` directory has a checkout around it. A bare clone or a
    separate git directory has no such top, so return None. Return None
    also when the main checkout lacks a file of ``_MAIN_SCAN``, because
    its hooks then do not scan each commit for a secret.
    """
    if os.path.basename(common) != ".git":
        return None
    main = os.path.dirname(common)
    held = all(os.path.isfile(os.path.join(main, name)) for name in _MAIN_SCAN)
    return main if held else None


def _holds_hooks(top: str) -> bool:
    """Return True when *top* holds the secret scan of ``HOOKS_DIR``."""
    return os.path.isfile(os.path.join(top, HOOKS_DIR, "pre-commit"))


def _at_hooks(path: str | None, clone: _Clone, base: str | None = None) -> bool:
    """Return True when *path* names ``HOOKS_DIR`` at a top of the clone.

    A top is the checkout that runs git, or the main checkout. A relative
    *path* starts at *base*, or at the top, where git runs a hook. git
    expands a leading ``~`` of ``core.hooksPath``.
    """
    if path is None or not path:
        return False
    where = os.path.realpath(os.path.join(base or clone.top, os.path.expanduser(path)))
    tops = (clone.top,) if clone.main is None else (clone.top, clone.main)
    return any(where == os.path.realpath(os.path.join(t, HOOKS_DIR)) for t in tops)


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
    if value is None or _at_hooks(value, clone):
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


@dataclass
class _Command:
    """One command of a line that the hook reads exactly.

    ``loose`` is True when a redirection sends the output of the
    command anywhere but the terminal, the other standard stream, or
    ``/dev/null``.
    """

    depth: int
    words: list[str] = field(default_factory=list)
    heredocs: int = 0
    substitution: bool = False
    piped: bool = False
    loose: bool = False


def _without_data_bodies(command: str) -> str:
    """Return *command* without the heredoc bodies that are only a message."""
    if _QUOTED_HEREDOC.search(command) is None:
        return command
    bodies = _data_bodies(command)
    if not bodies:
        return command
    kept: list[str] = []
    start = 0
    for body_start, body_end in bodies:
        kept.append(command[start:body_start])
        start = body_end
    kept.append(command[start:])
    return "".join(kept)


def _data_bodies(command: str) -> list[tuple[int, int]] | None:
    """Return the span of each heredoc body in *command* that is a message.

    Return None unless the hook reads the whole line exactly and each
    heredoc in it has this shape:

    - The delimiter is a plain word in quotes, so the shell expands
      nothing in the body. The delimiter line is the word alone, after
      the leading tabs of ``<<-``, with an optional carriage return.
    - No other body line starts with the word, and no body line ends in
      a backslash. Inside ``$(...)``, bash also ends a body at a line
      such as ``EOF)``.
    - ``git commit`` or ``git tag`` with ``-F -`` and no editor, ``gh
      issue`` or ``gh pr`` with ``--body-file -``, or ``gh api`` with
      ``--input -`` reads the body. Or ``"$(cat <<'WORD' ...)"`` is the
      whole value of ``--body`` or ``--title`` of ``gh issue``, ``pr``,
      or ``release``. No option of ``gh`` gives the body to an editor or
      a browser.
    - No pipe and no redirection to a file takes the output of that
      command, because it can show the message.
    - No command of the line changes how the shell reads a later
      command, such as ``alias``, ``hash``, ``exec``, or an assignment.
    """
    bodies: list[tuple[int, int]] = []
    frames = [[_Command(0)]]
    commands = [frames[0][0]]
    pending: list[tuple[str, bool, _Command]] = []
    target = ""
    after = ""
    index = 0
    while index < len(command):
        match = _TOKEN.match(command, index)
        if match is None:
            return None
        kind, text = match.lastgroup, match.group()
        index = match.end()
        current = frames[-1][-1]
        if kind == "space":
            after = kind
            continue
        if target:
            if kind != "word":
                return None
            current.loose = current.loose or (target == ">" and text != "/dev/null")
            target = ""
        elif kind == "word":
            current.words.append(text)
        elif kind == "redirect":
            if not text.endswith(("&0", "&1", "&2")):
                target = "<" if text == "<" else ">"
                current.loose = current.loose or target == "<"
        elif kind == "heredoc":
            current.heredocs += 1
            pending.append(
                (match.group("delimiter"), bool(match.group("dash")), current)
            )
        elif kind == "open":
            if len(frames) > 1 or after != "space" or not _takes_text(current):
                return None
            current.substitution = True
            frames.append([_Command(1)])
            commands.append(frames[-1][0])
        elif kind == "close":
            if len(frames) == 1 or command[index : index + 1] not in " \t\n;&|":
                return None
            inner = [c for c in frames.pop() if c.words or c.heredocs or c.loose]
            only = inner[0] if len(inner) == 1 else _Command(0)
            if only.words != ["cat"] or only.heredocs != 1:
                return None
        else:
            current.piped = text in ("|", "|&")
            frames[-1].append(_Command(len(frames) - 1))
            commands.append(frames[-1][-1])
            if text == "\n" and pending:
                if any(
                    not _reads_body(owner, len(frames) - 1) for *_, owner in pending
                ):
                    return None
                index = _read_bodies(command, index, pending, bodies)
                if index < 0:
                    return None
                pending = []
        after = kind
    if target or len(frames) > 1 or pending:
        return None
    for each in commands:
        words = each.words
        if words and (_ASSIGNMENT.match(words[0]) or words[0] in _SHELL_STATE):
            return None
        if each.substitution and (each.piped or each.loose or _edits(words)):
            return None
    return bodies


def _reads_body(owner: _Command, depth: int) -> bool:
    """Return True when the command that owns a heredoc reads it as a message."""
    if owner.depth != depth or owner.piped or owner.loose:
        return False
    words = owner.words
    if depth > 0:
        return words == ["cat"]
    options = _MESSAGE_INPUT.get((words[0], words[1]) if len(words) > 1 else ())
    if options is None or _edits(words):
        return False
    for index, word in enumerate(words):
        name, equals, value = word.partition("=")
        given = value if equals else "".join(words[index + 1 : index + 2])
        if name in options and given == "-":
            return True
    return False


def _takes_text(current: _Command) -> bool:
    """Return True when the next word is the whole value of a text option of gh."""
    words = current.words
    return (
        words[:1] == ["gh"]
        and len(words) > 2
        and words[1] in _GH_TEXT
        and words[-1] in _GH_TEXT_OPTIONS
    )


def _read_bodies(
    command: str,
    index: int,
    pending: list[tuple[str, bool, _Command]],
    bodies: list[tuple[int, int]],
) -> int:
    """Read each pending body from *index*. Return the index after the last one.

    Return -1 when a body has no delimiter line, when another line of the
    body starts with the delimiter, or when a body line ends in a
    backslash.
    """
    for delimiter, dash, _ in pending:
        tabs = "\\t*" if dash else ""
        end = re.compile(rf"^{tabs}{delimiter}\r?$", re.MULTILINE).search(
            command, index
        )
        if end is None or "\\\n" in command[index : end.start()]:
            return -1
        start = re.compile(rf"^{tabs}{delimiter}", re.MULTILINE)
        if start.search(command, index, end.start()) is not None:
            return -1
        bodies.append((index, end.start()))
        index = min(end.end() + 1, len(command))
    return index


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

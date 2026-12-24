"""Stop an honest mistake with git or gh before the command runs.

PreToolUse on Bash. The guard stops the plain commands that break a rule
of the repository by mistake. It is not a sandbox. A command that tries
to get past it can do so. The git hooks of ``.githooks`` and the
``secrets`` workflow of CI back it up. The guard denies these commands:

- A push to ``main`` or ``master``: a target or a refspec that names the
  branch, with or without ``refs/heads/``, a push of ``HEAD`` or a bare
  ``git push`` while the branch is checked out, and ``--all`` or
  ``--mirror``.
- A forced push with ``--force``, ``-f``, or a refspec that starts with
  ``+``. The guard asks before ``--force-with-lease``, and does not deny
  it.
- A push of a tag, which publishes to PyPI or to the Marketplace. One
  release tag ``vX.Y.Z`` may go alone, when its commit is on
  ``origin/main`` and its ``pyproject.toml`` declares ``X.Y.Z``. One tag
  ``vscode-vX.Y.Z`` may go alone, when its commit is on ``origin/main``
  and the manifest of the extension declares ``X.Y.Z``. These are the
  last steps of ``/release`` and ``/release-vscode``.
- A push of a branch whose new commits add a secret or a word of the
  private list. ``secret_scan`` reads each message, each added line, and
  the name of each added file. The repository is public.
- A commit that the git hooks of ``.githooks`` do not scan for a secret:
  ``commit --no-verify`` or ``-n``, a ``-c core.hooksPath`` or a
  ``git config core.hooksPath`` that points away from ``<top>/.githooks``,
  and a commit in a clone whose ``core.hooksPath`` does not point there.
  A ``core.hooksPath`` of the global or the system scope is allowed,
  because the setting of the clone wins. In a worktree, ``.githooks`` at
  the top of the main checkout counts too. The guard judges these only
  in a clone whose top holds ``.githooks/pre-commit``, so another
  repository keeps its own hooks.
- These commands, which discard uncommitted work: ``git checkout --
  <path>``, ``git checkout .``, ``git restore <path>`` without
  ``--staged`` alone, ``git reset --hard``, ``git stash drop`` and
  ``clear``, and ``git clean -f`` or ``--force``. A model once reverted its own
  unfinished rewrite with ``git checkout -- file``.
- A ``gh api`` call that writes the refs, a merge, or a branch
  protection. Such a call can move ``main`` with no push.
- A ``gh repo edit`` with ``--visibility public``, a ``gh repo create``
  with ``--public``, and a ``gh api`` call
  with the parameter ``private=false`` or ``visibility=public``. Only the
  user makes the repository public. The guard reads the plain form.

The guard asks before a command that adds a dependency, as the rule of
the repository says.

The guard splits a line into commands at ``;``, ``&&``, ``||``, ``|``,
``&``, each new line, and the parentheses of a subshell, outside quotes
and substitutions. It drops each comment and each heredoc body, because
a body is text, such as a commit message. It judges the git or gh
command at the start of each command, after any shell word such as
``then`` or ``{`` and any ``NAME=value``. ``git -C dir`` names the
repository. A ``cd`` with one literal path moves the directory of each
later command. After any other ``cd``, the repository is unknown.

A commit in a clone whose ``core.hooksPath`` is ``.githooks``, on a branch
with no such directory, is allowed with one warning. The warning says that
the scan of the commit is off and that the push scan still reads it.

A command that the guard cannot read is allowed. When a check fails, or
the repository is unknown, the guard allows the command, except a tag
push. The guard denies each tag push that it cannot check.
"""

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass

from _common import Decision, allow, answer, ask, deny, read_input, warn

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

# A ``git config`` word that names a scope the config of the clone
# overrides.
_CONFIG_OUTER = frozenset({"--global", "--system"})

# A ``git config`` word that removes a key.
_CONFIG_REMOVES = frozenset({"--unset", "--unset-all", "unset"})

# The options of ``git push`` whose value can follow in the next word.
_PUSH_VALUES = frozenset({"-o", "--push-option", "--repo", "--receive-pack"})

# The options of git before the subcommand whose value is the next word.
_GIT_VALUES = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
)

RELEASE_REMOTE = "origin"
RELEASED_FROM = "origin/main"

# Seconds one git query may take before the check counts as failed.
GIT_TIMEOUT = 5

# A command that moves the shell to another directory. After it, the
# guard cannot tell which repository a later command reads.
_MOVES = frozenset({"cd", "pushd", "popd"})

# A short option cluster that carries ``-f``, such as ``-f`` or ``-fu``.
_FORCE_SHORT = re.compile(r"^-[a-zA-Z]*f[a-zA-Z]*$")

# The characters after which a ``#`` starts a word, and so a comment.
_WORD_BREAKS = frozenset(" \t\n;&|()<>")

# A leading ``NAME=value`` that sets an environment variable.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# A redirection is no argument of the command. Its operator holds the
# target in the same word, as in 2>&1, or stands alone before it.
_REDIRECTION = re.compile(r"^(?:\d+|&)?(?:>>?|<)")
_REDIRECTION_ALONE = re.compile(r"^(?:\d+|&)?(?:>>?|<<?)$")

# The delimiter word of a heredoc, with its quotes.
_DELIMITER = re.compile(r"[ \t]*([^ \t\n;&|<>()]*)")

# The options of ``gh api`` whose value is the next word.
_GH_API_VALUES = frozenset(
    {
        "-X",
        "--method",
        "-H",
        "--header",
        "-f",
        "--raw-field",
        "-F",
        "--field",
        "--input",
        "-q",
        "--jq",
        "-t",
        "--template",
        "--hostname",
        "-p",
        "--preview",
        "--cache",
    }
)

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
    ("uv", "pip", "install"),
    ("uv", "pip", "sync"),
    ("pip", "install"),
    ("pip3", "install"),
    ("poetry", "add"),
)

# The segments that ``_segments`` gives where a subshell opens and closes.
# No command is a lone ``(``, and a lone ``)`` closes nothing that is open.
SUBSHELL_OPEN = "("
SUBSHELL_CLOSE = ")"

# The words of the shell that can come before a command.
_LEADING = frozenset({"do", "then", "else", "if", "elif", "while", "until", "{", "!"})

# A command that the guard can judge: its first word, after any leading
# word of ``_LEADING`` or ``NAME=value``. A segment that does not match
# skips shlex, which is slow on a long argument.
_JUDGED = re.compile(
    r"(?:(?:do|then|else|if|elif|while|until|\{|!"
    r"|[A-Za-z_]\w*=(?:\"[^\"]*\"|'[^']*'|[^\s'\"])*)\s+)*"
    r"(?:git|gh|uv|pip3?|poetry|cd|pushd|popd)(?:\s|$)"
)


def judge(command: str, cwd: str | None = None) -> Decision:
    """Return the decision for one Bash command line run in *cwd*.

    A ``cd`` inside a subshell holds until its ``)`` only.
    """
    where: str | None = cwd or os.getcwd()
    outside: list[str | None] = []
    worst = allow()
    for segment in _segments(command):
        if segment == SUBSHELL_OPEN:
            outside.append(where)
            continue
        if segment == SUBSHELL_CLOSE:
            where = outside.pop() if outside else where
            continue
        if not _JUDGED.match(segment):
            continue
        words = _command(_words(segment))
        try:
            verdict = _judge_words(words, where)
        except Exception:
            # A broken check must not stop the work, and the other
            # commands of the line are still judged.
            verdict = allow()
        worst = _stricter(worst, verdict)
        if words[:1] and words[0] in _MOVES:
            where = _moved(where, words)
    return worst


def _command(words: list[str]) -> list[str]:
    """Return the words of a command without a leading shell word or assignment."""
    while words and (words[0] in _LEADING or _ASSIGNMENT.match(words[0])):
        words = words[1:]
    return words


def _moved(where: str | None, words: list[str]) -> str | None:
    """Return the directory after a ``cd``, or None when the guard cannot tell.

    The guard resolves only ``cd`` with one literal path, absolute or
    relative to *where*. A path with ``$``, ``~``, or a backtick, and each
    other move, leaves the directory unknown.
    """
    if where is None or words[0] != "cd" or len(words) != 2:
        return None
    path = words[1]
    if path == "-" or any(char in path for char in "$~`"):
        return None
    return os.path.normpath(os.path.join(where, path))


def _stricter(first: Decision, second: Decision) -> Decision:
    """Return the decision that constrains more.

    Deny beats ask, ask beats warn, and warn beats allow.
    """
    order = {"allow": 0, "warn": 1, "ask": 2, "deny": 3}
    return second if order[second.kind] > order[first.kind] else first


def _segments(line: str) -> list[str]:
    """Split *line* into its commands, without comments and heredoc bodies.

    A separator splits only outside quotes and substitutions, so the text
    of ``"$(cat <<'EOF' ... EOF)"`` stays one word of its command. The
    parentheses of a subshell split like a separator. ``<<`` inside
    ``$((...))`` or ``((...))`` is a shift, not a heredoc. Inside
    ``$'...'`` a backslash escapes the next character.
    """
    segments: list[str] = []
    current: list[str] = []
    # Each open quote or group: a quote, "(" for a substitution, "a" for
    # arithmetic, and "s" for a subshell.
    stack: list[str] = []
    # The count of entries of the stack that are not a subshell. A
    # separator splits only when it is 0.
    held = 0
    pending: list[tuple[str, bool]] = []
    boundary = True
    index = 0

    def cut() -> None:
        text = "".join(current).strip()
        if text:
            segments.append(text)
        current.clear()

    def push(entry: str) -> None:
        nonlocal held
        stack.append(entry)
        held += entry != "s"

    def pop() -> None:
        nonlocal held
        held -= stack.pop() != "s"

    while index < len(line):
        char = line[index]
        top = stack[-1] if stack else ""
        free = held == 0
        step = 1
        if top == "'":
            end = line.find("'", index)
            step = (len(line) if end < 0 else end + 1) - index
            if end >= 0:
                pop()
        elif top == "$'":
            if char == "\\":
                step = 2
            elif char == "'":
                pop()
        elif char == "\\":
            step = 2
        elif top == '"':
            if char == '"':
                pop()
            elif line.startswith("$((", index):
                push("a")
                step = 3
            elif line.startswith("$(", index):
                push("(")
                step = 2
        elif char == "#" and boundary:
            end = line.find("\n", index)
            index = len(line) if end < 0 else end
            continue
        elif char in "'\"":
            dollar = current[-1:] == ["$"]
            push("$'" if char == "'" and dollar else char)
        elif line.startswith("((", index) and (boundary or current[-1:] == ["$"]):
            push("a")
            step = 2
        elif top == "a" and line.startswith("))", index):
            pop()
            step = 2
        elif char == "(" and boundary and free and current[-1:] not in (["<"], [">"]):
            cut()
            segments.append(SUBSHELL_OPEN)
            push("s")
            index += 1
            continue
        elif char == "(":
            push("(")
        elif char == ")" and top == "s":
            pop()
            cut()
            segments.append(SUBSHELL_CLOSE)
            index += 1
            continue
        elif char == ")" and top == "(":
            pop()
        elif (
            line.startswith("<<", index)
            and not line.startswith("<<<", index)
            and "a" not in stack
        ):
            step = _heredoc(line, index, pending)
        elif char == "\n" and pending:
            if free:
                cut()
            else:
                current.append(char)
            index = _after_bodies(line, index + 1, pending)
            pending = []
            boundary = True
            continue
        elif free and _separates(line, index, current):
            cut()
            boundary = True
            index += 1
            continue
        boundary = char in _WORD_BREAKS and held == 0
        if top in ("'", "$'", '"') or char == "\\":
            boundary = False
        current.append(line[index : index + step])
        index += step
    cut()
    return segments


def _separates(line: str, index: int, current: list[str]) -> bool:
    """Return True when the character at *index* ends a command.

    An ``&`` of a redirection, as in ``2>&1`` or ``&>file``, ends none.
    """
    char = line[index]
    if char in ";|\n":
        return True
    if char != "&":
        return False
    if line.startswith("&>", index):
        return False
    return not (current and current[-1][-1:] in ("<", ">"))


def _heredoc(line: str, index: int, pending: list[tuple[str, bool]]) -> int:
    """Record the heredoc whose operator starts at *index*. Return its length.

    The delimiter is the word after ``<<`` or ``<<-``, without its quotes
    and backslashes. ``<<-`` strips the leading tabs of each body line.
    """
    start = index + 2
    dash = line.startswith("-", start)
    found = _DELIMITER.match(line, start + dash)
    if found is None:
        return 2
    delimiter = re.sub(r"[\\'\"]", "", found.group(1))
    if delimiter:
        pending.append((delimiter, dash))
    return found.end() - index


def _after_bodies(line: str, index: int, pending: list[tuple[str, bool]]) -> int:
    """Return the index after the bodies of *pending*, which start at *index*.

    A body ends at a line that holds its delimiter alone. A body with no
    such line runs to the end of the command, as in bash.
    """
    for delimiter, dash in pending:
        while index < len(line):
            end = line.find("\n", index)
            end = len(line) if end < 0 else end
            text = line[index:end].rstrip("\r")
            index = end + 1
            if (text.lstrip("\t") if dash else text) == delimiter:
                break
    return min(index, len(line))


def _words(segment: str) -> list[str]:
    """Return the words of one command, without its redirections.

    A segment with an unbalanced quote splits at its white space.
    """
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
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


def _judge_words(words: list[str], cwd: str | None) -> Decision:
    """Judge the words of one command. A *cwd* of None means it is unknown."""
    for prefix in DEPENDENCY_COMMANDS:
        if tuple(words[: len(prefix)]) == prefix:
            return ask("ask before adding a dependency")
    if words[:2] == ["gh", "api"] and _writes_a_branch(words[2:]):
        return deny(
            "gh api writes the refs, a merge, or a branch protection of the "
            "repository. Push a branch and open a PR, or merge with gh pr merge."
        )
    if _makes_public(words):
        return deny(
            "Only the user makes the repository public. "
            "Ask the user to run this command."
        )
    if words[0] != "git":
        return allow()

    rest = _after_git_options(words[1:])
    options = words[1 : len(words) - len(rest)]
    repository = _repository(options, cwd)
    hooks = _hooks_path_option(options)
    if hooks is not None:
        clone = _clone(repository)
        if clone is not None and not _at_hooks(hooks, clone):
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
    if subcommand == "stash" and args[:1] in (["drop"], ["clear"]):
        return deny(f"git stash {args[0]} discards stashed work.")
    if subcommand == "clean" and (
        "--force" in args or any(_FORCE_SHORT.match(a) for a in args)
    ):
        return deny("git clean -f deletes files that are not committed.")
    return allow()


def _after_git_options(words: list[str]) -> list[str]:
    """Return the words of a git command from the subcommand on."""
    index = 0
    while index < len(words) and words[index].startswith("-"):
        index += 2 if words[index] in _GIT_VALUES else 1
    return words[index:]


def _repository(options: list[str], cwd: str | None) -> str | None:
    """Return the directory git runs in: *cwd*, moved by each ``-C``."""
    if cwd is None:
        return None
    where = cwd
    for index, option in enumerate(options[:-1]):
        if option == "-C":
            where = os.path.join(where, options[index + 1])
    return where


def _hooks_path_option(options: list[str]) -> str | None:
    """Return the ``core.hooksPath`` that a ``-c`` gives, or None for none."""
    found = None
    for index, option in enumerate(options[:-1]):
        name, _, value = options[index + 1].partition("=")
        if option == "-c" and name.lower() == "core.hookspath":
            found = value
    return found


def _judge_push(args: list[str], repository: str | None) -> Decision:
    positional = _push_positional(args)
    targets = positional[1:]
    forced = "--force" in args or any(_FORCE_SHORT.match(a) for a in args)
    if forced or any(target.startswith("+") for target in targets):
        return deny("git push --force rewrites history. Push without it.")
    if "--all" in args or "--mirror" in args:
        return deny("git push --all or --mirror also pushes main. Push one branch.")
    if "--tags" in args or "--follow-tags" in args:
        return deny(
            "Pushing tags publishes to PyPI or to the Marketplace. "
            f"Push one release tag alone: git push {RELEASE_REMOTE} vX.Y.Z"
        )
    # A refspec is ``src:dst``. The destination is what is written.
    destinations = [t.rsplit(":", 1)[-1].removeprefix("refs/heads/") for t in targets]
    for destination in destinations:
        if destination in PROTECTED_BRANCHES:
            return _deny_protected(destination)
        if _TAG_LIKE.match(destination):
            return _judge_tag_push(positional, repository)
    pushes_head = not targets or "HEAD" in destinations
    if pushes_head and repository is not None:
        branch = _git(repository, "symbolic-ref", "--quiet", "--short", "HEAD")
        if branch in PROTECTED_BRANCHES:
            return _deny_protected(branch)
    if any(a.startswith("--force-with-lease") for a in args):
        return ask("a lease push still rewrites the branch on the remote")
    if repository is not None:
        source = targets[0].split(":", 1)[0] if targets else "HEAD"
        return _judge_content(repository, source or "HEAD")
    return allow()


def _push_positional(args: list[str]) -> list[str]:
    """Return the remote and the refspecs of ``git push`` *args*."""
    positional: list[str] = []
    skip = False
    for word in args:
        if skip:
            skip = False
        elif word in _PUSH_VALUES:
            skip = True
        elif not word.startswith("-"):
            positional.append(word)
    return positional


def _deny_protected(branch: str) -> Decision:
    return deny(f"Pushing to {branch} is not allowed. Push a branch and open a PR.")


def _writes_a_branch(args: list[str]) -> bool:
    """Return True when ``gh api`` *args* send a write to a guarded endpoint.

    A write is any method other than GET. gh sends GET by default, and
    POST when an option adds a parameter and no option names the method.
    """
    methods: set[str] = set()
    parameters = False
    endpoint = None
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        name, equals, value = word.partition("=")
        if word.startswith("-X") and len(word) > 2:
            name, equals, value = "-X", "=", word[2:]
        if name in _GH_API_VALUES:
            if not equals:
                value = args[index] if index < len(args) else ""
                index += 1
            if name in ("-X", "--method"):
                methods.add(value.upper())
            parameters = parameters or name in _GH_API_PARAMETERS
        elif not word.startswith("-") and endpoint is None:
            endpoint = word
    if endpoint is None:
        return False
    if methods <= {"GET"} and (methods or not parameters):
        return False
    return _GH_API_GUARDED.match(_api_path(endpoint)) is not None


# The options of ``gh api`` whose value is a parameter, as ``key=value``.
_GH_API_FIELDS = ("-f", "-F", "--raw-field", "--field")

# The parameters that make a repository public, by key.
_PUBLIC_PARAMETERS = {"private": "false", "visibility": "public"}


def _makes_public(words: list[str]) -> bool:
    """Return True for a ``gh`` command that makes a repository public.

    These are ``gh repo edit --visibility public``, ``gh repo create
    --public``, and a ``gh api`` call that sets ``private=false`` or
    ``visibility=public``.
    """
    if words[:3] == ["gh", "repo", "create"]:
        return any(word.lower() == "--public" for word in words[3:])
    if words[:3] == ["gh", "repo", "edit"]:
        for index, word in enumerate(words[3:], start=3):
            if word == "--visibility":
                following = words[index + 1 : index + 2]
                if following and following[0].lower() == "public":
                    return True
            elif word.lower() == "--visibility=public":
                return True
        return False
    if words[:2] != ["gh", "api"]:
        return False
    for index, word in enumerate(words[2:], start=2):
        value = None
        for option in _GH_API_FIELDS:
            if word == option:
                following = words[index + 1 : index + 2]
                value = following[0] if following else None
            elif word.startswith(option + "=") and option.startswith("--"):
                value = word[len(option) + 1 :]
            elif word.startswith(option) and not option.startswith("--"):
                value = word[len(option) :]
        key, _, setting = (value or "").partition("=")
        if _PUBLIC_PARAMETERS.get(key.strip()) == setting.strip().lower():
            return True
    return False


def _api_path(endpoint: str) -> str:
    """Return the path of a ``gh api`` endpoint, as the server reads it.

    Drop the scheme and host of a full URL, the query, a leading slash,
    and the ``api/v3`` prefix of GitHub Enterprise.
    """
    path = re.sub(r"^[a-z]+://[^/]*", "", endpoint, flags=re.IGNORECASE)
    path = path.split("?", 1)[0].split("#", 1)[0].lstrip("/")
    return re.sub(r"^api/v3/", "", path, flags=re.IGNORECASE)


def _judge_content(repository: str, source: str) -> Decision:
    """Deny a push whose new commits add a secret or a private word.

    ``secret_scan`` reads every commit on *source* that ``RELEASED_FROM``
    lacks. Allow when the scan fails, because a broken check must not
    stop the work. The other commands of the line are still judged.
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
        return _warn_unscanned(repository)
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


def _warn_unscanned(repository: str | None) -> Decision:
    """Warn when ``core.hooksPath`` names ``HOOKS_DIR`` and the work tree has none.

    A branch from before the git hooks, such as a hotfix cut from an old
    tag, has no ``.githooks`` directory. git then runs no hook, and the
    commit gets no scan. The push scan still reads the commit, so the
    guard warns and allows. Allow when git cannot say.
    """
    if repository is None:
        return allow()
    path = _git(repository, "config", "--get", "core.hooksPath")
    top = _git(repository, "rev-parse", "--show-toplevel") if path else None
    if not path or top is None or os.path.normpath(path) != HOOKS_DIR:
        return allow()
    if os.path.isdir(os.path.join(top, HOOKS_DIR)):
        return allow()
    return warn(
        "The secret scan of .githooks is off for this commit, because this "
        "branch has no .githooks directory. The push scan still reads the commit."
    )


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

    A ``core.hooksPath`` of the global or the system scope is allowed,
    because the setting of the clone wins. Only an option before the key
    names the scope. Judge only a clone that holds the git hooks, so
    another repository may set its own hooks.
    """
    key = next((i for i, w in enumerate(args) if w.lower() == "core.hookspath"), None)
    if key is None:
        return allow()
    before = set(args[:key])
    if before & (_CONFIG_READS | _CONFIG_OUTER):
        return allow()
    clone = _clone(repository)
    if clone is None:
        return allow()
    if before & _CONFIG_REMOVES:
        return _deny_hooks_path()
    value = args[key + 1] if key + 1 < len(args) else None
    if value is None or _at_hooks(value, clone):
        return allow()
    return _deny_hooks_path()


def _deny_hooks_path() -> Decision:
    return deny(
        "core.hooksPath must point at .githooks, where the secret scan of each "
        f"commit runs. Keep it there: {HOOKS_SETUP}"
    )


@dataclass(frozen=True)
class _Clone:
    """The checkout that runs git, and the hooks that guard its commits.

    *main* is the top of the main checkout of the clone, or None when the
    guard cannot find one that holds each file of ``_MAIN_SCAN``. Claude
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
    *repository*. One call of git reads all three paths. A git older
    than 2.31 does not know ``--path-format`` and gives another count of
    lines. Then a second call reads the top and the hooks path alone,
    and the clone has no main checkout.
    """
    if repository is None:
        return None
    lines = (_git(repository, *_REV_PARSE, *_COMMON_DIR) or "").splitlines()
    if len(lines) == 3:
        top, hooks, common = lines
        main = _main_checkout(common)
    else:
        lines = (_git(repository, *_REV_PARSE) or "").splitlines()
        if len(lines) != 2:
            return None
        (top, hooks), main = lines, None
    if not os.path.isfile(os.path.join(top, HOOKS_DIR, "pre-commit")):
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


def _at_hooks(path: str, clone: _Clone, base: str | None = None) -> bool:
    """Return True when *path* names ``HOOKS_DIR`` at a top of the clone.

    A top is the checkout that runs git, or the main checkout. A relative
    *path* starts at *base*, or at the top, where git runs a hook. git
    expands a leading ``~`` of ``core.hooksPath``.
    """
    if not path:
        return False
    where = os.path.realpath(os.path.join(base or clone.top, os.path.expanduser(path)))
    tops = (clone.top,) if clone.main is None else (clone.top, clone.main)
    return any(where == os.path.realpath(os.path.join(t, HOOKS_DIR)) for t in tops)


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


def _judge_checkout(args: list[str]) -> Decision:
    """Deny a checkout of paths: ``.``, or a path after ``--``."""
    paths = "--" in args and args.index("--") < len(args) - 1
    if paths or "." in args:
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


def main() -> int:
    data = read_input()
    if data is None or data.get("tool_name") != "Bash":
        return 0
    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else ""
    if not isinstance(command, str):
        return 0
    cwd = data.get("cwd")
    return answer(judge(command, cwd if isinstance(cwd, str) else None), HOOK)

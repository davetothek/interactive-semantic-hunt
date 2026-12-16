"""Stop a shell command that cannot be undone, or that publishes a secret.

PreToolUse on Bash. The hook judges these commands:

- A push to the default branch, and a forced push. The first breaks the
  rule of the repository. The second rewrites history. A push with no
  refspec writes the branch checked out, and ``--all`` and ``--mirror``
  write main too.
- A ``gh api`` call that can move a branch with no push: a write to the
  refs, a merge, a branch protection, a ruleset, a branch rename, a merge
  from upstream, the contents of a file, or the default branch. A
  GraphQL mutation of the same kind counts, and so does a query that the
  hook cannot read.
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
  points away from ``<top>/.githooks``, a commit in a clone that has no
  such ``core.hooksPath``, a commit with ``GIT_INDEX_FILE``, an alias of
  a subcommand that the hook judges, ``git config`` that removes or
  renames the ``core`` section, adds an include, or opens the editor,
  ``chmod`` or ``git update-index --chmod`` that takes the execute bit
  from a hook, ``git commit-tree``, ``git update-ref`` of a branch, and a
  command that writes, moves, or removes a hook, ``secret_scan.py``, or
  ``.git/config``. A ``core.hooksPath`` or an include of the global or
  the system scope is allowed, because the setting of the clone wins. In
  a worktree, ``.githooks`` at the top of the main checkout counts too.
  The hook judges these only in a clone whose top holds
  ``.githooks/pre-commit``, so another repository keeps its own hooks.
- A command that discards uncommitted work. A model once reverted its
  own unfinished rewrite with ``git checkout -- file``.
- A command that adds a dependency. The hook asks first, as the rule of
  the repository says.

The hook judges a compound command one segment at a time, so ``cd x &&
git push origin main`` is still a push to main. It splits a line in two
ways, at each separator and at each separator outside quotes, and the
stricter decision wins. It joins a line that ends in a backslash to the
next one, as bash does. When the check of one segment fails, the hook
allows that segment and still judges the others.

The hook reads these forms as the shell runs them:

- The command of a runner: ``env``, ``builtin``, ``command``, ``exec``,
  ``nice``, ``nohup``, ``time``, ``timeout``, ``sudo``, ``doas``,
  ``stdbuf``, ``setsid``, ``ionice``, ``chrt``, ``taskset``, and
  ``busybox``.
- The command of ``flock``, ``script -c``, ``su -c``, ``xargs``,
  ``find -exec``, and ``uv run`` and its kind.
- Any program on the PATH whose first words name git, a shell, or an
  interpreter, such as ``strace -f git``.
- The script of ``sh -c`` with its parameters, of ``eval``, and of a
  here-string or a pipe to a shell.
- The script of a command substitution, and of a process substitution
  that a shell reads.
- The script of a config key that git runs as a command, and of
  ``git rebase --exec``, ``git submodule foreach``, and ``git bisect
  run``.
- git by any path, and a git alias that ``-c``, the config of the clone,
  or an earlier ``git config`` of the line defines.
- A shell keyword or a group before a command, and a shell function or
  alias that the line defines.
- A command name that the hook cannot read, such as ``$G``. The hook
  judges it as git and as a shell.
- A variable that ``export``, ``set --``, ``for``, ``printf -v``, or a
  command of assignments sets. It holds for each later command of the
  line, also inside a word, in a default, and in an array.
- A brace expansion, and a quote of ANSI C.

A script of ``python -c`` and its kind, of awk, or text that ``echo`` or
``printf`` sends to a shell, counts when its words name a git commit, a
git push, or a change of the hooks.

The hook leaves these forms to the push scan and to the ``secrets``
workflow:

- A script file, a program that the hook cannot read, such as ``make``
  or ``ssh``, and a program that is not on the PATH.
- An editor such as ``vim -c``, ``sed`` with its ``e`` command, and a
  script that ``printf`` builds from escapes.
- The words that ``xargs`` reads from a source that the line does not
  show.
- An option, a subcommand, or a branch of git from a substitution, or
  from a variable that the line does not set, such as one of ``read``.
- A file that an earlier command of the line writes before ``gh api``
  reads it.
- A local branch that ``git branch -f`` or ``git symbolic-ref`` moves.
- A commit of ``merge``, ``cherry-pick``, ``am``, or ``rebase``.
- A git directory with no work tree, and a command that removes the
  whole checkout.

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
from dataclasses import dataclass, field, replace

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

# A ``git config`` word that removes or renames a whole section.
_CONFIG_SECTION_MOVES = frozenset(
    {"--remove-section", "--rename-section", "remove-section", "rename-section"}
)

# The long options of ``git config``, which git also takes by a unique
# prefix, and the options whose value follows in the next word.
_CONFIG_LONG = (
    "--global",
    "--system",
    "--local",
    "--worktree",
    "--file",
    "--blob",
    "--get",
    "--get-all",
    "--get-regexp",
    "--get-urlmatch",
    "--replace-all",
    "--add",
    "--unset",
    "--unset-all",
    "--rename-section",
    "--remove-section",
    "--list",
    "--fixed-value",
    "--edit",
    "--get-color",
    "--get-colorbool",
    "--type",
    "--bool",
    "--int",
    "--bool-or-int",
    "--bool-or-str",
    "--path",
    "--expiry-date",
    "--null",
    "--name-only",
    "--includes",
    "--show-origin",
    "--show-scope",
    "--default",
    "--comment",
)
# git 2.45 adds ``--comment``, whose text follows in the next word.
_CONFIG_VALUES = frozenset(
    {"--file", "-f", "--blob", "--type", "-t", "--default", "--comment"}
)

# A ``git config`` word that names a scope the config of the clone
# overrides.
_CONFIG_OUTER = frozenset({"--global", "--system"})

# A ``git config`` word that removes a key.
_CONFIG_REMOVES = frozenset({"--unset", "--unset-all", "unset", "--remove-section"})

RELEASE_REMOTE = "origin"
RELEASED_FROM = "origin/main"

# Seconds one git query may take before the tag counts as unchecked.
GIT_TIMEOUT = 5

# A command that moves the shell to another directory. After it, the
# hook cannot tell which repository a tag push reads.
_MOVES = frozenset({"cd", "pushd", "popd"})

# The commands that run the rest of their words as a command: the short
# options that take a value, and the count of operands before the
# command, such as the duration of ``timeout``.
_WRAPPERS = {
    "builtin": ("", 0),
    "command": ("", 0),
    "env": ("uCSP", 0),
    "exec": ("a", 0),
    "nice": ("n", 0),
    "nohup": ("", 0),
    "time": ("fo", 0),
    "timeout": ("sk", 1),
    "sudo": ("ugcCDprRtTU", 0),
    "doas": ("u", 0),
    "stdbuf": ("ioe", 0),
    "setsid": ("", 0),
    "ionice": ("cn", 0),
    "chrt": ("TPD", 1),
    "taskset": ("", 1),
    "busybox": ("", 0),
}

# The short options of a command of ``_WRAPPERS`` after which it runs
# nothing, such as ``command -v`` or ``taskset -p``.
_RUNS_NOTHING = {
    "command": "vV",
    "sudo": "elvKV",
    "doas": "C",
    "ionice": "pPu",
    "chrt": "pm",
    "taskset": "p",
}
_RUNS_NOTHING_LONG = frozenset(
    {"--pid", "--pgid", "--uid", "--list", "--edit", "--validate", "--max"}
)

# The short option of a command of ``_WRAPPERS`` that moves the directory.
_CHDIR = {"env": "C", "sudo": "D"}

# The long options of the commands of ``_WRAPPERS`` whose value can
# follow in the next word.
_WRAPPER_LONG_VALUES = frozenset(
    {
        "--unset",
        "--chdir",
        "--split-string",
        "--adjustment",
        "--format",
        "--output",
        "--signal",
        "--kill-after",
        "--user",
        "--group",
        "--close-from",
        "--prompt",
        "--role",
        "--type",
        "--other-user",
        "--command-timeout",
        "--host",
        "--input",
        "--error",
        "--class",
        "--classdata",
        "--sched-runtime",
        "--sched-period",
        "--sched-deadline",
    }
)

# The shell keywords and group words that can stand before a command.
_KEYWORDS = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "do", "while", "until"}
)

# A word that is one variable, such as ``$F``, ``${F}``, ``$1``, or ``$@``.
_VARIABLE = re.compile(
    r"^\$(?:([A-Za-z_]\w*|\d|[@*])|\{([A-Za-z_]\w*|\d+|[@*])(?:\[[@*]\]|:[\d:]*)?\})$"
)

# The first word of a shell function definition, such as ``f()``. bash
# takes any name without a metacharacter, such as ``g+`` or ``1f``.
_FUNCTION = re.compile(r"^[^\s()<>;&|'\"$`=]+\(\)$")

# A parameter expansion with a default, such as ``${X:-main}``.
_DEFAULTED = re.compile(r"\$\{(\w+):?[-=]([^}]*)\}")

# A variable inside a word, such as ``$B`` in ``HEAD:$B``.
_INNER_VARIABLE = re.compile(r"\$(?:\{(\w+|[@*])\}|(\w+|[@*]))")

# The interpreters that run a script given on the command line, and the
# options that give it: the letters of a short option, and the long ones.
_INTERPRETER = re.compile(
    r"^(?:python|pypy)[\d.]*$|^(?:perl|node|nodejs|ruby|php|bun|lua[\d.]*)$"
)
_SCRIPT_LETTERS = {
    "python": "c",
    "pypy": "c",
    "perl": "eE",
    "node": "ep",
    "nodejs": "ep",
    "ruby": "e",
    "php": "r",
    "bun": "e",
    "lua": "e",
}
_SCRIPT_LONG = frozenset({"--eval", "--print"})

# Text that names a git commit or a git push, or a change of the hooks.
# A script of an interpreter that holds such text counts.
_NAMES_GIT = re.compile(r"\bgit\b")
_NAMES_WRITE = re.compile(r"\b(?:commit|push|update-ref)\b")
_NAMES_HOOKS = re.compile(
    r"hookspath|\.githooks|secret_scan|\.git/config|includeif|include\.path"
    r"|--no-verify",
    re.IGNORECASE,
)

# The git subcommands whose options the hook judges. An alias of one
# hides those options, and so do words that the hook cannot read.
_JUDGED_SUBCOMMANDS = frozenset(
    {"commit", "push", "config", "update-ref", "commit-tree"}
)

# The commands of git. git does not let an alias take one of these
# names, so only another name can be an alias of the config.
_GIT_COMMANDS = frozenset(
    """
    add am annotate apply archive backfill bisect blame branch bugreport
    bundle cat-file check-attr check-ignore check-mailmap check-ref-format
    checkout checkout-index cherry cherry-pick citool clean clone column
    commit commit-graph commit-tree config count-objects credential
    describe diagnose diff diff-files diff-index diff-tree difftool
    fast-export fast-import fetch fetch-pack filter-branch fmt-merge-msg
    for-each-ref for-each-repo format-patch fsck gc get-tar-commit-id grep
    gui hash-object help hook index-pack init instaweb interpret-trailers
    log ls-files ls-remote ls-tree mailinfo mailsplit maintenance merge
    merge-base merge-file merge-index merge-tree mergetool mktag mktree
    multi-pack-index mv name-rev notes pack-objects pack-refs patch-id
    prune pull push range-diff read-tree rebase reflog refs remote repack
    replace replay request-pull rerere reset restore rev-list rev-parse
    revert rm send-email shortlog show show-branch show-index show-ref
    sparse-checkout stage stash status stripspace submodule switch
    symbolic-ref tag unpack-objects update-index update-ref var
    verify-commit verify-pack verify-tag version whatchanged worktree
    write-tree
    """.split()
)

# The config keys whose value git runs as a command. A ``-c`` of one runs
# its value as a shell line, as a shell alias does.
_COMMAND_KEYS = frozenset(
    {
        "core.fsmonitor",
        "core.sshcommand",
        "core.editor",
        "core.pager",
        "core.askpass",
        "sequence.editor",
        "diff.external",
        "credential.helper",
        "gpg.program",
        "gpg.ssh.program",
        "uploadpack.packobjectshook",
    }
)

# The refs that ``git update-ref`` may not move.
_PROTECTED_REFS = frozenset(f"refs/heads/{name}" for name in PROTECTED_BRANCHES)

# The files that keep the secret scan running, as the last parts of a
# path below the top of a checkout. A command that removes or moves a
# whole directory also counts for the directories that hold them.
_GUARDED_TAILS = (
    (".claude", "hooks", "secret_scan.py"),
    (".git", "config"),
    (".git", "config.worktree"),
)
_GUARDED_TREES = ((".claude",), (".claude", "hooks"), (".git",))

# The files below the top of a checkout that ``find`` must not reach.
_GUARDED_FILES = (
    f"{HOOKS_DIR}/pre-commit",
    f"{HOOKS_DIR}/commit-msg",
    ".claude/hooks/secret_scan.py",
    ".git/config",
)

# A word that names one of those files, for a path the hook cannot
# resolve, such as one that starts with a variable.
_GUARDED_NAMES = re.compile(
    r"(?:^|/)\.githooks(?:/|$)|(?:^|/)secret_scan\.py$|(?:^|/)\.git(?:/config|/?$)"
)

# The target of an output redirection: ``>``, ``>>``, ``>|``, ``&>``, or
# one of these after a file descriptor.
_OUTPUT_TARGET = re.compile(
    r"(?<![<>&|\d])(?:\d+|&)?(?:>>?\|?|>&|<>)[ \t]*([^ \t;&|<>()]+)"
)

# A quoted string of a segment.
_QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")

# The programs whose words name a command that runs nowhere on this
# machine: it is printed, looked up, or run on another machine.
_RUNS_ELSEWHERE = frozenset(
    {
        "echo",
        "printf",
        "ssh",
        "scp",
        "mosh",
        "docker",
        "podman",
        "kubectl",
        "man",
        "info",
        "help",
        "which",
        "whereis",
        "type",
        "apropos",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "gh",
    }
)

# How many words after an unknown program the hook reads for a command.
_RUNNER_REACH = 6

# The tools that run a command in the environment of a project, as
# ``uv run`` does.
_PROJECT_RUNNERS = frozenset({"uv", "poetry", "pipenv", "pdm", "hatch"})

# The most bytes of a file that the hook reads to find a GraphQL query.
_MAX_QUERY_BYTES = 1 << 20

# GraphQL mutations that move a branch with no push, or change its
# protection. ``createRef`` counts only for a protected branch.
_GRAPHQL_WRITES = re.compile(
    r"\b(?:updateRefs?|deleteRef|mergePullRequest|mergeBranch"
    r"|createCommitOnBranch|(?:create|update|delete)BranchProtectionRule"
    r"|(?:create|update|delete)RepositoryRuleset)\b"
)
_GRAPHQL_CREATE_REF = re.compile(r"\bcreateRef\b")
_PROTECTED_NAME = re.compile(r"\b(?:main|master)\b")

# The shells whose ``-c`` runs a script, and their options whose value
# follows in the next word.
_SHELLS = frozenset(
    {"sh", "bash", "dash", "zsh", "ksh", "mksh", "ash", "fish", "csh", "tcsh"}
)
_SHELL_LONG_VALUES = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})

# The files through which a shell reads its script from stdin.
_STDIN_FILES = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})

# The builtins that set a variable for each later command of the line.
_DECLARES = frozenset({"export", "declare", "typeset", "local", "readonly"})

# How many shells, ``eval`` calls, and git aliases may hold a command.
# A deeper command is denied, because its reading costs more than it is
# worth.
_MAX_DEPTH = 4

# An option cluster of ``chmod``. Any other word that starts with ``-``,
# such as ``-x``, is a mode.
_CHMOD_OPTIONS = re.compile(r"^-[Rcfv]+$")

# A short option cluster that carries ``-f``, such as ``-f`` or ``-fu``.
_FORCE_SHORT = re.compile(r"^-[a-zA-Z]*f[a-zA-Z]*$")

# Where one shell command ends and the next starts, read with no regard
# for quotes. A ``&`` of a redirection, such as ``2>&1`` or ``&>``, is no
# separator. Each segment is stripped after the split, because a
# pattern of spaces around the separator takes quadratic time.
_SEGMENT = re.compile(r"(&&|\|\||\|&|;|\||\n|(?<![<>&|])&(?![>&]))")

# The separators that the quote-aware split reads outside quotes, the
# longest first.
_SEPARATORS = ("&&", "||", "|&", ";;", ";", "|", "&")

# The characters after which a ``#`` starts a word, and so a comment. A
# ``)`` can close a substitution, after which the word goes on.
_WORD_BREAKS = frozenset(" \t\n;&|(<>")

# A quote of ANSI C, ``$'...'``, or of the locale, ``$"..."``.
_ANSI_QUOTE = re.compile(r"(?<![\\$])\$'((?:[^'\\]|\\.)*)'")
_LOCALE_QUOTE = re.compile(r'(?<![\\$])\$"')

# A word with one brace expansion, such as ``{main,}`` or ``.{a,b}/x``.
_BRACES = re.compile(r"^([\w./+@:-]*)\{([\w./+@:-]*,[\w./+@:,-]*)\}([\w./+@:-]*)$")

# A leading ``NAME=value`` that sets an environment variable.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# A redirection is no argument of the command. Its operator holds the
# target in the same word, as in 2>&1, or stands alone before it.
_REDIRECTION = re.compile(r"^(?:\d+|&)?(?:>>?|<)")
_REDIRECTION_ALONE = re.compile(r"^(?:\d+|&)?(?:>>?|<{1,3})$")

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
# refs, a merge, the merge of a pull request, a branch protection, a
# ruleset, a branch rename, a merge from upstream, and the contents of a
# file, which a write commits to a branch.
_GH_API_GUARDED = re.compile(
    r"^(?:(?:repos/[^/]+/[^/]+|repositories/\d+)/(?:git/refs?(?:/|$)|merges$"
    r"|pulls/[^/]+/merge$|branches/.+/(?:protection(?:/|$)|rename$)"
    r"|rulesets(?:/|$)|merge-upstream$|contents(?:/|$))|orgs/[^/]+/rulesets(?:/|$))",
    re.IGNORECASE,
)

# The endpoint of a repository, whose write can set the default branch.
# GitHub also serves a repository by its number, as ``repositories/ID``.
_GH_API_REPOSITORY = re.compile(
    r"^(?:repos/[^/]+/[^/]+|repositories/\d+)$", re.IGNORECASE
)

# A field whose text comes from a substitution or from one variable.
_GH_API_HIDDEN = re.compile(r"\$\(|`|^\$\{?\w+\}?$")

# The options of ``gh api`` that give a field, and whether the field can
# read its value from a file with ``@``.
_GH_API_FIELDS = {"-f": False, "--raw-field": False, "-F": True, "--field": True}

DEPENDENCY_COMMANDS = (
    ("uv", "add"),
    ("uv", "remove"),
    ("uv", "pip"),
    ("pip", "install"),
    ("pip3", "install"),
    ("poetry", "add"),
)


@dataclass(frozen=True)
class _Shell:
    """What the hook knows about the shell that runs one command.

    *cwd* is the directory git runs in, or None after a ``cd``, because
    then the hook cannot tell which repository a tag push reads. *base*
    is where a relative path starts. It follows each ``cd`` to a plain
    directory, and it is None when the hook cannot tell. *env* holds the
    variables the line sets. *depth* counts the shells, substitutions,
    and aliases that hold the command. *functions* maps each shell
    function that the line defines to its body, or to None when the hook
    cannot find it. *aliases* maps each shell alias that the line defines
    to its value. *git_settings* holds each ``-c`` of a git whose shell
    alias runs the command, which git passes to each git that the alias
    runs, and each alias that an earlier ``git config`` of the line
    defines. *probe* names the git subcommands that the hook denies while
    it reads the body of a git alias. *line* is the whole command line,
    which holds the body of each heredoc, and *script* the script that
    holds the command. *budget* counts the nested commands that the line
    may still judge, shared by every level.
    """

    cwd: str | None
    base: str | None
    env: dict[str, str] = field(default_factory=dict)
    depth: int = 0
    functions: dict[str, str | None] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    git_settings: dict[str, str | None] = field(default_factory=dict)
    probe: frozenset[str] = frozenset()
    line: str = ""
    script: str = ""
    budget: list[int] = field(default_factory=lambda: [_NESTED_BUDGET])

    def deeper(self, **changes: object) -> "_Shell":
        """Return this shell one level deeper, with *changes*."""
        return replace(self, depth=self.depth + 1, **changes)  # type: ignore[arg-type]


# How many nested commands one line may hold. Shell functions that call
# each other can make the count grow as a power of the depth, so a line
# above this count is denied before it costs seconds.
_NESTED_BUDGET = 2000


def judge(command: str, cwd: str | None = None) -> Decision:
    """Return the decision for one Bash command line run in *cwd*."""
    where = cwd or os.getcwd()
    _CLONES.clear()
    _SCANNED.clear()
    _ALIASES.clear()
    return _judge_line(command, _Shell(where, where, line=command, script=command))


def _judge_line(command: str, shell: _Shell) -> Decision:
    """Judge each command of a line that *shell* runs.

    The hook splits the line at each separator, and again at each
    separator outside quotes, and the stricter decision wins. The first
    way keeps each word of a quoted script, and the second keeps a quoted
    script whole. Each command substitution is a line of its own.
    """
    if shell.depth > _MAX_DEPTH:
        return _deny_too_deep()
    command = _without_data_bodies(command)
    shell = replace(shell, script=command)
    worst = _judge_text(command, shell)
    if "\\\n" in command and not worst.blocks:
        # bash joins a line that ends in a backslash to the next one.
        worst = _stricter(worst, _judge_text(command.replace("\\\n", ""), shell))
    return worst


def _judge_text(command: str, shell: _Shell) -> Decision:
    """Judge the segments of *command* in both splits, and each substitution."""
    plain = _plain_segments(command)
    try:
        quoted, inner = _quoted_segments(command)
    except Exception:
        # A broken split must not stop the work. The plain split still
        # judges each segment.
        quoted, inner = plain, []
    worst = _judge_segments(plain, shell)
    if quoted != plain and not worst.blocks:
        worst = _stricter(worst, _judge_segments(quoted, shell))
    for script in inner:
        if worst.blocks:
            break
        worst = _stricter(worst, _judge_line(script, shell.deeper()))
        if not worst.blocks and "<(" in command and _names_a_change(script, shell):
            # A shell can read the output of a process substitution as its
            # script, as in ``bash <(echo ...)``.
            if any(_reads_a_script(_tokens(text)) for text, _ in quoted):
                worst = _deny_script("A shell")
    return worst


def _judge_segments(segments: list[tuple[str, str]], shell: _Shell) -> Decision:
    """Judge each segment of a line in turn, with the separator before it.

    A command before a pipe can give a shell the script it reads, so a
    shell after a pipe reads the text of each earlier segment. A command
    that moves the directory, sets a variable, or defines a function or
    an alias changes how the hook reads each later one. The first denial
    ends the line, because nothing can make it stricter.
    """
    worst = allow()
    earlier: list[str] = []
    for segment, before in segments:
        tokens: list[str] = []
        try:
            raw = _tokens(segment)
            tokens = _without_redirections(raw)
            stdin = _here_string(raw)
            if stdin is None and before in ("|", "|&"):
                stdin = " ".join(earlier), False
            verdict = _judge_words(tokens, shell, stdin)
            verdict = _stricter(verdict, _judge_redirections(segment, shell))
        except Exception:
            # A broken check must not stop the work, and the other
            # segments of the line are still judged.
            verdict = allow()
        worst = _stricter(worst, verdict)
        if worst.blocks:
            return worst
        try:
            shell = _after(tokens, shell)
        except Exception:
            # The shell then stays as it was for the later segments.
            pass
        earlier.append(segment)
    return worst


def _reads_a_script(tokens: list[str]) -> bool:
    """Return True when the command is a shell, ``source``, or ``.``."""
    words, _ = _bare(tokens)
    return bool(words) and os.path.basename(words[0]) in (*_SHELLS, "source", ".")


def _deny_too_deep() -> Decision:
    return deny(
        "The command nests shells, eval, or git aliases too deep for "
        "guard_git to read. Run the inner command by itself."
    )


def _stricter(first: Decision, second: Decision) -> Decision:
    """Return the decision that constrains more. Deny beats ask beats allow."""
    order = {"allow": 0, "ask": 1, "deny": 2}
    return second if order[second.kind] > order[first.kind] else first


def _after(tokens: list[str], shell: _Shell) -> _Shell:
    """Return the shell after a command: its directory, variables, and names."""
    words, defined = _bare(tokens)
    changes: dict[str, object] = {}
    if _moves(words):
        changes["cwd"] = None
        changes["base"] = _moved_base(words, shell.base)
    exported = {**_exported(words, shell.env), **_set_by(words, shell.env)}
    if exported:
        changes["env"] = {**shell.env, **exported}
    if defined is not None:
        body = _function_body(shell.script, defined)
        if body is None:
            body = _function_body(shell.line, defined)
        changes["functions"] = {**shell.functions, defined: body}
    if words[:1] == ["alias"]:
        pairs = (word.partition("=") for word in words[1:] if "=" in word)
        changes["aliases"] = {**shell.aliases, **{n: v for n, _, v in pairs}}
    defined_alias = _config_alias(words)
    if defined_alias is not None:
        changes["git_settings"] = {**shell.git_settings, **defined_alias}
    return replace(shell, **changes) if changes else shell  # type: ignore[arg-type]


def _set_by(words: list[str], env: dict[str, str]) -> dict[str, str]:
    """Return the variables that ``set --``, ``for``, or ``printf -v`` sets.

    ``for NAME in WORDS`` holds each word in turn, so the hook gives the
    variable all of them, and a word with it names each one.
    """
    if words[:2] == ["set", "--"]:
        return _positional(["sh", *words[2:]])
    if words[:1] == ["for"] and words[2:3] == ["in"]:
        return {words[1]: " ".join(_expand_in_word(w, env) for w in words[3:])}
    if words[:2] == ["printf", "-v"] and len(words) > 3:
        return {words[2]: " ".join(words[3:])}
    return {}


def _config_alias(words: list[str]) -> dict[str, str | None] | None:
    """Return the git alias that ``git config alias.NAME VALUE`` defines, or None.

    A later git of the same line runs it, so the hook reads it there as
    if a ``-c`` gave it.
    """
    if not words or os.path.basename(words[0]) != "git":
        return None
    rest = _after_git_options(words[1:])
    if rest[:1] != ["config"]:
        return None
    for index, word in enumerate(rest[1:-1], start=1):
        if word.lower().startswith("alias."):
            return {word.lower(): rest[index + 1]}
    return None


def _exported(tokens: list[str], env: dict[str, str] | None = None) -> dict[str, str]:
    """Return the variables that a command gives each later command of the line.

    ``export``, ``declare``, and their kind set a variable for the rest of
    the line. A command of assignments alone sets a shell variable, which
    a later ``export`` or ``set -a`` passes on, so it counts too. A value
    holds each variable of *env* expanded, and an array its words.
    """
    if tokens and tokens[0] in _DECLARES:
        tokens = tokens[1:]
    elif tokens and re.match(r"^[A-Za-z_]\w*=\(", tokens[0]):
        # An array, such as ``C=(a b c)``, as one value.
        name, _, value = " ".join(tokens).partition("=")
        tokens = [f"{name}={value.strip('()')}"]
    elif not all(_ASSIGNMENT.match(word) for word in tokens):
        return {}
    pairs = (word.partition("=") for word in tokens if _ASSIGNMENT.match(word))
    found = {}
    for name, _, value in pairs:
        value = _expand_in_word(value, env or {})
        if value.startswith("(") and value.endswith(")"):
            value = value[1:-1]
        found[name] = value
    return found


def _moves(tokens: list[str]) -> bool:
    """Return True when the command moves the shell to another directory."""
    while tokens and tokens[0] in ("builtin", "command"):
        tokens = tokens[1:]
    return bool(tokens) and tokens[0] in _MOVES


def _moved_base(tokens: list[str], base: str | None) -> str | None:
    """Return where a relative path starts after a ``cd`` or a ``pushd``.

    Return None when the target is not a plain directory, such as ``-``
    or a word with a variable, or after ``popd``.
    """
    while tokens and tokens[0] in ("builtin", "command"):
        tokens = tokens[1:]
    if tokens[0] == "popd":
        return None
    if "rev-parse --show-toplevel" in " ".join(tokens[1:]):
        # The top of the checkout, the one directory such a cd names.
        return _guarded_top(base)
    targets = [word for word in tokens[1:] if not word.startswith("-")]
    if not targets:
        return os.path.expanduser("~") if len(tokens) == 1 else None
    target = os.path.expanduser(targets[0])
    if "$" in target or "`" in target or base is None and not os.path.isabs(target):
        return None
    return os.path.normpath(os.path.join(base or "", target))


def _bare(tokens: list[str]) -> tuple[list[str], str | None]:
    """Return the words of a command without the shell syntax before it.

    Remove each keyword such as ``then`` or ``do``, each ``(`` that opens
    a group, each pattern of ``case``, and the head of a function
    definition. Return the name of the function that the words define.
    """
    defined = None
    while tokens:
        first = tokens[0]
        if first in _KEYWORDS:
            tokens = tokens[1:]
        elif first == "coproc":
            # ``coproc NAME`` names only a compound command, as in
            # ``coproc X { ...; }``.
            named = len(tokens) > 2 and tokens[2][:1] in ("{", "(")
            tokens = tokens[2:] if named else tokens[1:]
        elif first.startswith("(") and first != "()":
            tokens = (
                [first.lstrip("("), *tokens[1:]] if first.strip("(") else tokens[1:]
            )
        elif first == "case" and "in" in tokens:
            tokens = tokens[tokens.index("in") + 1 :]
        elif first.endswith(")") and first.count("(") < first.count(")"):
            tokens = tokens[1:]
        elif _FUNCTION.match(first):
            defined, tokens = first[:-2], tokens[1:]
        elif tokens[1:2] == ["()"]:
            defined, tokens = first, tokens[2:]
        elif first == "function" and len(tokens) > 1:
            defined = tokens[1].removesuffix("()")
            tokens = tokens[2:]
            tokens = tokens[1:] if tokens[:1] == ["()"] else tokens
        else:
            break
    if (
        tokens
        and tokens[-1].endswith(")")
        and tokens[-1].count("(") < tokens[-1].count(")")
    ):
        tokens = [*tokens[:-1], tokens[-1][:-1]]
    return tokens, defined


def _judge_words(
    tokens: list[str], shell: _Shell, stdin: tuple[str, bool] | None = None
) -> Decision:
    """Judge the words of one command that *shell* runs.

    *stdin* holds the text the command reads, and True when the text is a
    script exactly as a shell reads it. Each shell, substitution, and
    alias passes its command back here one level deeper, so the limit of
    depth holds on every path.
    """
    if shell.depth > _MAX_DEPTH:
        return _deny_too_deep()
    if shell.depth:
        shell.budget[0] -= 1
        if shell.budget[0] < 0:
            return deny(
                "The command holds more nested commands than guard_git reads. "
                "Run the inner commands one at a time."
            )
    tokens, _ = _bare(tokens)
    tokens, shell = _unwrapped(tokens, shell)
    env = shell.env
    written = tokens
    tokens = _with_braces(_with_variables(tokens, env))
    sets_hooks = any(_sets_hooks_path(name, value) for name, value in env.items())
    sets_alias = any(_sets_alias(name, value) for name, value in env.items())
    if not tokens:
        return allow()

    for prefix in DEPENDENCY_COMMANDS:
        if tuple(tokens[: len(prefix)]) == prefix:
            return ask("ask before adding a dependency")

    program = os.path.basename(tokens[0])
    if program[:1] in ("$", "`") or "$(" in program:
        return _judge_unknown_name(tokens, shell, stdin)
    if program in shell.aliases or program in shell.functions:
        return _judge_defined(tokens, shell, stdin)
    if program in _SHELLS:
        # The script is one word, so a variable in it is not split.
        found = _shell_script(written[1:]) if written[:1] == tokens[:1] else None
        found = found or _shell_script(tokens[1:])
        if found is not None:
            script, params = found
            if _VARIABLE.match(script):
                script = _expand_in_word(script, env)
            params = _with_variables(params, env)
            inner = shell.deeper(env={**shell.env, **_positional(params)})
            return _judge_line(script, inner)
        if stdin is not None and _reads_stdin(tokens[1:]):
            return _judge_stdin(program, stdin, shell)
    if program in ("source", ".") and stdin is not None:
        if tokens[1:2] and tokens[1] in _STDIN_FILES:
            return _judge_stdin("sh", stdin, shell)
    if program == "eval":
        return _judge_line(" ".join(tokens[1:]), shell.deeper())
    if _INTERPRETER.match(program):
        return _judge_interpreter(program, tokens[1:], stdin, shell)
    runner = _RUNNERS.get(program)
    if runner is not None:
        return runner(tokens[1:], shell, stdin)
    if program in _PROJECT_RUNNERS and tokens[1:2] == ["run"]:
        return _judge_project_run(tokens[2:], shell, stdin)
    if program == "deno" and tokens[1:2] == ["eval"]:
        return _judge_interpreter("node", ["-e", *tokens[2:3]], stdin, shell)
    if program in ("awk", "gawk", "mawk", "nawk"):
        return _judge_awk(program, tokens[1:], shell)

    if program == "gh" and tokens[1:2] == ["api"]:
        return _judge_gh_api(tokens[2:], shell, stdin)

    if program == "chmod" and _stops_a_hook(tokens[1:], shell.base):
        return deny(
            "chmod takes the execute bit from a git hook of .githooks, and git "
            "then skips the secret scan of each commit. Keep the hooks executable."
        )
    targets = _written(program, tokens[1:], shell.base)
    if targets:
        return _deny_write(program, targets[0])

    if program != "git":
        verdict = _judge_other(program, tokens[1:], shell, stdin)
        guarded = (sets_hooks or sets_alias) and _clone(shell.cwd) is not None
        if verdict.blocks or not guarded:
            return verdict
        return _deny_hooks_path() if sets_hooks else _deny_alias()
    return _judge_git(tokens, shell, sets_hooks, sets_alias)


def _judge_other(
    program: str, args: list[str], shell: _Shell, stdin: tuple[str, bool] | None
) -> Decision:
    """Judge a program that guard_git does not know, as a runner it may be.

    Many programs run the rest of their words as a command, such as
    ``strace``, ``watch``, or ``systemd-run``. So the hook judges the words
    from each of the first words that names git, a shell, or an
    interpreter, when the program is one that the shell can find.
    ``su``, ``sg``, and ``runuser`` run the script of ``-c``. A program
    that prints its words or runs them on another machine, such as
    ``echo`` or ``ssh``, runs nothing here.
    """
    if program in _RUNS_ELSEWHERE:
        return allow()
    names = [os.path.basename(word) for word in args[:_RUNNER_REACH]]
    runs = any(n == "git" or n in _SHELLS or _INTERPRETER.match(n) for n in names)
    if runs and program not in ("su", "sg", "runuser"):
        import shutil

        # A word that is no program, such as in a line of prose, runs nothing.
        if shutil.which(program) is None:
            return allow()
    worst = allow()
    if program in ("su", "sg", "runuser"):
        for index, word in enumerate(args[:-1]):
            if word in ("-c", "--command"):
                worst = _stricter(worst, _judge_line(args[index + 1], shell.deeper()))
    for index, word in enumerate(args[:_RUNNER_REACH]):
        name = os.path.basename(word)
        if name == "git" or name in _SHELLS or _INTERPRETER.match(name):
            worst = _stricter(worst, _judge_words(args[index:], shell.deeper(), stdin))
        if worst.blocks:
            return worst
    return worst


def _judge_awk(program: str, args: list[str], shell: _Shell) -> Decision:
    """Judge an awk script that runs a command, and ``awk -i inplace``.

    A script with ``system``, ``getline``, or a pipe can run a command, so
    it counts when its words name a guarded change.
    """
    in_place = (
        any(
            word == "inplace" and args[i - 1 : i] == ["-i"]
            for i, word in enumerate(args)
        )
        or "--include=inplace" in args
    )
    operands = [word for word in args if not word.startswith("-")]
    script = operands[0] if operands else ""
    runs = any(sign in script for sign in ("system", "getline", "|"))
    if runs and _names_a_change(script, shell):
        return _deny_script(program)
    if in_place:
        for word in operands[1:]:
            if word != "inplace" and _guarded_path(word, shell.base):
                return _deny_write(program, word)
    return allow()


def _judge_project_run(
    args: list[str], shell: _Shell, stdin: tuple[str, bool] | None
) -> Decision:
    """Judge the command of ``uv run`` and its kind.

    The options of each tool differ, and a value such as that of
    ``--with`` can name a program too. So the hook judges the words from
    each one that names a program it reads: git, gh, a shell, an
    interpreter, a runner, or a command that writes a file.
    """
    worst = allow()
    for index, word in enumerate(args):
        if _known_program(os.path.basename(word)):
            worst = _stricter(worst, _judge_words(args[index:], shell.deeper(), stdin))
            if worst.blocks:
                return worst
    return worst


def _known_program(name: str) -> bool:
    """Return True when guard_git reads the program *name* with rules of its own."""
    return (
        name in ("git", "gh", "eval", "chmod", "dd")
        or name in _SHELLS
        or name in _RUNNERS
        or name in _WRAPPERS
        or name in _WRITERS
        or _INTERPRETER.match(name) is not None
    )


def _judge_defined(
    tokens: list[str], shell: _Shell, stdin: tuple[str, bool] | None
) -> Decision:
    """Judge a command whose name is a shell alias or function that the line defines.

    The hook judges the words that an alias stands for, and the body of a
    function with the arguments of the call as its parameters. When it
    cannot find the body, it judges the arguments as a command, because
    the body can run them. When the name is a program that guard_git
    reads, it also judges the command by that name, as if the line defined
    nothing.
    """
    program = tokens[0]
    named = shell.aliases.get(program)
    body = shell.functions.get(program)
    if named is not None:
        verdict = _judge_words([*_tokens(named), *tokens[1:]], shell.deeper(), stdin)
    elif body is not None:
        params = _positional([program, *tokens[1:]])
        verdict = _judge_line(body, shell.deeper(env={**shell.env, **params}))
    else:
        verdict = _judge_words(tokens[1:], shell.deeper(), stdin)
    if not _known_program(os.path.basename(program)):
        return verdict
    aliases = {name: v for name, v in shell.aliases.items() if name != program}
    functions = {name: v for name, v in shell.functions.items() if name != program}
    plain = replace(shell, aliases=aliases, functions=functions)
    return _stricter(verdict, _judge_words(tokens, plain, stdin))


def _function_body(line: str, name: str) -> str | None:
    """Return the body of the shell function *name* in *line*, or None.

    The body is the text between the brace or the parenthesis after the
    head of the definition and the one that closes it. A brace inside
    quotes does not count. The head can follow a quote or the ``!`` of a
    git alias.
    """
    head = re.compile(
        rf"(?:^|[\s;&|(!'\"{{]){re.escape(name)}\s*\(\s*\)\s*"
        rf"|(?:^|[\s;&|(!'\"{{])function\s+{re.escape(name)}(?:\s*\(\s*\))?\s*"
    )
    found = head.search(line)
    if found is None or line[found.end() : found.end() + 1] not in ("{", "("):
        return None
    opening = line[found.end()]
    closing = "}" if opening == "{" else ")"
    depth, quote = 0, ""
    index = found.end()
    while index < len(line):
        char = line[index]
        if quote:
            quote = "" if char == quote else quote
        elif char == "\\":
            index += 1
        elif char in "'\"":
            quote = char
        else:
            depth += {opening: 1, closing: -1}.get(char, 0)
            if depth == 0:
                return line[found.end() + 1 : index]
        index += 1
    return None


def _positional(params: list[str]) -> dict[str, str]:
    """Return the parameters ``$0``, ``$1``, ``$@``, and ``$*`` of *params*."""
    found = {str(number): value for number, value in enumerate(params)}
    found["@"] = found["*"] = shlex.join(params[1:])
    return found


def _with_variables(tokens: list[str], env: dict[str, str]) -> list[str]:
    """Return *tokens* with each word that is one variable the line sets expanded.

    A word such as ``$F`` or ``${F}`` becomes the words of its value. A
    variable inside a word, such as in ``HEAD:$B``, and a default, such as
    in ``${X:-main}``, hold their value in the word. A variable that the
    line does not set stays as it is.
    """
    if not any("$" in word for word in tokens):
        return tokens
    words: list[str] = []
    for word in tokens:
        found = _VARIABLE.match(word)
        name = (found.group(1) or found.group(2)) if found else None
        if name is not None and name in env:
            value = env[name]
            words.extend(_tokens(value) if name in ("@", "*") else value.split())
        else:
            words.append(_expand_in_word(word, env))
    return words


def _expand_in_word(word: str, env: dict[str, str]) -> str:
    """Return *word* with each variable of *env* in it, and each default, expanded."""
    if "$" not in word:
        return word
    word = _DEFAULTED.sub(lambda found: env.get(found[1], found[2]), word)

    def value(found: re.Match[str]) -> str:
        name = found[1] or found[2]
        return env.get(name, found[0])

    return _INNER_VARIABLE.sub(value, word)


def _with_braces(tokens: list[str]) -> list[str]:
    """Return *tokens* with each brace expansion, such as ``{main,}``, expanded.

    bash expands a word with a comma inside braces into one word for each
    part, and drops a part that comes out empty.
    """
    if not any("{" in word and "," in word for word in tokens):
        return tokens
    words: list[str] = []
    for word in tokens:
        found = _BRACES.match(word)
        if found is None:
            words.append(word)
            continue
        head, parts, tail = found.groups()
        words.extend(w for w in (head + p + tail for p in parts.split(",")) if w)
    return words


def _judge_git(
    tokens: list[str], shell: _Shell, sets_hooks: bool, sets_alias: bool
) -> Decision:
    """Judge one git command. Its environment can set a hook path or an alias."""
    # Skip ``git -C dir`` and other options before the subcommand.
    rest = _after_git_options(tokens[1:])
    options = tokens[1 : len(tokens) - len(rest)]
    repository = _repository(options, shell)
    # After a cd to a plain directory the hook still knows the checkout,
    # but not which one a tag push reads, so only that rule keeps
    # *repository*.
    checkout = repository
    if checkout is None and shell.base is not None:
        checkout = _repository(options, replace(shell, cwd=shell.base))
    own = _settings(options)
    settings = {**shell.git_settings, **own}
    hooks = _hooks_path_option(settings)
    if hooks is None and any(_is_include(name) for name in own):
        # git reads the file of an include, which can set the hooks path.
        hooks = ""
    if sets_hooks or sets_alias or hooks is not None:
        clone = _clone(checkout)
        if clone is not None:
            if sets_hooks or (hooks is not None and not _at_hooks(hooks, clone)):
                return _deny_hooks_path()
            if sets_alias:
                return _deny_alias()
    for name, value in settings.items():
        if value and (name in _COMMAND_KEYS or name.startswith("pager.")):
            verdict = _judge_line(value.removeprefix("!"), shell.deeper())
            if verdict.blocks:
                return verdict
    if not rest:
        return allow()
    subcommand, args = rest[0], rest[1:]
    if subcommand in shell.probe:
        return deny(f"\0{subcommand}")

    key = f"alias.{subcommand.lower()}"
    alias = settings.get(key, False)
    if alias is None:
        return deny(
            f"git {subcommand} runs an alias from the environment, which "
            "guard_git cannot read. Run the git command by its name."
        )
    if alias is False and subcommand not in _GIT_COMMANDS and checkout is not None:
        # git reads an alias from the config only for a name that is no
        # command of git, so an ordinary command costs no query.
        alias = _config_aliases(checkout).get(key, False)
    if alias:
        git = ["git", *options]
        verdict = _judge_alias(alias, git, args, (shell, checkout), settings)
        if key in shell.git_settings and key not in own and verdict.blocks:
            return deny(
                f"git {subcommand} runs an alias of the git above it. {verdict.reason}"
            )
        return verdict

    if subcommand == "push":
        return _judge_push(args, repository)
    if subcommand == "commit":
        known = repository is not None
        return _judge_commit(args, checkout, hooks is not None or not known, shell.env)
    if subcommand == "config":
        return _judge_config(args, checkout, shell)
    if subcommand in ("checkout", "switch"):
        return _judge_checkout(args, subcommand)
    if subcommand == "restore":
        return _judge_restore(args)
    if subcommand in ("commit-tree", "update-ref"):
        return _judge_plumbing(subcommand, args, checkout)
    if subcommand in ("update-index", "add"):
        return _judge_index_mode(subcommand, args, checkout)
    if subcommand in ("rebase", "submodule"):
        return _judge_git_scripts(subcommand, args, shell)
    if subcommand == "bisect" and args[:1] == ["run"] and len(args) > 1:
        return _judge_words(args[1:], shell.deeper())
    if subcommand in ("rm", "mv"):
        return _judge_git_move(subcommand, args, checkout)
    if subcommand == "reset" and any(_names_long(a, "--hard", 4) for a in args):
        return deny("git reset --hard discards uncommitted work.")
    if subcommand == "stash" and args and args[0] in ("drop", "clear"):
        return deny(f"git stash {args[0]} discards stashed work.")
    forced = any(_FORCE_SHORT.match(a) or _names_long(a, "--force", 3) for a in args)
    if subcommand == "clean" and forced:
        return deny("git clean -f deletes files that are not committed.")
    return allow()


def _config_aliases(checkout: str) -> dict[str, str]:
    """Return each git alias that the config of *checkout* defines.

    One query reads them all, once for each directory of a command line.
    """
    if checkout not in _ALIASES:
        found = _git(checkout, "config", "--get-regexp", r"^alias\.") or ""
        pairs = (line.partition(" ") for line in found.splitlines())
        _ALIASES[checkout] = {name.lower(): value for name, _, value in pairs}
    return _ALIASES[checkout]


# The aliases of each directory that the current command line names.
_ALIASES: dict[str, dict[str, str]] = {}


def _names_long(word: str, option: str, shortest: int) -> bool:
    """Return True when *word* is *option*, or a prefix of it as long as *shortest*."""
    name = word.partition("=")[0]
    return len(name) >= shortest and option.startswith(name)


def _judge_git_move(subcommand: str, args: list[str], checkout: str | None) -> Decision:
    """Deny ``git rm`` or ``git mv`` of a file that keeps the secret scan running.

    ``git rm --cached`` keeps the file on the disk, so it is allowed.
    """
    operands, options = _parse(args, long_values=frozenset({"--pathspec-from-file"}))
    names = {name for name, _ in options}
    if subcommand == "rm" and "--cached" in names:
        return allow()
    for word in operands:
        if _guarded_path(word, checkout, whole=True):
            return _deny_write(f"git {subcommand}", word)
    return allow()


def _unwrapped(tokens: list[str], shell: _Shell) -> tuple[list[str], _Shell]:
    """Return the words that run, and the shell with what the command sets.

    Remove each leading ``NAME=value`` and each command of ``_WRAPPERS``
    that runs the rest of its words, such as ``env`` or ``sudo``.
    """
    assigned: dict[str, str] = {}
    cwd, base = shell.cwd, shell.base
    while tokens:
        if _ASSIGNMENT.match(tokens[0]):
            name, _, value = tokens[0].partition("=")
            assigned[name] = _expand_in_word(value, {**shell.env, **assigned})
            tokens = tokens[1:]
            continue
        program = os.path.basename(tokens[0])
        if program not in _WRAPPERS:
            break
        tokens, moved = _wrapped(program, tokens[1:])
        if moved is not None:
            cwd = os.path.join(cwd, moved) if cwd is not None else None
            base = os.path.join(base, moved) if base is not None else None
        tokens, _ = _bare(tokens)
    if assigned or cwd != shell.cwd or base != shell.base:
        shell = replace(shell, cwd=cwd, base=base, env={**shell.env, **assigned})
    return tokens, shell


def _wrapped(program: str, args: list[str]) -> tuple[list[str], str | None]:
    """Return the words that *program* of ``_WRAPPERS`` runs, and where it moves.

    ``env -C`` and ``sudo -D`` move the directory, and ``env -S`` splits
    its value into words. ``command -v`` and the options of
    ``_RUNS_NOTHING`` run nothing.
    """
    values, operands = _WRAPPERS[program]
    nothing = _RUNS_NOTHING.get(program, "")
    chdir = _CHDIR.get(program)
    moved = None
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            index += 1
            break
        if program == "env" and word == "-":
            index += 1
            continue
        if not word.startswith("-") or word == "-":
            break
        index += 1
        letter, value = "", ""
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            if name in _RUNS_NOTHING_LONG and program in _RUNS_NOTHING:
                return [], None
            if name in _WRAPPER_LONG_VALUES and not equals:
                value = args[index] if index < len(args) else ""
                index += 1
            letter = {"--chdir": chdir or "", "--split-string": "S"}.get(name, "")
        else:
            for position, char in enumerate(word[1:], start=2):
                if char in nothing:
                    return [], None
                if char in values:
                    letter, value = char, word[position:]
                    if not value:
                        value = args[index] if index < len(args) else ""
                        index += 1
                    break
        if chdir is not None and letter == chdir:
            moved = value if moved is None else os.path.join(moved, value)
        elif program == "env" and letter == "S":
            args = [*args[:index], *_tokens(value), *args[index:]]
    return args[index + operands :], moved


def _shell_script(args: list[str]) -> tuple[str, list[str]] | None:
    """Return the script that a shell runs with ``-c``, and its parameters, or None.

    The script is the first word after the options, when an option
    cluster such as ``-c`` or ``-lc`` holds ``c``. The words after it are
    ``$0``, ``$1``, and so on.
    """
    given = False
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if word in ("--", "-"):
            break
        if word in _SHELL_LONG_VALUES:
            index += 1
        elif word.startswith("--"):
            continue
        elif word[:1] in "-+" and len(word) > 1:
            given = given or (word[0] == "-" and "c" in word)
            # The value of ``-o`` or ``-O`` follows in the next word.
            index += sum(1 for letter in word[1:] if letter in "oO")
        else:
            return (word, args[index:]) if given else None
    if given and index < len(args):
        return args[index], args[index + 1 :]
    return None


def _reads_stdin(args: list[str]) -> bool:
    """Return True when a shell with *args* and no ``-c`` reads its script from stdin.

    It does so with ``-s``, or when no word after the options names a
    script file.
    """
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if word in ("--", "-"):
            return index >= len(args) or word == "-"
        if word in _SHELL_LONG_VALUES:
            index += 1
        elif word.startswith("--"):
            continue
        elif word[:1] in "-+" and len(word) > 1:
            if word[0] == "-" and "s" in word:
                return True
            index += sum(1 for letter in word[1:] if letter in "oO")
        else:
            return word in _STDIN_FILES
    return True


def _judge_stdin(program: str, stdin: tuple[str, bool], shell: _Shell) -> Decision:
    """Judge the script that a shell or an interpreter reads from stdin.

    A here-string to a shell is a script as the shell reads it. Text from
    ``echo`` or ``printf`` can hold escapes, so it counts when it names a
    guarded change.
    """
    text, exact = stdin
    if exact and program in _SHELLS:
        return _judge_line(text, shell.deeper())
    if _names_a_change(text, shell):
        return _deny_script(program)
    return allow()


def _here_string(tokens: list[str]) -> tuple[str, bool] | None:
    """Return the text of a here-string, ``<<< text``, as a script, or None."""
    for index, word in enumerate(tokens):
        if word == "<<<" and index + 1 < len(tokens):
            return tokens[index + 1], True
        if word.startswith("<<<") and len(word) > 3:
            return word[3:], True
    return None


def _names_a_change(text: str, shell: _Shell) -> bool:
    """Return True when *text* names a git commit or push, or a change of the hooks.

    The hook reads a script of another language only by its words, so it
    counts any such word. An alias that a ``-c`` of an outer git sets
    counts as a commit too.
    """
    if _NAMES_HOOKS.search(text):
        return True
    if not _NAMES_GIT.search(text):
        return False
    if _NAMES_WRITE.search(text):
        return True
    aliases = [name[6:] for name in shell.git_settings if name.startswith("alias.")]
    return any(re.search(rf"\b{re.escape(name)}\b", text) for name in aliases)


def _deny_script(program: str) -> Decision:
    return deny(
        f"{program} runs a script that names a git commit, a git push, or a "
        "change of the git hooks. guard_git cannot read it. Run the command by itself."
    )


def _judge_interpreter(
    program: str, args: list[str], stdin: tuple[str, bool] | None, shell: _Shell
) -> Decision:
    """Judge an interpreter such as ``python -c`` by the words of its script.

    The script is the value of each option that gives one, such as ``-c``
    or ``-e``, wherever it stands, or the text the interpreter reads from
    stdin. ``perl -i`` and ``ruby -i`` also write each file they name.
    """
    letters = _SCRIPT_LETTERS[program.rstrip("0123456789.")]
    scripts = [stdin[0]] if stdin is not None else []
    for index, word in enumerate(args):
        following = args[index + 1] if index + 1 < len(args) else ""
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            if name in _SCRIPT_LONG:
                scripts.append(value if equals else following)
        elif word.startswith("-"):
            found = next((i for i, c in enumerate(word) if i and c in letters), None)
            if found is not None:
                scripts.append(word[found + 1 :] or following)
    if any(_names_a_change(script, shell) for script in scripts):
        return _deny_script(program)
    in_place = any(
        word.startswith("-") and not word.startswith("--") and "i" in word
        for word in args
    )
    if in_place and program in ("perl", "ruby"):
        for word in args:
            if word not in scripts and not word.startswith("-"):
                if _guarded_path(word, shell.base):
                    return _deny_write(program, word)
    return allow()


def _judge_unknown_name(
    tokens: list[str], shell: _Shell, stdin: tuple[str, bool] | None
) -> Decision:
    """Judge a command whose name comes from a variable or a substitution.

    The name can be git or a shell, so the hook judges the words after it
    as both. It denies when either is denied, or when the script of a
    substitution names a guarded change, as in ``$(echo git commit)``.
    """
    name = tokens[0]
    index = 1
    if name.startswith("`"):
        while name.count("`") % 2 and index < len(tokens):
            name += " " + tokens[index]
            index += 1
    else:
        while name.count("(") > name.count(")") and index < len(tokens):
            name += " " + tokens[index]
            index += 1
    rest = tokens[index:]
    if _names_a_change(name, shell):
        return deny(
            f"The command name {name} comes from a script that names a git "
            "commit, a git push, or a change of the git hooks. Run git by its name."
        )
    for program in ("git", "sh"):
        verdict = _judge_words([program, *rest], shell.deeper(), stdin)
        if verdict.blocks:
            return deny(
                f"guard_git cannot read the command name {name}, so it reads "
                f"the command as {program}. {verdict.reason}"
            )
    return allow()


def _judge_xargs(
    args: list[str], shell: _Shell, stdin: tuple[str, bool] | None = None
) -> Decision:
    """Judge the command that ``xargs`` runs.

    xargs adds words from its input, which the hook cannot read. So a git
    subcommand whose options the hook judges is denied.
    """
    operands, _ = _parse(
        args,
        values="adEILnPs",
        optional="eil",
        long_values=frozenset(
            {
                "--arg-file",
                "--delimiter",
                "--max-args",
                "--max-procs",
                "--max-chars",
                "--process-slot-var",
            }
        ),
        permute=False,
    )
    if not operands:
        return allow()
    verdict = _judge_words(operands, shell.deeper())
    if verdict.blocks:
        return verdict
    # The words can reach git through a runner, a -c alias, or the
    # parameters of a shell script, so any of them counts.
    names = [os.path.basename(word) for word in operands]
    judged = _JUDGED_SUBCOMMANDS.intersection(operands)
    aliased = any(word.lower().startswith("alias.") for word in operands)
    scripted = names[0] in _SHELLS and any(
        _names_a_change(word, shell) for word in operands[1:]
    )
    if ("git" in names and (judged or aliased)) or scripted:
        return deny(
            "xargs adds words that guard_git cannot read to a git command whose "
            "options it judges. Run the git command by itself."
        )
    # The words come from the text before the pipe, when the line shows it.
    writes = names[0] in _WRITERS or names[0] in ("chmod", "dd")
    if writes and stdin is not None:
        text = stdin[0]
        named = "pre-commit" in text or "commit-msg" in text
        if named or any(_GUARDED_NAMES.search(word) for word in text.split()):
            return _deny_write(f"xargs {names[0]}", text.split()[-1])
    return verdict


def _judge_find(
    args: list[str], shell: _Shell, stdin: tuple[str, bool] | None = None
) -> Decision:
    """Judge each command of ``find -exec``, ``-execdir``, ``-ok``, and ``-okdir``.

    ``{}`` stands for each path that find reaches. When find can reach a
    file that keeps the secret scan running, ``-delete``, a command that
    writes a file, and a shell count as a change of it, and ``chmod`` as
    ``chmod -R`` of the start points. The hook reads the ``-name``,
    ``-iname``, ``-path``, and ``-ipath`` patterns to tell which files
    find can reach.
    """
    index = 0
    while index < len(args) and args[index] in ("-H", "-L", "-P"):
        index += 1
    starts: list[str] = []
    while index < len(args) and not args[index].startswith(("-", "(", "!", ")")):
        starts.append(args[index])
        index += 1
    starts = starts or ["."]
    expression = args[index:]
    reaches = _find_reaches(starts, expression, shell.base)
    if reaches is not None and "-delete" in expression:
        return _deny_write("find -delete", reaches)
    for position, word in enumerate(expression[:-1]):
        # These actions write their output to the file that follows.
        target = expression[position + 1]
        if word in ("-fprint", "-fprint0", "-fprintf", "-fls"):
            if _guarded_path(target, shell.base):
                return _deny_write(f"find {word}", target)
    worst = allow()
    while index < len(args):
        word = args[index]
        index += 1
        if word not in ("-exec", "-execdir", "-ok", "-okdir"):
            continue
        command: list[str] = []
        while index < len(args) and args[index] not in (";", "+"):
            command.append(args[index])
            index += 1
        index += 1
        if not command:
            continue
        program = os.path.basename(command[0])
        if reaches is not None and program == "chmod":
            command = [command[0], "-R", *command[1:]]
        elif reaches is not None and (
            program in _WRITERS or program in _SHELLS or program in ("dd", "perl")
        ):
            return _deny_write(f"find -exec {program}", reaches)
        for start in starts:
            words = [part.replace("{}", start) for part in command]
            worst = _stricter(worst, _judge_words(words, shell.deeper()))
            if worst.blocks:
                return worst
    return worst


def _find_reaches(
    starts: list[str], expression: list[str], base: str | None
) -> str | None:
    """Return a guarded file that find can reach from *starts*, or None.

    A file counts when it lies at or below a start point, and when each
    name pattern of the expression can match it. Without a name pattern,
    find reaches each file below a start point.
    """
    patterns = [
        (word, expression[i + 1])
        for i, word in enumerate(expression[:-1])
        if word in ("-name", "-iname", "-path", "-ipath")
    ]
    top = _guarded_top(base)
    for start in starts:
        expanded = _expanded(start, base)
        if expanded is None:
            continue
        root = os.path.realpath(expanded)
        candidates = [os.path.join(top, name) for name in _GUARDED_FILES] if top else []
        if HOOKS_DIR in root.split(os.sep):
            candidates.append(os.path.join(root, "pre-commit"))
        for path in candidates:
            if not (path == root or path.startswith(root.rstrip(os.sep) + os.sep)):
                continue
            relative = os.path.join(start, os.path.relpath(path, root))
            if all(
                _find_matches(kind, pattern, path, relative)
                for kind, pattern in patterns
            ):
                return relative
    return None


def _find_matches(kind: str, pattern: str, path: str, relative: str) -> bool:
    """Return True when a find pattern can match *path*, or a directory above it."""
    import fnmatch

    fold = kind.startswith("-i")
    below = os.path.normpath(relative).split(os.sep)
    names = [relative] if kind.endswith("path") else below
    if fold:
        pattern = pattern.lower()
        names = [name.lower() for name in names]
    return any(fnmatch.fnmatchcase(name, pattern) for name in names)


def _judge_flock(
    args: list[str], shell: _Shell, stdin: tuple[str, bool] | None = None
) -> Decision:
    """Judge what ``flock`` runs after its lock file, or its ``-c`` script."""
    operands, _ = _parse(
        args,
        values="wE",
        long_values=frozenset({"--timeout", "--wait", "--conflict-exit-code"}),
        permute=False,
    )
    rest = operands[1:]
    if rest[:1] in (["-c"], ["--command"]) and len(rest) > 1:
        return _judge_line(rest[1], shell.deeper())
    return _judge_words(rest, shell.deeper()) if rest else allow()


def _judge_script(
    args: list[str], shell: _Shell, stdin: tuple[str, bool] | None = None
) -> Decision:
    """Judge the command of ``script -c``."""
    _, options = _parse(
        args,
        values="cEIOBTmo",
        optional="t",
        long_values=frozenset(
            {
                "--command",
                "--echo",
                "--log-in",
                "--log-out",
                "--log-io",
                "--log-timing",
                "--logging-format",
                "--output-limit",
            }
        ),
    )
    worst = allow()
    for name, value in options:
        if name in ("-c", "--command"):
            worst = _stricter(worst, _judge_line(value, shell.deeper()))
    return worst


_RUNNERS = {
    "xargs": _judge_xargs,
    "find": _judge_find,
    "flock": _judge_flock,
    "script": _judge_script,
}


def _parse(
    args: list[str],
    values: str = "",
    optional: str = "",
    long_values: frozenset[str] = frozenset(),
    permute: bool = True,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Return the operands and the options of a command, each option with its value.

    A letter of *values* takes the rest of its word, or the next word. A
    letter of *optional* takes only the rest of its word. A long option
    of *long_values* takes the next word when it has no ``=``. With
    *permute* False, the options end at the first operand.
    """
    operands: list[str] = []
    options: list[tuple[str, str]] = []
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if word == "--":
            operands.extend(args[index:])
            break
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            if name in long_values and not equals:
                value = args[index] if index < len(args) else ""
                index += 1
            options.append((name, value))
        elif word.startswith("-") and len(word) > 1:
            for position, letter in enumerate(word[1:], start=2):
                if letter in optional:
                    options.append((f"-{letter}", word[position:]))
                    break
                if letter in values:
                    value = word[position:]
                    if not value:
                        value = args[index] if index < len(args) else ""
                        index += 1
                    options.append((f"-{letter}", value))
                    break
                options.append((f"-{letter}", ""))
        elif permute:
            operands.append(word)
        else:
            operands.extend(args[index - 1 :])
            break
    return operands, options


def _judge_alias(
    alias: str,
    git: list[str],
    args: list[str],
    where: tuple[_Shell, str | None],
    settings: dict[str, str | None],
) -> Decision:
    """Judge a git alias from a ``-c`` or from the config, run with *args*.

    *where* holds the shell of the command and the directory git runs in.
    A shell alias, ``!script``, runs in the checkout with *args* after the
    script, and each git that it runs gets *settings*. Another alias
    stands for git with its options in *git*, then the words of the alias,
    then *args*.
    """
    shell, repository = where
    if alias.startswith("!"):
        # git runs ``sh -c 'script "$@"' script args``, so the arguments
        # are the parameters too, and a ``#`` in the script cannot hide them.
        params = _positional([alias[1:], *args])
        inner = shell.deeper(
            cwd=repository,
            base=repository,
            git_settings=settings,
            env={**shell.env, **params},
        )
        script = " ".join([alias[1:], *map(shlex.quote, args)])
        verdict = _judge_line(script, inner)
        if verdict.blocks or not args:
            return verdict
        return _judge_line(f'{alias[1:]}\n"$@"', inner)
    try:
        words = shlex.split(alias)
    except ValueError:
        return _deny_alias()
    return _judge_words([*git, *words, *args], shell.deeper())


def _judge_push(args: list[str], repository: str | None) -> Decision:
    """Judge a push: its force, its tags, and the branch it writes.

    git takes a unique prefix of a long option, so ``--tag`` is ``--tags``.
    A refspec that starts with ``+`` forces its branch.
    """
    options = {_push_option(a) for a in args if a.startswith("--")}
    positional = [a for a in args if not a.startswith("-")]
    forced = any(target.startswith("+") for target in positional[1:])
    if "--force" in options or forced or any(_FORCE_SHORT.match(a) for a in args):
        return deny("git push --force rewrites history. Push without it.")
    if options & {"--tags", "--follow-tags"}:
        return deny(
            "Pushing tags publishes to PyPI or to the Marketplace. "
            f"Push one release tag alone: git push {RELEASE_REMOTE} vX.Y.Z"
        )
    if options & {"--all", "--branches", "--mirror"}:
        return deny("git push --all and --mirror push main too. Push one branch.")

    targets = positional[1:]
    if not targets or targets == ["HEAD"]:
        # git pushes the branch checked out, to the branch it pushes to.
        targets = [_pushed_branch(repository)]
    for target in targets:
        # A refspec is ``src:dst``. The destination is what is written.
        destination = target.rsplit(":", 1)[-1].removeprefix("refs/heads/")
        destination = destination.replace("\0", "")
        if _CURRENT_BRANCH.match(destination):
            current = _git(repository, "symbolic-ref", "--short", "-q", "HEAD")
            destination = (current or "") if repository is not None else destination
        if "$(" in destination or "`" in destination:
            return deny(
                f"guard_git cannot read the branch that {target} names. "
                "Name the branch in the push."
            )
        if destination in PROTECTED_BRANCHES or "*" in destination:
            return deny(
                f"Pushing to {destination} is not allowed. Push a branch and open a PR."
            )
        if _TAG_LIKE.match(destination):
            return _judge_tag_push(positional, repository)

    if "--force-with-lease" in options:
        return ask("a lease push still rewrites the branch on the remote")
    if repository is not None:
        source = positional[1].split(":", 1)[0] if len(positional) > 1 else "HEAD"
        return _judge_content(repository, source or "HEAD")
    return allow()


# A substitution that names the branch checked out, as a push target.
_CURRENT_BRANCH = re.compile(
    r"^(?:\$\(|`)git (?:branch --show-current|rev-parse --abbrev-ref HEAD"
    r"|symbolic-ref --short HEAD)(?:\)|`)$"
)


def _pushed_branch(repository: str | None) -> str:
    """Return the branch on the remote that a push with no refspec writes.

    It is the push branch of the branch checked out, or that branch by its
    own name when it has none. Return an empty word when git cannot say.
    """
    if repository is None:
        return ""
    pushed = _git(
        repository, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{push}"
    )
    if pushed and "/" in pushed:
        return pushed.split("/", 1)[1]
    return _git(repository, "symbolic-ref", "--short", "-q", "HEAD") or ""


# The long options of ``git push``, which git also takes by a unique prefix.
_PUSH_LONG = (
    "--all",
    "--branches",
    "--mirror",
    "--tags",
    "--follow-tags",
    "--force",
    "--force-with-lease",
    "--force-if-includes",
    "--delete",
    "--prune",
    "--dry-run",
    "--porcelain",
    "--set-upstream",
    "--no-verify",
    "--verify",
    "--atomic",
    "--signed",
    "--push-option",
    "--receive-pack",
    "--exec",
    "--repo",
    "--thin",
    "--quiet",
    "--verbose",
    "--progress",
    "--recurse-submodules",
    "--ipv4",
    "--ipv6",
)


def _push_option(word: str) -> str:
    """Return the long option of ``git push`` that *word* names, in full."""
    name = word.partition("=")[0]
    if name in _PUSH_LONG:
        return name
    found = [option for option in _PUSH_LONG if option.startswith(name)]
    return found[0] if len(found) == 1 else name


@dataclass
class _ApiCall:
    """What one ``gh api`` call sends.

    *writes* is True for any method other than GET. *fields* holds the
    name and the text of each field, and *files* each file that gh reads
    for a field or for ``--input``, where ``-`` is stdin.
    """

    endpoint: str | None = None
    writes: bool = False
    fields: list[tuple[str, str]] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


def _judge_gh_api(
    args: list[str], shell: _Shell, stdin: tuple[str, bool] | None = None
) -> Decision:
    """Deny a ``gh api`` call that can move a branch with no push.

    A REST call counts when it writes to an endpoint of
    ``_GH_API_GUARDED``, or sets ``default_branch`` of a repository. A
    GraphQL call counts when its query holds a mutation of
    ``_GRAPHQL_WRITES``, or ``createRef`` of a protected branch. The hook
    reads a query from a field, from a file, from a here-string, or from
    the heredoc of the line. A query that it cannot read counts.
    """
    call = _api_call(args)
    if call.endpoint is None:
        return allow()
    path = _api_path(call.endpoint)
    if path.lower() in ("graphql", "api/graphql"):
        texts = _api_texts(call, shell, stdin)
        if texts is None:
            return deny(
                "gh api graphql reads a query that guard_git cannot read. Give "
                "the query with -f query=..., or from a file in the checkout."
            )
        text = "\n".join(texts)
        protected = _GRAPHQL_CREATE_REF.search(text) and _PROTECTED_NAME.search(text)
        if _GRAPHQL_WRITES.search(text) or protected:
            return _deny_gh_api()
        return allow()
    if not call.writes:
        return allow()
    if _GH_API_GUARDED.match(path) is not None:
        return _deny_gh_api()
    if _GH_API_REPOSITORY.match(path) is not None:
        texts = _api_texts(call, shell, stdin)
        if texts is None or any("default_branch" in text for text in texts):
            return _deny_gh_api()
    return allow()


def _deny_gh_api() -> Decision:
    return deny(
        "gh api writes the refs, a merge, a branch protection, a ruleset, or "
        "the default branch of the repository. Push a branch and open a PR, "
        "or merge with gh pr merge."
    )


def _api_texts(
    call: _ApiCall, shell: _Shell, stdin: tuple[str, bool] | None
) -> list[str] | None:
    """Return the text of each field and each file of *call*, or None.

    stdin is a here-string, or the whole line when it holds a heredoc. A
    pipe or a redirection gives stdin from a source the hook cannot read.
    A relative file starts at the base of *shell*. Return None when a
    field comes from a substitution or a variable, or when a file is no
    regular file that the hook can read.
    """
    if any(_GH_API_HIDDEN.search(value) for _, value in call.fields):
        return None
    texts = [f"{name}={value}" for name, value in call.fields]
    for name in call.files:
        if name in _STDIN_FILES:
            if stdin is not None and stdin[1]:
                texts.append(stdin[0])
            elif stdin is None and "<<" in shell.line:
                texts.append(shell.line)
            else:
                return None
            continue
        if shell.base is None and not os.path.isabs(name):
            return None
        path = os.path.join(shell.base or "", name)
        try:
            if not os.path.isfile(path):
                return None
            with open(path, "rb") as file:
                data = file.read(_MAX_QUERY_BYTES)
        except (OSError, ValueError):
            return None
        texts.append(data.decode("utf-8", "replace"))
    return texts


def _api_call(args: list[str]) -> _ApiCall:
    """Return what ``gh api`` *args* send.

    gh sends GET by default, and POST when an option adds a parameter and
    no option names the method. gh sends the last method it is given. Any
    method other than GET counts, wherever it stands, so a word that the
    hook reads in another way cannot hide it.
    """
    call = _ApiCall()
    methods: set[str] = set()
    parameters = False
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
            call.endpoint = word if call.endpoint is None else call.endpoint
            continue
        if name in ("-X", "--method"):
            methods.add(value.upper())
        elif name in _GH_API_FIELDS:
            key, _, text = value.partition("=")
            if _GH_API_FIELDS[name] and text.startswith("@"):
                call.files.append(text[1:])
            else:
                call.fields.append((key, text))
        elif name == "--input":
            call.files.append(value)
        parameters = parameters or name in _GH_API_PARAMETERS
    call.writes = not (methods <= {"GET"} and (methods or not parameters))
    return call


def _api_path(endpoint: str) -> str:
    """Return the path of a ``gh api`` endpoint, as the server reads it.

    Drop the scheme and host of a full URL, the query, the ``api/v3``
    prefix of GitHub Enterprise, and each ``.`` and ``..`` step. Read each
    escape such as ``%67``, as the server does.
    """
    if "%" in endpoint:
        from urllib.parse import unquote

        endpoint = unquote(endpoint)
    path = re.sub(r"^[a-z]+://[^/]*", "", endpoint, flags=re.IGNORECASE)
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = posixpath.normpath("/" + path).lstrip("/")
    return re.sub(r"^api/v3/", "", path, flags=re.IGNORECASE)


def _judge_content(repository: str, source: str) -> Decision:
    """Deny a push whose new commits add a secret or a private word.

    ``secret_scan`` reads every commit on *source* that ``RELEASED_FROM``
    lacks. Allow when the scan fails, because a broken check must not
    stop the work. The other segments of the line are still judged. One
    command line scans each range once.
    """
    span = f"{RELEASED_FROM}..{source}"
    if (repository, span) in _SCANNED:
        return _SCANNED[(repository, span)]
    try:
        import secret_scan

        found = secret_scan.push_finding(repository, span)
    except Exception:
        return allow()
    _SCANNED[(repository, span)] = verdict = _content_verdict(found)
    return verdict


# The decision of each push scan of the current command line.
_SCANNED: dict[tuple[str, str], Decision] = {}


def _content_verdict(found: tuple[str, str] | None) -> Decision:
    """Return the decision for what the push scan found."""
    if found is None:
        return allow()
    commit, what = found
    return deny(
        f"Commit {commit} adds {what}, and the repository is public. "
        "Remove it from the commit, then push."
    )


def _judge_commit(
    args: list[str], repository: str | None, hooks_given: bool, env: dict[str, str]
) -> Decision:
    """Deny a commit that the git hooks of ``HOOKS_DIR`` do not scan.

    Judge only a clone whose top holds ``.githooks/pre-commit``, so a
    commit in another repository, or on an old branch of this one, is
    allowed. Allow when git cannot say, because a broken check must not
    stop the work. *env* holds the variables that the command sets.
    """
    clone = _clone(repository)
    if clone is None or repository is None:
        return allow()
    if _skips_hooks(args):
        return deny(
            "git commit --no-verify skips the secret scan of .githooks. "
            "Commit without it."
        )
    if "GIT_INDEX_FILE" in env:
        return deny(
            "GIT_INDEX_FILE gives git commit an index that the secret scan of "
            ".githooks may not read. Commit without it."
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
    main checkout. One command line asks once for each directory.
    """
    if repository is None:
        return None
    if repository not in _CLONES:
        _CLONES[repository] = _read_clone(repository)
    return _CLONES[repository]


# The clone of each directory that the current command line names.
# ``judge`` empties it, because each line can see another state of git.
_CLONES: dict[str, "_Clone | None"] = {}


def _read_clone(repository: str) -> "_Clone | None":
    """Ask git for the clone of *repository*, as ``_clone`` describes."""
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
    try:
        joined = os.path.join(base or clone.top, os.path.expanduser(path))
        where = os.path.realpath(joined)
    except ValueError:
        # A NUL in the path. git cannot use it, so it is not the hooks.
        return False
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


def _judge_config(args: list[str], repository: str | None, shell: _Shell) -> Decision:
    """Deny a ``git config`` that stops the secret scan of each commit.

    Such a command moves ``core.hooksPath`` away from ``HOOKS_DIR``,
    removes or renames the ``core`` section that holds it, adds an
    include, whose file can set the hooks path after ``core``, opens the
    config in an editor, or defines an alias of a subcommand of
    ``_JUDGED_SUBCOMMANDS``, which hides the options of each later call.
    A hooks path or an include of the global or the system scope is
    allowed, because the setting of the clone wins. Only an option before
    the key names the scope. git reads a later word as a value pattern,
    and writes the setting of the clone. Judge only a clone that holds the
    git hooks, so another repository may set its own hooks.
    """
    words = _config_words(args)
    moves = _moves_core(words)
    if moves is not None and not _CONFIG_OUTER.intersection(words[:moves]):
        return _deny_hooks_path() if _clone(repository) is not None else allow()
    edits = _config_edits(words)
    key = next((i for i, word in enumerate(words) if _guarded_key(word)), None)
    if edits is not None:
        if _CONFIG_OUTER.intersection(words[:edits]) or _clone(repository) is None:
            return allow()
        return deny(
            "git config --edit opens the config of the clone in an editor, which "
            f"can move core.hooksPath. Set one key at a time, as in {HOOKS_SETUP}"
        )
    if key is None or any(word in _CONFIG_READS for word in words[:key]):
        return allow()
    alias = args[key].lower().startswith("alias.")
    removes = any(word in _CONFIG_REMOVES for word in words[:key])
    outer = bool(_CONFIG_OUTER.intersection(words[:key]))
    if (removes and not args[key].lower() == "core.hookspath") or (outer and not alias):
        return allow()
    clone = _clone(repository)
    if clone is None:
        return allow()
    if removes:
        return _deny_hooks_path()
    if alias:
        value = args[key + 1] if key + 1 < len(args) else None
        runs = _aliased_subcommand(value, shell) if value is not None else None
        if runs is None:
            return allow()
        return deny(
            f"A git alias of {runs} hides the options of each later {runs}, such "
            f"as --no-verify, from guard_git. Run git {runs} by its name."
        )
    if args[key].lower() != "core.hookspath":
        if key + 1 >= len(args):
            return allow()
        return deny(
            "An include in the config of the clone can set core.hooksPath after "
            f"[core], where the secret scan runs. Keep it there: {HOOKS_SETUP}"
        )
    # git stops at the key for options, so a value such as ``--global`` is
    # the path it stores.
    value = args[key + 1] if key + 1 < len(args) else None
    if value is None or (not value.startswith("-") and _at_hooks(value, clone)):
        return allow()
    return _deny_hooks_path()


def _config_words(args: list[str]) -> list[str]:
    """Return the words of ``git config`` *args*, each long option in full.

    git takes a unique prefix of a long option, so ``--remove`` is
    ``--remove-section``. A prefix that fits two options, such as
    ``--uns``, git refuses, and it stays as it is. The value of an option
    such as ``--file`` becomes an empty word, so it names no key.
    """
    words: list[str] = []
    takes = False
    for word in args:
        if takes:
            words.append("")
            takes = False
            continue
        full = _config_option(word)
        takes = full in _CONFIG_VALUES and "=" not in word
        words.append(full)
    return words


def _config_option(word: str) -> str:
    """Return the long option of ``git config`` that *word* names, in full.

    Return *word* itself when it is no long option, or when its prefix
    fits no option or more than one.
    """
    if not word.startswith("--") or word == "--" or word.startswith("--no-"):
        return word
    name = word.partition("=")[0]
    if name in _CONFIG_LONG:
        return name
    found = [option for option in _CONFIG_LONG if option.startswith(name)]
    return found[0] if len(found) == 1 else word


def _moves_core(args: list[str]) -> int | None:
    """Return where ``git config`` *args* remove or rename the ``core`` section.

    Return the index of the word that does it, or None when no word does.
    A rename to ``core`` counts too, because the section it renames can
    hold a ``hooksPath`` that comes after the one of ``core``.
    """
    for index, word in enumerate(args):
        if word in _CONFIG_SECTION_MOVES:
            names = args[index + 1 : index + 3 if "rename" in word else index + 2]
            if any(name.lower() == "core" for name in names):
                return index
    return None


def _config_edits(words: list[str]) -> int | None:
    """Return where ``git config`` *words* open the editor, or None.

    ``--edit`` and ``-e`` count among the options before the first other
    word, and ``edit`` counts as the first word. The value of an option
    such as ``--file`` is an empty word.
    """
    for index, word in enumerate(words):
        if word in ("--edit", "-e") or (index == 0 and word == "edit"):
            return index
        if word and not word.startswith("-"):
            return None
    return None


def _guarded_key(word: str) -> bool:
    """Return True when a ``git config`` word names a key that guard_git judges."""
    lowered = word.lower()
    return (
        lowered == "core.hookspath" or lowered.startswith("alias.") or _is_include(word)
    )


def _is_include(word: str) -> bool:
    """Return True when a config key names the file of an include."""
    lowered = word.lower()
    return lowered == "include.path" or (
        lowered.startswith("includeif.") and lowered.endswith(".path")
    )


def _aliased_subcommand(alias: str, shell: _Shell) -> str | None:
    """Return the subcommand of ``_JUDGED_SUBCOMMANDS`` that a git alias runs, or None.

    The hook reads the alias as a command line: the script of a shell
    alias, ``!script``, or git with the words of another alias. It counts
    a subcommand wherever the line runs git, and it counts each command
    that it denies, as ``commit``.
    """
    probe = shell.deeper(
        cwd=None, base=None, env={}, git_settings={}, probe=_JUDGED_SUBCOMMANDS
    )
    # git adds the words of each call after the alias. An alias such as
    # ``!git`` or ``-c x=y`` then runs a subcommand that a call names.
    for words in (
        [],
        ["commit"],
        ["git", "commit"],
        ["git commit"],
        ["-c", "git commit"],
    ):
        if alias.startswith("!"):
            params = _positional([alias[1:], *words])
            inner = replace(probe, env=params)
            verdict = _judge_line(f'{alias[1:]} "$@"', inner)
            if not verdict.blocks:
                verdict = _judge_line(alias[1:], inner)
        else:
            verdict = _judge_line(f"git {alias} {shlex.join(words)}", probe)
        if verdict.blocks:
            found = re.search(r"\0([\w-]+)", verdict.reason)
            return found.group(1) if found else "commit"
    return None


def _settings(options: list[str]) -> dict[str, str | None]:
    """Return each setting of a ``-c`` or ``--config-env`` before the subcommand.

    A name is in lower case. A ``--config-env`` takes the value from the
    environment, which the hook cannot read, so its value is None.
    """
    found: dict[str, str | None] = {}
    for index, option in enumerate(options):
        given = options[index + 1] if index + 1 < len(options) else ""
        if option == "-c":
            name, _, value = given.partition("=")
            found[name.lower()] = value
        elif option.startswith("-c") and option[2:3] != "-":
            name, _, value = option[2:].partition("=")
            found[name.lower()] = value
        elif option == "--config-env" or option.startswith("--config-env="):
            setting = option.partition("=")[2] or given
            found[setting.partition("=")[0].lower()] = None
    return found


def _hooks_path_option(settings: dict[str, str | None]) -> str | None:
    """Return the ``core.hooksPath`` of *settings*, or None when they set none.

    A value from the environment counts as a path elsewhere.
    """
    if "core.hookspath" not in settings:
        return None
    return settings["core.hookspath"] or ""


def _sets_hooks_path(name: str, value: str) -> bool:
    """Return True when an environment variable gives git a ``core.hooksPath``.

    An include counts too, because its file can set the hooks path.
    """
    lowered = value.lower()
    named = "hookspath" in lowered or "include.path" in lowered
    return name.startswith("GIT_CONFIG") and (named or "includeif." in lowered)


def _sets_alias(name: str, value: str) -> bool:
    """Return True when an environment variable gives git an alias."""
    return name.startswith("GIT_CONFIG") and "alias." in value.lower()


def _deny_alias() -> Decision:
    return deny(
        "A git alias that guard_git cannot read hides the git command it runs, "
        "such as a commit with --no-verify. Run the git command by its name."
    )


def _deny_hooks_path() -> Decision:
    return deny(
        "core.hooksPath must point at .githooks, where the secret scan of each "
        f"commit runs. Keep it there: {HOOKS_SETUP}"
    )


def _stops_a_hook(args: list[str], base: str | None) -> bool:
    """Return True when ``chmod`` *args* take the execute bit from a git hook.

    A hook is a file in the ``HOOKS_DIR`` of a checkout that holds the
    secret scan. ``chmod -R`` of such a checkout counts too, and so does
    ``chmod -R`` of a directory above the checkout of *base*. A mode from
    ``--reference`` counts, because the hook cannot read it. A path that
    the hook cannot resolve counts when it names ``HOOKS_DIR``.
    """
    mode = None
    recursive = False
    targets: list[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if word == "--":
            # The first word after ``--``, such as ``-x``, is the mode
            # when no word before it was.
            rest = args[index:]
            if mode is None and rest:
                mode, rest = rest[0], rest[1:]
            targets.extend(rest)
            break
        if word.startswith("--reference"):
            mode = mode if mode is not None else ""
            if "=" not in word:
                index += 1
        elif word.startswith("--"):
            recursive = recursive or word == "--recursive"
        elif _CHMOD_OPTIONS.match(word):
            recursive = recursive or "R" in word
        elif mode is None:
            mode = word
        else:
            targets.append(word)
    if mode is None or not _removes_execute(mode):
        return False
    for target in targets:
        expanded = _expanded(target, base)
        if expanded is None:
            if HOOKS_DIR in target.split("/"):
                return True
            continue
        try:
            path = os.path.realpath(expanded)
        except ValueError:
            # A NUL in the path. It counts when it names the hooks.
            if HOOKS_DIR in target.split("/"):
                return True
            continue
        parts = path.split(os.sep)
        if HOOKS_DIR in parts:
            top = os.sep.join(parts[: parts.index(HOOKS_DIR)]) or os.sep
        elif recursive:
            if _above(path, _guarded_top(base)):
                return True
            top = path
        else:
            continue
        if _holds_hooks(top):
            return True
    return False


def _expanded(word: str, base: str | None) -> str | None:
    """Return the path that *word* names, from *base*, or None when it is unknown.

    The hook expands ``~``, ``$HOME``, and ``$PWD``. A word with another
    variable or a substitution is unknown, and so is a relative path
    with no *base*.
    """
    home = os.path.expanduser("~")
    for name in ("${HOME}", "$HOME"):
        word = word.replace(name, home)
    if "$PWD" in word or "${PWD}" in word:
        if base is None:
            return None
        word = word.replace("${PWD}", base).replace("$PWD", base)
    word = os.path.expanduser(word)
    if "$" in word or "`" in word or (base is None and not os.path.isabs(word)):
        return None
    return os.path.join(base or "", word)


def _guarded_top(base: str | None) -> str | None:
    """Return the nearest directory at or above *base* that holds the git hooks."""
    if base is None:
        return None
    where = os.path.realpath(base)
    while True:
        if _holds_hooks(where):
            return where
        parent = os.path.dirname(where)
        if parent == where:
            return None
        where = parent


def _above(path: str, top: str | None) -> bool:
    """Return True when *path* is *top*, or a directory that holds *top*."""
    if top is None:
        return False
    return top == path or top.startswith(path.rstrip(os.sep) + os.sep)


def _guarded_path(word: str, base: str | None, whole: bool = False) -> bool:
    """Return True when *word* names a file that keeps the secret scan running.

    Such a file is in the ``HOOKS_DIR`` of a checkout that holds the git
    hooks, or ends one of ``_GUARDED_TAILS`` below its top. With *whole*,
    the command acts on each file below the path, so a directory of
    ``_GUARDED_TREES`` counts too. A path that the hook cannot resolve
    counts when it names such a file. The hook reads the path as written
    and as resolved, because a command can act on a link or on its target.
    It also reads each path that a glob such as ``.*`` matches.
    """
    expanded = _expanded(word, base)
    if expanded is None:
        named = os.path.basename(word) in ("pre-commit", "commit-msg")
        return named or _GUARDED_NAMES.search(word) is not None
    try:
        paths = {os.path.normpath(expanded), os.path.realpath(expanded)}
        if any(char in expanded for char in "*?["):
            import glob

            paths.update(os.path.normpath(path) for path in glob.glob(expanded))
    except ValueError:
        # A NUL in a path. The hook cannot resolve it, so it counts.
        return True
    tails = _GUARDED_TAILS + (_GUARDED_TREES if whole else ())
    for path in paths:
        parts = path.split(os.sep)
        if HOOKS_DIR in parts:
            if _holds_hooks(os.sep.join(parts[: parts.index(HOOKS_DIR)]) or os.sep):
                return True
            continue
        if ".git" in parts and parts[-1] in ("config", "config.worktree"):
            # The config of a worktree lives in ``.git/worktrees/NAME/``.
            top = os.sep.join(parts[: parts.index(".git")]) or os.sep
            if _holds_hooks(top):
                return True
        for tail in tails:
            if tuple(parts[-len(tail) :]) == tail:
                top = os.sep.join(parts[: -len(tail)]) or os.sep
                if _holds_hooks(top):
                    return True
    return False


# The commands that write, move, or remove a file: the short options that
# take a value, and the long ones.
_WRITERS = {
    "rm": ("", frozenset()),
    "mv": ("tS", frozenset({"--target-directory", "--suffix"})),
    "cp": ("tS", frozenset({"--target-directory", "--suffix"})),
    "install": ("tSmog", frozenset({"--target-directory", "--suffix", "--mode"})),
    "ln": ("tS", frozenset({"--target-directory", "--suffix"})),
    "truncate": ("sr", frozenset({"--size", "--reference"})),
    "tee": ("", frozenset()),
    "sed": ("efl", frozenset({"--expression", "--file", "--line-length"})),
    "unlink": ("", frozenset()),
    "shred": ("ns", frozenset({"--iterations", "--size"})),
    "rsync": ("e", frozenset({"--rsh", "--exclude", "--include", "--filter"})),
    "patch": ("pFioBrsDdVzY", frozenset({"--input", "--output", "--directory"})),
}


def _written(program: str, args: list[str], base: str | None) -> list[str]:
    """Return each word of *args* that names a guarded file that *program* changes.

    rm, unlink, shred, truncate, and tee change each operand, and mv each
    operand and its target. ln changes each operand, because a link to a
    hook lets a later write reach it. cp and install change their target.
    ``sed -i`` changes each file after its script. ``dd`` changes the
    file of ``of=``.
    """
    if program == "dd":
        targets = [word[3:] for word in args if word.startswith("of=")]
        return [word for word in targets if _guarded_path(word, base)]
    if program not in _WRITERS:
        return []
    values, long_values = _WRITERS[program]
    optional = "i" if program == "sed" else ""
    operands, options = _parse(args, values, optional, long_values)
    names = {name for name, _ in options}
    directory = [
        value for name, value in options if name in ("-t", "--target-directory")
    ]
    whole = program == "mv" or bool(
        names & {"-r", "-R", "-a", "--recursive", "--archive"}
    )
    if program in ("rm", "mv", "truncate", "tee", "unlink", "shred"):
        targets = operands + directory
    elif program == "patch":
        targets = operands[:1] + [v for n, v in options if n in ("-o", "--output")]
    elif program == "sed":
        in_place = "-i" in names or any(n.startswith("--in-place") for n in names)
        scripted = names & {"-e", "-f", "--expression", "--file"}
        targets = (operands if scripted else operands[1:]) if in_place else []
    elif program == "ln":
        named = [os.path.basename(operands[0])] if len(operands) == 1 else []
        targets = operands + directory + named
    elif directory:
        targets = directory
    else:
        targets = operands[-1:] if len(operands) > 1 else []
    return [word for word in targets if _guarded_path(word, base, whole)]


def _deny_write(program: str, word: str) -> Decision:
    return deny(
        f"{program} changes {word}, which keeps the secret scan of each commit "
        "running: a git hook, secret_scan.py, or the git config. Leave it as it is."
    )


def _judge_redirections(segment: str, shell: _Shell) -> Decision:
    """Deny an output redirection to a file that keeps the secret scan running.

    A ``>`` inside quotes is text, such as in a commit message, so the hook
    drops it first. A quoted target still counts.
    """
    unquoted = _QUOTED.sub(lambda found: found.group().replace(">", " "), segment)
    for target in _OUTPUT_TARGET.findall(unquoted):
        try:
            words = shlex.split(target)
        except ValueError:
            words = [target]
        word = words[0] if words else target
        if word.startswith(("&", "(")) or word in ("/dev/null", "-") or word.isdigit():
            continue
        if _guarded_path(word, shell.base):
            return _deny_write("A redirection", word)
    return allow()


def _removes_execute(mode: str) -> bool:
    """Return True when a ``chmod`` mode can leave the owner without execute.

    An octal mode counts when it lacks the execute bit of the owner. A
    symbolic mode counts when its clauses for the owner end without
    execute. A mode that the hook cannot read counts.
    """
    if re.fullmatch(r"[0-7]{1,4}", mode):
        return not int(mode, 8) & 0o100
    executes = True
    for clause in mode.split(","):
        found = re.fullmatch(r"([ugoa]*)((?:[-+=](?:[ugo]|[rwxXst]*))+)", clause)
        if found is None:
            return True
        who, actions = found.groups()
        if who and not set(who) & set("ua"):
            continue
        for operator, permissions in re.findall(r"([-+=])([ugo]|[rwxXst]*)", actions):
            given = bool(set(permissions) & set("xX"))
            if permissions in ("u", "g", "o"):
                # A copy of other bits can hold execute or not.
                executes = executes and operator == "+"
            elif operator == "+":
                executes = executes or given
            elif operator == "-":
                executes = executes and not given
            else:
                executes = given
    return not executes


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


def _repository(options: list[str], shell: _Shell) -> str | None:
    """Return the checkout git works on: the directory, moved by each ``-C``.

    A work tree of ``--work-tree`` or ``GIT_WORK_TREE`` is the checkout.
    Without one, a git directory named ``.git`` of ``--git-dir`` or
    ``GIT_DIR`` has its checkout around it. Another git directory has no
    checkout that the hook can find, so its commit stays with the git
    hooks and the push scan.
    """
    if shell.cwd is None:
        return None
    where = shell.cwd
    found = {"--work-tree": shell.env.get("GIT_WORK_TREE")}
    found["--git-dir"] = shell.env.get("GIT_DIR")
    for index, option in enumerate(options):
        name, equals, value = option.partition("=")
        if option == "-C" and index + 1 < len(options):
            where = os.path.join(where, options[index + 1])
        elif name in found:
            given = value if equals else "".join(options[index + 1 : index + 2])
            found[name] = os.path.join(where, given)
    if found["--work-tree"]:
        return os.path.join(where, found["--work-tree"])
    git_dir = found["--git-dir"]
    if git_dir and os.path.basename(os.path.normpath(git_dir)) == ".git":
        return os.path.dirname(os.path.normpath(os.path.join(where, git_dir)))
    return where


def _judge_checkout(args: list[str], subcommand: str = "checkout") -> Decision:
    """Deny a checkout or a switch that discards uncommitted work.

    Such a command names a path, as with ``--`` or ``.``, forces a branch
    over the changes, or names a commit and then a path.
    """
    forced = any(
        _FORCE_SHORT.match(word)
        or _names_long(word, "--force", 4)
        or _names_long(word, "--discard-changes", 4)
        for word in args
    )
    if subcommand == "switch":
        if forced:
            return deny(
                "git switch --discard-changes discards uncommitted work. "
                "Use git stash to keep it, or commit first."
            )
        return allow()
    operands = [word for word in args if not word.startswith("-")]
    makes = any(word in ("-b", "-B", "--orphan", "-t", "--track") for word in args)
    if "--" in args or "." in args or forced or (len(operands) > 1 and not makes):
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


def _judge_git_scripts(subcommand: str, args: list[str], shell: _Shell) -> Decision:
    """Judge the shell command of ``git rebase --exec`` or ``git submodule foreach``."""
    if subcommand == "submodule":
        options = ("--recursive", "-q", "--quiet")
        args = [word for word in args if word not in options]
        rest = args[1:] if args[:1] == ["foreach"] else []
        scripts = [" ".join(rest)] if rest else []
    else:
        _, options = _parse(args, values="xsXo", long_values=frozenset({"--exec"}))
        scripts = [value for name, value in options if name in ("-x", "--exec")]
    worst = allow()
    for script in scripts:
        worst = _stricter(worst, _judge_line(script, shell.deeper()))
    return worst


def _judge_plumbing(
    subcommand: str, args: list[str], repository: str | None
) -> Decision:
    """Deny ``git commit-tree`` and a ``git update-ref`` that moves a branch.

    commit-tree makes a commit that no git hook scans, and update-ref
    puts it on a branch. A protected branch is denied in any repository.
    The rest is judged only in a clone that holds the git hooks.
    """
    operands, options = _parse(args, values="m")
    names = {name for name, _ in options}
    if subcommand == "update-ref":
        if "-d" in names or "--delete" in names:
            return allow()
        ref = operands[0] if operands else ""
        if ref in _PROTECTED_REFS:
            return deny(
                f"git update-ref moves {ref} with no push. Push a branch and open a PR."
            )
        if (
            "--stdin" not in names
            and ref != "HEAD"
            and not ref.startswith("refs/heads/")
        ):
            return allow()
    if _clone(repository) is None:
        return allow()
    return deny(
        f"git {subcommand} makes or moves a commit that the git hooks of .githooks "
        "do not scan for a secret. Commit with git commit."
    )


def _judge_index_mode(
    subcommand: str, args: list[str], repository: str | None
) -> Decision:
    """Deny ``git update-index`` or ``git add`` that takes the execute bit from a hook.

    A checkout of that index then writes the hook without the bit, and
    git skips it.
    """
    operands, options = _parse(args, long_values=frozenset({"--chmod", "--cacheinfo"}))
    entries = {"--cacheinfo", "--index-info", "--remove", "--force-remove"}
    if subcommand == "update-index" and entries.intersection(n for n, _ in options):
        # Such an entry puts other content or no hook in the index.
        if any(HOOKS_DIR in word for word in args):
            return deny(
                "git update-index writes the entry of a git hook of .githooks in "
                "the index. Change the hook in the work tree and commit it."
            )
    if not any(name == "--chmod" and value.startswith("-") for name, value in options):
        return allow()
    top = _guarded_top(repository)
    for path in operands:
        expanded = _expanded(path, repository)
        if expanded is None:
            continue
        real = os.path.realpath(expanded)
        parts = real.split(os.sep)
        inside = HOOKS_DIR in parts and _holds_hooks(
            os.sep.join(parts[: parts.index(HOOKS_DIR)])
        )
        # A pathspec of a directory above the hooks, such as ``.``, holds them.
        if inside or (top is not None and _above(real, os.path.join(top, HOOKS_DIR))):
            return deny(
                f"git {subcommand} --chmod=-x takes the execute bit from a git hook "
                "of .githooks in the index. Keep the hooks executable."
            )
    return allow()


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
        "--attr-source",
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
    - ``git commit`` or ``git tag`` with ``-F -`` or ``-F-`` and no editor, ``gh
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
        # A short option can hold its value in the same word: ``-F-``.
        if word[2:] == "-" and word[:2] in options:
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
        if end.group().endswith("\r") and command[end.end() :].strip():
            # bash ends a body only at the delimiter alone, so a line with
            # a carriage return goes on, and so does the body.
            return -1
        start = re.compile(rf"^{tabs}{delimiter}", re.MULTILINE)
        if start.search(command, index, end.start()) is not None:
            return -1
        bodies.append((index, end.start()))
        index = min(end.end() + 1, len(command))
    return index


def _plain_segments(command: str) -> list[tuple[str, str]]:
    """Return each segment of *command* with the separator before it.

    This split reads each separator, also one inside quotes.
    """
    parts = _SEGMENT.split(command)
    segments = [(parts[0].strip(), "")]
    segments += [(parts[i + 1].strip(), parts[i]) for i in range(1, len(parts) - 1, 2)]
    return segments


def _quoted_segments(command: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Return each segment of *command* outside quotes, and each substitution.

    The split reads each line apart, because the hook can keep the body
    of a heredoc, which the shell does not read for quotes. A quote that
    a line leaves open closes at its end. A substitution is the script
    of ``$(...)``, of backquotes, or of ``<(...)`` and ``>(...)``.
    """
    segments: list[tuple[str, str]] = []
    inner: list[str] = []
    for number, line in enumerate(command.split("\n")):
        found, scripts = _split_quoted(line)
        if number:
            found[0] = (found[0][0], "\n")
        segments += found
        inner += scripts
    return segments, inner


def _split_quoted(line: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Split one line at each separator outside quotes and substitutions."""
    segments: list[tuple[str, str]] = []
    inner: list[str] = []
    start, before, quote = 0, "", ""
    boundary, dollar = True, False
    index = 0
    while index < len(line):
        char = line[index]
        if quote == "'":
            quote = "" if char == "'" else quote
            index += 1
            continue
        if char == "\\":
            index += 2
            boundary = dollar = False
            continue
        if quote == "$'":
            quote = "" if char == "'" else quote
            index += 1
            continue
        opens = line.startswith(("$(", "<(", ">("), index) or char == "`"
        if opens and (quote == "" or char in "$`"):
            script, index = _substitution(line, index)
            inner.append(script)
            boundary = dollar = False
            continue
        if quote == '"':
            quote = "" if char == '"' else quote
            index += 1
            continue
        if char in "'\"":
            quote = "$'" if dollar and char == "'" else char
        elif char == "#" and boundary:
            break
        else:
            separator = next((s for s in _SEPARATORS if line.startswith(s, index)), "")
            redirect = separator == "&" and (
                line[index - 1 : index] in (">", "<")
                or line[index + 1 : index + 2] == ">"
            )
            if separator and not redirect:
                segments.append((line[start:index].strip(), before))
                before = separator
                index += len(separator)
                start = index
                boundary, dollar = True, False
                continue
        boundary = char in _WORD_BREAKS
        # In ``$$'`` the second ``$`` ends a word, so its quote is plain.
        dollar = char == "$" and not dollar
        index += 1
    segments.append((line[start:].strip(), before))
    return segments, inner


def _substitution(line: str, index: int) -> tuple[str, int]:
    """Return the script of the substitution that opens at *index*, and its end.

    A substitution that the line leaves open runs to the end of the line.
    """
    if line[index] == "`":
        end = index + 1
        while end < len(line) and line[end] != "`":
            end += 2 if line[end] == "\\" else 1
        return line[index + 1 : end], end + 1
    depth, quote = 1, ""
    end = index + 2
    while end < len(line):
        char = line[end]
        if quote:
            if char == "\\" and quote == '"':
                end += 1
            elif char == quote:
                quote = ""
        elif char == "\\":
            end += 1
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return line[index + 2 : end], end + 1
        end += 1
    return line[index + 2 :], len(line)


def _tokens(segment: str) -> list[str]:
    """Return the words of *segment*, as the shell splits them.

    A quote of ANSI C, ``$'...'``, becomes the text it stands for, and a
    quote of the locale, ``$"..."``, a plain double quote.
    """
    segment = _without_comment(segment)
    if "$'" in segment or '$"' in segment:
        segment = _ANSI_QUOTE.sub(lambda found: shlex.quote(_ansi(found[1])), segment)
        segment = _LOCALE_QUOTE.sub('"', segment)
    try:
        return shlex.split(segment)
    except ValueError:
        # An unbalanced quote. Judge the words as they stand.
        return segment.split()


def _ansi(text: str) -> str:
    """Return the text of a quote of ANSI C, with each escape read."""
    try:
        return text.encode("latin-1", "backslashreplace").decode("unicode_escape")
    except (UnicodeDecodeError, ValueError):
        return text


def _without_comment(segment: str) -> str:
    """Return *segment* without the comment that the shell drops.

    A ``#`` starts a comment only at the start of a word, outside quotes
    and not after a backslash. In ``a#b``, ``$#``, or ``$(x)#b`` it is part
    of a word. shlex starts a comment at each ``#``, so it cannot do this.
    Inside ``$'...'`` a backslash escapes the next character, so ``$'\\''``
    is one word that holds a quote. A command substitution is part of a
    word, with its own quotes.
    """
    if "#" not in segment:
        return segment
    quote = ""
    escaped = False
    boundary = True
    dollar = False
    index = 0
    while index < len(segment):
        char = segment[index]
        literal = escaped or bool(quote)
        if escaped:
            escaped = False
        elif quote in ("", '"') and segment.startswith(("$(", "`"), index):
            _, index = _substitution(segment, index)
            boundary = dollar = False
            continue
        elif quote:
            if char == "\\" and quote in ('"', "$'"):
                escaped = True
            elif char == quote[-1]:
                quote = ""
        elif char == "\\":
            escaped = True
        elif char in "'\"":
            quote = "$'" if dollar and char == "'" else char
        elif char == "#" and boundary:
            return segment[:index]
        boundary = not literal and not quote and char in _WORD_BREAKS
        dollar = not literal and char == "$" and not dollar
        index += 1
    return segment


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

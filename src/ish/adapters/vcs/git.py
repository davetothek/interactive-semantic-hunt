"""Ask git which files it ignores, and which repository a tree belongs to.

Indexing what a repository deliberately ignores fills the index with
build output and vendored code. Git already knows the answer, including
every nested ``.gitignore`` and the user's global excludes, so ask it
rather than reimplementing the rules.

Git also knows which checkouts are one repository. Every worktree
reports the same common directory, which is what lets two checkouts of
one project share the work of embedding.
"""

import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from ish import programs

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10

# A repository config can name a program, and a tree brings its config
# along. These settings keep git from starting one for the commands
# below. git asks the program of core.fsmonitor what changed. A partial
# clone fetches an object that is absent, and a fetch starts programs of
# the config, such as the ssh command or the credential helper.
# GIT_NO_LAZY_FETCH stops each such fetch.
#
# A git before 2.45 can lack that variable, so the fetch it starts must
# reach no program. It first gets a bundle, and no rule on protocols holds
# for that, so the address of the bundle is empty. Then it needs a protocol
# that is allowed. A config can give a program to each protocol whose name
# it knows, also to the empty name. So the one allowed name is random.
_OPTIONS = ("-c", "core.fsmonitor=false", "-c", "fetch.bundleURI=")
_ENVIRONMENT = {
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_ALLOW_PROTOCOL": os.urandom(16).hex(),
}

# The checkouts whose failed listing this process reported. A search
# builds one filter for each index it refreshes, and several indexes can
# belong to one checkout.
_reported: set[Path] = set()


class _Failed(Exception):
    """git started and gave no answer. The text says why."""


def _ask(root: Path, *arguments: str) -> str | None:
    """Return what git prints for *arguments* in *root*, or None when it fails."""
    try:
        return _run(root, *arguments)
    except _Failed as exc:
        log.debug("git %s failed: %s", arguments[0], exc)
        return None


def _run(root: Path, *arguments: str, text: str | None = None) -> str | None:
    """Return what git prints for *arguments* in *root*, or None without git.

    git reads *text* from its standard input. A name is bytes to git, and
    one that is not UTF-8 is still an answer. So read each name as Python
    reads it from the disk, which fails for none and gives the same path.
    Raise ``_Failed`` when git starts and gives no answer. Every question
    about a tree goes through here, so no program that the config of the
    repository names starts.
    """
    try:
        result = programs.run(
            ["git", *_OPTIONS, "-C", str(root), *arguments],
            capture_output=True,
            encoding=sys.getfilesystemencoding(),
            errors="surrogateescape",
            timeout=TIMEOUT_SECONDS,
            check=False,
            input=text,
            env={**os.environ, **_ENVIRONMENT},
        )
    except OSError as exc:
        log.debug("git is unavailable: %s", exc)
        return None
    except subprocess.SubprocessError as exc:
        raise _Failed(str(exc)) from exc
    if result.returncode != 0:
        raise _Failed(result.stderr.strip())
    return result.stdout


@dataclass(frozen=True, slots=True)
class Repository:
    """Name the repository a tree belongs to, and the checkout it is in.

    Every worktree of one repository reports the same ``common_dir``,
    where the objects live. Each reports its own ``checkout``, the top
    of the working tree it belongs to.
    """

    common_dir: Path
    checkout: Path


def repository_of(root: Path) -> Repository | None:
    """Return the repository *root* belongs to, or None.

    None means the path is in no repository, or git cannot run. A
    caller then treats the tree as a repository of its own.
    """
    printed = _ask(root, "rev-parse", "--git-common-dir", "--show-toplevel")
    if printed is None:
        return None
    lines = printed.splitlines()
    if len(lines) < 2:
        return None
    # The main checkout reports its common directory as a relative
    # path, so resolve it against the directory git was asked in.
    common = Path(lines[0])
    if not common.is_absolute():
        common = root / common
    return Repository(common_dir=common.resolve(), checkout=Path(lines[1]).resolve())


def _require_rules(checkout: Path, entries: list[str]) -> None:
    """Raise ``_Failed`` when git lists *entries* without a rule it lacks.

    git reads a ``.gitignore`` that is not checked out from its objects. A
    partial clone can lack the object. One git then fails, and another one
    applies no rule of it and reports no error. The tag ``S`` marks such a
    ``.gitignore``. The tag ``?`` marks a new file that no rule ignores, and
    without one the listing holds no file that the rule ignores.
    """
    names = [
        entry[2:]
        for entry in entries
        if entry.startswith("S ")
        and entry[2:].rpartition("/")[2] == ".gitignore"
        and (checkout / entry[2:]).parent.is_dir()
    ]
    if not names or not any(entry.startswith("? ") for entry in entries):
        return
    asked = "".join(f":0:{name}\n" for name in names)
    answer = _run(checkout, "cat-file", "--batch-check", text=asked)
    # git reads one name a line, so it cannot answer for a name of two lines.
    if not answer or " missing\n" in answer or asked.count("\n") > len(names):
        raise _Failed("it lacks the rules of a '.gitignore' that is not checked out")


def _report(checkout: Path, failure: _Failed) -> None:
    """Warn once that the files git ignores in *checkout* join the index.

    The index of git can be damaged, or the listing can take too long. A
    partial clone can lack a blob of ignore rules, and the listing fetches
    nothing. The language of git differs, so do not read its text to tell
    one from another. The advice is true for each.
    """
    log.debug("git ls-files failed in %s: %s", checkout, failure)
    if checkout in _reported:
        return
    _reported.add(checkout)
    reason = str(failure).splitlines()[-1:] or ["no reason given"]
    log.warning(
        "git cannot list the files of %s: %s. ish now also indexes the files "
        "that git ignores there. If you trust this repository, run "
        "'git status' in it. It shows what is wrong, and it fetches what a "
        "partial clone lacks. Or name the paths to leave out in 'exclude'.",
        checkout,
        reason[0],
    )


class GitVisibleFiles:
    """Report whether git would show a file.

    Run one command per repository and cache the answer, so the question
    stays cheap enough for the scan to ask about every candidate.
    """

    def __init__(self, root: Path, checkout: Path | None = None) -> None:
        """Filter the files under *root*.

        *checkout* is the top of the working tree, when the caller has
        already asked git for it. Without it, the filter asks.
        """
        self._root = root
        self._visible: set[Path] | None = None
        # The folders that hold a visible file, at any depth, as path texts.
        self._folders: set[str] = set()
        self._repo: Path | None = checkout
        self._inside: str | None = None
        self._asked = False

    def ignores(self, path: Path) -> bool:
        """Return True when git would not show *path*."""
        visible = self._load()
        if visible is None:
            # Not a repository, or git is unavailable. Ignore nothing.
            return False
        if self._inside is not None and not os.path.normcase(str(path)).startswith(
            self._inside
        ):
            # Outside the repository, so git has no opinion.
            return False
        return path not in visible

    def empty(self, directory: Path) -> bool:
        """Return True when git shows no file below *directory*.

        Say False for a folder outside the repository, and for every
        folder when git gives no answer, as ``ignores`` does for a file.
        """
        if self._load() is None:
            return False
        text = os.path.normcase(str(directory))
        if self._inside is not None and not (text + os.sep).startswith(self._inside):
            return False
        return text not in self._folders

    def _load(self) -> set[Path] | None:
        """Read the visible file set once.

        Ask git one time. Outside a repository, or when git cannot run,
        the answer is None, and the filter keeps that answer too. The
        scan asks about every file, so an answer that is not kept costs
        one process per file.
        """
        if self._asked:
            return self._visible
        self._asked = True

        if self._repo is None:
            top = _ask(self._root, "rev-parse", "--show-toplevel")
            if top is None:
                return None
            self._repo = Path(top.strip()).resolve()
        # A path sits inside the repository when its text begins with
        # the repository's text and a separator. The scan asks about
        # every file, and the text answers without building a path per
        # level above the file.
        self._inside = os.path.normcase(str(self._repo)) + os.sep

        # Tracked files plus untracked files that no ignore rule covers.
        # --full-name reports every path from the repository root, so a
        # scan of a subdirectory still resolves against the same base.
        # The rules above a subdirectory apply in it, so name them too.
        above = [
            (directory / ".gitignore").relative_to(self._repo).as_posix()
            for directory in self._root.resolve().parents
            if directory.is_relative_to(self._repo)
        ]
        try:
            listing = _run(
                self._root,
                "ls-files",
                "-t",
                "--cached",
                "--others",
                "--exclude-standard",
                "--full-name",
                "-z",
                "--",
                ".",
                *(f":(top,literal){name}" for name in above),
            )
            if listing is None:
                return None
            entries = listing.split("\0")[:-1]
            _require_rules(self._repo, entries)
        except _Failed as exc:
            _report(self._repo, exc)
            return None

        # Each entry is a tag of one letter, a space, and the name.
        self._visible = {(self._repo / entry[2:]).resolve() for entry in entries}
        self._folders = self._folders_of(self._visible)
        log.debug("git reports %d visible files in %s", len(self._visible), self._repo)
        return self._visible

    @staticmethod
    def _folders_of(visible: set[Path]) -> set[str]:
        """Return every folder above a visible file, as a path text.

        Write each as ``ignores`` compares a path, so a file that is
        visible always has its folders in the set.
        """
        folders: set[str] = set()
        for path in visible:
            folder = os.path.dirname(os.path.normcase(str(path)))
            while folder not in folders:
                folders.add(folder)
                above = os.path.dirname(folder)
                if above == folder:
                    break
                folder = above
        return folders

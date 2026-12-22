"""Cut a release of the VS Code extension: set the version, prove it, commit, and tag.

    poe release-vscode          # the version its changelog asks for
    poe release-vscode 0.2.0    # release exactly this version

The extension in ``contrib/vscode`` has a version and a changelog of its
own, and ships apart from the package. Naming the version its
``package.json`` already declares tags that version rather than raising
it, because a release prepared and never tagged is a release still owed.

Leave the tag unpushed. Pushing ``vscode-vX.Y.Z`` is the decision to
publish, and ``publish-vscode.yml`` takes over from there.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from release import (
    SEMVER,
    UNRELEASED,
    ReleaseError,
    git,
    is_after,
    next_version,
    promote,
    section,
    today,
)

EXTENSION = Path("contrib/vscode")
MANIFEST = EXTENSION / "package.json"
LOCK = EXTENSION / "package-lock.json"
CHANGELOG = EXTENSION / "CHANGELOG.md"

# The tag of a release of the extension, apart from the vX.Y.Z of the package.
TAG_PREFIX = "vscode-v"

# The version of the extension in its manifest: a key of the top object.
VERSION_LINE = re.compile(r'(?m)^  "version": "(.*)",$')


def read_version(text: str) -> str:
    """Return the version the manifest of the extension declares."""
    try:
        declared = json.loads(text)
    except ValueError as exc:
        raise ReleaseError(f"{MANIFEST} is not JSON: {exc}") from exc
    version = declared.get("version") if isinstance(declared, dict) else None
    if not isinstance(version, str):
        raise ReleaseError(f"{MANIFEST} declares no version")
    return version


def npm(*arguments: str) -> None:
    """Run one npm command in the directory of the extension, showing what it says."""
    try:
        done = subprocess.run(("npm", *arguments), cwd=EXTENSION, check=False)
    except OSError as exc:
        raise ReleaseError(f"cannot run npm: {exc}") from exc
    if done.returncode != 0:
        raise ReleaseError(
            f"npm {' '.join(arguments)} failed, so nothing was committed"
        )


def set_manifest_version(text: str, version: str) -> str:
    """Return the manifest *text* with its version replaced, and no other change.

    Replace the one line. ``npm version`` writes the whole file again in
    its own layout, which moves lines that a person laid out.
    """
    new_text, count = VERSION_LINE.subn(f'  "version": "{version}",', text, count=1)
    if count != 1:
        raise ReleaseError(f"{MANIFEST} declares no version")
    return new_text


def set_lock_version(text: str, version: str) -> str:
    """Return the lock file *text* with the version of the extension replaced.

    npm writes a lock file as plain JSON with an indent of two, so reading
    it and writing it back changes nothing but the version.
    """
    try:
        lock = json.loads(text)
        lock["version"] = version
        lock["packages"][""]["version"] = version
    except (ValueError, KeyError, TypeError) as exc:
        raise ReleaseError(f"{LOCK} does not name the extension: {exc}") from exc
    return json.dumps(lock, indent=2, ensure_ascii=False) + "\n"


def set_version(version: str) -> None:
    """Write *version* to the manifest and to the lock file."""
    manifest = set_manifest_version(MANIFEST.read_text(encoding="utf-8"), version)
    lock = set_lock_version(LOCK.read_text(encoding="utf-8"), version)
    MANIFEST.write_text(manifest, encoding="utf-8")
    LOCK.write_text(lock, encoding="utf-8")


def check() -> None:
    """Install what the lock file names, then compile and test the extension."""
    npm("ci")
    npm("run", "check")


def cut(asked: str | None) -> str:
    """Set the version, prove it, commit it, and tag it. Return the version."""
    if git("status", "--porcelain"):
        raise ReleaseError("the working tree has changes; commit or stash them first")
    if not MANIFEST.exists():
        raise ReleaseError(f"{MANIFEST} is missing; run this at the top of the tree")

    current = read_version(MANIFEST.read_text(encoding="utf-8"))
    if not CHANGELOG.exists():
        raise ReleaseError(f"{CHANGELOG} is missing, so this release says nothing")
    notes = CHANGELOG.read_text(encoding="utf-8")
    version = (
        asked.removeprefix(TAG_PREFIX).removeprefix("v")
        if asked
        else next_version(current, notes)
    )
    if not SEMVER.match(version):
        raise ReleaseError(f"{version!r} is not a plain X.Y.Z")
    tag = f"{TAG_PREFIX}{version}"
    if git("tag", "--list", tag):
        raise ReleaseError(f"{tag} exists already")

    # A version already declared is a release that was prepared and never
    # tagged. Prove it and tag it: there is nothing left to write.
    bumping = version != current
    if bumping and not is_after(version, current):
        raise ReleaseError(f"{version} does not come after the declared {current}")

    promoted: str | None = None
    if bumping:
        print(f"Releasing the extension {current} -> {version}\n")
        try:
            promoted = promote(notes, version, today())
        except ReleaseError as exc:
            raise ReleaseError(f"{CHANGELOG}: {exc}") from exc
    elif not section(notes, f"## {version}"):
        raise ReleaseError(f"{CHANGELOG} has no entry for {version}")
    else:
        print(f"{version} is declared already, so proving it and tagging it\n")

    try:
        if promoted is not None:
            CHANGELOG.write_text(promoted, encoding="utf-8")
            set_version(version)
        check()
    except ReleaseError:
        # Put back only what this script just wrote. The tree was clean
        # above, so there is nothing else here to lose.
        git("checkout", "--", str(MANIFEST), str(LOCK), str(CHANGELOG))
        raise

    # A version already declared leaves nothing to commit.
    if git("status", "--porcelain"):
        git("commit", "-am", f"Release the VS Code extension {version}")
    git("tag", tag)
    return version


def main(argv: list[str] | None = None) -> int:
    """Cut a release of the extension. Return an exit code."""
    parser = argparse.ArgumentParser(
        prog="poe release-vscode",
        description="Set the version of the VS Code extension, prove it, "
        "commit, and tag.",
    )
    parser.add_argument(
        "version",
        nargs="?",
        help="Version to release. Omit it to take the one the changelog asks for.",
    )
    parser.add_argument(
        "--next",
        action="store_true",
        help="Print the version the changelog asks for and stop. Print "
        "nothing when the changelog holds no entry under Unreleased, which "
        "means the extension owes no release.",
    )
    arguments = parser.parse_args(argv)

    if arguments.next:
        try:
            notes = CHANGELOG.read_text(encoding="utf-8")
            if section(notes, UNRELEASED):
                current = read_version(MANIFEST.read_text(encoding="utf-8"))
                print(next_version(current, notes))
        except (OSError, ReleaseError) as exc:
            print(f"release-vscode: {exc}", file=sys.stderr)
            return 1
        return 0

    try:
        version = cut(arguments.version)
    except ReleaseError as exc:
        print(f"release-vscode: {exc}", file=sys.stderr)
        return 1

    branch = git("branch", "--show-current")
    print(f"\nTagged {TAG_PREFIX}{version}. Publish it with:\n")
    print(f"    git push origin {branch} {TAG_PREFIX}{version}\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

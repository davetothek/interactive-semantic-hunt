"""Scan all that this clone reaches for a secret or a private word.

    poe scan-all             # HEAD, refs/remotes/origin/*, refs/tags/*
    poe scan-all --github    # and the text of the repository on GitHub

The scans of ``secret_scan`` read what a commit adds. This one reads
each object that ``HEAD``, ``refs/remotes/origin/*``, and
``refs/tags/*`` reach, once: the name and the content of each blob, the
names of each tree, the message and the identity of each commit and
tag, and the short name of each tag, each branch of ``origin``, and the
current branch. A clone can hold old objects that no ref reaches, so the
walk uses ``git rev-list --objects`` and not ``--batch-all-objects``.

The tree of ``HEAD`` meets the secret patterns and the private list,
except the files under ``FIXTURES``, which hold test data that looks like
a secret and meet the private list alone. Each older object meets the
private list alone, because the fixtures of old versions hold strings
that look like a secret. An identity and the name of a ref meet the
private list alone. A blob is read whole. A blob with a NUL byte in its
first bytes meets the private list alone, as bytes decoded with
replacement and again with each NUL removed, so a word of UTF-16 text
counts. A blob larger than ``MAX_BLOB`` is not read, and the exit code is 2.

With ``--github`` the scan also reads the title and the body of each
issue, pull request, comment, and release of the repository of
``origin``, through ``gh api``. That part needs the network, so it is not
the default.

A finding names the object, as a short id and a path when the path is
plain, and the kind of match. It never names the matched text.

The exit code is 0 for a clean scan, 1 for a finding, and 2 when the
private list is not in use, a blob is not read, or a step could not run.
The caller asked for this scan, so silence must not read as a pass.

Standard library only, and compatible with Python 3.11.
"""

import argparse
import json
import re
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import secret_scan  # noqa: E402
from secret_scan import Check  # noqa: E402

# The most bytes of one blob that the scan holds in memory. A larger blob
# is not read. The scan says so and exits with 2, never with 0.
MAX_BLOB = 1_073_741_824

# A blob with a NUL byte in its first bytes is binary. It meets the private
# list alone, as bytes decoded with replacement and again with each NUL
# removed, which finds a word of UTF-16 text.
BINARY_HEAD = 8_000

# The folders whose files hold strings that look like a secret on purpose,
# as test data. They meet the private list alone.
FIXTURES = ("tests/",)

# The length of a short object id in a finding.
SHORT = 10

# The endpoints of the repository that hold text, and the name of each
# kind in a finding. ``issues`` holds the pull requests too.
GITHUB_TEXT = {
    "issue": "issues?state=all&per_page=100",
    "comment": "issues/comments?per_page=100",
    "review comment": "pulls/comments?per_page=100",
    "commit comment": "comments?per_page=100",
    "release": "releases?per_page=100",
}

# The fields of an item that hold text a person wrote.
GITHUB_FIELDS = ("title", "body", "name", "tag_name")

# An address of a GitHub remote, as a URL or as an scp-like address.
_REMOTE = re.compile(
    r"^(?:[\w.+-]+://)?(?:[^@/]+@)?([^/:]+)[:/]([^/]+)/([^/]+?)(?:\.git)?/?$"
)


def kinds(text: str, patterns: dict[str, Check]) -> list[str]:
    """Return the kind of each pattern that *text* matches."""
    folded = secret_scan.fold(text)
    return [
        kind
        for kind, check in patterns.items()
        if check.start(text, folded) is not None
    ]


class Report:
    """The findings of one scan, written as they come."""

    def __init__(self) -> None:
        self.count = 0
        self.unread = 0

    def add(self, label: str, kind: str) -> None:
        """Write one finding. *label* and *kind* hold no matched text."""
        self.count += 1
        sys.stdout.write(f"scan-all: {secret_scan.printable(label)}: {kind}\n")


def git_lines(args: list[str]) -> list[str]:
    """Return the lines git prints, or raise OSError when git fails."""
    done = subprocess.run(["git", *args], capture_output=True, check=False)
    if done.returncode != 0:
        why = done.stderr.decode("utf-8", "replace").strip()
        raise OSError(f"git {args[0]} failed: {why}")
    return done.stdout.decode("utf-8", "replace").splitlines()


def tree_names(raw: bytes, width: int) -> Iterator[tuple[str, str]]:
    """Yield ``(child id, name)`` for each entry of a tree object.

    An entry is the mode, a space, the name, a NUL, and the raw id of
    *width* bytes.
    """
    at = 0
    while at < len(raw):
        space = raw.index(b" ", at)
        nul = raw.index(b"\0", space)
        child = raw[nul + 1 : nul + 1 + width].hex()
        yield child, raw[space + 1 : nul].decode("utf-8", "replace")
        at = nul + 1 + width


def objects(refs: list[str]) -> Iterator[tuple[str, str, bytes | None]]:
    """Yield ``(id, type, data)`` for each object that *refs* reach.

    *data* is None for a blob larger than ``MAX_BLOB``, which is skipped.
    Raise OSError when git cannot list the objects.
    """
    listed = git_lines(["rev-list", "--objects", *refs])
    ids = list(dict.fromkeys(line.split(" ", 1)[0] for line in listed))
    process = subprocess.Popen(
        ["git", "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        bufsize=1 << 20,
    )
    assert process.stdin is not None and process.stdout is not None

    def feed() -> None:
        try:
            process.stdin.write(("\n".join(ids) + "\n").encode())  # type: ignore[union-attr]
            process.stdin.close()  # type: ignore[union-attr]
        except OSError:
            pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    try:
        while header := process.stdout.readline():
            fields = header.split()
            if len(fields) != 3:
                continue
            oid, kind, size = fields[0].decode(), fields[1].decode(), int(fields[2])
            if kind == "blob" and size > MAX_BLOB:
                left = size
                while left > 0:
                    left -= len(process.stdout.read(min(left, 1 << 20)))
                data = None
            else:
                data = process.stdout.read(size)
            process.stdout.read(1)
            yield oid, kind, data
    finally:
        process.stdout.close()
        process.wait()
        writer.join()


def ident_lines(raw: str) -> tuple[list[str], str]:
    """Return the identity lines of a commit or a tag, and the rest of its text.

    The identity lines are the author, the committer, and the tagger, each
    without its timestamp. The rest is the message, and for a tag also the
    name of the tag.
    """
    head, _, message = raw.partition("\n\n")
    idents = []
    rest = []
    for line in head.splitlines():
        role, _, value = line.partition(" ")
        if role in ("author", "committer", "tagger"):
            idents.append(secret_scan._IDENT_TIME.sub("", value))
        elif role == "tag":
            rest.append(value)
    return idents, "\n".join([*rest, message])


# The refs whose names the scan reads, with the prefix that a short name
# drops and the kind a finding gives.
REF_KINDS = (
    ("refs/tags/", "tag"),
    ("refs/remotes/origin/", "remote branch"),
    ("refs/heads/", "branch"),
)


def scan_refs(report: Report, words: dict[str, Check]) -> None:
    """Scan the short name of each tag, each branch of origin, and the current branch.

    A finding names the kind of ref and its object id, never the name.
    """
    patterns = ["refs/tags", "refs/remotes/origin"]
    current = git_lines(["symbolic-ref", "-q", "HEAD"]) if _on_branch() else []
    patterns += current[:1]
    listed = git_lines(["for-each-ref", "--format=%(objectname) %(refname)", *patterns])
    for line in listed:
        oid, _, ref = line.partition(" ")
        for prefix, kind in REF_KINDS:
            if ref.startswith(prefix):
                for found in kinds(ref[len(prefix) :], words):
                    report.add(f"{kind} ref {oid[:SHORT]}", f"{found} in its name")
                break


def _on_branch() -> bool:
    """Return whether HEAD names a branch."""
    done = subprocess.run(
        ["git", "symbolic-ref", "-q", "HEAD"], capture_output=True, check=False
    )
    return done.returncode == 0


def scan_objects(report: Report, words: dict[str, Check]) -> None:
    """Scan each reachable object. Raise OSError when git cannot run."""
    everything = {**secret_scan.SECRETS, **words}
    head = git_lines(["ls-tree", "-r", "--full-tree", "HEAD"])
    current = {}
    for line in head:
        meta, _, path = line.partition("\t")
        current[meta.split()[2]] = path
    # The names of HEAD are public today, so they meet the secrets too.
    for oid, path in current.items():
        for kind in kinds(path, everything):
            report.add(f"blob {oid[:SHORT]}", f"{kind} in its name")

    refs = ["HEAD", "--remotes=origin", "--tags"]
    paths = {}
    for line in git_lines(["rev-list", "--objects", *refs]):
        oid, _, path = line.partition(" ")
        paths[oid] = path
    scan_refs(report, words)
    seen_names: set[str] = set()
    for oid, kind, data in objects(refs):
        short = oid[:SHORT]
        if data is None:
            report.unread += 1
            sys.stderr.write(
                f"scan-all: blob {short}: not read, past {MAX_BLOB} bytes\n"
            )
        elif kind == "tree":
            for child, name in tree_names(data, len(oid) // 2):
                if name in seen_names:
                    continue
                seen_names.add(name)
                for found in kinds(name, words):
                    report.add(f"object {child[:SHORT]}", f"{found} in its name")
        elif kind == "blob":
            path = paths.get(oid, "")
            plain = path and not kinds(path, everything)
            label = f"blob {short}" + (f" {path}" if plain else "")
            text = data.decode("utf-8", "replace")
            if b"\0" in data[:BINARY_HEAD]:
                for found in kinds(text, words) or kinds(text.replace("\0", ""), words):
                    report.add(label, found)
                continue
            live = oid in current and not current[oid].startswith(FIXTURES)
            patterns = everything if live else words
            for found in kinds(text, patterns):
                report.add(label, found)
        elif kind in ("commit", "tag"):
            idents, message = ident_lines(data.decode("utf-8", "replace"))
            for found in kinds("\n".join(idents), words):
                report.add(f"{kind} {short}", f"{found} in its identity")
            for found in kinds(message, words):
                report.add(f"{kind} {short}", f"{found} in its message")


def remote_repository() -> tuple[str, str, str]:
    """Return ``(host, owner, name)`` of ``origin``. Raise OSError when unknown."""
    lines = git_lines(["remote", "get-url", "origin"])
    found = _REMOTE.match(lines[0].strip()) if lines else None
    if found is None:
        raise OSError("the remote origin is not an address that scan-all reads")
    return found.group(1), found.group(2), found.group(3)


def gh_pages(host: str, endpoint: str) -> list[dict]:
    """Return the items of a paginated ``gh api`` call. Raise OSError on failure."""
    command = ["gh", "api", "--paginate"]
    if host != "github.com":
        command += ["--hostname", host]
    try:
        done = subprocess.run([*command, endpoint], capture_output=True, check=False)
    except OSError as exc:
        raise OSError(f"gh cannot run: {exc.strerror}") from exc
    if done.returncode != 0:
        why = done.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
        raise OSError(f"gh api {endpoint.split('?')[0]} failed: {' '.join(why)}")
    # With no ``--slurp`` gh writes one JSON array after another.
    text = done.stdout.decode("utf-8", "replace")
    decoder = json.JSONDecoder()
    items: list[dict] = []
    at = 0
    while at < len(text):
        while at < len(text) and text[at].isspace():
            at += 1
        if at >= len(text):
            break
        page, at = decoder.raw_decode(text, at)
        items.extend(page if isinstance(page, list) else [page])
    return items


def scan_github(report: Report) -> None:
    """Scan the text of the repository of origin. Raise OSError on failure."""
    host, owner, name = remote_repository()
    patterns = secret_scan.checks()
    for noun, endpoint in GITHUB_TEXT.items():
        for item in gh_pages(host, f"repos/{owner}/{name}/{endpoint}"):
            number = item.get("number") or item.get("id")
            text = "\n".join(str(item[f]) for f in GITHUB_FIELDS if item.get(f))
            for found in kinds(text, patterns):
                report.add(f"{noun} {number}", found)


def main(argv: list[str]) -> int:
    """Run the scan. Return 0 when clean, 1 for a finding, 2 for an unused list."""
    parser = argparse.ArgumentParser(prog="poe scan-all", description=__doc__)
    parser.add_argument(
        "--github",
        action="store_true",
        help="also scan the issues, pull requests, comments, and releases of origin",
    )
    arguments = parser.parse_args(argv)

    problem = secret_scan.private_list_problem()
    if problem is not None:
        sys.stderr.write(f"scan-all: {problem}.\n")
    report = Report()
    try:
        scan_objects(report, secret_scan.private_words())
        if arguments.github:
            scan_github(report)
    except OSError as exc:
        sys.stderr.write(f"scan-all: {exc}\n")
        return 2
    if report.count:
        sys.stderr.write(f"scan-all: {report.count} finding(s). Remove each one.\n")
        return 1
    return 2 if problem is not None or report.unread else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

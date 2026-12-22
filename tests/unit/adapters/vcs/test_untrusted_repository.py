"""Test git in a repository whose config names a program.

Each program leaves a marker file. Each test first shows that plain git
starts the program there, so a marker that stays away proves the point.
"""

import subprocess
from pathlib import Path

import pytest

from ish.adapters.vcs.git import GitVisibleFiles, Repository, repository_of


def git(root: Path, *arguments: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True
    )
    return done.stdout


def committed(root: Path) -> Path:
    """Make a repository at *root* with a file at its top and one in a directory."""
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "Test")
    (root / ".gitignore").write_text("*.log\n")
    (root / "app.py").write_text("pass\n")
    (root / "sub").mkdir()
    (root / "sub" / "deep.py").write_text("pass\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "first")
    return root


@pytest.fixture()
def marker(tmp_path: Path) -> Path:
    """The file that each program of a repository config writes."""
    return tmp_path / "program-ran"


def program(marker: Path) -> str:
    """Return a shell command that writes *marker*, whatever arguments git adds."""
    return f"echo ran > '{marker}'; false"


def plain(root: Path) -> None:
    """List *root* as git does with no option that closes a program."""
    subprocess.run(
        ["git", "-C", str(root), "ls-files", "--cached", "--others"],
        capture_output=True,
        check=False,
    )


class TestAFileSystemMonitorOfTheRepository:
    """git asks the program of core.fsmonitor what changed, and so runs it."""

    @pytest.fixture()
    def repo(self, tmp_path: Path, marker: Path) -> Path:
        root = committed(tmp_path / "repo")
        git(root, "config", "core.fsmonitor", program(marker))
        plain(root)
        assert marker.exists()
        marker.unlink()
        return root

    def test_the_listing_starts_no_program(self, repo: Path, marker: Path) -> None:
        (repo / "notes.log").write_text("noise\n")
        visible = GitVisibleFiles(repo)
        assert visible.ignores(repo / "app.py") is False
        assert visible.ignores(repo / "notes.log") is True
        assert not marker.exists()

    def test_the_identity_starts_no_program(self, repo: Path, marker: Path) -> None:
        assert repository_of(repo) == Repository(
            common_dir=(repo / ".git").resolve(), checkout=repo.resolve()
        )
        assert not marker.exists()


class TestARemoteOfTheRepository:
    """A partial clone fetches an absent object, and its config names the program.

    A sparse index names a directory by its tree. A listing reads the
    tree, and git fetches one that is absent.
    """

    @pytest.fixture()
    def repo(self, tmp_path: Path) -> Path:
        source = committed(tmp_path / "source")
        root = tmp_path / "repo"
        git(tmp_path, "clone", "-q", "--sparse", source.as_uri(), str(root))
        git(root, "sparse-checkout", "init", "--cone", "--sparse-index")
        git(root, "config", "extensions.partialClone", "origin")
        git(root, "config", "remote.origin.promisor", "true")
        # Leave out the tree of the directory that is not checked out.
        tree = git(root, "rev-parse", "HEAD:sub").strip()
        packs = tmp_path / "packs"
        (root / ".git" / "objects" / "pack").rename(packs)
        for pack in packs.glob("*.pack"):
            with pack.open("rb") as stream:
                subprocess.run(
                    ["git", "-C", str(root), "unpack-objects", "-q"],
                    stdin=stream,
                    check=True,
                )
        (root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
        return root

    @pytest.mark.parametrize(
        "names",
        [
            {"remote.origin.uploadpack": "{program}"},
            {
                "remote.origin.url": "ssh://git.example.invalid/repo",
                "core.sshCommand": "{program}",
            },
        ],
        ids=["upload-pack", "ssh"],
    )
    def test_the_listing_starts_no_program(
        self, repo: Path, marker: Path, names: dict[str, str]
    ) -> None:
        for name, value in names.items():
            git(repo, "config", name, value.format(program=program(marker)))
        plain(repo)
        assert marker.exists()
        marker.unlink()

        visible = GitVisibleFiles(repo)
        assert visible.ignores(repo / "app.py") is False
        assert not marker.exists()

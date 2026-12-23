"""Test git in a repository whose config names a program.

Each program leaves a marker file. Each test first shows that plain git
starts the program there, so a marker that stays away proves the point.
"""

import logging
import subprocess
from pathlib import Path

import pytest

from ish.adapters.vcs import git as adapter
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
        self, repo: Path, marker: Path, names: dict[str, str], caplog
    ) -> None:
        for name, value in names.items():
            git(repo, "config", name, value.format(program=program(marker)))
        plain(repo)
        assert marker.exists()
        marker.unlink()

        (repo / "notes.log").write_text("noise\n")
        visible = GitVisibleFiles(repo)
        assert visible.ignores(repo / "app.py") is False
        # One git lists the rest without the absent tree, and another crashes
        # on it. The first answer is complete here. After a crash, ish has no
        # answer, so it ignores nothing and has to say so.
        warned = any(
            record.levelno >= logging.WARNING
            and str(repo.resolve()) in record.getMessage()
            for record in caplog.records
        )
        assert visible.ignores(repo / "notes.log") or warned
        assert not marker.exists()


class TestAListingThatFailsIsReported:
    """A listing with no fetch can fail, and ish then ignores nothing.

    In a sparse checkout, git reads the ignore rules of a directory from
    a blob, and a partial clone can lack that blob.
    """

    @pytest.fixture(autouse=True)
    def _no_checkout_is_reported(self, monkeypatch) -> None:
        monkeypatch.setattr(adapter, "_reported", set())

    @pytest.fixture()
    def repo(self, tmp_path: Path) -> Path:
        source = committed(tmp_path / "source")
        git(source, "config", "uploadpack.allowFilter", "true")
        git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
        root = tmp_path / "repo"
        git(
            tmp_path,
            *("clone", "-q", "--filter=blob:none", "--no-checkout"),
            *(source.as_uri(), str(root)),
        )
        git(root, "sparse-checkout", "set", "--no-cone", "/app.py")
        git(root, "checkout", "-q")
        (root / "notes.log").write_text("noise\n")
        return root

    @staticmethod
    def _warnings(caplog) -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.WARNING
        ]

    def test_it_starts_no_program_and_warns_once(
        self, repo: Path, marker: Path, caplog
    ) -> None:
        git(repo, "config", "remote.origin.uploadpack", program(marker))
        subprocess.run(
            ["git", "-C", str(repo), "status", "--short"],
            capture_output=True,
            check=False,
        )
        assert marker.exists()
        marker.unlink()

        visible = GitVisibleFiles(repo)
        assert visible.ignores(repo / "notes.log") is False
        assert visible.ignores(repo / "app.py") is False
        # A search of several indexes of one checkout builds one filter each.
        for checkout in (None, repo.resolve()):
            again = GitVisibleFiles(repo, checkout=checkout)
            assert again.ignores(repo / "notes.log") is False
        assert not marker.exists()

        (warning,) = self._warnings(caplog)
        assert str(repo.resolve()) in warning
        assert "files that git ignores" in warning
        assert "git status" in warning
        assert "'exclude'" in warning

    def test_the_advice_is_true_for_each_failure(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """ish does not read the text of git, whose language can differ."""

        def slow(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="git", timeout=10)

        damaged = committed(tmp_path / "damaged")
        (damaged / ".git" / "index").write_bytes(b"no index")
        assert GitVisibleFiles(damaged).ignores(damaged / "app.py") is False
        whole = committed(tmp_path / "whole")
        monkeypatch.setattr(subprocess, "run", slow)
        visible = GitVisibleFiles(whole, checkout=whole)
        assert visible.ignores(whole / "app.py") is False

        warnings = self._warnings(caplog)
        assert len(warnings) == 2
        for warning in warnings:
            assert (
                "If you trust this repository, run 'git status' in it. It shows "
                "what is wrong, and it fetches what a partial clone lacks."
            ) in warning

    def test_the_command_it_names_repairs_the_listing(self, repo: Path) -> None:
        assert GitVisibleFiles(repo).ignores(repo / "notes.log") is False
        git(repo, "status", "--short")
        assert GitVisibleFiles(repo).ignores(repo / "notes.log") is True

    def test_each_checkout_gets_its_own_warning(
        self, repo: Path, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        other = committed(tmp_path / "other")

        def slow(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="git", timeout=10)

        monkeypatch.setattr(subprocess, "run", slow)
        for checkout in (repo, other, repo):
            visible = GitVisibleFiles(checkout, checkout=checkout)
            assert visible.ignores(checkout / "app.py") is False
        first, second = self._warnings(caplog)
        assert str(repo) in first
        assert str(other) in second

    def test_a_folder_outside_a_repository_is_silent(
        self, tmp_path: Path, caplog
    ) -> None:
        assert GitVisibleFiles(tmp_path).ignores(tmp_path / "a.py") is False
        assert self._warnings(caplog) == []

    def test_a_machine_without_git_is_silent(
        self, repo: Path, monkeypatch, caplog
    ) -> None:
        def absent(*args, **kwargs):
            raise FileNotFoundError("git")

        monkeypatch.setattr(subprocess, "run", absent)
        for visible in (GitVisibleFiles(repo), GitVisibleFiles(repo, checkout=repo)):
            assert visible.ignores(repo / "notes.log") is False
        assert self._warnings(caplog) == []

"""Test git in a repository whose config names a program.

Each program leaves a marker file. Each test first shows that plain git
starts the program there, so a marker that stays away proves the point.
"""

import http.server
import logging
import os
import runpy
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import programs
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
        # Ask no person for a password, and reach 127.0.0.1 with no proxy.
        env={
            **os.environ,
            "GIT_ASKPASS": "true",
            "GIT_TERMINAL_PROMPT": "0",
            "no_proxy": "127.0.0.1",
        },
    )


class AsksForAPassword(http.server.BaseHTTPRequestHandler):
    """Refuse each request, so git asks its credential helper."""

    def do_GET(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="test"')
        self.end_headers()

    def log_message(self, *args) -> None:
        """Write no line for a request."""


@pytest.fixture()
def server() -> Iterator[str]:
    """The address of a server of this machine that asks for a password."""
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), AsksForAPassword) as web:
        threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
        yield f"http://127.0.0.1:{web.server_port}/repo"
        web.shutdown()


EVERY_PROTOCOL = {"protocol.allow": "always", "protocol.ext.allow": "always"}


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
    tree, and git fetches one that is absent. Two guards stop the fetch,
    and a git before 2.45 can know the second alone. So each row also
    runs with the first one taken out.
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
            {"remote.origin.url": "ext::sh -c {escaped}", **EVERY_PROTOCOL},
            {
                "remote.origin.vcs": "ext",
                "remote.origin.url": "sh -c {escaped}",
                **EVERY_PROTOCOL,
            },
            {
                "remote.origin.vcs": "own",
                "alias.remote-own": "!{program}",
                **EVERY_PROTOCOL,
            },
            {
                "remote.origin.url": "{server}",
                "credential.helper": "!{program}",
                **EVERY_PROTOCOL,
            },
            {"remote.origin.uploadpack": "{program}", **EVERY_PROTOCOL},
            {
                "remote.origin.url": "git://127.0.0.1:1/repo",
                "core.gitProxy": "{script}",
                **EVERY_PROTOCOL,
            },
            {
                "remote.origin.url": "/absent",
                "remote.other.url": "{source}",
                "remote.other.promisor": "true",
                "remote.other.uploadpack": "{program}",
            },
            {"remote.origin.url": "::x", "alias.remote-": "!{program}"},
            {"remote.origin.vcs": "", "alias.remote-": "!{program}"},
            {
                "fetch.bundleURI": "{server}",
                "credential.helper": "!{program}",
                **EVERY_PROTOCOL,
            },
            {
                "fetch.bundleURI": "{server}",
                "http.proxy": "http://user@127.0.0.1:1",
                "credential.helper": "!{program}",
            },
            {
                "fetch.bundleURI": "https://127.0.0.1:1/repo",
                "http.sslCert": "/dev/null",
                "http.sslCertPasswordProtected": "true",
                "credential.helper": "!{program}",
            },
        ],
        ids=[
            "upload-pack",
            "ssh",
            "ext",
            "helper-ext",
            "helper-alias",
            "http-credential",
            "upload-pack-every-protocol",
            "git-proxy",
            "second-promisor",
            "empty-protocol",
            "empty-helper",
            "bundle-credential",
            "bundle-proxy",
            "bundle-certificate",
        ],
    )
    @pytest.mark.parametrize("guards", ["both", "second-alone"])
    def test_the_listing_starts_no_program(
        self,
        repo: Path,
        marker: Path,
        names: dict[str, str],
        guards: str,
        server: str,
        tmp_path: Path,
        monkeypatch,
        caplog,
    ) -> None:
        monkeypatch.delenv("GIT_NO_LAZY_FETCH", raising=False)
        if guards == "second-alone":
            monkeypatch.delitem(adapter._ENVIRONMENT, "GIT_NO_LAZY_FETCH")
        script = tmp_path / "script"
        script.write_text(f"#!/bin/sh\n{program(marker)}\n")
        script.chmod(0o755)
        for name, value in names.items():
            text = value.format(
                program=program(marker),
                escaped=program(marker).replace(" ", "% "),
                script=script,
                server=server,
                source=(tmp_path / "source").as_uri(),
            )
            git(repo, "config", name, text)
        # List a copy, because a fetch that succeeds adds the absent tree.
        plain(shutil.copytree(repo, tmp_path / "copy", symlinks=True))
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

    def test_a_config_cannot_know_the_allowed_protocol(self) -> None:
        """A config can give a program to each protocol whose name it knows."""
        again = runpy.run_path(adapter.__file__)["_ENVIRONMENT"]
        name = "GIT_ALLOW_PROTOCOL"
        assert again[name] != adapter._ENVIRONMENT[name]


class TestAListingThatFailsIsReported:
    """A listing with no fetch can fail, and ish then ignores nothing.

    In a sparse checkout, git reads the ignore rules of a directory from
    a blob, and a partial clone can lack that blob. One git then fails.
    Another one applies no rule of the blob, lists the files that the rule
    ignores, and reports no error.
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

    @staticmethod
    def _answer(monkeypatch, listing: str | None = None) -> list[str]:
        """Record each question to git, and give *listing* for the files."""
        asked: list[str] = []
        real = programs.run

        def run(words, **options):
            asked.append(next(w for w in words if w in ("ls-files", "cat-file")))
            if asked[-1] == "ls-files" and listing is not None:
                return subprocess.CompletedProcess(words, 0, listing, "")
            return real(words, **options)

        monkeypatch.setattr(programs, "run", run)
        return asked

    def test_a_listing_without_the_rules_is_reported(
        self, repo: Path, monkeypatch, caplog
    ) -> None:
        """git 2.56 gives this listing, with no error."""
        listing = "? notes.log\0S .gitignore\0H app.py\0S sub/deep.py\0"
        asked = self._answer(monkeypatch, listing)
        visible = GitVisibleFiles(repo, checkout=repo)
        assert visible.ignores(repo / "notes.log") is False
        assert visible.ignores(repo / "absent.py") is False
        assert asked == ["ls-files", "cat-file"]
        (warning,) = self._warnings(caplog)
        assert str(repo) in warning
        assert "files that git ignores" in warning
        assert "git status" in warning

    @pytest.mark.parametrize("root", ["", "sub"])
    def test_rules_that_are_lost_are_reported(
        self, repo: Path, root: str, monkeypatch, caplog
    ) -> None:
        """Without a remote to ask, each git lists the files with no error."""
        git(repo, "sparse-checkout", "set", "--no-cone", "/app.py", "/sub/")
        git(repo, "config", "--unset", "remote.origin.promisor")
        git(repo, "config", "--unset", "remote.origin.partialCloneFilter")
        (repo / "sub" / "deep.log").write_text("noise\n")
        asked = self._answer(monkeypatch)
        visible = GitVisibleFiles(repo / root, checkout=repo.resolve())
        assert visible.ignores(repo / "sub" / "deep.log") is False
        assert asked == ["ls-files", "cat-file"]
        (warning,) = self._warnings(caplog)
        assert "a '.gitignore' that is not checked out" in warning

    def test_a_clone_that_lacks_other_files_is_silent(
        self, repo: Path, monkeypatch, caplog
    ) -> None:
        """Each sparse partial clone lacks files, and only rules count."""
        git(repo, "sparse-checkout", "set", "--no-cone", "/.gitignore", "/sub/")
        asked = self._answer(monkeypatch)
        (repo / "new.py").write_text("pass\n")
        visible = GitVisibleFiles(repo, checkout=repo.resolve())
        assert visible.ignores(repo / "notes.log") is True
        assert visible.ignores(repo / "new.py") is False
        assert asked == ["ls-files"]
        assert self._warnings(caplog) == []

    def test_no_answer_about_the_rules_is_reported(
        self, repo: Path, monkeypatch, caplog
    ) -> None:
        def run(words, **options):
            if "cat-file" in words:
                raise FileNotFoundError("git")
            return subprocess.CompletedProcess(words, 0, "? a.log\0S .gitignore\0", "")

        monkeypatch.setattr(programs, "run", run)
        visible = GitVisibleFiles(repo, checkout=repo)
        assert visible.ignores(repo / "absent.py") is False
        assert len(self._warnings(caplog)) == 1

    def test_a_checkout_with_no_new_file_is_silent(
        self, repo: Path, monkeypatch, caplog
    ) -> None:
        """An absent rule changes nothing where each file is tracked."""
        (repo / "notes.log").unlink()
        asked = self._answer(monkeypatch)
        visible = GitVisibleFiles(repo, checkout=repo.resolve())
        assert visible.ignores(repo / "app.py") is False
        assert asked == ["ls-files"]
        assert self._warnings(caplog) == []

    def test_a_sparse_checkout_with_its_rules_is_silent(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        root = committed(tmp_path / "whole")
        git(root, "sparse-checkout", "set", "--no-cone", "/app.py")
        assert not (root / ".gitignore").exists()
        (root / "notes.log").write_text("noise\n")
        (root / "new.py").write_text("pass\n")
        asked = self._answer(monkeypatch)
        visible = GitVisibleFiles(root, checkout=root.resolve())
        assert visible.ignores(root / "notes.log") is True
        assert visible.ignores(root / "new.py") is False
        assert visible.ignores(root / "app.py") is False
        assert asked == ["ls-files", "cat-file"]
        assert self._warnings(caplog) == []

    def test_rules_of_an_absent_directory_are_not_asked_for(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        root = committed(tmp_path / "whole")
        (root / "sub" / ".gitignore").write_text("*.tmp\n")
        git(root, "add", ".")
        git(root, "commit", "-qm", "second")
        git(root, "sparse-checkout", "set", "--no-cone", "/*", "!/sub/")
        (root / "new.py").write_text("pass\n")
        asked = self._answer(monkeypatch)
        visible = GitVisibleFiles(root, checkout=root.resolve())
        assert visible.ignores(root / "new.py") is False
        assert asked == ["ls-files"]
        assert self._warnings(caplog) == []

    def test_a_line_break_in_a_name_hides_no_absent_rule(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """git reads the name as two questions, and it has an answer to each."""
        root = committed(tmp_path / "whole")
        (root / "sub" / ".gitignore").write_text("*.tmp\n")
        git(root, "add", ".")
        git(root, "commit", "-qm", "second")
        (root / "app.py\nHEAD:sub").mkdir()
        self._answer(monkeypatch, "? a.py\0S app.py\nHEAD:sub/.gitignore\0")
        visible = GitVisibleFiles(root, checkout=root.resolve())
        assert visible.ignores(root / "absent.py") is False
        assert len(self._warnings(caplog)) == 1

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

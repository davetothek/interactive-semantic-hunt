"""Test the warning for an unused private list and the scan of the identity."""

import os
import subprocess
from pathlib import Path

import pytest
import secret_scan
from test_secret_scan import (
    FAKE_TOKEN,
    HOOKS,
    PRIVATE_WORD,
    _count,
    _denied,
    _git,
    _ok,
    _stage,
)


@pytest.fixture(autouse=True)
def words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    listed = tmp_path / "private-words"
    listed.write_text(f"# made-up names\n{PRIVATE_WORD}\nwidget\\s*lab\n")
    monkeypatch.setenv("ISH_PRIVATE_WORDS", str(listed))
    return listed


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    where = tmp_path / "repo"
    where.mkdir()
    _ok(where, "init", "-q", "-b", "main")
    _ok(where, "config", "user.email", "test@example.com")
    _ok(where, "config", "user.name", "Test")
    (where / "a.py").write_text("def a():\n    return 1\n")
    _ok(where, "add", ".")
    _ok(where, "commit", "-q", "-m", "Start")
    _ok(where, "config", "core.hooksPath", str(HOOKS))
    return where


class TestPrivateListProblem:
    """A list that is not in use gives one warning line, never a stop."""

    def test_a_good_list_has_no_problem(self) -> None:
        assert secret_scan.private_list_problem() is None

    def test_a_missing_list_is_named(self, words: Path) -> None:
        words.unlink()
        problem = secret_scan.private_list_problem()
        assert problem is not None and "is missing" in problem
        assert str(words) in problem

    def test_a_list_that_cannot_be_read_is_named(self, words: Path) -> None:
        words.write_bytes(b"\xff\xfe\x00bad\n")
        problem = secret_scan.private_list_problem()
        assert problem is not None and "cannot be read" in problem

    def test_a_line_that_does_not_compile_gives_its_number_only(
        self, words: Path
    ) -> None:
        words.write_text("fine\n(secretpart\n[broken\n")
        problem = secret_scan.private_list_problem()
        assert problem is not None
        assert "line 2, 3 of the private list" in problem
        assert "secretpart" not in problem

    def test_an_empty_list_is_named(self, words: Path) -> None:
        words.write_text("# only a comment\n")
        problem = secret_scan.private_list_problem()
        assert problem is not None and "holds no word" in problem

    def test_no_problem_writes_nothing(self, capsys) -> None:
        assert secret_scan.warn_if_list_unused("pre-commit") is None
        assert capsys.readouterr().err == ""

    def test_pre_commit_warns_and_goes_on(
        self, repo: Path, words: Path, monkeypatch, capsys
    ) -> None:
        words.unlink()
        _stage(repo, "b.py", "def b():\n    return 2\n")
        monkeypatch.chdir(repo)
        assert secret_scan.pre_commit() == 0
        err = capsys.readouterr().err
        assert err.count("pre-commit: warning:") == 1 and "is missing" in err

    def test_commit_msg_warns_and_goes_on(
        self, tmp_path: Path, words: Path, capsys
    ) -> None:
        words.unlink()
        message = tmp_path / "MSG"
        message.write_text("Add b\n")
        assert secret_scan.commit_msg([str(message)]) == 0
        assert "commit-msg: warning:" in capsys.readouterr().err

    def test_scan_text_warns_and_goes_on(
        self, tmp_path: Path, words: Path, capsys
    ) -> None:
        words.unlink()
        body = tmp_path / "body.md"
        body.write_text("Plain.\n")
        assert secret_scan.scan_text([str(body)]) == 0
        assert "scan-text: warning:" in capsys.readouterr().err

    def test_a_real_commit_warns_on_stderr(self, repo: Path, words: Path) -> None:
        words.write_text("(broken\n")
        _stage(repo, "b.py", "def b():\n    return 2\n")
        found = _git(repo, "commit", "-q", "-m", "Add b")
        assert found.returncode == 0, found.stderr
        assert "does not compile" in found.stderr


class TestIdentity:
    """commit-msg reads the author and the committer against the private list."""

    def _commit(self, repo: Path, **env: str):
        _stage(repo, "b.py", "def b():\n    return 2\n")
        return subprocess.run(
            ["git", "commit", "-q", "-m", "Add b"],
            cwd=repo,
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_a_clean_identity_is_allowed(self, repo: Path) -> None:
        assert self._commit(repo).returncode == 0

    @pytest.mark.parametrize(
        "env",
        [
            {"GIT_AUTHOR_EMAIL": f"dev@{PRIVATE_WORD}.example"},
            {"GIT_COMMITTER_EMAIL": f"dev@{PRIVATE_WORD}.example"},
            {"GIT_AUTHOR_NAME": "Dev AcmeCorp"},
            {"GIT_COMMITTER_NAME": "Dev AcmeCorp"},
        ],
        ids=["author-email", "committer-email", "author-name", "committer-name"],
    )
    def test_a_private_word_in_the_identity_is_denied(
        self, repo: Path, env: dict[str, str]
    ) -> None:
        stderr = _denied(self._commit(repo, **env), "commit-msg")
        assert "word 2 of the private list" in stderr
        assert _count(repo) == 1

    def test_the_author_option_counts(self, repo: Path) -> None:
        _stage(repo, "b.py", "def b():\n    return 2\n")
        found = _git(
            repo, "commit", "-q", "-m", "Add b", f"--author=X <x@{PRIVATE_WORD}.io>"
        )
        _denied(found, "commit-msg")

    def test_a_secret_pattern_does_not_read_the_identity(self, repo: Path) -> None:
        found = self._commit(repo, GIT_AUTHOR_NAME=FAKE_TOKEN)
        assert found.returncode == 0, found.stderr

    def test_no_list_means_no_identity_scan(self, repo: Path, words: Path) -> None:
        words.unlink()
        found = self._commit(repo, GIT_AUTHOR_EMAIL=f"dev@{PRIVATE_WORD}.example")
        assert found.returncode == 0

    def test_an_identity_git_cannot_give_is_allowed(self, monkeypatch) -> None:
        monkeypatch.setattr(secret_scan, "git", lambda *a, **k: None)
        assert secret_scan.identity_finding() is None

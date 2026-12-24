"""Test the identity scan of a push, and the rules that guard the visibility."""

import os
import subprocess
from pathlib import Path

import _guard_git as guard_git
import pytest
from _common import ALLOW, DENY
from test_guard_git import _git
from test_guard_git import released as _released


@pytest.fixture(autouse=True)
def words(tmp_path: Path, monkeypatch) -> Path:
    listed = tmp_path / "private-words"
    listed.write_text("# names\nacme-board\n")
    monkeypatch.setenv("ISH_PRIVATE_WORDS", str(listed))
    return listed


released = _released


@pytest.fixture
def branch(released: Path) -> Path:
    _git(released, "switch", "-q", "-c", "feature")
    return released


def _commit_as(where: Path, **env: str) -> None:
    (where / "a.py").write_text("def a():\n    return 1\n")
    _git(where, "add", "a.py")
    subprocess.run(
        ["git", "commit", "-q", "-m", "Add a"],
        cwd=where,
        env={**os.environ, **env},
        check=True,
    )


class TestIdentityOfAPush:
    """A commit whose author or committer holds a private word is denied."""

    @pytest.mark.parametrize(
        "env",
        [
            {"GIT_AUTHOR_EMAIL": "dev@acme-board.example"},
            {"GIT_COMMITTER_EMAIL": "dev@acme-board.example"},
            {"GIT_AUTHOR_NAME": "Acme-Board Dev"},
            {"GIT_COMMITTER_NAME": "Acme-Board Dev"},
        ],
    )
    def test_a_private_word_in_the_identity_is_denied(
        self, branch: Path, env: dict[str, str]
    ) -> None:
        _commit_as(branch, **env)
        decision = guard_git.judge("git push -u origin feature", str(branch))
        assert decision.kind == DENY
        assert "word 2" in decision.reason
        assert "author or committer" in decision.reason
        assert "acme-board" not in decision.reason.lower().replace("private list", "")

    def test_a_plain_identity_is_allowed(self, branch: Path) -> None:
        _commit_as(branch)
        decision = guard_git.judge("git push -u origin feature", str(branch))
        assert decision.kind == ALLOW

    def test_the_push_scan_warns_when_the_list_is_missing(
        self, branch: Path, words: Path, capsys
    ) -> None:
        words.unlink()
        _commit_as(branch)
        decision = guard_git.judge("git push -u origin feature", str(branch))
        assert decision.kind == ALLOW
        assert "push scan: warning:" in capsys.readouterr().err

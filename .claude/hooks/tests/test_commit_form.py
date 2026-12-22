"""Tests for the form check that ``.githooks/commit-msg`` runs."""

import subprocess
from pathlib import Path

import pytest
from commit_form import form_finding

HOOKS = Path(__file__).resolve().parents[3] / ".githooks"


class TestTheForm:
    def test_a_plain_message_passes(self) -> None:
        assert form_finding("Add the retry\n\nBody text.\n\nCloses #12\n") is None

    def test_a_subject_over_72_characters_is_refused(self) -> None:
        assert "73 characters" in form_finding("A" * 73 + "\n")

    def test_a_subject_of_72_characters_passes(self) -> None:
        assert form_finding("A" * 72 + "\n") is None

    def test_a_full_stop_at_the_end_of_the_subject_is_refused(self) -> None:
        assert "full stop" in form_finding("Add the retry.\n")

    @pytest.mark.parametrize(
        "line",
        [
            "Co-Authored-By: Claude Opus <noreply@anthropic.com>",
            "co-authored-by: someone <noreply@anthropic.com>",
            "🤖 Generated with [Claude Code](https://claude.com/claude-code)",
        ],
    )
    def test_a_line_that_credits_an_assistant_is_refused(self, line: str) -> None:
        assert "credits" in form_finding(f"Add the retry\n\nBody.\n\n{line}\n")

    def test_a_human_co_author_passes(self) -> None:
        text = "Add the retry\n\nCo-Authored-By: A Person <a@example.com>\n"
        assert form_finding(text) is None

    @pytest.mark.parametrize(
        "subject",
        ["Merge branch 'x' into y.", 'Revert "' + "A" * 80 + '"', "fixup! Add."],
    )
    def test_a_subject_git_writes_is_not_judged(self, subject: str) -> None:
        assert form_finding(subject + "\n") is None

    def test_comment_lines_and_the_cut_are_skipped(self) -> None:
        text = (
            "# Please enter the commit message\n"
            "Add the retry\n"
            "# " + "-" * 24 + " >8 " + "-" * 24 + "\n"
            "Co-Authored-By: Claude <noreply@anthropic.com>\n"
        )
        assert form_finding(text) is None

    def test_an_empty_message_is_left_to_git(self) -> None:
        assert form_finding("# only comments\n\n") is None


class TestTheHook:
    def test_the_hook_stops_a_commit_with_a_credit(self, tmp_path: Path) -> None:
        def git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["git", *args], cwd=tmp_path, capture_output=True, text=True
            )

        git("init", "-q")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        git("config", "core.hooksPath", str(HOOKS))
        (tmp_path / "a.txt").write_text("a\n")
        git("add", "a.txt")
        credited = "Add a\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n"
        found = git("commit", "-q", "-m", credited)
        assert found.returncode != 0
        assert "commit-msg: The message credits an assistant" in found.stderr
        assert git("commit", "-q", "-m", "Add a").returncode == 0

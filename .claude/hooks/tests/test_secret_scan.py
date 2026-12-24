"""Test the secret scan of a commit: each blocked commit beside its allowed one.

Most tests run a real ``git commit`` in a temporary repository whose
``core.hooksPath`` names the ``.githooks`` of this checkout, so git runs
the hooks as it does in a clone. The rest call the scan in this process.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
import secret_scan

HOOKS = Path(secret_scan.__file__).resolve().parents[2] / ".githooks"

# Made-up names of the private list, never real ones.
PRIVATE_WORD = "acmecorp"
ACCENTED_WORD = "grüngmbh"

# Each secret is built from parts, so this file holds none whole.
FAKE_TOKEN = "gh" + "p_" + "a1B2" * 9
FAKE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"
FAKE_PASSWORD = "pass" + "word = 'hunter2hunter2'"


def _git(where: Path, *args: str, stdin: str | None = None):
    return subprocess.run(
        ["git", *args],
        cwd=where,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def _ok(where: Path, *args: str) -> str:
    found = _git(where, *args)
    assert found.returncode == 0, found.stderr
    return found.stdout


def _count(where: Path) -> int:
    return int(_ok(where, "rev-list", "--count", "HEAD"))


@pytest.fixture(autouse=True)
def words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    listed = tmp_path / "private-words"
    listed.write_text(
        f"# made-up names\n{PRIVATE_WORD}\nwidget\\s*lab\n{ACCENTED_WORD}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ISH_PRIVATE_WORDS", str(listed))
    return listed


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Return a repository with the hooks set, and one commit made before them.

    The first commit holds a private word in ``legacy.md``, as a tree
    does that had no hooks when it started.
    """
    where = tmp_path / "repo"
    where.mkdir()
    _ok(where, "init", "-q", "-b", "main")
    _ok(where, "config", "user.email", "test@example.com")
    _ok(where, "config", "user.name", "Test")
    (where / "a.py").write_text("def a():\n    return 1\n")
    (where / "legacy.md").write_text(f"Built for {PRIVATE_WORD}.\n")
    _ok(where, "add", ".")
    _ok(where, "commit", "-q", "-m", "Start")
    _ok(where, "config", "core.hooksPath", str(HOOKS))
    return where


def _stage(where: Path, name: str, text: str) -> None:
    (where / name).write_text(text, encoding="utf-8")
    _ok(where, "add", name)


def _denied(found: subprocess.CompletedProcess, hook: str) -> str:
    """Assert that *hook* stopped the commit, and return what it wrote."""
    assert found.returncode != 0, found.stdout
    assert f"{hook}: The commit" in found.stderr, found.stderr
    assert "the repository is public" in found.stderr
    assert FAKE_TOKEN not in found.stderr
    assert PRIVATE_WORD not in found.stderr.lower()
    return found.stderr


class TestStagedLines:
    """The pre-commit hook reads the index that git is about to commit."""

    def test_a_clean_commit_is_allowed(self, repo: Path) -> None:
        _stage(repo, "b.py", "def b():\n    return 2\n")
        found = _git(repo, "commit", "-q", "-m", "Add b")
        assert found.returncode == 0, found.stderr
        assert _count(repo) == 2

    @pytest.mark.parametrize(
        ("text", "kind"),
        [
            (f"TOKEN = '{FAKE_TOKEN}'\n", "GitHub token"),
            (f"{FAKE_KEY}\n", "private key"),
            (f"{FAKE_PASSWORD}\n", "password"),
        ],
        ids=["token", "key", "password"],
    )
    def test_a_staged_secret_is_denied(self, repo: Path, text: str, kind: str) -> None:
        _stage(repo, "b.py", text)
        stderr = _denied(_git(repo, "commit", "-q", "-m", "Add b"), "pre-commit")
        assert f"adds {kind} to b.py" in stderr
        assert _count(repo) == 1

    def test_a_staged_private_word_is_denied_in_any_case(self, repo: Path) -> None:
        _stage(repo, "b.md", "Measured on the AcmeCorp board.\n")
        stderr = _denied(_git(repo, "commit", "-q", "-m", "Add b"), "pre-commit")
        assert "word 2 of the private list" in stderr

    def test_an_old_line_of_a_changed_file_is_not_read(self, repo: Path) -> None:
        """Only the lines a commit adds count, not the lines it keeps."""
        with (repo / "legacy.md").open("a") as file:
            file.write("A new plain line.\n")
        _ok(repo, "add", "legacy.md")
        assert _git(repo, "commit", "-q", "-m", "Extend").returncode == 0

    def test_an_unstaged_change_is_not_read(self, repo: Path) -> None:
        (repo / "a.py").write_text(f"TOKEN = '{FAKE_TOKEN}'\n")
        _stage(repo, "b.py", "def b():\n    return 2\n")
        assert _git(repo, "commit", "-q", "-m", "Add b").returncode == 0

    def test_dash_a_reads_the_index_git_builds(self, repo: Path) -> None:
        (repo / "a.py").write_text(f"TOKEN = '{FAKE_TOKEN}'\n")
        stderr = _denied(_git(repo, "commit", "-q", "-a", "-m", "Edit"), "pre-commit")
        assert "GitHub token to a.py" in stderr

    def test_a_path_reads_the_index_git_builds(self, repo: Path) -> None:
        (repo / "a.py").write_text(f"Built for {PRIVATE_WORD}.\n")
        _denied(_git(repo, "commit", "-q", "-m", "Edit", "a.py"), "pre-commit")

    def test_a_private_word_in_a_file_name_is_denied(self, repo: Path) -> None:
        _stage(repo, f"{PRIVATE_WORD}.md", "Plain text.\n")
        stderr = _denied(_git(repo, "commit", "-q", "-m", "Add"), "pre-commit")
        assert "in the name of a file" in stderr

    def test_a_rename_to_a_private_name_is_denied(self, repo: Path) -> None:
        _ok(repo, "mv", "a.py", f"{PRIVATE_WORD}.py")
        _denied(_git(repo, "commit", "-q", "-m", "Rename"), "pre-commit")

    def test_a_rename_to_a_plain_name_is_allowed(self, repo: Path) -> None:
        _ok(repo, "mv", "a.py", "b.py")
        assert _git(repo, "commit", "-q", "-m", "Rename").returncode == 0

    def test_a_copy_adds_each_line_again(self, repo: Path) -> None:
        """A copy puts the old lines in a new file, so the commit adds them."""
        (repo / "copy.md").write_bytes((repo / "legacy.md").read_bytes())
        _ok(repo, "add", "copy.md")
        stderr = _denied(_git(repo, "commit", "-q", "-m", "Copy"), "pre-commit")
        assert "to copy.md" in stderr

    def test_a_deleted_file_is_not_read(self, repo: Path) -> None:
        _ok(repo, "rm", "-q", "legacy.md")
        assert _git(repo, "commit", "-q", "-m", "Drop").returncode == 0

    def test_a_binary_file_is_not_read(self, repo: Path) -> None:
        """git shows no lines for a binary file, and a binary match is noise."""
        (repo / "blob.bin").write_bytes(b"\0\1" + PRIVATE_WORD.encode() + b"\0")
        _ok(repo, "add", "blob.bin")
        assert _git(repo, "commit", "-q", "-m", "Add blob").returncode == 0

    def test_a_binary_file_with_a_private_name_is_denied(self, repo: Path) -> None:
        (repo / f"{PRIVATE_WORD}.bin").write_bytes(b"\0\1\2")
        _ok(repo, "add", f"{PRIVATE_WORD}.bin")
        _denied(_git(repo, "commit", "-q", "-m", "Add blob"), "pre-commit")

    def test_a_private_word_with_an_accent_in_a_file_name_is_denied(
        self, repo: Path
    ) -> None:
        _stage(repo, f"{ACCENTED_WORD}-notes.md", "Plain text.\n")
        stderr = _denied(_git(repo, "commit", "-q", "-m", "Add"), "pre-commit")
        assert "word 4 of the private list" in stderr
        assert ACCENTED_WORD not in stderr
        assert "\\3" not in stderr

    def test_a_name_with_an_accent_shows_as_it_is(self, repo: Path) -> None:
        """git writes such a name in octal unless core.quotePath is false."""
        _stage(repo, "über.py", f"TOKEN = '{FAKE_TOKEN}'\n")
        stderr = _denied(_git(repo, "commit", "-q", "-m", "Add"), "pre-commit")
        assert "to über.py" in stderr
        assert "\\303" not in stderr

    def test_a_link_with_a_target_that_is_not_utf8_is_allowed(self, repo: Path) -> None:
        os.symlink(b"\xff\xfe-target", os.fsencode(repo / "link"))
        _ok(repo, "add", "link")
        found = _git(repo, "commit", "-q", "-m", "Add link")
        assert found.returncode == 0, found.stderr
        assert found.stderr == ""

    def test_a_link_to_a_private_name_is_denied(self, repo: Path) -> None:
        os.symlink(f"../{PRIVATE_WORD}/notes", repo / "link")
        _ok(repo, "add", "link")
        stderr = _denied(_git(repo, "commit", "-q", "-m", "Add link"), "pre-commit")
        assert "to link" in stderr

    def test_a_commit_in_a_worktree_is_denied(self, repo: Path) -> None:
        worktree = repo.parent / "worktree"
        _ok(repo, "worktree", "add", "-q", "-b", "agent", str(worktree))
        _stage(worktree, "b.py", f"{FAKE_KEY}\n")
        _denied(_git(worktree, "commit", "-q", "-m", "Add b"), "pre-commit")
        _stage(repo, "b.py", "def b():\n    return 2\n")
        assert _git(repo, "commit", "-q", "-m", "Add b").returncode == 0


class TestMessage:
    """The commit-msg hook reads the message file that git gives it."""

    @pytest.mark.parametrize(
        "message",
        [
            f"Measure on {PRIVATE_WORD}",
            f"Add b\n\n- Measure on {PRIVATE_WORD}\n- Keep the rest",
            f"Add b\n\n    {PRIVATE_WORD} holds the numbers",
            "Measure on Widget  Lab",
            f"Add b\n\nToken {FAKE_TOKEN}",
        ],
        ids=["subject", "bullet", "indented", "pattern", "token"],
    )
    def test_a_private_word_or_secret_in_the_message_is_denied(
        self, repo: Path, message: str
    ) -> None:
        _stage(repo, "b.py", "def b():\n    return 2\n")
        _denied(_git(repo, "commit", "-q", "-m", message), "commit-msg")
        assert _count(repo) == 1

    def test_a_clean_message_with_bullets_is_allowed(self, repo: Path) -> None:
        _stage(repo, "b.py", "def b():\n    return 2\n")
        message = "Add b\n\n- Measure on a laptop\n    with an indent\n"
        assert _git(repo, "commit", "-q", "-m", message).returncode == 0

    def test_a_message_from_stdin_is_read(self, repo: Path) -> None:
        _stage(repo, "b.py", "def b():\n    return 2\n")
        message = f"Add b\n\n- Measured on {PRIVATE_WORD}\n"
        _denied(_git(repo, "commit", "-q", "-F", "-", stdin=message), "commit-msg")
        clean = "Add b\n\n- Measured on a laptop\n"
        assert _git(repo, "commit", "-q", "-F", "-", stdin=clean).returncode == 0

    def test_a_message_from_a_heredoc_in_a_shell_is_read(self, repo: Path) -> None:
        _stage(repo, "b.py", "def b():\n    return 2\n")
        script = (
            "git commit -q -m \"$(cat <<'EOF'\nAdd b\n\n    Measured on {}\nEOF\n)\""
        )
        found = subprocess.run(
            ["bash", "-c", script.format(PRIVATE_WORD)],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        _denied(found, "commit-msg")
        clean = subprocess.run(
            ["bash", "-c", script.format("a laptop")],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        assert clean.returncode == 0, clean.stderr

    def test_the_comments_of_the_editor_are_not_read(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """git lists each untracked file in a comment, then removes the comments."""
        monkeypatch.setenv("GIT_EDITOR", "true")
        (repo / f"{PRIVATE_WORD}.txt").write_text("Untracked.\n")
        _stage(repo, "b.py", "def b():\n    return 2\n")
        (repo.parent / "message").write_text("Add b\n")
        found = _git(repo, "commit", "-q", "-e", "-F", str(repo.parent / "message"))
        assert found.returncode == 0, found.stderr
        assert PRIVATE_WORD not in _ok(repo, "log", "-1", "--format=%B")

    def test_the_same_word_on_a_plain_line_is_denied(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GIT_EDITOR", "true")
        _stage(repo, "b.py", "def b():\n    return 2\n")
        (repo.parent / "message").write_text(f"Add b\n\nFor {PRIVATE_WORD}\n")
        message = str(repo.parent / "message")
        _denied(_git(repo, "commit", "-q", "-e", "-F", message), "commit-msg")

    def test_the_comment_character_of_the_clone_counts(self, repo: Path) -> None:
        _ok(repo, "config", "core.commentChar", ";")
        _stage(repo, "b.py", "def b():\n    return 2\n")
        semicolon = f"Add b\n; {PRIVATE_WORD}\n"
        found = _git(repo, "commit", "-q", "--cleanup=strip", "-m", semicolon)
        assert found.returncode == 0, found.stderr
        _stage(repo, "c.py", "def c():\n    return 3\n")
        hash_line = f"Add c\n# {PRIVATE_WORD}\n"
        _denied(
            _git(repo, "commit", "-q", "--cleanup=strip", "-m", hash_line),
            "commit-msg",
        )

    def test_amend_reads_the_new_message(self, repo: Path) -> None:
        message = f"Start on {PRIVATE_WORD}"
        _denied(_git(repo, "commit", "-q", "--amend", "-m", message), "commit-msg")
        assert _git(repo, "commit", "-q", "--amend", "-m", "Start").returncode == 0


class TestMergeUnderWay:
    """A merge commits lines of commits that are already in history."""

    @pytest.fixture
    def merging(self, repo: Path) -> Path:
        _ok(repo, "switch", "-q", "-c", "other")
        (repo / "config.py").write_text(f"{FAKE_PASSWORD}\n")
        _ok(repo, "add", "config.py")
        _ok(repo, "commit", "-q", "--no-verify", "-m", "Add the config")
        _ok(repo, "switch", "-q", "main")
        _stage(repo, "b.py", "def b():\n    return 2\n")
        _ok(repo, "commit", "-q", "-m", "Add b")
        _ok(repo, "merge", "-q", "--no-commit", "--no-ff", "other")
        assert (repo / ".git" / "MERGE_HEAD").exists()
        return repo

    def test_the_message_of_a_merge_is_still_read(self, merging: Path) -> None:
        message = f"Merge the config of {PRIVATE_WORD}"
        _denied(_git(merging, "commit", "-q", "-m", message), "commit-msg")

    def test_concluding_a_merge_skips_the_staged_lines(self, merging: Path) -> None:
        found = _git(merging, "commit", "-q", "-m", "Merge the config")
        assert found.returncode == 0, found.stderr
        assert not (merging / ".git" / "MERGE_HEAD").exists()

    def test_the_same_lines_outside_a_merge_are_denied(self, repo: Path) -> None:
        _stage(repo, "config.py", f"{FAKE_PASSWORD}\n")
        _denied(_git(repo, "commit", "-q", "-m", "Add the config"), "pre-commit")

    def test_a_line_that_neither_parent_holds_is_denied(self, merging: Path) -> None:
        with (merging / "b.py").open("a") as handle:
            handle.write(f"{FAKE_PASSWORD}\n")
        _ok(merging, "add", "b.py")
        found = _git(merging, "commit", "-q", "-m", "Merge the config")
        assert "to b.py" in _denied(found, "pre-commit")
        assert (merging / ".git" / "MERGE_HEAD").exists()

    def test_a_file_that_neither_parent_holds_is_denied(self, merging: Path) -> None:
        _stage(merging, f"{PRIVATE_WORD}.txt", "x\n")
        found = _git(merging, "commit", "-q", "-m", "Merge the config")
        assert "in the name of a file" in _denied(found, "pre-commit")


class TestConflictUnderWay:
    """A person resolves a conflict, and the hook reads only what the person adds."""

    @pytest.fixture
    def conflict(self, repo: Path) -> Path:
        (repo / "c.txt").write_text("one\nbase\n")
        _ok(repo, "add", "c.txt")
        _ok(repo, "commit", "-q", "-m", "Add c")
        _ok(repo, "switch", "-q", "-c", "other")
        (repo / "c.txt").write_text(f"one\n{FAKE_PASSWORD}\n")
        _ok(repo, "commit", "-q", "--no-verify", "-am", "Change c on other")
        _ok(repo, "switch", "-q", "main")
        (repo / "c.txt").write_text("one\nmain side\n")
        _ok(repo, "commit", "-q", "-am", "Change c on main")
        assert _git(repo, "merge", "-q", "--no-ff", "other").returncode != 0
        assert (repo / ".git" / "MERGE_HEAD").exists()
        return repo

    def test_a_resolution_that_keeps_a_line_of_a_parent_is_allowed(
        self, conflict: Path
    ) -> None:
        (conflict / "c.txt").write_text(f"one\nmain side\n{FAKE_PASSWORD}\n")
        _ok(conflict, "add", "c.txt")
        found = _git(conflict, "commit", "-q", "-m", "Merge other")
        assert found.returncode == 0, found.stderr

    def test_a_resolution_that_adds_a_secret_is_denied(self, conflict: Path) -> None:
        (conflict / "c.txt").write_text(f"one\n{FAKE_TOKEN}\n")
        _ok(conflict, "add", "c.txt")
        found = _git(conflict, "commit", "-q", "-m", "Merge other")
        assert "to c.txt" in _denied(found, "pre-commit")

    def test_a_resolution_that_adds_a_private_word_is_denied(
        self, conflict: Path
    ) -> None:
        (conflict / "c.txt").write_text(f"one\nmain side\n{PRIVATE_WORD}\n")
        _ok(conflict, "add", "c.txt")
        _denied(_git(conflict, "commit", "-q", "-m", "Merge other"), "pre-commit")

    def test_a_merge_of_more_than_one_commit_is_not_read(self, conflict: Path) -> None:
        heads = conflict / ".git" / "MERGE_HEAD"
        heads.write_text(heads.read_text() * 2)
        (conflict / "c.txt").write_text(f"one\n{FAKE_TOKEN}\n")
        _ok(conflict, "add", "c.txt")
        assert secret_scan.staged_finding() is None

    def test_a_merge_that_git_cannot_do_allows(
        self, conflict: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (conflict / "c.txt").write_text(f"one\n{FAKE_TOKEN}\n")
        _ok(conflict, "add", "c.txt")
        monkeypatch.chdir(conflict)

        def missing(*args, **kwargs):
            raise OSError("no git")

        monkeypatch.setattr(secret_scan.subprocess, "run", missing)
        assert secret_scan.staged_finding() is None

    def test_a_merge_with_no_head_file_allows(self, conflict: Path) -> None:
        assert secret_scan.merged_tree(str(conflict), secret_scan.Deadline(5)) is None

    def test_a_merge_that_exits_with_an_error_allows(
        self, conflict: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        heads = conflict / ".git" / "MERGE_HEAD"
        heads.write_text("0" * 40 + "\n")
        monkeypatch.chdir(conflict)
        found = secret_scan.merged_tree(str(conflict / ".git"), secret_scan.Deadline(5))
        assert found is None


class TestUnrelatedHistoriesUnderWay:
    """A merge of unrelated histories is read like any other merge."""

    @pytest.fixture
    def merging(self, repo: Path) -> Path:
        _ok(repo, "switch", "-q", "--orphan", "y")
        for name in ("a.py", "legacy.md"):
            (repo / name).unlink(missing_ok=True)
        _stage(repo, "y.txt", "y\n")
        _ok(repo, "commit", "-q", "-m", "Start y")
        _ok(repo, "switch", "-q", "main")
        _ok(repo, "merge", "-q", "--no-commit", "--allow-unrelated-histories", "y")
        assert (repo / ".git" / "MERGE_HEAD").exists()
        return repo

    def test_a_hand_added_word_is_denied(self, merging: Path) -> None:
        _stage(merging, "n.txt", f"{PRIVATE_WORD}\n")
        found = _git(merging, "commit", "-q", "-m", "Merge y")
        assert "to n.txt" in _denied(found, "pre-commit")

    def test_the_lines_of_the_parents_are_allowed(self, merging: Path) -> None:
        found = _git(merging, "commit", "-q", "-m", "Merge y")
        assert found.returncode == 0, found.stderr

    def test_an_ordinary_merge_gives_the_same_tree_with_the_option(
        self, tmp_path: Path, repo: Path
    ) -> None:
        _ok(repo, "switch", "-q", "-c", "other")
        _stage(repo, "d.txt", "d\n")
        _ok(repo, "commit", "-q", "-m", "Add d")
        _ok(repo, "switch", "-q", "main")
        _stage(repo, "e.txt", "e\n")
        _ok(repo, "commit", "-q", "-m", "Add e")
        plain = _ok(repo, "merge-tree", "--write-tree", "HEAD", "other")
        wide = _ok(
            repo,
            "merge-tree",
            "--write-tree",
            "--allow-unrelated-histories",
            "HEAD",
            "other",
        )
        assert plain == wide


class TestMergeCommitInAPush:
    """The push scan reads the lines that a merge commit adds beyond its parents."""

    def _branches(self, repo: Path) -> None:
        (repo / "c.txt").write_text("one\nbase\n")
        _ok(repo, "add", "c.txt")
        _ok(repo, "commit", "-q", "-m", "Add c")
        _ok(repo, "switch", "-q", "-c", "other")
        (repo / "c.txt").write_text("one\nother side\n")
        _ok(repo, "commit", "-q", "-am", "Change c on other")
        _ok(repo, "switch", "-q", "main")

    def test_a_resolution_that_adds_a_word_is_found(self, repo: Path) -> None:
        self._branches(repo)
        (repo / "c.txt").write_text("one\nmain side\n")
        _ok(repo, "commit", "-q", "-am", "Change c on main")
        base = _ok(repo, "rev-parse", "HEAD").strip()
        assert _git(repo, "merge", "-q", "--no-ff", "other").returncode != 0
        (repo / "c.txt").write_text(f"one\n{PRIVATE_WORD}\n")
        _ok(repo, "add", "c.txt")
        _ok(repo, "commit", "-q", "--no-verify", "-m", "Merge other")
        found = secret_scan.push_finding(str(repo), f"{base}..HEAD")
        assert found is not None
        assert found[0] == _ok(repo, "rev-parse", "--short", "HEAD").strip()
        assert "of the private list" in found[1]

    def test_a_resolution_that_keeps_the_lines_of_a_parent_is_allowed(
        self, repo: Path
    ) -> None:
        self._branches(repo)
        (repo / "c.txt").write_text("one\nmain side\n")
        _ok(repo, "commit", "-q", "-am", "Change c on main")
        base = _ok(repo, "rev-parse", "HEAD").strip()
        assert _git(repo, "merge", "-q", "--no-ff", "other").returncode != 0
        (repo / "c.txt").write_text("one\nmain side\nother side\n")
        _ok(repo, "add", "c.txt")
        _ok(repo, "commit", "-q", "-m", "Merge other")
        assert secret_scan.push_finding(str(repo), f"{base}..HEAD") is None
        assert "Merge other" in _ok(repo, "log", "-1", "--format=%s")

    def _clean_merge(self, repo: Path, line: str) -> str:
        """Merge a branch that adds *line* with no conflict. Return the base."""
        self._branches(repo)
        _ok(repo, "switch", "-q", "other")
        (repo / "d.txt").write_text(f"{line}\n")
        _ok(repo, "add", "d.txt")
        _ok(repo, "commit", "-q", "--no-verify", "-m", "Add d on other")
        _ok(repo, "switch", "-q", "main")
        (repo / "e.txt").write_text("fine\n")
        _ok(repo, "add", "e.txt")
        _ok(repo, "commit", "-q", "-m", "Add e on main")
        base = _ok(repo, "rev-parse", "HEAD").strip()
        _ok(repo, "merge", "-q", "--no-ff", "-m", "Merge other", "other")
        return base

    def test_a_clean_merge_of_public_lines_is_allowed(self, repo: Path) -> None:
        base = self._clean_merge(repo, "public line")
        assert _ok(repo, "rev-list", "--merges", f"{base}..HEAD").strip()
        assert secret_scan.push_finding(str(repo), f"{base}..HEAD") is None

    def test_a_clean_merge_is_not_blamed_for_the_lines_of_a_parent(
        self, repo: Path
    ) -> None:
        base = self._clean_merge(repo, PRIVATE_WORD)
        merge = _ok(repo, "rev-parse", "--short", "HEAD").strip()
        found = secret_scan.push_finding(str(repo), f"{base}..HEAD")
        assert found is not None
        assert found[0] != merge
        assert found[0] == _ok(repo, "rev-parse", "--short", "other").strip()

    def test_the_name_of_a_file_that_a_merge_adds_is_found(self, repo: Path) -> None:
        self._branches(repo)
        base = _ok(repo, "rev-parse", "HEAD").strip()
        _ok(repo, "merge", "-q", "--no-commit", "--no-ff", "other")
        _stage(repo, f"{PRIVATE_WORD}.txt", "x\n")
        _ok(repo, "commit", "-q", "--no-verify", "-m", "Merge other")
        found = secret_scan.push_finding(str(repo), f"{base}..HEAD")
        assert found is not None
        assert found[0] == _ok(repo, "rev-parse", "--short", "HEAD").strip()
        assert "in the name of a file" in found[1]

    def test_a_clean_merge_lists_no_file_of_its_own(self, repo: Path) -> None:
        base = self._clean_merge(repo, "public line")
        assert secret_scan.push_finding(str(repo), f"{base}..HEAD") is None

    def test_a_git_without_remerge_diff_still_reads_each_name(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage(repo, f"{PRIVATE_WORD}.txt", "x\n")
        _ok(repo, "commit", "-q", "--no-verify", "-m", "Add a file")
        real = secret_scan.git

        def old(args, deadline, where=None):
            return None if "--remerge-diff" in args else real(args, deadline, where)

        monkeypatch.setattr(secret_scan, "git", old)
        found = secret_scan.push_finding(str(repo), "HEAD~1..HEAD")
        assert found is not None
        assert "in the name of a file" in found[1]

    def test_a_git_without_remerge_diff_still_reads_each_commit(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (repo / "d.txt").write_text(f"{PRIVATE_WORD}\n")
        _ok(repo, "add", "d.txt")
        _ok(repo, "commit", "-q", "--no-verify", "-m", "Add d")
        real = secret_scan.git

        def old(args, deadline, where=None):
            return None if "--remerge-diff" in args else real(args, deadline, where)

        monkeypatch.setattr(secret_scan, "git", old)
        found = secret_scan.push_finding(str(repo), "HEAD~1..HEAD")
        assert found is not None


class TestPickAndRevertInAPush:
    """A cherry-pick and a revert get no check at commit time. The push scan does."""

    def test_a_cherry_picked_commit_is_found(self, repo: Path) -> None:
        _ok(repo, "switch", "-q", "-c", "other")
        _stage(repo, "d.txt", f"{PRIVATE_WORD}\n")
        _ok(repo, "commit", "-q", "--no-verify", "-m", "Add d")
        picked = _ok(repo, "rev-parse", "HEAD").strip()
        _ok(repo, "switch", "-q", "main")
        base = _ok(repo, "rev-parse", "HEAD").strip()
        found = _git(repo, "cherry-pick", picked)
        assert found.returncode == 0, found.stderr
        result = secret_scan.push_finding(str(repo), f"{base}..HEAD")
        assert result is not None
        assert result[0] == _ok(repo, "rev-parse", "--short", "HEAD").strip()
        assert "of the private list" in result[1]

    def test_a_reverted_commit_is_found(self, repo: Path) -> None:
        _ok(repo, "rm", "-q", "legacy.md")
        _ok(repo, "commit", "-q", "-m", "Drop legacy")
        base = _ok(repo, "rev-parse", "HEAD").strip()
        found = _git(repo, "revert", "--no-edit", "HEAD")
        assert found.returncode == 0, found.stderr
        result = secret_scan.push_finding(str(repo), f"{base}..HEAD")
        assert result is not None
        assert result[0] == _ok(repo, "rev-parse", "--short", "HEAD").strip()

    def test_a_clean_cherry_pick_is_allowed(self, repo: Path) -> None:
        _ok(repo, "switch", "-q", "-c", "other")
        _stage(repo, "d.txt", "fine\n")
        _ok(repo, "commit", "-q", "-m", "Add d")
        picked = _ok(repo, "rev-parse", "HEAD").strip()
        _ok(repo, "switch", "-q", "main")
        base = _ok(repo, "rev-parse", "HEAD").strip()
        assert _git(repo, "cherry-pick", picked).returncode == 0
        assert secret_scan.push_finding(str(repo), f"{base}..HEAD") is None


class TestInProcess:
    """The scan allows past each cap, and on each error."""

    @pytest.fixture
    def staged(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        _stage(repo, "b.py", f"TOKEN = '{FAKE_TOKEN}'\n")
        monkeypatch.chdir(repo)
        return repo

    def test_the_scan_finds_the_staged_token(self, staged: Path) -> None:
        reason = secret_scan.staged_finding()
        assert reason is not None
        assert "GitHub token to b.py" in reason

    def test_pre_commit_returns_one_and_names_the_kind(
        self, staged: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert secret_scan.pre_commit() == 1
        assert "GitHub token" in capsys.readouterr().err

    def test_a_clean_index_returns_zero(self, repo: Path, monkeypatch) -> None:
        monkeypatch.chdir(repo)
        assert secret_scan.pre_commit() == 0

    def test_an_error_in_the_scan_allows(self, staged: Path, monkeypatch) -> None:
        def broken(*args, **kwargs):
            raise RuntimeError("broken")

        monkeypatch.setattr(secret_scan, "staged_finding", broken)
        assert secret_scan.pre_commit() == 0
        monkeypatch.setattr(secret_scan, "message_finding", broken)
        assert secret_scan.commit_msg([str(staged / "a.py")]) == 0

    def test_a_message_file_that_cannot_be_read_allows(self, tmp_path: Path) -> None:
        assert secret_scan.commit_msg([str(tmp_path / "absent")]) == 0
        assert secret_scan.commit_msg([]) == 0

    def test_commit_msg_returns_one_and_names_the_kind(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        message = tmp_path / "COMMIT_EDITMSG"
        message.write_text(f"Measure on {PRIVATE_WORD}\n")
        assert secret_scan.commit_msg([str(message)]) == 1
        err = capsys.readouterr().err
        assert "commit-msg: The commit message adds word 2" in err
        message.write_text("Measure on a laptop\n")
        assert secret_scan.commit_msg([str(message)]) == 0

    def test_the_scan_finds_a_private_file_name(self, staged: Path) -> None:
        _stage(staged, f"{PRIVATE_WORD}.md", "Plain text.\n")
        reason = secret_scan.staged_finding()
        assert reason is not None
        assert "in the name of a file" in reason

    @pytest.mark.parametrize("marker", secret_scan.IN_PROGRESS)
    def test_a_pick_or_revert_under_way_skips_the_index(
        self, staged: Path, marker: str
    ) -> None:
        (staged / ".git" / marker).write_text(_ok(staged, "rev-parse", "HEAD"))
        assert secret_scan.staged_finding() is None

    def test_outside_a_repository_the_scan_allows(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert secret_scan.staged_finding() is None

    def test_a_diff_git_cannot_give_allows(self, staged: Path, monkeypatch):
        real = secret_scan.git

        def fail_diff(args, deadline, where=None):
            return None if "--cached" in args else real(args, deadline, where)

        monkeypatch.setattr(secret_scan, "git", fail_diff)
        assert secret_scan.staged_finding() is None

    def test_git_that_cannot_run_allows(self, staged: Path, monkeypatch) -> None:
        def missing(*args, **kwargs):
            raise OSError("no git")

        monkeypatch.setattr(secret_scan.subprocess, "run", missing)
        assert secret_scan.staged_finding() is None

    def test_a_scan_past_its_deadline_allows(self, staged: Path) -> None:
        assert secret_scan.staged_finding(secret_scan.Deadline(0)) is None

    def test_a_deadline_that_passes_during_the_scan_allows(
        self, staged: Path, monkeypatch
    ) -> None:
        real = secret_scan.git

        def slow(args, deadline, where=None):
            found = real(args, deadline, where)
            if "--cached" in args:
                deadline.end = 0.0
            return found

        monkeypatch.setattr(secret_scan, "git", slow)
        assert secret_scan.staged_finding() is None

    def test_a_file_past_the_file_cap_is_allowed(self, staged: Path, monkeypatch):
        _stage(staged, "a0.py", "def a0():\n    return 0\n")
        monkeypatch.setattr(secret_scan, "SCAN_FILES", 1)
        assert secret_scan.staged_finding() is None
        monkeypatch.setattr(secret_scan, "SCAN_FILES", 2)
        assert secret_scan.staged_finding() is not None

    def test_text_past_the_byte_cap_is_allowed(self, staged: Path, monkeypatch):
        _stage(staged, "a0.py", "x = 0\n" * 200)
        monkeypatch.setattr(secret_scan, "SCAN_BYTES", 400)
        assert secret_scan.staged_finding() is None

    def test_a_patch_with_more_files_than_names_says_a_staged_file(
        self, staged: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(secret_scan, "names_of", lambda listing: [])
        reason = secret_scan.staged_finding()
        assert reason is not None
        assert "to a staged file" in reason


class TestParts:
    """The pieces of the scan, on known text."""

    def test_one_search_finds_the_part_that_holds_the_match(self) -> None:
        patterns = {"word": secret_scan.re.compile("needle")}
        parts = [("a", "hay\nhay"), ("b", "more hay"), ("c", "a needle")]
        assert secret_scan.first_match(parts, patterns) == ("word", "c")
        assert secret_scan.first_match([("a", "hay")], patterns) is None
        assert secret_scan.first_match([], patterns) is None

    def test_a_private_expression_matches_at_the_start_of_each_line(
        self, words: Path
    ) -> None:
        words.write_text("^private$\n(\n")
        patterns = secret_scan.private_words()
        assert len(patterns) == 1
        found = secret_scan.first_match([("m", "plain\nPrivate\nplain")], patterns)
        assert found is not None

    def test_a_missing_list_gives_no_words(self, words: Path) -> None:
        words.unlink()
        assert secret_scan.private_words() == {}

    def test_only_the_lines_of_a_hunk_count_as_added(self) -> None:
        patch = (
            "diff --git a/x b/x\n"
            "+++ b/x\n"
            "@@ -0,0 +1,2 @@\n"
            "+one\n"
            "-gone\n"
            "+two\n"
            "++++ three\n"
            "\\ No newline at end of file\n"
            "diff --git a/y b/y\n"
            "Binary files a/y and b/y differ\n"
        )
        assert secret_scan.added_text(patch) == ["one\ntwo\n+++ three", ""]
        assert secret_scan.added_text("+orphan\n@@ \n+orphan\n") == []

    def test_the_listing_gives_each_name(self) -> None:
        listing = "1\t0\ta.py\0-\t-\tb.bin\0broken\0" + "2\t1\tc d.md\0"
        assert secret_scan.names_of(listing) == ["a.py", "b.bin", "c d.md"]

    def test_a_control_character_in_a_name_shows_as_a_mark(self) -> None:
        assert secret_scan.printable("a\tb\x7fc") == "a?b?c"

    def test_a_comment_line_is_not_read(self) -> None:
        assert secret_scan.message_finding(f"Add b\n# {PRIVATE_WORD}\n") is None
        assert secret_scan.message_finding(f"Add b\n{PRIVATE_WORD}\n") is not None
        semicolon = f"Add b\n; {PRIVATE_WORD}\n# plain\n"
        assert secret_scan.message_finding(semicolon, ";") is None
        assert secret_scan.message_finding(f"Add b\n# {PRIVATE_WORD}\n", ";")
        assert secret_scan.message_finding(f"# {PRIVATE_WORD}\n", "")

    @pytest.mark.parametrize(
        ("value", "char"), [(None, "#"), (";", ";"), ("auto", "#"), ("//", "//")]
    )
    def test_the_comment_character_comes_from_git(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, value, char: str
    ) -> None:
        if value is not None:
            _ok(repo, "config", "core.commentChar", value)
        monkeypatch.chdir(repo)
        assert secret_scan.comment_char() == char

    def test_text_under_the_scissors_line_is_not_read(self) -> None:
        scissors = "# " + "-" * 24 + " >8 " + "-" * 24
        below = f"Add b\n{scissors}\n+{PRIVATE_WORD}\n"
        assert secret_scan.message_finding(below) is None
        above = f"Add b\n{PRIVATE_WORD}\n{scissors}\n"
        assert secret_scan.message_finding(above) is not None


# Text around a match: a word character, a separator, and each character
# that re matches to an ASCII letter under IGNORECASE.
_BEFORE = ["", "x", "_", "9", "-", " ", "é", "İ", "ı", "ſ", "K"]


def _corpus() -> list[str]:
    """Return texts that sit near the edge of each secret pattern."""
    cores = [
        FAKE_TOKEN,
        "github_pat_" + "a" * 22,
        "sk-ant-" + "a" * 20,
        "sk-" + "a1" * 16,
        "sk-proj-" + "a1" * 16,
        "AKIA" + "A1" * 8,
        "AKIA" + "A1" * 8 + "x",
        "xoxb-" + "a" * 10,
        "axoxb-xoxb-" + "1" * 10,
        "eyJ" + "a" * 10 + ".eyJ" + "b" * 10 + ".",
        FAKE_KEY,
        FAKE_PASSWORD,
        "PASS" + "WORD: 'hunter2hunter2'",
        "Api_" + 'Key = "hunter2hunter2"',
        "paſſ" + "word = 'hunter2hunter2'",
        "İpi_" + "key = 'hunter2hunter2'",
        "api_" + "Key='hunter2hunter2'",
        "secret = 'short'",
        "task-" + "a" * 40,
    ]
    return [
        f"{before}{core}{after}"
        for core in cores
        for before in _BEFORE
        for after in ("", " tail", "x")
    ]


class TestFastChecks:
    """Each fast check finds what its plain expression finds, at the same place."""

    @pytest.mark.parametrize("kind", list(secret_scan.SECRETS_SOURCE))
    def test_a_secret_check_matches_its_expression(self, kind: str) -> None:
        plain = re.compile(secret_scan.SECRETS_SOURCE[kind])
        check = secret_scan.SECRETS[kind]
        for text in _corpus():
            expected = plain.search(text)
            found = check.start(text, secret_scan.fold(text))
            assert found == (expected.start() if expected else None), (kind, text)

    @pytest.mark.parametrize(
        "source",
        [
            PRIVATE_WORD,
            "widget\\s*lab",
            "^acme",
            "\\bacme-board",
            "acmex?",
            "a|b",
            "ac",
            "acme{2}",
            "kelvin",
            "mix",
            "sea",
            "(?:acme)",
            "acm[e]",
        ],
    )
    def test_a_private_word_check_matches_its_expression(
        self, words: Path, source: str
    ) -> None:
        words.write_text(f"{source}\n")
        check = secret_scan.private_words()[f"word 1 of the private list {words}"]
        plain = re.compile(source, re.IGNORECASE | re.MULTILINE)
        texts = [
            f"{before}{word}{after}"
            for word in (
                "acme",
                "ACME",
                "AcmeX",
                "ac",
                "acme-board",
                "widget  LAB",
                "aıcme",
                "acmİ",
                "Kcme",
                "Kelvin",
                "mıx",
                "MİX",
                "ſea",
                "b",
            )
            for before in ("", "x ", "\n", "-")
            for after in ("", "corp", "\n")
        ]
        for text in texts:
            expected = plain.search(text)
            found = check.start(text, secret_scan.fold(text))
            assert found == (expected.start() if expected else None), (source, text)

    def test_folding_keeps_the_length(self) -> None:
        text = "İstanbul ı ſ K ß ABC"
        assert len(secret_scan.fold(text)) == len(text)
        assert secret_scan.fold(text).startswith("istanbul i s k")

    @pytest.mark.parametrize(
        ("source", "literal"),
        [
            ("AcmeCorp", "acmecorp"),
            ("^acme\\s*x", "acme"),
            ("\\bwidget lab", "widget lab"),
            ("acmex?", "acme"),
            ("acme+", "acme"),
            ("acm{2}", None),
            ("ac", None),
            ("acme|other", None),
            ("(?x) a c m e", None),
            ("äcme", None),
        ],
    )
    def test_the_literal_start_of_a_private_word(
        self, source: str, literal: str | None
    ) -> None:
        assert secret_scan.literal_start(source) == literal


class TestScanText:
    """``poe scan-text`` reads the text of a pull request or an issue."""

    def test_clean_text_passes(self, tmp_path: Path) -> None:
        body = tmp_path / "body.md"
        body.write_text("## Why\n\nMeasured on a laptop.\n")
        assert secret_scan.scan_text([str(body)]) == 0

    def test_a_private_word_in_a_heading_is_found(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        body = tmp_path / "body.md"
        body.write_text(f"## Measured on {PRIVATE_WORD}\n")
        assert secret_scan.scan_text([str(body)]) == 1
        said = capsys.readouterr().err
        assert "scan-text:" in said and "the repository is public" in said
        assert PRIVATE_WORD not in said.lower()

    def test_a_token_is_found(self, tmp_path: Path) -> None:
        body = tmp_path / "issue.md"
        body.write_text(f"Token {FAKE_TOKEN}\n")
        assert secret_scan.scan_text([str(body)]) == 1

    def test_a_missing_file_fails(self, tmp_path: Path) -> None:
        assert secret_scan.scan_text([str(tmp_path / "gone.md")]) == 2

    def test_no_file_named_fails(self) -> None:
        assert secret_scan.scan_text([]) == 2

    def test_it_runs_as_a_script(self, tmp_path: Path) -> None:
        body = tmp_path / "body.md"
        body.write_text(f"Token {FAKE_TOKEN}\n")
        script = Path(secret_scan.__file__)
        found = subprocess.run(
            ["python3", str(script), str(body)], capture_output=True, text=True
        )
        assert found.returncode == 1

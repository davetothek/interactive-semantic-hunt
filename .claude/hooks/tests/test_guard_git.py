"""Test the git guard: each blocked command beside its nearest allowed one."""

import json
import subprocess
import sys
from pathlib import Path

import guard_git
import pytest
from _common import ALLOW, ASK, DENY

HOOK = Path(guard_git.__file__)


@pytest.mark.parametrize(
    ("command", "kind", "why"),
    [
        # Pushing to the default branch.
        ("git push origin main", DENY, "main"),
        ("git push origin master", DENY, "master"),
        ("git push origin HEAD:main", DENY, "main"),
        ("git push -u origin main", DENY, "main"),
        ("git push origin feature/x", ALLOW, ""),
        ("git push -u origin claude/branch", ALLOW, ""),
        ("git push", ALLOW, ""),
        # Pushing a tag publishes. Outside a repository no tag can be checked.
        ("git push origin v0.2.0", DENY, "cannot find the tag"),
        ("git push origin refs/tags/v1.0.0", DENY, "cannot find the tag"),
        # A tag of the VS Code extension publishes to the Marketplace.
        ("git push origin vscode-v0.2.0", DENY, "cannot find the tag"),
        ("git push origin vscode-fixes", ALLOW, ""),
        ("git push --tags", DENY, "PyPI"),
        ("git push --follow-tags origin main", DENY, ""),
        ("git tag v0.2.0", ALLOW, ""),
        # Force.
        ("git push --force origin feature", DENY, "force"),
        ("git push -f origin feature", DENY, "force"),
        ("git push -fu origin feature", DENY, "force"),
        ("git push --force-with-lease origin feature", ASK, "lease"),
        ("git push --force-with-lease=main origin feature", ASK, "lease"),
        # A redirection is not an argument, and it hides nothing.
        ("git push origin feature/x 2>&1", ALLOW, ""),
        ("git push origin main 2>&1", DENY, "main"),
        ("git push origin feature/x > push.log", ALLOW, ""),
        ("git push --force origin feature > push.log 2>&1", DENY, "force"),
        ("git push origin feature/x 2> /dev/null", ALLOW, ""),
        ("git push 2>/dev/null origin main", DENY, "main"),
        # Discarding work.
        ("git checkout -- src/ish/x.py", DENY, "discards"),
        ("git checkout HEAD -- src/ish/x.py", DENY, "discards"),
        ("git checkout .", DENY, "discards"),
        ("git checkout main", ALLOW, ""),
        ("git checkout -b feature", ALLOW, ""),
        ("git restore src/ish/x.py", DENY, "discards"),
        ("git restore --staged src/ish/x.py", ALLOW, ""),
        ("git restore --staged --worktree src/ish/x.py", DENY, "discards"),
        ("git reset --hard HEAD~1", DENY, "discards"),
        ("git reset HEAD~1", ALLOW, ""),
        ("git reset --soft HEAD~1", ALLOW, ""),
        ("git stash drop", DENY, "stash"),
        ("git stash clear", DENY, "stash"),
        ("git stash", ALLOW, ""),
        ("git stash pop", ALLOW, ""),
        ("git clean -fd", DENY, "clean"),
        ("git clean -n", ALLOW, ""),
        # Dependencies ask.
        ("uv add requests", ASK, "dependency"),
        ("uv remove requests", ASK, "dependency"),
        ("uv pip install requests", ASK, "dependency"),
        ("pip install requests", ASK, "dependency"),
        ("uv sync --dev", ALLOW, ""),
        ("uv run poe check", ALLOW, ""),
        # Not git at all.
        ("ls -la", ALLOW, ""),
        ("echo 'git push origin main'", ALLOW, ""),
        ("", ALLOW, ""),
    ],
)
def test_one_command(command: str, kind: str, why: str, tmp_path: Path) -> None:
    decision = guard_git.judge(command, str(tmp_path))
    assert decision.kind == kind, decision.reason
    assert why.lower() in decision.reason.lower()


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("cd /tmp && git push origin main", DENY),
        ("git fetch; git push origin main", DENY),
        ("git status | cat; git checkout -- x.py", DENY),
        ("GIT_TRACE=1 git push origin main", DENY),
        ("git -C /repo push origin main", DENY),
        ("git fetch && uv add x && git push origin feature", ASK),
        ("cd /tmp && git push origin feature && git status", ALLOW),
        ("git push origin feature\ngit push origin main", DENY),
    ],
)
def test_compound_commands_are_judged_by_segment(command: str, kind: str) -> None:
    assert guard_git.judge(command).kind == kind


def test_an_unbalanced_quote_is_still_judged() -> None:
    assert guard_git.judge("git push origin main 'oops").kind == DENY


def test_deny_beats_ask_beats_allow() -> None:
    assert guard_git.judge("uv add x && git push origin main").kind == DENY
    assert guard_git.judge("ls && uv add x").kind == ASK


def _run(payload: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )


class TestProcess:
    """Verify the exit codes and output Claude Code reads."""

    def test_deny_exits_two_with_reason_on_stderr(self) -> None:
        result = _run(
            {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
        )
        assert result.returncode == 2
        assert "guard_git" in result.stderr
        assert result.stdout == ""

    def test_ask_exits_zero_with_json_decision(self) -> None:
        result = _run({"tool_name": "Bash", "tool_input": {"command": "uv add x"}})
        assert result.returncode == 0
        output = json.loads(result.stdout)["hookSpecificOutput"]
        assert output["permissionDecision"] == "ask"
        assert "dependency" in output["permissionDecisionReason"]

    def test_allow_exits_zero_silently(self) -> None:
        result = _run({"tool_name": "Bash", "tool_input": {"command": "git status"}})
        assert result.returncode == 0
        assert result.stdout == ""

    def test_another_tool_is_ignored(self) -> None:
        result = _run(
            {"tool_name": "Edit", "tool_input": {"command": "git push origin main"}}
        )
        assert result.returncode == 0

    def test_garbage_input_allows(self) -> None:
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert result.stdout == ""


def _git(where: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(where), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _commit(where: Path, version: str) -> None:
    (where / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
    _git(where, "add", "pyproject.toml")
    _git(where, "commit", "-q", "-m", f"Release {version}")


@pytest.fixture
def released(tmp_path: Path) -> Path:
    """Return a clone whose origin/main holds the commit tagged v1.2.3."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    _git(clone, "config", "user.email", "test@example.com")
    _git(clone, "config", "user.name", "Test")
    _git(clone, "switch", "-q", "-c", "main")
    _commit(clone, "1.2.3")
    _git(clone, "tag", "v1.2.3")
    _git(clone, "push", "-q", "origin", "main")
    _git(clone, "fetch", "-q", "origin")
    return clone


class TestReleaseTagPush:
    """A release tag on origin/main may be pushed. Nothing else that tags."""

    def test_merged_release_tag_is_allowed(self, released: Path) -> None:
        decision = guard_git.judge("git push origin v1.2.3", str(released))
        assert decision.kind == ALLOW, decision.reason

    def test_a_redirection_does_not_count_as_an_argument(self, released: Path) -> None:
        for command in (
            "git push origin v1.2.3 2>&1",
            "git push origin v1.2.3 > push.log 2>&1",
            "git push origin v1.2.3 2> /dev/null",
        ):
            decision = guard_git.judge(command, str(released))
            assert decision.kind == ALLOW, (command, decision.reason)

    def test_a_second_tag_after_a_redirection_is_denied(self, released: Path) -> None:
        decision = guard_git.judge("git push origin v1.2.3 2>&1 v1.2.4", str(released))
        assert decision.kind == DENY

    def test_full_tag_ref_is_allowed(self, released: Path) -> None:
        decision = guard_git.judge("git push origin refs/tags/v1.2.3", str(released))
        assert decision.kind == ALLOW, decision.reason

    def test_tag_not_on_main_is_denied(self, released: Path) -> None:
        _git(released, "switch", "-q", "-c", "release/1.2.4")
        _commit(released, "1.2.4")
        _git(released, "tag", "v1.2.4")
        decision = guard_git.judge("git push origin v1.2.4", str(released))
        assert decision.kind == DENY
        assert "not on origin/main" in decision.reason

    def test_tag_that_misnames_the_version_is_denied(self, released: Path) -> None:
        _git(released, "tag", "v1.2.4")
        decision = guard_git.judge("git push origin v1.2.4", str(released))
        assert decision.kind == DENY
        assert "does not declare version 1.2.4" in decision.reason

    def test_missing_tag_is_denied(self, released: Path) -> None:
        decision = guard_git.judge("git push origin v9.9.9", str(released))
        assert decision.kind == DENY
        assert "cannot find the tag" in decision.reason.lower()

    @pytest.mark.parametrize(
        "command",
        [
            "git push origin v1.2.3 feature",
            "git push origin v1.2.3 v1.2.3",
            "git push upstream v1.2.3",
            "git push --tags origin",
            "git push --follow-tags origin v1.2.3",
        ],
    )
    def test_anything_beside_one_tag_to_origin_is_denied(
        self, released: Path, command: str
    ) -> None:
        decision = guard_git.judge(command, str(released))
        assert decision.kind == DENY
        assert "PyPI" in decision.reason

    @pytest.mark.parametrize(
        "tag",
        ["v1.2", "v1.2.3-rc1", "refs/tags/latest", "vscode-v1.2", "vscode-v1.2.3b"],
    )
    def test_a_tag_that_is_not_a_release_is_denied(
        self, released: Path, tag: str
    ) -> None:
        decision = guard_git.judge(f"git push origin {tag}", str(released))
        assert decision.kind == DENY
        assert "not a release tag" in decision.reason

    def test_dash_c_names_the_repository(self, released: Path) -> None:
        command = f"git -C {released} push origin v1.2.3"
        decision = guard_git.judge(command, str(released.parent))
        assert decision.kind == ALLOW, decision.reason

    def test_a_cd_before_the_push_is_denied(self, released: Path) -> None:
        command = f"cd {released} && git push origin v1.2.3"
        decision = guard_git.judge(command, str(released))
        assert decision.kind == DENY
        assert "cd" in decision.reason

    def test_git_that_cannot_run_is_denied(
        self, released: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*_args: object, **_kwargs: object) -> None:
            raise OSError("no git")

        monkeypatch.setattr(guard_git.subprocess, "run", broken)
        decision = guard_git.judge("git push origin v1.2.3", str(released))
        assert decision.kind == DENY

    def test_the_process_reads_cwd_from_its_input(self, released: Path) -> None:
        result = _run(
            {
                "tool_name": "Bash",
                "cwd": str(released),
                "tool_input": {"command": "git push origin v1.2.3"},
            }
        )
        assert result.returncode == 0, result.stderr


def _commit_extension(where: Path, manifest: str) -> None:
    file = where / "contrib" / "vscode" / "package.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(manifest)
    _git(where, "add", "contrib/vscode/package.json")
    _git(where, "commit", "-q", "-m", "Release the extension")


@pytest.fixture
def extension(released: Path) -> Path:
    """Return a clone whose origin/main holds the commit tagged vscode-v0.2.0."""
    _commit_extension(released, '{"name": "ish", "version": "0.2.0"}')
    _git(released, "tag", "vscode-v0.2.0")
    _git(released, "push", "-q", "origin", "main")
    _git(released, "fetch", "-q", "origin")
    return released


class TestExtensionTagPush:
    """A tag of the VS Code extension publishes to the Marketplace.

    The name ``vscode-v0.2.0`` did not read as a tag, so a push of one
    passed with no check.
    """

    def test_merged_extension_tag_is_allowed(self, extension: Path) -> None:
        for target in ("vscode-v0.2.0", "refs/tags/vscode-v0.2.0"):
            decision = guard_git.judge(f"git push origin {target}", str(extension))
            assert decision.kind == ALLOW, (target, decision.reason)

    def test_tag_not_on_main_is_denied(self, extension: Path) -> None:
        _git(extension, "switch", "-q", "-c", "next-extension")
        _commit_extension(extension, '{"name": "ish", "version": "0.3.0"}')
        _git(extension, "tag", "vscode-v0.3.0")
        decision = guard_git.judge("git push origin vscode-v0.3.0", str(extension))
        assert decision.kind == DENY
        assert "not on origin/main" in decision.reason

    def test_tag_that_misnames_the_version_is_denied(self, extension: Path) -> None:
        _git(extension, "tag", "vscode-v0.3.0")
        decision = guard_git.judge("git push origin vscode-v0.3.0", str(extension))
        assert decision.kind == DENY
        assert "contrib/vscode/package.json" in decision.reason
        assert "does not declare version 0.3.0" in decision.reason

    def test_the_version_of_the_package_does_not_count(self, extension: Path) -> None:
        """pyproject.toml declares 1.2.3, which is no version of the extension."""
        _git(extension, "tag", "vscode-v1.2.3")
        decision = guard_git.judge("git push origin vscode-v1.2.3", str(extension))
        assert decision.kind == DENY
        assert "does not declare version 1.2.3" in decision.reason

    @pytest.mark.parametrize(
        "manifest", ["not json", '["0.4.0"]', '{"version": 4}', '{"name": "ish"}']
    )
    def test_a_manifest_with_no_version_is_denied(
        self, extension: Path, manifest: str
    ) -> None:
        _commit_extension(extension, manifest)
        _git(extension, "tag", "vscode-v0.4.0")
        _git(extension, "push", "-q", "origin", "main")
        _git(extension, "fetch", "-q", "origin")
        decision = guard_git.judge("git push origin vscode-v0.4.0", str(extension))
        assert decision.kind == DENY
        assert "does not declare version 0.4.0" in decision.reason

    def test_a_tree_with_no_extension_is_denied(self, released: Path) -> None:
        _git(released, "tag", "vscode-v1.2.3")
        decision = guard_git.judge("git push origin vscode-v1.2.3", str(released))
        assert decision.kind == DENY
        assert "does not declare version 1.2.3" in decision.reason

    def test_an_extension_tag_goes_alone(self, extension: Path) -> None:
        decision = guard_git.judge(
            "git push origin vscode-v0.2.0 v1.2.3", str(extension)
        )
        assert decision.kind == DENY
        assert "Marketplace" in decision.reason


def _commit_text(
    where: Path, name: str, text: str, message: str = "Add a file"
) -> None:
    (where / name).write_text(text)
    _git(where, "add", name)
    _git(where, "commit", "-q", "-m", message)


# Each secret is built from parts, so this file holds none whole.
FAKE_TOKEN = "gh" + "p_" + "a1B2" * 9
FAKE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"


class TestContentOfAPush:
    """The repository is public, and a push once carried internal names."""

    @pytest.fixture(autouse=True)
    def words(self, tmp_path: Path, monkeypatch) -> Path:
        listed = tmp_path / "private-words"
        listed.write_text("# names that stay inside\nacme-board\n\nproject\\s*x\n(\n")
        monkeypatch.setenv("ISH_PRIVATE_WORDS", str(listed))
        return listed

    @pytest.fixture
    def branch(self, released: Path) -> Path:
        _git(released, "switch", "-q", "-c", "feature")
        return released

    def judge(self, where: Path, command: str = "git push -u origin feature"):
        return guard_git.judge(command, str(where))

    def test_a_clean_branch_is_allowed(self, branch: Path) -> None:
        _commit_text(branch, "a.py", "def a():\n    return 1\n")
        assert self.judge(branch).kind == ALLOW

    @pytest.mark.parametrize(
        ("text", "kind"),
        [
            (f"TOKEN = '{FAKE_TOKEN}'\n", "GitHub token"),
            (f"{FAKE_KEY}\n", "private key"),
            ("pass" + "word = 'hunter2hunter2'\n", "password"),
        ],
    )
    def test_a_secret_in_an_added_line_is_denied(
        self, branch: Path, text: str, kind: str
    ) -> None:
        _commit_text(branch, "a.py", text)
        decision = self.judge(branch)
        assert decision.kind == DENY
        assert kind in decision.reason
        assert FAKE_TOKEN not in decision.reason

    def test_a_private_word_is_denied_in_any_case(self, branch: Path) -> None:
        _commit_text(branch, "a.md", "The ACME-Board spec.\n")
        decision = self.judge(branch)
        assert decision.kind == DENY
        assert "word 2 of the private list" in decision.reason

    def test_a_private_word_in_a_message_is_denied(self, branch: Path) -> None:
        _commit_text(branch, "a.md", "Plain text.\n", "Measure on Project  X")
        assert self.judge(branch).kind == DENY

    @pytest.mark.parametrize(
        "message",
        [
            "Add a file\n\n- Measure on the acme-board\n- Keep the rest",
            "Add a file\n\n    project x holds the numbers\n",
            "Add a file\n\n * a bullet that names Project X",
        ],
        ids=["dash bullet", "indented line", "star bullet"],
    )
    def test_each_line_of_a_message_is_read(self, branch: Path, message: str) -> None:
        """A diff filter dropped a message line that starts with a dash or a space."""
        _commit_text(branch, "a.md", "Plain text.\n", message)
        commit = _git(branch, "rev-parse", "--short", "HEAD")
        decision = self.judge(branch)
        assert decision.kind == DENY
        assert f"Commit {commit} adds word" in decision.reason

    def test_a_clean_message_with_bullets_is_allowed(self, branch: Path) -> None:
        message = "Add a file\n\n- Measure on a laptop\n    with an indent\n"
        _commit_text(branch, "a.md", "Plain text.\n", message)
        assert self.judge(branch).kind == ALLOW

    def test_a_removed_line_is_not_judged(self, released: Path) -> None:
        _commit_text(released, "a.md", "acme-board\n")
        _git(released, "push", "-q", "origin", "main")
        _git(released, "fetch", "-q", "origin")
        _git(released, "switch", "-q", "-c", "feature")
        _commit_text(released, "a.md", "neutral\n")
        assert self.judge(released).kind == ALLOW

    def test_the_source_of_a_refspec_is_read(self, branch: Path) -> None:
        _commit_text(branch, "a.md", "acme-board\n")
        _git(branch, "switch", "-q", "main")
        command = "git push origin feature:other"
        assert self.judge(branch, command).kind == DENY

    def test_a_bare_push_reads_the_branch_checked_out(self, branch: Path) -> None:
        _commit_text(branch, "a.md", "acme-board\n")
        assert self.judge(branch, "git push").kind == DENY

    def test_no_list_still_finds_a_secret(self, branch: Path, monkeypatch) -> None:
        monkeypatch.setenv("ISH_PRIVATE_WORDS", str(branch / "absent"))
        _commit_text(branch, "a.md", "acme-board\n")
        assert self.judge(branch).kind == ALLOW
        _commit_text(branch, "b.py", f"{FAKE_KEY}\n")
        assert self.judge(branch).kind == DENY

    def test_a_push_git_cannot_read_is_allowed(self, tmp_path: Path) -> None:
        """A broken check must never stop the work it guards."""
        assert self.judge(tmp_path).kind == ALLOW

    def test_a_scan_that_cannot_run_is_allowed(self, branch: Path, monkeypatch) -> None:
        def fail(*args, **kwargs):
            raise OSError("no git")

        _commit_text(branch, "a.md", "acme-board\n")
        monkeypatch.setattr(guard_git.subprocess, "run", fail)
        assert self.judge(branch).kind == ALLOW

    def test_the_default_list_is_outside_the_repository(self) -> None:
        repository = Path(guard_git.__file__).resolve().parents[2]
        assert repository not in guard_git.PRIVATE_WORDS.parents

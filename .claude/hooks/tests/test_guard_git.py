"""Test the git guard: each blocked command beside its nearest allowed one."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import _guard_git as guard_git
import pytest
import secret_scan
from _common import ALLOW, ASK, DENY, WARN

# The script that Claude Code runs. It imports the rules from _guard_git.
HOOK = Path(guard_git.__file__).with_name("guard_git.py")

# A repository on GitHub, and the endpoint of its refs.
REPO = "repos/OWNER/REPO"
REFS = f"{REPO}/git/refs"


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
        ("git push origin HEAD:refs/heads/main", DENY, "main"),
        ("git push origin refs/heads/main", DENY, "main"),
        ("git push origin HEAD:refs/heads/feature", ALLOW, ""),
        ("git push --all origin", DENY, "--all"),
        ("git push --mirror origin", DENY, "--mirror"),
        ("git push --push-option ci.skip origin main", DENY, "main"),
        ("git push -o ci.skip origin feature/x", ALLOW, ""),
        # A git command after a shell word, or inside a subshell.
        ("if true; then git push origin main; fi", DENY, "main"),
        ("for b in a; do git push origin main; done", DENY, "main"),
        ("if git push origin main; then echo ok; fi", DENY, "main"),
        ("{ git push origin main; }", DENY, "main"),
        ("! git push origin main", DENY, "main"),
        ("(git push origin main)", DENY, "main"),
        ("(cd sub && git push origin main) && ls", DENY, "main"),
        ("if git diff --quiet; then git push origin feature/x; fi", ALLOW, ""),
        ("(cd sub && git status)", ALLOW, ""),
        # A shift inside arithmetic is no heredoc.
        ("x=$((1<<2))\ngit push origin main", DENY, "main"),
        ("(( x << 2 ))\ngit push origin main", DENY, "main"),
        ('echo "$((1<<2))"\ngit push origin main', DENY, "main"),
        ("x=$((1<<2))\ngit push origin feature/x", ALLOW, ""),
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
        ("git push origin +feature", DENY, "force"),
        ("git push origin +HEAD:feature", DENY, "force"),
        ("git push --force-with-lease origin feature", ASK, "lease"),
        ("git push --force-with-lease=main origin feature", ASK, "lease"),
        # A redirection is not an argument, and it hides nothing.
        ("git push origin feature/x 2>&1", ALLOW, ""),
        ("git push origin main 2>&1", DENY, "main"),
        ("git push origin feature/x > push.log", ALLOW, ""),
        ("git push --force origin feature > push.log 2>&1", DENY, "force"),
        ("git push origin feature/x 2> /dev/null", ALLOW, ""),
        ("git push 2>/dev/null origin main", DENY, "main"),
        ("git push origin main &> push.log", DENY, "main"),
        ("git push origin feature/x &>/dev/null", ALLOW, ""),
        # A separator inside parentheses does not end the command.
        ("echo $(git rev-parse HEAD; date) && git push origin main", DENY, "main"),
        ("diff <(git show a:x; echo) <(git show b:x) | head", ALLOW, ""),
        ("FOO=1", ALLOW, ""),
        # Discarding work.
        ("git checkout -- src/ish/x.py", DENY, "discards"),
        ("git checkout HEAD -- src/ish/x.py", DENY, "discards"),
        ("git checkout .", DENY, "discards"),
        ("git checkout main", ALLOW, ""),
        ("git checkout main --", ALLOW, ""),
        ("git checkout HEAD~1 --", ALLOW, ""),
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
        ("git clean --force", DENY, "clean"),
        ("git clean -n", ALLOW, ""),
        # Only the user makes the repository public.
        ("gh repo edit --visibility public", DENY, "Only the user"),
        ("gh repo edit OWNER/REPO --visibility=public", DENY, "Only the user"),
        (
            "gh repo edit --visibility Public --accept-visibility-change-consequences",
            DENY,
            "Only the user",
        ),
        ("gh repo create x --public", DENY, "Only the user"),
        ("gh repo create x --private --public", DENY, "Only the user"),
        ("gh repo create x --private", ALLOW, ""),
        ("gh repo create x --internal", ALLOW, ""),
        ("gh repo edit --visibility private", ALLOW, ""),
        ("gh repo edit --description public", ALLOW, ""),
        ("gh repo edit --description x", ALLOW, ""),
        ("gh api -X PATCH repos/OWNER/REPO -F private=false", DENY, "Only the user"),
        (
            "gh api -X PATCH repos/OWNER/REPO -f visibility=public",
            DENY,
            "Only the user",
        ),
        ("gh api repos/OWNER/REPO --raw-field=private=false", DENY, "Only the user"),
        ("gh api repos/OWNER/REPO -fprivate=false -X PATCH", DENY, "Only the user"),
        ("gh api -X PATCH repos/OWNER/REPO -F private=true", ALLOW, ""),
        ("gh api -X PATCH repos/OWNER/REPO -f visibility=private", ALLOW, ""),
        ("gh api -X PATCH repos/OWNER/REPO -f description=x", ALLOW, ""),
        ("gh api -X PATCH repos/OWNER/REPO -f", ALLOW, ""),
        # Dependencies ask.
        ("uv add requests", ASK, "dependency"),
        ("uv remove requests", ASK, "dependency"),
        ("uv pip install requests", ASK, "dependency"),
        ("pip install requests", ASK, "dependency"),
        ("uv pip sync requirements.txt", ASK, "dependency"),
        ("uv pip list", ALLOW, ""),
        ("uv pip show requests", ALLOW, ""),
        ("uv pip freeze | head", ALLOW, ""),
        ("uv sync --dev", ALLOW, ""),
        ("uv run poe check", ALLOW, ""),
        # A gh api write that moves a branch with no push, beside a GET of
        # the same path.
        (f"gh api -X PATCH {REFS}/heads/main -f sha=abc", DENY, "gh api"),
        (f"gh api --method=PATCH /{REFS}/heads/main -f sha=abc", DENY, "gh api"),
        (f"gh api --method DELETE {REFS}/heads/x", DENY, "gh api"),
        (f"gh api -XDELETE {REFS}/heads/x", DENY, "gh api"),
        (f"gh api {REFS}/heads/main -f sha=abc", DENY, "gh api"),
        (f"gh api {REFS} -F ref=refs/heads/x -F sha=abc", DENY, "gh api"),
        (f"gh api {REFS}/heads/main --input ref.json", DENY, "gh api"),
        (f"gh api --raw-field=sha=abc {REPO}/git/ref/heads/main", DENY, "gh api"),
        (f"gh api {REFS}/heads/main --input - <<'EOF'\n{{}}\nEOF", DENY, "gh api"),
        (f"gh api {REPO}/issues --input - <<'EOF'\n{{}}\nEOF", ALLOW, ""),
        (f"gh api https://api.github.com/{REFS}/heads/main -X PATCH", DENY, ""),
        (f"gh api api/v3/{REFS}/heads/main -X PATCH", DENY, "gh api"),
        ("gh api repos/{owner}/{repo}/git/refs/heads/main -X PATCH", DENY, ""),
        (f"gh api -H 'Accept: x' -X PATCH {REFS}/heads/main 2>&1", DENY, ""),
        (f"cd /tmp && gh api -X PATCH {REFS}/heads/main", DENY, "gh api"),
        # The shell drops a comment, so its method counts for nothing.
        (f"gh api -X PATCH {REFS}/heads/main -f sha=abc # -X GET", DENY, "gh api"),
        (f"gh api -X PATCH {REFS}/heads/main -f sha=abc;# -X GET", DENY, "gh api"),
        (f"gh api -X PATCH {REFS}/heads/main '#' -X GET", DENY, "gh api"),
        (f"gh api {REFS}/heads/main # -X PATCH", ALLOW, ""),
        (f"gh api {REFS}/heads/main", ALLOW, ""),
        (f"gh api -X GET {REFS}/heads/main", ALLOW, ""),
        (f"gh api -X get {REFS}/heads/main", ALLOW, ""),
        # A write method counts wherever it stands.
        (f"gh api --method PATCH -X GET {REFS}/heads/main", DENY, "gh api"),
        (f"gh api -X GET {REFS}/heads/main -X PATCH", DENY, "gh api"),
        (f"gh api -X GET -X get {REFS}/heads/main", ALLOW, ""),
        # Inside $'...' a backslash escapes a quote, so the comment stays one.
        (f"gh api -X PATCH {REFS}/heads/main -f a=$'\\'' # -X GET", DENY, "gh api"),
        (f"gh api -X PATCH {REFS}/heads/main -f a='\\' # -X GET", DENY, "gh api"),
        (f"gh api {REFS}/heads/main -H $'a\\'b' # -X PATCH", ALLOW, ""),
        ("git restore src/x.py $'\\'' # --staged", DENY, "discards"),
        ("git restore --staged src/x.py $'\\'' # x", ALLOW, ""),
        ("git restore --staged \"$'\" # '", ALLOW, ""),
        (f"gh api -X GET {REFS} -f per_page=100", ALLOW, ""),
        (f"gh api --paginate {REFS}/heads --jq '.[].ref'", ALLOW, ""),
        (f"gh api {REPO}/git/ref/heads/main?x=1", ALLOW, ""),
        (f"gh api -X POST {REPO}/merges -f base=main -f head=x", DENY, "gh api"),
        (f"gh api {REPO}/merges -f base=main -f head=x", DENY, "gh api"),
        (f"gh api {REPO}/merges", ALLOW, ""),
        (f"gh api -X PUT {REPO}/pulls/7/merge", DENY, "gh api"),
        (f"gh api {REPO}/pulls/7/merge -f merge_method=merge", DENY, "gh api"),
        (f"gh api {REPO}/pulls/7/merge", ALLOW, ""),
        (f"gh api -X PUT {REPO}/branches/main/protection --input p.json", DENY, ""),
        (f"gh api -X DELETE {REPO}/branches/main/protection", DENY, "gh api"),
        (f"gh api -X POST {REPO}/branches/a/b/protection/enforce_admins", DENY, ""),
        (f"gh api {REPO}/branches/main/protection", ALLOW, ""),
        (f"gh api {REPO}/branches/main/protection/enforce_admins", ALLOW, ""),
        # A write to another endpoint, and the gh commands of the workflow.
        (f"gh api -X POST {REPO}/issues -f title=x", ALLOW, ""),
        (f"gh api {REPO}/pulls/7/comments -f body=x", ALLOW, ""),
        (f"gh api -X PATCH {REPO}/pulls/7 -f title=x", ALLOW, ""),
        (f"gh api -X POST {REPO}/merge-queue -f x=y", ALLOW, ""),
        ("gh api", ALLOW, ""),
        ("gh pr merge 7 --merge", ALLOW, ""),
        ("gh pr update-branch 7", ALLOW, ""),
        ("gh pr create --body-file - < body.md", ALLOW, ""),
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


class TestLongArgument:
    """shlex took 391 ms over a 200 KB argument of a command it never judges."""

    TEXT = "x" * 200_000

    def test_a_command_that_is_not_judged_skips_the_split(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        split: list[str] = []
        monkeypatch.setattr(guard_git.shlex, "split", split.append)
        assert guard_git.judge(f"echo '{self.TEXT}'").kind == ALLOW
        assert split == []

    def test_deep_substitutions_take_linear_time(self) -> None:
        """A test of each stack entry per character took 13.3 s on 200 KB."""
        nested = "$(" * 20_000
        start = time.perf_counter()
        allowed = guard_git.judge(f"echo {nested}", "/")
        denied = guard_git.judge(f"git push origin main\necho {nested}", "/")
        elapsed = time.perf_counter() - start
        assert allowed.kind == ALLOW
        assert denied.kind == DENY
        assert elapsed < 2, f"{elapsed:.2f} s"

    def test_a_judged_command_with_it_is_still_judged(self) -> None:
        command = f"git push origin main -o '{self.TEXT}'"
        assert guard_git.judge(command).kind == DENY
        command = f"git push origin feature/x -o '{self.TEXT}'"
        assert guard_git.judge(command, "/").kind == ALLOW


def test_deny_beats_ask_beats_allow() -> None:
    assert guard_git.judge("uv add x && git push origin main").kind == DENY
    assert guard_git.judge("ls && uv add x").kind == ASK


PUSH = "git push origin main"
FORCE = "git push --force origin feature"


class TestHeredoc:
    """The guard drops each heredoc body, because a body is text.

    A commit message or an issue body that names a git command is text.
    A command after the body, or beside the operator, is still judged.
    """

    @pytest.mark.parametrize(
        "command",
        [
            f"git commit -F - <<'MSG'\nAdd b\n\n{PUSH}\nMSG",
            f'git commit -F - <<"MSG"\nAdd b\n\n{FORCE}\nMSG',
            f"git commit -F - <<-'MSG'\n\tAdd b\n\t{PUSH}\n\tMSG",
            f"git commit -F - <<'MSG'\nAdd b\n{PUSH}\nMSG\r\n",
            f"git commit --file=- <<'MSG' 2>&1\nAdd b\n{PUSH}\nMSG",
            f"git commit -F- <<'MSG'\nAdd b\n{PUSH}\nMSG",
            f"git tag -a v1 -F- <<'MSG'\n{PUSH}\nMSG",
            f"gh pr create --body-file=- <<'EOF'\n{PUSH}\nEOF",
            f"gh issue create -F- <<'EOF'\n{PUSH}\nEOF",
            f"git commit -F - <<'MSG' > /dev/null\nAdd b\n{PUSH}\nMSG",
            f"git tag -a v1 --file=- <<'MSG'\n{PUSH}\nMSG",
            f"gh pr create --body-file - <<'EOF'\n{PUSH} && {FORCE}\nEOF",
            f"gh issue create -F - <<'EOF'\n{PUSH}\nEOF",
            f"gh issue create --body \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\" -l bug",
            f"gh api repos/o/r/issues --input=- <<'EOF'\n{PUSH}\nEOF",
            f"gh issue create --title x --body \"$(cat <<'EOF'\n{FORCE}\nEOF\n)\"",
            f"gh release create v1 -t \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"git push origin feature/x && git commit -F - <<'MSG'\n{PUSH}\nMSG",
            f"git commit -m \"$(cat <<'EOF'\nAdd b\n\n{PUSH}\nEOF\n)\"",
            f"git commit -m \"$(cat <<'EOF'\nAdd b\n{FORCE}; git stash drop\nEOF\n)\"",
            f"gh pr create --body=\"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"cat > notes.md <<'EOF'\n{PUSH}\nEOF",
            f"cat <<EOF | tee notes.md\n{PUSH} && {FORCE}\nEOF",
            f"python3 - <<'EOF'\nprint('{PUSH}')\nEOF",
            f"git commit -F - <<-'MSG'\n\tAdd b\n\t{PUSH}\n\tMSG\ngit status",
            # A body with no delimiter line runs to the end, as in bash.
            f"cat <<'A' <<'B'\nx\n{PUSH}",
        ],
    )
    def test_a_body_is_allowed(self, command: str, tmp_path: Path) -> None:
        decision = guard_git.judge(command, str(tmp_path))
        assert decision.kind == ALLOW, decision.reason

    @pytest.mark.parametrize(
        "command",
        [
            f"git commit -F - <<'MSG'\ntext\nMSG\n{PUSH}",
            f"git commit -F - <<'MSG' && {PUSH}\ntext\nMSG",
            f"gh pr create --body \"$(cat <<'EOF'\nx\nEOF\n)\" && {PUSH}",
            f"cat <<'A' <<'B'\nx\nA\ny\nB\n{PUSH}",
            f"echo hi # it's\n{PUSH}",
        ],
    )
    def test_a_command_beside_the_body_is_judged(
        self, command: str, tmp_path: Path
    ) -> None:
        assert guard_git.judge(command, str(tmp_path)).kind == DENY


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

    def test_warn_exits_zero_with_a_note_for_claude(self, tmp_path: Path) -> None:
        where = tmp_path / "clone"
        _git(tmp_path, "init", "-q", "-b", "main", str(where))
        _with_hooks(where)
        _git(where, "config", "core.hooksPath", ".githooks")
        _git(where, "switch", "-q", "--orphan", "old")
        result = _run(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "git commit -m x"},
                "cwd": str(where),
            }
        )
        assert result.returncode == 0, result.stderr
        output = json.loads(result.stdout)["hookSpecificOutput"]
        assert "permissionDecision" not in output
        assert "scan" in output["additionalContext"]
        assert result.stderr == ""

    def test_allow_exits_zero_silently(self) -> None:
        result = _run({"tool_name": "Bash", "tool_input": {"command": "git status"}})
        assert result.returncode == 0
        assert result.stdout == ""

    @pytest.mark.parametrize("tool_input", [None, "git push origin main", {}])
    def test_an_input_with_no_command_allows(self, tool_input: object) -> None:
        result = _run({"tool_name": "Bash", "tool_input": tool_input})
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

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


# The files that the hook script loads.
_HOOK_FILES = ("guard_git.py", "_guard_git.py", "_common.py", "secret_scan.py")


def _copy_of_the_hook(where: Path) -> Path:
    """Copy the hook script and each module it loads to *where*."""
    where.mkdir()
    for name in _HOOK_FILES:
        (where / name).write_bytes((HOOK.parent / name).read_bytes())
    return where / "guard_git.py"


def _run_copy(script: Path, command: str) -> subprocess.CompletedProcess:
    """Run a copy of the hook in an environment that lets Python write bytecode."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX")
    }
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    return subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


class TestBytecodeCache:
    """The script imports the rules, so Python keeps their bytecode.

    Python compiles a script on each run, which cost 6.5 ms for each Bash
    command. A cache that Python cannot write must not change a decision.
    """

    def test_the_rules_load_from_the_cache(self, tmp_path: Path) -> None:
        script = _copy_of_the_hook(tmp_path / "hooks")
        assert _run_copy(script, "ls -la").returncode == 0
        cached = list((script.parent / "__pycache__").glob("_guard_git.*.pyc"))
        assert cached, "Python wrote no bytecode for _guard_git"
        assert _run_copy(script, PUSH).returncode == 2

    @pytest.mark.parametrize("blocked", ["file", "read-only directory"])
    def test_a_cache_python_cannot_write_still_judges(
        self, tmp_path: Path, blocked: str
    ) -> None:
        script = _copy_of_the_hook(tmp_path / "hooks")
        cache = script.parent / "__pycache__"
        if blocked == "file":
            cache.write_text("")
        else:
            cache.mkdir()
            cache.chmod(0o555)
        try:
            denied = _run_copy(script, PUSH)
            allowed = _run_copy(script, "git status")
        finally:
            if cache.is_dir():
                cache.chmod(0o755)
        assert denied.returncode == 2, denied.stderr
        assert "guard_git" in denied.stderr
        assert allowed.returncode == 0, allowed.stderr
        assert allowed.stdout == ""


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

    def test_a_cd_the_guard_cannot_resolve_is_denied(self, released: Path) -> None:
        command = 'cd "$REPO" && git push origin v1.2.3'
        decision = guard_git.judge(command, str(released))
        assert decision.kind == DENY
        assert "cd" in decision.reason

    def test_a_cd_to_a_literal_path_is_resolved(self, released: Path) -> None:
        for path in (str(released), released.name):
            command = f"cd {path} && git push origin v1.2.3"
            decision = guard_git.judge(command, str(released.parent))
            assert decision.kind == ALLOW, (path, decision.reason)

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


class TestPushOfTheBranchCheckedOut:
    """A bare push, or a push of HEAD, writes the branch checked out."""

    @pytest.mark.parametrize(
        "command",
        [
            "git push",
            "git push origin",
            "git push -u origin HEAD",
            "git push 2>&1",
            "git push origin -o ci.skip",
        ],
    )
    def test_on_main_it_is_denied(self, released: Path, command: str) -> None:
        decision = guard_git.judge(command, str(released))
        assert decision.kind == DENY
        assert "Pushing to main" in decision.reason

    @pytest.mark.parametrize(
        "command",
        ["git push", "git push origin", "git push -u origin HEAD", "git push -o x"],
    )
    def test_on_a_feature_branch_it_is_allowed(
        self, released: Path, command: str
    ) -> None:
        _git(released, "switch", "-q", "-c", "feature")
        decision = guard_git.judge(command, str(released))
        assert decision.kind == ALLOW, decision.reason

    def test_head_to_another_branch_is_allowed(self, released: Path) -> None:
        decision = guard_git.judge("git push origin HEAD:feature", str(released))
        assert decision.kind == ALLOW, decision.reason

    def test_a_detached_head_is_allowed(self, released: Path) -> None:
        _git(released, "switch", "-q", "--detach")
        decision = guard_git.judge("git push origin HEAD", str(released))
        assert decision.kind == ALLOW, decision.reason

    def test_a_cd_to_a_literal_path_is_resolved(self, released: Path) -> None:
        for path in (str(released), released.name, f"{released}/../clone"):
            command = f"cd {path} && git push"
            decision = guard_git.judge(command, str(released.parent))
            assert decision.kind == DENY, path

    @pytest.mark.parametrize("path", ['"$REPO"', "~/clone", "-", "`pwd`"])
    def test_after_another_cd_the_branch_is_unknown(
        self, released: Path, path: str
    ) -> None:
        decision = guard_git.judge(f"cd {path} && git push", str(released))
        assert decision.kind == ALLOW, decision.reason

    def test_a_cd_inside_a_subshell_ends_at_its_parenthesis(
        self, released: Path
    ) -> None:
        """The push after the subshell runs in the worktree, on a branch."""
        worktree = released.parent / "worktree"
        _git(released, "worktree", "add", "-q", "-b", "feature", str(worktree))
        inside = f"(cd {released} && git push)"
        decision = guard_git.judge(inside, str(worktree))
        assert decision.kind == DENY
        assert "Pushing to main" in decision.reason
        after = f"(cd {released} && git status) && git push"
        decision = guard_git.judge(after, str(worktree))
        assert decision.kind == ALLOW, decision.reason

    def test_a_lone_parenthesis_closes_nothing(self, released: Path) -> None:
        decision = guard_git.judge(f"cd {released}\n)\ngit push", "/")
        assert decision.kind == DENY

    def test_after_pushd_the_branch_is_unknown(self, released: Path) -> None:
        decision = guard_git.judge(f"pushd {released} && git push", str(released))
        assert decision.kind == ALLOW, decision.reason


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

    def test_a_push_after_a_cd_is_scanned(self, branch: Path) -> None:
        """Agents write cd <repo> && git push. The scan must still run."""
        command = f"cd {branch} && git push -u origin feature"
        _commit_text(branch, "a.py", "def a():\n    return 1\n")
        assert self.judge(branch.parent, command).kind == ALLOW
        _commit_text(branch, "b.py", f"{FAKE_KEY}\n")
        decision = self.judge(branch.parent, command)
        assert decision.kind == DENY
        assert "private key" in decision.reason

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
        assert repository not in secret_scan.PRIVATE_WORDS.parents

    def test_a_private_file_name_is_denied(self, branch: Path) -> None:
        _commit_text(branch, "acme-board.md", "Plain text.\n")
        decision = self.judge(branch)
        assert decision.kind == DENY
        assert "in the name of a file" in decision.reason
        assert "acme-board" not in decision.reason.lower()

    def test_a_deleted_private_file_name_is_allowed(self, released: Path) -> None:
        _commit_text(released, "acme-board.md", "Plain text.\n")
        _git(released, "push", "-q", "origin", "main")
        _git(released, "fetch", "-q", "origin")
        _git(released, "switch", "-q", "-c", "feature")
        _git(released, "rm", "-q", "acme-board.md")
        _git(released, "commit", "-q", "-m", "Drop the file")
        assert self.judge(released).kind == ALLOW

    def test_a_binary_file_is_not_read(self, branch: Path) -> None:
        (branch / "blob.bin").write_bytes(b"\0acme-board\0")
        _git(branch, "add", "blob.bin")
        _git(branch, "commit", "-q", "-m", "Add a blob")
        assert self.judge(branch).kind == ALLOW


def _raise(*args, **kwargs):
    raise RuntimeError("broken scan")


class TestScanThatFails:
    """An error in the scan allows its segment, and the rest is still judged."""

    @pytest.fixture
    def branch(self, released: Path) -> Path:
        _git(released, "switch", "-q", "-c", "feature")
        _commit_text(released, "a.py", f"{FAKE_KEY}\n")
        return released

    def test_an_error_in_the_scan_allows_the_push(
        self, branch: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(secret_scan, "push_finding", _raise)
        decision = guard_git.judge("git push -u origin feature", str(branch))
        assert decision.kind == ALLOW

    def test_a_forced_push_after_it_is_still_denied(
        self, branch: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(secret_scan, "push_finding", _raise)
        command = "git push -u origin feature && git push --force origin main"
        decision = guard_git.judge(command, str(branch))
        assert decision.kind == DENY
        assert "force" in decision.reason

    def test_a_scan_that_cannot_load_allows(
        self, branch: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "secret_scan", None)
        decision = guard_git.judge("git push -u origin feature", str(branch))
        assert decision.kind == ALLOW


# Each rule of a clone that holds the git hooks, beside its nearest
# allowed neighbor. ``{top}`` stands for the top of the clone.
HOOK_ROWS = [
    # A commit that skips the secret scan of the git hooks.
    ("git commit --no-verify -m 'Add b'", DENY, "no-verify"),
    ("git commit --no-ver -m 'Add b'", DENY, "no-verify"),
    ("git commit -n -m 'Add b'", DENY, "no-verify"),
    ("git commit -anm 'Add b'", DENY, "no-verify"),
    ("git commit -m 'Add b' -n", DENY, "no-verify"),
    ("git commit a.py -n -m 'Add b'", DENY, "no-verify"),
    ("git commit -av -n -m 'Add b'", DENY, "no-verify"),
    ("git commit -m 'Add b'", ALLOW, ""),
    ("git commit --no-edit", ALLOW, ""),
    ("git commit -m -n", ALLOW, ""),
    ("git commit -m'-n'", ALLOW, ""),
    ("git commit -F -n", ALLOW, ""),
    ("git commit --author -n -m 'Add b'", ALLOW, ""),
    ("git commit --author=-n -m 'Add b'", ALLOW, ""),
    ("git commit -S -m 'Add b'", ALLOW, ""),
    ("git commit -m 'Add b' -- -n", ALLOW, ""),
    ("git commit a.py -m 'Add b'", ALLOW, ""),
    ("git commit -av -m 'Add b'", ALLOW, ""),
    ("git push --no-verify origin feature", ALLOW, ""),
    ("GIT_TRACE=1 git commit -n -m x", DENY, "no-verify"),
    ("GIT_TRACE=1 git commit -m x", ALLOW, ""),
    # A message or a file that names a commit without the scan is text.
    ("git commit -F - <<'MSG'\nAdd b\n\ngit commit --no-verify -m x\nMSG", ALLOW, ""),
    ("cat > a.md <<'EOF'\ngit commit -n -m x\nEOF", ALLOW, ""),
    ("git commit -F - <<'MSG'\nAdd b\nMSG\ngit commit -n -m x", DENY, "no-verify"),
    # A core.hooksPath that points away from .githooks.
    ("git -c core.hooksPath=/dev/null commit -m x", DENY, "hooksPath"),
    ("git -c core.hooksPath=/tmp/.githooks commit -m x", DENY, "hooksPath"),
    ("git -c core.hookspath= commit -m x", DENY, "hooksPath"),
    ("git -c core.hooksPath=/x status", DENY, "hooksPath"),
    ("git -c core.hooksPath=/x", DENY, "hooksPath"),
    ("git -c core.hooksPath=.githooks commit -m x", ALLOW, ""),
    ("git -c core.hooksPath=./.githooks/ commit -m x", ALLOW, ""),
    ("git -c core.hooksPath={top}/.githooks commit -m x", ALLOW, ""),
    ("git -c user.name=x commit -m x", ALLOW, ""),
    ("git -c", ALLOW, ""),
    ("git config core.hooksPath /tmp/hooks", DENY, "git config core.hooksPath"),
    ("git config core.hooksPath /tmp/.githooks", DENY, "hooksPath"),
    ("git config --unset core.hooksPath", DENY, "hooksPath"),
    ("git config unset core.hooksPath", DENY, "hooksPath"),
    ("git config set core.hooksPath /x", DENY, "hooksPath"),
    ("git config core.hooksPath .githooks", ALLOW, ""),
    ("git config --local core.hooksPath ./.githooks/", ALLOW, ""),
    ("git config core.hooksPath {top}/.githooks", ALLOW, ""),
    ("git config --get core.hooksPath", ALLOW, ""),
    ("git config get core.hooksPath", ALLOW, ""),
    ("git config core.hooksPath", ALLOW, ""),
    ("git config user.name x", ALLOW, ""),
    # The setting of the clone wins over the global and the system scope.
    ("git config --global core.hooksPath ~/hooks", ALLOW, ""),
    ("git config --system core.hooksPath /x", ALLOW, ""),
    ("git config set --global core.hooksPath /x", ALLOW, ""),
    ("git config --global --unset core.hooksPath", ALLOW, ""),
    ("git config --worktree core.hooksPath /x", DENY, "hooksPath"),
    ("git config --file .git/config core.hooksPath /x", DENY, "hooksPath"),
    ("git config --file alias.cfg core.hooksPath .githooks", ALLOW, ""),
    ("git config --comment x --global core.hooksPath /x", ALLOW, ""),
    ("git config --comment=x --global core.hooksPath /x", ALLOW, ""),
    # Only an option before the key names the scope. git reads a later
    # word as a value pattern and writes the setting of the clone.
    ("git config core.hooksPath /dev/null --global", DENY, "hooksPath"),
    ("git config core.hooksPath /dev/null --system", DENY, "hooksPath"),
    ("git config core.hooksPath /dev/null '--global'", DENY, "hooksPath"),
    ("git config --replace-all core.hooksPath /x --global", DENY, "hooksPath"),
    ("git config --add core.hooksPath /x --system", DENY, "hooksPath"),
    ("git config --global core.hooksPath /x --system", ALLOW, ""),
    # git stores a value that starts with a dash as the path.
    ("git config core.hooksPath --global", DENY, "hooksPath"),
    ("git config core.hooksPath -x", DENY, "hooksPath"),
    ("git config core.hooksPath .githooks --local", ALLOW, ""),
    # The shell drops a comment, so a word in it counts for nothing.
    ("git config core.hooksPath /dev/null # --global", DENY, "hooksPath"),
    ("git config core.hooksPath /dev/null #--global", DENY, "hooksPath"),
    ("git config --add core.hooksPath /dev/null # --system", DENY, "hooksPath"),
    ("git config core.hooksPath .githooks # --global", ALLOW, ""),
    ("git commit -m x # -n", ALLOW, ""),
    ("git commit -m 'x # y' -n", DENY, "no-verify"),
    ('git commit -m "x # y" -n', DENY, "no-verify"),
    ("git commit -m x \\# -n", DENY, "no-verify"),
    ("git commit -m x\\ #y -n", DENY, "no-verify"),
    ("git commit -m a#b -n", DENY, "no-verify"),
    ("git commit -m $# -n", DENY, "no-verify"),
]


# The commands of a normal session in a clone that holds the git hooks.
# Each one runs with no prompt and no denial.
WORKFLOW_ROWS = [
    "git status",
    "git status --short | head",
    "git log --oneline -5",
    "git log --oneline origin/main..HEAD | cat",
    "git diff --stat origin/main",
    "git diff -- src/ish/x.py",
    "git add -A",
    "git add src/ish/x.py tests/unit/test_x.py",
    "git fetch origin && git rebase origin/main",
    "git switch -c claude/x origin/main",
    "git stash push -u -m wip-123",
    "git restore --staged src/ish/x.py",
    "git commit -F /tmp/msg-123.txt",
    "git commit -F msg.txt",
    f"git commit -F - <<'EOF'\nAdd b\n\nDo not run {PUSH} or {FORCE}.\nEOF",
    (
        "git commit -m \"$(cat <<'EOF'\nAdd b\n\nNever run "
        f'{PUSH}, git commit --no-verify, or git reset --hard.\nEOF\n)"'
    ),
    "git push -u origin claude/guard-simple",
    "git push origin feature/x 2>&1 | tail -3",
    "gh pr create --title 'Add b' --body-file body.md",
    f"gh pr create --title 'Add b' --body \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
    "gh pr view 290 --json state,mergeable",
    "gh pr checks 290 --watch",
    "gh pr merge 290 --merge --delete-branch",
    f"gh api {REPO}/pulls/290",
    f"gh api {REFS}/heads/main --jq .object.sha",
    "uv run poe check",
    "uv run poe hooks 2>&1 | tail -20",
    "cd sub && git status && cd ..",
    "git -C sub diff",
    "ls -la # git push origin main",
    f"cat <<'EOF' > notes.md\n{FORCE}\nEOF",
    f"python3 - <<'EOF'\nprint('{PUSH}')\nEOF",
]


def _with_hooks(where: Path) -> None:
    """Commit the git hooks that mark a clone of this repository."""
    hook = where / ".githooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 0\n")
    _git(where, "config", "user.email", "test@example.com")
    _git(where, "config", "user.name", "Test")
    _git(where, "add", ".githooks")
    _git(where, "commit", "-q", "-m", "Add the git hooks")


class TestHooksOfAClone:
    """A commit runs the secret scan only where core.hooksPath names .githooks.

    The rules hold only in a clone whose top holds .githooks/pre-commit,
    so another repository keeps its own hooks.
    """

    @pytest.fixture
    def clone(self, tmp_path: Path) -> Path:
        where = tmp_path / "clone"
        _git(tmp_path, "init", "-q", "-b", "main", str(where))
        _with_hooks(where)
        return where

    @pytest.fixture
    def guarded(self, clone: Path) -> Path:
        _git(clone, "config", "core.hooksPath", ".githooks")
        return clone

    def judge(self, where: Path, command: str = "git commit -m 'Add b'"):
        return guard_git.judge(command, str(where))

    @pytest.mark.parametrize(("command", "kind", "why"), HOOK_ROWS)
    def test_one_command_in_the_clone(
        self, guarded: Path, command: str, kind: str, why: str
    ) -> None:
        decision = self.judge(guarded, command.format(top=guarded))
        assert decision.kind == kind, decision.reason
        assert why.lower() in decision.reason.lower()

    @pytest.mark.parametrize("command", WORKFLOW_ROWS)
    def test_a_command_of_the_workflow_is_allowed(
        self, guarded: Path, command: str
    ) -> None:
        _git(guarded, "switch", "-q", "-c", "claude/guard-simple")
        decision = self.judge(guarded, command)
        assert decision.kind == ALLOW, decision.reason

    @pytest.mark.parametrize(
        "command",
        [
            "git commit --no-verify -m 'Add b'",
            "git -c core.hooksPath=/x commit -m x",
            "git config core.hooksPath .husky",
            "git config --unset core.hooksPath",
            "git commit -m 'Add b'",
        ],
    )
    def test_a_repository_without_the_hooks_keeps_its_own(
        self, tmp_path: Path, command: str
    ) -> None:
        """A commit in another repository, such as a dotfiles tree, is allowed."""
        other = tmp_path / "other"
        _git(tmp_path, "init", "-q", "-b", "main", str(other))
        assert self.judge(other, command).kind == ALLOW

    def test_an_old_branch_without_the_hooks_is_allowed(self, clone: Path) -> None:
        _git(clone, "switch", "-q", "--orphan", "old")
        assert not (clone / ".githooks").exists()
        assert self.judge(clone).kind == ALLOW
        _git(clone, "switch", "-q", "main")
        assert self.judge(clone).kind == DENY

    @pytest.fixture
    def old_branch(self, guarded: Path) -> Path:
        """Return the clone on a branch that has no .githooks directory."""
        _git(guarded, "switch", "-q", "--orphan", "old")
        assert not (guarded / ".githooks").exists()
        return guarded

    def test_a_commit_on_a_branch_with_no_hooks_warns(self, old_branch: Path) -> None:
        decision = self.judge(old_branch)
        assert decision.kind == WARN
        assert "scan" in decision.reason
        assert "push scan still reads the commit" in decision.reason
        _git(old_branch, "switch", "-q", "main")
        assert self.judge(old_branch).kind == ALLOW

    @pytest.mark.parametrize("path", [".githooks", "./.githooks/", ".githooks/"])
    def test_each_spelling_of_the_relative_path_warns(
        self, old_branch: Path, path: str
    ) -> None:
        _git(old_branch, "config", "core.hooksPath", path)
        assert self.judge(old_branch).kind == WARN

    @pytest.mark.parametrize(
        "command",
        ["git status", "git add -A", "git push -u origin old", "git log --oneline"],
    )
    def test_a_command_that_is_no_commit_does_not_warn(
        self, old_branch: Path, command: str
    ) -> None:
        assert self.judge(old_branch, command).kind == ALLOW

    @pytest.mark.parametrize("path", ["/srv/hooks", ".husky", "sub/.githooks"])
    def test_another_hooks_path_does_not_warn(
        self, old_branch: Path, path: str
    ) -> None:
        _git(old_branch, "config", "core.hooksPath", path)
        assert self.judge(old_branch).kind == ALLOW

    def test_a_branch_with_no_hooks_path_does_not_warn(self, old_branch: Path) -> None:
        _git(old_branch, "config", "--unset", "core.hooksPath")
        assert self.judge(old_branch).kind == ALLOW

    def test_the_warning_and_a_denial_of_the_same_line_deny(
        self, old_branch: Path
    ) -> None:
        command = "git commit -m x && git push origin main"
        assert self.judge(old_branch, command).kind == DENY

    def test_the_warning_beats_an_allowed_command(self, old_branch: Path) -> None:
        command = "git commit -m x && git status"
        assert self.judge(old_branch, command).kind == WARN

    def test_git_that_cannot_say_does_not_warn(
        self, old_branch: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(guard_git, "_git", lambda *args: None)
        assert self.judge(old_branch).kind == ALLOW
        calls = iter(["./.githooks", None])
        monkeypatch.setattr(guard_git, "_git", lambda *args: next(calls))
        assert self.judge(old_branch).kind == ALLOW

    def test_a_commit_in_no_repository_does_not_warn(self, tmp_path: Path) -> None:
        assert guard_git._warn_unscanned(None).kind == ALLOW
        assert self.judge(tmp_path).kind == ALLOW

    def test_a_clone_with_the_hooks_is_allowed(self, guarded: Path) -> None:
        assert self.judge(guarded).kind == ALLOW
        (guarded / "sub").mkdir()
        assert self.judge(guarded / "sub").kind == ALLOW

    def test_a_clone_without_the_hooks_is_denied(self, clone: Path) -> None:
        decision = self.judge(clone)
        assert decision.kind == DENY
        assert "git config core.hooksPath .githooks" in decision.reason

    def test_hooks_elsewhere_are_denied(self, clone: Path, tmp_path: Path) -> None:
        for elsewhere in ("/srv/hooks", str(tmp_path / ".githooks")):
            _git(clone, "config", "core.hooksPath", elsewhere)
            assert self.judge(clone).kind == DENY, elsewhere

    def test_the_absolute_path_of_the_hooks_is_allowed(self, clone: Path) -> None:
        _git(clone, "config", "core.hooksPath", str(clone / ".githooks"))
        assert self.judge(clone).kind == ALLOW

    def test_a_dash_c_to_the_hooks_counts(self, clone: Path) -> None:
        command = "git -c core.hooksPath=.githooks commit -m 'Add b'"
        assert self.judge(clone, command).kind == ALLOW

    def test_dash_capital_c_names_the_clone(self, clone: Path) -> None:
        command = f"git -C {clone} commit -m 'Add b'"
        assert self.judge(clone.parent, command).kind == DENY

    def test_a_worktree_reads_the_config_of_its_clone(self, clone: Path) -> None:
        worktree = clone.parent / "worktree"
        _git(clone, "worktree", "add", "-q", "-b", "agent", str(worktree))
        assert self.judge(worktree).kind == DENY
        _git(clone, "config", "core.hooksPath", ".githooks")
        assert self.judge(worktree).kind == ALLOW

    def test_a_cd_to_a_literal_path_names_the_clone(self, clone: Path) -> None:
        command = f"cd {clone} && git commit -m 'Add b'"
        assert self.judge(clone.parent, command).kind == DENY

    def test_after_another_cd_the_clone_is_unknown(self, clone: Path) -> None:
        """The git hooks still run there. Only this check cannot read it."""
        command = "cd \"$CLONE\" && git commit -m 'Add b'"
        assert self.judge(clone, command).kind == ALLOW

    def test_outside_a_repository_the_commit_is_allowed(self, tmp_path) -> None:
        assert self.judge(tmp_path).kind == ALLOW

    def test_git_that_cannot_run_allows(
        self, clone: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def missing(*args, **kwargs):
            raise OSError("no git")

        monkeypatch.setattr(guard_git.subprocess, "run", missing)
        assert self.judge(clone).kind == ALLOW

    @pytest.mark.parametrize("bad", ["\0", "\ud800"], ids=["nul", "surrogate"])
    def test_a_broken_directory_still_lets_the_force_rule_judge(
        self, clone: Path, bad: str
    ) -> None:
        """git cannot take a NUL or a lone surrogate in an argument."""
        decision = self.judge(clone, f"git -C x{bad} commit -m 'Add b'")
        assert decision.kind == ALLOW
        command = f"git -C x{bad} commit -m 'Add b' && git push --force origin main"
        decision = self.judge(clone, command)
        assert decision.kind == DENY
        assert "force" in decision.reason

    def test_an_error_in_one_segment_allows_that_segment(
        self, clone: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(guard_git, "_judge_commit", _raise)
        assert self.judge(clone).kind == ALLOW
        command = "git commit -m 'Add b' && git push --force origin main"
        assert self.judge(clone, command).kind == DENY


class TestHooksOfTheMainCheckout:
    """A worktree accepts the .githooks of the main checkout of its clone.

    Claude Code writes the absolute path of the .githooks of the main
    checkout to the shared core.hooksPath when it makes a worktree. git
    then runs the scan of the main checkout in each worktree, so the
    commit is allowed when the main checkout holds that whole scan.
    """

    @pytest.fixture
    def main(self, tmp_path: Path) -> Path:
        where = tmp_path / "main"
        _git(tmp_path, "init", "-q", "-b", "main", str(where))
        for name in ("commit-msg", "pre-commit"):
            hook = where / ".githooks" / name
            hook.parent.mkdir(parents=True, exist_ok=True)
            hook.write_text("#!/bin/sh\nexit 0\n")
        scan = where / ".claude" / "hooks" / "secret_scan.py"
        scan.parent.mkdir(parents=True)
        scan.write_text("")
        _git(where, "add", ".claude")
        _with_hooks(where)
        return where

    @pytest.fixture
    def worktree(self, main: Path, tmp_path: Path) -> Path:
        where = tmp_path / "worktree"
        _git(main, "worktree", "add", "-q", "-b", "agent", str(where))
        return where

    def judge(self, where: Path, command: str = "git commit -m 'Add b'"):
        return guard_git.judge(command, str(where))

    @pytest.mark.parametrize(
        ("hooks", "checkout", "kind"),
        [
            (".githooks", "worktree", ALLOW),
            ("{main}/.githooks", "worktree", ALLOW),
            ("{worktree}/.githooks", "worktree", ALLOW),
            ("{main}/other", "worktree", DENY),
            ("/srv/hooks", "worktree", DENY),
            (".githooks", "main", ALLOW),
            ("{main}/.githooks", "main", ALLOW),
            ("{worktree}/.githooks", "main", DENY),
            ("{main}/other", "main", DENY),
            ("/srv/hooks", "main", DENY),
        ],
    )
    def test_a_commit_with_each_hooks_path(
        self, main: Path, worktree: Path, hooks: str, checkout: str, kind: str
    ) -> None:
        """A checkout accepts its own .githooks and that of the main checkout.

        The main checkout does not accept the .githooks of a worktree,
        which can hold another branch or go away.
        """
        value = hooks.format(main=main, worktree=worktree)
        _git(main, "config", "core.hooksPath", value)
        where = worktree if checkout == "worktree" else main
        decision = self.judge(where)
        assert decision.kind == kind, decision.reason

    @pytest.mark.parametrize(
        ("command", "kind"),
        [
            ("git config core.hooksPath {main}/.githooks", ALLOW),
            ("git config core.hooksPath {worktree}/.githooks", ALLOW),
            ("git config core.hooksPath .githooks", ALLOW),
            ("git config core.hooksPath {main}/other", DENY),
            ("git -c core.hooksPath={main}/.githooks commit -m x", ALLOW),
            ("git -c core.hooksPath={main}/other commit -m x", DENY),
        ],
    )
    def test_a_command_that_sets_the_hooks_path(
        self, main: Path, worktree: Path, command: str, kind: str
    ) -> None:
        _git(main, "config", "core.hooksPath", ".githooks")
        decision = self.judge(worktree, command.format(main=main, worktree=worktree))
        assert decision.kind == kind, decision.reason

    def test_a_main_checkout_without_the_hooks_is_denied(
        self, main: Path, worktree: Path
    ) -> None:
        """The hooks of a main checkout on an old branch scan nothing."""
        _git(main, "switch", "-q", "--orphan", "old")
        assert not (main / ".githooks").exists()
        _git(main, "config", "core.hooksPath", str(main / ".githooks"))
        assert self.judge(worktree).kind == DENY

    def test_a_worktree_of_a_bare_clone_has_no_main_checkout(
        self, main: Path, tmp_path: Path
    ) -> None:
        bare = tmp_path / "bare.git"
        _git(tmp_path, "clone", "-q", "--bare", str(main), str(bare))
        worktree = tmp_path / "bare-worktree"
        _git(bare, "worktree", "add", "-q", "-b", "agent", str(worktree))
        _git(bare, "config", "core.hooksPath", str(main / ".githooks"))
        assert self.judge(worktree).kind == DENY
        _git(bare, "config", "core.hooksPath", ".githooks")
        assert self.judge(worktree).kind == ALLOW

    def test_a_separate_git_directory_has_no_main_checkout(
        self, main: Path, tmp_path: Path
    ) -> None:
        checkout = tmp_path / "checkout"
        store = tmp_path / "store.git"
        _git(
            tmp_path,
            "clone",
            "-q",
            "--separate-git-dir",
            str(store),
            str(main),
            str(checkout),
        )
        _git(checkout, "config", "core.hooksPath", str(main / ".githooks"))
        assert self.judge(checkout).kind == DENY
        _git(checkout, "config", "core.hooksPath", str(checkout / ".githooks"))
        assert self.judge(checkout).kind == ALLOW

    @pytest.mark.parametrize(
        "missing",
        [
            ".githooks/pre-commit",
            ".githooks/commit-msg",
            ".claude/hooks/secret_scan.py",
        ],
    )
    def test_a_main_checkout_without_the_whole_scan_is_denied(
        self, main: Path, worktree: Path, missing: str
    ) -> None:
        """A main checkout that lacks a file of the scan does not count."""
        _git(main, "config", "core.hooksPath", str(main / ".githooks"))
        assert self.judge(worktree).kind == ALLOW
        (main / missing).unlink()
        assert self.judge(worktree).kind == DENY
        _git(main, "config", "core.hooksPath", ".githooks")
        assert self.judge(worktree).kind == ALLOW

    def test_a_git_without_path_format_keeps_the_rule_of_the_top(
        self, main: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A git older than 2.31 prints --path-format back as one more line."""
        real = guard_git._git

        def old_git(repository: str, *args: str) -> str | None:
            if "--path-format=absolute" not in args:
                return real(repository, *args)
            known = [a for a in args if a != "--path-format=absolute"]
            lines = (real(repository, *known) or "").splitlines()
            return "\n".join([*lines[:2], "--path-format=absolute", *lines[2:]])

        monkeypatch.setattr(guard_git, "_git", old_git)
        _git(main, "config", "core.hooksPath", ".githooks")
        assert self.judge(worktree).kind == ALLOW
        _git(main, "config", "core.hooksPath", str(main / "other"))
        assert self.judge(worktree).kind == DENY
        _git(main, "config", "core.hooksPath", str(main / ".githooks"))
        assert self.judge(worktree).kind == DENY

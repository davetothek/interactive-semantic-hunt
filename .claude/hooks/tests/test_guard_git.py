"""Test the git guard: each blocked command beside its nearest allowed one."""

import json
import os
import subprocess
import sys
from pathlib import Path

import _guard_git as guard_git
import pytest
import secret_scan
from _common import ALLOW, ASK, DENY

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
        # A gh api write that moves a branch with no push, beside a GET of
        # the same path.
        (f"gh api -X PATCH {REFS}/heads/main -f sha=abc", DENY, "gh api"),
        (f"gh api --method=PATCH /{REFS}/heads/main -f sha=abc", DENY, "gh api"),
        (f"gh api --method DELETE {REFS}/heads/x", DENY, "gh api"),
        (f"gh api -XDELETE {REFS}/heads/x", DENY, "gh api"),
        (f"gh api -iX patch {REFS}/heads/main", DENY, "gh api"),
        (f"gh api {REFS}/heads/main -f sha=abc", DENY, "gh api"),
        (f"gh api {REFS} -F ref=refs/heads/x -F sha=abc", DENY, "gh api"),
        (f"gh api {REFS}/heads/main --input ref.json", DENY, "gh api"),
        (f"gh api --raw-field=sha=abc {REPO}/git/ref/heads/main", DENY, "gh api"),
        (f"gh api {REFS}/heads/main --input - <<'EOF'\n{{}}\nEOF", DENY, "gh api"),
        (f"gh api {REPO}/issues --input - <<'EOF'\n{{}}\nEOF", ALLOW, ""),
        (f"gh api https://api.github.com/{REFS}/heads/main -X PATCH", DENY, ""),
        (f"gh api api/v3/{REFS}/heads/main -X PATCH", DENY, "gh api"),
        (f"gh api {REPO}/issues/1/../../git/refs/heads/main -X PATCH", DENY, ""),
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


def test_deny_beats_ask_beats_allow() -> None:
    assert guard_git.judge("uv add x && git push origin main").kind == DENY
    assert guard_git.judge("ls && uv add x").kind == ASK


PUSH = "git push origin main"
FORCE = "git push --force origin feature"


class TestMessageHeredoc:
    """The body of a heredoc that git or gh reads as a message is not judged.

    A commit message or an issue body that names a git command is text.
    The hook judges each other heredoc, and each line it cannot read
    exactly, line by line. In each denied row, bash or zsh runs the body,
    or can run it.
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
        ],
    )
    def test_a_message_is_allowed(self, command: str, tmp_path: Path) -> None:
        decision = guard_git.judge(command, str(tmp_path))
        assert decision.kind == ALLOW, decision.reason

    @pytest.mark.parametrize(
        "command",
        [
            # A heredoc that goes to a shell, or to a command that can run it.
            f"bash <<EOF\n{PUSH}\nEOF",
            f"bash <<'EOF'\n{PUSH}\nEOF",
            f"sh -s <<'EOF'\n{PUSH}\nEOF",
            f"zsh <<'EOF'\n{PUSH}\nEOF",
            f"ssh host <<'EOF'\n{PUSH}\nEOF",
            f"xargs -L1 <<'EOF'\n{PUSH}\nEOF",
            f"source /dev/stdin <<'EOF'\n{PUSH}\nEOF",
            f". /dev/stdin <<'EOF'\n{PUSH}\nEOF",
            f"python3 - <<'EOF'\n{PUSH}\nEOF",
            f"git status <<'EOF'\n{PUSH}\nEOF",
            f"gh myext <<'EOF'\n{PUSH}\nEOF",
            # A file that the line, or a later tool, can run.
            f"cat > notes.md <<'EOF'\n{PUSH}\nEOF",
            f"tee notes.md <<'EOF' > /dev/null\n{PUSH}\nEOF",
            f"cat <<'EOF' > run.sh && bash ru''n.sh\n{PUSH}\nEOF",
            f"tee run.sh <<'EOF' > /dev/null && sh r\"u\"n.sh\n{PUSH}\nEOF",
            f"cat <<'EOF' > Makefile\nall:\n\t{PUSH}\nEOF\nmake -s",
            f"cat > Makefile <<'EOF' && make -s\nall:\n\t{PUSH}\nEOF",
            f"git commit -F - <<'MSG' > run.sh && bash run.sh\n{PUSH}\nMSG",
            # A delimiter without quotes expands the body.
            f"git commit -F - <<MSG\n{PUSH}\nMSG",
            # Output that can reach a shell.
            f"git commit -F - <<'MSG' | bash\n; {PUSH}\nMSG",
            f"cat <<'EOF' | bash\n{PUSH}\nEOF",
            f"cat <<'EOF' |& sh\n{PUSH}\nEOF",
            f"tee >(bash) <<'EOF'\n{PUSH}\nEOF",
            f"bash <(cat <<'EOF'\n{PUSH}\nEOF\n)",
            f"$(cat <<'EOF'\n{PUSH}\nEOF\n)",
            f"eval \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"bash -c \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"MSG=$(cat <<'EOF'\n{PUSH}\nEOF\n)",
            f"echo \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"gh pr create --body \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\" | sh",
            f"cat <<'EOF' > /dev/fd/3\n{PUSH}\nEOF",
            f"exec 3> >(bash)\ncat <<'EOF' >&3\n{PUSH}\nEOF",
            f"coproc bash\ncat <<'EOF' >&${{COPROC[1]}}\n{PUSH}\nEOF",
            # A substitution that is not the whole value of a text option.
            f"git commit -m \"$(cat <<'EOF'\nAdd b\n{PUSH}\nEOF\n)\"",
            f"gh pr create --body=\"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"gh pr create --label \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"gh pr create --body \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"x",
            # A line that changes what a later command name runs.
            f"git() {{ bash; }}; git commit -F - <<'MSG'\n{PUSH}\nMSG",
            f"alias git=bash\ngit commit -F - <<'MSG'\n{PUSH}\nMSG",
            f"hash -p /bin/bash git; git commit -F - <<'MSG'\n{PUSH}\nMSG",
            f"PATH=/tmp/x git commit -F - <<'MSG'\n{PUSH}\nMSG",
            # A git command whose editor can run the message.
            f"git -c core.editor=sh commit -e -F - <<'EOF'\n{PUSH}\nEOF",
            f"git commit --edit -F - <<'EOF'\n{PUSH}\nEOF",
            f"git commit -m x <<'EOF'\n{PUSH}\nEOF",
            f"git commit -e -F- <<'EOF'\n{PUSH}\nEOF",
            f"git commit -Fmsg.txt <<'EOF'\n{PUSH}\nEOF",
            f"git commit -F-- <<'EOF'\n{PUSH}\nEOF",
            f"gh pr create -w --body-file=- <<'EOF'\n{PUSH}\nEOF",
            # A gh command that gives the body to an editor or a browser.
            f"gh pr create -e --body-file - <<'EOF'\n{PUSH}\nEOF",
            f"gh issue create --editor -F - <<'EOF'\n{PUSH}\nEOF",
            f"gh pr create -w --body-file - <<'EOF'\n{PUSH}\nEOF",
            f"gh pr create -w --body \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\"",
            f"gh issue create --body \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\" --web",
            f"gh issue create --body \"$(cat <<'EOF'\n{PUSH}\nEOF\n)\" -e",
            # A delimiter or a body that the shell reads in another way.
            f'echo "$(cat <<\'EOF\'\nx\nEOF)"\n{PUSH}\nEOF\n)"',
            f'gh pr create --body "$(cat <<\'EOF\'\nx\nEOF)"\n{PUSH}\nEOF\n)"',
            f"gh pr create --body $(cat <<'EOF'\nx\nEOF)\n{PUSH}\nEOF\n)",
            f"git commit -F - <<'MSG'\nMSG2\n{PUSH}\nMSG",
            f"echo $[1<<'EOF']\n{PUSH}\nEOF]",
            f"echo ${{x:-<<'EOF'}}\n{PUSH}\nEOF}}",
            f"cat <<$'EOF'\nx\nEOF\n{PUSH}\n$EOF",
            f'cat <<$"EOF"\nx\nEOF\n{PUSH}\n$EOF',
            f"git commit -F - <<'MSG'x\n{PUSH}\nMSG",
            f"git commit -F - <<'MSG'\nx \\\n{PUSH}\nMSG",
            f"git commit -F - <<'MSG'\n{PUSH}",
            f"git commit -F - <<'MSG'\n{PUSH}\nMSG2",
            f"gh pr create -t \"$(cat <<'A'\n)\" --body-file - <<'B'\n{PUSH}\nA\nB",
            f"echo hi # it's\n{PUSH}",
            # A command after the body is a command.
            f"git commit -F - <<'MSG'\ntext\nMSG\n{PUSH}",
            f"git commit -F - <<'MSG' && {PUSH}\ntext\nMSG",
            f"gh pr create --body \"$(cat <<'EOF'\nx\nEOF\n)\" && {PUSH}",
        ],
    )
    def test_a_body_that_can_run_is_judged(self, command: str, tmp_path: Path) -> None:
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


# The variables that point core.hooksPath away from .githooks.
CONFIG_HOOKS = (
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x"
)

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
    # A message or a file that names a commit without the scan is text.
    ("git commit -F - <<'MSG'\nAdd b\n\ngit commit --no-verify -m x\nMSG", ALLOW, ""),
    ("cat > a.md <<'EOF'\ngit commit -n -m x\nEOF", DENY, "no-verify"),
    ("bash <<'EOF'\ngit commit --no-verify -m x\nEOF", DENY, "no-verify"),
    ("git commit -e -F - <<'MSG'\nAdd b\n\ngit commit -n -m x\nMSG", DENY, "no-verify"),
    ("git commit -F - <<'MSG'\nAdd b\nMSG\ngit commit -n -m x", DENY, "no-verify"),
    # A core.hooksPath that points away from .githooks.
    ("git -c core.hooksPath=/dev/null commit -m x", DENY, "hooksPath"),
    ("git -c core.hooksPath=/tmp/.githooks commit -m x", DENY, "hooksPath"),
    ("git -c core.hookspath= commit -m x", DENY, "hooksPath"),
    ("git -ccore.hooksPath=/x commit -m x", DENY, "hooksPath"),
    ("git -c core.hooksPath=/x status", DENY, "hooksPath"),
    ("git -c core.hooksPath=/x", DENY, "hooksPath"),
    ("git --config-env=core.hooksPath=HOOKS commit -m x", DENY, "hooksPath"),
    ("git --config-env core.hooksPath=HOOKS status", DENY, "hooksPath"),
    ("git -c core.hooksPath=.githooks commit -m x", ALLOW, ""),
    ("git -c core.hooksPath=./.githooks/ commit -m x", ALLOW, ""),
    ("git -c core.hooksPath={top}/.githooks commit -m x", ALLOW, ""),
    ("git -c user.name=x commit -m x", ALLOW, ""),
    ("git --config-env=user.name=NAME status", ALLOW, ""),
    ("git -c", ALLOW, ""),
    ("GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/x'\" git commit", DENY, "hooks"),
    ("GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x git log", DENY, ""),
    ("GIT_CONFIG_KEY_0=core.hooksPath make", DENY, ""),
    ("GIT_CONFIG_KEY_0=user.name git log", ALLOW, ""),
    ("GIT_CONFIG_KEY_0=user.name make", ALLOW, ""),
    ("GIT_TRACE=1 git commit -m x", ALLOW, ""),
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
    # A commit that another command runs is judged like a plain commit.
    ("env git commit -n -m x", DENY, "no-verify"),
    ("env -i PATH=/usr/bin git commit --no-verify -m x", DENY, "no-verify"),
    ("/usr/bin/env -u HOME -- git commit -n -m x", DENY, "no-verify"),
    ("env -C . git commit -n -m x", DENY, "no-verify"),
    ("env --chdir=. git commit -n -m x", DENY, "no-verify"),
    ("env -S 'git commit -n -m x'", DENY, "no-verify"),
    ("env -S'git -c core.hooksPath=/x commit'", DENY, "hooksPath"),
    ("env - git commit -n", DENY, "no-verify"),
    ("env git commit -m x", ALLOW, ""),
    ("env -C . git commit -m x", ALLOW, ""),
    ("env", ALLOW, ""),
    ("command git commit -n -m x", DENY, "no-verify"),
    ("command -p git commit --no-verify -m x", DENY, "no-verify"),
    ("command git commit -m x", ALLOW, ""),
    ("command -v git commit -n", ALLOW, ""),
    ("builtin command git commit --no-verify -m x", DENY, "no-verify"),
    ("builtin exec git commit -n -m x", DENY, "no-verify"),
    ("builtin command git commit -m x", ALLOW, ""),
    ("builtin command -v git", ALLOW, ""),
    ("exec git commit -n -m x", DENY, "no-verify"),
    ("exec -a name git commit -n -m x", DENY, "no-verify"),
    ("nohup git commit -n -m x", DENY, "no-verify"),
    ("nice -n 5 git commit -n -m x", DENY, "no-verify"),
    ("nice -10 git commit -n -m x", DENY, "no-verify"),
    ("time -p git commit -n -m x", DENY, "no-verify"),
    ("timeout 60 git commit -n -m x", DENY, "no-verify"),
    ("timeout -s KILL --kill-after 5 60 git commit -n", DENY, "no-verify"),
    ("timeout 60 git commit -m x", ALLOW, ""),
    ("timeout 60 env FOO=1 command git commit -n", DENY, "no-verify"),
    ("/usr/bin/git commit -n -m x", DENY, "no-verify"),
    ("./bin/../git commit --no-verify -m x", DENY, "no-verify"),
    ("'git' commit -n -m x", DENY, "no-verify"),
    ("/usr/bin/git -c core.hooksPath=/x commit -m x", DENY, "hooksPath"),
    ("/usr/bin/git commit -m x", ALLOW, ""),
    ("sh -c 'git commit -n -m x'", DENY, "no-verify"),
    ("bash -lc 'git commit --no-verify -m x'", DENY, "no-verify"),
    ("bash -o pipefail -c 'git commit -n'", DENY, "no-verify"),
    ("bash -eo pipefail -c 'git commit -n'", DENY, "no-verify"),
    ("bash --norc -c -- 'git commit -n'", DENY, "no-verify"),
    ("/bin/zsh -c 'cd . ; git commit -n'", DENY, "no-verify"),
    ("sh -c 'env git commit -n'", DENY, "no-verify"),
    ("sh -c 'git commit -m x'", ALLOW, ""),
    ("sh -c 'git status' && git commit -m x", ALLOW, ""),
    ("sh -e script.sh", ALLOW, ""),
    ("bash -c", ALLOW, ""),
    ("bash -c --", ALLOW, ""),
    ("eval 'git commit -n -m x'", DENY, "no-verify"),
    ("eval git commit --no-verify", DENY, "no-verify"),
    ("eval git status", ALLOW, ""),
    ("eval eval git status", ALLOW, ""),
    ("eval eval eval eval eval git status", DENY, "too deep"),
    # A git alias that -c sets is read as what it stands for.
    ("git -c alias.ci='commit --no-verify' ci -m x", DENY, "no-verify"),
    ("git -c alias.ci=commit ci -n -m x", DENY, "no-verify"),
    ("git -c alias.CI=commit ci -n -m x", DENY, "no-verify"),
    ("git -calias.ci=commit ci -n -m x", DENY, "no-verify"),
    ("git -c alias.ci='!git commit -n' ci -m x", DENY, "no-verify"),
    ("git -c alias.ci='!git commit' ci -n -m x", DENY, "no-verify"),
    ("git -c alias.ci='-c core.hooksPath=/x commit' ci", DENY, "hooksPath"),
    ("git -c alias.ci='commit \"' ci", DENY, "alias"),
    ("git --config-env=alias.ci=CI ci -m x", DENY, "alias"),
    ("git -c alias.ci=commit ci -m x", ALLOW, ""),
    ("git -c alias.ci='!git commit' ci -m x", ALLOW, ""),
    ("git -c alias.st=status st", ALLOW, ""),
    ("git -c alias.ci=commit status", ALLOW, ""),
    ("git -c alias.ci= ci", ALLOW, ""),
    # An alias that stands for itself, or a chain of them, is too deep.
    ("git -c alias.a=a a", DENY, "too deep"),
    ("git -c alias.a=b -c alias.b=a a -m x", DENY, "too deep"),
    ("git -c alias.a=b -c alias.b=c -c alias.c=status a", ALLOW, ""),
    # The git of a shell alias gets each -c, so another alias holds there.
    ("git -c alias.ci=commit -c alias.x='!git ci -n' x", DENY, "alias"),
    ("git -c alias.x='!git ci -n' -c alias.ci=commit x", DENY, "alias"),
    ("git -c alias.st=status -c alias.x='!make' x", ALLOW, ""),
    ("git -c alias.x='!git status' x", ALLOW, ""),
    # An alias of commit that git config defines hides each later commit.
    ("git config alias.ci 'commit -n'", DENY, "alias of commit"),
    ("git config alias.ci commit", DENY, "alias of commit"),
    ("git config --global alias.ci commit", DENY, "alias of commit"),
    ("git config set alias.ci '-c x=y commit'", DENY, "alias of commit"),
    ("git config alias.ci '!git commit \"$@\"'", DENY, "alias of commit"),
    ("git config alias.st status", ALLOW, ""),
    ("git config alias.l '!git log --oneline'", ALLOW, ""),
    ("git config alias.ci", ALLOW, ""),
    ("git config --get alias.ci", ALLOW, ""),
    ("git config --unset alias.ci", ALLOW, ""),
    ("GIT_CONFIG_KEY_0=alias.ci GIT_CONFIG_VALUE_0=commit git ci -n", DENY, "alias"),
    ("GIT_CONFIG_KEY_0=alias.ci sh -c 'git ci -n'", DENY, "alias"),
    ("GIT_CONFIG_PARAMETERS=\"'alias.ci'='commit -n'\" make", DENY, "alias"),
    ("GIT_CONFIG_KEY_0=user.name git ci", ALLOW, ""),
    # GIT_INDEX_FILE gives the commit an index that the scan may not read.
    ("GIT_INDEX_FILE=/tmp/index git commit -m x", DENY, "GIT_INDEX_FILE"),
    ("env GIT_INDEX_FILE=/tmp/index git commit -m x", DENY, "GIT_INDEX_FILE"),
    ("GIT_INDEX_FILE=/tmp/index sh -c 'git commit -m x'", DENY, "GIT_INDEX_FILE"),
    ("GIT_INDEX_FILE=/tmp/index git add a.py", ALLOW, ""),
    ("GIT_INDEX_FILE=/tmp/index git status", ALLOW, ""),
    # git config that removes or renames the section of core.hooksPath.
    ("git config --remove-section core", DENY, "hooksPath"),
    ("git config remove-section core", DENY, "hooksPath"),
    ("git config --local --remove-section CORE", DENY, "hooksPath"),
    ("git config --rename-section core old", DENY, "hooksPath"),
    ("git config rename-section core old", DENY, "hooksPath"),
    ("git config --rename-section old core", DENY, "hooksPath"),
    ("git config --remove-section user", ALLOW, ""),
    ("git config --rename-section user person", ALLOW, ""),
    ("git config --rename-section user person core", ALLOW, ""),
    ("git config --global --remove-section core", ALLOW, ""),
    # The setting of the clone wins over the global and the system scope.
    ("git config --global core.hooksPath ~/hooks", ALLOW, ""),
    ("git config --system core.hooksPath /x", ALLOW, ""),
    ("git config set --global core.hooksPath /x", ALLOW, ""),
    ("git config --global --unset core.hooksPath", ALLOW, ""),
    ("git config --worktree core.hooksPath /x", DENY, "hooksPath"),
    ("git config --file .git/config core.hooksPath /x", DENY, "hooksPath"),
    # Only an option before the key names the scope. git reads a later
    # word as a value pattern and writes the setting of the clone.
    ("git config core.hooksPath /dev/null --global", DENY, "hooksPath"),
    ("git config core.hooksPath /dev/null --system", DENY, "hooksPath"),
    ("git config core.hooksPath /dev/null '--global'", DENY, "hooksPath"),
    ("git config --replace-all core.hooksPath /x --global", DENY, "hooksPath"),
    ("git config --add core.hooksPath /x --system", DENY, "hooksPath"),
    ("git config --remove-section core --global", DENY, "hooksPath"),
    ("git config --rename-section core old --system", DENY, "hooksPath"),
    ("git config --system --rename-section core old", ALLOW, ""),
    ("git config --global core.hooksPath /x --system", ALLOW, ""),
    # git stores a value that starts with a dash as the path.
    ("git config core.hooksPath --global", DENY, "hooksPath"),
    ("git config core.hooksPath -x", DENY, "hooksPath"),
    ("git config core.hooksPath .githooks --local", ALLOW, ""),
    # git takes a unique prefix of a long option.
    ("git config --remove core", DENY, "hooksPath"),
    ("git config --remove-sec core", DENY, "hooksPath"),
    ("git config --rem core", DENY, "hooksPath"),
    ("git config --rename-sec core x", DENY, "hooksPath"),
    ("git config --rena core x", DENY, "hooksPath"),
    ("git config --unset-a core.hooksPath", DENY, "hooksPath"),
    ("git config --unset-al core.hooksPath", DENY, "hooksPath"),
    ("git config --repl core.hooksPath /x", DENY, "hooksPath"),
    ("git config --ad core.hooksPath /x", DENY, "hooksPath"),
    ("git config --loc core.hooksPath /x", DENY, "hooksPath"),
    ("git config --work core.hooksPath /x", DENY, "hooksPath"),
    ("git config --glob core.hooksPath ~/hooks", ALLOW, ""),
    ("git config --sys core.hooksPath /x", ALLOW, ""),
    ("git config --glob --remove core", ALLOW, ""),
    ("git config --glob --unset-a core.hooksPath", ALLOW, ""),
    ("git config --remove user", ALLOW, ""),
    ("git config --get-r core.hooksPath", ALLOW, ""),
    # A prefix that fits two options, git refuses.
    ("git config --uns core.hooksPath", ALLOW, ""),
    ("git config --re core", ALLOW, ""),
    # The value of an option before the key is no scope and no key.
    ("git config --file --global core.hooksPath /x", DENY, "hooksPath"),
    ("git config --fil --global core.hooksPath /x", DENY, "hooksPath"),
    ("git config -f --system core.hooksPath /x", DENY, "hooksPath"),
    ("git config --type --global core.hooksPath /x", DENY, "hooksPath"),
    ("git config --default --global core.hooksPath /x", DENY, "hooksPath"),
    ("git config --file --global --remove-section core", DENY, "hooksPath"),
    ("git config --file alias.cfg core.hooksPath .githooks", ALLOW, ""),
    ("git config --file=--global --global core.hooksPath /x", ALLOW, ""),
    # git 2.45 reads the word after --comment as its text.
    ("git config --comment --global core.hooksPath /dev/null", DENY, "hooksPath"),
    ("git config --comm --system core.hooksPath /dev/null", DENY, "hooksPath"),
    ("git config --comment --global --remove-section core", DENY, "hooksPath"),
    ("git config --comment x --global core.hooksPath /x", ALLOW, ""),
    ("git config --comment=x --global core.hooksPath /x", ALLOW, ""),
    # The shell drops a comment, so a word in it counts for nothing.
    ("git config core.hooksPath /dev/null # --global", DENY, "hooksPath"),
    ("git config core.hooksPath /dev/null #--global", DENY, "hooksPath"),
    ("git config --remove-section core # --global", DENY, "hooksPath"),
    ("git config --add core.hooksPath /dev/null # --system", DENY, "hooksPath"),
    ("git config core.hooksPath .githooks # --global", ALLOW, ""),
    ("git commit -m x # -n", ALLOW, ""),
    ("git commit -m 'x # y' -n", DENY, "no-verify"),
    ('git commit -m "x # y" -n', DENY, "no-verify"),
    ("git commit -m x \\# -n", DENY, "no-verify"),
    ("git commit -m x\\ #y -n", DENY, "no-verify"),
    ("git commit -m a#b -n", DENY, "no-verify"),
    ("git commit -m $# -n", DENY, "no-verify"),
    # GIT_CONFIG_* that env sets, or that an earlier command exports.
    (f"env {CONFIG_HOOKS} git commit -m x", DENY, "hooksPath"),
    ("env GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/x'\" git commit", DENY, "hooks"),
    (f"env {CONFIG_HOOKS} make", DENY, "hooksPath"),
    ("env GIT_CONFIG_KEY_0=user.name git commit -m x", ALLOW, ""),
    (f"export {CONFIG_HOOKS} && git commit -m x", DENY, "hooksPath"),
    (f"export {CONFIG_HOOKS}; git commit -m x", DENY, "hooksPath"),
    (f"export {CONFIG_HOOKS}\ngit commit -m x", DENY, "hooksPath"),
    (f"{CONFIG_HOOKS}; export GIT_CONFIG_KEY_0; git commit", DENY, "hooksPath"),
    ("declare -x GIT_CONFIG_KEY_0=core.hooksPath; git log", DENY, "hooksPath"),
    ("export GIT_CONFIG_KEY_0=core.hooksPath; sh -c 'git log'", DENY, "hooksPath"),
    ("export GIT_INDEX_FILE=/tmp/index; git commit -m x", DENY, "GIT_INDEX_FILE"),
    ("export GIT_CONFIG_KEY_0=alias.ci; git ci -n", DENY, "alias"),
    ("export GIT_CONFIG_KEY_0=user.name; git commit -m x", ALLOW, ""),
    ("export GIT_TRACE=1; git commit -m x", ALLOW, ""),
    ("export NAME=core.hooksPath; git commit -m x", ALLOW, ""),
    (f"git commit -m x; export {CONFIG_HOOKS}", ALLOW, ""),
    (f"sh -c 'export {CONFIG_HOOKS}'; git commit -m x", ALLOW, ""),
    # chmod that takes the execute bit from a git hook.
    ("chmod -x .githooks/pre-commit", DENY, "chmod"),
    ("chmod a-x .githooks/commit-msg", DENY, "chmod"),
    ("chmod u-x,g+x .githooks/pre-commit", DENY, "chmod"),
    ("chmod 644 .githooks/pre-commit", DENY, "chmod"),
    ("chmod 0600 .githooks/pre-commit", DENY, "chmod"),
    ("chmod u=rw .githooks/pre-commit", DENY, "chmod"),
    ("chmod =r .githooks/pre-commit", DENY, "chmod"),
    ("chmod u=g .githooks/pre-commit", DENY, "chmod"),
    ("chmod -v -x .githooks/pre-commit", DENY, "chmod"),
    ("chmod -x -- .githooks/pre-commit", DENY, "chmod"),
    ("chmod -- -x .githooks/pre-commit", DENY, "chmod"),
    ("chmod -R -- a-x .githooks", DENY, "chmod"),
    ("chmod -v -- 644 .githooks/pre-commit", DENY, "chmod"),
    ("chmod -- +x .githooks/pre-commit", ALLOW, ""),
    ("chmod +x -- -x .githooks/pre-commit", ALLOW, ""),
    ("chmod --", ALLOW, ""),
    ("chmod -x README.md .githooks/pre-commit", DENY, "chmod"),
    ("chmod -x .githooks/*", DENY, "chmod"),
    ("chmod -R -x .githooks", DENY, "chmod"),
    ("chmod -R a-x .", DENY, "chmod"),
    ("chmod --recursive -x .", DENY, "chmod"),
    ("chmod -x {top}/.githooks/pre-commit", DENY, "chmod"),
    ("chmod --reference=README.md .githooks/pre-commit", DENY, "chmod"),
    ("chmod --reference README.md .githooks/pre-commit", DENY, "chmod"),
    ("chmod u+rwx,u-x .githooks/pre-commit", DENY, "chmod"),
    ("chmod 12345 .githooks/pre-commit", DENY, "chmod"),
    ("env chmod -x .githooks/pre-commit", DENY, "chmod"),
    ("chmod +x .githooks/pre-commit", ALLOW, ""),
    ("chmod 755 .githooks/pre-commit", ALLOW, ""),
    ("chmod -x,+x .githooks/pre-commit", ALLOW, ""),
    ("chmod u-x,u+x .githooks/pre-commit", ALLOW, ""),
    ("chmod u+g .githooks/pre-commit", ALLOW, ""),
    ("chmod go-x .githooks/pre-commit", ALLOW, ""),
    ("chmod -w .githooks/pre-commit", ALLOW, ""),
    ("chmod -x scripts/run.sh", ALLOW, ""),
    ("chmod -x .githooks/../README.md", ALLOW, ""),
    ("chmod -x .", ALLOW, ""),
    ("chmod -R -x scripts", ALLOW, ""),
    ("chmod -x", ALLOW, ""),
    ("cd /tmp && chmod -x .githooks/pre-commit", ALLOW, ""),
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

    @pytest.mark.parametrize(
        "command",
        [
            "git commit --no-verify -m 'Add b'",
            "git -c core.hooksPath=/x commit -m x",
            "git config core.hooksPath .husky",
            "git config --unset core.hooksPath",
            "GIT_CONFIG_KEY_0=core.hooksPath git log",
            "git commit -m 'Add b'",
            "sh -c 'git commit -n'",
            "env /usr/bin/git commit --no-verify",
            "git -c alias.ci='commit -n' ci",
            "git config alias.ci commit",
            "GIT_CONFIG_KEY_0=alias.ci git ci",
            "GIT_INDEX_FILE=/tmp/index git commit -m x",
            "git config --remove-section core",
            "export GIT_CONFIG_KEY_0=core.hooksPath; git commit -m x",
            "chmod -x .githooks/pre-commit",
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

    def test_after_a_cd_the_clone_is_unknown(self, clone: Path) -> None:
        """The git hooks still run there. Only this check cannot read it."""
        command = f"cd {clone} && git commit -m 'Add b'"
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
            ("GIT_CONFIG_KEY_0=core.hooksPath git commit -m x", DENY),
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

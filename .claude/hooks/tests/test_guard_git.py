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
        # A ruleset, a branch rename, a merge from upstream, the contents of
        # a file, and the default branch also move a branch with no push.
        (f"gh api -X PUT {REPO}/rulesets/1 --input r.json", DENY, "ruleset"),
        (f"gh api -X DELETE {REPO}/rulesets/1", DENY, "gh api"),
        (f"gh api {REPO}/rulesets -f name=x", DENY, "gh api"),
        ("gh api -X PUT orgs/OWNER/rulesets/2 --input r.json", DENY, "gh api"),
        (f"gh api {REPO}/rulesets", ALLOW, ""),
        ("gh api orgs/OWNER/rulesets", ALLOW, ""),
        (f"gh api -X POST {REPO}/branches/main/rename -f new_name=x", DENY, ""),
        (f"gh api {REPO}/branches/main", ALLOW, ""),
        (f"gh api -X POST {REPO}/merge-upstream -f branch=main", DENY, "gh api"),
        (f"gh api -X PUT {REPO}/contents/a.py -f message=x -f content=eA==", DENY, ""),
        (f"gh api -X DELETE {REPO}/contents/a.py -f message=x -f sha=abc", DENY, ""),
        (f"gh api {REPO}/contents/a.py", ALLOW, ""),
        (f"gh api -X PATCH {REPO} -f default_branch=x", DENY, "default branch"),
        (f"gh api -X PATCH /{REPO}/ -F default_branch=x", DENY, "default branch"),
        (f"gh api -X PATCH {REPO} --input missing.json", DENY, "gh api"),
        (f"gh api -X PATCH {REPO} -f description=x", ALLOW, ""),
        (f"gh api -X PATCH {REPO} -F has_wiki=false", ALLOW, ""),
        (f"gh api {REPO}", ALLOW, ""),
        # update-ref moves main with no push, in any repository.
        ("git update-ref refs/heads/main HEAD", DENY, "refs/heads/main"),
        ("git update-ref refs/heads/master abc", DENY, "refs/heads/master"),
        ("git update-ref refs/heads/feature HEAD", ALLOW, ""),
        ("git update-ref -d refs/heads/main", ALLOW, ""),
        ("sudo pip install requests", ASK, "dependency"),
        ("sudo apt-get install -y ripgrep", ALLOW, ""),
        ("gh api -X PATCH repositories/123/git/refs/heads/main -f sha=a", DENY, ""),
        ("gh api repositories/123/git/refs/heads/main", ALLOW, ""),
        # A push forces a branch with +, and git reads a prefix of an option.
        ("git push origin +main", DENY, "force"),
        ("git push origin +HEAD:claude/x", DENY, "force"),
        ("git push origin refs/heads/main", DENY, "main"),
        ("git push origin HEAD:refs/heads/main", DENY, "main"),
        ("git push origin :refs/heads/main", DENY, "main"),
        ("git push origin 'refs/heads/*:refs/heads/*'", DENY, ""),
        ("git push --mirror origin", DENY, "mirror"),
        ("git push --all origin", DENY, "all"),
        ("git push --tag origin", DENY, "PyPI"),
        ("git push --follow-tag origin", DENY, "PyPI"),
        ("git push --force-with-lea origin claude/x", ASK, "lease"),
        ("git push origin refs/heads/claude/x", ALLOW, ""),
        ("git push --dry-run origin claude/x", ALLOW, ""),
        # Work that a checkout, a switch, a reset, or a clean discards.
        ("git reset --har", DENY, "discards"),
        ("git clean --force -d", DENY, "clean"),
        ("git clean --dry-run", ALLOW, ""),
        ("git checkout HEAD src/x.py", DENY, "discards"),
        ("git checkout -f claude/x", DENY, "discards"),
        ("git checkout -b feature origin/main", ALLOW, ""),
        ("git switch --discard-changes claude/x", DENY, "discards"),
        ("git switch -f claude/x", DENY, "discards"),
        ("git switch -c claude/y", ALLOW, ""),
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


def _mutation(name: str, ref: str = "") -> str:
    """Return a GraphQL mutation that calls *name*, on *ref* when one is given."""
    given = f'name: "{ref}"' if ref else ""
    return f"mutation {{ {name}(input: {{{given}}}) {{ clientMutationId }} }}"


QUERY = "query { viewer { login } }"
MAIN = "refs/heads/main"


class TestGraphQL:
    """A GraphQL mutation can move a branch with no push, as a REST write can.

    The hook reads the query from a field, from a file in the checkout, or
    from the heredoc of the line. A query that it cannot read is denied.
    """

    @pytest.fixture
    def where(self, tmp_path: Path) -> Path:
        (tmp_path / "m.graphql").write_text(_mutation("updateRef"))
        (tmp_path / "q.graphql").write_text(QUERY)
        (tmp_path / "m.json").write_text(json.dumps({"query": _mutation("deleteRef")}))
        (tmp_path / "q.json").write_text(json.dumps({"query": QUERY}))
        return tmp_path

    @pytest.mark.parametrize(
        "name",
        [
            "updateRef",
            "updateRefs",
            "deleteRef",
            "mergePullRequest",
            "mergeBranch",
            "createCommitOnBranch",
            "createBranchProtectionRule",
            "updateBranchProtectionRule",
            "deleteBranchProtectionRule",
            "createRepositoryRuleset",
            "deleteRepositoryRuleset",
        ],
    )
    def test_a_mutation_that_moves_a_branch_is_denied(
        self, where: Path, name: str
    ) -> None:
        command = f"gh api graphql -f query='{_mutation(name)}'"
        decision = guard_git.judge(command, str(where))
        assert decision.kind == DENY, decision.reason
        assert "gh api" in decision.reason

    @pytest.mark.parametrize(
        ("command", "kind"),
        [
            (f"gh api graphql -f query='{_mutation('createRef', MAIN)}'", DENY),
            (
                "gh api graphql -f query='mutation($n: String!) { createRef(input: "
                "{name: $n}) { clientMutationId } }' -f n=refs/heads/master",
                DENY,
            ),
            (
                f"gh api graphql -f query='{_mutation('createRef', 'refs/heads/x')}'",
                ALLOW,
            ),
            (f"gh api graphql --raw-field query='{_mutation('deleteRef')}'", DENY),
            (f"gh api graphql -f query='{QUERY}'", ALLOW),
            ("gh api graphql -F query=@m.graphql", DENY),
            ("gh api graphql -F query=@q.graphql", ALLOW),
            # -f gives the text after @ as it is, and reads no file.
            ("gh api graphql -f query=@m.graphql", ALLOW),
            ("gh api graphql --input m.json", DENY),
            ("gh api graphql --input q.json", ALLOW),
            (f"gh api graphql --input - <<'EOF'\n{_mutation('deleteRef')}\nEOF", DENY),
            (f"gh api graphql --input - <<'EOF'\n{QUERY}\nEOF", ALLOW),
            (
                f"gh api graphql -F query=@- <<'EOF'\n{_mutation('updateRef')}\nEOF",
                DENY,
            ),
            (f"gh api graphql -F query=@- <<'EOF'\n{QUERY}\nEOF", ALLOW),
            (f"gh api graphql -F query=@/dev/stdin <<< '{QUERY}'", ALLOW),
            (f"gh api graphql -F query=@- <<< '{_mutation('deleteRef')}'", DENY),
            (f"gh api %67raphql -f query='{_mutation('updateRef')}'", DENY),
            (f"gh api api/graphql -f query='{_mutation('updateRef')}'", DENY),
        ],
    )
    def test_the_query_of_each_source_is_read(
        self, where: Path, command: str, kind: str
    ) -> None:
        decision = guard_git.judge(command, str(where))
        assert decision.kind == kind, decision.reason

    @pytest.mark.parametrize(
        "command",
        [
            "gh api graphql -F query=@missing.graphql",
            "gh api graphql --input missing.json",
            'cd "$X" && gh api graphql -F query=@q.graphql',
            'gh api graphql -f query="$(cat m.graphql)"',
            'Q=$(cat m.graphql); gh api graphql -f query="$Q"',
            "cat m.graphql | gh api graphql -F query=@-",
            "gh api graphql --input - < m.graphql",
            "gh api graphql -F query=@.",
        ],
    )
    def test_a_query_the_hook_cannot_read_is_denied(
        self, where: Path, command: str
    ) -> None:
        decision = guard_git.judge(command, str(where))
        assert decision.kind == DENY
        assert "cannot read" in decision.reason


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

    def test_a_push_of_the_branch_checked_out_is_allowed(self, branch: Path) -> None:
        """A push with no refspec, or of HEAD, writes the branch checked out."""
        _commit_text(branch, "a.py", "def a():\n    return 1\n")
        for command in (
            "git push",
            "git push origin HEAD",
            'git push -u origin "$(git branch --show-current)"',
        ):
            assert self.judge(branch, command).kind == ALLOW, command
        _git(branch, "switch", "-q", "main")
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

# Each route past the hooks that guard_git judges, beside its nearest
# allowed neighbor, in a clone that holds the git hooks. ``{top}`` stands
# for the top of the clone, and no other brace is a field.
ROUTE_ROWS = [
    # A runner runs the rest of its words as a command.
    ("sudo git commit -n -m x", DENY, "no-verify"),
    ("sudo -u root -- git commit --no-verify", DENY, "no-verify"),
    ("sudo -iu root git commit -n", DENY, "no-verify"),
    ("sudo -D . git commit -n", DENY, "no-verify"),
    ("sudo git commit -m x", ALLOW, ""),
    ("sudo -l git commit -n", ALLOW, ""),
    ("doas git commit -n", DENY, "no-verify"),
    ("doas -u root git commit -m x", ALLOW, ""),
    ("stdbuf -oL git commit -n", DENY, "no-verify"),
    ("stdbuf -o L git commit -n", DENY, "no-verify"),
    ("stdbuf -oL uv run pytest", ALLOW, ""),
    ("setsid -f git commit -n", DENY, "no-verify"),
    ("setsid uv run ish-serve", ALLOW, ""),
    ("ionice -c3 git commit -n", DENY, "no-verify"),
    ("ionice -c 3 -n 7 git commit -n", DENY, "no-verify"),
    ("ionice -c3 git commit -m x", ALLOW, ""),
    ("ionice -p 123", ALLOW, ""),
    ("chrt -f 10 git commit -n", DENY, "no-verify"),
    ("chrt -f 10 git commit -m x", ALLOW, ""),
    ("chrt -p 10 123", ALLOW, ""),
    ("taskset -c 0-3 git commit -n", DENY, "no-verify"),
    ("taskset -c 0-3 uv run pytest", ALLOW, ""),
    ("taskset -p 0x3 123", ALLOW, ""),
    ("flock /tmp/lock git commit -n", DENY, "no-verify"),
    ("flock -w 5 /tmp/lock -c 'git commit -n'", DENY, "no-verify"),
    ("flock /tmp/lock uv run pytest", ALLOW, ""),
    ("flock -c 'git status' /tmp/lock", ALLOW, ""),
    ("flock 9", ALLOW, ""),
    ("script -q -c 'git commit -n' /dev/null", DENY, "no-verify"),
    ("script -qc 'git commit --no-verify' /dev/null", DENY, "no-verify"),
    ("script -q -c 'uv run pytest' /dev/null", ALLOW, ""),
    ("script out.log", ALLOW, ""),
    ("xargs git commit -n < /dev/null", DENY, "no-verify"),
    ("printf -- -n | xargs git commit -m x", DENY, "xargs"),
    ("xargs -0 -n1 git push origin claude/x", DENY, "xargs"),
    ("xargs -I{} git config {} x < keys.txt", DENY, "xargs"),
    ("xargs grep -l x < files.txt", ALLOW, ""),
    ("git ls-files | xargs git add", ALLOW, ""),
    ("xargs", ALLOW, ""),
    ("find . -maxdepth 0 -exec git commit -n \\;", DENY, "no-verify"),
    ("find . -execdir git commit --no-verify {} +", DENY, "no-verify"),
    ("find . -ok git commit -n ';'", DENY, "no-verify"),
    ("find .githooks -exec rm {} +", DENY, "rm"),
    ("find . -name pre-commit -exec chmod -x {} \\;", DENY, "chmod"),
    ("find . -name '*.py' -exec grep -l x {} +", ALLOW, ""),
    ("find . -name '*.py' -exec grep -l x {} \\;", ALLOW, ""),
    ("find . -name '*.pyc' -exec rm {} +", ALLOW, ""),
    ("find src -type f -exec chmod +x {} +", ALLOW, ""),
    ("find . -exec", ALLOW, ""),
    ("uv run git commit -n", DENY, "no-verify"),
    ("uv run --python 3.12 python -c \"import os; os.system('git push')\"", DENY, ""),
    ("poetry run git push origin main", DENY, "main"),
    ("uv run poe check", ALLOW, ""),
    ("uv run python -c 'print(1)'", ALLOW, ""),
    # An interpreter whose script names a git commit, a push, or the hooks.
    ("python3 -c \"import os; os.system('git commit -n')\"", DENY, "python3"),
    ('python -c \'import subprocess; subprocess.run(["git", "push"])\'', DENY, ""),
    ("python3 -Ic \"open('.git/config', 'a')\"", DENY, "python3"),
    ("python3.12 -W ignore -c 'print(\"--no-verify\")'", DENY, "python3.12"),
    ('python3 -c "print(1)"', ALLOW, ""),
    ('python3 -c \'import subprocess; subprocess.run(["git", "status"])\'', ALLOW, ""),
    ("python3 -m pytest -q", ALLOW, ""),
    ("perl -e 'system(\"git commit -n\")'", DENY, "perl"),
    ("perl -ne 'print if /commit/' a.txt", ALLOW, ""),
    ("perl -pi -e 's/a/b/' .githooks/pre-commit", DENY, "perl changes"),
    ("perl -pi -e 's/a/b/' src/a.py", ALLOW, ""),
    ('node -e \'require("child_process").execSync("git push")\'', DENY, "node"),
    ("node --eval=\"console.log('git commit')\"", DENY, "node"),
    ("node -e 'console.log(1)'", ALLOW, ""),
    ("ruby -e 'system(\"git commit -n\")'", DENY, "ruby"),
    ("ruby -e 'puts 1'", ALLOW, ""),
    ("php -r 'system(\"git push\");'", DENY, "php"),
    # A shell that reads its script from a pipe or a here-string.
    ("echo 'git commit -n' | sh", DENY, "sh runs a script"),
    ("echo git push origin main | bash -s", DENY, "bash"),
    ("printf 'git commit -n\\n' | bash", DENY, "bash"),
    ("echo 'git status' | sh", ALLOW, ""),
    ("echo 'git commit -n' | grep commit", ALLOW, ""),
    ("cat run.sh | sh", ALLOW, ""),
    ("echo 'git commit -n' | sh run.sh", ALLOW, ""),
    ("bash <<< 'git commit -n'", DENY, "no-verify"),
    ('sh -s <<< "git push origin main"', DENY, "main"),
    ("bash <<<'git commit --no-verify'", DENY, "no-verify"),
    ("bash <<< 'git status'", ALLOW, ""),
    ("python3 <<< \"import os; os.system('git commit -n')\"", DENY, "python3"),
    ("python3 <<< 'print(1)'", ALLOW, ""),
    ("grep x <<< 'git commit -n'", ALLOW, ""),
    # A command name that the hook cannot read is judged as git and as sh.
    ("$(which git) commit -n", DENY, "command name"),
    ("`which git` commit --no-verify", DENY, "command name"),
    ('"$GIT" commit -n', DENY, "command name"),
    ("${GIT} push origin main", DENY, "command name"),
    ("$G config core.hooksPath /x", DENY, "command name"),
    ("$SHELL -c 'git commit -n'", DENY, "command name"),
    ("$(echo git commit -n)", DENY, "command name"),
    ("$(which git) commit -m x", ALLOW, ""),
    ("$(which git) status", ALLOW, ""),
    ('"$PYTHON" -m pytest', ALLOW, ""),
    # A variable that the line sets, and the parameters of sh -c.
    ("G=git; $G commit -n", DENY, "no-verify"),
    ("G=git; $G commit -m x", ALLOW, ""),
    ("F=-n; git commit $F -m x", DENY, "no-verify"),
    ("export F=--no-verify; git commit ${F} -m x", DENY, "no-verify"),
    ("F=-v; git commit $F -m x", ALLOW, ""),
    ("sh -c 'git commit \"$@\"' _ -n", DENY, "no-verify"),
    ("bash -c 'git commit $1' sh -n", DENY, "no-verify"),
    ("sh -c 'git commit \"$@\"' _ -m x", ALLOW, ""),
    # A shell function, a group, or a keyword before a command.
    ("f() { git commit -n; }; f", DENY, "no-verify"),
    ("function f { git commit -n; }; f", DENY, "no-verify"),
    ("function f() { git push origin main; }", DENY, "main"),
    ("f () ( git commit -n )", DENY, "no-verify"),
    ('f() { git commit "$@"; }; f -n', DENY, "no-verify"),
    ('w() { "$@"; }; w git commit -n', DENY, "no-verify"),
    ("f() { git status; }; f", ALLOW, ""),
    ('f() { git commit "$@"; }; f -m x', ALLOW, ""),
    ("{ git commit -n; }", DENY, "no-verify"),
    ("(git commit -n)", DENY, "no-verify"),
    ("true && (git push origin main)", DENY, "main"),
    ("if true; then git commit -n; fi", DENY, "no-verify"),
    ("for i in 1; do git push origin main; done", DENY, "main"),
    ("while git push origin main; do break; done", DENY, "main"),
    ("case x in x) git commit -n;; esac", DENY, "no-verify"),
    ("sleep 1 & git commit -n", DENY, "no-verify"),
    ("{ echo a; echo b; } > out.txt", ALLOW, ""),
    ("(cd src && ls)", ALLOW, ""),
    ("if [ -f x ]; then git status; fi", ALLOW, ""),
    ("sleep 1 & git status", ALLOW, ""),
    ("alias g=git\ng commit -n", DENY, "no-verify"),
    ("alias g=git\ng commit -m x", ALLOW, ""),
    # A command substitution is a script of its own.
    ("x=$(git commit -n)", DENY, "no-verify"),
    ("echo $(git push origin main)", DENY, "main"),
    ("echo `git push origin main`", DENY, "main"),
    ("cat <(git push origin main)", DENY, "main"),
    ('echo "$(git commit -n)"', DENY, "no-verify"),
    ("echo '$(git commit -n)'", ALLOW, ""),
    ("x=$(git rev-parse HEAD) && echo $x", ALLOW, ""),
    ('echo "$(git log -1 --format=%s)"', ALLOW, ""),
    # A commit that no git hook scans, and a branch that it moves.
    ("git commit-tree HEAD^{tree} -p HEAD -m x", DENY, "commit-tree"),
    ("git update-ref refs/heads/feature HEAD", DENY, "update-ref"),
    ("git update-ref HEAD abc", DENY, "update-ref"),
    ("git update-ref -m x --stdin < refs.txt", DENY, "update-ref"),
    ("git update-ref -d refs/heads/old", ALLOW, ""),
    ("git update-ref refs/remotes/origin/x HEAD", ALLOW, ""),
    ("git cat-file -p HEAD", ALLOW, ""),
    # A command that writes, moves, or removes a hook, the scan, or the config.
    ("rm .githooks/pre-commit", DENY, "rm changes"),
    ("rm -rf .githooks", DENY, "rm"),
    ("rm -f -- .githooks/commit-msg", DENY, "rm"),
    ("rm .claude/hooks/secret_scan.py", DENY, "rm"),
    ("rm -r .claude", DENY, "rm"),
    ("rm -rf .git", DENY, "rm"),
    ("rm -rf .*", DENY, "rm"),
    ("rm -rf build", ALLOW, ""),
    ("rm -rf *", ALLOW, ""),
    ("rm .claude/hooks/route_model.py", ALLOW, ""),
    ("rm -rf .claude/worktrees/agent-x", ALLOW, ""),
    ("mv .githooks/pre-commit /tmp/x", DENY, "mv"),
    ("mv .claude /tmp/c", DENY, "mv"),
    ("mv a.py b.py", ALLOW, ""),
    ("cp /dev/null .githooks/pre-commit", DENY, "cp"),
    ("cp -t .githooks evil", DENY, "cp"),
    ("cp -r evil/ .claude/hooks", DENY, "cp"),
    ("cp .githooks/pre-commit /tmp/x", ALLOW, ""),
    ("cp evil .claude/", ALLOW, ""),
    ("cp a b", ALLOW, ""),
    ("install -m755 /dev/null .githooks/pre-commit", DENY, "install"),
    ("install -m755 build/x /usr/local/bin/x", ALLOW, ""),
    ("ln -sf /bin/true .githooks/pre-commit", DENY, "ln"),
    ("cd .githooks && ln -sf /bin/true", DENY, "ln"),
    ("ln -s ../a b", ALLOW, ""),
    ("truncate -s 0 .githooks/commit-msg", DENY, "truncate"),
    ("truncate -s 0 app.log", ALLOW, ""),
    ("tee .githooks/pre-commit < /dev/null", DENY, "tee"),
    ("tee -a .git/config <<< '[core]'", DENY, "tee"),
    ("tee out.log < in.txt", ALLOW, ""),
    ("sed -i 1d .githooks/pre-commit", DENY, "sed"),
    ("sed -i.bak -e 's/a/b/' .claude/hooks/secret_scan.py", DENY, "sed"),
    ("sed -i 's/githooks/x/' .git/config", DENY, "sed"),
    ("sed -i s/a/b/ file.py", ALLOW, ""),
    ("sed -n 1,80p .githooks/pre-commit", ALLOW, ""),
    ("dd if=/dev/null of=.githooks/pre-commit", DENY, "dd"),
    ("dd if=a of=b", ALLOW, ""),
    (": > .githooks/pre-commit", DENY, "redirection"),
    ("echo 'exit 0' > .githooks/pre-commit", DENY, "redirection"),
    ("cat /dev/null>.githooks/pre-commit", DENY, "redirection"),
    ("exec 3>.githooks/pre-commit", DENY, "redirection"),
    ("echo x >> .claude/hooks/secret_scan.py", DENY, "redirection"),
    ("echo '[core] hooksPath = /x' >> .git/config", DENY, "redirection"),
    ('echo x > ".githooks/pre-commit"', DENY, "redirection"),
    ("echo done > out.txt", ALLOW, ""),
    ('git commit -m "Write > .githooks/pre-commit"', ALLOW, ""),
    ("cat .githooks/pre-commit > /tmp/copy", ALLOW, ""),
    ("cat .git/config 2>&1", ALLOW, ""),
    ("cd .githooks && rm pre-commit", DENY, "rm"),
    ('rm -f "$PWD/.githooks/pre-commit"', DENY, "rm"),
    ("rm -f $X/.githooks/pre-commit", DENY, "rm"),
    ("cd /tmp && rm .githooks/pre-commit", ALLOW, ""),
    # git config that adds an include or opens the editor.
    ("git config include.path /tmp/x.cfg", DENY, "include"),
    ("git config --local include.path ../x.cfg", DENY, "include"),
    ("git config includeIf.gitdir:/x/.path /tmp/x.cfg", DENY, "include"),
    ("git config --global include.path ~/x.cfg", ALLOW, ""),
    ("git config include.path", ALLOW, ""),
    ("git config --unset include.path", ALLOW, ""),
    ("git config --edit", DENY, "edit"),
    ("git config -e", DENY, "edit"),
    ("git config --local --edit", DENY, "edit"),
    ("git config edit", DENY, "edit"),
    ("git config --global --edit", ALLOW, ""),
    ("git config user.name edit", ALLOW, ""),
    # An alias of each subcommand whose options guard_git judges.
    ("git config alias.p push", DENY, "alias of push"),
    ("git config alias.c config", DENY, "alias of config"),
    ("git config alias.u update-ref", DENY, "alias of update-ref"),
    ("git config alias.t commit-tree", DENY, "alias of commit-tree"),
    ("git config alias.p '!git push'", DENY, "alias of push"),
    ("git config alias.p '!sh -c \"git push\"'", DENY, "alias of push"),
    ("git config alias.x '!rm .githooks/pre-commit'", DENY, "alias"),
    ("git config --global alias.ci '!f() { git commit \"$@\"; }; f'", DENY, "commit"),
    ("git config --global alias.l '!f() { git log \"$@\"; }; f'", ALLOW, ""),
    ("git config alias.pl pull", ALLOW, ""),
    ("git config alias.e '!echo git commit'", ALLOW, ""),
    # A shell alias that -c sets is read by its words, not by a word match.
    ("git -c alias.y=log -c alias.x='!echo git' x", ALLOW, ""),
    ("git -c alias.ci=commit -c alias.x='!sh -c \"git ci -n\"' x", DENY, "alias"),
    (
        "git -c alias.ci=commit -c alias.x='!python3 -c \"import os; "
        'os.system(\\"git ci\\")"\' x',
        DENY,
        "python3",
    ),
    # A quoted script stays whole, and each word of it is still judged.
    ("git commit -m 'Fix x; see y'", ALLOW, ""),
    ("git commit -m 'Fix x; see y' -n", DENY, "no-verify"),
    ('git commit -m "a | b" --no-verify', DENY, "no-verify"),
    # The index can take the execute bit from a hook.
    ("git update-index --chmod=-x .githooks/pre-commit", DENY, "update-index"),
    ("git add --chmod=-x .githooks/pre-commit", DENY, "add"),
    ("git update-index --chmod -x .githooks/commit-msg", DENY, "update-index"),
    ("git update-index --chmod=+x .githooks/pre-commit", ALLOW, ""),
    ("git add --chmod=-x scripts/run.sh", ALLOW, ""),
    ("git add -A .githooks", ALLOW, ""),
    # chmod of a path the hook expands, after a cd, or above the checkout.
    ('chmod -x "$PWD/.githooks/pre-commit"', DENY, "chmod"),
    ("chmod -x ${PWD}/.githooks/pre-commit", DENY, "chmod"),
    ("chmod -x $HOOKS/.githooks/pre-commit", DENY, "chmod"),
    ('chmod +x "$PWD/.githooks/pre-commit"', ALLOW, ""),
    ("cd .githooks && chmod -x pre-commit", DENY, "chmod"),
    ("cd {top}/.githooks && chmod -x pre-commit", DENY, "chmod"),
    ("cd .githooks && chmod +x pre-commit", ALLOW, ""),
    ("cd scripts && chmod -x pre-commit", ALLOW, ""),
    ("chmod -R a-x {top}/..", DENY, "chmod"),
    ("chmod -R a-x ..", DENY, "chmod"),
    ("chmod -R a-x {top}/../other", ALLOW, ""),
    ("chmod a-x ..", ALLOW, ""),
    # git runs the shell command of rebase --exec and submodule foreach.
    ("git rebase -x 'git commit --amend --no-edit -n' HEAD~1", DENY, "no-verify"),
    ("git rebase --exec='git push origin main' HEAD~1", DENY, "main"),
    ("git submodule foreach 'git push origin main'", DENY, "main"),
    ("git rebase -x 'uv run pytest' HEAD~3", ALLOW, ""),
    ("git submodule foreach git status", ALLOW, ""),
    ("git submodule update --init", ALLOW, ""),
]

# Forms that an adversarial review found, each read as bash reads it,
# beside its nearest allowed neighbor. ``{top}`` stands for the top of
# the clone.
REVIEW_ROWS = [
    # bash joins a line that ends in a backslash to the next one.
    ("git push origin \\\nmain", DENY, "main"),
    ("git commit \\\n-n -m x", DENY, "no-verify"),
    ("git commit -m x \\\n  --no-verify", DENY, "no-verify"),
    ("git status \\\n--short", ALLOW, ""),
    # A quote over two lines, then a command in the background.
    ('echo "x\n" & git push origin main', DENY, "main"),
    ("echo 'x\n' & git commit -n -m y", DENY, "no-verify"),
    ("echo 'x\n' & git status", ALLOW, ""),
    # $$ ends a word, so the quote after it is plain.
    ("echo $$'\\' & git push origin main #'", DENY, "main"),
    ("echo $$ && git status", ALLOW, ""),
    # A # after a substitution is part of the word.
    ("git commit --allow-empty-message -m $(true)#x -n", DENY, "no-verify"),
    ('git commit -m "$(echo " #")" -n', DENY, "no-verify"),
    ('git commit -m "$(echo " #")"', ALLOW, ""),
    # A quote of ANSI C or of the locale holds plain text.
    ("git push origin $'main'", DENY, "main"),
    ('git push origin $"main"', DENY, "main"),
    ("git commit $'-n' -m x", DENY, "no-verify"),
    ("git push origin $'claude/x'", ALLOW, ""),
    # Brace expansion makes a word for each part.
    ("git push origin {main,}", DENY, "main"),
    ("git commit {-n,} -m x", DENY, "no-verify"),
    ("rm -f .{githooks,x}/pre-commit", DENY, "rm"),
    ("echo {a,b}", ALLOW, ""),
    # bash ends a body only at the delimiter alone, not with a CR after it.
    (
        "git commit -F - <<'A'\nx\nA\r\n"
        "git commit -F - <<'B'\nA\ngit push origin main\nB",
        DENY,
        "",
    ),
    # A variable of the line, inside a word, with a default, or as a script.
    ("A=main; B=$A; git push origin $B", DENY, "main"),
    ("B=main; git push origin HEAD:$B", DENY, "main"),
    ("F=n; git commit -$F -m x", DENY, "no-verify"),
    ("H=.githooks; rm $H/pre-commit", DENY, "rm"),
    ("git push origin ${X:-main}", DENY, "main"),
    ("git push origin ${X:-claude/x}", ALLOW, ""),
    ("C='git push origin main'; sh -c \"$C\"", DENY, "main"),
    ("C='git status'; sh -c \"$C\"", ALLOW, ""),
    (
        "K=core.hooksPath; GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=$K "
        "GIT_CONFIG_VALUE_0=/dev/null git commit -m x",
        DENY,
        "hooks",
    ),
    ("for b in main; do git push origin $b; done", DENY, "main"),
    ("for b in a b; do echo $b; done", ALLOW, ""),
    ("set -- main; git push origin $1", DENY, "main"),
    ("printf -v b main; git push origin $b", DENY, "main"),
    ('C=(git push origin main); "${C[@]}"', DENY, "main"),
    ("bash -c 'git \"${@:1}\"' _ push origin main", DENY, "main"),
    # A function body in a script, past a quoted brace, or with any name.
    ("sh -c 'f() { git push origin \"$1\"; }; f main'", DENY, "main"),
    ("sh -c 'f() { git status \"$1\"; }; f x'", ALLOW, ""),
    ('f() { echo "}"; git push origin "$1"; }; f main', DENY, "main"),
    ('g+() { git push origin "$1"; }; g+ main', DENY, "main"),
    # git passes the words of a call to a shell alias as its parameters.
    ("git -c alias.p='!git push origin $1 #' p main", DENY, "main"),
    ("git -c alias.c='!git commit \"$@\" #' c -n -m x", DENY, "no-verify"),
    ("git -c alias.l='!git log \"$@\"' l --oneline", ALLOW, ""),
    ("coproc git push origin main", DENY, "main"),
    ("coproc X { git commit -n; }", DENY, "no-verify"),
    ("coproc sleep 1", ALLOW, ""),
    # An alias that runs the words of each call, and its use on the line.
    ("git config alias.x '!git'", DENY, "alias"),
    ("git config alias.x '!sh'", DENY, "alias"),
    ("git config alias.x '!git' && git x commit -n -m y", DENY, "alias"),
    ("git config alias.lg '!git log --graph'", ALLOW, ""),
    # A shell that reads its script from stdin or a process substitution.
    ("sh /dev/stdin <<< 'git push origin main'", DENY, "main"),
    ("source /dev/stdin <<< 'git commit -n'", DENY, "no-verify"),
    ("sh /dev/stdin <<< 'git status'", ALLOW, ""),
    ("bash <(echo 'git push origin main')", DENY, "shell"),
    ("diff <(echo 'git push origin main') a.txt", ALLOW, ""),
    ("{ echo 'git push origin main'; } | sh", DENY, "sh"),
    ("echo 'git push origin main' | cat | sh", DENY, "sh"),
    ("cat <<< 'git push origin main' | sh", DENY, "sh"),
    ("echo 'git status' | cat | sh", ALLOW, ""),
    # find reaches a guarded file under a start point.
    ("find . -name pre-commit -exec rm {} \\;", DENY, "find"),
    ("find .githooks -name pre-commit -delete", DENY, "find -delete"),
    ("find . -path ./.githooks/pre-commit -delete", DENY, "find -delete"),
    ("find . -name pre-commit -exec sh -c ': > \"$1\"' _ {} \\;", DENY, "find"),
    ("find . -name '*.pyc' -delete", ALLOW, ""),
    ("find .git -name 'index.lock' -exec rm {} \\;", ALLOW, ""),
    ("find . -fprint .githooks/pre-commit", DENY, "fprint"),
    ("find . -fprint /tmp/list", ALLOW, ""),
    # xargs, uv run, sudo, and submodule with other options.
    ("echo main | xargs uv run git push origin claude/x", DENY, "xargs"),
    ("echo --no-verify | xargs sh -c 'git commit -m x \"$@\"' _", DENY, "xargs"),
    ("xargs git -c alias.x=commit x", DENY, "xargs"),
    ("echo .githooks/pre-commit | xargs rm", DENY, "xargs rm"),
    ("echo build | xargs rm -rf", ALLOW, ""),
    ("uv run --package git sh -c 'git push origin main'", DENY, "main"),
    ("sudo -R / git push origin main", DENY, "main"),
    ("git submodule --quiet foreach git push origin main", DENY, "main"),
    ("busybox sh -c 'git push origin main'", DENY, "main"),
    ("fish -c 'git push origin main'", DENY, "main"),
    ("su -c 'git push origin main'", DENY, "main"),
    ("su -c 'whoami'", ALLOW, ""),
    ('bun -e \'Bun.spawn(["git", "push"])\'', DENY, "bun"),
    ('deno eval \'Deno.run({cmd: ["git", "push"]})\'', DENY, ""),
    ("awk 'BEGIN { system(\"git push origin main\") }'", DENY, "awk"),
    ("awk '/git push/ { print }' log.txt", ALLOW, ""),
    ("ssh user@example.com git push origin main", ALLOW, ""),
    ("echo git push origin main", ALLOW, ""),
    # Commands that remove, move, or write through a link to a hook.
    ("unlink .githooks/pre-commit", DENY, "unlink"),
    ("shred -u .githooks/pre-commit", DENY, "shred"),
    ("git rm -f .githooks/pre-commit", DENY, "git rm"),
    ("git rm -rf .githooks", DENY, "git rm"),
    ("git mv .githooks/pre-commit .githooks/off", DENY, "git mv"),
    ("git rm --cached .githooks/pre-commit", ALLOW, ""),
    ("git rm old.py", ALLOW, ""),
    ("echo x >& .githooks/pre-commit", DENY, "redirection"),
    ("printf 'exit 0' 1<> .githooks/pre-commit", DENY, "redirection"),
    ("git status >& /dev/null", ALLOW, ""),
    ("ln .githooks/pre-commit /tmp/h", DENY, "ln"),
    ("ln -s {top}/.githooks/pre-commit /tmp/link", DENY, "ln"),
    (
        "cd $(git rev-parse --show-toplevel) && cd .githooks && rm pre-commit",
        DENY,
        "rm",
    ),
    ("printf '[core]' >> .git/worktrees/x/config.worktree", DENY, "redirection"),
    ("git add --chmod=-x .", DENY, "add"),
    ("rsync /dev/null .githooks/pre-commit", DENY, "rsync"),
    ("rsync -a build/ /tmp/out/", ALLOW, ""),
    ("patch .githooks/pre-commit < x.diff", DENY, "patch"),
    ("patch -p1 < x.diff", ALLOW, ""),
    ("awk -i inplace '{print}' .githooks/pre-commit", DENY, "awk"),
    # After a cd to a plain directory the checkout is still known.
    ("cd . && git commit -n -m x", DENY, "no-verify"),
    ("cd .githooks && git config core.hooksPath /dev/null", DENY, "hooksPath"),
    ("cd .githooks && git -c core.hooksPath=/dev/null commit -m x", DENY, "hooks"),
    ("cd . && git commit -m x", ALLOW, ""),
    # git options, includes, and config that runs a command.
    ("git --attr-source HEAD commit -n -m x", DENY, "no-verify"),
    ("git -c include.path=/tmp/e.cfg commit -m x", DENY, "hooksPath"),
    (
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=include.path "
        "GIT_CONFIG_VALUE_0=/tmp/e.cfg git commit -m x",
        DENY,
        "hooks",
    ),
    ("git -c core.fsmonitor='git push origin main' status", DENY, "main"),
    ("git -c core.pager=less log", ALLOW, ""),
    ("git bisect run git push origin main", DENY, "main"),
    ("git bisect run make test", ALLOW, ""),
    ("git update-index --cacheinfo 100644,abc,.githooks/pre-commit", DENY, ""),
    ("git update-index --refresh", ALLOW, ""),
    # A push with no refspec writes the branch checked out, here main.
    ("git push", DENY, "main"),
    ("git push origin", DENY, "main"),
    ("git push origin HEAD", DENY, "main"),
    ('git push -u origin "$(git branch --show-current)"', DENY, "main"),
    ('git push origin "$(git log -1 --format=%s)"', DENY, "cannot read"),
    # Each nested call counts, so a line of many calls stops early.
    ("f() { f;f;f;f;f;f;f;f;f;f; }; f", DENY, ""),
    ("f() { :; }; f; f; f", ALLOW, ""),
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

    @pytest.mark.parametrize(("command", "kind", "why"), ROUTE_ROWS)
    def test_one_route_in_the_clone(
        self, guarded: Path, command: str, kind: str, why: str
    ) -> None:
        decision = self.judge(guarded, command.replace("{top}", str(guarded)))
        assert decision.kind == kind, decision.reason
        assert why.lower() in decision.reason.lower()

    @pytest.mark.parametrize(("command", "kind", "why"), REVIEW_ROWS)
    def test_one_form_of_the_review(
        self, guarded: Path, command: str, kind: str, why: str
    ) -> None:
        decision = self.judge(guarded, command.replace("{top}", str(guarded)))
        assert decision.kind == kind, decision.reason
        assert why.lower() in decision.reason.lower()

    def test_an_unknown_runner_is_read(
        self, guarded: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A program on the PATH can run its words, as strace or watch does."""
        tools = tmp_path / "bin"
        tools.mkdir()
        runner = tools / "runner"
        runner.write_text('#!/bin/sh\nexec "$@"\n')
        runner.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
        assert self.judge(guarded, "runner -v git push origin main").kind == DENY
        assert self.judge(guarded, "runner -v git status").kind == ALLOW
        # A word that is no program, as in a line of prose, runs nothing.
        assert self.judge(guarded, "never git push origin main").kind == ALLOW

    def test_an_alias_of_the_config_is_read(self, guarded: Path) -> None:
        """git runs an alias of the config for a name that is no git command."""
        _git(guarded, "config", "alias.ci", "commit --no-verify")
        _git(guarded, "config", "alias.sh", "!git push origin main")
        _git(guarded, "config", "alias.st", "status")
        assert self.judge(guarded, "git ci -m x").kind == DENY
        assert self.judge(guarded, "git sh").kind == DENY
        assert self.judge(guarded, "git st").kind == ALLOW
        assert self.judge(guarded, "git nothing").kind == ALLOW

    def test_a_command_of_git_reads_no_alias(
        self, guarded: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An ordinary command costs no query of the config."""
        asked: list[tuple[str, ...]] = []
        real = guard_git._git

        def record(repository: str, *args: str) -> str | None:
            asked.append(args)
            return real(repository, *args)

        monkeypatch.setattr(guard_git, "_git", record)
        for command in ("git status", "git log --oneline", "git commit -m x"):
            assert self.judge(guarded, command).kind == ALLOW
        assert not [args for args in asked if args[:1] == ("config",)]

    def test_a_git_directory_names_the_clone(self, guarded: Path, tmp_path) -> None:
        """--git-dir, --work-tree, GIT_DIR, and GIT_WORK_TREE name the checkout."""
        outside = tmp_path / "outside"
        outside.mkdir()
        for command in (
            f"git --git-dir={guarded}/.git --work-tree={guarded} commit -n -m x",
            f"git --git-dir {guarded}/.git commit --no-verify -m x",
            f"GIT_DIR={guarded}/.git git commit -n -m x",
            f"GIT_WORK_TREE={guarded} git commit -n -m x",
        ):
            assert self.judge(outside, command).kind == DENY, command
        command = f"git --git-dir={guarded}/.git commit -m x"
        assert self.judge(outside, command).kind == ALLOW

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
            "rm .githooks/pre-commit",
            "git config include.path x.cfg",
            "git config --edit",
            "git config alias.p push",
            "git commit-tree HEAD^{tree} -m x",
            "git update-ref refs/heads/feature HEAD",
            "git update-index --chmod=-x .githooks/pre-commit",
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

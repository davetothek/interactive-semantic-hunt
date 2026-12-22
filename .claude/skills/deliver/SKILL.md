---
name: deliver
description: >-
  Take one or more issues from a brief to a merged pull request with
  agents: pick the tier of the change, brief an implementer, get one
  review when the tier asks for it, scan the public text, push, open the
  pull request, wait for CI, and merge. Use it whenever the session
  delegates a change to an agent, or the user says "deliver", "ship",
  "open and merge", or names issues for agents to do.
argument-hint: "#N [#M ...]"
---

# Deliver `$ARGUMENTS`

The session that runs this skill is the lead. The lead briefs agents,
reads diffs, and merges. It does not write the change itself, and it does
not repeat a check that an agent or CI already ran.

## 1. Pick the tier

Pick one tier for each change. The tier sets the agents and the models.

| tier | what it covers | implementer | review |
|---|---|---|---|
| small | docs, tests, a contained fix in one module, a skill or a rule | sonnet | none. CI is the review |
| normal | a feature or a fix across modules or interfaces | sonnet | one round, sonnet `verifier` |
| risky | the HTTP server, a login, a path that a client names, parsing of untrusted input, the schema, ranking, a data migration | opus | adversarial, opus `verifier` |

When the tier is not clear, take the higher one. A change of ranking,
prefixes, or chunking also needs `/benchmark` or `/chunk-diff`.

## 2. Batch

Give issues that touch the same files to one implementer, with one commit
for each issue. That saves a rebase, a review, and a CI run for each
issue. Keep a risky change apart from the rest, so its review stays
small.

## 3. Brief the implementer

Start the agent with `isolation: "worktree"` and the model of the tier.
The brief holds:

- The issues, and the decision of the user for each, word for word.
- The files to read first, from the map in `.claude/CLAUDE.md`.
- `/work-issue` for each issue, with the changes below.
- While you work, run lint, the type checker, and the tests of the
  modules you change. Run `/check` once, before the last commit.
- Commit only. Do not push, and do not open a pull request.
- Run ish only with a scratch `HOME`, scratch XDG directories, a scratch
  `ISH_CONFIG`, and a fake `OLLAMA_HOST` and fake models.
- Do not wait in a loop on `pgrep -f`. It finds its own shell.
- Report once, in your final message, in at most 200 words: the commits,
  the tests that pin each change, the `/check` result, and what you left
  alone. Send no message before it.

## 4. Review, when the tier asks

Give the `verifier` agent the branch, the issues, and the decisions of
the user. Do not give it the opinion of the implementer. For a risky
change, ask it to attack: input from a client, paths, links, races,
limits, and error texts that tell too much. It runs probes and the tests
it needs, not the whole suite.

Send its findings to the implementer with `SendMessage`. Stop after two
rounds. When findings remain after two rounds, decide with the diff in
front of you, or ask the user.

## 5. Read the diff

Read `git diff origin/main...BRANCH`, not the reports. Check the scope,
the changelog line, and the commit form. The `commit-msg` hook already
checks the length of the subject, a full stop at its end, and a line that
credits an assistant. Do not run `/check` again. The implementer ran it,
and CI runs it on four versions of Python.

## 6. Make the text public

Write the pull request body with `/pr`, and any issue or comment text, to
files in the scratchpad. Scan each one:

```
uv run poe scan-text BODY_FILE
```

The git hooks scan each commit, `guard_git` scans the push, and gitleaks
scans it again in CI. The `secret-checker` agent is for a risky change,
or for text that quotes a file outside this repository.

A security defect gets no public issue before its pull request opens.
Its commit carries `Closes #ISSUE`. File the issue when the pull request
opens, and describe the class of defect, not the steps to use it.

## 7. Push, open, wait, merge

```
git push -u origin BRANCH
gh pr create --base main --head BRANCH --title TITLE --body-file BODY_FILE
gh pr checks N --watch --fail-fast
gh pr merge N --merge
git fetch origin main && git merge --ff-only origin/main   # on main only
```

Before the merge, read `gh pr checks N | cut -f2 | sort | uniq -c`.
Merge only when each check reads `pass` or `skipping`, because the
watch can end at zero while a check is cancelled. Never merge over a
red check. Rerun a job that GitHub cancelled with no step run. When `main` moved, rebase the next branch
and push it with `--force-with-lease`. Then wait for CI again.

`platforms (macos-15)` is the one exception while issue #397 is open. Do
not wait for it, and do not rerun it. Merge when each other check reads
`pass` or `skipping`. When a step of that job ran and failed, name the
failure in your report to the user.

## 8. Report to the user

One short paragraph for each pull request: what changed for a user, the
pull request URL, and what is left open.

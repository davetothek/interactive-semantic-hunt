---
name: pr
description: >-
  Write a pull request for the current branch in this repository's house
  style — Why, What, Proof, Checks — show it to the user, and after they
  confirm, push the branch and open the pull request, or update the one
  that is open. Only the user starts this.
disable-model-invocation: true
---

# Pull request

A pull request needs the branch on GitHub. Push it before you open the pull
request: `gh pr create` asks in a prompt where to push, and a session has no
prompt to answer.

## 1. Check before you write

Stop at the first step that fails, and say what to do.

```
git rev-parse --abbrev-ref HEAD
git status --short
git fetch origin main
git log --oneline origin/main..HEAD
```

- The branch is not `main`. A hook blocks a push to `main`.
- Nothing is left uncommitted. Ask the user to commit or stash it. Do not
  commit it yourself.
- The branch holds commits that `main` does not.
- Each change a user of the tool would notice has a line under
  `## Unreleased` in `CHANGELOG.md`.
- `/check` passed on the head of the branch in this session. If not, run it
  and report the result first.

Look for an open pull request of the branch:

```
gh pr view --json number,url,state,title 2>/dev/null
```

When one is open, this run updates its title and body.

## 2. Gather

```
git log --format='%h %s%n%b' origin/main..HEAD
git diff --stat origin/main..HEAD
```

Collect every `Closes #N` from the commit bodies. Read the measurements in
the commit bodies, which the Proof section repeats.

## 3. Write the body

Four sections, in this order. Prose in the house style: active voice, short
sentences, no marketing words.

```
## Why

What was wrong or missing, in the user's terms. Say what it cost when it was
a defect: the number of lines logged, the hours waited, the results lost.

## What

What changed, as a list. One item per commit or per decision. Name the file
when the reader would look for it.

## Proof, not assertion

A table or a list of what was checked and what it showed. A measurement
before and after. A command run and what it printed. Not "should work".
Say what was not checked, such as a system the tests only fake.

## Checks

Test count, coverage, lint and type check state. `poe hooks` when hooks
changed.

Closes #N
Closes #M

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

Title: the subject of the main commit, or one imperative sentence under 70
characters.

Write the body to a file in the scratchpad directory, not to the repository.

## 4. Show it

Print the title and body. Say whether this run opens a new pull request or
updates an open one. Ask the user to confirm, change, or stop. Do not push
and do not open anything before they answer.

## 5. Push the branch

```
git push --set-upstream origin HEAD
```

- Never force-push. When the push is refused because the remote branch
  moved, stop and report it.
- When the push fails for a sign-in, say so. `gh auth setup-git` lets git
  push with the sign-in of gh.

## 6. Open or update it

A new pull request, with no prompt:

```
gh pr create --base main --head "$(git rev-parse --abbrev-ref HEAD)" \
  --title "TITLE" --body-file BODY_FILE
```

An open pull request:

```
gh pr edit --title "TITLE" --body-file BODY_FILE
```

The `create_pull_request` tool of the GitHub server does the same, when it
is connected. Never mark the pull request ready to merge, and never merge
it.

## 7. Report

Print the URL. Show the state of the checks once:

```
gh pr checks
```

Offer, in one line, to watch the pull request for review comments and CI
failures.

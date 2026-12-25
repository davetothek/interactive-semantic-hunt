---
name: release
description: >-
  Cut a release of ish from start to PyPI: set the version, promote the
  changelog, prove the build, commit, tag locally, open the release pull
  request, merge it when CI passes, push the tag that publishes, and confirm
  the upload. Only the user starts this.
disable-model-invocation: true
argument-hint: "[X.Y.Z]"
---

# Release

A version bump is its own pull request, merged with a merge commit. It is
never bundled with other work. The tag push is the publish. The user starts
this skill, and the skill then runs to the end without a hand-over. It
stops at the first step that fails, and it reports what failed.

## 0. Name the version

`X.Y.Z` below is the version of this release. When the user named one,
it is `$ARGUMENTS`. When not, the changelog names it:

```
uv run poe release --next
```

An entry under `### Added`, `### Changed`, `### Removed`, or
`### Deprecated` raises the minor number, and a fix alone raises the
patch. The major number stays at 0 until the user says that ish is out
of beta. Never cut 1.0.0 or later without that word.


## 1. Refuse a dirty tree

```
git status --porcelain
```

Anything printed: stop. Say what is uncommitted. Do not stash it yourself.

## 2. Refuse an empty changelog

Read `CHANGELOG.md`. `## Unreleased` must hold at least one entry. When it
is empty, stop and list the commits since the last tag, so the user can say
what a reader should be told:

```
git log --oneline "$(git describe --tags --abbrev=0)"..HEAD
```

## 3. Branch

```
git fetch origin main
git switch -c release/X.Y.Z origin/main
```

For a fix that cannot wait for `main`, the branch is `hotfix/X.Y.Z` from the
previous tag, with the fix cherry-picked:

```
git switch -c hotfix/X.Y.Z vPREVIOUS
git cherry-pick <sha>
```

## 4. Cut

```
uv run poe release X.Y.Z
```

Run it with the `XDG_CONFIG_HOME` of the user. git reads its identity
there, and the commit of the release fails without it.

The script sets `version` in `pyproject.toml`, renames `## Unreleased` to the
version and today's date, relocks, runs `poe check`, commits `Release X.Y.Z`,
and tags `vX.Y.Z` locally. When any step fails it puts the files back and
nothing is committed. Read its message and stop.

The script prints a push of the branch and the tag together. Do not run it.
The tag goes out in step 8, after the merge.

## 5. Push the branch, and open the pull request

```
git push -u origin release/X.Y.Z
gh pr create --base main --title "Release X.Y.Z" --body-file <file>
```

The body has the four sections of `/pr`. Why: what the release ships, in
one or two sentences. What: the version set and relocked, the changelog
section renamed, and the pull requests that hold the changes. Proof: the
`poe check` result that `poe release` printed. Checks: the tag exists
locally and is not pushed.

When `gh` answers "must be a collaborator", the active account cannot write
to the repository. Run the same `gh` command with the token of the account
that owns it: `GH_TOKEN="$(gh auth token -u OWNER)" gh ...`, where `OWNER`
is the owner in the `origin` URL.

## 6. Wait for CI

```
gh pr checks <N> --watch --fail-fast
```

Then read the state of each check. Do not trust the exit code of the
watch: it can end at zero while a check is cancelled.

```
gh pr checks <N> | cut -f2 | sort | uniq -c
```

Merge only when each check reads `pass` or `skipping`. A check that
reads `fail` or `cancel`: stop. Read its job. A job that GitHub
cancelled with no step run had no runner. Run it again with
`gh run rerun <run-id> --failed`, and wait for it. Report a check that
ran and failed, with its log. Do not merge.

`platforms (macos-15)` is the one exception while issue #34 is open. Do
not wait for it, and do not rerun it. Merge when each other check reads
`pass` or `skipping`. When a step of that job ran and failed, name the
failure in your report to the user.

## 7. Merge with a merge commit

```
gh pr merge <N> --merge
```

A merge commit keeps the tagged commit reachable from `main`. Never squash
or rebase a release. Never pass `--admin`.

## 8. Publish

Run `uv run poe scan-all --github` first. On a non-zero exit, stop, report, and push no tag.

```
git fetch origin main
git push origin vX.Y.Z
```

Run the two as separate commands. `guard_git` judges a whole command line
before any of it runs, so a push chained after the fetch is judged against
the `origin/main` from before the fetch.

`guard_git` allows this one push. It checks that the tag commit is on
`origin/main` and that `pyproject.toml` there declares the version. A deny
names what is wrong: stop and report it. Never move, delete, or push again
a tag that is out.

## 9. Confirm the upload

```
gh run list --workflow release.yml --limit 1
gh run watch <run-id> --exit-status
curl -s https://pypi.org/pypi/interactive-semantic-hunt/json
```

The run must pass, and `info.version` on PyPI must read `X.Y.Z`. PyPI
can lag the run by a minute. A failed run after the tag is out: stop and
report the log. Do not retry by moving the tag.

## 10. Release the extension when it owes one

The VS Code extension ships apart, with `/release-vscode`, and talks to
the `ish` that is installed. It calls eight tools of `ish mcp`:
`index_exists`, `search_code`, `refresh_index`, `index_status`,
`complete_filter`, `list`, `chat`, and `chats`. The Chat view calls
`list` for the filters and `chat` for each turn. `chats` serves the
history, the pin and the delete of a kept chat, and the commands of a
chat. When the Chat view reads a server, `ish remote mcp` answers
`chat`, `chats`, and `list`. The extension also runs `ish ask` and
`ish remote ask`. Read what this release changed in the tools:

```
git diff "$(git describe --tags --match 'v[0-9]*' --abbrev=0 vX.Y.Z^)" vX.Y.Z -- src/ish/interfaces/mcp/server.py src/ish/interfaces/mcp/chats.py src/ish/interfaces/mcp/remote.py
```

The package of the extension also holds two files of the Python package.
Read what changed in them since the last release of the extension:

```
git log --oneline "$(git describe --tags --match 'vscode-v*' --abbrev=0 vX.Y.Z)"..vX.Y.Z -- \
  src/ish/interfaces/assets/editing.js src/ish/interfaces/assets/editing_field.js
```

A change there that a user can notice owes a release of the extension.
It needs an entry in `contrib/vscode/CHANGELOG.md`. When it has none,
stop and say so.

Then ask the extension what it owes:

```
uv run poe release-vscode --next
```

It prints a version when `contrib/vscode/CHANGELOG.md` holds an entry
under `## Unreleased`. Then run steps 1 to 10 of `/release-vscode` now,
with that version, and no hand-over. It prints nothing when the extension
owes no release. When it prints nothing but a tool above changed its
name, an argument, or its reply, stop and say so. The extension then
needs a change and a changelog entry before its release.

## 11. Report

The pull request URL, the merge commit, the tag, the release run, the
version PyPI shows, and what step 10 found. When step 10 released the
extension, the same for it, with the version the Marketplace shows.

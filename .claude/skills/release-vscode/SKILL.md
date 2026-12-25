---
name: release-vscode
description: >-
  Cut a release of the VS Code extension from start to the Marketplace: set
  its version, promote its changelog, prove the build, commit, tag locally,
  open the release pull request, merge it when CI passes, push the tag that
  publishes, and confirm the listing. Start it when the user asks for a
  release of the extension. `/release` also runs it when the extension
  owes a release.
argument-hint: "[X.Y.Z]"
---

# Release the VS Code extension

The extension in `contrib/vscode` has a version and a changelog of its
own, and ships apart from the package. Its release has the shape of
`/release`: a version bump is its own pull request, merged with a merge
commit, and the tag push is the publish. The user starts this skill, and
the skill then runs to the end without a hand-over. It stops at the first
step that fails, and it reports what failed.

## 0. Name the version

`X.Y.Z` below is the version of this release. When the user named one,
it is `$ARGUMENTS`. When not, the changelog names it:

```
uv run poe release-vscode --next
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

Read `contrib/vscode/CHANGELOG.md`. `## Unreleased` must hold at least one
entry. When it is empty, stop and list the commits that changed the
extension since its last tag, so the user can say what a reader should be
told:

```
git log --oneline "$(git describe --tags --match 'vscode-v*' --abbrev=0)"..HEAD -- contrib/vscode \
  src/ish/interfaces/assets/editing.js src/ish/interfaces/assets/editing_field.js
```

Before the first tag of the extension, list every commit of the folder:

```
git log --oneline -- contrib/vscode
```

The package also holds `editing.js` and `editing_field.js` of
`src/ish/interfaces/assets/`. Read what changed in them since the last tag
of the extension:

```
git log --oneline "$(git describe --tags --match 'vscode-v*' --abbrev=0)"..HEAD -- \
  src/ish/interfaces/assets/editing.js src/ish/interfaces/assets/editing_field.js
```

Each change that a user of the extension can notice needs an entry under
`## Unreleased`. When one has none, stop and name the commit. Before the
first tag of the extension, there is nothing to compare.

## 3. Branch

```
git fetch origin main
git switch -c release/vscode-X.Y.Z origin/main
```

## 4. Cut

```
uv run poe release-vscode X.Y.Z
```

The script sets the version in `package.json` and `package-lock.json`,
renames `## Unreleased` of the changelog of the extension to the version
and today's date, runs `npm ci` and `npm run check`, commits `Release the
VS Code extension X.Y.Z`, and tags `vscode-vX.Y.Z` locally. When any step
fails it puts the files back and nothing is committed. Read its message
and stop.

The script prints a push of the branch and the tag together. Do not run
it. The tag goes out in step 8, after the merge.

## 5. Push the branch, and open the pull request

```
git push -u origin release/vscode-X.Y.Z
gh pr create --base main --title "Release the VS Code extension X.Y.Z" --body-file <file>
```

The body has the four sections of `/pr`. Why: what the release ships, in
one or two sentences. What: the version set in the manifest and the lock
file, the changelog section renamed, and the pull requests that hold the
changes. Proof: the result of `npm run check` that the script printed.
Checks: the tag exists locally and is not pushed.

When `gh` answers "must be a collaborator", run the same `gh` command with
the token of the account that owns the repository, as `/release` says.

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
git push origin vscode-vX.Y.Z
```

Run the two as separate commands, because `guard_git` judges a whole
command line before any of it runs.

`guard_git` allows this one push. It checks that the tag commit is on
`origin/main` and that `contrib/vscode/package.json` there declares the
version. A deny names what is wrong: stop and report it. Never move,
delete, or push again a tag that is out.

## 9. Confirm the listing

```
gh run list --workflow publish-vscode.yml --limit 1
gh run watch <run-id> --exit-status
npx --yes @vscode/vsce@4.1.1 show davetothek.ish --json
```

The run must pass, and `versions[0].version` of the last command must
read `X.Y.Z`. The Marketplace checks a new version before it lists
it, so the listing can lag the run by some minutes. `undefined` means the
Marketplace lists no version yet.

A failed run after the tag is out: stop and report the log. Do not retry
by moving the tag. A run that fails at the publish step with a refusal of
the token means the trusted publishing policy of the publisher does not
name this repository and `publish-vscode.yml`. Only the owner of the
publisher can change that, at the Trusted Publishing tab of the publisher.

## 10. Report

The pull request URL, the merge commit, the tag, the publish run, and the
version the Marketplace shows.

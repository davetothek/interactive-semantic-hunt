# Workflow

## Branches and commits

- Work on a branch from `origin/main`. Never commit on `main`. Never push to
  `main`. A hook blocks the push.
- Push only to the branch you were told to use.
- One issue per commit. Put `Closes #N` in the body.
- A change a user of the tool would notice gets a line under `## Unreleased`
  in `CHANGELOG.md`, in the same commit. `poe release` promotes that section
  and refuses an empty one.
- Do not discard uncommitted work. `git checkout -- <path>`, `git restore
  <path>`, `git reset --hard`, and `git stash drop` are blocked by a hook.
  Use `git stash` to set work aside, or commit it.
- Never force-push a branch you did not create.
- Before a pull request, an issue, or a comment, run `poe scan-text` on
  its text. The git hooks and the push guard scan each commit.

## Agents

- Deliver a change through agents with `/deliver`. It sets the tier of
  the change, the model of each agent, and the one review a tier needs.
- An agent reports once, in its final message.

## Before you say a task is done

- Run `/check`. It runs lint, the type checker, the test suite at 100 %
  coverage, and the hook tests. As root it runs the suite as an unprivileged
  user, because six permission tests pass for the wrong reason as root.
- A new line of code arrives with the test that reaches it.
- A fixed defect arrives with a test that names it.

## Visibility

- Only the user changes the visibility of the repository. Never run a command
  that makes it public.
- `poe scan-all --github` must pass before a release and before the
  repository becomes public.

## Pull requests

- Do not open a pull request unless the user asks. Use `/pr` when they do.
  `/release` opens and merges its own.
- Reference the issues the branch closes. Describe what was measured.

## Releases

- A version bump is its own pull request from a `release/X.Y.Z` or
  `hotfix/X.Y.Z` branch, merged with a merge commit. Never bundle it with
  other work. A hook blocks a bump on any other branch.
- Pushing a tag publishes to PyPI. Only `/release` pushes a tag, and only
  the user starts `/release`. It opens the release pull request, merges it
  when CI passes, and pushes the tag.
- `guard_git` allows one tag push: a single `vX.Y.Z` to `origin`, whose
  commit is on `origin/main` and whose `pyproject.toml` declares `X.Y.Z`.
- The VS Code extension has a version of its own. Its bump is its own
  pull request from a `release/vscode-X.Y.Z` branch, merged with a merge
  commit. A hook blocks a bump of `contrib/vscode/package.json` on any
  other branch.
- Pushing a tag `vscode-vX.Y.Z` publishes the extension to the
  Marketplace. Only `/release-vscode` pushes one. It runs when the user
  asks for a release of the extension, or from `/release` when the
  extension owes one. `guard_git` allows the
  tag alone, when its commit is on `origin/main` and
  `contrib/vscode/package.json` declares `X.Y.Z`.

## Dependencies

- Ask before adding a dependency. `uv add` prompts for confirmation.
- Do not add a client package for Ollama. The standard library reaches it.

## Generalize, then extend

- When a change touches behavior that more than one interface has, find
  each place that has it before you change one. Search the CLI, the TUI,
  the GUI, the MCP server, and the VS Code and Neovim clients.
- When two places decide the same thing, move the decision into one
  function, then make each place call it. Fix the defect in that
  function, once.
- Put the shared function where the dependency rules allow: the domain,
  the application, or a module of `interfaces/` that no interface owns.
  A client in another language, such as the VS Code extension, gets the
  answer from the server, in the reply of a tool.
- A new interface extends the shared function. It does not copy it.
- Name in the commit body each place that now calls the shared function.

## Scope

- Do the task asked. Do not widen it, and do not narrow it without saying so.
- Accuracy beats speed. Before a change to ranking, prefixes, or chunking,
  run `/benchmark` and report the table.
- When a change is justified by a measurement, take the measurement with
  `/measure` and put both numbers in the commit body.

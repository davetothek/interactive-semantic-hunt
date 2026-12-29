"""The steps that set up ish on a machine, defined once for every front end.

``ish setup`` asks them on a terminal, ``ish setup --status --json`` says
how each stands for a program such as the VS Code extension, and the
Setup flow of the window shows them. A command that finds the config
wrong, such as ``ish remote`` with no server, asks the step that fixes
it.

Each step reads how it stands, offers a few choices with one marked as
recommended, and writes what a person chose to the config file of the
user. The clients beside ish, such as the completion and the editors,
are the targets of ``ish install``, and the front ends list them after
these steps.
"""

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ish import programs
from ish.application import named_servers
from ish.settings import Settings

# The name of the step that sets the language model.
ANSWERS = "answers"
# The value of a choice that asks the person to type a value.
TYPED = "typed"
# The value of a choice that changes nothing.
SKIP = "skip"

Write = Callable[[Path, str, Any], Any]
Remove = Callable[[Path, str], None]


@dataclass(frozen=True, slots=True)
class Choice:
    """One answer to a step: what it writes, how it reads, and why."""

    value: str
    label: str
    note: str = ""
    recommended: bool = False


@dataclass(frozen=True, slots=True)
class Standing:
    """How a step stands: done or not, what was found, and what to do."""

    done: bool
    detail: str
    fix: str = ""


@dataclass(slots=True)
class Step:
    """One step of the setup.

    *stand* reads the state, *offer* the choices, and *apply* writes a
    choice and returns the lines that say what it did. *prompt* is the
    question a front end asks.
    """

    name: str
    title: str
    prompt: str
    stand: Callable[[Settings], Standing]
    offer: Callable[[Settings], list[Choice]]
    apply: Callable[[Settings, Choice, str], list[str]]
    typed_label: str = ""

    def recommended(self, settings: Settings) -> Choice | None:
        """Return the choice the step recommends, or None."""
        return next((c for c in self.offer(settings) if c.recommended), None)


# ----------------------------------------------------------------------
# Answers
# ----------------------------------------------------------------------

# The models a backend uses when the person names none. claude-cli has
# its own, and the anthropic backend takes none unless it is named.
ANTHROPIC_MODELS = {
    "answer_model": "claude-sonnet-5-5",
    "rerank_model": "claude-haiku-5-5",
}

# The options that the Answers step writes.
ANSWER_OPTIONS = ("language_model", "allowed_language_models", *ANTHROPIC_MODELS)


def with_answers(held: Settings, written: Settings) -> Settings:
    """Return *held* with the options of the Answers step from *written*.

    A session that is open keeps every other option, because an option of the
    command line can stand above the config files that gave *written*. It builds
    its model at a question, so with these settings the next question works.
    """
    return replace(held, **{name: getattr(written, name) for name in ANSWER_OPTIONS})


def consent(backend: str) -> str:
    """Return the one line that says where an answer sends text."""
    where = {
        "claude-cli": "Anthropic, through the claude command",
        "anthropic": "Anthropic, through its API and your key",
        "ollama": "the Ollama daemon of this machine",
    }.get(backend, backend)
    return f"An answer sends the text of the sources it reads to {where}."


def _answers_stand(settings: Settings) -> Standing:
    name = settings.language_model
    if not name:
        return Standing(False, "No language model is set, so ish answers no question.")
    if name not in settings.allowed_language_models:
        return Standing(
            False,
            f"{name} is set, but allowed_language_models does not name it.",
            "Choose it again here to allow it.",
        )
    return Standing(True, f"{name} answers questions. {consent(name)}")


def _answers_offer(
    settings: Settings,
    which: Callable[[str], str | None] = programs.find,
    environ: Mapping[str, str] | None = None,
) -> list[Choice]:
    env = os.environ if environ is None else environ
    claude = which(settings.claude_command or "claude") is not None
    key = bool(env.get("ANTHROPIC_API_KEY"))
    choices = [
        Choice(
            "claude-cli",
            "Claude, through the claude command",
            consent("claude-cli")
            + ("" if claude else " The claude command is not on the path."),
            recommended=claude,
        ),
        Choice(
            "anthropic",
            "Claude, through the Anthropic API",
            consent("anthropic") + ("" if key else " Set ANTHROPIC_API_KEY first."),
            recommended=key and not claude,
        ),
        Choice("none", "No answers", "ish searches, and sends no text anywhere."),
    ]
    return choices


def _answers_apply(
    settings: Settings,
    choice: Choice,
    typed: str,
    *,
    path: Path,
    write: Write,
    remove: Remove,
) -> list[str]:
    if choice.value == "none":
        remove(path, "language_model")
        remove(path, "allowed_language_models")
        return ["ish answers no question. A search sends no text anywhere."]
    write(path, "language_model", choice.value)
    allowed = list(dict.fromkeys([*settings.allowed_language_models, choice.value]))
    write(path, "allowed_language_models", allowed)
    lines = [f"Answers come from {choice.value}. {consent(choice.value)}"]
    if choice.value == "anthropic":
        for name, model in ANTHROPIC_MODELS.items():
            if not getattr(settings, name):
                write(path, name, model)
                lines.append(f"{name} = {model}")
    return lines


# ----------------------------------------------------------------------
# Embedding
# ----------------------------------------------------------------------


def _embedding_stand(settings: Settings, check: Callable[[Settings], Any]) -> Standing:
    found = check(settings)[0]
    return Standing(found.level == "ok", found.detail, found.fix)


def _embedding_offer(settings: Settings) -> list[Choice]:
    """Return the choices for the model, with a pull only when it is on.

    A file of the tree that alone names the model or its backend turns
    ``ollama_pull`` off. A front end takes the recommended choice and asks
    nothing.
    """
    if settings.embedder != "ollama":
        return [Choice(SKIP, "Leave it", "Start the backend that embedder names.")]
    alone = "Start Ollama, and pull the model yourself."
    if settings.model:
        alone = f"Start Ollama, and run: ollama pull {settings.model}"
    leave = Choice(SKIP, "Leave it", alone)
    if not settings.ollama_pull:
        return [leave]
    return [
        Choice(
            "pull",
            f"Pull {settings.model or 'the model'} into Ollama",
            "About 270 MB, once. Ollama must run: ollama serve.",
            recommended=True,
        ),
        leave,
    ]


def _embedding_apply(
    settings: Settings, choice: Choice, typed: str, *, pull: Callable[[Settings], Any]
) -> list[str]:
    if choice.value != "pull":
        return []
    pull(settings)
    return [f"{settings.model or settings.embedder} answers a query."]


# ----------------------------------------------------------------------
# Server
# ----------------------------------------------------------------------


def _servers(settings: Settings) -> list[named_servers.NamedServer]:
    """Return each server that is set. A remote that is no URL is one too."""
    found = named_servers.servers(settings.remote, settings.remotes)
    if not found and settings.remote:
        return [named_servers.NamedServer(settings.remote)]
    return list(found)


def _server_stand(settings: Settings, signed_in: Callable[[Settings], Any]) -> Standing:
    """Say how the sign-in stands. The first server with no login decides."""
    told = []
    for server in _servers(settings):
        shown = server.name or server.url
        try:
            signed = signed_in(replace(settings, remote=server.url))
        except Exception as exc:
            return Standing(False, f"Cannot read the login of {shown}: {exc}")
        if signed is None:
            return Standing(
                False,
                f"{shown} is set, but this machine is not signed in.",
                f"Run: {named_servers.login_line(server.name)}",
            )
        told.append(f"Signed in to {shown} as {signed.user}.")
    if not told:
        return Standing(
            False, "No server is set. ish remote searches the tree of a server."
        )
    return Standing(True, " ".join(told))


def _server_offer(settings: Settings) -> list[Choice]:
    choices = []
    found = _servers(settings)
    if found:
        names = ", ".join(server.name or server.url for server in found)
        choices.append(Choice("login", "Sign in", f"to {names}", recommended=True))
    choices.append(
        Choice(
            TYPED,
            "Name a server",
            "The URL your team gives you, ending in /mcp.",
            recommended=not found,
        )
    )
    choices.append(Choice(SKIP, "No server", "Search the trees of this machine alone."))
    return choices


def _server_apply(
    settings: Settings,
    choice: Choice,
    typed: str,
    *,
    path: Path,
    write: Write,
) -> list[str]:
    if choice.value == TYPED:
        url = typed.strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("A server URL starts with https://")
        write(path, "remote", url)
        return [f"remote = {url}", "Sign in next: ish remote login"]
    if choice.value == "login":
        lines = [named_servers.login_line(s.name) for s in _servers(settings)]
        return [f"Run: {line}" for line in lines]
    return []


# ----------------------------------------------------------------------
# The steps
# ----------------------------------------------------------------------


def steps(
    *,
    path: Path,
    write: Write | None = None,
    remove: Remove | None = None,
    check_embedder: Callable[[Settings], Any] | None = None,
    pull: Callable[[Settings], Any] | None = None,
    signed_in: Callable[[Settings], Any] | None = None,
    which: Callable[[str], str | None] = programs.find,
    environ: Mapping[str, str] | None = None,
) -> list[Step]:
    """Return the steps, in the order a person takes them, writing to *path*."""
    from ish import bootstrap, config_file
    from ish.interfaces import doctor

    write = write or config_file.write
    remove = remove or config_file.remove
    check_embedder = check_embedder or doctor.check_embedder
    pull = pull or (lambda s: bootstrap.build_embedder(s).embed_query("ish setup"))
    signed_in = signed_in or (lambda s: bootstrap.build_login(s).signed_in())
    return [
        Step(
            "embedding",
            "Search",
            "The model that reads the files must run on this machine.",
            lambda s: _embedding_stand(s, check_embedder),
            _embedding_offer,
            lambda s, c, t: _embedding_apply(s, c, t, pull=pull),
        ),
        Step(
            ANSWERS,
            "Answers",
            "Which language model may answer questions from your files?",
            _answers_stand,
            lambda s: _answers_offer(s, which, environ),
            lambda s, c, t: _answers_apply(
                s, c, t, path=path, write=write, remove=remove
            ),
        ),
        Step(
            "server",
            "Server",
            "Does your team keep a tree on an ish server?",
            lambda s: _server_stand(s, signed_in),
            _server_offer,
            lambda s, c, t: _server_apply(s, c, t, path=path, write=write),
            typed_label="URL",
        ),
    ]


def named(all_steps: Sequence[Step], name: str) -> Step:
    """Return the step called *name*."""
    return next(s for s in all_steps if s.name == name)


def status(all_steps: Sequence[Step], settings: Settings) -> list[dict[str, Any]]:
    """Return how each step stands, with its choices, as plain data."""
    report = []
    for step in all_steps:
        try:
            stood = step.stand(settings)
        except Exception as exc:
            stood = Standing(False, f"The check failed: {exc}")
        report.append(
            {
                "name": step.name,
                "title": step.title,
                "prompt": step.prompt,
                "done": stood.done,
                "detail": stood.detail,
                "fix": stood.fix,
                "choices": [
                    {
                        "value": c.value,
                        "label": c.label,
                        "note": c.note,
                        "recommended": c.recommended,
                    }
                    for c in step.offer(settings)
                ],
            }
        )
    return report

"""``ish setup``: take the steps that set up ish, on a terminal.

Each step that is not done takes its recommended choice, and asks
nothing. ``--url`` names the server of a team and signs in to it. With
``--ask``, each step says what it found and offers its choices, and
Enter takes the recommended one. ``--status`` prints how each step
stands and asks nothing, and with ``--json`` it prints the data that
the VS Code extension reads.
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from ish.interfaces import setup
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain
from ish.settings import ConfigError, Settings, user_config_path

Ask = Callable[[str], str]


def _show(text: str) -> None:
    """Print *text*, which can name a model of the daemon or a path."""
    print(plain(text))


def run_step(
    step: setup.Step,
    settings: Settings,
    *,
    ask: Ask = input,
    write: Callable[[str], object] = _show,
) -> bool:
    """Ask one *step*, and apply the answer. Return True when it changed something."""
    choices = step.offer(settings)
    write(f"\n{step.title}: {step.prompt}")
    default = next((i for i, c in enumerate(choices, 1) if c.recommended), None)
    for number, choice in enumerate(choices, 1):
        mark = " (recommended)" if number == default else ""
        write(f"  {number}. {choice.label}{mark}")
        if choice.note:
            write(f"     {choice.note}")
    while True:
        hint = f" [{default}]" if default else ""
        answer = ask(f"Choose{hint}: ").strip() or (str(default) if default else "")
        if answer.isdigit() and 1 <= int(answer) <= len(choices):
            break
        write(f"Type a number from 1 to {len(choices)}.")
    chosen = choices[int(answer) - 1]
    typed = ""
    if chosen.value == setup.TYPED:
        typed = ask(f"{step.typed_label or 'Value'}: ")
    try:
        lines = step.apply(settings, chosen, typed)
    except (ValueError, ConfigError, OSError) as exc:
        write(f"Not done: {exc}")
        return False
    for line in lines:
        write(f"  {line}")
    return chosen.value != setup.SKIP


def take_default(
    step: setup.Step,
    settings: Settings,
    *,
    url: str = "",
    write: Callable[[str], object] = _show,
) -> bool:
    """Apply the recommended choice of *step*, or *url* for the server step.

    Return True when the step changed something.
    """
    choices = step.offer(settings)
    if step.name == "server" and url:
        chosen = next(c for c in choices if c.value == setup.TYPED)
    else:
        chosen = next((c for c in choices if c.recommended), None)
    if chosen is None or chosen.value == setup.SKIP:
        return False
    if chosen.value == setup.TYPED and not url:
        write("    None. Add the server of your team: ish setup --url URL")
        return False
    try:
        lines = step.apply(settings, chosen, url)
    except (ValueError, ConfigError, OSError) as exc:
        write(f"    Not done: {exc}")
        return False
    write(f"    {chosen.label}")
    for line in lines:
        write(f"    {line}")
    return True


def settings_here() -> Settings:
    """Return the settings that a search of the working directory takes."""
    from ish.interfaces.python.api import Ish

    return Ish().settings


def walk(
    steps: Sequence[setup.Step],
    load: Callable[[], Settings],
    *,
    ask: Ask = input,
    write: Callable[[str], object] = _show,
    defaults: bool = False,
    url: str = "",
    login: Callable[[], int] | None = None,
) -> int:
    """Take each step that is not done, with the settings read again after each.

    With *defaults*, take the recommended choice of each step and ask
    nothing. With *url*, set that server, and sign in to it through
    *login*, which asks for the password.
    """
    for step in steps:
        settings = load()
        stood = step.stand(settings)
        server = step.name == "server" and url and settings.remote != url
        if stood.done and not server:
            write(f"ok  {step.title}: {stood.detail}")
            continue
        write(f"--  {step.title}: {stood.detail}")
        if defaults or server:
            take_default(step, settings, url=url if server else "", write=write)
        else:
            run_step(step, settings, ask=ask, write=write)
    if url and login is not None:
        settings = load()
        if not setup.named(steps, "server").stand(settings).done:
            write(f"\nSign in to {url}:")
            if login() != 0:
                return 1
    write("\nThe editors, the completion, and the service: ish install")
    return 0


def _login() -> int:
    from ish.interfaces.cli import remote

    return remote.main(["login"])


def _on_a_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def offer(
    name: str,
    *,
    interactive: Callable[[], bool] = _on_a_terminal,
    ask: Ask = input,
    steps: Sequence[setup.Step] | None = None,
    load: Callable[[], Settings] = settings_here,
) -> bool:
    """Offer the step called *name* after a command found its setting missing.

    Ask only on a terminal. A script gets the error alone, as before.
    Return True when the step changed something.
    """
    if not interactive():
        return False
    if ask(f"Set it up now, as ish setup {name} does? [Y/n] ").strip().lower() in (
        "n",
        "no",
    ):
        return False
    chosen = steps or setup.steps(path=user_config_path())
    return run_step(setup.named(chosen, name), load(), ask=ask)


def main(
    argv: list[str] | None = None,
    *,
    steps: Sequence[setup.Step] | None = None,
    ask: Ask = input,
    login: Callable[[], int] = _login,
) -> int:
    """Run ``ish setup`` with *argv*."""
    parser = argparse.ArgumentParser(
        prog="ish setup",
        description="Set up search, answers, and a server, with the "
        "recommended choice of each.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Say how each step stands, and ask nothing.",
    )
    parser.add_argument(
        "--json", action="store_true", help="With --status, print JSON."
    )
    parser.add_argument(
        "--url",
        default="",
        help="The server of your team. Take the recommended choice of every "
        "step, set this server, and sign in to it.",
    )
    parser.add_argument(
        "--ask",
        action="store_true",
        help="Ask each step that is not done, in place of the recommended choice.",
    )
    parser.add_argument(
        "step",
        nargs="?",
        choices=["embedding", "answers", "server"],
        help="Take this step alone.",
    )
    args = parser.parse_args(argv)
    setup_logging(color=resolve_color("auto"))
    path = user_config_path()
    chosen = steps or setup.steps(path=path)
    try:
        settings = settings_here()
    except ConfigError as exc:
        sys.stderr.write(f"ish setup: {plain(str(exc))}\n")
        return 1
    if args.status:
        report = setup.status(chosen, settings)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            for item in report:
                mark = "ok" if item["done"] else "--"
                print(plain(f"{mark}  {item['title']}: {item['detail']}"))
        return 0
    if args.step:
        return 0 if run_step(setup.named(chosen, args.step), settings, ask=ask) else 1
    print(f"ish writes each choice to {_tilde(path)}")
    return walk(
        chosen,
        settings_here,
        ask=ask,
        defaults=not args.ask,
        url=args.url.strip(),
        login=login,
    )


def _tilde(path: Path) -> str:
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text.startswith(home) else text

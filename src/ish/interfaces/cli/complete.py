"""Complete a query from the command line, for an editor to call.

Print the completed query and nothing else, so a picker can put the
output straight back into its input. With ``--candidates``, print what
the word could still become instead, for a picker to show beside it.
With ``--values KEY``, print every value of a filter key such as
``lang:``, one a line, with no cut and no rule about a single match.
With ``--words``, take a whole line after ``ish`` and print, one a line,
what its last word could become: a command, a target, a filter key, or
a flag that the help of the command names.
"""

import contextlib
import io
import re
import sys
from pathlib import Path

from ish.application.named_servers import parse_servers
from ish.interfaces.cli import PROGRAMS
from ish.interfaces.cli.args import COMMANDS, LISTED
from ish.interfaces.completion import KEYS, candidates, complete, values
from ish.interfaces.log import setup_logging
from ish.interfaces.plain import plain_line
from ish.settings import (
    REMOTE_COMMANDS,
    Settings,
    index_settings,
    load_settings,
    user_config_path,
)

# How many choices to name before the line stops being readable.
MOST_SHOWN = 12


def main(argv: list[str] | None = None) -> int:
    """Print the completion of the query given. Return an exit code."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["--words"]:
        line = arguments[1] if len(arguments) > 1 else ""
        sys.stdout.writelines(f"{word}\n" for word in words(line))
        return 0
    if arguments[:1] == ["--values"]:
        return _print_values(arguments[1:])
    listing = "--candidates" in arguments
    rest = [item for item in arguments if item != "--candidates"]
    text = rest[0] if rest else ""
    root = Path(rest[1]).expanduser().resolve() if len(rest) > 1 else Path.cwd()

    setup_logging(color=False)
    try:
        settings = _settings(root)
        offered = _offered if listing else complete
        sys.stdout.write(plain_line(offered(text, settings, root)))
    except Exception:
        # A completion that fails must leave the query as it was.
        sys.stdout.write("" if listing else text)
        return 1
    return 0


def _settings(root: Path) -> Settings:
    """Return the settings of *root*, with the sources of the user file alone.

    A search reads no other source, so a word of another one finds nothing.
    """
    return index_settings(load_settings(start=root), root)


def _print_values(arguments: list[str]) -> int:
    """Print each value of the filter key in *arguments*, one a line.

    The key comes first and the folder of the tree second. Print nothing
    and return 1 for a word that is no filter key, or when the settings
    do not load.
    """
    key = arguments[0] if arguments else ""
    root = (
        Path(arguments[1]).expanduser().resolve() if len(arguments) > 1 else Path.cwd()
    )
    setup_logging(color=False)
    try:
        found = values(key, _settings(root), root)
    except Exception:
        return 1
    if not found:
        return 1
    sys.stdout.writelines(f"{plain_line(value)}\n" for value in found)
    return 0


def _offered(text: str, settings: Settings, root: Path) -> str:
    """Render the choices for a word that cannot be finished yet."""
    choices = candidates(text, settings, root)
    if not choices:
        return ""
    shown = "  ".join(choices[:MOST_SHOWN])
    if len(choices) > MOST_SHOWN:
        shown += f"  ... and {len(choices) - MOST_SHOWN} more"
    return shown


def words(line: str) -> list[str]:
    """Return what the last word of *line* could become, as a whole word.

    *line* is what follows ``ish`` up to the cursor. Offer the programs
    and the commands where a line names one, the names a command takes
    after it, the filter keys where a query goes, and the flags of the
    command. Leave a filter value to ``complete()``.
    """
    *before, word = line.split(" ")
    named = [item for item in before if item and not item.startswith("-")]
    if named[:1] == ["remote"] and len(named) > 1 and named[1] not in _REMOTE:
        # The name of a server stands before the command.
        del named[1]
        return _of_a_line(named, word)
    return [*_of_a_line(named, word), *_servers(named, word)]


# The commands of `ish remote`, as a line names them.
_REMOTE = tuple(name.removeprefix("remote ") for name in REMOTE_COMMANDS)


def _servers(named: list[str], word: str) -> list[str]:
    """Return each name of a server that *word* starts, after ``ish remote``."""
    if named != ["remote"]:
        return []
    try:
        found = parse_servers(load_settings(start=Path.cwd()).remotes)
    except Exception:
        # A config file with a mistake must not break the Tab of a shell.
        return []
    return [server.name for server in found if server.name.startswith(word)]


def _of_a_line(named: list[str], word: str) -> list[str]:
    """Return what *word* could become after the words *named*."""
    if word.startswith("-"):
        return [flag for flag in _flags(named) if flag.startswith(word)]
    if ":" in word:
        return []
    offered = [*_names_after(named), *(KEYS if _takes_query(named) else ())]
    return [item for item in offered if item.startswith(word)]


def _names_after(named: list[str]) -> list[str]:
    """Return the names that may follow the words *named*."""
    if not named:
        return list(PROGRAMS)
    if named == ["remote"]:
        return list(_REMOTE)
    if named in (["list"], ["remote", "list"]):
        return list(LISTED)
    if named == ["daemon"]:
        from ish.interfaces.cli.daemon import ACTIONS

        return list(ACTIONS)
    if named == ["words"]:
        from ish.interfaces.words import ACTIONS as WORD_ACTIONS

        return list(WORD_ACTIONS)
    if named[0] in ("install", "uninstall"):
        from ish.interfaces.install import targets

        return [name for name in targets(Path.cwd()) if name not in named]
    if named == ["setup"]:
        from ish.interfaces.setup import steps

        return [step.name for step in steps(path=user_config_path())]
    return []


def _takes_query(named: list[str]) -> bool:
    """Say whether the next word of a line after *named* may be a query."""
    if not named or named[0] not in PROGRAMS:
        return True
    if named[0] == "remote":
        return len(named) > 1 and named[1] in ("search", "ask")
    return named[0] in COMMANDS and named[0] not in ("index", "list")


# An option line of a help: two spaces, then the flags, each with its value.
_OPTION_LINE = re.compile(r"^  (-[^ ].*?)(?:  |$)")
_FLAG = re.compile(r"(?:^|[ ,\[])(--?[a-zA-Z][a-z-]*)")


def _flags(named: list[str]) -> list[str]:
    """Return the flags the help of the command that *named* starts names.

    Read the help each program prints, so that a flag follows the help
    of its command and every program answers the same way. A line with
    no command is a search.
    """
    from ish.interfaces.cli import run

    if not named or named[0] not in PROGRAMS:
        command = ["search"]
    elif named[0] == "remote" and len(named) > 1:
        command = named[:2]
    else:
        command = named[:1]
    shown = io.StringIO()
    with contextlib.redirect_stdout(shown), contextlib.suppress(SystemExit):
        run([*command, "--help"])
    found: list[str] = []
    for text in shown.getvalue().splitlines():
        option = _OPTION_LINE.match(text)
        if option:
            found += [f for f in _FLAG.findall(option.group(1)) if f not in found]
    return found

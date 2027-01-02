"""Parse command-line arguments.

Build every option flag from ``ish.settings.Settings`` so the command line
and ``ish.toml`` always accept the same option set.
"""

import argparse
import os
import re
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from ish.settings import (
    CONFIG_OPTION,
    SECTIONS,
    Settings,
    load_settings,
)

# The commands of the search program. One of them as the first word says
# what the run does. A line with no command is a search, or a listing when
# it has no query.
SEARCH = "search"
ASK = "ask"
PICK = "pick"
INDEX = "index"
CHAT = "chat"
LIST = "list"
COMMANDS = (SEARCH, ASK, PICK, INDEX, CHAT, LIST)

# What `ish list` lists. Chunks come first, because a line with no
# query lists them too.
LISTED = ("chunks", "sources", "labels", "types")

_USAGE = {
    "": "%(prog)s [options] [query] [path]\n       %(prog)s command ...",
    SEARCH: "%(prog)s [options] query [path]",
    ASK: "%(prog)s [options] question [path]",
    PICK: "%(prog)s [options] [path]",
    INDEX: "%(prog)s [options] [path]",
    CHAT: "%(prog)s [--full] [--continue] [options] [path]",
    LIST: "%(prog)s [options] [chunks|sources|labels|types] [path]",
}

_DESCRIPTION = {
    "": (
        "Search code and documents by meaning, and answer questions from them.\n"
        "A command as the first word does one thing:\n"
        "\n"
        "  search QUERY [PATH]   Search, also for a query that names a command.\n"
        "  ask QUESTION [PATH]   Answer a question, with the sources it cites.\n"
        "  chat [PATH]           Chat about the files, with the sources cited.\n"
        "  pick [PATH]           Open the interactive picker.\n"
        "  gui [PATH]            Open the desktop window. Also: ish-gui\n"
        "  list [KIND] [PATH]    List chunks, sources, labels, or types.\n"
        "  index [PATH]          Build or refresh the index of a tree.\n"
        "  remote COMMAND ...    Search, ask, or chat with the tree of a server.\n"
        "\n"
        "  install [TARGET ...]  Set up the service, a launcher, completion,\n"
        "                        Neovim, VS Code, or Claude Code.\n"
        "  uninstall TARGET ...  Remove what install set up.\n"
        "  watch [PATH ...]      Keep the index of a folder current with ish\n"
        "                        daemon, or list the folders.\n"
        "  unwatch PATH ...      Stop that, and leave the index.\n"
        "  words [ACTION ...]    Say which words mean the same, for a search.\n"
        "  setup [STEP]          Set up search, answers, and a server.\n"
        "  doctor [PATH]         Check the setup, and say how to fix it.\n"
        "  update [--check]      Install the newest ish, as it was installed.\n"
        "\n"
        "  mcp                   Serve the tools over MCP. Also: ish-mcp\n"
        "  daemon                Keep the indexes of watch_trees current.\n"
        "                        Also: ish-daemon\n"
        "  daemon ACTION         Act on the daemon that runs: status, stop, or\n"
        "                        restart.\n"
        "  complete TEXT [PATH]  Finish a filter word. Also: ish-complete\n"
        "\n"
        "`ish COMMAND --help` shows what a command accepts. With no command,\n"
        "the line searches, as `ish search` does."
    ),
    SEARCH: (
        "Search code and documents by meaning. The first word is the query,\n"
        "also when it is the name of a command or is written as a path."
    ),
    ASK: (
        "Answer a question from the code and documents, in Markdown, with the\n"
        "sources it cites."
    ),
    PICK: "Open the interactive picker, and print the chunk it selects.",
    INDEX: (
        "Build the index of a tree, or bring it up to date, and say how many\n"
        "chunks it holds. Each index below the tree and each of the sources get\n"
        "the same refresh. The ish daemon does the work, and ish starts one when\n"
        "none runs. Ctrl+c ends the wait, and the daemon goes on. The config\n"
        "files decide what a stored index holds, and no option of the line does."
    ),
    CHAT: (
        "Chat about the files of a tree. Each reply answers from the chunks a\n"
        "search finds, with the sources cited, and the chat keeps what was asked\n"
        "while it runs. /help in the chat names its commands. --continue goes on\n"
        "with the last chat kept of the tree, an answer of ish ask too."
    ),
    LIST: (
        "List what the index of a tree holds. chunks lists each chunk on the\n"
        "disk, as a line with no query does. sources, labels, and types give\n"
        "each one the configuration names, with how many chunks it holds.\n"
        "--type, --label, --lang, and --under narrow the count."
    ),
}

_EPILOG = (
    "The help shows the options of this command. `ish --help-all` shows\n"
    "every option, and each command takes them all. Every option can also\n"
    "be set in a config file: ~/.config/ish/config.toml, or .ish/config.toml\n"
    "in a tree, with the name written in snake_case."
)

# Options whose accepted values come from a registry rather than a literal.
_DYNAMIC_CHOICES = {
    "embedder": lambda: _embedder_choices(),
    "languages": lambda: _language_choices(),
    "lang": lambda: _language_choices(),
}


def _embedder_choices() -> list[str]:
    """Return the names of the embedding backends."""
    from ish import bootstrap

    return sorted(bootstrap.EMBEDDERS)


def _language_choices() -> list[str]:
    """Return the language names a flag accepts, aliases included."""
    from ish import bootstrap

    return list(bootstrap.build_vocabulary(Settings()).spellings)


def _is_path_syntax(value: str) -> bool:
    """Return True when *value* is written as a filesystem path.

    Recognize a separator, a relative or home prefix, or a ``.py`` suffix.
    """
    return (
        os.sep in value
        or value.startswith(("./", "../", "~", "."))
        or value.endswith(".py")
    )


def _describe_default(value: object) -> str:
    """Render a default value for help text."""
    if isinstance(value, tuple):
        return " ".join(value)
    return str(value)


def add_settings_options(
    parser: argparse.ArgumentParser,
    names: Collection[str] | None = None,
    *,
    renamed: Mapping[str, str] | None = None,
    any_value: Collection[str] = (),
    command: str | None = None,
) -> None:
    """Add one command-line flag for every configurable setting, by section.

    Show the sections in the order ``SECTIONS`` gives, and the options of
    each in the order they are declared. With *names*, add only those
    settings, for a command that most settings do not reach. *renamed*
    gives a setting the flag that this command calls it by. A setting in
    *any_value* takes every value, where another machine decides which
    values are valid. With *command*, the help shows the options that
    name it in their ``commands``, and the parser still takes the others.
    """
    renamed = renamed or {}
    groups = {title: parser.add_argument_group(title) for title in SECTIONS}
    for f in fields(Settings):
        if names is not None and f.name not in names:
            continue
        meta = f.metadata
        group = groups[meta["section"]]
        derived = f"--{f.name.replace('_', '-')}"
        flags = [renamed.get(f.name) or meta.get("flag") or derived]
        if meta.get("flag"):
            # Keep the derived long flag alongside an explicit short one.
            flags.append(derived)

        kwargs = dict(meta.get("cli", {}))
        # The settings module names this action rather than importing a
        # parser, so translate it here.
        if kwargs.get("action") == "boolean_optional":
            kwargs["action"] = argparse.BooleanOptionalAction
        if f.name in _DYNAMIC_CHOICES and f.name not in any_value:
            kwargs["choices"] = _DYNAMIC_CHOICES[f.name]()

        default = _describe_default(f.default)
        help_text = meta["help"]
        if default:
            help_text = f"{help_text} (default: {default})"
        if command is not None and command not in meta["commands"]:
            help_text = argparse.SUPPRESS

        # Default to None so the settings loader can tell "not supplied"
        # from "supplied the same value as the default".
        group.add_argument(*flags, dest=f.name, default=None, help=help_text, **kwargs)


# How a line leaves out a label.
LEAVE_OUT = (
    "To leave out a label, write --label=-old, or --label board,-old beside "
    "another label."
)

# A word that can name a label to leave out. argparse reads a whole number with a
# "-" as a value, and each other such word as short options.
_LEFT_OUT = re.compile(r"-(?!\d+$)\w[\w.,-]*")


def check_labels(parser: argparse.ArgumentParser, line: Sequence[str]) -> None:
    """Exit with an error when *line* gives a label such as ``-old`` as its own word.

    argparse reads that word as options, so ``--label`` never gets it. It would
    take the first letter of ``-hwe`` for ``-h``, and print the help. A word of real
    options after the labels, such as ``-vv``, is no label.
    """
    words = list(line[: line.index("--")] if "--" in line else line)
    for at, word in enumerate(words):
        name, _equals, _value = word.partition("=")
        # argparse takes each start of a name that fits no other option.
        if not (name.startswith("--lab") and "--label".startswith(name)):
            continue
        given = next((w for w in words[at + 1 :] if w.startswith("-")), "")
        alone = word == name and words[at + 1 : at + 2] == [given]
        if _LEFT_OUT.fullmatch(given) and (alone or not _holds_flags(parser, given)):
            parser.error(f"argument --label: {given} is read as options\n{LEAVE_OUT}")


def _holds_flags(parser: argparse.ArgumentParser, word: str) -> bool:
    """Return True when each letter of *word* is a short option of *parser*.

    An option that takes a value takes the rest of the word. ``-c`` is the only
    one, so the rest is the name of a config file, which must exist.
    """
    for at, letter in enumerate(word[1:], start=2):
        action = parser._option_string_actions.get(f"-{letter}")
        if action is None:
            return False
        if action.nargs != 0:
            return not word[at:] or Path(word[at:]).exists()
    return True


def build_parser(
    command: str = "", *, everything: bool = False
) -> argparse.ArgumentParser:
    """Return the parser for the whole command line of *command*.

    Keep every flag here, so one reader sees what the command accepts
    and a test can hold the parser to the option set. The line with no
    command also takes the flags that ``ask`` and ``pick`` replace. The
    help shows the sections of the command, or every one with
    *everything*.
    """
    parser = argparse.ArgumentParser(
        prog=f"ish {command}" if command else "ish",
        usage=_USAGE[command],
        description=_DESCRIPTION[command],
        epilog=_EPILOG,
        # Keep the lines of the command table. The help of each option
        # still wraps to the width of the terminal.
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    if command == SEARCH:
        parser.add_argument("query", help="Semantic search query.")
    elif command == ASK:
        parser.add_argument("query", metavar="question", help="The question.")
        parser.add_argument(
            "--brief",
            action="store_true",
            help="Answer in a sentence or two, with no sources.",
        )
        parser.add_argument(
            "--copy",
            action="store_true",
            help="Copy the Markdown of the answer to the clipboard through OSC 52, "
            "which works over SSH too.",
        )
    elif command == LIST:
        parser.add_argument(
            "listed",
            metavar="kind",
            nargs="?",
            default=LISTED[0],
            help=f"What to list: {', '.join(LISTED)} (default: {LISTED[0]}).",
        )
    elif command == CHAT:
        parser.add_argument(
            "--full",
            action="store_true",
            help="Reply with the full answer. A reply is short by default.",
        )
        # Long only: -c names the config file.
        parser.add_argument(
            "--continue",
            dest="continue_chat",
            action="store_true",
            help="Go on with the last chat kept of the tree, an answer of ish ask too.",
        )
    elif not command:
        parser.add_argument(
            "query",
            nargs="?",
            default="",
            help="Semantic search query. Leave empty to scan and output all chunks.",
        )
        parser.add_argument(
            "-i",
            "--interactive",
            action="store_true",
            help="Run the interactive TUI, as `ish pick` does.",
        )
        parser.add_argument(
            "--ask",
            action="store_true",
            help="Answer the query as a question. `ish ask` replaces this flag.",
        )
        parser.add_argument(
            "--brief",
            action="store_true",
            help="Answer in a sentence or two. `ish ask --brief` replaces this flag.",
        )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Root path to scan (default: current directory).",
    )
    # Not one of the settings, and deliberately so: a config file cannot
    # hold the path to itself. See CONFIG_OPTION in ish.settings.
    parser.add_argument(
        "-c",
        f"--{CONFIG_OPTION}",
        dest=CONFIG_OPTION,
        default=None,
        metavar="PATH",
        help="Read options from this file instead of searching upward for one.",
    )
    add_settings_options(parser, command=None if everything else command)
    add_help_all(parser, lambda: build_parser(command, everything=True))
    parser.add_argument(
        "-V",
        "--version",
        action=_VersionAction,
        help="show program's version number and exit",
    )
    return parser


def add_help_all(
    parser: argparse.ArgumentParser, everything: Callable[[], argparse.ArgumentParser]
) -> None:
    """Add ``--help-all``, which prints the help of the parser *everything* builds.

    A program whose help shows the options of one command builds, with
    *everything*, the same parser with every section shown.
    """
    parser.add_argument(
        "--help-all",
        action=_HelpAllAction,
        everything=everything,
        help="show every option, also those of other commands, and exit",
    )


class _HelpAllAction(argparse.Action):
    """Print the help with every option, and exit."""

    def __init__(
        self,
        option_strings: Sequence[str],
        dest: str,
        everything: Callable[[], argparse.ArgumentParser],
        **kwargs: Any,
    ) -> None:
        super().__init__(
            option_strings, dest, nargs=0, default=argparse.SUPPRESS, **kwargs
        )
        self._everything = everything

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        self._everything().print_help()
        parser.exit()


class _VersionAction(argparse.Action):
    """Print the version and exit.

    Read the package metadata only when the flag is given. Every run
    builds the parser, and the metadata costs a tenth of a warm query.
    """

    def __init__(self, option_strings: Sequence[str], dest: str, **kwargs: Any) -> None:
        super().__init__(
            option_strings, dest, nargs=0, default=argparse.SUPPRESS, **kwargs
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> None:
        from ish.interfaces.cli.version import show_version

        show_version()
        parser.exit()


def installed_version() -> str:
    """Return the installed version, or a word that says it is unknown."""
    from ish.interfaces.installed import version

    return version()


@dataclass(frozen=True, slots=True)
class CliArgs:
    """Hold the per-run inputs plus the resolved settings."""

    path: Path
    query: str
    interactive: bool
    settings: Settings
    ask: bool = False
    brief: bool = False
    # `ish ask --copy`: copy the Markdown of the answer to the clipboard.
    copy: bool = False
    # The command the line starts with, or nothing for a line with none.
    command: str = ""
    # `ish chat --full`: reply with the full answer.
    full: bool = False
    # `ish chat --continue`: go on with the last chat kept of the tree.
    continue_chat: bool = False
    # `ish list KIND`: what to list.
    listed: str = ""
    # The flags as given, so a tree below can resolve its own
    # configuration and still let a flag override it.
    overrides: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_args(cls, argv: list[str] | None = None) -> "CliArgs":
        """Parse command-line arguments and return a typed data class.

        Read the first word as a command when it is one. The words after
        it are the arguments of that command.
        """
        words = list(sys.argv[1:] if argv is None else argv)
        command = words[0] if words and words[0] in COMMANDS else ""
        given = words[1:] if command else words
        parser = build_parser(command)
        check_labels(parser, given)
        # argparse of Python 3.12.3 gives the path no value when an option stands
        # before it. The intermixed form reads that line, and reads the words
        # after `--` as options there.
        if "--" in given:
            args = parser.parse_args(given)
        else:
            args = parser.parse_intermixed_args(given)

        # Positional resolution: `ish src/` binds "src/" to `query`, so move
        # a value to `path` when it is written as a path and exists on disk.
        # A bare word such as `ish log` stays a query even when a directory
        # of that name exists. A command names its positionals, so nothing
        # moves there.
        query_val = getattr(args, "query", "")
        path_val = args.path

        if (
            not command
            and query_val
            and path_val == "."
            and _is_path_syntax(query_val)
            and Path(query_val).exists()
        ):
            path_val = query_val
            query_val = ""
        # `ish --forget PATH` names a tree that is usually gone, which the
        # test above cannot move. Neither a forget nor a sweep has a
        # query, so the one positional is the path.
        maintenance = getattr(args, "forget", None) or getattr(args, "sweep", None)
        if maintenance and query_val and path_val == ".":
            path_val, query_val = query_val, ""

        # `ish list docs` lists the chunks of docs, so a first word that
        # names no kind is the path.
        listed = getattr(args, "listed", "")
        if command == LIST and listed not in LISTED:
            if path_val != ".":
                build_parser(command).error(
                    f"argument kind: invalid choice: {listed!r} "
                    f"(choose from {', '.join(LISTED)})"
                )
            path_val, listed = listed, LISTED[0]

        overrides = {f.name: getattr(args, f.name, None) for f in fields(Settings)}
        # The file to read travels with the flags, so a tree below
        # resolves its settings from the same file the caller named.
        overrides[CONFIG_OPTION] = args.config
        path = Path(path_val).resolve()
        settings = load_settings(overrides, start=_search_root(path))

        # A place in a tree on a server, such as `specs/docs`, is not on
        # the disk. Read it as a path once the settings name the trees. A
        # lone word moves to the path, as above, only when written as one.
        moves = bool(not command and query_val and path_val == ".")
        typed = query_val if moves else path_val
        if not Path(typed).exists() and (_is_path_syntax(typed) or not moves):
            located = _in_a_tree(settings, Path(typed))
            if located is not None:
                path = located
                query_val = "" if moves else query_val

        brief = getattr(args, "brief", False)
        return cls(
            full=getattr(args, "full", False),
            continue_chat=getattr(args, "continue_chat", False),
            listed=listed,
            path=path,
            query=query_val,
            interactive=command == PICK or getattr(args, "interactive", False),
            ask=command == ASK or brief or getattr(args, "ask", False),
            brief=brief,
            copy=getattr(args, "copy", False),
            command=command,
            settings=settings,
            overrides=overrides,
        )


def _in_a_tree(settings: Settings, typed: Path) -> Path | None:
    """Return the place in a tree on a server that *typed* names, or None."""
    from ish import bootstrap

    return bootstrap.locate(settings, typed)


def _search_root(path: Path) -> Path:
    """Return the directory to search upward from for a project config."""
    return path if path.is_dir() else path.parent

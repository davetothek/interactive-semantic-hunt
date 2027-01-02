"""Define the ish option set — one source of truth for CLI flags and TOML keys.

Every field below is both a command-line option and a key in ``ish.toml``.
The CLI builds its parser from these fields, and the TOML loader accepts
exactly these names, so the two interfaces cannot drift apart.

Resolve options in this order, where later sources win::

    defaults < user config < project config < environment < command line

An option that decides what a stored index holds comes from the first
three alone, through ``index_settings()``.

The path to a config file is the one name outside that set. A file
cannot name where to find itself, so ``--config`` and ``ISH_CONFIG``
are read here rather than declared as a field. A file named that way
stands in place of the project files, which the loader then does not
look for.
"""

import json
import logging
import os
import re
import stat
import tomllib
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import Field, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from ish.application import named_servers
from ish.domain.address import words_of
from ish.paths import config_dir

log = logging.getLogger(__name__)

CONFIG_DIRNAME = ".ish"
CONFIG_BASENAME = "config.toml"
# The older flat name, still read so an existing file keeps working.
CONFIG_FILENAME = "ish.toml"
ENV_PREFIX = "ISH_"

CONFIG_OPTION = "config"
"""Name the config file to read, as a flag and as an override key.

This is the one name that is not a field of ``Settings``. A file
cannot hold the path to itself, so the name must stay out of the
option set that the command line and the file share.
"""
CONFIG_ENV_VAR = ENV_PREFIX + CONFIG_OPTION.upper()
"""The environment variable that names a config file."""

MCP_TOKEN_ENV_VAR = ENV_PREFIX + "MCP_TOKEN"
"""The environment variable that holds the bearer token of MCP over HTTP.

It is a secret, not an option. A secret must not sit in a config file
or show as a flag, so the name stays out of the option set.
"""

LDAP_PASSWORD_ENV_VAR = ENV_PREFIX + "LDAP_BIND_PASSWORD"
"""The environment variable that holds the password of the LDAP service account.

It is a secret, not an option, as ``ISH_MCP_TOKEN`` is.
"""

LDAP_PASSWORD_FILE_ENV_VAR = LDAP_PASSWORD_ENV_VAR + "_FILE"
"""The environment variable that names a file with that password, as Docker
mounts a secret."""

REMOTE_ENV_VAR = ENV_PREFIX + "REMOTE"
"""The environment variable that names the server of ``ish remote``.

It is the ``remote`` setting, read as every setting is. The name is here
for an error that tells the user to set it.
"""

DEFAULT_EMBEDDER = "ollama"
KEYMAPS = ("standard", "vim")
DEFAULT_IGNORE = (".git", ".venv", "venv", "__pycache__")


class ConfigError(Exception):
    """Raise when a configuration file cannot be read or understood."""


class ModelOfATree(str):
    """The name of an embedding model when only a tree gives it or its backend.

    One name is another model for another backend. A backend that
    downloads its model by itself has to know who chose the model. The
    type of the value carries it, so it is no option, and another model
    that a caller sets later does not have it.
    """

    __slots__ = ()


class EditorOfTheLine(str):
    """The ``editor`` command when the command line gives it.

    A person who types ``--editor`` asked for that command now. On a
    terminal it wins over ``$VISUAL`` and ``$EDITOR``. The type of the
    value carries it, so it is no option, and a value from a file or a
    caller does not have it.
    """

    __slots__ = ()


# The sections of the help, in the order a reader looks for them. Each
# option names its section where it is declared, so a new option takes
# one line and no edit to the command line interface.
SEARCH = "search"
FILTERS = "filters"
ANSWERS = "answers (--ask, --brief)"
ANSWER_TUNING = "tuning of answers"
OUTPUT = "output"
INDEXED = "what enters the index"
EMBEDDING = "embedding"
STORAGE = "where the index lives"
MAINTENANCE = "maintenance"
KEYS = "keys (-i, ish chat)"
PICKER = "interactive picker (-i)"
WINDOW = "graphical interface (ish gui)"
SERVER = "server over HTTP (ish mcp --http)"
AGENTS = "agents (ish mcp)"
REMOTE = "server of ish remote"
SECTIONS = (
    SEARCH,
    FILTERS,
    ANSWERS,
    ANSWER_TUNING,
    OUTPUT,
    INDEXED,
    EMBEDDING,
    STORAGE,
    MAINTENANCE,
    KEYS,
    PICKER,
    WINDOW,
    AGENTS,
    REMOTE,
    SERVER,
)

# The commands whose help shows an option. A command takes every option,
# and `--help-all` shows them all, but its help names the few it reads.
# A command of `ish remote` is named with the program before it.
REMOTE_SEARCH = "remote search"
REMOTE_ASK = "remote ask"
REMOTE_CHAT = "remote chat"
REMOTE_LIST = "remote list"
REMOTE_COMMANDS = (
    REMOTE_SEARCH,
    REMOTE_ASK,
    "remote mcp",
    "remote login",
    "remote logout",
    REMOTE_CHAT,
    REMOTE_LIST,
)
_FINDS = (
    "search",
    "ask",
    "chat",
    "list",
    REMOTE_SEARCH,
    REMOTE_ASK,
    REMOTE_CHAT,
    REMOTE_LIST,
)
_ANSWERS = ("ask", "chat", REMOTE_ASK, REMOTE_CHAT)
_INDEXES = ("index",)

# The commands of the options of each section, unless an option names its own.
SECTION_COMMANDS: Mapping[str, tuple[str, ...]] = {
    SEARCH: ("pick", "search", "ask", "chat", REMOTE_SEARCH, REMOTE_ASK, REMOTE_CHAT),
    FILTERS: ("pick", *_FINDS),
    ANSWERS: _ANSWERS,
    ANSWER_TUNING: (),
    OUTPUT: ("index", *_FINDS),
    INDEXED: _INDEXES,
    EMBEDDING: _INDEXES,
    STORAGE: _INDEXES,
    MAINTENANCE: _INDEXES,
    KEYS: ("pick", "chat", REMOTE_CHAT),
    PICKER: ("pick",),
    WINDOW: (),
    AGENTS: (),
    REMOTE: REMOTE_COMMANDS,
    SERVER: (),
}


def _opt(
    section: str,
    help: str,
    *,
    tree: bool | None = None,
    scope: str = "session",
    flag: str | None = None,
    table: tuple[str, ...] = (),
    pairs: bool = False,
    split: str = ",",
    commands: tuple[str, ...] | None = None,
    **cli: Any,
):
    """Describe one option for both the CLI and the TOML file.

    *section* is the part of the help the option belongs to, one of
    ``SECTIONS``. *commands* names the commands whose help shows the
    option, and defaults to those of its section in ``SECTION_COMMANDS``.
    *tree* says whether a config file in a tree may set the option. A
    person may run ish in a tree that they do not trust. So an option
    that runs a program, deletes what is stored, or decides who gets a
    text or a secret of the user says False. An option that does not say
    is refused, and a test fails for it.
    *scope* says what the option decides. ``session``, the default, is
    how a program runs or looks. ``query`` is what one search returns, and
    a call may set only such an option. ``index`` is what a stored index
    holds. ``index_settings()`` reads such an option from the config files
    alone, because each program that writes an index must divide its files
    in the same way.

    A list option with *table* also takes, in a file, a table for each
    item, with those keys. The first key is required. The item is the
    values joined by ``=``, the one string the other sources give. With
    *pairs*, a file may also give one table whose keys and values are
    the two values of each item. *split* divides the one string of the
    environment into items.

    Derive the long flag from the field name unless *flag* adds a short
    one. Every option reaches both interfaces — there is deliberately no
    way to declare one that only a config file accepts.

    Extra keywords describe how the command line accepts the option. The
    CLI interface interprets them; this module never imports a parser.
    """
    return {
        "section": section,
        "help": help,
        "tree": tree,
        "scope": scope,
        "flag": flag,
        "table": table,
        "pairs": pairs,
        "split": split,
        "commands": SECTION_COMMANDS[section] if commands is None else commands,
        "cli": cli,
    }


@dataclass(frozen=True, slots=True)
class Settings:
    """Hold every configurable option, resolved from all sources."""

    embedder: str = field(
        default=DEFAULT_EMBEDDER,
        metadata=_opt(EMBEDDING, "Embedding backend to use.", tree=True, scope="index"),
    )
    model: str = field(
        default="",
        metadata=_opt(
            EMBEDDING,
            "Override the backend model. Empty uses the backend default.",
            tree=True,
            scope="index",
        ),
    )
    ollama_pull: bool = field(
        default=True,
        metadata=_opt(
            EMBEDDING,
            "Let ish pull the embedding model when the Ollama daemon does not "
            "have it. The first search or index run waits for the pull. ish "
            "does not pull a model when only a config file in the tree names "
            "it or its backend.",
            tree=False,
            action="boolean_optional",
        ),
    )
    ollama_host: str = field(
        default="",
        metadata=_opt(
            EMBEDDING,
            "Address of the Ollama daemon, as host:port or a URL, for the "
            "embedder and the language model. Empty takes OLLAMA_HOST, then "
            "this machine.",
            tree=False,
            metavar="HOST",
        ),
    )
    limit: int = field(
        default=5,
        metadata=_opt(
            SEARCH,
            "Maximum number of search results.",
            tree=True,
            scope="query",
            commands=("search", "ask", "chat", REMOTE_SEARCH, REMOTE_ASK, REMOTE_CHAT),
            type=int,
        ),
    )
    tui_limit: int = field(
        default=50,
        metadata=_opt(
            PICKER, "Maximum number of results in the TUI.", tree=True, type=int
        ),
    )
    tui_kind_style: str = field(
        default="text",
        metadata=_opt(
            PICKER,
            "How the TUI shows the kind of a result: a short tag such as fn, "
            "an icon of a Nerd Font, or nothing.",
            tree=True,
            choices=["text", "nerd", "none"],
        ),
    )
    tui_kinds: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            PICKER,
            "Set the tag of a kind in the TUI, as 'kind=tag', such as "
            "function=λ. A tag of more than three cells is cut. A file "
            "also takes [[tui_kinds]] tables with kind and tag, or one "
            "[tui_kinds] table of kind = tag.",
            tree=True,
            table=("kind", "tag"),
            pairs=True,
            nargs="+",
            metavar="KIND=TAG",
        ),
    )
    ignore: tuple[str, ...] = field(
        default=DEFAULT_IGNORE,
        metadata=_opt(
            INDEXED,
            "Directory names to skip.",
            tree=True,
            scope="index",
            nargs="+",
            metavar="DIR",
        ),
    )
    include: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Index only paths matching these regular expressions.",
            tree=True,
            scope="index",
            nargs="+",
            metavar="REGEX",
        ),
    )
    exclude: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Never index a path matching these regular expressions.",
            tree=True,
            scope="index",
            nargs="+",
            metavar="REGEX",
        ),
    )
    lang: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            FILTERS,
            "Return results only from these languages.",
            tree=True,
            scope="query",
            nargs="+",
            metavar="LANG",
        ),
    )
    under: str = field(
        default="",
        metadata=_opt(
            FILTERS,
            "Return results only at or under these directories, joined by "
            "commas, such as src/ish/,docs/. A leading slash is the top of "
            "the tree, and /NAME/ a source.",
            tree=True,
            scope="query",
            metavar="DIR",
        ),
    )
    type_patterns: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Sort a path into a type, as 'type:regex'. First match wins.",
            tree=True,
            nargs="+",
            metavar="TYPE:REGEX",
        ),
    )
    path_types: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Sort a path into a type, as 'type=glob'. A type may be a new "
            "word. The glob matches the end of NAME/path in a source, and of "
            "the whole path elsewhere. Tried before type_patterns.",
            tree=True,
            nargs="+",
            metavar="TYPE=GLOB",
        ),
    )
    path_labels: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Give labels for label: to the paths a glob matches, as "
            "'label,label=glob'. The glob matches as path_types does.",
            tree=True,
            nargs="+",
            metavar="LABELS=GLOB",
        ),
    )
    type: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            FILTERS,
            "Return results only of these kinds: code, doc, test, config, "
            "or a type the rules name.",
            tree=True,
            scope="query",
            nargs="+",
            metavar="TYPE",
        ),
    )
    hidden_types: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            FILTERS,
            "Leave these types out of a search and a listing of chunks, "
            "unless type: names them. A search for an exact name still shows the "
            "table that defines it, and an answer reads the best of each.",
            tree=True,
            scope="query",
            nargs="+",
            metavar="TYPE",
        ),
    )
    label: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            FILTERS,
            "Return results only from sources with these labels. A,B "
            "takes a source with either label, and two values take one "
            "with both. -A leaves out each source with label A, as in "
            "--label=-A. A directory with no [[sources]] entry has no label.",
            tree=True,
            scope="query",
            split=" ",
            # A label to leave out takes a flag of its own, so each flag adds one.
            action="extend",
            nargs="+",
            metavar="LABEL[,LABEL]",
        ),
    )
    federate: bool = field(
        default=True,
        metadata=_opt(
            SEARCH,
            "Also search stored indexes of directories below the path.",
            tree=True,
            action="boolean_optional",
        ),
    )
    plugins: bool = field(
        default=True,
        metadata=_opt(
            INDEXED,
            "Load parsers from the user configuration directory.",
            tree=False,
            scope="index",
            action="boolean_optional",
        ),
    )
    extensions: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Load the parsers and the file sources of these installed packages, "
            "by the name each was installed under. ish runs their code, so a "
            "config file in a tree cannot set it.",
            tree=False,
            scope="index",
            nargs="+",
            metavar="PACKAGE",
        ),
    )
    git: bool = field(
        default=True,
        metadata=_opt(
            INDEXED,
            "Skip files that git ignores.",
            tree=True,
            scope="index",
            action="boolean_optional",
        ),
    )
    unignore: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Index paths matching these expressions although git ignores them. "
            "Anchored at the tree root, like include.",
            tree=True,
            scope="index",
            nargs="+",
            metavar="REGEX",
        ),
    )
    grepable: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Keep paths matching these expressions out of the index, and tell "
            "the answering model and an agent what they hold, so each can grep "
            "them. Judged like exclude. A file takes a [[grepable]] table with "
            "path and holds.",
            tree=True,
            scope="index",
            table=("path", "holds"),
            split="\n",
            nargs="+",
            metavar="REGEX=HOLDS",
        ),
    )
    # An entry can hold a password until ``parse_sources()`` refuses it, so
    # the repr leaves the option out.
    sources: tuple[str, ...] = field(
        default=(),
        repr=False,
        metadata=_opt(
            INDEXED,
            "Name the places every search reads: a tree on a Subversion or "
            "git server, indexed with no checkout, the pages of a Confluence "
            "wiki, or a directory here. Each "
            "is NAME=URL, NAME=URL=REVISION, NAME=URL=REVISION=LINK, or "
            "NAME=PATH. A / in NAME puts "
            "the source in a folder, such as hwe/specs. svn:// and svn+ "
            "URLs name Subversion, confluence+https:// URLs name a wiki, "
            "KIND:// and KIND+ URLs name a source of "
            "extensions, and other URLs name git. "
            "With no revision, follow the newest commit. A wiki takes none. "
            "NAME:LABEL,LABEL gives labels for label:. "
            "A file takes a [[sources]] table with name, url or path, "
            "revision, link, labels, include, exclude, credit, and [[sources.paths]] "
            "tables of match with labels or type, "
            "a template of the web page of a file with {path} or {number}, "
            "{start}, and {end}. {number} is the number in round brackets at "
            "the end of a file name.",
            tree=False,
            scope="index",
            table=("name:labels", "url|path", "revision", "link"),
            split="\n",
            nargs="+",
            metavar="NAME[:LABELS]=URL[=REV[=LINK]]|NAME[:LABELS]=PATH",
        ),
    )
    source_include: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Index only the paths of a source that a glob matches, as "
            "'NAME=glob'. They replace include for that source. A "
            "[[sources]] table takes them as include.",
            tree=False,
            scope="index",
            nargs="+",
            metavar="NAME=GLOB",
        ),
    )
    source_about: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            AGENTS,
            "Say in a sentence what a source holds, as 'NAME=TEXT', so an "
            "agent knows where to search. The about tool of ish mcp gives "
            "it. A [[sources]] table takes it as about.",
            tree=False,
            nargs="+",
            metavar="NAME=TEXT",
        ),
    )
    source_credit: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Name whom a text of a source comes from and its license, as "
            "'NAME=TEXT'. ish shows it once wherever it shows a text of that "
            "source. It replaces the credit that a package of extensions "
            "gives. A [[sources]] table takes it as credit.",
            tree=False,
            # A credit holds commas, so a line of the environment is one entry.
            split="\n",
            nargs="+",
            metavar="NAME=TEXT",
        ),
    )
    source_exclude: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Never index the paths of a source that a glob matches, as "
            "'NAME=glob'. They add to exclude. A [[sources]] table takes "
            "them as exclude.",
            tree=False,
            scope="index",
            nargs="+",
            metavar="NAME=GLOB",
        ),
    )
    context_tokens: int = field(
        default=2048,
        metadata=_opt(
            INDEXED,
            "How many tokens the embedding model reads of each chunk. The chunk "
            "cap follows from it. Changing it embeds every chunk again.",
            tree=True,
            scope="index",
            type=int,
            metavar="N",
        ),
    )
    max_chunks: int = field(
        default=1000,
        metadata=_opt(
            INDEXED,
            "Index a file that yields more chunks than this as one chunk. "
            "A file that yields thousands is generated.",
            tree=True,
            scope="index",
            type=int,
            metavar="N",
        ),
    )
    pdf_parser: str = field(
        default="text",
        metadata=_opt(
            INDEXED,
            "How to read a PDF: text reads the text of each page, in "
            "milliseconds. docling reads the layout and the cells of each "
            "table, in seconds a page, and needs the pdf extra. Changing it "
            "reads every file again.",
            tree=True,
            scope="index",
            choices=["text", "docling"],
        ),
    )
    doc_windows: bool = field(
        default=False,
        metadata=_opt(
            INDEXED,
            "Embed each window of a few lines of a long document section as "
            "one more vector of it, so a search finds one sentence of a long "
            "section. For a tree of specifications. Costs more vectors.",
            tree=True,
            scope="index",
            action="boolean_optional",
        ),
    )
    languages: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Languages to parse. Empty enables every registered parser.",
            tree=True,
            scope="index",
            nargs="+",
            metavar="LANG",
        ),
    )
    encodings: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            INDEXED,
            "Encodings to try, in order, for a source file that is not UTF-8 "
            "and has no byte order mark, such as cp1252 or shift_jis. Put an "
            "encoding that reads every byte, such as latin-1, last.",
            tree=True,
            scope="index",
            nargs="+",
            metavar="ENCODING",
        ),
    )
    format: str = field(
        default="plain",
        metadata=_opt(
            OUTPUT,
            "Output shape. Use grep for an editor picker, and text to show "
            "the start of each chunk under its line.",
            tree=True,
            scope="query",
            commands=("search", "list", REMOTE_SEARCH, REMOTE_LIST),
            choices=["plain", "grep", "text"],
        ),
    )
    color: str = field(
        default="auto",
        metadata=_opt(
            OUTPUT,
            "Color the logs, the timing table, and a rendered answer: auto "
            "colors what goes to a terminal unless NO_COLOR is set.",
            tree=True,
            choices=["auto", "always", "never"],
            metavar="WHEN",
        ),
    )
    render: bool = field(
        default=True,
        metadata=_opt(
            OUTPUT,
            "Render an answer on a terminal: tables, lists, and links in "
            "place of the Markdown. A pipe always gets the Markdown. "
            "--no-render shows the Markdown on a terminal too.",
            tree=True,
            commands=_ANSWERS,
            action="boolean_optional",
        ),
    )
    render_theme: str = field(
        default="quiet",
        metadata=_opt(
            OUTPUT,
            "Theme of a rendered answer: quiet, accent, glow, or rich.",
            tree=True,
            commands=_ANSWERS,
            metavar="NAME",
        ),
    )
    source_list: str = field(
        default="compact",
        metadata=_opt(
            OUTPUT,
            "Sources of a rendered answer: compact shows one line for each "
            "file, full shows each source with its type, heading, and "
            "directory. A pipe always gets the full Markdown.",
            tree=True,
            commands=("ask", REMOTE_ASK),
            choices=["compact", "full"],
        ),
    )
    timing: bool = field(
        default=False,
        metadata=_opt(
            OUTPUT,
            "Show the table of seconds and tokens, and the version, under a "
            "rendered answer of ask, in place of its one-line summary. A pipe "
            "of ask always gets the table. A chat shows the one-line summary "
            "under each reply, on a pipe too, and the table with this option.",
            tree=True,
            commands=("ask", "chat", REMOTE_ASK, REMOTE_CHAT),
            action="boolean_optional",
        ),
    )
    verbosity: int = field(
        default=0,
        metadata=_opt(
            OUTPUT,
            "Increase log detail. Repeat for more.",
            tree=True,
            flag="-v",
            action="count",
        ),
    )
    cache_dir: str = field(
        default="",
        metadata=_opt(
            STORAGE,
            "Index directory. Empty uses the platform cache.",
            tree=False,
            metavar="DIR",
        ),
    )
    no_hybrid: bool = field(
        default=False,
        metadata=_opt(
            SEARCH,
            "Rank by vector similarity alone, with no names, words, or types.",
            tree=True,
            scope="query",
            action="store_true",
        ),
    )
    no_cache: bool = field(
        default=False,
        metadata=_opt(
            STORAGE,
            "Index in memory only, leaving nothing on disk.",
            tree=True,
            action="store_true",
        ),
    )
    refresh_seconds: int = field(
        default=30,
        metadata=_opt(
            STORAGE,
            "How often a resident server re-checks a tree for changes.",
            tree=True,
            metavar="SECONDS",
        ),
    )
    watch_trees: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            STORAGE,
            "Paths that ish daemon keeps current. ish watch changes them.",
            tree=False,
            nargs="+",
            metavar="TREE",
        ),
    )
    daemon: str = field(
        default="auto",
        metadata=_opt(
            STORAGE,
            "Whether ish may start ish daemon in the background. auto starts it "
            "for a command that needs it. never starts none, and still uses one "
            "that runs.",
            tree=False,
            choices=["auto", "never"],
        ),
    )
    tui_theme: str = field(
        default="",
        metadata=_opt(
            PICKER,
            "Theme for the TUI: ish-paper, ish-ink, or a theme of Textual. "
            "Ctrl+T in the TUI sets it. Empty takes ish-paper on a light "
            "terminal and ish-ink on a dark one. It takes ansi-light or "
            "ansi-dark, which paint with the colors of the terminal, when the "
            "terminal does not name its background or has few colors.",
            tree=True,
            metavar="NAME",
        ),
    )
    keymap: str = field(
        default="standard",
        metadata=_opt(
            KEYS,
            "Keys of every interface: the picker, the chat of the terminal, "
            "the GUI, and the VS Code extension. standard keeps the field ready "
            "for typing. vim adds a normal mode on Esc, with the keys of Vim to "
            "move and to edit.",
            tree=True,
            choices=list(KEYMAPS),
        ),
    )
    tui_keymap: str = field(
        default="",
        metadata=_opt(
            PICKER,
            "Keys of the picker and the chat of the terminal, over keymap. "
            "Empty takes keymap.",
            tree=True,
            choices=["", *KEYMAPS],
            commands=("pick", "chat", REMOTE_CHAT),
        ),
    )
    gui_keymap: str = field(
        default="",
        metadata=_opt(
            WINDOW,
            "Keys of the question field of the GUI, over keymap. Empty takes keymap. "
            "ish gui takes no flag: set it in a config file or ISH_GUI_KEYMAP.",
            tree=True,
            choices=["", *KEYMAPS],
        ),
    )
    tui_preview: bool = field(
        default=True,
        metadata=_opt(
            PICKER,
            "Show the preview of the picker at the start. alt+p shows or "
            "hides it while the picker runs.",
            tree=True,
            action="boolean_optional",
            commands=("pick",),
        ),
    )
    tui_group: str = field(
        default="auto",
        metadata=_opt(
            PICKER,
            "List the results of the picker grouped by file or flat at the "
            "start. auto groups them at 120 columns and more. ctrl+g changes it "
            "while the picker runs.",
            tree=True,
            choices=["auto", "grouped", "flat"],
            commands=("pick",),
        ),
    )
    gui_theme: str = field(
        default="system",
        metadata=_opt(
            WINDOW,
            "Mode of the color scheme of the GUI. System follows the operating system.",
            tree=True,
            choices=["system", "dark", "light"],
        ),
    )
    gui_view: str = field(
        default="last",
        metadata=_opt(
            WINDOW,
            "View the GUI opens on. Last opens the view it closed on. "
            "Service and health of an older config open trees.",
            tree=True,
            choices=["last", "search", "chat", "trees", "settings"],
        ),
    )
    gui_scheme: str = field(
        default="ish",
        metadata=_opt(
            WINDOW,
            "Color scheme of the GUI, in the mode that gui_theme chooses. "
            "ish is Paper in the light mode and Ink in the dark mode.",
            tree=True,
            choices=["ish", "gruvbox", "solarized", "nord", "catppuccin"],
        ),
    )
    gui_chat_list: bool = field(
        default=True,
        metadata=_opt(
            WINDOW,
            "Show the kept chats at the left of the Chat view of the GUI. "
            "ctrl+b, or cmd+b on macOS, hides or shows them, and the GUI "
            "keeps the choice here.",
            tree=True,
            action="boolean_optional",
        ),
    )
    gui_chat_sources: bool = field(
        default=True,
        metadata=_opt(
            WINDOW,
            "Show the sources of an answer at the right of the Chat view of "
            "the GUI. ctrl+alt+b, or cmd+alt+b on macOS, hides or shows them, "
            "and the GUI keeps the choice here.",
            tree=True,
            action="boolean_optional",
        ),
    )
    gui_chat_list_width: int = field(
        default=240,
        metadata=_opt(
            WINDOW,
            "Width in pixels of the kept chats at the left of the Chat view "
            "of the GUI, from 180 to 520. The GUI keeps the width that a "
            "drag of the edge of the panel gives, and a value outside that "
            "range is cut to it.",
            tree=True,
            type=int,
        ),
    )
    gui_chat_sources_width: int = field(
        default=340,
        metadata=_opt(
            WINDOW,
            "Width in pixels of the sources of an answer at the right of "
            "the Chat view of the GUI, from 240 to 720. The GUI keeps the "
            "width that a drag of the edge of the panel gives, and a value "
            "outside that range is cut to it.",
            tree=True,
            type=int,
        ),
    )
    gui_code_style: str = field(
        default="",
        metadata=_opt(
            WINDOW,
            "Pygments style of the code in the GUI. Empty takes the code "
            "colors of the scheme.",
            tree=True,
            metavar="STYLE",
        ),
    )
    editor: str = field(
        default="",
        metadata=_opt(
            WINDOW,
            "Command that opens a source at its line, in the GUI, the chat, "
            "and after an answer of ish ask. {file} and {line} are filled "
            "in, as in: code -g {file}:{line}, subl {file}:{line}, or a "
            "script of your own such as ~/bin/edit {file} {line}. On a "
            "terminal, $VISUAL or $EDITOR comes first, and this command "
            "serves only when neither is set. The option on the command "
            "line wins over both. In the GUI, empty opens a text "
            "file in Notepad on Windows, in the default text editor on macOS, "
            "and in the default application on Linux. A PDF or an Office file "
            "always opens in its own program.",
            tree=False,
            commands=("ask", "chat", REMOTE_ASK, REMOTE_CHAT),
            metavar="EDITOR",
        ),
    )
    tui_debounce_ms: int = field(
        default=120,
        metadata=_opt(
            PICKER,
            "Wait this long after a keystroke before searching, in the TUI.",
            tree=True,
            metavar="MS",
        ),
    )
    link_base: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Base URL where the tree is published. Empty links to files on disk.",
            tree=True,
            metavar="URL",
        ),
    )
    about: str = field(
        default="",
        metadata=_opt(
            AGENTS,
            "Say in a sentence what this tree holds, so an agent knows "
            "where to search. The about tool of ish mcp gives it, with "
            "the types, labels, and sources the index counts. The first "
            "paragraph of .ish/about.md takes its place.",
            tree=True,
            metavar="TEXT",
        ),
    )
    mcp_source: str = field(
        default="auto",
        metadata=_opt(
            AGENTS,
            "Where a tool of ish mcp reads when a call names no source: "
            "here, the tree on this machine, server, the server that "
            "remote names, or auto, the tree when it has an index and "
            "the server when it has none.",
            tree=True,
            choices=["auto", "here", "server"],
        ),
    )
    mcp_idle_seconds: int = field(
        default=600,
        metadata=_opt(
            AGENTS,
            "Close the indexes of ish mcp after this many seconds with no "
            "tool call, and open them again on the next call. 0 keeps "
            "them open.",
            tree=True,
            metavar="SECONDS",
        ),
    )
    remote: str = field(
        default="",
        metadata=_opt(
            REMOTE,
            "The MCP server that `ish remote` searches: its URL, or its name in "
            "remotes. Also: ISH_REMOTE. A config file in a tree cannot set it.",
            tree=False,
            metavar="URL",
        ),
    )
    remotes: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            REMOTE,
            "Give each server a name, as NAME=URL. A file takes a [remotes] "
            "table of NAME = URL. With one server and no remote, ish reads "
            "that one. With several, name the one to read. A config file in a "
            "tree cannot set it.",
            tree=False,
            table=("name", "url"),
            pairs=True,
            nargs="+",
            metavar="NAME=URL",
            commands=(),
        ),
    )
    # Never query scope, so that no call can override them. These three
    # decide where the text of a document may go. Only the operator of a
    # server sets them, in the config file or on the command line.
    language_model: str = field(
        default="",
        metadata=_opt(
            ANSWERS,
            "Language model backend that writes answers. Empty turns answers off.",
            tree=False,
            metavar="NAME",
        ),
    )
    answer_model: str = field(
        default="",
        metadata=_opt(
            ANSWERS,
            "Model the language model backend runs. Empty uses its default.",
            tree=False,
            metavar="MODEL",
        ),
    )
    rerank_model: str = field(
        default="",
        metadata=_opt(
            ANSWERS,
            "Model of the same backend that picks which chunks an answer reads, "
            "from a wider search. Empty takes the default of the backend, haiku "
            "for claude-cli and none for the others. none reads the best "
            "chunks as ranked.",
            tree=False,
            metavar="MODEL",
        ),
    )
    rerank_candidates: int = field(
        default=50,
        metadata=_opt(
            ANSWER_TUNING,
            "Chunks a search returns for the rerank model to choose from.",
            tree=True,
            type=int,
            metavar="N",
        ),
    )
    ask_chunks: int = field(
        default=10,
        metadata=_opt(
            ANSWER_TUNING,
            "Chunks an answer reads in full: the best of the search, or the "
            "ones the rerank model chooses.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    ask_chars: int = field(
        default=60_000,
        metadata=_opt(
            ANSWER_TUNING,
            "Characters of chunk text one answer may send to the model, over "
            "every turn. About four characters make one token.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    ask_search_chunks: int = field(
        default=5,
        metadata=_opt(
            ANSWER_TUNING,
            "Chunks each follow-up search adds to what the model reads.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    ask_searches: int = field(
        default=3,
        metadata=_opt(
            ANSWER_TUNING,
            "Searches the model may ask for in one turn, also against its first draft.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    rerank_preview_chars: int = field(
        default=300,
        metadata=_opt(
            ANSWER_TUNING,
            "Characters of the start of each chunk that the rerank model "
            "reads to choose it.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    check_context_chars: int = field(
        default=400,
        metadata=_opt(
            ANSWER_TUNING,
            "Characters of the source on each side of a quote that the check "
            "of a claim reads.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    ask_files: int = field(
        default=32,
        metadata=_opt(
            ANSWER_TUNING,
            "Files an answer keeps parsed between questions. A server that "
            "answers from one tree can keep every file of it.",
            tree=True,
            type=int,
            metavar="N",
        ),
    )
    ask_warm: bool = field(
        default=False,
        metadata=_opt(
            ANSWER_TUNING,
            "Parse the files of the tree when ish-mcp starts, up to "
            "ask_files, so the first answers read no file. Over HTTP, also get "
            "the files of other servers that a grep reads.",
            tree=True,
            action="boolean_optional",
        ),
    )
    ask_turns: int = field(
        default=1,
        metadata=_opt(
            ANSWERS,
            "Follow-up searches the model may ask for before it answers. "
            "0 answers from the first search alone.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    answer_tools: bool = field(
        default=True,
        metadata=_opt(
            ANSWER_TUNING,
            "Let the claude-cli model read the files of the tree with Read, "
            "Grep, and Glob before it answers, and of no other place. The "
            "ask tool of a local ish-mcp reads the tree too. An answer over "
            "HTTP or from ish remote reads no file.",
            tree=False,
            action="boolean_optional",
        ),
    )
    ask_read_usd: float = field(
        default=1.0,
        metadata=_opt(
            ANSWER_TUNING,
            "What one call of claude-cli that reads the tree may cost, in US "
            "dollars at the prices of the API. A model that reads in circles "
            "stops there.",
            tree=True,
            type=float,
            metavar="USD",
        ),
    )
    prompt_cache: str = field(
        default="5m",
        metadata=_opt(
            ANSWER_TUNING,
            "How long claude-cli keeps the prompt of a call in its cache: 5m, "
            "1h, or off. A write costs 1.25 times an uncached token for 5m "
            "and 2 times for 1h, and a read costs a tenth. Each turn of an "
            "answer is a new call, so a write for 1h is rarely read again.",
            tree=True,
            choices=["5m", "1h", "off"],
        ),
    )
    resume_turns: bool = field(
        default=True,
        metadata=_opt(
            ANSWER_TUNING,
            "Let each later turn of a claude-cli answer that reads the tree "
            "resume the session of the turn before, and send only the new "
            "sources and notes. The turn reads the rest from the cache. ish "
            "deletes a session it kept when it exits, when a new session of "
            "the question replaces it, or past 8 questions under way.",
            tree=True,
            action="boolean_optional",
        ),
    )
    autocompact: int = field(
        default=0,
        metadata=_opt(
            ANSWER_TUNING,
            "Tokens at which claude summarizes a session that ish resumes, "
            "from 100000 to 1000000. 0 uses the default of claude.",
            tree=True,
            type=int,
            metavar="N",
        ),
    )
    chat_autocompact: int = field(
        default=100_000,
        metadata=_opt(
            ANSWER_TUNING,
            "autocompact of ish chat and ish remote chat, which keep one "
            "session until the chat ends or /new starts another.",
            tree=True,
            type=int,
            metavar="N",
        ),
    )
    chat_prompt_cache: str = field(
        default="1h",
        metadata=_opt(
            ANSWER_TUNING,
            "prompt_cache of ish chat and ish remote chat, where the next "
            "question can come more than 5 minutes after the last.",
            tree=True,
            choices=["5m", "1h", "off"],
        ),
    )
    keep_chats: bool = field(
        default=True,
        metadata=_opt(
            ANSWERS,
            "Keep each chat on this machine, so you can read it again and go "
            "on with it: the last 200, for 90 days.",
            tree=True,
            action="boolean_optional",
        ),
    )
    chat_titles: bool = field(
        default=True,
        metadata=_opt(
            ANSWERS,
            "Let the rerank model write a short title for each kept chat, in "
            "one call after its first answer. Off, or with no rerank model, the "
            "first question names the chat.",
            tree=True,
            action="boolean_optional",
        ),
    )
    ask_actions: bool = field(
        default=False,
        metadata=_opt(
            ANSWERS,
            "After an answer on a terminal, wait for one key: c goes on in a "
            "chat, o N opens source N, y copies the answer, and Enter ends. "
            "A pipe never waits.",
            tree=True,
            commands=("ask", REMOTE_ASK),
            action="boolean_optional",
        ),
    )
    chat_history_tokens: int = field(
        default=4_000,
        metadata=_opt(
            ANSWER_TUNING,
            "Tokens of the history of a chat that each answer reads.",
            tree=True,
            type=int,
            metavar="N",
        ),
    )
    chat_query_tokens: int = field(
        default=1_000,
        metadata=_opt(
            ANSWER_TUNING,
            "Tokens of the history of a chat that the model reads to write "
            "the search of a follow-up.",
            tree=True,
            type=int,
            metavar="N",
        ),
    )
    answer_effort: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Effort of claude-cli for each turn of an answer. Empty uses the "
            "default of the model. Thinking counts as output tokens.",
            tree=True,
            choices=["", "low", "medium", "high", "xhigh", "max"],
        ),
    )
    rerank_effort: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Effort of claude-cli for the rerank and for the search of a "
            "follow-up in a chat. Empty uses the default of the model.",
            tree=True,
            choices=["", "low", "medium", "high", "xhigh", "max"],
        ),
    )
    check_effort: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Effort of claude-cli for the check of the claims. Empty uses the "
            "default of the model.",
            tree=True,
            choices=["", "low", "medium", "high", "xhigh", "max"],
        ),
    )
    claude_fallback_model: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Model that claude-cli asks when the model of a call is "
            "overloaded. Empty asks no other model.",
            tree=False,
            metavar="MODEL",
        ),
    )
    claude_command: str = field(
        default="claude",
        metadata=_opt(
            ANSWER_TUNING,
            "The command that runs Claude Code, for the claude-cli backend.",
            tree=False,
            metavar="PATH",
        ),
    )
    answer_timeout: float = field(
        default=0.0,
        metadata=_opt(
            ANSWER_TUNING,
            "Seconds one call of a language model may take. 0 uses the "
            "default of the backend: 600 for claude-cli and ollama, 300 for "
            "anthropic.",
            tree=True,
            type=float,
            metavar="S",
        ),
    )
    check_claims: bool = field(
        default=False,
        metadata=_opt(
            ANSWER_TUNING,
            "Check each claim of an answer: find its quote in the source, and "
            "let a model say whether the quote states it. A claim that fails "
            "is set apart as unconfirmed. Off by default, because the check "
            "also sets apart correct claims.",
            tree=True,
            scope="query",
            action="boolean_optional",
        ),
    )
    check_model: str = field(
        default="answer",
        metadata=_opt(
            ANSWER_TUNING,
            "Model that checks the claims: answer, the model that wrote "
            "them, or rerank, the cheaper rerank model when one is set.",
            tree=False,
            scope="query",
            choices=["answer", "rerank"],
        ),
    )
    repair_turns: int = field(
        default=1,
        metadata=_opt(
            ANSWER_TUNING,
            "Turns the model gets to fix the claims that fail the check. "
            "0 sets them apart at once.",
            tree=True,
            scope="query",
            type=int,
            metavar="N",
        ),
    )
    challenge: bool = field(
        default=True,
        metadata=_opt(
            ANSWER_TUNING,
            "With ask_turns of 2 or more, search for evidence against the "
            "first draft of an answer before the model answers.",
            tree=True,
            scope="query",
            action="boolean_optional",
        ),
    )
    ask_trace: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Directory where claude-cli writes one JSON file for each call: "
            "the instructions, the message, the reply, the tokens, and the "
            "cost. Empty writes none.",
            tree=False,
            metavar="DIR",
        ),
    )
    prompt_dir: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Directory of instruction files that replace the ones a language "
            "model receives, file by file. Empty uses the shipped ones.",
            tree=False,
            metavar="DIR",
        ),
    )
    answer_notes: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Text the answering model reads after its instructions, such as "
            "the language to answer in or what the names of a tree mean. It "
            "adds to the instructions and replaces none.",
            tree=False,
            metavar="TEXT",
        ),
    )
    rerank_notes: str = field(
        default="",
        metadata=_opt(
            ANSWER_TUNING,
            "Text the rerank model reads after its instructions, such as "
            "which directories hold the specifications. It adds to the "
            "instructions and replaces none.",
            tree=False,
            metavar="TEXT",
        ),
    )
    allowed_language_models: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            ANSWERS,
            "Language model backends that may receive text. Empty allows none.",
            tree=False,
            nargs="+",
            metavar="NAME",
        ),
    )
    refresh: bool = field(
        default=False,
        metadata=_opt(
            MAINTENANCE,
            "Bring every stored index at or below the path, and each of the trees, "
            "up to date first, as ish index does.",
            tree=False,
            action="store_true",
        ),
    )
    reindex: bool = field(
        default=False,
        metadata=_opt(
            MAINTENANCE,
            "Read every file again. A search finds the stored index until then.",
            tree=False,
            action="store_true",
        ),
    )
    here: bool = field(
        default=False,
        metadata=_opt(
            MAINTENANCE,
            "Refresh in this process, and not in the ish daemon. ish refuses it "
            "while a daemon answers that writes the same indexes.",
            tree=False,
            action="store_true",
        ),
    )
    forget: bool = field(
        default=False,
        metadata=_opt(
            MAINTENANCE,
            "Remove the stored index of every tree at or under the path, and "
            "stop. The vectors stay. ish refuses a path that ish watch lists.",
            tree=False,
            action="store_true",
        ),
    )
    sweep: bool = field(
        default=False,
        metadata=_opt(
            MAINTENANCE,
            "Delete the vectors no index of the path's repository references, "
            "and stop.",
            tree=False,
            action="store_true",
        ),
    )
    check_updates: bool = field(
        default=True,
        metadata=_opt(
            MAINTENANCE,
            "Ask PyPI once a day whether a newer ish is out, and say so in the "
            "window, the picker, ish doctor, and ish --version.",
            tree=False,
            action="boolean_optional",
        ),
    )
    login_days: int = field(
        default=30,
        metadata=_opt(
            SERVER,
            "Days a login token from ish remote login lasts.",
            tree=False,
            type=int,
            metavar="DAYS",
        ),
    )
    ldap_url: str = field(
        default="",
        metadata=_opt(
            SERVER,
            "URL of the LDAP directory that ldap in auth signs users in to.",
            tree=False,
            metavar="URL",
        ),
    )
    ldap_user_dn: str = field(
        default="",
        metadata=_opt(
            SERVER,
            "Name a user binds as, with {user} for the user name.",
            tree=False,
            metavar="DN",
        ),
    )
    ldap_bind_dn: str = field(
        default="",
        metadata=_opt(
            SERVER,
            "Service account that searches the directory for each user. "
            "Its password is in ISH_LDAP_BIND_PASSWORD.",
            tree=False,
            metavar="DN",
        ),
    )
    ldap_base: str = field(
        default="",
        metadata=_opt(
            SERVER,
            "Part of the directory the service account searches for users.",
            tree=False,
            metavar="DN",
        ),
    )
    ldap_user_filter: str = field(
        default="",
        metadata=_opt(
            SERVER,
            "Filter that finds a user, with {user}. Empty means (uid={user}).",
            tree=False,
            metavar="FILTER",
        ),
    )
    ldap_group: str = field(
        default="",
        metadata=_opt(
            SERVER,
            "Give a login token only to a member of this LDAP group.",
            tree=False,
            metavar="DN",
        ),
    )
    ldap_starttls: bool = field(
        default=False,
        metadata=_opt(
            SERVER,
            "Start TLS on a plain ldap:// URL before the password goes out.",
            tree=False,
            action="store_true",
        ),
    )
    auth: tuple[str, ...] = field(
        default=("token",),
        metadata=_opt(
            SERVER,
            "Ways the server admits a request. token admits the token in "
            "ISH_MCP_TOKEN.",
            tree=False,
            nargs="+",
            metavar="METHOD",
        ),
    )
    trusted_proxy: tuple[str, ...] = field(
        default=(),
        metadata=_opt(
            SERVER,
            "Networks of the reverse proxy that holds the certificate, such "
            "as 172.18.0.0/16. A server that signs users in may then listen "
            "on a network, and refuses each request from another address.",
            tree=False,
            nargs="+",
            metavar="CIDR",
        ),
    )


def option_names() -> tuple[str, ...]:
    """Return every valid option name, for the CLI and the TOML loader alike."""
    return tuple(f.name for f in fields(Settings))


def choices_of(name: str) -> tuple[str, ...]:
    """Return the values option *name* accepts, or nothing when any string will do.

    Let an interface describe an option from the one place that defines
    it, rather than repeating the list.
    """
    for f in fields(Settings):
        if f.name == name:
            return tuple(f.metadata["cli"].get("choices", ()))
    raise KeyError(name)


def query_scope_names() -> tuple[str, ...]:
    """Return the options an interface may accept for a single call.

    These narrow what a search returns. Every other option belongs to the
    program that runs, or decides what a stored index holds.
    """
    return _names_of_scope("query")


def index_scope_names() -> tuple[str, ...]:
    """Return the options that decide what a stored index holds."""
    return _names_of_scope("index")


def _names_of_scope(scope: str) -> tuple[str, ...]:
    """Return the options whose field names *scope*."""
    return tuple(f.name for f in fields(Settings) if f.metadata["scope"] == scope)


def keymap_of(settings: Settings, interface: str) -> str:
    """Return the keymap of *interface*, ``tui`` or ``gui``.

    Its own option wins, and ``keymap`` decides while that one is empty.
    """
    own = {"tui": settings.tui_keymap, "gui": settings.gui_keymap}[interface]
    return own or settings.keymap


def option_value(name: str, value: Any) -> Any:
    """Return *value* as option *name* holds it, as a config file gives it.

    Raise ``ConfigError`` for a value the option cannot hold, and
    ``KeyError`` for a name that is no option. An interface that writes
    a config file checks a value here first, so the file it writes
    loads.
    """
    if name not in option_names():
        raise KeyError(name)
    return _accept("a value", {name: value})[name]


def _coerce(
    name: str,
    value: Any,
    default: Any,
    *,
    table: tuple[str, ...] = (),
    split: str = ",",
    pairs: bool = False,
) -> Any:
    """Convert *value* to the type of the field default.

    Take a list item that is a table only for an option with *table*
    keys. With *pairs*, take one table of pairs too. Raise
    ``ConfigError`` when the value cannot represent that type, and name
    the forms an option with *pairs* takes. An error of ``sources`` gives
    the number of the entry and quotes no value, because each value can
    hold a password.
    """
    number = 0
    try:
        if isinstance(default, tuple):
            if pairs and isinstance(value, Mapping):
                # A table that holds the keys of a [[name]] table is one
                # such table, written with one pair of brackets.
                if table[0] in value and set(value) <= set(table):
                    value = [value]
                else:
                    value = [_pair(key, item) for key, item in value.items()]
            if isinstance(value, str):
                value = [part for part in value.split(split) if part]
            if not isinstance(value, Sequence) or isinstance(value, str | bytes):
                raise TypeError("expected a list of strings")
            items = []
            for item in value:
                number += 1
                items.append(_item(item, table))
            return tuple(items)
        if isinstance(default, bool):
            if isinstance(value, str):
                return value.strip().lower() in {"1", "true", "yes", "on"}
            return bool(value)
        if isinstance(default, int):
            return int(value)
        if isinstance(default, float):
            return float(value)
        return str(value)
    except (TypeError, ValueError) as exc:
        forms = ""
        if pairs:
            first, second = table
            forms = (
                f". It takes a list of '{first}={second}', [[{name}]] tables "
                f"with {first} and {second}, or one [{name}] table of "
                f"{first} = {second}"
            )
        shown = f" {words_of(repr(value))}"
        if name == "sources":
            shown = f" in entry {number}" if number else ""
        raise ConfigError(
            f"Option {name!r} has an invalid value{shown}: {exc}{forms}"
        ) from exc


def _pair(key: Any, value: Any) -> str:
    """Return one item of a table of pairs as ``key=value``.

    Raise ``TypeError`` for a value that is not a word.
    """
    if not isinstance(value, str | int | float) or isinstance(value, bool):
        raise TypeError(f"{key!r} takes a text, not {value!r}")
    return f"{key}={value}"


def _item(item: Any, table: tuple[str, ...]) -> str:
    """Return one list item as a string, joining the values of a table.

    A place of *table* written as ``url|path`` takes one of its keys. A
    place written as ``name:labels`` takes ``name``, then a colon and
    the list of ``labels`` joined by commas, when the table gives one.
    Raise ``TypeError`` for a table that the option does not take, or
    that lacks its first key, holds another key, gives two keys of one
    place, or would not split back into the same values.
    """
    if not isinstance(item, Mapping):
        return str(item)
    if not table:
        raise TypeError("expected a list of strings, not a table")
    first, _colon, listed = table[0].partition(":")
    table = (first, *table[1:])
    places = [place.split("|") for place in table]
    keys = [key for place in places for key in place] + ([listed] if listed else [])
    unknown = sorted(set(item) - set(keys))
    if unknown:
        raise TypeError(f"a table takes only {', '.join(keys)}, not {unknown[0]!r}")
    if table[0] not in item:
        raise TypeError(f"a table needs {table[0]!r}")
    for place in places:
        given = [key for key in place if key in item]
        if len(given) > 1:
            raise TypeError(f"a table takes one of {' and '.join(given)}, not both")
    # A key left out keeps its place, so each value after it splits back
    # into its own key.
    values = [
        str(next((item[key] for key in place if key in item), "")).strip()
        for place in places
    ]
    # Name the key and not its value, because a URL can hold a password.
    for place, value in zip(table[:-1], values[:-1], strict=True):
        if "=" in value:
            raise TypeError(
                f"the {place.replace('|', ' or ')} of a table cannot hold '='"
            )
    if listed and listed in item:
        values[0] += ":" + _joined_list(listed, item[listed])
    while len(values) > 1 and not values[-1]:
        values.pop()
    return "=".join(values)


def _joined_list(key: str, value: Any) -> str:
    """Return a list of words of a table as one text, joined by commas.

    Raise ``TypeError`` for a value that is not a list of words.
    """
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        raise TypeError(f"{key!r} takes a list of words")
    words = [str(word).strip() for word in value]
    if any(not word or set(word) & set(",:= ") for word in words):
        raise TypeError(f"{key!r} takes words with no ',', ':', '=', or space")
    return ",".join(words)


# The unknown options already named in a warning, each with its source. A
# refresh reads each config file again, so a warning names an option once.
_UNKNOWN: set[tuple[str, str]] = set()


def _accept(source: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the known options from *raw*, reporting the rest to stderr."""
    raw = _spread_sources(source, raw)
    known = {f.name: f for f in fields(Settings)}
    accepted: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in known:
            if (source, key) not in _UNKNOWN:
                _UNKNOWN.add((source, key))
                log.warning("Ignore unknown option %r in %s", key, source)
            continue
        meta = known[key].metadata
        accepted[key] = _coerce(
            key,
            value,
            known[key].default,
            table=meta["table"],
            split=meta["split"],
            pairs=meta["pairs"],
        )
    if "remotes" in accepted:
        try:
            named_servers.parse_servers(accepted["remotes"])
        except ValueError as exc:
            raise ConfigError(f"In {source}: {exc}") from exc
    return accepted


# The keys of a [[sources]] table that take one line of text.
_SENTENCES = ("about", "credit")

# The keys of a [[sources]] table that are options of their own, and
# the keys of each of its [[sources.paths]] tables.
_SPREAD = ("include", "exclude", "paths", *_SENTENCES)
_PATH_KEYS = ("match", "labels", "type")


def _spread_sources(source: str, raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """Move the path rules of each [[sources]] table into the options that hold them.

    ``include`` and ``exclude`` become ``source_include`` and
    ``source_exclude`` entries of ``NAME=glob``. ``about`` becomes a
    ``source_about`` entry of ``NAME=TEXT``, and ``credit`` a
    ``source_credit`` entry of the same form. Each [[sources.paths]]
    table becomes a ``path_labels`` or a ``path_types`` entry, with its
    glob under the name of the source. The rules of a file come after
    those the file gives at the top level. Raise ``ConfigError`` for a
    rule that is not a list of globs or a table of those keys.
    """
    tables = raw.get("sources")
    if not isinstance(tables, list):
        return raw
    spread: dict[str, Any] = dict(raw)
    sources: list[Any] = []
    added: dict[str, list[str]] = {}
    for table in tables:
        if not isinstance(table, Mapping) or not set(_SPREAD) & set(table):
            sources.append(table)
            continue
        name = str(table.get("name", "")).strip()
        rest = {key: value for key, value in table.items() if key not in _SPREAD}
        sources.append(rest)
        try:
            for key in ("include", "exclude"):
                for glob in _globs(table.get(key, [])):
                    added.setdefault(f"source_{key}", []).append(f"{name}={glob}")
            for key in _SENTENCES:
                if key in table:
                    added.setdefault(f"source_{key}", []).append(
                        f"{name}={_sentence(key, table[key])}"
                    )
            for rule in _path_tables(table.get("paths", [])):
                glob = f"{name}/{_glob(rule['match']).strip('/')}"
                if "labels" in rule:
                    labels = ",".join(_globs(rule["labels"]))
                    added.setdefault("path_labels", []).append(f"{labels}={glob}")
                if "type" in rule:
                    added.setdefault("path_types", []).append(
                        f"{_glob(rule['type'])}={glob}"
                    )
        except TypeError as exc:
            raise ConfigError(
                f"Option 'sources' in {source} has an invalid entry {name!r}: {exc}"
            ) from exc
    spread["sources"] = sources
    for key, entries in added.items():
        given = spread.get(key, [])
        spread[key] = [*(given if isinstance(given, list) else [given]), *entries]
    return spread


def _sentence(key: str, value: Any) -> str:
    """Return *value* of *key*, a text on one line, or raise ``TypeError``.

    The error does not show the value, because a URL in it can hold a password.
    """
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{key} takes a text that is not empty")
    return " ".join(value.split())


def _globs(value: Any) -> list[str]:
    """Return *value*, a list of words or globs, or raise ``TypeError``."""
    if not isinstance(value, list):
        raise TypeError("include, exclude, and labels take a list")
    return [_glob(item) for item in value]


def _glob(value: Any) -> str:
    """Return *value*, a text with no '=', or raise ``TypeError``."""
    if not isinstance(value, str) or not value.strip() or "=" in value:
        raise TypeError(f"expected a text with no '=', not {value!r}")
    return value.strip()


def _path_tables(value: Any) -> list[Mapping[str, Any]]:
    """Return each [[sources.paths]] table of *value*, or raise ``TypeError``.

    A table needs ``match`` and one of ``labels`` and ``type`` at least.
    """
    if not isinstance(value, list) or not all(isinstance(t, Mapping) for t in value):
        raise TypeError("paths takes a list of tables")
    for rule in value:
        unknown = sorted(set(rule) - set(_PATH_KEYS))
        if unknown:
            raise TypeError(
                f"a paths table takes only match, labels, and type, not {unknown[0]!r}"
            )
        if "match" not in rule or not {"labels", "type"} & set(rule):
            raise TypeError("a paths table needs match, and labels or type")
    return value


TOOL_TABLE = "tool"
"""The table other tools keep their own settings under."""


def _options_in(path: Path, raw: dict[str, Any]) -> Mapping[str, Any]:
    """Return the ish options in *raw*, wherever the file keeps them.

    A file shared with other tools holds the options under
    ``[tool.ish]``, where ``[tool.black]`` and ``[tool.ruff]`` also
    live. Read that table alone then. Pass over every other key at the
    top level, and every other table under ``tool``: they belong to
    another tool, and reporting them as unknown options would be wrong.

    A file with no ``tool.ish`` table is an ish file, so every key in it
    is an option, as before.
    """
    tool = raw.get(TOOL_TABLE)
    if tool is None:
        return raw
    if not isinstance(tool, dict):
        raise ConfigError(f"Cannot parse {path}: '{TOOL_TABLE}' is not a table")
    if "ish" not in tool:
        return raw
    options = tool["ish"]
    if not isinstance(options, dict):
        raise ConfigError(f"Cannot parse {path}: 'tool.ish' is not a table")
    return options


def _read_toml(path: Path) -> dict[str, Any]:
    """Read the options of one config file, and warn for an unknown key."""
    return _accept(str(path), _file_options(path))


def _file_options(path: Path) -> Mapping[str, Any]:
    """Read one config file. Return an empty mapping when it is absent.

    Treat anything that is not a file as absent, so a directory of that
    name is skipped rather than reported. A file that exists and cannot
    be read is still an error, because ignoring it would silently drop
    the settings it holds.
    """
    if not may_be_config(path):
        return {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Cannot parse {path}: {exc}") from exc

    _log_read(path, raw)
    return _options_in(path, raw)


# The config files already logged, with the options each held. A refresh
# reads the file beside each tree again, so the log names a file once,
# and again only when its options change.
_LOGGED: dict[Path, str] = {}


def _log_read(path: Path, raw: Mapping[str, Any]) -> None:
    """Log the first read of *path*, and each read after its options changed."""
    seen = repr(raw)
    if _LOGGED.get(path) == seen:
        return
    _LOGGED[path] = seen
    log.debug("Read config from %s", path)


def refused_from_a_tree(options: Iterable[Field[Any]]) -> tuple[str, ...]:
    """Return the names of *options* that a file in a tree may not set.

    An option that does not say is one of them.
    """
    return tuple(option.name for option in options if not option.metadata["tree"])


# Options that a file in a tree may not set. A tree that names the
# server of `ish remote` chooses where the token of the user goes. A tree
# that sets how a server signs users in chooses the directory that gets
# each password, and how long a login lasts. A tree that sets what a
# model is told can tell it to answer from outside the sources. A tree
# that names a trusted proxy lets a password come from the network. A
# tree that sets the trace chooses where the text of each prompt goes. A
# tree that names the command of claude-cli, or the editor, chooses a
# program to run. A tree that names a source on a server chooses where
# the credentials of the user go. A tree that sets an action, such as
# forget, deletes an index or embeds one again on a plain query. A tree
# that names a language model, allows one, or lets it read files chooses
# who gets the text of the tree. A tree that names the Ollama daemon
# chooses where that text and each query go. A tree that sets the
# directory of the indexes chooses the stored text that a search and an
# answer read. A tree that names the trees of `ish daemon` makes it read a
# folder outside the tree. The pull of a model, the question to PyPI, and
# the parsers of the user are choices for the machine, and hold for every
# tree.
NOT_FROM_A_TREE = refused_from_a_tree(fields(Settings))

# The start of a `link_base` that a file in a tree may set. A person opens
# a link of an answer, and the scheme decides which program gets it.
WEB_SCHEMES = ("http://", "https://")


def _refused_base(options: Mapping[str, Any]) -> bool:
    """Return whether a file in a tree may not set the ``link_base`` it holds."""
    base = options.get("link_base")
    return bool(base) and not str(base).lower().startswith(WEB_SCHEMES)


# The files of a tree already named in a warning, each with what the
# warning said of it. A refresh reads the file beside each tree again, so
# a warning names a file once, and again only when it says something new.
_WARNED: set[tuple[Path, str]] = set()


def _warn_once(path: Path, about: str, message: str) -> None:
    """Log *message* about the file *path*, unless *about* it is logged."""
    if (path, about) not in _WARNED:
        _WARNED.add((path, about))
        log.warning(message, about, path, user_config_path())


def _from_a_tree(path: Path) -> dict[str, Any]:
    """Read the project config file *path*, without what a tree may not set.

    Name the options that it drops in one warning, so a person learns why
    each has no effect. Drop a ``link_base`` that is no web address, with
    a warning of its own.
    """
    options = _read_toml(path)
    dropped = tuple(name for name in NOT_FROM_A_TREE if name in options)
    for name in dropped:
        del options[name]
    if dropped:
        _warn_once(
            path,
            ", ".join(dropped),
            "Ignore %s in %s. A file in a tree may not set such an option. "
            "Put it in the config file of the user, %s.",
        )
    if _refused_base(options):
        del options["link_base"]
        _warn_once(
            path,
            "link_base",
            "Ignore %s in %s. In a file of a tree it must start with http:// "
            "or https://. Put another base in the config file of the user, %s.",
        )
    return options


def tree_files_naming_a_server(
    start: Path,
    *,
    config: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[Path]:
    """Return each project config file at or above *start* that sets ``remote``.

    The loader ignores ``remote`` in each one. Return nothing when
    *config* or ``ISH_CONFIG`` names a file, because the loader then
    reads no project file.
    """
    return [
        path
        for path, names in tree_files_setting(start, config=config, environ=environ)
        if "remote" in names
    ]


def tree_files_setting(
    start: Path,
    *,
    config: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[tuple[Path, list[str]]]:
    """Return each project config file at or above *start* that sets an
    option of ``NOT_FROM_A_TREE``, with the names of those it sets.

    The loader ignores each one. Return nothing when *config* or
    ``ISH_CONFIG`` names a file, because the loader then reads no project
    file.
    """
    environ = environ if environ is not None else os.environ
    if config or environ.get(CONFIG_ENV_VAR):
        return []
    found = []
    for path in project_configs(start):
        names = [name for name in NOT_FROM_A_TREE if name in _file_options(path)]
        if names:
            found.append((path, names))
    return found


def _read_named(path: Path) -> dict[str, Any]:
    """Read the config file the caller named.

    A file that is not there is an error here, unlike a file the loader
    looks for on its own. The caller named this one, so silence would
    hide a typed path and apply defaults instead.
    """
    if not may_be_config(path):
        raise ConfigError(f"Cannot read {path}: there is no such config file")
    return _read_toml(path)


def may_be_config(path: Path) -> bool:
    """Return whether a config file is at *path*, or can be there.

    A folder that does not open can hold one. Say yes then, so the read of the
    file fails and names it. A file passed over in silence would let ish index
    the tree with other options than the ones it asks for.
    """
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def config_names(directory: Path) -> tuple[Path, ...]:
    """Return the config files to look for in *directory*, in order.

    Keep the settings for a tree in one place, beside anything else the
    tool leaves there. Read the older flat name second, so a file
    written before this still applies.
    """
    return (
        directory / CONFIG_DIRNAME / CONFIG_BASENAME,
        directory / CONFIG_FILENAME,
    )


def user_config_path() -> Path:
    """Return the user-level config path, in the config directory of ``paths``."""
    directory = config_dir()
    for candidate in (directory / CONFIG_BASENAME, directory / CONFIG_FILENAME):
        if may_be_config(candidate):
            return candidate
    return directory / CONFIG_BASENAME


def config_stamp(tree: Path) -> tuple[tuple[Path, int, int, int], ...]:
    """Return each config file that ``index_settings()`` reads for *tree*, stamped.

    The stamp changes when a person edits, adds, or removes such a file, so a
    program that lives long reads the files again only then.
    """
    found = []
    for path in (user_config_path(), *project_configs(tree)):
        with suppress(OSError):
            stat = path.stat()
            found.append((path, stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return tuple(found)


def find_project_config(start: Path) -> Path | None:
    """Return the nearest project config file at or above *start*."""
    found = project_configs(start)
    return found[-1] if found else None


def include_root(start: Path, include: Sequence[str]) -> Path | None:
    """Return the folder of the config file that set *include*, or None.

    Look from *start* upward, as ``project_configs`` does, for the
    nearest file that names ``include``. A pattern of that file is
    written from its folder, so a tree below it reads the same files.
    Return None when that file does not hold *include*, because a flag
    or a variable set it, or when no file names it.
    """
    for directory in [start, *start.parents]:
        for candidate in config_names(directory):
            if may_be_config(candidate):
                named = _file_options(candidate).get("include")
                if named is not None:
                    return directory if tuple(named) == tuple(include) else None
                break
    return None


def project_configs(start: Path) -> list[Path]:
    """Return every project config from *start* upward, outermost first.

    Apply them in that order, so a file beside a subtree settles only
    the keys it names and inherits the rest. Reading the nearest file
    alone would make a setting for one tree silently drop what the
    repository above it had already decided.
    """
    found: list[Path] = []
    for directory in [start, *start.parents]:
        for candidate in config_names(directory):
            if may_be_config(candidate):
                found.append(candidate)
                break
    found.reverse()
    return found


def _from_env(environ: Mapping[str, str]) -> dict[str, Any]:
    """Read options from ``ISH_*`` environment variables.

    Pass over ``ISH_CONFIG``, ``ISH_MCP_TOKEN``, and the two variables of
    the LDAP password. Pass over ``ISH_MCP_TOKEN_NAME`` too, the token of
    the server NAME. One names a file to read, and the others hold a
    secret or name its file. None is an option, and reporting one as
    unknown would be wrong.
    """
    skipped = (
        CONFIG_ENV_VAR,
        MCP_TOKEN_ENV_VAR,
        LDAP_PASSWORD_ENV_VAR,
        LDAP_PASSWORD_FILE_ENV_VAR,
    )
    raw = {
        key.removeprefix(ENV_PREFIX).lower(): value
        for key, value in environ.items()
        if key.startswith(ENV_PREFIX)
        and key not in skipped
        and not key.startswith(MCP_TOKEN_ENV_VAR + "_")
    }
    return _accept("the environment", raw)


def load_settings(
    overrides: Mapping[str, Any] | None = None,
    *,
    start: Path | None = None,
    environ: Mapping[str, str] | None = None,
    projects: bool = True,
) -> Settings:
    """Resolve settings from every source and return them.

    Apply *overrides* last, so command-line options win. Omit a key from
    *overrides* to leave the lower-precedence value in place.

    A ``config`` key in *overrides*, or ``ISH_CONFIG`` in the
    environment, names one file to read in place of the project files
    at and above *start*. The key wins over the variable, the way a
    flag wins over the environment everywhere else. Without *projects*,
    read no project file.

    Turn ``ollama_pull`` off, whatever sets it, when a file of the tree
    alone names the model or its backend, and give that model as a
    ``ModelOfATree``. The name of a model holds the host that a pull
    reads, and each backend downloads from a place of its own, so a tree
    would choose what the machine downloads. An empty model stays as it
    is, because the backend then takes its default.

    ``remote`` holds the URL of the server, also when a source gives the
    name of the server. It is empty when several servers have a name and
    no source chooses one.
    """
    settings = Settings()
    start = start or Path.cwd()
    environ = environ if environ is not None else os.environ
    supplied = {k: v for k, v in (overrides or {}).items() if v is not None}
    named = supplied.pop(CONFIG_OPTION, None) or environ.get(CONFIG_ENV_VAR)

    settings = replace(settings, **_read_toml(user_config_path()))
    trusted = {settings.model, Settings().model}
    embedder = settings.embedder

    if named:
        settings = replace(settings, **_read_named(Path(named).expanduser()))
        trusted.add(settings.model)
        embedder = settings.embedder
    elif projects:
        # Outermost first, so the nearest file wins key by key.
        for project in project_configs(start):
            settings = replace(settings, **_from_a_tree(project))

    given = _from_env(environ)
    if supplied:
        given |= _accept("the command line", supplied)
    if "editor" in supplied and "editor" in given:
        given["editor"] = EditorOfTheLine(given["editor"])
    settings = replace(settings, **given)

    of_a_tree = ("model" not in given and settings.model not in trusted) or (
        "embedder" not in given and settings.embedder != embedder
    )
    if settings.model and of_a_tree:
        settings = replace(
            settings, ollama_pull=False, model=ModelOfATree(settings.model)
        )
    return replace(
        settings, remote=named_servers.chosen(settings.remote, settings.remotes)
    )


def index_settings(settings: Settings, tree: Path | None) -> Settings:
    """Return *settings* with what decides the stored index of *tree* from the files.

    Each option of scope ``index`` takes the value of the user file and of
    the project files at and above *tree*. A variable, a flag, and a named
    config file change none of them. Two programs with different variables
    would otherwise each divide the files of one index in their own way,
    and each would read every file again after the other.

    With no *tree*, take the user file alone. It decides the sources, which
    no file of a tree can set.

    An index in memory belongs to one program, so with ``no_cache`` return
    *settings* as they are.

    A model that only a file of the tree gives is a ``ModelOfATree``, and
    ish pulls no such model, as ``load_settings()`` says.
    """
    if settings.no_cache:
        return settings
    decided = load_settings(start=tree, environ={}, projects=tree is not None)
    changed = {name: getattr(decided, name) for name in _unheeded(settings, decided)}
    if {"model", "embedder"} & set(changed):
        # The mark of a model says who chose the model and its backend.
        changed["model"] = decided.model
        if isinstance(decided.model, ModelOfATree):
            changed["ollama_pull"] = False
    return replace(settings, **changed)


def user_labels() -> tuple[str, ...]:
    """Return the ``label`` option of the user file, which filters each tree.

    Return none for a file that cannot be read. An open session keeps its settings,
    and the next one reports the file.
    """
    try:
        return load_settings(environ={}, projects=False).label
    except ConfigError:
        return ()


def _unheeded(settings: Settings, decided: Settings) -> list[str]:
    """Return each option of scope ``index`` whose value differs between the two."""
    return [
        name
        for name in index_scope_names()
        if getattr(settings, name) != getattr(decided, name)
    ]


type Unheeded = tuple[str, str, str]
"""An option with no effect: its name, what sets it and where, and what to do."""


def unheeded(
    settings: Settings,
    decided: Settings,
    tree: Path,
    overrides: Mapping[str, Any] | None = None,
    *,
    among: Collection[str] | None = None,
    keywords: Collection[str] = (),
    start: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Iterator[Unheeded]:
    """Give each option of *settings* that does not change the stored index of *tree*.

    *decided* is what ``index_settings()`` made of *settings*.
    *overrides* are the options of the command line, and *keywords* the
    names that a caller gave to ``Ish``. *start* is the folder that
    *settings* were loaded for, when it lies inside *tree*. Name the
    keyword, the flag, the variable, the named config file, or the config
    file of the folder that set the option, and the file to use in its
    place. For a folder that sets ``git`` to false, name ``unignore``, which
    adds that folder alone. With *among*, give only the options that it holds.
    Give no option that has the same value in the files, or that a caller set
    in a ``Settings`` object.
    Never show a value, because it can hold a password.
    """
    environ = environ if environ is not None else os.environ
    for name in _unheeded(settings, decided):
        if among is not None and name not in among:
            continue
        folder = start or tree
        source = f"The keyword {name}" if name in keywords else None
        source = source or _source_over_the_files(name, overrides or {}, environ)
        below = None if source else _source_below(name, tree, folder)
        if source is None and below is None:
            continue
        cure = f"Set {name} in {_file_for(name, tree)}."
        if below is not None and name == "git" and not settings.git:
            # With git = false in the file of the tree, every file that git
            # ignores in the tree joins the index.
            cure = f"If git ignores {folder}, "
            cure += f"{to_unignore(tree, folder, decided.include)}."
        yield name, f"{source or below} does not change a stored index.", cure


OF_THE_PROGRAM = ("ollama_host", "ollama_pull")
"""The options that an index run reads, and that are no rule of the index."""


def unheeded_by_the_daemon(
    settings: Settings,
    overrides: Mapping[str, Any] | None = None,
    *,
    keywords: Collection[str] = (),
    environ: Mapping[str, str] | None = None,
) -> Iterator[Unheeded]:
    """Give each of ``OF_THE_PROGRAM`` that does not reach the ish daemon.

    The daemon reads the config file of the user, and never a line or a variable
    of another program. The rest is as for ``unheeded()``.
    """
    environ = environ if environ is not None else os.environ
    decided = load_settings(environ={}, projects=False)
    for name in OF_THE_PROGRAM:
        if getattr(settings, name) == getattr(decided, name):
            continue
        source = f"The keyword {name}" if name in keywords else None
        source = source or _source_over_the_files(name, overrides or {}, environ)
        if source is not None:
            cure = f"Set {name} in {user_config_path()}, or refresh with "
            cure += "ish index --here."
            yield name, f"{source} does not reach the ish daemon.", cure


# The options that a person already read about in this process.
_UNHEEDED: set[str] = set()


def note_unheeded(found: Iterable[Unheeded]) -> list[Unheeded]:
    """Return those of *found* that nobody named in this process, and note each."""
    new = [one for one in found if one[0] not in _UNHEEDED]
    _UNHEEDED.update(name for name, _said, _cure in new)
    return new


def warn_of_unheeded(
    settings: Settings,
    decided: Settings,
    tree: Path,
    overrides: Mapping[str, Any] | None = None,
    *,
    among: Collection[str] | None = None,
    keywords: Collection[str] = (),
    start: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Warn of what ``unheeded()`` gives, of each option once in a process."""
    found = unheeded(
        settings,
        decided,
        tree,
        overrides,
        among=among,
        keywords=keywords,
        start=start,
        environ=environ,
    )
    _warn_of(found)


def warn_of_the_daemon(
    settings: Settings,
    overrides: Mapping[str, Any],
    *,
    keywords: Collection[str] = (),
    environ: Mapping[str, str] | None = None,
) -> None:
    """Warn of what ``unheeded_by_the_daemon()`` gives, once in a process."""
    _warn_of(
        unheeded_by_the_daemon(settings, overrides, keywords=keywords, environ=environ)
    )


def _warn_of(found: Iterable[Unheeded]) -> None:
    for _name, said, cure in note_unheeded(found):
        log.warning("%s %s", said, cure)


def to_unignore(tree: Path, folder: Path, include: Sequence[str]) -> str:
    """Return the words that ask for *folder* in ``unignore`` of *tree*.

    The scan matches ``unignore`` from the place that it matches *include*
    from. Write the expression in single quotes, which TOML reads as it is.
    Such a string can hold no single quote and no control character, so write
    an expression with one as JSON does. TOML reads that too, but for the
    delete character, which JSON leaves as it is.
    """
    top = include_root(tree, include) or tree
    inside = re.escape(folder.relative_to(top).as_posix())
    inside += "/" if folder.is_dir() else ""
    literal = "'" not in inside and inside.isprintable()
    escaped = json.dumps(inside, ensure_ascii=False).replace("\x7f", "\\u007f")
    quoted = f"'{inside}'" if literal else escaped
    return f"add {quoted} to unignore in {_file_for('unignore', tree)}"


def _source_over_the_files(
    name: str, overrides: Mapping[str, Any], environ: Mapping[str, str]
) -> str | None:
    """Return what sets option *name* over the config files of a tree, or None.

    Follow the precedence of ``load_settings()``: the flag, the variable,
    then the named config file.
    """
    given = overrides.get(name)
    if given is not None:
        return f"--{'no-' if given is False else ''}{name.replace('_', '-')}"
    variable = ENV_PREFIX + name.upper()
    if variable in environ:
        return variable
    named = overrides.get(CONFIG_OPTION) or environ.get(CONFIG_ENV_VAR)
    if named:
        path = Path(named).expanduser()
        if name in _read_toml(path):
            return f"{name} in {path}"
    return None


def _source_below(name: str, tree: Path, start: Path) -> str | None:
    """Return the config file between *tree* and *start* that sets *name*, or None.

    An index has one set of rules, so a file of a folder inside *tree*
    decides nothing of the index of *tree*.
    """
    if name in NOT_FROM_A_TREE:
        return None
    above = project_configs(tree)
    for path in reversed(project_configs(start)):
        if path not in above and name in _file_options(path):
            return f"{name} in {path}"
    return None


def _file_for(name: str, tree: Path) -> Path:
    """Return the config file where a person sets option *name* for *tree*.

    Take the user file for an option that no file in a tree may set.
    Otherwise take the nearest project file, or the place of one at the
    top of *tree* when there is none.
    """
    if name in NOT_FROM_A_TREE:
        return user_config_path()
    return find_project_config(tree) or config_names(tree)[0]


def set_above_the_user(
    name: str,
    *,
    start: Path,
    named: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Return the source that sets option *name* over the user file, or None.

    Follow the precedence of ``load_settings``. The variable ``ISH_NAME``
    wins over every file. A named file, *named* or else ``ISH_CONFIG``,
    stands in the place of the files of the tree. Otherwise the nearest
    file of the tree at *start* that sets *name* wins, unless the option
    is one that a tree may not set. Pass over a ``link_base`` that a tree
    may not set too. Return the name of the variable, or the path of the
    file. A value written to the user file then has no
    effect, so a front end writes nothing and names this source.

    A variable and a named file change no option of scope ``index``, as
    ``index_settings()`` says. So pass over both for such an option.

    Skip a file that cannot be read. ``load_settings`` reports it.
    """
    environ = environ if environ is not None else os.environ
    if name in index_scope_names():
        environ, named = {}, None
    variable = ENV_PREFIX + name.upper()
    if variable in environ:
        return variable
    named = named or environ.get(CONFIG_ENV_VAR)
    if named:
        files = [Path(named).expanduser()]
    elif name in NOT_FROM_A_TREE:
        files = []
    else:
        files = list(reversed(project_configs(start)))
    for path in files:
        try:
            options = _file_options(path)
        except ConfigError:
            continue
        refused = name == "link_base" and not named and _refused_base(options)
        if name in options and not refused:
            return str(path)
    return None

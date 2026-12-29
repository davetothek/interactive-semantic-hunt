"""The remote program of ish: search, or ask, the tree of a server.

``ish remote search QUERY`` prints the results of the server. ``ish
remote ask QUESTION`` gets chunks from the server and answers with the
language model of this machine. The server runs no model. ``ish remote
mcp`` serves ``search_code`` and ``ask`` on stdio the same way, for an
agent or an editor. Only a line that starts with ``remote`` reaches this
module, so a search of a local tree does not import it.
"""

import argparse
import logging
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ish.application import named_servers
from ish.interfaces.busy import Ticker
from ish.interfaces.cli import actions
from ish.interfaces.cli.args import LISTED, add_help_all, add_settings_options
from ish.interfaces.cli.main import (
    PARTIAL,
    after_answer,
    answered,
    continue_line,
    on_terminal,
    show_answer,
    versions,
)
from ish.interfaces.format import (
    answer_footer,
    answer_usage,
    format_usage,
    listing_lines,
)
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.places import Opened
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import (
    CONFIG_OPTION,
    MCP_TOKEN_ENV_VAR,
    REMOTE_COMMANDS,
    REMOTE_ENV_VAR,
    Settings,
    load_settings,
    tree_files_naming_a_server,
    user_config_path,
)

log = logging.getLogger("ish.cli")

SEARCH = "search"
ASK = "ask"
MCP = "mcp"
LOGIN = "login"
LOGOUT = "logout"
CHAT = "chat"
LIST = "list"
COMMANDS = tuple(name.removeprefix("remote ") for name in REMOTE_COMMANDS)

# The options that filter what a server searches.
_FILTERS = ("lang", "under", "type", "label")

# The commands that take no text, no filter, and no --brief.
_BARE = (MCP, LOGIN, LOGOUT, CHAT)

# What each command reads from the line, as its usage names it.
_TEXT = {SEARCH: "query", ASK: "question"}

# The settings that reach a server or the model of this machine. Every
# other setting is for a tree of this machine, which this program has none of.
OPTIONS = (
    "remote",
    "limit",
    "lang",
    "under",
    "type",
    "label",
    "format",
    "color",
    "render",
    "render_theme",
    "source_list",
    "timing",
    "ask_actions",
    "editor",
    "verbosity",
    "language_model",
    "answer_model",
    "rerank_model",
    "rerank_candidates",
    "ask_turns",
    "check_claims",
    "check_model",
    "repair_turns",
    "challenge",
    "prompt_dir",
    "answer_notes",
    "rerank_notes",
    "allowed_language_models",
)

# The usage line of each command. The line with no command shows them all.
_LINES = {
    SEARCH: "%(prog)s search QUERY [options]",
    ASK: "%(prog)s ask QUESTION [--brief] [options]",
    MCP: "%(prog)s mcp [options]",
    LOGIN: "%(prog)s login [--method NAME] [--user NAME] [options]",
    LOGOUT: "%(prog)s logout [options]",
    CHAT: "%(prog)s chat [--full] [--continue] [options]",
    LIST: "%(prog)s list [chunks|sources|labels|types] [options]",
}

_SERVER = (
    f"--url, {REMOTE_ENV_VAR}, or `remote` in the user config file names the\n"
    "server, in that order. A config file in a tree names no server.\n"
    "`remotes` in the user config file gives a server a name, which goes\n"
    "first on the line: ish remote NAME search QUERY."
)

_DESCRIPTION = {
    "": (
        "Search the tree of a server, or answer a question from it.\n"
        "\n"
        "  search QUERY    Print the results of the server.\n"
        "  ask QUESTION    Answer from the chunks of the server, with the\n"
        "                  language model of this machine.\n"
        "  mcp             Serve search_code and ask on stdio, the same way,\n"
        "                  for an agent or an editor.\n"
        "  login           Sign in to the server, and keep its login token.\n"
        "  logout          Delete the login token of the server.\n"
        "  chat            Chat about the tree of the server, with the language\n"
        "                  model of this machine.\n"
        "  list [KIND]     List the chunks, sources, labels, or types of the\n"
        "                  server, each with how many chunks it holds.\n"
        "\n"
        "ish remote COMMAND --help shows the options of one command.\n"
        "\n"
        f"{_SERVER}\n"
        "The server searches its own tree, so the line takes no path."
    ),
    SEARCH: (
        "Print the results of the server for QUERY. The server searches its\n"
        "own tree, so the line takes no path. Use --under to narrow it.\n"
        "\n"
        '  ish remote search "watchdog window mode" --label board\n'
        "\n"
        f"{_SERVER}"
    ),
    ASK: (
        "Answer QUESTION from the chunks of the server, with the language\n"
        "model of this machine. The server runs no model.\n"
        "\n"
        '  ish remote ask "Which registers control the watchdog?" --label board\n'
        "\n"
        f"{_SERVER}"
    ),
    MCP: (
        "Serve search_code and ask on stdio, for an agent or an editor. Each\n"
        "call of a tool brings its own query and filters.\n"
        "\n"
        f"{_SERVER}"
    ),
    LOGIN: (
        "Sign in to the server, and keep its login token on this machine.\n"
        "ish keeps the token, not the password.\n"
        "\n"
        f"{_SERVER}"
    ),
    LOGOUT: (f"Delete the login token of the server from this machine.\n\n{_SERVER}"),
    CHAT: (
        "Chat about the tree of the server, with the language model of this\n"
        "machine. A filter of the line applies to each question. Type /more\n"
        "for the full answer, /chats and /resume N for a kept chat, and :q to\n"
        "end. --continue goes on with the last chat kept of the server, an\n"
        "answer of ish remote ask too.\n"
        "\n"
        f"{_SERVER}"
    ),
    LIST: (
        "List what the index of the server holds. chunks lists each chunk.\n"
        "sources, labels, and types give each name with how many chunks it\n"
        "holds. --type, --label, --lang, and --under narrow the count.\n"
        "\n"
        "  ish remote list labels\n"
        "  ish remote list sources --label board\n"
        "\n"
        f"{_SERVER}"
    ),
}

_USE = (
    "Use: ish remote search QUERY, ish remote ask QUESTION, ish remote chat, "
    "ish remote list, ish remote mcp, ish remote login, or ish remote logout"
)


# The options of this program, and the commands each one is for.
_OWN = {
    "brief": (ASK,),
    "copy": (ASK,),
    "full": (CHAT,),
    "continue_chat": (CHAT,),
    "method": (LOGIN,),
    "user": (LOGIN,),
}


def build_parser(
    command: str = "", *, everything: bool = False
) -> argparse.ArgumentParser:
    """Return the parser for the whole line after ``ish remote``.

    The help shows the options of *command*, or of every command when it
    is empty, or every option with *everything*. The parser takes them
    all, so that a misplaced option gets an error that names its command.
    """

    def shown(name: str) -> str | None:
        """Return None to show the option *name* in the help, or SUPPRESS."""
        if everything or not command or command in _OWN[name]:
            return None
        return argparse.SUPPRESS

    parser = argparse.ArgumentParser(
        prog="ish remote",
        usage=_LINES[command] if command else "\n       ".join(_LINES.values()),
        description=_DESCRIPTION[command],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # Read the command as a plain word, so that a line with a query and
    # no command gets an error that names `ish remote search`.
    parser.add_argument("command", nargs="?", default="", help=argparse.SUPPRESS)
    parser.add_argument("words", nargs="*", help=argparse.SUPPRESS)
    parser.add_argument(
        "--brief",
        action="store_true",
        help=shown("brief") or "Answer in a sentence or two, with no sources.",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help=shown("copy")
        or "Copy the Markdown of the answer to the clipboard through OSC 52, "
        "which works over SSH too.",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help=shown("full")
        or "In a chat, reply with the full answer. A reply is short by default.",
    )
    # Long only: -c names the config file.
    parser.add_argument(
        "--continue",
        dest="continue_chat",
        action="store_true",
        help=shown("continue_chat")
        or "Go on with the last chat kept of the server, an answer of "
        "ish remote ask too.",
    )
    parser.add_argument(
        "--method",
        default="",
        metavar="NAME",
        help=shown("method")
        or "Sign in with this method of the server, with no prompt.",
    )
    parser.add_argument(
        "--user",
        default="",
        metavar="NAME",
        help=shown("user") or "Sign in as this user, with no prompt for the name.",
    )
    parser.add_argument(
        "-c",
        f"--{CONFIG_OPTION}",
        dest=CONFIG_OPTION,
        default=None,
        metavar="PATH",
        help="Read options from this file instead of searching upward for one.",
    )
    # The server knows the languages of its tree, so `--lang` takes any name.
    add_settings_options(
        parser,
        OPTIONS,
        renamed={"remote": "--url"},
        any_value=("lang",),
        command=None if everything else f"remote {command}",
    )
    add_help_all(parser, lambda: build_parser(command, everything=True))
    return parser


def _problem(args: argparse.Namespace, settings: Settings) -> str:
    """Return what is wrong with the line, or an empty text."""
    no_server = f"No server is set. Give --url URL, or set {REMOTE_ENV_VAR}."
    if settings.remotes:
        no_server = named_servers.problem(settings.remote, settings.remotes)
        no_server = no_server and f"{no_server} Use: ish remote NAME COMMAND"
        names = [s.name for s in named_servers.parse_servers(settings.remotes)]
        if args.command in names:
            return f"ish remote {args.command} needs a command. {_USE}"
    if not args.command:
        return f"ish remote needs a command. {_USE}" if settings.remote else no_server
    if args.command not in COMMANDS:
        return f"{args.command!r} is not a command of ish remote. {_USE}"
    if not settings.remote or settings.remotes and no_server:
        return no_server
    if args.copy and args.command != ASK:
        return "--copy is an option of ish remote ask."
    if args.command in _BARE:
        return _bare_problem(args)
    if args.command == LIST:
        return _list_problem(args)
    if args.method or args.user:
        return "--method and --user are options of ish remote login."
    if args.full or args.continue_chat:
        return _chat_only(args)
    text = _TEXT[args.command]
    if not args.words or not args.words[0].strip():
        return f"ish remote {args.command} needs a {text}."
    if len(args.words) > 1:
        return (
            f"ish remote {args.command} takes one {text} and no path. "
            "The server searches its own tree. Use --under to narrow a search."
        )
    if args.brief and args.command != ASK:
        return "--brief is an option of ish remote ask."
    return ""


def _bare_problem(args: argparse.Namespace) -> str:
    """Return what is wrong with a line of a command with no text, or nothing.

    ``ish remote mcp`` takes neither a text nor a filter, because each
    call of a tool brings its own. ``login`` and ``logout`` search nothing.
    """
    command = args.command
    if args.words:
        if command == MCP:
            return "ish remote mcp takes no query. Each call of a tool brings its own."
        return f"ish remote {command} takes no query."
    if args.brief:
        return "--brief is an option of ish remote ask."
    # A chat sends a filter of the line with each question, because a
    # follow-up searches for a query the model writes, with no filter word.
    if command != CHAT and (args.lang or args.under or args.type or args.label):
        if command == MCP:
            return (
                "ish remote mcp takes no --lang, --under, --type, or --label. "
                "Each call of a tool brings its own."
            )
        return f"ish remote {command} takes no --lang, --under, --type, or --label."
    if command != LOGIN and (args.method or args.user):
        return "--method and --user are options of ish remote login."
    if command != CHAT and (args.full or args.continue_chat):
        return _chat_only(args)
    return ""


def _chat_only(args: argparse.Namespace) -> str:
    """Return the problem of --full or --continue on a line of another command."""
    flag = "--full" if args.full else "--continue"
    return f"{flag} is an option of ish remote chat."


def _list_problem(args: argparse.Namespace) -> str:
    """Return what is wrong with a line of ``ish remote list``, or nothing."""
    if len(args.words) > 1 or (args.words and args.words[0] not in LISTED):
        return f"ish remote list takes one of {', '.join(LISTED)}, and no path."
    if args.brief or args.full or args.continue_chat or args.method or args.user:
        return (
            "ish remote list takes no --brief, --full, --continue, --method, or --user."
        )
    return ""


def listing(
    settings: Settings,
    kind: str,
    *,
    lang: Sequence[str] = (),
    under: str = "",
    type: Sequence[str] = (),
    label: Sequence[str] = (),
) -> int:
    """Print the chunks, sources, labels, or types of the server. Return an exit code.

    Name the server on stderr, as a search does.
    """
    narrowing = {"lang": lang, "under": under, "type": type, "label": label}
    try:
        remote = RemoteIsh(settings)
        if kind == LISTED[0]:
            given: dict[str, object] = {
                name: list(value) if isinstance(value, tuple) else value
                for name, value in narrowing.items()
                if value
            }
            text = remote.read("list_chunks", given | {"format": settings.format})
            if on_terminal(settings.format):
                text = plain(text)
        else:
            entries = remote.narrowed_entries(kind, **narrowing)
            text = "\n".join(listing_lines(entries))
    except Exception as exc:
        return _failed(exc)
    if text:
        sys.stdout.write(f"{text}\n")
        sys.stdout.flush()
    sys.stderr.write(f"{versions(remote.version, remote.host)}\n")
    return 0


def search(
    settings: Settings,
    query: str,
    *,
    lang: Sequence[str] = (),
    under: str = "",
    type: Sequence[str] = (),
    label: Sequence[str] = (),
) -> int:
    """Print the results of the server for *query*. Return an exit code.

    Keep stdout for the results, and name the server on stderr, so a
    reader knows that the lines are not from a tree of this machine.
    """
    try:
        remote = RemoteIsh(settings)
        lines = remote.search(query, lang=lang, under=under, type=type, label=label)
        if on_terminal(settings.format):
            lines = plain(lines)
    except Exception as exc:
        return _failed(exc)
    if lines:
        sys.stdout.write(f"{lines}\n")
        sys.stdout.flush()
    line = versions(remote.version, remote.host)
    if resolve_color(settings.color, sys.stderr):
        from ish.interfaces.cli.terminal import grey

        line = grey(line)
    sys.stderr.write(f"{line}\n")
    return 0


def ask(
    settings: Settings,
    question: str,
    *,
    brief: bool = False,
    lang: Sequence[str] = (),
    under: str = "",
    type: Sequence[str] = (),
    label: Sequence[str] = (),
    follow_up: str = "ish remote chat --continue",
    copy: bool = False,
    overrides: Mapping[str, Any] | None = None,
) -> int:
    """Answer *question* from the chunks of the server. Return an exit code.

    Return 0 when the documents answer it, 2 when they do not, and 3 for
    an answer from the sources beside a tree with no index on the server,
    as an answer from a local tree does. Show the text of such an answer
    on stderr. Show each step on stderr while the
    models work. End with the table of seconds and tokens, which names
    the server. Return 130 on Ctrl-C, with no traceback. Keep the
    answer, and name *follow_up*, the line that goes on with it. With
    *copy*, copy the answer, and with ``ask_actions``, wait for a key as
    ``ish ask`` does. ``c`` goes on in the chat of the server, with the
    filters of the question and the *overrides* of the line.
    """
    ticker = Ticker()
    try:
        remote = RemoteIsh(settings)
        answer, text, sources = answered(
            settings,
            remote,
            question,
            ticker,
            brief=brief,
            lang=lang,
            under=under,
            type=type,
            label=label,
        )
    except KeyboardInterrupt:
        ticker.stop()
        sys.stderr.write("ish: interrupted\n")
        return 130
    except Exception as exc:
        ticker.stop()
        return _failed(exc)
    finally:
        ticker.stop()
    usage = format_usage(
        answer_usage(answer), versions=versions(remote.version, remote.host)
    )
    show_answer(
        settings,
        text,
        usage,
        brief=brief,
        footer=answer_footer(answer),
        sources=sources,
    )
    if answer.note:
        log.warning("%s", answer.note)
    then = after_answer(
        settings,
        remote,
        question,
        answer,
        brief=brief,
        copy=copy,
        follow_up=follow_up,
    )
    if then == actions.GO_ON:
        narrowing = {"lang": lang, "under": under, "type": type, "label": label}
        return chat(
            settings,
            narrowing=narrowing,
            go_on=True,
            follow_up=follow_up,
            overrides=overrides,
        )
    if then == actions.STOPPED:
        return 130
    if not answer.covered:
        return 2
    return PARTIAL if answer.note and not answer.complete else 0


def mcp(settings: Settings) -> int:
    """Serve ``search_code`` and ``ask`` on stdio for the tree of the server.

    Import the server here, so a search of a server loads none of it.
    Keep stdout for the protocol. Return an exit code.
    """
    from ish import bootstrap
    from ish.interfaces.mcp.remote import RemoteTools
    from ish.interfaces.mcp.server import (
        AGENT_INSTRUCTIONS,
        SERVER_NAME,
        client_meta,
        installed_version,
    )
    from ish.interfaces.mcp.transport import StdioTransport
    from ish.interfaces.protocol import Server
    from ish.interfaces.signals import terminated_as_interrupt
    from ish.programs import parent_watched

    try:
        # An editor can wait for hours before its first question, and an
        # update of ish can move a module in that time.
        bootstrap.load_readers()
        tools = RemoteTools(settings)
    except Exception as exc:
        return _failed(exc)
    log.info("Serving the tree of %s", tools.host)
    server = Server(
        SERVER_NAME,
        installed_version(),
        tools.tools(),
        AGENT_INSTRUCTIONS,
        client_meta(settings),
    )
    # On SIGTERM, the answer under way stops the model it runs. The
    # server also ends when its editor goes away.
    with terminated_as_interrupt():
        try:
            with parent_watched():
                server.serve_on(StdioTransport(sys.stdin, sys.stdout))
        except KeyboardInterrupt:
            log.info("Interrupted")
    return 0


def login(settings: Settings, method: str = "", user: str = "") -> int:
    """Sign in to the server, and keep its login token. Return an exit code.

    Start the one method the server offers, or the one *method* names.
    Ask for the method when the server offers several and stdin is a
    terminal. Ask for the user name unless *user* gives it, and for the
    password always, with no echo. Send no password over plain http to
    another machine. Keep no password.
    """
    import getpass

    from ish import bootstrap

    try:
        desk = bootstrap.build_login(settings)
        methods = desk.methods()
    except Exception as exc:
        return _failed(exc)
    if not methods:
        log.error(
            "%s offers no sign-in. Ask its operator for a token, and set %s.",
            desk.host,
            named_servers.token_variable(
                MCP_TOKEN_ENV_VAR,
                named_servers.name_of(settings.remote, settings.remotes),
            ),
        )
        return 1
    chosen = _method(desk.host, methods, method)
    if not chosen:
        return 1
    problem = desk.password_problem()
    if problem:
        log.error("%s", problem)
        return 1
    host = plain_line(desk.host)
    try:
        name = user.strip() or input(f"User name at {host}: ").strip()
        if not name:
            log.error("Give a user name.")
            return 1
        password = getpass.getpass(f"Password of {plain_line(name)} at {host}: ")
    except (EOFError, KeyboardInterrupt):
        sys.stderr.write("\nish: no sign-in\n")
        return 130
    try:
        signed = desk.sign_in(chosen, name, password)
    except Exception as exc:
        return _failed(exc)
    finally:
        del password
    who = plain_line(signed.user)
    sys.stderr.write(f"Signed in to {host} as {who} until {_moment(signed.expires)}.\n")
    return 0


def _method(host: str, methods: list[str], asked: str) -> str:
    """Return the sign-in method to start, or an empty text after an error."""
    if asked:
        if asked in methods:
            return asked
        log.error(
            "%s offers no sign-in method %r. It offers: %s.",
            host,
            asked,
            ", ".join(methods),
        )
        return ""
    if len(methods) == 1:
        return methods[0]
    offered = ", ".join(methods)
    if not sys.stdin.isatty():
        log.error(
            "%s offers several sign-in methods: %s. Give --method NAME.", host, offered
        )
        return ""
    prompt = plain_line(f"Sign-in method at {host} ({offered}): ")
    answer = input(prompt).strip()
    if answer in methods:
        return answer
    log.error("%r is not a sign-in method of %s. It offers: %s.", answer, host, offered)
    return ""


def logout(settings: Settings) -> int:
    """Delete the login token of the server on this machine. Return an exit code."""
    from ish import bootstrap

    try:
        desk = bootstrap.build_login(settings)
        removed = desk.sign_out()
    except Exception as exc:
        return _failed(exc)
    if removed:
        sys.stderr.write(f"Signed out of {desk.host}.\n")
    else:
        sys.stderr.write(f"No login token of {desk.host} is kept here.\n")
    return 0


def chat(
    settings: Settings,
    *,
    full: bool = False,
    narrowing: Mapping[str, object] | None = None,
    go_on: bool = False,
    follow_up: str = "",
    overrides: Mapping[str, Any] | None = None,
    question: str = "",
) -> int:
    """Chat about the tree of the server, until the person ends it.

    The server returns chunks, and the model of this machine writes each
    reply. The history of the chat stays on this machine. *narrowing*
    holds the filters of the line, which every question sends. With
    *go_on*, go on with the last chat kept of the server. *follow_up* is
    the line that goes on with the chat later. The window asks *question*
    when it opens.

    The person can go on in a tree of this machine, under the *overrides*
    of the line. A filter of the line is for the server, so it does not
    go along.
    """
    from ish.interfaces.cli import chat as loop
    from ish.interfaces.cli import opening

    try:
        remote = RemoteIsh(opening.for_chat(settings))
    except Exception as exc:
        return _failed(exc)
    options = {
        name: value for name, value in (overrides or {}).items() if name not in _FILTERS
    }
    places = opening.places(
        Opened(remote, narrowing or {}), settings, options, chat=True
    )
    try:
        return loop.run(
            remote,
            settings,
            full=full,
            terminal=loop.on_a_terminal(),
            narrowing=narrowing,
            go_on=go_on,
            follow_up=follow_up,
            where="server",
            config=options.get(CONFIG_OPTION),
            question=question,
            places=places,
        )
    finally:
        places.close()


def _moment(seconds: float) -> str:
    """Return the moment *seconds* after the epoch, in UTC, to the minute."""
    import datetime

    moment = datetime.datetime.fromtimestamp(seconds, datetime.UTC)
    return f"{moment:%Y-%m-%d %H:%M} UTC"


def _failed(exc: Exception) -> int:
    """Report *exc* in one line, and return the exit code of a failure."""
    log.error("%s", exc)
    log.debug("Traceback:", exc_info=True)
    return 1


def _server_first(words: Sequence[str]) -> str:
    """Return the name of a server that starts the line, or "" for none.

    The name stands before a command, so a line that starts with a query
    and no command still gets the error that names the command.
    """
    if len(words) < 2 or words[0] in COMMANDS or words[0].startswith("-"):
        return ""
    return words[0] if words[1] in COMMANDS else ""


def main(argv: list[str] | None = None) -> int:
    """Run the remote program from the command line. Return an exit code.

    Accept *argv* for testability. Default to ``sys.argv[1:]``.
    """
    # An option may stand between the command and its text, or after both.
    words = list(sys.argv[1:] if argv is None else argv)
    server = _server_first(words)
    if server:
        del words[0]
    command = words[0] if words and words[0] in COMMANDS else ""
    parser = build_parser(command)
    args = parser.parse_intermixed_args(words)
    if server:
        if args.remote:
            parser.error(f"give the server once: {server} or --url")
        args.remote = server
    overrides = {name: getattr(args, name) for name in OPTIONS}
    overrides[CONFIG_OPTION] = args.config
    setup_logging(color=False)
    try:
        settings = load_settings(overrides, start=Path.cwd())
    except Exception as exc:
        # The settings did not say how to log, so report and stop.
        print(plain(f"ish: {exc}"), file=sys.stderr)
        return 1
    setup_logging(verbosity=settings.verbosity, color=resolve_color(settings.color))
    # A tree that named the server would choose where the token goes.
    for path in tree_files_naming_a_server(Path.cwd(), config=args.config):
        log.warning(
            "Ignore remote in %s. A file in a tree does not name a server. "
            "Give --url, set %s, or set remote in %s.",
            path,
            REMOTE_ENV_VAR,
            user_config_path(),
        )

    problem = _problem(args, settings)
    if server and not settings.remotes:
        problem = (
            f"No server has the name {server!r}. Give a server a name with "
            f"remotes in {user_config_path()}."
        )
    if problem:
        log.error("%s", problem)
        if not settings.remote and not settings.remotes:
            from ish.interfaces.cli import setup

            setup.offer("server")
        return 1
    # A filter travels only from this line. A filter in a config file of
    # this machine is for a tree of this machine.
    narrowing = {
        "lang": tuple(args.lang or ()),
        "under": args.under or "",
        "type": tuple(args.type or ()),
        "label": tuple(args.label or ()),
    }
    if args.command == MCP:
        return mcp(settings)
    if args.command == LOGIN:
        return login(settings, args.method, args.user)
    if args.command == LOGOUT:
        return logout(settings)
    # The line that goes on with a chat, as this line named the server.
    follow_up = continue_line(server=True, url=args.remote or "", config=args.config)
    if args.command == CHAT:
        return chat(
            settings,
            full=args.full,
            narrowing=narrowing,
            go_on=args.continue_chat,
            follow_up=follow_up,
            overrides=overrides,
        )
    if args.command == ASK:
        return ask(
            settings,
            args.words[0],
            brief=args.brief,
            follow_up=follow_up,
            copy=args.copy,
            overrides=overrides,
            **narrowing,
        )
    if args.command == LIST:
        kind = args.words[0] if args.words else LISTED[0]
        return listing(settings, kind, **narrowing)
    return search(settings, args.words[0], **narrowing)

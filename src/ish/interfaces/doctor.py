"""Check what ish needs on this machine, and say how to fix what is wrong.

``ish doctor`` prints the checks, and the Embedder and Health cards of
the Trees view of the GUI show them. Each check reads a state and
changes nothing: it builds no index, pulls no model, and asks a
language model nothing. A check that cannot run says why, and the next
one runs. A finding that one command of ish fixes with no prompt names
that command, and ``repair()`` runs it.
"""

import shlex
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ish import bootstrap, programs
from ish.application import named_servers
from ish.application.freshness import ago
from ish.application.ports.vector_store import StoreTooNew, StoreUnreadable
from ish.domain.address import shown_url
from ish.interfaces import heartbeat, processes, updates
from ish.interfaces import install as installs
from ish.interfaces import service as services
from ish.settings import (
    ConfigError,
    Settings,
    load_settings,
    option_names,
    project_configs,
    user_config_path,
)

OK = "ok"
WARN = "warn"
FAIL = "fail"
INFO = "info"

# The area of the check of the embedding backend, which the GUI shows
# in a card of its own.
EMBEDDER = "Embedder"

# The order of the levels, worst last, for the summary of a report.
LEVELS = (INFO, OK, WARN, FAIL)

# The area of the report for each client that ish install copies.
CLIENT_AREAS = {
    "completion": "Completion",
    "nvim": "Neovim",
    "vscode": "VS Code",
    "claude": "Claude Code",
}


@dataclass(frozen=True, slots=True)
class Check:
    """One finding: where, how it stands, what it found, and how to fix it.

    *repair* holds the words after ``ish`` of a command that fixes the
    finding with no prompt and no choice, or nothing when the fix needs
    a person.
    """

    area: str
    level: str
    detail: str
    fix: str = ""
    repair: tuple[str, ...] = ()


# The repair of a newer ish.
UPDATE = ("update",)


def _way_out(exc: StoreUnreadable) -> str:
    """Return the fix of an index that this ish cannot read.

    The text of an older or a damaged index names its own way out.
    """
    return "Run: ish update" if isinstance(exc, StoreTooNew) else ""


# Run the command line of ish with the interpreter of this process, so
# a repair reaches the install that runs it.
_ISH = "import sys; from ish.interfaces.cli import run; sys.exit(run())"

Run = Callable[..., subprocess.CompletedProcess]


def repair(words: Sequence[str], run: Run | None = None) -> bool:
    """Run ``ish`` with *words*, with no input. Return True when it worked.

    ``-P`` runs no module of the working directory, which can be a tree.
    """
    try:
        done = (run or programs.run)(
            [sys.executable, "-P", "-c", _ISH, *words],
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False
    return done.returncode == 0


def version() -> str:
    """Return the installed version of ish, or ``unknown`` for a source tree."""
    return updates.version()


def check_version(
    settings: Settings, find: Callable[[bool], Any] | None = None
) -> list[Check]:
    """Name the version of ish, and say when a newer one is out.

    Ask PyPI at most once a day, as the window does, and only when
    ``check_updates`` is on.
    """
    report = [Check("ish", INFO, f"ish {version()}")]
    found = (find or updates.available)(settings.check_updates)
    if found is not None:
        detail = f"ish {found.latest} is out, and this is {found.current}."
        fixed = UPDATE if found.command and not found.pinned else ()
        report.append(Check("ish", WARN, detail, found.advice(), fixed))
    return report


def check_config(start: Path) -> list[Check]:
    """Check that each config file reads, and name each key it does not know.

    A key no option has is ignored with a warning on every run. An older
    ish also warns about a key that a newer one added.
    """
    known = set(option_names())
    found: list[Check] = []
    for path in [user_config_path(), *project_configs(start)]:
        if not path.is_file():
            continue
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            found.append(Check("Config", FAIL, f"{path}: {exc}", "Fix the TOML."))
            continue
        unknown = sorted(set(raw) - known)
        if unknown:
            found.append(
                Check(
                    "Config",
                    WARN,
                    f"{path} sets keys no option has: {', '.join(unknown)}",
                    "Remove them, or install the ish that knows them.",
                )
            )
        else:
            found.append(Check("Config", OK, f"{path} reads."))
    try:
        load_settings(start=start)
    except ConfigError as exc:
        found.append(Check("Config", FAIL, str(exc), "Fix the value it names."))
    return found or [Check("Config", INFO, "No config file. ish uses its defaults.")]


def _at(backend: Any) -> str:
    """Return the words that say which daemon *backend* asks, if it asks one."""
    host = getattr(backend, "host", "")
    return f" at {shown_url(host)}" if host else ""


def check_embedder(
    settings: Settings,
    build: Callable[[Settings], Any] = bootstrap.build_embedder,
    clock: Callable[[], float] = time.monotonic,
) -> list[Check]:
    """Check that the embedding backend answers a query, and how fast.

    Build it with ``ollama_pull`` off, so a check never starts a download
    of minutes.
    """
    try:
        embedder = build(replace(settings, ollama_pull=False))
        begun = clock()
        embedder.embed_query("ish doctor")
        took = (clock() - begun) * 1000
    except Exception as exc:
        return [
            Check(
                EMBEDDER,
                FAIL,
                f"{settings.embedder}: {exc}",
                "Do what the error says. If it names no step, start the "
                "backend and pull its model.",
                ("setup", "embedding"),
            )
        ]
    name = getattr(embedder, "model_name", settings.embedder)
    answers = f"{name}{_at(embedder)} answers a query in {took:.0f} ms."
    return [Check(EMBEDDER, OK, answers)]


def check_language_model(
    settings: Settings,
    build: Callable[[Settings], Any] = bootstrap.build_language_model,
) -> list[Check]:
    """Check that a language model is set, allowed, and can run here."""
    if not settings.language_model:
        return [
            Check(
                "Language model",
                INFO,
                "None is set, so ish answers no question.",
                "Set language_model and allowed_language_models "
                "in the config file of the user.",
            )
        ]
    try:
        model = build(settings)
    except Exception as exc:
        return [Check("Language model", FAIL, str(exc), "Fix what it names.")]
    name = getattr(model, "model_name", settings.language_model)
    detail = f"{settings.language_model}: {name}{_at(model)}"
    return [Check("Language model", OK, detail)]


def check_extensions(
    settings: Settings,
    describe: Callable[[Settings], Sequence[bootstrap.Extension]] = (
        bootstrap.describe_extensions
    ),
) -> list[Check]:
    """Name what each package of ``extensions`` gives, and what did not load.

    With no package named, give no line.
    """
    report = []
    for extension in describe(settings):
        given = [f"the language {name}" for name in extension.languages]
        given += [f"the source kind {kind}" for kind in extension.kinds]
        if given:
            detail = f"{extension.name} gives {' and '.join(given)}."
            report.append(Check("Extensions", OK, detail))
        elif not extension.problems:
            report.append(
                Check(
                    "Extensions",
                    WARN,
                    f"{extension.name} gives no parser and no file source.",
                    "Remove it from extensions, or install a version that has some.",
                )
            )
        report += [
            Check(
                "Extensions",
                WARN,
                problem,
                "Install or update the package beside ish, or remove it from "
                "extensions.",
            )
            for problem in extension.problems
        ]
    return report


def check_index(path: Path, session: Any) -> list[Check]:
    """Say what the stored index of the tree at *path* holds.

    Report the tree itself, as the session does. An indexed source
    beside it is not its index, and the text of a tree with none comes
    from the session. Name each index that a search leaves out, because this
    ish cannot read it, also beside others that answer.
    """
    try:
        status = session.status()
        unread = session.unread()
    except StoreUnreadable as exc:
        return [Check("Index", FAIL, str(exc), _way_out(exc))]
    except Exception as exc:
        return [
            Check(
                "Index",
                FAIL,
                f"{path}: {exc}",
                "Refresh the index.",
                ("index", str(path)),
            )
        ]
    left_out = [Check("Index", FAIL, unread)] if unread else []
    if not status["chunks"]:
        return [
            *left_out,
            Check(
                "Index",
                WARN,
                status["missing"] or f"{path}: the index holds no chunk.",
                "Or press Refresh in the Trees view of the GUI.",
                ("index", str(path)),
            ),
        ]
    detail = f"{path}: {status['chunks']} chunks in {status['files']} files."
    return [*left_out, Check("Index", OK, detail)]


def check_servers(
    found: Callable[[], Sequence[heartbeat.Status]] = heartbeat.statuses,
    clock: Callable[[], float] = time.time,
    held: Callable[[Path], int] | None = None,
) -> list[Check]:
    """Name each ish-daemon that runs, what it does, and when it last finished.

    Warn for a tree whose last refresh finished with no chunk stored. A
    server that finds nothing to index still reads as alive, so only the
    count shows that a search of the tree finds nothing. Warn for a server
    that leaves an index as it is, with its reason. Say when the last round of
    a server did not refresh each index, because no client sees that. A server
    that keeps no path writes no status, so only its lock shows it.
    """
    now = clock()
    live = [s for s in found() if s.fresh(now)]
    if not live and services.daemon_runs():
        return [
            Check(
                "Servers",
                INFO,
                "An ish-daemon runs, and ish finds no status of a path that it keeps. "
                "A client refreshes the index itself.",
                "To see each path of the list, run: ish watch",
            )
        ]
    if not live:
        return [
            Check(
                "Servers",
                INFO,
                "No ish-daemon runs. A client refreshes the index itself.",
                "Run: ish watch PATH, then ish install service",
            )
        ]
    count = held or _held
    checks = []
    for status in live:
        doing = status.refreshing or "waiting"
        last = (
            f", last refresh {ago(now - status.last_finished)} ago"
            if status.last_finished
            else ""
        )
        named = f"ish-daemon {status.pid}: {status.tree}"
        try:
            empty = (
                status.last_finished
                and not status.refreshing
                and not count(status.tree)
            )
        except StoreUnreadable as exc:
            checks.append(Check("Servers", FAIL, f"{named}. {exc}", _way_out(exc)))
            continue
        if empty:
            checks.append(
                Check(
                    "Servers",
                    WARN,
                    f"{named} holds no chunk after its last refresh.",
                    f"Run: ish list chunks {status.tree}, to see what a scan "
                    "finds, and read the log of the service.",
                )
            )
            continue
        if status.left:
            checks.append(
                Check(
                    "Servers",
                    WARN,
                    f"{named}, {doing}. It leaves an index as it is, and each "
                    f"client refreshes that index itself. The daemon says: "
                    f"{' '.join(status.left.values())}",
                    "Stop the daemon, and start it again from an ish that is not "
                    "older and has each package of extensions.",
                )
            )
            continue
        if status.incomplete:
            checks.append(
                Check(
                    "Servers",
                    INFO,
                    f"{named}, {doing}{last}. "
                    "Its last round did not refresh each index.",
                    "Another program writes the index, or the daemon cannot "
                    "refresh it. Read the log of the daemon.",
                )
            )
            continue
        checks.append(Check("Servers", OK, f"{named}, {doing}{last}"))
    return checks


# The area of the check of the ish-mcp processes.
MCP = "ish-mcp"


def check_mcp(
    found: Callable[[], Sequence[processes.McpProcess] | None] = (
        processes.mcp_processes
    ),
    kept: Callable[[Path], bool] | None = None,
) -> list[Check]:
    """Name each ish-mcp of the user: its host, its age, and its memory.

    Warn for one whose host is gone: nothing will stop it. When two or
    more read one tree that exists and that no ish-daemon keeps, each
    walks the tree on its own, so suggest the service. Show each path
    so that any output takes it, and quote it in a command.
    """
    listed = found()
    if listed is None:
        return [
            Check(
                MCP,
                INFO,
                f"ish doctor lists no ish-mcp on {sys.platform}, "
                "only on Linux and macOS.",
            )
        ]
    if not listed:
        return [Check(MCP, INFO, "No ish-mcp runs.")]
    report = []
    readers: dict[Path, int] = {}
    for server in listed:
        detail = _described(server)
        if server.orphan:
            report.append(
                Check(
                    MCP, WARN, f"{detail}. Its host is gone.", f"Run: kill {server.pid}"
                )
            )
        else:
            report.append(Check(MCP, OK, detail))
        if server.tree is not None and not server.http:
            readers[server.tree] = readers.get(server.tree, 0) + 1
    is_kept = kept or _kept
    for tree, count in sorted(readers.items()):
        if count < 2 or not tree.is_dir() or is_kept(tree):
            continue
        named = processes.shown(tree)
        fix = (
            f"Run: ish watch {shlex.quote(named)}, then ish install service"
            if named == str(tree)
            else "Add the tree with ish watch, then run: ish install service"
        )
        report.append(
            Check(
                MCP,
                INFO,
                f"{count} ish-mcp read {named}, and no ish-daemon keeps it, "
                "so each of them refreshes it.",
                fix,
            )
        )
    return report


def _described(server: processes.McpProcess) -> str:
    """Return one ish-mcp as a line: the pid, the host, the age, and the memory."""
    host = "over HTTP" if server.http else f"of {server.host or 'no host'}"
    days = server.age / 86400
    age = f"{days:.0f} d" if days >= 2 else ago(server.age)
    text = f"ish-mcp {server.pid} {host}, {age} old, {server.rss / 2**20:.0f} MB"
    if server.cpu is not None:
        text += f", {server.cpu:.1f} s of CPU"
    if server.tree is not None:
        text += f", in {processes.shown(server.tree)}"
    return text


def _kept(tree: Path) -> bool:
    """Return True when a live ish-daemon keeps *tree* current."""
    repository, _checkout = bootstrap.repository_identity(tree)
    return heartbeat.find(tree, repository) is not None


def _held(tree: Path) -> int:
    """Return how many chunks the stored indexes of *tree* hold, read only."""
    from ish.interfaces.python.api import Ish

    with Ish(tree, settings=load_settings(start=tree)) as session:
        return session.held()


def check_remote(
    settings: Settings, connect: Callable[[Settings], Any] | None = None
) -> list[Check]:
    """Check that each server that is set answers, and compare its version."""
    found = named_servers.servers(settings.remote, settings.remotes)
    if not found:
        # A remote that is no URL is a mistake, which the client explains.
        if settings.remote:
            return _check_server(settings, connect)
        return [
            Check("Remote", INFO, "No server is set.", "Set remote, if you use one.")
        ]
    return [
        check
        for server in found
        for check in _check_server(replace(settings, remote=server.url), connect)
    ]


def _check_server(
    settings: Settings, connect: Callable[[Settings], Any] | None
) -> list[Check]:
    """Check that the server at ``remote`` answers, and compare its version."""
    named = named_servers.name_of(settings.remote, settings.remotes)
    try:
        remote = (connect or _remote_session)(settings)
        remote.read("index_status", {})
    except Exception as exc:
        return [
            Check(
                "Remote",
                FAIL,
                f"{named or settings.remote}: {exc}",
                f"Sign in with: {named_servers.login_line(named)}",
            )
        ]
    theirs, mine = remote.version, version()
    if theirs and theirs != mine:
        return [
            Check(
                "Remote",
                WARN,
                f"{remote.host} runs ish {theirs}, and this machine {mine}.",
                "Update the side that is behind.",
            )
        ]
    return [Check("Remote", OK, f"{remote.host} answers, ish {theirs or mine}.")]


def check_service(manager: Any = None) -> list[Check]:
    """Say whether ish daemon runs as a service, and which paths it keeps."""
    try:
        state = (manager or bootstrap.build_service_manager()).state()
        trees = services.watched()
    except Exception as exc:
        return [Check("Service", WARN, f"Cannot read the service: {exc}")]
    named = f"{len(trees)} paths in watch_trees" if trees else "no path in watch_trees"
    if state.installed and not state.enabled:
        return [
            Check(
                "Service",
                WARN,
                f"The service does not start at login, {named}.",
                "Run: ish install service",
                ("install", "service"),
            )
        ]
    if state.running:
        return [Check("Service", OK, f"ish-daemon runs as a service, {named}.")]
    if state.installed:
        return [
            Check(
                "Service",
                WARN,
                f"The service is installed and stopped, {named}.",
                "Run: ish service start"
                if trees
                else "Run: ish watch PATH, then ish service start",
                ("service", "start") if trees else (),
            )
        ]
    return [
        Check(
            "Service",
            INFO,
            "ish daemon does not run as a service.",
            "Run: ish watch PATH, then ish install service",
        )
    ]


def check_clients(targets: Sequence[Any] | None = None) -> list[Check]:
    """Say whether each client ish install set up is current, and in use.

    A client that is not installed gives no line: ``ish install`` lists
    those. An update of ish leaves the copies as they were, so a copy
    can be older than the ish that reads this. A completion can also be
    in a folder that the shell does not read.
    """
    report = []
    found = targets or (
        installs.Completion(),
        installs.Nvim(),
        installs.Vscode(),
        installs.Claude(),
    )
    for target in found:
        state = target.state()
        if not state.installed:
            continue
        area = CLIENT_AREAS.get(target.name, target.name)
        if state.settled:
            report.append(Check(area, OK, f"Installed: {state.detail}."))
        elif state.current:
            report.append(
                Check(
                    area,
                    WARN,
                    f"Installed in {state.detail}, but {state.unused}.",
                    f"Run: ish install {target.name}, and do what it says",
                )
            )
        else:
            report.append(
                Check(
                    area,
                    WARN,
                    f"The files in {state.detail} are not the ones this ish ships.",
                    f"Run: ish install {target.name}",
                    ("install", target.name),
                )
            )
    return report


def _remote_session(settings: Settings) -> Any:
    """Return the session of the server, imported only when a server is set."""
    from ish.interfaces.python.remote import RemoteIsh

    return RemoteIsh(settings)


def run(
    path: Path,
    session: Any,
    *,
    checks: Mapping[str, Callable[[], list[Check]]] | None = None,
) -> list[Check]:
    """Run every check for the tree at *path*, in the order a person reads them.

    *session* is the ``Ish`` of the tree. A caller may give *checks* in
    place of the default ones.
    """
    settings = session.settings
    chosen = checks or {
        "version": lambda: check_version(settings),
        "config": lambda: check_config(path),
        "embedder": lambda: check_embedder(settings),
        "language model": lambda: check_language_model(settings),
        "extensions": lambda: check_extensions(settings),
        "index": lambda: check_index(path, session),
        "servers": check_servers,
        "mcp": check_mcp,
        "service": check_service,
        "clients": check_clients,
        "remote": lambda: check_remote(settings),
    }
    report: list[Check] = []
    for name, check in chosen.items():
        try:
            report.extend(check())
        except Exception as exc:
            report.append(Check(name.capitalize(), FAIL, f"The check failed: {exc}"))
    return report


def worst(report: Sequence[Check]) -> str:
    """Return the worst level of *report*."""
    return max((c.level for c in report), key=LEVELS.index, default=INFO)

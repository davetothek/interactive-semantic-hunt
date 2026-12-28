"""Check what ish needs on this machine, and say how to fix what is wrong.

``ish doctor`` prints the checks, and the Embedder and Health cards of
the Trees view of the GUI show them. Each check reads a state and
changes nothing: it starts no daemon, builds no index, pulls no model, and
asks a language model nothing. A check that cannot run, or that gives no answer
in time, says why, and the next one runs. A finding that one command of ish
fixes with no prompt names that command, and ``repair()`` runs it.
"""

import functools
import os
import shlex
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ish import bootstrap, programs
from ish.application import named_servers
from ish.application.freshness import (
    AGAIN,
    FROM_THE_ENVIRONMENT,
    Freshness,
    Heard,
    State,
    ago,
    freshness_of,
    index_here,
    no_daemon,
    old_service,
)
from ish.application.ports.daemon import (
    Absence,
    DaemonState,
    NoDaemon,
    ProblemKind,
    TreeState,
)
from ish.application.ports.vector_store import StoreTooNew, StoreUnreadable
from ish.application.problems import text_of
from ish.domain.address import shown_url
from ish.domain.release import newer
from ish.interfaces import install as installs
from ish.interfaces import processes, updates
from ish.interfaces.processes import Role, shown
from ish.interfaces.vocabulary import index_line, starter_words, words_of_freshness
from ish.paths import folder_gone
from ish.settings import (
    ConfigError,
    Settings,
    index_settings,
    load_settings,
    may_be_config,
    note_unheeded,
    option_names,
    project_configs,
    unheeded,
    unheeded_by_the_daemon,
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


OPEN_SECONDS = 20.0
"""How long the tree, its config files, and the list of the indexes have to answer."""

CHECK_SECONDS = 60.0
"""How long one check has. A backend can load its model for the first query."""

TREE_SECONDS = 10.0
"""How long all the watched trees have together, each on a thread of its own."""


class NoAnswer(Exception):
    """Report work that gave no answer in time, such as on a disk that is away."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"it gave no answer in {seconds:g} s")


def _begin[T](work: Callable[[], T]) -> "Future[T]":
    """Do *work* on a thread that does not hold the process open."""
    done: Future[T] = Future()

    def run() -> None:
        try:
            done.set_result(work())
        except BaseException as exc:
            done.set_exception(exc)

    threading.Thread(target=run, name="ish-check", daemon=True).start()
    return done


def within[T](seconds: float, work: Callable[[], T]) -> T:
    """Return what *work* gives. Raise ``NoAnswer`` when it needs more than *seconds*.

    The work goes on then, because nothing ends a read of a disk that is away.
    """
    return _answer(_begin(work), seconds)


def _answer[T](done: "Future[T]", seconds: float) -> T:
    try:
        return done.result(max(0.0, seconds))
    except TimeoutError:
        # The work can raise this error too, such as for a socket.
        if done.done():
            raise
        raise NoAnswer(seconds) from None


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


# The cure for a config file that does not open.
UNREADABLE = "Let your user read the file and open its folder."


def check_config(start: Path) -> list[Check]:
    """Check that each config file reads, and name each key it does not know.

    A key no option has is ignored with a warning on every run. An older
    ish also warns about a key that a newer one added.
    """
    known = set(option_names())
    found: list[Check] = []
    for path in [user_config_path(), *project_configs(start)]:
        if not may_be_config(path):
            continue
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            found.append(Check("Config", FAIL, f"{path}: {exc}", UNREADABLE))
            continue
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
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
        unread = isinstance(exc.__cause__, OSError)
        fix = UNREADABLE if unread else "Fix the value it names."
        found.append(Check("Config", FAIL, str(exc), fix))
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


@dataclass(frozen=True, slots=True)
class Asked:
    """What the daemon said of itself, or why none answered.

    *old_service* is the one of ``Daemon.old_service``.
    """

    state: DaemonState | None = None
    absent: NoDaemon | None = None
    old_service: str | None = None

    def heard(self, now: float) -> Heard:
        """Return the same as a session keeps it."""
        states = () if self.state is None else self.state.trees
        return Heard(now, {state.tree: state for state in states}, self.absent)

    def by_hand(self, tree: Path) -> str:
        """Return how to index *tree* with no daemon.

        Return "" when nobody may write the index directory. No command helps then,
        and the check of the daemon names the directory.
        """
        absent = self.absent
        if absent is not None and absent.kind is Absence.UNSTARTED:
            if absent.fields.get("obstacle") == "denied":
                return ""
        return index_here(shlex.quote(shown(tree)))


def ask_daemon(settings: Settings) -> Asked:
    """Ask the daemon that writes the indexes of *settings* for its state.

    Start none, and end none. When none runs, say whether a program can start one,
    as far as a look tells that makes no file.
    """
    daemon = bootstrap.build_daemon(settings)
    try:
        state = daemon.status()
    except NoDaemon as exc:
        absent = exc
    else:
        return Asked(state, old_service=daemon.old_service)
    finally:
        daemon.close()
    if absent.kind is Absence.NONE:
        try:
            if not bootstrap.build_starter(settings).allowed:
                absent = NoDaemon(Absence.NEVER)
            elif (closed := bootstrap.closed_to_a_daemon()) is not None:
                fields = {"obstacle": "denied", "path": str(closed)}
                absent = NoDaemon(Absence.UNSTARTED, fields)
        except ConfigError as exc:
            absent = NoDaemon(Absence.UNSTARTED, {"said": str(exc)})
    return Asked(absent=absent)


DAEMON = "Daemon"

# The absences that end when the next program uses an index.
STARTS_AGAIN = (Absence.NONE, Absence.STOPPING)

# The absences that need no fix. With the last one, the person wants no daemon.
NORMAL = (*STARTS_AGAIN, Absence.NEVER)

# The absences that the log of the daemon can explain.
IN_THE_LOG = (Absence.LOST, Absence.UNREACHABLE, Absence.SILENT)


def check_daemon(
    asked: Asked,
    clock: Callable[[], float] = time.time,
    prefix: Path = Path(sys.prefix),
) -> list[Check]:
    """Say which ish daemon runs, or why none answers.

    Name a daemon of another release or of another install, because its packages
    decide what an index holds.
    """
    if asked.absent is not None:
        said, kind = no_daemon(asked.absent), asked.absent.kind
        fix = ""
        if kind is Absence.NONE:
            said += " A program that uses an index starts one."
            fix = "If none runs after that, start one in this terminal: ish daemon"
        elif kind in IN_THE_LOG:
            log = shown(bootstrap.daemon_log_file())
            fix = f"The log of a daemon that ish starts is {log}"
        return [Check(DAEMON, INFO if kind in NORMAL else WARN, said, fix)]
    state = asked.state
    assert state is not None
    age = ago(max(0.0, clock() - state.started))
    detail = (
        f"ish daemon {state.version} runs, process {state.pid}, started {age} ago by "
        f"{starter_words(state.started_by)}, from {shown(state.prefix)}."
    )
    if state.log is not None:
        detail += f" Its log is {shown(state.log)}"
    report = [Check(DAEMON, OK, detail)]
    mine = version()
    # The check of the service names an older service.
    if asked.old_service is None and (state.version, state.prefix) != (mine, prefix):
        ahead = newer(state.version, mine)
        report.append(
            Check(
                DAEMON,
                WARN if ahead else INFO,
                f"The daemon is ish {state.version} in {shown(state.prefix)}, and "
                f"this is ish {mine} in {shown(prefix)}. The packages of the "
                "daemon decide what an index holds.",
                "Update this ish, or use the other one."
                if ahead
                else f"To use this one, run: {_restart(state)}",
            )
        )
    return report


def _restart(state: DaemonState) -> str:
    """Return the commands that let this ish run the daemon in place of *state*."""
    if state.started_by == "service":
        return "ish uninstall service, and then: ish install service"
    return "ish daemon restart"


TREE = "Tree"

# How a tree stands for each state of its index. A daemon that runs, or that the next
# program starts, does the work of the others by itself.
TREE_LEVELS = {State.CURRENT: OK, State.LEFT: WARN, State.FAILED: WARN}


def check_trees(
    asked: Asked,
    settings: Settings,
    clock: Callable[[], float] = time.time,
    seconds: float = TREE_SECONDS,
) -> list[Check]:
    """Say how the index of each path of ``watch_trees`` is.

    Name also each other index whose last refresh in the daemon failed. A disk that
    does not answer holds the check of its own path alone.
    """
    now = clock()
    heard = asked.heard(now)
    work = {
        path: _begin(functools.partial(_watched, path, asked, heard, now))
        for path in bootstrap.build_watch_list().trees()
    }
    end = time.monotonic() + seconds
    report, named = [], set()
    for path, done in work.items():
        try:
            check, trees = _answer(done, end - time.monotonic())
        except NoAnswer:
            check, trees = _no_answer(path, seconds), {path}
        except Exception as exc:
            check, trees = Check(TREE, WARN, f"{shown(path)}: {exc}"), {path}
        report.append(check)
        named |= trees
    for tree, state in heard.states.items():
        if state.problem is not None and tree not in named:
            fresh = _freshness(tree, state.checked, heard, now, settings)
            report.append(_tree_check(state, fresh, asked, now))
    return report


# To find the index of one tree, ish looks at each other tree that has an index.
AWAY = "Its disk, or the disk of another tree with an index, can be away or slow."


def _no_answer(path: Path, seconds: float) -> Check:
    return Check(
        TREE,
        WARN,
        f"{shown(path)} gave no answer in {seconds:g} s.",
        AWAY,
    )


def _watched(
    path: Path, asked: Asked, heard: Heard, now: float
) -> tuple[Check, set[Path]]:
    """Return how *path* of ``watch_trees`` stands, and the tree of the index named.

    Of several indexes, name the worst one, after the path. Say when they hold no
    chunk, because a refresh that finds nothing to index also succeeds.
    """
    from ish.interfaces.python.api import Ish

    if folder_gone(path):
        fix = f"To take it out of the list, run: ish unwatch {shlex.quote(shown(path))}"
        gone = f"watch_trees names {shown(path)}, and no folder is there now."
        return Check(TREE, WARN, gone, fix), {path}
    with Ish(path, tells=False) as session:
        settings, tree = session.settings, session.path
        try:
            chunks = session.held()
        except StoreUnreadable as exc:
            return Check(TREE, FAIL, str(exc), _way_out(exc)), {tree}
        checks = session.checks()
        missing = session.no_index()
    if not checks:
        state = heard.states.get(tree, TreeState(tree))
        if state.problem is not None:
            fresh = _freshness(tree, None, heard, now, settings)
            return _tree_check(state, fresh, asked, now), {tree}
        if missing and asked.absent and asked.absent.kind not in STARTS_AGAIN:
            # Nothing makes the index, and "ish index" asks the daemon for it.
            fix = asked.by_hand(tree)
            return Check(TREE, WARN, f"{shown(tree)} has no index yet.", fix), {tree}
        return Check(TREE, INFO, missing or f"{tree} has no index."), {tree}
    found = [
        (
            heard.states.get(at, TreeState(at)),
            _freshness(at, ended, heard, now, settings),
        )
        for at, ended in checks.items()
    ]
    states = list(State)
    state, fresh = max(found, key=lambda one: states.index(one[1].state))
    state = replace(state, checked=checks[state.tree])
    check = _tree_check(state, fresh, asked, now)
    if not chunks and check.level == OK:
        listed = f"ish list chunks {shlex.quote(shown(tree))}"
        check = replace(
            check,
            level=WARN,
            detail=f"{check.detail}. The index holds no chunk.",
            fix=f"To see what a scan finds, run: {listed}",
        )
    if state.tree != tree:
        check = replace(check, detail=f"{shown(tree)}: {check.detail}")
    return check, {state.tree}


def _freshness(
    tree: Path, checked: float | None, heard: Heard, now: float, settings: Settings
) -> Freshness:
    return freshness_of(
        {tree: checked},
        heard,
        now=now,
        interval=settings.refresh_seconds,
        log=bootstrap.daemon_log_file(),
        text_of=text_of,
    )


def _tree_check(state: TreeState, fresh: Freshness, asked: Asked, now: float) -> Check:
    """Return the check of one index. The daemon of *asked* gave its problem."""
    problem, daemon, fix = state.problem, asked.state, ""
    level = TREE_LEVELS.get(fresh.state, INFO)
    if problem is not None and daemon is not None:
        if problem.kind is ProblemKind.LEFT:
            fix = (
                f"The daemon runs from {shown(daemon.prefix)}. From an ish that is not "
                "older and that has each package of extensions, run: "
                f"{_restart(daemon)}"
            )
        elif problem.kind in FROM_THE_ENVIRONMENT:
            fix = AGAIN
        elif daemon.log is not None:
            fix = f"Read the log of the daemon: {shown(daemon.log)}"
    elif fresh.state is State.BEHIND and asked.absent is not None:
        fix = asked.by_hand(state.tree)
        if asked.absent.kind not in STARTS_AGAIN:
            level = WARN
    line = index_line(state, words_of_freshness(fresh.state), now)
    return Check(TREE, level, line, fix)


ENVIRONMENT = "Environment"


def check_environment(
    start: Path, owner: Path, environ: Mapping[str, str] = os.environ
) -> list[Check]:
    """Name each variable that does not count for a stored index, or for the daemon.

    *owner* is the tree of the index that holds *start*. Show no value, because
    each one can hold a password.
    """
    given = load_settings(start=start, environ=environ)
    decided = index_settings(given, owner)
    idle = [
        *unheeded(given, decided, owner, start=start, environ=environ),
        *unheeded_by_the_daemon(given, environ=environ),
    ]
    # The report names each one, so the open of the index needs no warning.
    note_unheeded(idle)
    report = [Check(ENVIRONMENT, WARN, said, cure) for _name, said, cure in idle]
    kept = bootstrap.kept_from_the_daemon(environ)
    reason = (
        "with more than an address, such as a password. A program does not give it to "
        "the ish daemon that it starts."
    )
    if "OLLAMA_HOST" in kept:
        kept.remove("OLLAMA_HOST")
        if not given.ollama_host:
            cure = f"Set ollama_host in {user_config_path()}."
            report.append(
                Check(ENVIRONMENT, WARN, f"OLLAMA_HOST is set {reason}", cure)
            )
    if kept:
        verb = "is" if len(kept) == 1 else "are"
        report.append(
            Check(
                ENVIRONMENT,
                INFO,
                f"{' and '.join(kept)} {verb} set {reason}",
                "A tree on a server that needs it gets it from: ish index --here PATH",
            )
        )
    return report


def check_sources() -> list[Check]:
    """Say what is wrong in the option ``sources``, such as a password in a URL.

    The text names the entry, and shows no password of it.
    """
    try:
        bootstrap.named_sources(load_settings(environ={}, projects=False))
    except ValueError as exc:
        return [Check("Sources", FAIL, f"{user_config_path()}: {exc}")]
    return []


def check_processes(
    found: Callable[[], Sequence[processes.IshProcess] | None] = (
        processes.ish_processes
    ),
) -> list[Check]:
    """Name each ``ish-mcp``, daemon, and indexer: its age and its memory.

    Warn for an ``ish-mcp`` whose host is gone: nothing will stop it.
    """
    listed = found()
    if listed is None:
        return [
            Check(
                Role.MCP,
                INFO,
                f"ish doctor lists no process on {sys.platform}, "
                "only on Linux and macOS.",
            )
        ]
    report = []
    for process in listed:
        detail, level, fix = _described(process), OK, ""
        if process.orphan:
            detail, level = f"{detail}. Its host is gone.", WARN
            fix = f"Run: kill {process.pid}"
        report.append(Check(AREAS[process.role], level, detail, fix))
    if not any(process.role is Role.MCP for process in listed):
        report.append(Check(Role.MCP, INFO, "No ish-mcp runs."))
    return report


# The area of each process. The daemon and its child belong together.
AREAS = {Role.MCP: Role.MCP, Role.DAEMON: DAEMON, Role.INDEXER: DAEMON}


def _described(process: processes.IshProcess) -> str:
    """Return a process as a line: the pid, the host, the age, and the memory."""
    if process.role is Role.INDEXER:
        host = f" of the ish daemon {process.host_pid}"
    elif process.role is Role.DAEMON:
        host = ""
    else:
        host = " over HTTP" if process.http else f" of {process.host or 'no host'}"
    days = process.age / 86400
    age = f"{days:.0f} d" if days >= 2 else ago(process.age)
    text = f"{process.role} {process.pid}{host}, {age} old, "
    text += f"{process.rss / 2**20:.0f} MB"
    if process.cpu is not None:
        text += f", {process.cpu:.1f} s of CPU"
    if process.tree is not None and process.role is Role.MCP:
        text += f", in {shown(process.tree)}"
    return text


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
                f"{named or shown_url(settings.remote)}: {exc}",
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


def check_service(manager: Any = None, old: str | None = None) -> list[Check]:
    """Say whether the ish daemon runs as a service, and what to do about it.

    *old* is the version of ``Asked.old_service``.
    """
    try:
        state = (manager or bootstrap.build_service_manager()).state()
        trees = bootstrap.build_watch_list().trees()
    except Exception as exc:
        return [Check("Service", WARN, f"Cannot read the service: {exc}")]
    named = f"{len(trees)} paths in watch_trees" if trees else "no path in watch_trees"
    if old is not None:
        return [Check("Service", WARN, old_service(old, version()))]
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
        return [Check("Service", OK, f"ish daemon runs as a service, {named}.")]
    if state.installed:
        # With no path in the list, the daemon ends an hour after its last use.
        return [
            Check(
                "Service",
                WARN if trees else INFO,
                f"The service is installed and stopped, {named}.",
                "Run: ish daemon restart"
                if trees
                else "Run: ish watch PATH, then ish daemon restart",
                ("daemon", "restart") if trees else (),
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
    place of the default ones. Each check has ``CHECK_SECONDS``. When the settings
    give no answer, no check can run, and the report says that alone.
    """
    try:
        settings = within(OPEN_SECONDS, lambda: session.settings)
    except NoAnswer as exc:
        return [Check("Index", FAIL, f"{shown(path)}: {exc}.", AWAY)]
    asked = functools.cache(lambda: ask_daemon(settings))
    chosen = checks or {
        "version": lambda: check_version(settings),
        "config": lambda: check_config(path),
        "environment": lambda: check_environment(path, session.owner),
        "sources": check_sources,
        "embedder": lambda: check_embedder(settings),
        "language model": lambda: check_language_model(settings),
        "extensions": lambda: check_extensions(settings),
        "index": lambda: check_index(path, session),
        "daemon": lambda: check_daemon(asked()),
        "trees": lambda: check_trees(asked(), settings),
        "service": lambda: check_service(old=asked().old_service),
        "processes": check_processes,
        "clients": check_clients,
        "remote": lambda: check_remote(settings),
    }
    report: list[Check] = []
    for name, check in chosen.items():
        try:
            report.extend(within(CHECK_SECONDS, check))
        except Exception as exc:
            report.append(Check(name.capitalize(), FAIL, f"The check failed: {exc}"))
    return report


def worst(report: Sequence[Check]) -> str:
    """Return the worst level of *report*."""
    return max((c.level for c in report), key=LEVELS.index, default=INFO)

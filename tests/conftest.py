"""Shared test fixtures."""

import functools
import logging
import os
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def configured_logging():
    """Send ish log records to stderr for every test.

    A test that asserts on a warning must not depend on some earlier
    test having configured logging first.
    """
    from ish.interfaces.log import setup_logging

    setup_logging(verbosity=0, color=False)
    # A server over HTTP raises the audit logger for the process. Reset it,
    # so a test after one that started a server sees no audit line.
    logging.getLogger("ish.audit").setLevel(logging.NOTSET)


@pytest.fixture(autouse=True, scope="session")
def isolated_session(tmp_path_factory):
    """Keep a fixture of a module out of the directories of the developer.

    A fixture of a module runs before the fixtures of its first test, so
    the isolation of one test comes too late for it. One fixture wrote a
    login file to the data directory of the developer that way. This one
    runs before every other fixture.
    """
    base = tmp_path_factory.mktemp("xdg-session")
    with pytest.MonkeyPatch.context() as patch:
        for name in (
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_DATA_HOME",
            "XDG_RUNTIME_DIR",
            "XDG_STATE_HOME",
        ):
            patch.setenv(name, str(base / name.lower()))
        yield


@pytest.fixture(autouse=True)
def isolated_config(tmp_path_factory, monkeypatch):
    """Keep every test free of the developer's own ish configuration.

    Point the config and cache directories at empty temporary locations
    and drop any ``ISH_*`` variables, so a personal ``ish.toml`` or a
    shell export cannot change a test result.
    """
    base = tmp_path_factory.mktemp("xdg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(base / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(base / "cache"))
    # The index lives under the data directory, so isolate that too or a
    # test writes into the developer's own indexes.
    monkeypatch.setenv("XDG_DATA_HOME", str(base / "data"))
    # The status of a running ish-daemon lives under the runtime
    # directory, and a test must never read the developer's server.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(base / "run"))
    # The window and the picker remember state, and the last answer of
    # PyPI, under the state directory.
    monkeypatch.setenv("XDG_STATE_HOME", str(base / "state"))
    for key in list(os.environ):
        if key.startswith("ISH_"):
            monkeypatch.delenv(key, raising=False)
    # A child process of a test has none of the fakes below, and would start
    # a daemon that outlives the test.
    monkeypatch.setenv("ISH_DAEMON", "never")
    # Each of these warnings shows once in a process. A test must not
    # depend on what an earlier test made ish say.
    from ish import settings

    monkeypatch.setattr(settings, "_UNHEEDED", set())
    monkeypatch.setattr(settings, "_UNKNOWN", set())


@pytest.fixture()
def short_runtime_dir(monkeypatch) -> Iterator[Path]:
    """Give a runtime directory with a short path, because a socket needs one.

    Windows deletes no directory that a process uses. A daemon that ended can take a
    moment longer to leave.
    """
    posix = os.name == "posix"
    with tempfile.TemporaryDirectory(
        prefix="ish-", dir="/tmp" if posix else None, ignore_cleanup_errors=not posix
    ) as name:
        monkeypatch.setenv("XDG_RUNTIME_DIR", name)
        yield Path(name) / "ish"


@pytest.fixture(autouse=True)
def offline_pypi(monkeypatch):
    """Keep every test off PyPI: the question of a newer ish gets no answer.

    A test of the question itself passes its own answer.
    """
    from ish.interfaces import updates

    monkeypatch.setattr(updates, "pypi_version", lambda timeout=0: None)


@pytest.fixture(autouse=True)
def build_indexer(monkeypatch):
    """Refresh in the process of the test where ``ish-daemon`` starts a child.

    The fakes of a test then reach the refresh. A test of the child itself
    takes the real function, which this fixture returns.
    """
    from ish import bootstrap
    from ish.interfaces.indexer import InProcess

    real = bootstrap.build_indexer
    monkeypatch.setattr(
        bootstrap, "build_indexer", lambda *_given, **_named: InProcess()
    )
    return real


@pytest.fixture(autouse=True)
def build_daemon(monkeypatch):
    """Let no test talk to a daemon that runs. Give each one a ``LocalDaemon``.

    A test calls ``bootstrap.build_daemon()`` for the one that its program gets.
    A test of the real one takes that function, which this fixture gives. It
    starts no daemon either, unless the test also takes ``build_starter``.
    """
    from ish import bootstrap
    from tests.local_daemon import LocalDaemon

    real, local = bootstrap.build_daemon, LocalDaemon()

    def build(settings=None, *, starter=None) -> LocalDaemon:
        local.settings = settings or local.settings
        local.starts = starter is not None
        return local

    monkeypatch.setattr(bootstrap, "build_daemon", build)
    yield real
    # A refresh goes on after its caller left. End it before the fakes go.
    for thread in local.threads:
        thread.join(5)
    assert not any(thread.is_alive() for thread in local.threads)


@pytest.fixture(autouse=True)
def build_starter(monkeypatch):
    """Let no test start a daemon, and call no service manager of the system.

    A test of an adapter that starts one takes the real function, which this
    fixture returns.
    """
    from ish import bootstrap
    from tests.local_daemon import NoStarter

    real = bootstrap.build_starter
    monkeypatch.setattr(bootstrap, "build_starter", NoStarter)
    return real


@pytest.fixture()
def packages(tmp_path_factory, monkeypatch):
    """Give the test a directory of installed packages, and forget them after it."""
    from tests.unit.packages import Packages, forget_packages

    directory = tmp_path_factory.mktemp("site-packages")
    monkeypatch.syspath_prepend(str(directory))
    forget_packages()
    before = set(sys.modules)
    yield Packages(directory)
    forget_packages()
    for name in set(sys.modules) - before:
        if str(directory) in str(getattr(sys.modules[name], "__file__", "")):
            del sys.modules[name]


def _record_made(monkeypatch: pytest.MonkeyPatch, cls: type) -> list:
    """Return a list that gets each instance of *cls* the test makes.

    The recorder wraps ``__init__`` until *monkeypatch* undoes it.
    """
    made: list = []
    begin = cls.__init__

    @functools.wraps(begin)
    def recorded(self, *args, **named):
        begin(self, *args, **named)
        made.append(self)

    monkeypatch.setattr(cls, "__init__", recorded)
    return made


def _threads_of(servers: list) -> list[threading.Thread]:
    """Return each thread that runs a method of one of *servers* now."""
    return [
        thread
        for thread in threading.enumerate()
        if getattr(getattr(thread, "_target", None), "__self__", None) in servers
    ]


@pytest.fixture(autouse=True)
def closed_servers(monkeypatch):
    """Close each MCP server that a test makes, and see that its threads ended.

    The threads of a server call the functions of ``bootstrap`` by name. A
    thread that outlives its test calls the fake that a later test puts
    there, and that test then fails. ``close()`` is safe to call twice, so
    a test can also close its own server. ``RemoteTools`` starts no thread
    and has nothing to close. A fixture of a module closes the server that
    its tests share, whose threads go on after each of them.

    Ask for *monkeypatch*, so the server closes before the fakes of its
    test go.
    """
    from ish.interfaces.mcp.server import IshTools

    made = _record_made(monkeypatch, IshTools)
    yield
    for server in made:
        server.close()
    for thread in _threads_of(made):
        thread.join(5)
    left = sorted(thread.name for thread in _threads_of(made))
    assert not left, f"The test left threads of a server alive: {left}"


@pytest.fixture(autouse=True)
def stopped_workers(monkeypatch):
    """Stop each worker that a test makes, and see that its thread ended.

    A worker thread is a daemon that waits on its queue for ever. A window
    of the GUI makes about ten, so a full run makes thousands. Threads that
    stay alive slow each garbage collection until a key of a picker test
    takes longer than the debounce. ``stop()`` is safe to call twice, so a
    test can also stop its own worker. A worker that is busy ends after its
    call, so a test must release a call that waits. A fixture of a module stops the
    workers that its tests share after the last of them, and this fixture
    does not see those.

    Ask for *monkeypatch*, so the workers stop before the fakes of their
    test go.
    """
    from ish.interfaces.worker import DaemonWorker

    made = _record_made(monkeypatch, DaemonWorker)
    yield
    for worker in made:
        worker.stop()
    for worker in made:
        worker._thread.join(5)
    left = sorted(w._thread.name for w in made if w._thread.is_alive())
    assert not left, f"The test left worker threads alive: {left}"

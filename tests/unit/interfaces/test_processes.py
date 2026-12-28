"""Test the listing of the processes of ish that stay.

The tests build a fake ``/proc``, so they never read the processes of
the machine that runs them.
"""

import os
import subprocess
from pathlib import Path

import pytest

from ish.interfaces import processes
from ish.interfaces.processes import IshProcess, Role

TICK = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")


def _process(
    proc: Path,
    pid: int,
    comm: str,
    parent: int,
    argv: tuple[str, ...] = (),
    *,
    cwd: Path | None = None,
    started: int = 100,
    rss: int = 256,
    cpu: tuple[int, int] = (3 * TICK, 2 * TICK),
) -> None:
    """Write one process under the fake *proc*."""
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    (entry / "comm").write_text(comm + "\n")
    (entry / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
    # The fields after the name: state, ppid, then up to rss, field 24.
    fields = ["S", str(parent)] + ["0"] * 20
    fields[11], fields[12] = str(cpu[0]), str(cpu[1])
    fields[19] = str(started * TICK)
    fields[21] = str(rss)
    (entry / "stat").write_text(f"{pid} ({comm}) {' '.join(fields)}\n")
    if cwd is not None:
        (entry / "cwd").symlink_to(cwd)


def _listed(
    proc: Path, uid: int | None = None, runs=lambda pid: False
) -> list[IshProcess]:
    """List the servers under the fake *proc*, and ask no real process."""
    found = processes.ish_processes(
        proc, "linux", os.getuid() if uid is None else uid, runs=runs
    )
    assert found is not None
    return found


@pytest.fixture()
def proc(tmp_path: Path) -> Path:
    made = tmp_path / "proc"
    made.mkdir()
    (made / "uptime").write_text("1000.00 5000.00\n")
    (made / "self").mkdir()
    _process(made, 1, "systemd", 0)
    return made


class TestTheCommandLine:
    @pytest.mark.parametrize(
        "argv",
        [
            ["/v/bin/python3", "/v/bin/ish-mcp"],
            ["/v/bin/python3.14", "/v/bin/ish-mcp", "--http", "127.0.0.1:8765"],
            ["ish-mcp"],
            ["/v/bin/python", "/v/bin/ish", "mcp"],
            ["python3", "-m", "ish.interfaces.mcp.server"],
            ["/F/Python.app/Contents/MacOS/Python", "/v/bin/ish", "mcp"],
        ],
    )
    def test_a_server(self, argv: list[str]) -> None:
        assert processes.is_mcp(argv)

    @pytest.mark.parametrize(
        "argv",
        [
            [],
            ["python3"],
            ["uv", "run", "ish-mcp"],
            ["/v/bin/python3", "/v/bin/ish", "remote", "mcp"],
            ["/v/bin/python3", "/v/bin/ish-daemon", "/src"],
            ["nvim", "ish-mcp"],
        ],
    )
    def test_not_a_server(self, argv: list[str]) -> None:
        assert not processes.is_mcp(argv)

    @pytest.mark.parametrize(
        "argv",
        [
            ["/v/bin/python3", "-P", "-m", "ish.interfaces.daemon"],
            ["/v/bin/python3", "/v/bin/ish-daemon", "-v"],
            ["/F/Python.app/Contents/MacOS/Python", "/v/bin/ish", "daemon"],
            ["/v/bin/python3", "/v/bin/ish", "daemon", "-vv"],
        ],
    )
    def test_a_daemon(self, argv: list[str]) -> None:
        assert processes.is_daemon(argv)

    @pytest.mark.parametrize(
        "argv",
        [
            [],
            ["/v/bin/python3", "/v/bin/ish", "daemon", "stop"],
            ["/v/bin/python3", "/v/bin/ish", "search", "daemon"],
            ["/v/bin/python3", "-P", "-m", "ish.interfaces.indexer"],
            ["vim", "ish-daemon"],
        ],
    )
    def test_not_a_daemon(self, argv: list[str]) -> None:
        assert not processes.is_daemon(argv)


class TestTheDaemonUnderAPid:
    DAEMON = ("/v/bin/python3", "/v/bin/ish-daemon")

    def test_linux(self, proc: Path) -> None:
        _process(proc, 200, "ish-daemon", 1, self.DAEMON)
        _process(proc, 201, "vim", 1, ("vim",))

        def has(pid: int, uid: int = os.getuid()) -> bool:
            return processes.daemon_has(pid, proc, "linux", uid)

        assert has(200)
        assert processes.daemon_has(200, proc, "linux")
        # Another program, a process that ended, and one of another user.
        assert not has(201)
        assert not has(202)
        assert not has(200, os.getuid() + 1)

    def test_macos(self) -> None:
        def ps() -> str:
            return (
                " 200 1 512 01:00 0:01.00 /v/bin/python3 /v/bin/ish-daemon\n"
                " 201 1 512 01:00 0:01.00 vim\n\n"
            )

        assert processes.daemon_has(200, platform="darwin", ps=ps)
        assert not processes.daemon_has(201, platform="darwin", ps=ps)
        assert not processes.daemon_has(20, platform="darwin", ps=ps)

    def test_no_other_system_can_tell(self) -> None:
        assert not processes.daemon_has(os.getpid(), platform="win32")


class TestProc:
    """Verify the listing on Linux."""

    def test_a_server_names_its_host_its_age_and_its_memory(
        self, proc: Path, tmp_path: Path
    ) -> None:
        _process(proc, 120, "claude", 1)
        _process(proc, 150, "uv", 120, ("uv", "run", "ish-mcp"))
        _process(
            proc,
            200,
            "ish-mcp",
            150,
            ("/v/bin/python3", "/v/bin/ish-mcp"),
            cwd=tmp_path,
            started=400,
        )
        [found] = _listed(proc)
        assert found == IshProcess(
            pid=200,
            host="claude",
            host_pid=120,
            age=600.0,
            rss=256 * PAGE,
            cpu=5.0,
            tree=tmp_path,
        )
        assert not found.orphan

    def test_a_server_whose_host_ended_is_an_orphan(self, proc: Path) -> None:
        _process(proc, 300, "ish-mcp", 1, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert (found.host_pid, found.host) == (1, "systemd")
        assert found.orphan

    def test_a_server_adopted_by_the_manager_of_the_user_is_an_orphan(
        self, proc: Path
    ) -> None:
        _process(proc, 90, "systemd", 1)
        _process(proc, 300, "ish-mcp", 90, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert found.orphan

    def test_a_parent_that_is_gone_is_no_host(self, proc: Path) -> None:
        _process(proc, 300, "ish-mcp", 999, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert (found.host_pid, found.host) == (999, "")
        assert found.orphan

    def test_a_parent_of_pid_0_is_no_host(self, proc: Path) -> None:
        _process(proc, 300, "ish-mcp", 0, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert (found.host_pid, found.host) == (0, "")

    def test_a_server_over_http_is_no_orphan(self, proc: Path) -> None:
        """A service starts a server over HTTP, and no host keeps it."""
        _process(proc, 300, "ish", 1, ("/v/bin/ish", "mcp", "--http", ":8765"))
        [found] = _listed(proc)
        assert found.http
        assert not found.orphan

    def test_a_long_line_of_wrappers_stops(self, proc: Path) -> None:
        _process(proc, 10, "sh", 11)
        _process(proc, 11, "sh", 12)
        _process(proc, 12, "sh", 13)
        _process(proc, 13, "sh", 14)
        _process(proc, 300, "ish-mcp", 10, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert (found.host_pid, found.host) == (14, "sh")

    def test_a_wrapper_that_cannot_be_read_is_the_host(self, proc: Path) -> None:
        _process(proc, 10, "sh", 11)
        (proc / "10" / "stat").write_text("garbled")
        _process(proc, 300, "ish-mcp", 10, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert (found.host_pid, found.host) == (10, "sh")

    def test_a_process_of_another_user_is_left_out(self, proc: Path) -> None:
        _process(proc, 300, "ish-mcp", 1, ("/v/bin/ish-mcp",))
        assert _listed(proc, os.getuid() + 1) == []

    def test_a_process_that_cannot_be_read_is_left_out(self, proc: Path) -> None:
        _process(proc, 300, "ish-mcp", 1, ("/v/bin/ish-mcp",))
        (proc / "300" / "stat").write_text("garbled")
        assert _listed(proc) == []

    def test_a_working_directory_that_cannot_be_read_is_none(self, proc: Path) -> None:
        _process(proc, 300, "ish-mcp", 1, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert found.tree is None

    def test_a_host_of_another_user_is_unknown_and_no_orphan(self, proc: Path) -> None:
        """Under hidepid=2, /proc shows no process of another user."""
        _process(proc, 300, "ish-mcp", 4242, ("/v/bin/ish-mcp",))
        [found] = _listed(proc, runs=lambda pid: pid == 4242)
        assert (found.host_pid, found.host) == (4242, processes.UNKNOWN)
        assert not found.orphan

    def test_a_tree_that_is_not_utf8_is_kept(self, proc: Path, tmp_path: Path) -> None:
        odd = Path(os.fsdecode(bytes(tmp_path) + b"/tr\xffee"))
        odd.mkdir()
        _process(proc, 300, "ish-mcp", 1, ("/v/bin/ish-mcp",), cwd=odd)
        [found] = _listed(proc)
        assert found.tree == odd
        assert processes.shown(odd).endswith("/tr\ufffdee")

    def test_a_name_that_is_not_utf8_is_read(self, proc: Path) -> None:
        _process(proc, 120, "claude", 1)
        (proc / "120" / "comm").write_bytes(b"cl\xffde\n")
        _process(proc, 300, "ish-mcp", 120, ("/v/bin/ish-mcp",))
        [found] = _listed(proc)
        assert found.host == "cl\ufffdde"

    def test_a_pid_that_runs_is_told_from_one_that_is_gone(self) -> None:
        assert processes._runs(os.getpid())
        assert processes._runs(1)
        assert not processes._runs(2**22 + 1)

    def test_a_proc_that_cannot_be_read_lists_none(self, tmp_path: Path) -> None:
        assert processes.ish_processes(tmp_path / "nothing", "linux") == []

    def test_this_machine_lists_without_a_failure(self) -> None:
        assert isinstance(processes.ish_processes(), list | None)


class TestTheDaemonInTheListing:
    """Verify what a daemon and its child are called.

    The system adopts each daemon that a program starts, so the rule of a server
    with no host would name it as one to end.
    """

    DAEMON = ("/v/bin/python3", "-P", "-m", "ish.interfaces.daemon", "--detached")
    INDEXER = ("/v/bin/python3", "-P", "-m", "ish.interfaces.indexer")

    def test_linux(self, proc: Path) -> None:
        _process(proc, 300, "python3", 1, self.DAEMON)
        _process(proc, 301, "python3", 300, self.INDEXER)
        _process(proc, 302, "ish-mcp", 1, ("/v/bin/ish-mcp",))
        listed = {found.pid: found for found in _listed(proc)}
        assert {pid: (one.role, one.orphan) for pid, one in listed.items()} == {
            300: (Role.DAEMON, False),
            301: (Role.INDEXER, False),
            302: (Role.MCP, True),
        }
        assert listed[301].host_pid == 300

    def test_a_child_whose_daemon_ended_is_no_orphan(self, proc: Path) -> None:
        """It reads the end of its input, and ends itself."""
        _process(proc, 301, "python3", 1, self.INDEXER)
        [found] = _listed(proc)
        assert not found.orphan

    def test_macos(self) -> None:
        listing = (
            f" 300 1 512 01:00 0:01.00 {' '.join(self.DAEMON)}\n"
            f" 301 300 512 01:00 0:01.00 {' '.join(self.INDEXER)}\n"
        )
        found = processes.ish_processes(platform="darwin", ps=lambda: listing)
        assert found is not None
        assert [(one.role, one.orphan, one.host_pid) for one in found] == [
            (Role.DAEMON, False, 1),
            (Role.INDEXER, False, 300),
        ]


class TestPs:
    """Verify the listing on macOS, from the output of ps."""

    LISTING = (
        "  120     1  20480    03-02:00:00    0:12.50 /Applications/Claude\n"
        "  150   120   8000       01:00:00    0:00.10 uv run ish-mcp\n"
        "  200   150  90112       01:00:00    1:02.25 /v/bin/python3 /v/bin/ish-mcp\n"
        "  300     1  40960          10:00    0:01.00 /v/bin/ish-mcp\n"
        "  400   888  40960          10:00    0:01.00 /v/bin/ish mcp --http :1\n"
        "  500   600  40960          10:00    0:01.00 /v/bin/ish-mcp\n"
        "  600   888  40960          10:00    0:01.00 uv run ish-mcp\n"
        "  700   555      1          10:00    0:01.00\n"
        "  not a line\n"
    )

    def _listed(self) -> list[IshProcess]:
        found = processes.ish_processes(platform="darwin", ps=lambda: self.LISTING)
        assert found is not None
        return found

    def test_a_server_names_its_host_past_the_wrapper(self) -> None:
        found = self._listed()[0]
        assert found == IshProcess(
            pid=200,
            host="Claude",
            host_pid=120,
            age=3600.0,
            rss=90112 * 1024,
            cpu=62.25,
            tree=None,
        )

    def test_a_server_adopted_by_launchd_is_an_orphan(self) -> None:
        found = self._listed()[1]
        assert (found.pid, found.host, found.orphan) == (300, "launchd", True)

    def test_a_host_of_another_user_is_named_by_its_pid(self) -> None:
        found = self._listed()[2]
        assert (found.pid, found.host, found.http) == (400, "888", True)

    def test_a_wrapper_whose_parent_is_not_listed_is_named_by_it(self) -> None:
        found = self._listed()[3]
        assert (found.pid, found.host_pid, found.host) == (500, 888, "uv")

    def test_only_the_servers_are_listed(self) -> None:
        assert [p.pid for p in self._listed()] == [200, 300, 400, 500]

    def test_a_long_line_of_wrappers_stops(self) -> None:
        listing = "".join(f"{pid} {pid + 1} 1 1:00 0:00 sh\n" for pid in range(10, 14))
        listing += "300 10 1 1:00 0:00 /v/bin/ish-mcp\n"
        [found] = processes.ish_processes(platform="darwin", ps=lambda: listing)
        assert (found.host_pid, found.host) == (14, "sh")

    def test_a_parent_of_pid_0_is_no_host(self) -> None:
        [found] = processes.ish_processes(
            platform="darwin", ps=lambda: "300 0 1 1:00 0:00 /v/bin/ish-mcp\n"
        )
        assert (found.host_pid, found.host) == (0, "")

    @pytest.mark.parametrize(
        ("text", "seconds"),
        [
            ("10:00", 600.0),
            ("0:12.50", 12.5),
            ("01:00:00", 3600.0),
            ("03-02:00:00", 3 * 86400 + 7200.0),
        ],
    )
    def test_a_span_of_ps(self, text: str, seconds: float) -> None:
        assert processes.clock_seconds(text) == seconds

    def test_ps_that_cannot_run_lists_none(self, monkeypatch) -> None:
        def refuse(*args, **kwargs):
            raise OSError("no ps")

        monkeypatch.setattr(subprocess, "run", refuse)
        assert processes.ish_processes(platform="darwin") == []

    def test_ps_gives_its_output(self, monkeypatch) -> None:
        seen: list[list[str]] = []

        def ran(argv, **kwargs):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        monkeypatch.setattr(subprocess, "run", ran)
        assert processes.ish_processes(platform="darwin") == []
        assert seen[0][0] == "ps"


class TestOtherPlatforms:
    def test_windows_lists_nothing(self) -> None:
        assert processes.ish_processes(platform="win32") is None

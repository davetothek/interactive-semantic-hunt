"""Test that ish starts no program that the working directory holds.

A test named for Windows also runs there, in the ``platforms`` job.
"""

import ast
import io
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

import pytest

from ish import bootstrap, programs
from ish.adapters.file_source import svn
from ish.adapters.file_source.git import _transport as transport
from ish.adapters.vcs import git
from ish.interfaces import clipboard, editor, extras, launcher, updates
from tests.unit.imports import SRC


def program(directory: Path, name: str, marker: Path) -> Path:
    """Put a program *name* in *directory*, which leaves *marker* when it runs.

    Windows cannot run a script of a shell. It then raises an error that
    is no ``FileNotFoundError``, so a test sees that it tried.
    """
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(f"#!/bin/sh\n: > '{marker}'\n")
    path.chmod(0o755)
    return path


@pytest.fixture()
def marker(tmp_path: Path) -> Path:
    return tmp_path / "ran"


@pytest.fixture()
def windows_tree(monkeypatch, tmp_path: Path) -> Path:
    """Work in a tree on Windows, where ish finds no program of the machine.

    ``PATH`` names no directory, and the system directory does not exist. The
    real one holds programs such as Notepad, and a test must not start them.
    """
    tree = tmp_path / "tree"
    tree.mkdir()
    monkeypatch.chdir(tree)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PATHEXT", ".exe")
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path / "Windows"))
    return tree


class TestAProgramInTheWorkingDirectory:
    """Windows looks for a name in the working directory before ``PATH``."""

    def test_windows_does_not_start_it(self, windows_tree: Path, marker) -> None:
        program(windows_tree, "git.exe", marker)
        with pytest.raises(FileNotFoundError, match="holds git.exe"):
            programs.run(["git", "--version"], check=False)
        assert not marker.exists()

    def test_windows_does_not_find_it(self, windows_tree: Path, marker) -> None:
        program(windows_tree, "git.exe", marker)
        assert programs.find("git") is None

    def test_windows_reads_no_relative_directory_of_path(
        self, monkeypatch, windows_tree: Path, tmp_path: Path, marker
    ) -> None:
        """An empty entry is the working directory too."""
        program(windows_tree, "git.exe", marker)
        program(windows_tree / "bin", "git.exe", marker)
        wanted = program(tmp_path / "programs", "git.exe", marker)
        path = os.pathsep.join(["", ".", "bin", str(wanted.parent)])
        monkeypatch.setenv("PATH", path)
        assert programs.find("git") == str(wanted)
        assert programs.started(["git", "status"]) == [str(wanted), "status"]


class TestAProgramOfTheSystemDirectory:
    """Windows looks there with no help from ``PATH``.

    A ``PATH`` can name that directory with a variable that nothing
    expanded, and ``clip`` and ``schtasks`` live there.
    """

    UNEXPANDED = r"%SystemRoot%\system32"

    def test_windows_starts_it_after_the_programs_of_path(
        self, monkeypatch, windows_tree: Path, tmp_path: Path, marker
    ) -> None:
        program(windows_tree, "clip.exe", marker)
        root = tmp_path / "Windows"
        root.mkdir()
        wanted = program(root / "System32", "clip.exe", marker)
        monkeypatch.setenv("SYSTEMROOT", str(root))
        monkeypatch.setenv("PATH", self.UNEXPANDED)
        assert programs.find("clip") == str(wanted)
        assert programs.started(["clip"]) == [str(wanted)]

        first = program(tmp_path / "programs", "clip.exe", marker)
        monkeypatch.setenv(
            "PATH", os.pathsep.join([self.UNEXPANDED, str(first.parent)])
        )
        assert programs.find("clip") == str(first)

    @pytest.mark.parametrize("root", [None, "", "."])
    def test_windows_takes_no_such_directory_of_the_tree(
        self, monkeypatch, windows_tree: Path, marker, root: str | None
    ) -> None:
        program(windows_tree / "System32", "clip.exe", marker)
        if root is None:
            monkeypatch.delenv("SYSTEMROOT", raising=False)
        else:
            monkeypatch.setenv("SYSTEMROOT", root)
        assert programs.find("clip") is None


class TestThePythonThatRunsIsh:
    def test_windows_runs_pythonw_when_it_is_there(self, tmp_path: Path) -> None:
        python = tmp_path / "python.exe"
        assert programs.python("win32", str(python)) == str(python)
        (tmp_path / "pythonw.exe").touch()
        quiet = str(tmp_path / "pythonw.exe")
        assert programs.python("win32", str(python)) == quiet
        # A caller that hides the console needs the one that has it.
        assert programs.python("win32", quiet, console=True) == quiet
        python.touch()
        for runs in (quiet, str(python)):
            assert programs.python("win32", runs, console=True) == str(python)
        assert programs.python("linux", "/usr/bin/python3", console=True) == (
            "/usr/bin/python3"
        )


class TestAProgramOfPath:
    def test_windows_starts_no_command_file_for_a_name(
        self, monkeypatch, windows_tree: Path, tmp_path: Path, marker
    ) -> None:
        """A command file reads its arguments again, as a command line."""
        script = program(tmp_path / "programs", "code.cmd", marker)
        monkeypatch.setenv("PATHEXT", os.pathsep.join([".exe", ".cmd"]))
        monkeypatch.setenv("PATH", str(script.parent))
        assert programs.find("code") == str(script)
        with pytest.raises(FileNotFoundError):
            programs.started(["code", "file"])
        assert programs.started(["code.cmd", "file"]) == [str(script), "file"]

    def test_windows_starts_a_path_as_it_is(self, windows_tree: Path) -> None:
        path = str(windows_tree / "tool")
        assert programs.started([path, "--version"]) == [path, "--version"]

    def test_another_system_gets_the_name(self, monkeypatch) -> None:
        """It reads no working directory, so a listing shows the plain name."""
        monkeypatch.setattr(sys, "platform", "linux")
        assert programs.started(["git", "status"]) == ["git", "status"]


CALLERS: dict[str, tuple[str, Callable[[Path], object]]] = {
    "the files of a checkout": ("git", git.repository_of),
    "the credentials of git": (
        "git",
        lambda _tree: transport.git_credentials("https://git.example.invalid/x"),
    ),
    "a tree of svn": ("svn", lambda _tree: svn._run(["svn", "info"], 5)),
    "the service": (
        "schtasks",
        lambda _tree: bootstrap.build_service_manager("win32").start(),
    ),
    "the clipboard": ("clip", lambda _tree: clipboard.copy("text", platform="win32")),
    "a launcher": (
        "powershell",
        lambda tree: launcher.install_windows(tree, tree, "python.exe", tree),
    ),
    "an extra": ("uv", lambda _tree: extras.install(extras.Plan(["uv"], lasting=True))),
    "an update": (
        "pipx",
        lambda _t: updates.apply(updates.Update("1", "2", ("pipx",))),
    ),
}


class TestTheProgramThatOpensASource:
    """The window opens a source of a tree, and runs in that tree."""

    # The program with no ``editor`` setting, and one that the setting names.
    COMMANDS: ClassVar[dict[str, list[str]]] = {
        "notepad.exe": editor.text_default("a.py", "win32"),
        "subl.exe": editor.from_template(
            "subl {file}:{line}", Path("a.py"), 3, "win32"
        ),
    }

    @pytest.mark.parametrize("name", COMMANDS)
    def test_windows_starts_no_program_of_the_tree(
        self, windows_tree: Path, marker, name: str
    ) -> None:
        program(windows_tree, name, marker)
        words = self.COMMANDS[name]
        with pytest.raises(editor.EditorError) as failed:
            editor.start(words, "a.py", windows_tree)
        said = str(failed.value)
        assert said.startswith(f"Cannot run {' '.join(words)}: ")
        assert said.endswith(f"holds {name}")
        assert not marker.exists()

    @pytest.mark.parametrize("name", COMMANDS)
    def test_windows_starts_the_program_of_the_system_or_of_path(
        self, monkeypatch, windows_tree: Path, tmp_path: Path, marker, name: str
    ) -> None:
        """The line that says what opened names the program, and no path."""
        program(windows_tree, name, marker)
        root = tmp_path / "Windows"
        root.mkdir()
        wanted = program(root / "System32", name, marker)
        monkeypatch.setenv("SYSTEMROOT", str(root))
        asked: list[list[str]] = []

        class Process:
            def wait(self) -> int:
                return 0

        def popen(words, **_options) -> Process:
            asked.append(words)
            return Process()

        monkeypatch.setattr(subprocess, "Popen", popen)
        words = self.COMMANDS[name]
        opened = editor.start(words, "a.py", windows_tree)
        first = program(tmp_path / "programs", name, marker)
        monkeypatch.setenv("PATH", str(first.parent))
        editor.start(words, "a.py", windows_tree)
        assert asked == [[str(wanted), *words[1:]], [str(first), *words[1:]]]
        assert opened is not None
        assert opened.said == f"Opened a.py with {words[0]}."


class TestEachCaller:
    @pytest.mark.parametrize("caller", CALLERS)
    def test_windows_starts_the_program_of_path(
        self, monkeypatch, windows_tree: Path, tmp_path: Path, marker, caller: str
    ) -> None:
        name, call = CALLERS[caller]
        program(windows_tree, f"{name}.exe", marker)
        wanted = program(tmp_path / "programs", f"{name}.exe", marker)
        monkeypatch.setenv("PATH", str(wanted.parent))
        asked: list[str] = []

        def run(words, **_options):
            asked.append(words[0])
            text = _options.get("text")
            return subprocess.CompletedProcess(
                words, 0, *(("", "") if text else (b"", b""))
            )

        class Process:
            """A program that wrote nothing and ended."""

            def __init__(self, words, **_options) -> None:
                asked.append(words[0])
                self.stdout, self.stderr = io.BytesIO(), io.BytesIO()

            def wait(self, _timeout=None) -> int:
                return 0

        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(subprocess, "Popen", Process)
        call(windows_tree)
        assert asked == [str(wanted)]

    def test_every_other_module_goes_through_programs(self) -> None:
        """A module that starts a program with ``Popen`` alone gives a path.

        The type of an argument starts no program, so skip it.
        """
        with_a_path = {"claude_cli.py", "_convert.py", "process.py"}
        found = set()
        for path in sorted(SRC.rglob("*.py")):
            if path == SRC / "programs.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            resolved = {
                id(node.func)
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and node.args
                and ast.unparse(node.args[0]).startswith("programs.started(")
            } | {
                id(node.annotation)
                for node in ast.walk(tree)
                if isinstance(node, ast.arg)
            }
            found |= {
                f"{path.name}: {ast.unparse(node)}"
                for node in ast.walk(tree)
                if isinstance(node, ast.Attribute)
                and id(node) not in resolved
                and ast.unparse(node)
                in {
                    "shutil.which",
                    "subprocess.run",
                    "subprocess.call",
                    "subprocess.check_call",
                    "subprocess.check_output",
                    "subprocess.Popen",
                }
                and not (node.attr == "Popen" and path.name in with_a_path)
            }
        assert found == set()


class TestParentWatched:
    """A server busy with an answer outlived a killed VS Code until the answer ended."""

    def test_a_new_parent_ends_the_process(self, monkeypatch) -> None:
        monkeypatch.setattr(programs.sys, "platform", "linux")
        parents = iter([100, 100, 100, 1])
        ended: list[bool] = []
        with programs.parent_watched(
            0, parent=lambda: next(parents), end=lambda: ended.append(True)
        ) as thread:
            assert thread is not None
            thread.join(10)
        assert ended == [True]

    def test_the_same_parent_ends_nothing_and_the_watch_stops_with_the_block(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(programs.sys, "platform", "linux")
        ended: list[bool] = []
        with programs.parent_watched(
            0, parent=lambda: 100, end=lambda: ended.append(True)
        ) as thread:
            assert thread is not None and thread.is_alive()
        thread.join(10)
        assert not thread.is_alive()
        assert ended == []

    def test_windows_gives_an_orphan_no_new_parent_so_no_watch_starts(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(programs.sys, "platform", "win32")
        with programs.parent_watched(parent=lambda: 1 / 0) as thread:
            assert thread is None

    def test_the_end_is_a_termination_signal_to_this_process(self, monkeypatch) -> None:
        sent: list[tuple[int, int]] = []
        monkeypatch.setattr(
            programs.os, "kill", lambda pid, sig: sent.append((pid, sig))
        )
        programs.terminate()
        assert sent == [(programs.os.getpid(), signal.SIGTERM)]

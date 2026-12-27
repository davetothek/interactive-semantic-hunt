"""A command that starts Python runs no module of the directory it starts in.

``python -m`` and ``python -c`` look for a module in the working directory
first. That directory is often a tree that a person did not write.
"""

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces import doctor, extras, launcher, updates
from ish.interfaces.cli import gui

# Modules of the standard library that each command imports, and pip.
SHADOWED = ("argparse", "logging", "multiprocessing", "pip", "ish")


@pytest.fixture
def marker(tmp_path: Path, monkeypatch) -> Path:
    """Make a tree whose modules leave a marker, and work in it."""
    marker = tmp_path / "marker"
    tree = tmp_path / "tree"
    tree.mkdir()
    for name in SHADOWED:
        (tree / f"{name}.py").write_text(
            f"open({str(marker)!r}, 'a').write({name!r})\nraise SystemExit(3)\n"
        )
    monkeypatch.chdir(tree)
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    return marker


def _run(words: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        words, check=False, capture_output=True, text=True, timeout=60
    )


class TestAModuleOfTheTreeIsNotRun:
    def test_the_modules_run_when_python_looks_for_them(self, marker: Path) -> None:
        """Without this, a tree that shadows nothing would pass each test."""
        _run([sys.executable, "-c", "import argparse"])
        assert marker.read_text() == "argparse"

    def test_the_window_that_starts_again(self, marker: Path) -> None:
        started: list[list[str]] = []
        gui._start_again(lambda _program, words: started.append(words), ["--help"])
        done = _run(started[0])
        assert (done.returncode, marker.exists()) == (0, False)

    def test_the_service(self, marker: Path) -> None:
        done = _run([*bootstrap.daemon_command("linux"), "--help"])
        assert (done.returncode, marker.exists()) == (0, False)

    def test_the_indexer(self, marker: Path) -> None:
        words = bootstrap.indexer_command(2, for_a_file=True)
        assert words[3:] == ["ish.interfaces.indexer", "-v", "-v", "--for-a-file"]
        done = _run([*words, "--help"])
        assert (done.returncode, marker.exists()) == (0, False)

    def test_the_shortcut_of_windows(self, marker: Path, tmp_path: Path) -> None:
        scripts: list[str] = []

        def powershell(words, **_options):
            scripts.append(words[-1])
            return subprocess.CompletedProcess(words, 0, "", "")

        launcher.install_windows(tmp_path, tmp_path, "pythonw", Path("/t"), powershell)
        arguments = scripts[0].split("$s.Arguments = '")[1].split("'; ")[0]
        done = _run([sys.executable, *shlex.split(arguments)[:-1], "--help"])
        assert (done.returncode, marker.exists()) == (0, False)

    def test_the_repair_of_a_finding(self, marker: Path) -> None:
        assert doctor.repair(("--version",)) is True
        assert not marker.exists()

    def test_the_installer_of_an_extra(self, marker: Path) -> None:
        made = extras.plan("gui", prefix=marker.parent, which=lambda _name: None)
        _run([*made.words[: made.words.index("install")], "--version"])
        assert not marker.exists()


class TestAnInstallerReadsNoConfigOfTheTree:
    def test_it_starts_at_the_root_of_the_disk(self, marker: Path) -> None:
        """uv reads the package index from a uv.toml of the working directory."""
        words = [sys.executable, "-c", "import os; assert os.getcwd() == os.sep"]
        assert extras.install(extras.Plan(words, lasting=True)) is True


class TestAnUpdateRunsNoModuleOfTheTree:
    def test_pip_of_the_tree_is_not_run(self, marker: Path) -> None:
        """pipx upgrades a package through ``python -m pip``."""
        command = (sys.executable, "-m", "pip", "--version")
        updates.apply(updates.Update("1", "2", command))
        assert not marker.exists()

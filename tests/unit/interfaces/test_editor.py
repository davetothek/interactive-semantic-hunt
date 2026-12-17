"""Test how an interface opens a result in an editor, at its line."""

import os
from pathlib import Path

import pytest

from ish.interfaces import editor

FILE = Path("/src/fw/main.c")


class TestCommands:
    def test_a_template_fills_each_word(self) -> None:
        words = editor.from_template("subl {file}:{line}", Path("/a b.c"), 3)
        assert words == ["subl", "/a b.c:3"]

    def test_a_script_in_the_home_directory_runs(self, monkeypatch) -> None:
        monkeypatch.setenv("HOME", "/home/me")
        words = editor.from_template("~/bin/edit {file} {line}", FILE, 3)
        assert words == ["/home/me/bin/edit", str(FILE), "3"]

    def test_an_empty_template_says_so(self) -> None:
        with pytest.raises(editor.EditorError, match="empty"):
            editor.from_template("  ", FILE, 1)

    def test_the_default_application_of_each_system(self) -> None:
        assert editor.system_default(FILE, "linux") == ["xdg-open", str(FILE)]
        assert editor.system_default(FILE, "darwin") == ["open", str(FILE)]
        assert editor.system_default(FILE, "win32") is None


class TestChoice:
    """The default of the system comes first. A person names anything else."""

    def test_empty_opens_the_default_application_of_the_system(self) -> None:
        assert editor.command("", FILE, 12, "linux") == ["xdg-open", str(FILE)]

    def test_a_command_is_filled_in(self) -> None:
        assert editor.command("code -g {file}:{line}", FILE, 12) == [
            "code",
            "-g",
            f"{FILE}:12",
        ]


class TestStart:
    def test_a_command_runs_apart_from_the_window_in_the_tree(
        self, monkeypatch
    ) -> None:
        seen: list[tuple] = []
        monkeypatch.setattr(
            editor.subprocess, "Popen", lambda words, **kw: seen.append((words, kw))
        )
        editor.start(["code", "x"], FILE, Path("/src/fw"))
        assert seen[0][0] == ["code", "x"]
        assert seen[0][1]["start_new_session"] is True
        assert seen[0][1]["cwd"] == Path("/src/fw")

    def test_a_command_that_cannot_run_names_itself(self, monkeypatch) -> None:
        def fail(_words, **_kw):
            raise FileNotFoundError("no such file")

        monkeypatch.setattr(editor.subprocess, "Popen", fail)
        with pytest.raises(editor.EditorError, match="Cannot run code -g x"):
            editor.start(["code", "-g", "x"], FILE)

    def test_no_command_opens_the_file_through_windows(self, monkeypatch) -> None:
        seen: list[Path] = []
        monkeypatch.setattr(os, "startfile", seen.append, raising=False)
        editor.start(None, FILE)
        assert seen == [FILE]

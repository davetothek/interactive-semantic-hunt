"""Test how an interface opens a result in an editor, at its line."""

import os
from pathlib import Path

import pytest

from ish.interfaces import editor
from ish.interfaces.copies import Opening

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


class TestLaunch:
    """One decision for every interface: own program, setting, shell, link."""

    @staticmethod
    def plan(found: Opening, editor_setting: str = "", **given):
        given.setdefault("terminal", True)
        given.setdefault("environ", {})
        return editor.launch(found, editor=editor_setting, **given)

    def test_an_office_file_opens_in_its_own_program_first(self) -> None:
        deck = Path("/src/fw/plan.pptx")
        found = Opening(deck, own_program=True)
        plan = self.plan(found, "code -g {file}", environ={"EDITOR": "vi"})
        assert plan == editor.Launch(["xdg-open", str(deck)], deck)
        assert self.plan(found, platform="win32").words is None

    def test_the_editor_setting_comes_before_the_shell(self) -> None:
        plan = self.plan(
            Opening(FILE, 12), "code -g {file}:{line}", environ={"EDITOR": "vi"}
        )
        assert plan.words == ["code", "-g", f"{FILE}:12"]
        assert plan.foreground is True

    def test_the_editor_setting_runs_apart_from_a_window(self) -> None:
        plan = self.plan(Opening(FILE, 12), "subl {file}", terminal=False)
        assert plan == editor.Launch(["subl", str(FILE)], FILE)

    def test_an_editor_setting_that_does_not_parse_says_why(self) -> None:
        plan = self.plan(Opening(FILE, 12), 'code "{file}')
        assert plan.file is None
        assert plan.reason.startswith("The editor setting does not parse: ")

    def test_visual_comes_before_editor_on_a_terminal(self) -> None:
        environ = {"VISUAL": "nvim -R", "EDITOR": "vi"}
        plan = self.plan(Opening(FILE, 7), environ=environ)
        assert plan == editor.Launch(
            ["nvim", "-R", "+7", str(FILE)], FILE, foreground=True
        )

    def test_editor_serves_with_no_visual(self) -> None:
        plan = self.plan(Opening(FILE, 7), environ={"EDITOR": "hx"})
        assert plan.words == ["hx", "+7", str(FILE)]

    @pytest.mark.parametrize(
        ("environ", "name"),
        [
            ({"VISUAL": "vim '-R", "EDITOR": "vi"}, "VISUAL"),
            ({"EDITOR": 'vi "'}, "EDITOR"),
        ],
    )
    def test_an_editor_of_the_shell_that_does_not_parse_says_why(
        self, environ, name
    ) -> None:
        """An unbalanced quote ended `ish ask` with exit 1."""
        plan = self.plan(Opening(FILE, 7), environ=environ)
        assert plan.file is None
        assert plan.reason == f"${name} does not parse: No closing quotation."

    def test_a_terminal_with_no_editor_gives_the_reason(self) -> None:
        plan = self.plan(Opening(FILE, 7))
        assert plan == editor.Launch(reason=editor.NO_EDITOR)

    def test_the_shell_of_the_process_is_the_default(self, monkeypatch) -> None:
        monkeypatch.setenv("VISUAL", "kak")
        plan = editor.launch(Opening(FILE, 2), editor="", terminal=True)
        assert plan.words == ["kak", "+2", str(FILE)]

    def test_a_window_opens_the_default_application(self) -> None:
        plan = self.plan(Opening(FILE, 7), terminal=False, environ={"EDITOR": "vi"})
        assert plan == editor.Launch(["xdg-open", str(FILE)], FILE)

    def test_a_source_with_no_file_gives_its_reason(self) -> None:
        plan = self.plan(Opening(missing="No text came."), "code {file}")
        assert plan == editor.Launch(reason="No text came.")


class TestSplitCommand:
    def test_a_shell_command_splits_as_a_posix_shell_reads_it(self) -> None:
        assert editor.split_command("nvim -c 'set ro'", "linux") == [
            "nvim",
            "-c",
            "set ro",
        ]

    def test_windows_keeps_each_backslash_and_takes_off_the_quotes(self) -> None:
        typed = r'"C:\Program Files\Vim\vim.exe" -R'
        assert editor.split_command(typed, "win32") == [
            r"C:\Program Files\Vim\vim.exe",
            "-R",
        ]

    def test_windows_keeps_a_bare_word(self) -> None:
        assert editor.split_command(r"C:\bin\hx.exe", "win32") == [r"C:\bin\hx.exe"]

    def test_a_program_path_with_a_space_and_no_quotes_stays_whole(
        self, tmp_path
    ) -> None:
        program = tmp_path / "My Editor" / "ed"
        program.parent.mkdir()
        program.write_text("")
        for platform in ("linux", "win32"):
            assert editor.split_command(f"{program} ", platform) == [str(program)]

    def test_a_template_on_windows_keeps_its_backslashes(self) -> None:
        words = editor.from_template(
            r"C:\Tools\edit.exe {file}", Path("a.md"), 1, "win32"
        )
        assert words == [r"C:\Tools\edit.exe", "a.md"]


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

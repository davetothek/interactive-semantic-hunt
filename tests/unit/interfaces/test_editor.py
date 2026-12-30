"""Test how an interface opens a result in an editor, at its line."""

import os
import sys
import time
from pathlib import Path

import pytest

from ish.adapters.parser import PARSERS, documents
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange, Section
from ish.interfaces import editor
from ish.interfaces.copies import Opening, opening
from ish.settings import EditorOfTheLine

DOCUMENTS = documents(PARSERS)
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

    def test_the_shell_comes_before_the_editor_setting_on_a_terminal(self) -> None:
        plan = self.plan(
            Opening(FILE, 12), "ghostty -e nvim {file}", environ={"EDITOR": "vi"}
        )
        assert plan.words == ["vi", "+12", str(FILE)]
        assert plan.foreground is True

    def test_the_editor_setting_serves_on_a_terminal_with_no_shell_editor(
        self,
    ) -> None:
        plan = self.plan(Opening(FILE, 12), "code -g {file}:{line}")
        assert plan.words == ["code", "-g", f"{FILE}:12"]
        assert plan.foreground is True

    def test_an_editor_of_the_line_wins_over_the_shell_on_a_terminal(self) -> None:
        plan = self.plan(
            Opening(FILE, 12),
            EditorOfTheLine("code -g {file}:{line}"),
            environ={"VISUAL": "vim", "EDITOR": "vi"},
        )
        assert plan.words == ["code", "-g", f"{FILE}:12"]

    def test_the_shell_wins_when_only_a_file_set_the_editor(self) -> None:
        plan = self.plan(Opening(FILE, 12), "code {file}", environ={"EDITOR": "vi"})
        assert plan.words[0] == "vi"

    def test_the_editor_setting_runs_apart_from_a_window(self) -> None:
        plan = self.plan(Opening(FILE, 12), "subl {file}", terminal=False)
        assert plan == editor.Launch(["subl", str(FILE)], FILE)

    def test_an_editor_setting_that_does_not_parse_says_why(self) -> None:
        plan = self.plan(Opening(FILE, 12), 'code "{file}')
        assert plan.file is None
        assert plan.reason.startswith("The editor setting does not parse: ")

    def test_an_editor_of_the_shell_that_does_not_parse_beats_the_setting(
        self,
    ) -> None:
        plan = self.plan(Opening(FILE, 12), "code {file}", environ={"EDITOR": 'vi "'})
        assert plan.reason == "$EDITOR does not parse: No closing quotation."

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

    @pytest.mark.parametrize("name", ["build.py", "run.bat", "page.hta", "notes.txt"])
    @pytest.mark.parametrize(
        ("platform", "words"),
        [("win32", ["notepad.exe"]), ("darwin", ["open", "-t"])],
    )
    def test_a_window_shows_a_text_source_and_never_runs_it(
        self, platform: str, words: list[str], name: str
    ) -> None:
        """The program of a suffix can run a script, so its suffix chooses none."""
        file = Path("/src/fw") / name
        plan = self.plan(Opening(file, 7), terminal=False, platform=platform)
        assert plan == editor.Launch([*words, str(file)], file)

    @pytest.mark.parametrize("platform", ["win32", "darwin"])
    def test_a_document_keeps_its_own_program_on_each_system(
        self, platform: str
    ) -> None:
        deck = Path("/src/fw/plan.pptx")
        found = Opening(deck, own_program=True)
        plan = self.plan(found, terminal=False, platform=platform)
        assert plan == editor.Launch(editor.system_default(deck, platform), deck)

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

        class Process:
            def wait(self) -> int:
                return 0

        def popen(words, **kw) -> Process:
            seen.append((words, kw))
            return Process()

        monkeypatch.setattr(editor.subprocess, "Popen", popen)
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


def program(code: int, error: str = "", out: str = "") -> list[str]:
    """Return a command of a real program that writes *error*, then ends with *code*."""
    script = (
        "import sys;"
        f"sys.stdout.write({out!r});sys.stderr.write({error!r});sys.exit({code})"
    )
    return [sys.executable, "-c", script]


class TestStartedFailure:
    """A program that ends with an error soon after its start tells why."""

    def test_an_error_exit_gives_its_code_its_last_lines_and_the_setting(
        self,
    ) -> None:
        error = "one\ntwo\nthree\nfour\nterminal: cannot open display\n"
        started = editor.start(program(4, error), FILE)
        assert started is not None
        said = started.failure(10)
        assert "ended with code 4." in said
        assert "Reason: three four terminal: cannot open display." in said
        assert "one" not in said.replace("Set the editor", "")
        assert "editor setting" in said
        assert "foot nvim +{line} {file}" in said

    def test_the_reason_is_short(self) -> None:
        started = editor.start(program(1, "x" * 5000), FILE)
        assert started is not None
        said = started.failure(10)
        assert len(said) < editor.STDERR_CHARS + 200

    def test_a_clean_exit_is_no_failure(self) -> None:
        started = editor.start(program(0, "warning"), FILE)
        assert started is not None
        assert started.failure(10) == ""
        assert started.said == f"Opened {FILE.name} with {Path(sys.executable).name}."

    def test_a_program_that_stays_open_is_no_failure_and_is_not_waited_for(
        self,
    ) -> None:
        sleeper = [sys.executable, "-c", "import time;time.sleep(30)"]
        started = editor.start(sleeper, FILE)
        assert started is not None
        began = time.monotonic()
        assert started.failure(0.2) == ""
        assert time.monotonic() - began < 5
        started._process.kill()
        assert started._ended.wait(10)

    def test_a_program_that_writes_much_never_blocks_on_its_error_output(
        self,
    ) -> None:
        """A full pipe held the program for ever, so it never ended."""
        loud = "import sys;sys.stderr.write('e' * 1_000_000);sys.exit(2)"
        started = editor.start([sys.executable, "-c", loud], FILE)
        assert started is not None
        assert "ended with code 2." in started.failure(30)

    def test_the_system_opener_of_windows_is_named(self) -> None:
        assert editor.opened_line(FILE, None) == (
            f"Opened {FILE.name} with the system opener."
        )

    def test_an_ended_program_leaves_no_zombie(self) -> None:
        started = editor.start(program(0), FILE)
        assert started is not None
        assert started._ended.wait(10)
        assert started._process.returncode == 0

    def test_a_file_that_cannot_be_read_back_gives_no_reason(self) -> None:
        class Closed:
            def seek(self, *_a):
                raise ValueError("closed")

            def close(self) -> None:
                pass

        assert editor._last_lines(Closed()) == ""  # type: ignore[arg-type]


class TestAWebPage:
    """The original of a result can be a web page, which only a browser opens."""

    PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345"
    SCREEN = {"DISPLAY": ":0"}

    def plan(self, platform: str, environ: dict[str, str], **given) -> editor.Launch:
        given = {"terminal": True, "editor": "code {file}"} | given
        found = Opening(address=self.PAGE)
        return editor.launch(found, environ=environ, platform=platform, **given)

    @pytest.mark.parametrize("terminal", [True, False])
    @pytest.mark.parametrize(
        ("platform", "environ", "words"),
        [
            ("linux", SCREEN, ["xdg-open", PAGE]),
            ("linux", {"WAYLAND_DISPLAY": "wayland-0"}, ["xdg-open", PAGE]),
            # A screen that ssh carries to the machine of the person.
            ("linux", SCREEN | {"SSH_CONNECTION": "x"}, ["xdg-open", PAGE]),
            ("darwin", {}, ["open", PAGE]),
            ("win32", {}, None),
        ],
    )
    def test_the_browser_of_the_desktop_opens_it(
        self, platform, environ, words, terminal
    ) -> None:
        """No editor opens a page, whatever the settings and the shell name."""
        plan = self.plan(platform, environ | {"EDITOR": "vi"}, terminal=terminal)
        assert plan == editor.Launch(words, address=self.PAGE)
        assert plan.foreground is False
        assert plan.target == self.PAGE

    @pytest.mark.parametrize(
        ("platform", "environ"),
        [
            ("linux", {"BROWSER": "w3m", "EDITOR": "vi"}),
            ("linux", {"SSH_CONNECTION": "x"}),
            # WSL with no screen of Linux, where xdg-open finds a text browser.
            ("linux", {"WSL_DISTRO_NAME": "Example", "WSL_INTEROP": "/run/x"}),
            ("darwin", {"SSH_CONNECTION": "x"}),
            ("win32", {"SSH_CONNECTION": "x"}),
        ],
    )
    def test_with_no_desktop_the_message_holds_the_address(
        self, platform, environ
    ) -> None:
        """A browser of the text terminal would draw over the picker."""
        plan = self.plan(platform, environ)
        assert plan.words is None
        assert plan.target is None
        assert plan.refusal == f"{editor.NO_DESKTOP} {self.PAGE}"

    def test_the_process_gives_the_desktop_by_default(self, monkeypatch) -> None:
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        found = Opening(address=self.PAGE)
        monkeypatch.setenv("DISPLAY", ":0")
        with_one = editor.launch(found, editor="", terminal=False, platform="linux")
        assert with_one.target == self.PAGE
        monkeypatch.delenv("DISPLAY")
        without = editor.launch(found, editor="", terminal=False, platform="linux")
        assert without.target is None

    def test_a_file_is_the_target_and_a_reason_alone_is_the_refusal(self) -> None:
        plan = editor.launch(
            Opening(FILE, 3), editor="", terminal=True, environ={"EDITOR": "vi"}
        )
        assert plan.target == FILE
        gone = editor.launch(Opening(missing="Gone."), editor="", terminal=True)
        assert (gone.target, gone.refusal) == (None, "Gone.")

    def test_the_line_names_the_page_and_the_browser(self) -> None:
        said = f"Opened {self.PAGE} in the browser."
        assert editor.opened_line(self.PAGE, ["xdg-open", self.PAGE]) == said
        assert editor.opened_line(self.PAGE, None) == said

    def test_a_browser_that_fails_leaves_the_address(self) -> None:
        started = editor.start(program(3, "no browser found\n"), self.PAGE)
        assert started is not None
        said = started.failure(10)
        assert "ended with code 3. Reason: no browser found." in said
        assert said.endswith(f"{editor.PAGE_HINT} {self.PAGE}")
        assert "editor setting" not in said


class TestTheRuleOfOpen:
    """Each class of source opens by one rule, on a terminal and in a window.

    ``copies.opening()`` says where a source opens, and ``launch()`` says
    which program opens it there. A text file of this machine opens whole
    in the editor at its line. A PDF and an Office file go to the system
    opener, by their language, also as one chunk with no place. A text
    of a server opens from a copy of its chunk.
    """

    CODE = Chunk(FILE, "", "function", "cpp", "arm", 12, 27)
    PDF = Chunk(
        Path("/specs/fips.pdf"), "", "section", "pdf", "AES", 1, 9, PageRange(4, 5)
    )
    DOCX = Chunk(
        Path("/specs/plan.docx"), "", "section", "docx", "Plan", 1, 3, Section("2", "")
    )
    # A document of more than max_chunks chunks is one chunk with lines
    # and no place. Its language still says that it is no text.
    BIG_PDF = Chunk(Path("/specs/big.pdf"), "", "file", "pdf", "big.pdf", 1, 900)
    BIG_DECK = Chunk(Path("/talks/big.pptx"), "", "file", "pptx", "big", 1, 80)

    @staticmethod
    def open(found: Opening, *, terminal: bool, setting: str = "") -> editor.Launch:
        return editor.launch(
            found,
            editor=setting,
            terminal=terminal,
            environ={"VISUAL": "nvim"},
            platform="linux",
        )

    def test_a_text_file_opens_whole_at_its_line_in_the_terminal(self) -> None:
        plan = self.open(
            opening(self.CODE, documents=DOCUMENTS, remote=False), terminal=True
        )
        assert plan == editor.Launch(["nvim", "+12", str(FILE)], FILE, foreground=True)

    def test_the_editor_setting_opens_a_text_file_whole_at_its_line_in_a_window(
        self,
    ) -> None:
        found = opening(self.CODE, documents=DOCUMENTS, remote=False)
        setting = "code -g {file}:{line}"
        on_a_terminal = self.open(found, terminal=True, setting=setting)
        in_a_window = self.open(found, terminal=False, setting=setting)
        assert in_a_window.words == ["code", "-g", f"{FILE}:12"]
        assert in_a_window.foreground is False
        assert on_a_terminal.words == ["nvim", "+12", str(FILE)]
        assert on_a_terminal.foreground is True

    def test_a_window_with_no_editor_setting_gives_a_text_file_to_the_system(
        self,
    ) -> None:
        plan = self.open(
            opening(self.CODE, documents=DOCUMENTS, remote=False), terminal=False
        )
        assert plan == editor.Launch(["xdg-open", str(FILE)], FILE)

    @pytest.mark.parametrize("terminal", [True, False])
    @pytest.mark.parametrize("setting", ["", "code -g {file}:{line}"])
    @pytest.mark.parametrize("name", ["PDF", "DOCX", "BIG_PDF", "BIG_DECK"])
    def test_a_document_goes_to_the_system_opener(
        self, name: str, setting: str, terminal: bool
    ) -> None:
        document = getattr(self, name)
        found = opening(document, documents=DOCUMENTS, remote=False)
        plan = self.open(found, terminal=terminal, setting=setting)
        assert plan == editor.Launch(["xdg-open", str(document.path)], document.path)

    def test_a_text_of_a_server_opens_a_copy_of_its_chunk(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        found = opening(
            self.CODE, documents=DOCUMENTS, remote=True, text="int arm(void);"
        )
        plan = self.open(found, terminal=True)
        assert plan.words is not None
        assert plan.words[:2] == ["nvim", "+1"]
        copy = Path(plan.words[2])
        assert copy.read_text() == "int arm(void);"
        assert copy != FILE
        assert plan.foreground is True

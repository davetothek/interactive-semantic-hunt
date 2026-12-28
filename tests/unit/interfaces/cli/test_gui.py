"""Test ``ish gui``: open the window of a tree, or put a launcher in the menu."""

import builtins
import logging
import pkgutil
import runpy
import socket
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces import launcher
from ish.interfaces.cli import STOPPED, gui
from ish.interfaces.python.api import Ish


def finds(*present: str):
    return lambda name: object() if name in present else None


class TestToolkit:
    def test_no_pywebview_draws_no_window(self) -> None:
        assert gui.toolkit("darwin", finds()) == ""

    def test_macos_and_windows_draw_with_the_webview_of_the_system(self) -> None:
        assert gui.toolkit("darwin", finds("webview")) == "native"
        assert gui.toolkit("win32", finds("webview")) == "native"

    def test_linux_names_gtk_first_then_qt(self) -> None:
        assert gui.toolkit("linux", finds("webview")) == ""
        assert gui.toolkit("linux", finds("webview", "gi", "qtpy")) == "gtk"
        assert gui.toolkit("linux", finds("webview", "qtpy")) == "qt"


class FakeIsh:
    opened: list[Path] = []

    def __init__(self, path: Path) -> None:
        self.path = path
        FakeIsh.opened.append(path)

    def __enter__(self) -> "FakeIsh":
        return self

    def __exit__(self, *_exc) -> None:
        pass


@pytest.fixture()
def shown(monkeypatch) -> list[dict]:
    """Record each window the command shows, in place of showing it."""
    from ish.interfaces.gui import app

    seen: list[dict] = []
    FakeIsh.opened = []
    monkeypatch.setattr(gui, "Ish", FakeIsh)
    monkeypatch.setattr(
        app,
        "run",
        lambda session, **kwargs: seen.append({"session": session, **kwargs}),
    )
    return seen


class TestMain:
    def test_a_path_that_is_no_directory_is_refused(
        self, tmp_path: Path, caplog
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="ish"):
            assert gui.main([str(tmp_path / "gone")]) == 1
        assert "is no directory" in caplog.text

    def test_a_config_that_does_not_read_opens_no_window(
        self, tmp_path: Path, shown, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(gui, "Ish", Ish)
        (tmp_path / "ish.toml").write_text("= x")
        with caplog.at_level(logging.ERROR, logger="ish"):
            assert gui.main([str(tmp_path), "--browser"]) == 1
        assert "ish.toml" in caplog.text
        assert shown == []

    def test_the_window_opens_the_tree(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "native")
        assert gui.main([str(tmp_path)]) == 0
        assert FakeIsh.opened == [tmp_path.resolve()]
        assert shown[0]["native"] is True
        assert shown[0]["config_path"] == gui.user_config_path()

    @pytest.mark.parametrize(
        ("flags", "level"),
        [([], logging.WARNING), (["-v"], logging.INFO), (["-vv"], logging.DEBUG)],
    )
    def test_verbose_logs_more(
        self, tmp_path: Path, shown, monkeypatch, flags: list[str], level: int
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "native")
        assert gui.main([str(tmp_path), *flags]) == 0
        assert logging.getLogger("ish").level == level

    def test_browser_asks_for_a_tab(self, tmp_path: Path, shown, monkeypatch) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "native")
        assert gui.main([str(tmp_path), "--browser"]) == 0
        assert shown[0]["native"] is False

    def test_a_machine_that_cannot_draw_a_window_says_so(
        self, tmp_path: Path, shown, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "")
        with caplog.at_level(logging.WARNING, logger="ish"):
            assert gui.main([str(tmp_path)]) == 0
        assert shown[0]["native"] is False
        assert "opens in a browser" in caplog.text

    def test_without_the_extra_it_names_the_extra(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        real = builtins.__import__

        def refuse(name, globals_=None, locals_=None, fromlist=(), level=0):
            if name == "ish.interfaces.gui" and "app" in (fromlist or ()):
                raise ImportError("No module named 'nicegui'")
            return real(name, globals_, locals_, fromlist, level)

        monkeypatch.setattr(builtins, "__import__", refuse)
        with caplog.at_level(logging.ERROR, logger="ish"):
            assert gui.main([str(tmp_path)]) == 1
        assert "[gui]" in caplog.text


class TestPort:
    """A tunnel to the window needs a port that stays the same."""

    def test_the_tab_takes_the_port_of_the_flag(self, tmp_path: Path, shown) -> None:
        with socket.create_server(("127.0.0.1", 0)) as held:
            port = held.getsockname()[1]
        assert gui.main([str(tmp_path), "--browser", "--port", str(port)]) == 0
        assert shown[0]["port"] == port

    def test_with_no_flag_the_window_chooses(self, tmp_path: Path, shown) -> None:
        assert gui.main([str(tmp_path), "--browser"]) == 0
        assert shown[0]["port"] is None

    def test_a_port_that_is_taken_is_refused_in_one_line(
        self, tmp_path: Path, shown, capsys
    ) -> None:
        with socket.create_server(("127.0.0.1", 0)) as held:
            port = held.getsockname()[1]
            assert gui.main([str(tmp_path), "--browser", "--port", str(port)]) == 1
        said = capsys.readouterr().err
        assert f"Cannot use port {port}: " in said
        assert said.count("\n") == 1
        # The tree does not open for a window that cannot show.
        assert (shown, FakeIsh.opened) == ([], [])

    @pytest.mark.parametrize("text", ["0", "65536", "-1", "http", "80.5", ""])
    def test_a_number_that_is_no_port_is_refused(
        self, tmp_path: Path, shown, capsys, text: str
    ) -> None:
        with pytest.raises(SystemExit) as stopped:
            gui.main([str(tmp_path), "--browser", f"--port={text}"])
        assert stopped.value.code == 2
        assert f"{text!r} is no port" in capsys.readouterr().err
        assert shown == []

    @pytest.mark.parametrize("text", ["1", "65535"])
    def test_the_first_and_the_last_port_pass(self, text: str) -> None:
        assert gui._parser().parse_args(["--port", text]).port == int(text)

    def test_a_machine_that_cannot_draw_a_window_takes_a_port(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        """Its tab needs a port too, and a person who gives one wants the tab."""
        monkeypatch.setattr(gui, "toolkit", lambda: "")
        monkeypatch.setattr(gui.sys, "platform", "linux")

        def never(**_kw) -> bool:
            raise AssertionError("offered a window to a line that wants a tab")

        with socket.create_server(("127.0.0.1", 0)) as held:
            port = held.getsockname()[1]
        line = [str(tmp_path), "--port", str(port)]
        assert gui.main(line, ask_first=never, interactive=lambda: True) == 0
        assert (shown[0]["port"], shown[0]["native"]) == (port, False)

    def test_it_makes_its_first_daemon_client_before_the_window_shows(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        """An update of the disk then changes no version that the window asks for."""
        made: list[int] = []
        build = bootstrap.build_daemon

        def built(*given, **named):
            made.append(len(FakeIsh.opened))
            return build(*given, **named)

        monkeypatch.setattr(bootstrap, "build_daemon", built)
        assert gui.main([str(tmp_path), "--browser"]) == 0
        assert made == [0]
        assert len(shown) == 1

    def test_a_desktop_window_takes_no_port(
        self, tmp_path: Path, shown, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "native")
        with pytest.raises(SystemExit) as stopped:
            gui.main([str(tmp_path), "--port", "8000"])
        assert stopped.value.code == 2
        assert "--port needs --browser" in capsys.readouterr().err
        assert shown == []


class TestCtrlCStopsTheWindow:
    """The line of a tab says to press ctrl+c, which printed a traceback."""

    @pytest.fixture(autouse=True)
    def _stopped(self, monkeypatch) -> None:
        from ish.interfaces.gui import app
        from ish.interfaces.python import api

        def stop(session, **_kwargs) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(app, "run", stop)
        monkeypatch.setattr(api, "Ish", FakeIsh)
        monkeypatch.setattr(gui, "Ish", FakeIsh)

    def test_the_ish_gui_program_ends_with_one_line(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        root = Path(__file__).parents[4]
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        program = pkgutil.resolve_name(project["project"]["scripts"]["ish-gui"])
        monkeypatch.setattr(sys, "argv", ["ish-gui", "--browser", str(tmp_path)])
        assert program() == STOPPED
        assert capsys.readouterr().err == "ish: stopped\n"

    def test_the_module_ends_with_one_line(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """ish starts the module again after an install."""
        monkeypatch.delitem(sys.modules, gui.MODULE)
        monkeypatch.setattr(sys, "argv", ["gui", "--browser", str(tmp_path)])
        with pytest.raises(SystemExit) as stopped:
            runpy.run_module(gui.MODULE, run_name="__main__")
        assert stopped.value.code == STOPPED
        assert capsys.readouterr().err == "ish: stopped\n"


class TestPywebviewToolkit:
    """pywebview tried GTK first and printed a traceback where only Qt was."""

    def test_the_toolkit_that_is_there_is_named(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        monkeypatch.delenv("PYWEBVIEW_GUI", raising=False)
        monkeypatch.delenv("QT_LOGGING_RULES", raising=False)
        monkeypatch.setattr(gui, "toolkit", lambda: "qt")
        assert gui.main([str(tmp_path)]) == 0
        assert gui.os.environ["PYWEBVIEW_GUI"] == "qt"
        assert gui.os.environ["QT_LOGGING_RULES"] == gui.QUIET_QT
        assert shown[0]["native"] is True

    def test_a_toolkit_the_person_named_wins(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        monkeypatch.setenv("PYWEBVIEW_GUI", "gtk")
        monkeypatch.setenv("QT_LOGGING_RULES", "*.debug=true")
        monkeypatch.setattr(gui, "toolkit", lambda: "qt")
        assert gui.main([str(tmp_path)]) == 0
        assert gui.os.environ["PYWEBVIEW_GUI"] == "gtk"
        assert gui.os.environ["QT_LOGGING_RULES"] == "*.debug=true"


class TestInstallLauncher:
    def test_the_launcher_of_this_system_is_made(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        seen: list[Path] = []
        monkeypatch.setattr(
            launcher, "install_for", lambda tree: seen.append(tree) or tmp_path / "x"
        )
        assert gui.main([str(tmp_path), "--install-launcher"]) == 0
        assert seen == [tmp_path.resolve()]
        assert capsys.readouterr().out == f"{tmp_path / 'x'}\n"

    def test_a_place_with_an_escape_sequence(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        place = Path("/odd\x1b[2J\nname")
        monkeypatch.setattr(launcher, "install_for", lambda tree: place)
        assert gui.main([str(tmp_path), "--install-launcher"]) == 0
        assert capsys.readouterr().out == "/odd[2J name\n"

    def test_a_launcher_the_system_refuses_says_why(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        def refuse(tree: Path) -> Path:
            raise launcher.LauncherError("PowerShell could not make the shortcut")

        monkeypatch.setattr(launcher, "install_for", refuse)
        with caplog.at_level(logging.ERROR, logger="ish"):
            assert gui.main([str(tmp_path), "--install-launcher"]) == 1
        assert "could not make the shortcut" in caplog.text


class Asked:
    """Answer the questions of the offer, and keep what it wrote."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.lines: list[str] = []

    def ask(self, question: str) -> str:
        self.lines.append(question)
        return self.answers.pop(0)

    def write(self, text: str) -> None:
        self.lines.append(text)


class TestOffer:
    """A machine with no window library said so, and installed nothing."""

    @pytest.fixture()
    def planned(self, monkeypatch) -> list[str]:
        from ish.interfaces import extras

        asked: list[str] = []

        def plan(extra: str) -> extras.Plan:
            asked.append(extra)
            return extras.Plan(["pipx", "inject", "ish", extra], lasting=True)

        monkeypatch.setattr(extras, "plan", plan)
        return asked

    @staticmethod
    def worked(words, check, cwd):
        return subprocess.CompletedProcess(words, 0)

    @pytest.mark.parametrize(
        ("answer", "extra"), [("", "gui-qt"), ("1", "gui-qt"), ("2", "gui-gtk")]
    )
    def test_linux_asks_for_qt_or_gtk(self, planned, answer: str, extra: str) -> None:
        asked = Asked(answer)
        done = gui.offer(
            window_library=False,
            platform="linux",
            ask=asked.ask,
            write=asked.write,
            run=self.worked,
        )
        assert done is True
        assert planned == [extra]
        assert any("Qt:" in line for line in asked.lines)
        assert any(line.startswith("Running: pipx inject") for line in asked.lines)

    @pytest.mark.parametrize("answer", ["3", "x"])
    def test_linux_can_say_no(self, planned, answer: str) -> None:
        asked = Asked(answer)
        assert (
            gui.offer(
                window_library=True, platform="linux", ask=asked.ask, write=asked.write
            )
            is False
        )
        assert planned == []
        assert any("open it in the browser" in line for line in asked.lines)

    def test_with_no_library_the_last_choice_is_not_now(self, planned) -> None:
        asked = Asked("3")
        gui.offer(
            window_library=False, platform="linux", ask=asked.ask, write=asked.write
        )
        assert any("not now" in line for line in asked.lines)

    @pytest.mark.parametrize(
        ("answer", "done"), [("", True), ("yes", True), ("n", False)]
    )
    def test_macos_and_windows_ask_for_the_extra_alone(
        self, planned, answer: str, done: bool
    ) -> None:
        asked = Asked(answer)
        result = gui.offer(
            window_library=False,
            platform="darwin",
            ask=asked.ask,
            write=asked.write,
            run=self.worked,
        )
        assert result is done
        assert planned == (["gui"] if done else [])

    def test_an_install_that_fails_gives_the_command_to_run(self, planned) -> None:
        asked = Asked("1")

        def failed(words, check, cwd):
            return subprocess.CompletedProcess(words, 1)

        assert (
            gui.offer(
                window_library=False,
                platform="linux",
                ask=asked.ask,
                write=asked.write,
                run=failed,
            )
            is False
        )
        assert any("Run it by hand: pipx inject" in line for line in asked.lines)

    def test_an_install_an_upgrade_may_undo_says_so(self, monkeypatch) -> None:
        from ish.interfaces import extras

        monkeypatch.setattr(
            extras, "plan", lambda extra: extras.Plan(["uv"], lasting=False)
        )
        asked = Asked("1")
        gui.offer(
            window_library=False,
            platform="linux",
            ask=asked.ask,
            write=asked.write,
            run=self.worked,
        )
        assert any("An upgrade of ish may remove it" in line for line in asked.lines)


class TestStartAgain:
    """After the install, the window starts in an interpreter that imports it."""

    @staticmethod
    def no_window_library(monkeypatch) -> None:
        real = builtins.__import__

        def refuse(name, globals_=None, locals_=None, fromlist=(), level=0):
            if name == "ish.interfaces.gui" and "app" in (fromlist or ()):
                raise ImportError("No module named 'nicegui'")
            return real(name, globals_, locals_, fromlist, level)

        monkeypatch.setattr(builtins, "__import__", refuse)

    def test_with_no_library_the_offer_installs_and_starts_again(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        self.no_window_library(monkeypatch)
        offered: list[bool] = []
        started: list[list[str]] = []

        def ask_first(*, window_library: bool) -> bool:
            offered.append(window_library)
            return True

        code = gui.main(
            [str(tmp_path)],
            ask_first=ask_first,
            interactive=lambda: True,
            again=lambda program, words: started.append(words),
        )
        assert code == 0
        assert offered == [False]
        words = [sys.executable, "-P", "-m", gui.MODULE, str(tmp_path)]
        assert started == [words]

    def test_with_no_library_a_refusal_names_the_extra(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        self.no_window_library(monkeypatch)
        with caplog.at_level(logging.ERROR, logger="ish"):
            code = gui.main(
                [str(tmp_path)],
                ask_first=lambda **_kw: False,
                interactive=lambda: True,
            )
        assert code == 1
        assert "[gui]" in caplog.text

    def test_linux_with_no_toolkit_offers_one(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "")
        monkeypatch.setattr(gui.sys, "platform", "linux")
        offered: list[bool] = []
        started: list[list[str]] = []

        def ask_first(*, window_library: bool) -> bool:
            offered.append(window_library)
            return True

        code = gui.main(
            [str(tmp_path)],
            ask_first=ask_first,
            interactive=lambda: True,
            again=lambda program, words: started.append(words),
        )
        assert (code, offered, shown) == (0, [True], [])
        assert started[0][-1] == str(tmp_path)

    def test_linux_with_no_toolkit_and_a_no_opens_a_tab(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "")
        monkeypatch.setattr(gui.sys, "platform", "linux")
        code = gui.main(
            [str(tmp_path)], ask_first=lambda **_kw: False, interactive=lambda: True
        )
        assert code == 0
        assert shown[0]["native"] is False

    def test_a_launcher_with_no_terminal_is_asked_nothing(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "")
        monkeypatch.setattr(gui.sys, "platform", "linux")

        def never(**_kw) -> bool:
            raise AssertionError("asked with no terminal")

        assert (
            gui.main([str(tmp_path)], ask_first=never, interactive=lambda: False) == 0
        )
        assert shown[0]["native"] is False

    def test_a_terminal_is_one_that_reads_and_writes(self, monkeypatch) -> None:
        monkeypatch.setattr(gui.sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(gui.sys.stdout, "isatty", lambda: False, raising=False)
        assert gui._on_a_terminal() is False

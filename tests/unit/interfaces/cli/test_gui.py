"""Test ``ish gui``: open the window of a tree, or put a launcher in the menu."""

import builtins
import logging
import sys
from pathlib import Path

import pytest

from ish.interfaces.cli import gui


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

    def test_the_window_opens_the_tree(
        self, tmp_path: Path, shown, monkeypatch
    ) -> None:
        monkeypatch.setattr(gui, "toolkit", lambda: "native")
        assert gui.main([str(tmp_path)]) == 0
        assert FakeIsh.opened == [tmp_path.resolve()]
        assert shown[0]["native"] is True
        assert shown[0]["config_path"] == gui.user_config_path()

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
    def test_linux_writes_a_launcher_of_the_tree(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        tree = tmp_path / "fw"
        tree.mkdir()
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setattr(gui.shutil, "which", lambda _name: "/usr/bin/ish")
        monkeypatch.setenv("PATH", "/opt/mise/bin:/usr/bin")
        assert gui.main([str(tree), "--install-launcher"]) == 0
        written = Path(capsys.readouterr().out.strip())
        assert written.parent == tmp_path / "data" / "applications"
        text = written.read_text(encoding="utf-8")
        assert f"Exec=env PATH=/opt/mise/bin:/usr/bin /usr/bin/ish gui {tree}" in text

    def test_without_ish_on_the_path_the_running_program_is_named(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        monkeypatch.setattr(gui.Path, "home", lambda: tmp_path)
        monkeypatch.setattr(gui.shutil, "which", lambda _name: None)
        monkeypatch.setattr(sys, "argv", ["/opt/ish/bin/ish"])
        assert gui.main([str(tmp_path), "--install-launcher"]) == 0
        written = Path(capsys.readouterr().out.strip())
        assert written.is_relative_to(tmp_path / ".local" / "share")
        assert "/opt/ish/bin/ish gui" in written.read_text(encoding="utf-8")

    def test_another_system_is_refused(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(sys, "platform", "darwin")
        with caplog.at_level(logging.ERROR, logger="ish"):
            assert gui.main([str(tmp_path), "--install-launcher"]) == 1
        assert "Linux only" in caplog.text

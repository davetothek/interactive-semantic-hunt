"""Test ish doctor, the report on a terminal."""

import threading
from pathlib import Path

import pytest

from ish.interfaces import doctor
from ish.interfaces.cli import doctor as program
from ish.interfaces.cli import run

REPORT = [
    doctor.Check("Config", doctor.OK, "reads", "never shown"),
    doctor.Check("Embedder", doctor.FAIL, "refused", "Start it."),
]


class FakeIsh:
    def __init__(self, path: Path) -> None:
        self.path = path

    def close(self) -> None:
        pass


class TestRender:
    def test_each_check_is_a_line_and_a_fix_follows_what_is_not_ok(self) -> None:
        assert program.render(REPORT, color=False) == (
            "  ok  Config: reads\nFAIL  Embedder: refused\n      Start it."
        )

    def test_a_terminal_colors_the_mark(self) -> None:
        assert "\x1b[31mFAIL\x1b[0m" in program.render(REPORT, color=True)


class TestMain:
    def test_a_failed_check_exits_with_one(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(program, "Ish", FakeIsh)
        monkeypatch.setattr(program.doctor, "run", lambda path, session: REPORT)
        assert run(["doctor", str(tmp_path)]) == 1
        assert "Embedder: refused" in capsys.readouterr().out

    def test_no_failed_check_exits_with_zero(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(program, "Ish", FakeIsh)
        monkeypatch.setattr(program.doctor, "run", lambda path, session: REPORT[:1])
        assert program.main([str(tmp_path)]) == 0

    @pytest.mark.parametrize(
        "content",
        [b"x = = 1\n", b"# \xe6\n", "max_chunks = 5\n".encode("utf-16")],
        ids=["toml", "latin1", "utf16"],
    )
    def test_a_config_file_that_does_not_parse_gets_a_report(
        self, tmp_path: Path, monkeypatch, capsys, content: bytes
    ) -> None:
        """A traceback stood in place of the check that explains the file."""
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        path = tmp_path / "config" / "ish" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        assert run(["doctor", str(tmp_path)]) == 1
        shown = capsys.readouterr().out
        assert shown.startswith(f"FAIL  Config: {path}: ")
        assert "Fix the TOML." in shown

    def test_a_tree_that_gives_no_answer_ends(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        back, done = threading.Event(), threading.Event()

        def hang(path: str) -> None:
            back.wait()
            done.set()

        monkeypatch.setattr(program, "Ish", hang)
        monkeypatch.setattr(program, "OPEN_SECONDS", 0.05)
        try:
            assert run(["doctor", str(tmp_path)]) == 1
        finally:
            back.set()
            assert done.wait(60)
        said = f"ish doctor: {tmp_path}: it gave no answer in 0.05 s.\n"
        assert said in capsys.readouterr().err

    def test_a_session_that_does_not_close_holds_no_report(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        back, done = threading.Event(), threading.Event()

        class Held(FakeIsh):
            def close(self) -> None:
                back.wait()
                done.set()

        monkeypatch.setattr(program, "Ish", Held)
        monkeypatch.setattr(program, "CLOSE_SECONDS", 0.05)
        monkeypatch.setattr(program.doctor, "run", lambda path, session: REPORT[:1])
        try:
            assert run(["doctor", str(tmp_path)]) == 0
        finally:
            back.set()
            assert done.wait(60)
        assert "Config: reads" in capsys.readouterr().out


def test_a_check_shows_no_control_character_and_keeps_the_color_of_its_mark() -> None:
    """A check names a tree, a config file, or the error of a server."""
    check = doctor.Check("Tree", doctor.FAIL, "a\x1b[2J", "Run b\x9b.")
    assert program.render([check], color=True) == (
        "\x1b[31mFAIL\x1b[0m  Tree: a[2J\n      Run b."
    )

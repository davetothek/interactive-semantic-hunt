"""Test ish doctor, the report on a terminal."""

from pathlib import Path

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

    def __enter__(self) -> "FakeIsh":
        return self

    def __exit__(self, *_exc) -> None:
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


def test_a_check_shows_no_control_character_and_keeps_the_color_of_its_mark() -> None:
    """A check names a tree, a config file, or the error of a server."""
    check = doctor.Check("Tree", doctor.FAIL, "a\x1b[2J", "Run b\x9b.")
    assert program.render([check], color=True) == (
        "\x1b[31mFAIL\x1b[0m  Tree: a[2J\n      Run b."
    )

"""Test ish update: ask PyPI now, and update with the tool that installed ish."""

import subprocess
from pathlib import Path

import pytest

from ish.interfaces import installed
from ish.interfaces.cli import run
from ish.interfaces.cli import update as program
from ish.interfaces.updates import PACKAGE


@pytest.fixture(autouse=True)
def running(monkeypatch) -> None:
    monkeypatch.setattr(installed, "version", lambda: "0.17.0")
    monkeypatch.setattr(program, "version", lambda: "0.17.0")


def pipx(tmp_path: Path) -> Path:
    (tmp_path / "pipx_metadata.json").write_text("{}")
    return tmp_path


class Recorder:
    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.ran: list[list[str]] = []

    def __call__(self, words, check, cwd):
        self.ran.append(words)
        return subprocess.CompletedProcess(words, self.code)


class TestUpdate:
    def test_it_asks_pypi_now_whatever_was_kept(self, tmp_path, capsys) -> None:
        from ish.interfaces import updates

        updates.latest(ask=lambda: "0.17.0")
        recorder = Recorder()
        code = program.main(
            [], ask=lambda: "0.18.0", prefix=pipx(tmp_path), run=recorder
        )
        assert code == 0
        assert recorder.ran == [["pipx", "upgrade", PACKAGE]]
        out = capsys.readouterr().out
        assert "ish 0.18.0 is out, and this is 0.17.0." in out
        assert f"Running: pipx upgrade {PACKAGE}" in out
        assert "Updated to 0.18.0." in out

    def test_check_installs_nothing(self, tmp_path, capsys) -> None:
        recorder = Recorder()
        code = program.main(
            ["--check"], ask=lambda: "0.18.0", prefix=pipx(tmp_path), run=recorder
        )
        assert (code, recorder.ran) == (0, [])
        assert capsys.readouterr().out.endswith("Run: ish update\n")

    def test_the_newest_says_so(self, tmp_path, capsys) -> None:
        assert program.main([], ask=lambda: "0.17.0", prefix=tmp_path) == 0
        assert capsys.readouterr().out == "ish 0.17.0 is the newest version.\n"

    def test_no_answer_from_pypi_fails(self, tmp_path, capsys) -> None:
        assert program.main([], ask=lambda: None, prefix=tmp_path) == 1
        assert "PyPI did not say" in capsys.readouterr().err

    def test_a_tool_it_cannot_name_runs_nothing(self, tmp_path, capsys) -> None:
        recorder = Recorder()
        code = program.main([], ask=lambda: "0.18.0", prefix=tmp_path, run=recorder)
        assert (code, recorder.ran) == (1, [])
        assert "pip install --upgrade" in capsys.readouterr().out

    def test_a_failed_update_names_the_command(self, tmp_path, capsys) -> None:
        code = program.main(
            [], ask=lambda: "0.18.0", prefix=pipx(tmp_path), run=Recorder(code=1)
        )
        assert code == 1
        assert f"Run it by hand: pipx upgrade {PACKAGE}" in capsys.readouterr().err

    def test_the_line_ish_update_runs_the_program(self, monkeypatch) -> None:
        given: list = []
        monkeypatch.setattr(program, "main", lambda words: given.append(words) or 0)
        assert run(["update", "--check"]) == 0
        assert given == [["--check"]]

    def test_the_defaults_read_this_environment_and_pypi(self, capsys) -> None:
        # The conftest leaves PyPI silent.
        assert program.main([]) == 1


class TestAPin:
    def test_a_pinned_tool_is_left_as_it_is(self, tmp_path, capsys) -> None:
        (tmp_path / "uv-receipt.toml").write_text(
            "[tool]\nrequirements = [{ name = "
            f'"{PACKAGE}", specifier = "==0.17.0" }}]\n'
        )
        recorder = Recorder()
        code = program.main([], ask=lambda: "0.18.0", prefix=tmp_path, run=recorder)
        assert (code, recorder.ran) == (0, [])
        assert "pinned to ==0.17.0, so ish update leaves it" in capsys.readouterr().out

"""Act on an answer of `ish ask` and `ish remote ask`: copy, open, chat."""

import base64
import re
import sys
from pathlib import Path

import pytest

from ish.interfaces import chat_log
from ish.interfaces.cli import actions, run
from ish.interfaces.cli import chat as chat_program
from ish.interfaces.cli import remote as remote_program
from ish.interfaces.cli.main import main
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_ask import (
    FENCED_CODE,
    FLAGS,
    FakeModel,
    FencedModel,
    _model,
    project,
)

__all__ = ["project"]

QUESTION = "what does the watchdog do"
OSC52 = re.compile(r"\x1b\]52;c;([A-Za-z0-9+/=]*)\x07")


def _ask(*flags: str) -> int:
    return main(["ask", QUESTION, *FLAGS, "--keep-chats", *flags])


def _copied(text: str) -> str:
    """Return the text that the one OSC 52 sequence in *text* copies."""
    [data] = OSC52.findall(text)
    return base64.b64decode(data).decode("utf-8")


def _terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make stdin, stdout, and stderr say they are a terminal."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)


def _keys(monkeypatch: pytest.MonkeyPatch, *keys: str) -> list[str]:
    """Give *keys* to the wait, one a read, and return what is left."""
    left = list(keys)
    monkeypatch.setattr(actions, "read_key", lambda: left.pop(0))
    return left


def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    def waited() -> str:
        raise AssertionError("the answer waited for a key")

    monkeypatch.setattr(actions, "read_key", waited)


class TestCopy:
    def test_a_pipe_gets_the_markdown_and_the_terminal_the_same_text(
        self, project: Path, monkeypatch, capsys, tmp_path
    ) -> None:
        _model(monkeypatch, FakeModel())
        tty = tmp_path / "tty"
        monkeypatch.setattr(actions, "TTY", str(tty))
        assert _ask() == 0
        piped = capsys.readouterr().out
        assert _ask("--copy") == 0
        assert capsys.readouterr().out == piped
        assert f"{_copied(tty.read_text())}\n" == piped

    def test_no_terminal_says_so_and_exits_zero(
        self, project: Path, monkeypatch, capsys, tmp_path
    ) -> None:
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(actions, "TTY", str(tmp_path / "gone" / "tty"))
        assert _ask("--copy") == 0
        captured = capsys.readouterr()
        assert captured.err.endswith(f"\n{actions.NO_TERMINAL}\n")
        assert "\x1b]52" not in captured.out

    def test_a_terminal_copies_the_markdown_a_pipe_gets(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        assert _ask() == 0
        piped = capsys.readouterr().out
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
        assert _ask("--copy", "--color", "never") == 0
        captured = capsys.readouterr()
        assert f"{_copied(captured.out)}\n" == piped
        # The Follow up line comes last, after the line of the copy.
        assert captured.err.endswith(
            f"\n{actions.COPIED}\nFollow up: ish chat --continue\n"
        )

    def test_a_brief_answer_copies_the_brief_text(
        self, project: Path, monkeypatch, capsys, tmp_path
    ) -> None:
        _model(monkeypatch, FakeModel())
        tty = tmp_path / "tty"
        monkeypatch.setattr(actions, "TTY", str(tty))
        assert _ask("--brief", "--copy") == 0
        assert f"{_copied(tty.read_text())}\n" == capsys.readouterr().out

    def test_a_copy_keeps_a_fenced_block_whole(
        self, project: Path, monkeypatch, capsys, tmp_path
    ) -> None:
        """A copy held the code of an answer as one line of text."""
        _model(monkeypatch, FencedModel())
        tty = tmp_path / "tty"
        monkeypatch.setattr(actions, "TTY", str(tty))
        assert _ask("--copy") == 0
        assert f"{FENCED_CODE}\n" in _copied(tty.read_text())


class TestActions:
    def test_the_line_of_the_keys_replaces_the_follow_up_line_until_the_end(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _keys(monkeypatch, "\r")
        assert _ask("--ask-actions", "--color", "never") == 0
        err = capsys.readouterr().err
        assert err.index(actions.LINE) < err.index("Follow up: ish chat --continue")
        assert err.endswith("\x1b[2KFollow up: ish chat --continue\n")
        assert err.count("Follow up:") == 1

    def test_off_by_default(self, project: Path, monkeypatch, capsys) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _no_wait(monkeypatch)
        assert _ask("--color", "never") == 0
        assert actions.LINE not in capsys.readouterr().err

    def test_a_pipe_never_waits(self, project: Path, monkeypatch, capsys) -> None:
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
        _no_wait(monkeypatch)
        assert _ask("--ask-actions") == 0
        assert actions.LINE not in capsys.readouterr().err

    def test_a_brief_answer_never_waits(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _no_wait(monkeypatch)
        assert _ask("--ask-actions", "--brief") == 0
        assert actions.LINE not in capsys.readouterr().err

    def test_c_goes_on_with_the_kept_answer_in_a_chat(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _keys(monkeypatch, "c")
        went: list[tuple] = []

        def chat(session, settings, **given) -> int:
            went.append((chat_log.last(session), given))
            return 0

        monkeypatch.setattr(chat_program, "run", chat)
        assert _ask("--ask-actions", "--color", "never") == 0
        [(kept, given)] = went
        assert kept is not None and kept.turns[0].question == QUESTION
        assert given["go_on"] is True
        assert given["follow_up"] == "ish chat --continue"
        assert "Follow up:" not in capsys.readouterr().err

    def test_c_with_keep_chats_off_says_so(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _keys(monkeypatch, "c", "\r")
        argv = ["ask", QUESTION, *FLAGS, "--no-keep-chats", "--ask-actions"]
        assert main(argv) == 0
        err = capsys.readouterr().err
        assert "No chat goes on with this answer: keep_chats is off.\n" in err
        assert "Follow up:" not in err

    def test_o_opens_the_source_of_that_number(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _keys(monkeypatch, "o", "1", "\r")
        ran: list[list[str]] = []
        real = actions.subprocess.run

        def editor(words, **given):
            # git runs through the same function, so pass every other command.
            if words[0] != "vi":
                return real(words, **given)
            ran.append(words)

        monkeypatch.setattr(actions.subprocess, "run", editor)
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.setenv("EDITOR", "vi")
        assert _ask("--ask-actions", "--color", "never") == 0
        assert ran == [["vi", "+1", str(project / "docs" / "boot.md")]]

    def test_y_copies_the_answer(self, project: Path, monkeypatch, capsys) -> None:
        _model(monkeypatch, FakeModel())
        assert _ask() == 0
        piped = capsys.readouterr().out
        _terminal(monkeypatch)
        _keys(monkeypatch, "y", "\r")
        assert _ask("--ask-actions", "--color", "never") == 0
        assert f"{_copied(capsys.readouterr().out)}\n" == piped

    def test_ctrl_c_exits_130(self, project: Path, monkeypatch) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _keys(monkeypatch, "\x03")
        assert _ask("--ask-actions") == 130


class TestRemoteActions:
    def test_copy_is_an_option_of_remote_ask_alone(
        self, served: Served, capsys
    ) -> None:
        assert run(["remote", "search", QUESTION, "--copy"]) == 1
        assert "--copy is an option of ish remote ask." in capsys.readouterr().err

    def test_copy_sends_the_markdown_of_the_answer(
        self, served: Served, monkeypatch, capsys, tmp_path
    ) -> None:
        _model(monkeypatch, FakeModel())
        tty = tmp_path / "tty"
        monkeypatch.setattr(actions, "TTY", str(tty))
        assert run(["remote", "ask", QUESTION, "--copy"]) == 0
        assert f"{_copied(tty.read_text())}\n" == capsys.readouterr().out

    def test_c_goes_on_in_the_chat_of_the_server_with_the_filters(
        self, served: Served, monkeypatch
    ) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _keys(monkeypatch, "c")
        went: list[dict] = []
        monkeypatch.setattr(
            remote_program, "chat", lambda settings, **given: went.append(given) or 0
        )
        argv = ["remote", "ask", QUESTION, "--ask-actions", "--under", "docs"]
        assert run(argv) == 0
        [given] = went
        assert given["go_on"] is True
        assert given["narrowing"]["under"] == "docs"
        assert given["follow_up"].startswith("ish remote chat --continue")

    def test_ctrl_c_exits_130(self, served: Served, monkeypatch) -> None:
        _model(monkeypatch, FakeModel())
        _terminal(monkeypatch)
        _keys(monkeypatch, "\x03")
        assert run(["remote", "ask", QUESTION, "--ask-actions"]) == 130

    def test_the_remote_branch_of_ish_ask_passes_the_copy_on(
        self, served: Served, monkeypatch, capsys, tmp_path
    ) -> None:
        """`--remote URL` on a line with no command answers from the server.

        That line takes no `--copy` flag, so the test sets it on the
        arguments, as a later flag would.
        """
        from dataclasses import replace

        from ish.interfaces.cli import main as program
        from ish.interfaces.cli.args import CliArgs
        from ish.settings import REMOTE_ENV_VAR

        _model(monkeypatch, FakeModel())
        monkeypatch.delenv(REMOTE_ENV_VAR)
        tty = tmp_path / "tty"
        monkeypatch.setattr(actions, "TTY", str(tty))
        args = CliArgs.from_args(["--ask", QUESTION, "--remote", served.url])
        assert program._run_ask(replace(args, copy=True)) == 0
        assert f"{_copied(tty.read_text())}\n" == capsys.readouterr().out

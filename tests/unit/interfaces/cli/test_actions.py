"""Act on an answer of `ish ask`: OSC 52, the key of a terminal, and each action."""

import base64
import io
import os
import pty
import select
import signal
import subprocess
import sys
import termios
import threading
import time
import types
from pathlib import Path

import pytest

from ish.domain.chunk import Chunk
from ish.interfaces.cli import actions
from ish.interfaces.copies import Opening
from ish.settings import EditorOfTheLine, Settings

MARKDOWN = "# what does the watchdog do\n\nThe watchdog resets the board [^1].\n"


def _chunk(n: int) -> Chunk:
    return Chunk(
        path=Path(f"/tree/docs/doc{n}.md"),
        start_line=n,
        end_line=n + 2,
        kind="section",
        symbol=f"Section {n}",
        language="markdown",
        text="",
    )


class Terminal(io.StringIO):
    """A stream that says it is a terminal."""

    def isatty(self) -> bool:
        return True


class Keys:
    """Give the keys of a test one at a time, as a person types them."""

    def __init__(self, *keys: str) -> None:
        self.keys = list(keys)

    def __call__(self) -> str:
        return self.keys.pop(0)


class FakeSession:
    """A session that says where a source opens."""

    files = None

    def __init__(self, found: Opening | None = None, url: str = "") -> None:
        self.found = found or Opening(Path("/tree/docs/doc1.md"), 7)
        self.url = url

    def opening(self, chunk: Chunk, sent: str | None = None) -> Opening:
        return self.found

    def link(self, chunk: Chunk) -> str:
        return self.url


@pytest.fixture()
def handlers():
    """Put back the handlers of the signals that a test of ``_Raw.end`` sets."""
    names = ("SIGTERM", "SIGHUP", "SIGQUIT", "SIGTTOU")
    kept = {name: signal.getsignal(getattr(signal, name)) for name in names}
    yield
    for name, handler in kept.items():
        signal.signal(getattr(signal, name), handler)


@pytest.fixture(autouse=True)
def no_pending_keys():
    """Start and end each test with no key kept from a read before it."""
    actions._PENDING.clear()
    yield
    actions._PENDING.clear()


def _decoded(sequence: str) -> str:
    assert sequence.startswith("\x1b]52;c;") and sequence.endswith("\x07")
    return base64.b64decode(sequence[len("\x1b]52;c;") : -1]).decode("utf-8")


class TestOsc52:
    def test_the_sequence_holds_the_markdown_in_base64(self) -> None:
        sequence = actions.osc52(MARKDOWN)
        assert sequence == (
            "\x1b]52;c;" + base64.b64encode(MARKDOWN.encode()).decode() + "\x07"
        )
        assert _decoded(sequence) == MARKDOWN

    def test_a_text_beyond_ascii_travels_as_utf_8(self) -> None:
        assert _decoded(actions.osc52("Größe ❯ 温度")) == "Größe ❯ 温度"


class TestCopy:
    def test_a_terminal_on_stdout_gets_the_sequence(self, monkeypatch) -> None:
        out = Terminal()
        monkeypatch.setattr(sys, "stdout", out)
        assert actions.copy(MARKDOWN, tty="/nonexistent/tty") is True
        assert _decoded(out.getvalue()) == MARKDOWN

    def test_a_pipe_on_stdout_sends_it_to_the_terminal(self, tmp_path, capsys) -> None:
        tty = tmp_path / "tty"
        assert actions.copy(MARKDOWN, tty=str(tty)) is True
        assert _decoded(tty.read_text()) == MARKDOWN
        assert capsys.readouterr().out == ""

    def test_no_terminal_says_so_and_sends_nothing(self, tmp_path, capsys) -> None:
        assert actions.copy(MARKDOWN, tty=str(tmp_path / "gone" / "tty")) is False
        actions.copy_answer(Settings(), MARKDOWN, tty=str(tmp_path / "gone" / "tty"))
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == f"{actions.NO_TERMINAL}\n"

    def test_a_copy_says_so_on_a_terminal(self, tmp_path, monkeypatch) -> None:
        err = Terminal()
        monkeypatch.setattr(sys, "stderr", err)
        actions.copy_answer(
            Settings(color="never"), MARKDOWN, tty=str(tmp_path / "tty")
        )
        assert err.getvalue() == f"{actions.COPIED}\n"

    def test_an_answer_too_long_for_a_terminal_is_not_copied(
        self, tmp_path, capsys
    ) -> None:
        tty = tmp_path / "tty"
        long = "x" * actions.MAX_COPY
        actions.copy_answer(Settings(), long, tty=str(tty))
        assert not tty.exists()
        assert capsys.readouterr().err == (
            "The answer is too long to copy through the terminal: "
            "133 KB, against 100 KB at most.\n"
        )

    def test_an_answer_at_the_limit_is_copied(self, tmp_path) -> None:
        tty = tmp_path / "tty"
        # 74,994 bytes take 99,992 in base64, and the sequence 100,000.
        actions.copy_answer(Settings(), "x" * 74_994, tty=str(tty))
        assert len(tty.read_text()) == actions.MAX_COPY

    def test_the_default_terminal_is_the_one_of_the_process(
        self, tmp_path, monkeypatch
    ) -> None:
        tty = tmp_path / "tty"
        monkeypatch.setattr(actions, "TTY", str(tty))
        assert actions.copy(MARKDOWN) is True
        assert _decoded(tty.read_text()) == MARKDOWN


def _terminals(monkeypatch, *, but: str = "") -> None:
    """Make each standard stream say it is a terminal, all but *but*.

    Patch inside the test: pytest sets its own streams after a fixture.
    """
    for name in ("stdin", "stdout", "stderr"):
        answer = name != but
        monkeypatch.setattr(
            getattr(sys, name), "isatty", lambda answer=answer: answer, raising=False
        )


class TestOffered:
    def test_off_by_default(self, monkeypatch) -> None:
        _terminals(monkeypatch)
        assert actions.offered(Settings(), brief=False) is False

    def test_on_at_a_terminal(self, monkeypatch) -> None:
        _terminals(monkeypatch)
        assert actions.offered(Settings(ask_actions=True), brief=False) is True

    def test_never_under_brief(self, monkeypatch) -> None:
        _terminals(monkeypatch)
        assert actions.offered(Settings(ask_actions=True), brief=True) is False

    @pytest.mark.parametrize("name", ["stdin", "stdout", "stderr"])
    def test_never_when_a_stream_is_no_terminal(self, monkeypatch, name: str) -> None:
        _terminals(monkeypatch, but=name)
        assert actions.offered(Settings(ask_actions=True), brief=False) is False


class TestReadKey:
    """A pseudo-terminal stands for the terminal of the person."""

    @pytest.fixture()
    def terminal(self, monkeypatch):
        main, side = pty.openpty()
        stdin = os.fdopen(side, "r", closefd=False)
        monkeypatch.setattr(sys, "stdin", stdin)
        before = termios.tcgetattr(side)
        yield main, side, before
        stdin.close()
        os.close(main)
        os.close(side)

    @staticmethod
    def typing(main: int, side: int, typed: bytes) -> threading.Thread:
        """Type *typed* once the read has put the terminal in raw mode.

        A key typed before raw mode passes the rules of a line first: the
        terminal turns Enter into a newline, and Ctrl-C into a signal.
        """

        def type_it() -> None:
            pause = threading.Event()
            deadline = time.monotonic() + 5
            while termios.tcgetattr(side)[3] & termios.ECHO:
                if time.monotonic() > deadline:
                    return
                pause.wait(0.001)
            os.write(main, typed)

        thread = threading.Thread(target=type_it, daemon=True)
        thread.start()
        return thread

    @pytest.mark.parametrize(
        ("typed", "key"),
        [
            (b"c", "c"),
            (b"o", "o"),
            (b"y", "y"),
            (b"7", "7"),
            (b"\r", "\r"),
            (b"\x03", "\x03"),
            (b"\x1b[A", "\x1b"),
            ("é".encode(), "é"),
        ],
    )
    def test_each_key_is_read_and_the_terminal_restored(
        self, terminal, typed: bytes, key: str
    ) -> None:
        main, side, before = terminal
        thread = self.typing(main, side, typed)
        assert actions.read_key() == key
        thread.join(timeout=5)
        assert termios.tcgetattr(side) == before

    def test_a_digit_typed_fast_after_o_is_kept(self, terminal) -> None:
        main, _side, _before = terminal
        os.write(main, b"o")
        assert actions.read_key() == "o"
        os.write(main, b"1")
        assert actions.read_key() == "1"

    def test_o1_in_one_read_keeps_its_digit(self, terminal) -> None:
        main, side, _before = terminal
        os.write(main, b"o1")
        assert actions.read_key() == "o"
        # The digit came with the o, and the terminal holds nothing more.
        assert select.select([side], [], [], 0)[0] == []
        assert actions.read_key() == "1"

    def test_o12_and_enter_in_one_read_give_each_key(self, terminal) -> None:
        main, side, _before = terminal
        thread = self.typing(main, side, b"o12\r")
        keys = [actions.read_key() for _ in range(4)]
        thread.join(timeout=5)
        assert keys == ["o", "1", "2", "\r"]

    def test_a_key_typed_while_the_answer_ran_is_dropped(self, terminal) -> None:
        main, _side, _before = terminal
        os.write(main, b"\r")
        actions._PENDING.extend(b"y")
        actions.drop_typeahead()
        os.write(main, b"c")
        assert actions.read_key() == "c"

    def test_an_arrow_is_read_whole_and_the_key_after_it_kept(self, terminal) -> None:
        main, side, _before = terminal
        os.write(main, b"\x1b[Ay")
        assert actions.read_key() == "\x1b"
        assert select.select([side], [], [], 0)[0] == []
        assert actions.read_key() == "y"

    @pytest.mark.parametrize(
        "sequence", [b"\x1bOP", b"\x1b[1;5C", b"\x1b[200~", b"\x1bx", b"\x1b"]
    )
    def test_each_escape_sequence_is_one_key(self, terminal, sequence) -> None:
        main, _side, _before = terminal
        os.write(main, sequence)
        assert actions.read_key() == "\x1b"
        assert actions._PENDING == bytearray()

    @pytest.mark.parametrize("text", ["é", "温", "😀"])
    def test_a_character_of_several_bytes_is_one_key(self, terminal, text) -> None:
        main, _side, _before = terminal
        os.write(main, f"{text}y".encode())
        assert actions.read_key() == text
        assert actions.read_key() == "y"

    def test_a_paste_through_the_wait_opens_source_12(self, terminal) -> None:
        main, side, _before = terminal
        opened: list[Chunk] = []
        cited = [_chunk(n) for n in range(1, 13)]
        thread = self.typing(main, side, b"o12\r\r")
        result = actions.wait(
            Settings(),
            FakeSession(),
            MARKDOWN,
            cited,
            kept=True,
            opener=lambda session, settings, chunk: opened.append(chunk),
        )
        thread.join(timeout=5)
        assert result == actions.DONE
        assert opened == [_chunk(12)]

    def test_raw_mode_turns_off_echo_and_ctrl_c_while_it_reads(
        self, terminal, monkeypatch
    ) -> None:
        main, side, before = terminal
        seen = []

        def read(descriptor: int, size: int) -> bytes:
            seen.append(termios.tcgetattr(descriptor))
            return b"c"

        monkeypatch.setattr(actions.os, "read", read)
        assert actions.read_key() == "c"
        local = seen[0][3]
        assert not local & termios.ECHO and not local & termios.ISIG
        assert termios.tcgetattr(side) == before

    @pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
    def test_the_terminal_is_restored_after_an_error(
        self, terminal, monkeypatch, error
    ) -> None:
        _main, side, before = terminal

        def read(descriptor: int, size: int) -> bytes:
            raise error

        monkeypatch.setattr(actions.os, "read", read)
        with pytest.raises(error):
            actions.read_key()
        assert termios.tcgetattr(side) == before

    def test_the_end_of_the_input_gives_nothing(self, terminal, monkeypatch) -> None:
        monkeypatch.setattr(actions.os, "read", lambda descriptor, size: b"")
        assert actions.read_key() == ""

    @pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP", "SIGQUIT"])
    def test_a_signal_that_ends_the_process_restores_the_terminal_first(
        self, terminal, monkeypatch, name: str
    ) -> None:
        _main, side, before = terminal
        number = getattr(signal, name)
        kept = signal.getsignal(number)
        seen: list = []

        def read(descriptor: int, size: int) -> bytes:
            raw = termios.tcgetattr(descriptor)
            signal.getsignal(number)(number, None)
            seen.append((raw, termios.tcgetattr(descriptor)))
            seen.append(signal.getsignal(number))
            return b"c"

        monkeypatch.setattr(actions.os, "read", read)
        monkeypatch.setattr(
            actions.os, "kill", lambda pid, sent: seen.append((pid, sent))
        )
        assert actions.read_key() == "c"
        killed, (raw, restored), default = seen
        assert raw != before and restored == before
        assert default == signal.SIG_DFL
        assert killed == (os.getpid(), number)
        assert signal.getsignal(number) == kept

    def test_a_job_in_the_background_ignores_sigttou_while_it_restores(
        self, terminal, monkeypatch, handlers
    ) -> None:
        """`bg` and `kill %1` left a stopped job: tcsetattr raised SIGTTOU."""
        _main, side, _before = terminal
        raw = actions._Raw(side)
        kept = signal.getsignal(signal.SIGTTOU)
        seen: list = []
        monkeypatch.setattr(
            raw, "restore", lambda: seen.append(signal.getsignal(signal.SIGTTOU))
        )
        monkeypatch.setattr(
            actions.os, "kill", lambda pid, sent: seen.append((pid, sent))
        )
        raw.end(signal.SIGTERM, None)
        assert seen == [signal.SIG_IGN, (os.getpid(), signal.SIGTERM)]
        assert signal.getsignal(signal.SIGTTOU) == kept

    def test_a_hangup_with_no_terminal_still_ends_the_process(
        self, terminal, monkeypatch, handlers
    ) -> None:
        """After a hangup, tcsetattr fails with EIO, and the process exited 120."""
        _main, side, _before = terminal
        raw = actions._Raw(side)
        sent: list = []

        def gone() -> None:
            raise termios.error(5, "Input/output error")

        monkeypatch.setattr(raw, "restore", gone)
        monkeypatch.setattr(actions.os, "kill", lambda pid, number: sent.append(number))
        raw.end(signal.SIGHUP, None)
        assert sent == [signal.SIGHUP]
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_DFL

    def test_sigterm_during_the_wait_leaves_the_terminal_as_it_was(self) -> None:
        """A process that SIGTERM ends runs no finally block, and no restore."""
        main, side = pty.openpty()
        try:
            before = termios.tcgetattr(side)
            reader = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "from ish.interfaces.cli import actions; actions.read_key()",
                ],
                stdin=side,
            )
            pause = threading.Event()
            deadline = time.monotonic() + 10
            while termios.tcgetattr(side)[3] & termios.ECHO:
                assert time.monotonic() < deadline, "the read never went raw"
                pause.wait(0.005)
            reader.send_signal(signal.SIGTERM)
            assert reader.wait(timeout=10) == -signal.SIGTERM
            assert termios.tcgetattr(side) == before
        finally:
            os.close(main)
            os.close(side)


class TestWindowsKey:
    @pytest.fixture()
    def console(self, monkeypatch):
        typed: list[str] = []
        fake = types.SimpleNamespace(
            getwch=lambda: typed.pop(0), kbhit=lambda: bool(typed)
        )
        monkeypatch.setitem(sys.modules, "msvcrt", fake)
        return typed

    def test_a_key_is_read_from_the_console(self, console) -> None:
        console += ["y"]
        assert actions.read_key("win32") == "y"

    @pytest.mark.parametrize("first", ["\x00", "\xe0"])
    def test_a_special_key_is_read_whole_and_ends_the_wait(
        self, console, first: str
    ) -> None:
        console += [first, "H", "c"]
        assert actions.read_key("win32") == "\x1b"
        assert console == ["c"]

    def test_the_keys_typed_before_the_line_are_dropped(self, console) -> None:
        console += ["\r", "\r"]
        actions.drop_typeahead("win32")
        assert console == []


class TestDropTypeahead:
    def test_a_stdin_that_is_no_terminal_keeps_its_input(
        self, tmp_path, monkeypatch
    ) -> None:
        plain = tmp_path / "plain"
        plain.write_text("y")
        with plain.open() as stdin:
            monkeypatch.setattr(sys, "stdin", stdin)
            actions.drop_typeahead()
            assert stdin.read() == "y"

    def test_a_stdin_with_no_descriptor_is_left_alone(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "stdin", io.StringIO("y"))
        actions.drop_typeahead()
        assert sys.stdin.read() == "y"


def _wait(*keys: str, kept: bool = True, cited=None, settings=None, opened=None):
    opened = [] if opened is None else opened
    return actions.wait(
        settings or Settings(),
        FakeSession(),
        MARKDOWN,
        [_chunk(1), _chunk(2)] if cited is None else cited,
        kept=kept,
        key=Keys(*keys),
        opener=lambda session, settings, chunk: opened.append(chunk),
    )


class TestWait:
    def test_the_line_names_each_key(self, capsys) -> None:
        assert _wait("\r") == actions.DONE
        err = capsys.readouterr().err
        assert err.startswith(f"\r\x1b[2K{actions.LINE}")
        # The line goes away once a key ends the wait.
        assert err.endswith("\r\x1b[2K")

    @pytest.mark.parametrize("key", ["\r", "\n", "q", "\x1b", "\x04", ""])
    def test_enter_or_another_key_ends_it(self, key: str) -> None:
        assert _wait(key) == actions.DONE

    @pytest.mark.parametrize("key", ["c", "C"])
    def test_c_goes_on_in_a_chat(self, key: str) -> None:
        assert _wait(key) == actions.GO_ON

    def test_c_of_an_answer_not_kept_says_why_and_waits_again(self, capsys) -> None:
        settings = Settings(keep_chats=False)
        assert _wait("c", "\r", kept=False, settings=settings) == actions.DONE
        assert "keep_chats is off.\n" in capsys.readouterr().err

    def test_c_of_an_answer_the_store_did_not_keep(self, capsys) -> None:
        assert _wait("c", "\r", kept=False) == actions.DONE
        assert "the store did not keep it.\n" in capsys.readouterr().err

    def test_ctrl_c_stops(self) -> None:
        assert _wait("\x03") == actions.STOPPED

    def test_an_interrupt_stops(self) -> None:
        def interrupted() -> str:
            raise KeyboardInterrupt

        result = actions.wait(
            Settings(), FakeSession(), MARKDOWN, [], kept=True, key=interrupted
        )
        assert result == actions.STOPPED

    def test_y_copies_the_markdown_and_waits_again(self, monkeypatch) -> None:
        copied: list[str] = []
        monkeypatch.setattr(
            actions, "copy_answer", lambda settings, text: copied.append(text)
        )
        assert _wait("y", "\r") == actions.DONE
        assert copied == [MARKDOWN]

    def test_o_and_a_digit_opens_that_source(self, capsys) -> None:
        opened: list[Chunk] = []
        assert _wait("o", "2", "\r", opened=opened) == actions.DONE
        assert opened == [_chunk(2)]
        assert "open source 1 to 2: 2" in capsys.readouterr().err

    def test_with_ten_sources_enter_ends_the_number(self) -> None:
        opened: list[Chunk] = []
        cited = [_chunk(n) for n in range(1, 13)]
        keys = ("o", "1", "9", "\x7f", "2", "\r", "\r")
        assert _wait(*keys, cited=cited, opened=opened) == actions.DONE
        assert opened == [_chunk(12)]

    def test_a_backspace_with_no_digit_does_nothing(self) -> None:
        opened: list[Chunk] = []
        cited = [_chunk(n) for n in range(1, 11)]
        keys = ("o", "\x7f", "3", "\r", "\r")
        assert _wait(*keys, cited=cited, opened=opened) == actions.DONE
        assert opened == [_chunk(3)]

    def test_an_unknown_number_says_so_and_waits_again(self, capsys) -> None:
        opened: list[Chunk] = []
        assert _wait("o", "7", "\r", opened=opened) == actions.DONE
        assert opened == []
        assert "No source 7. Give a number from 1 to 2.\n" in capsys.readouterr().err

    def test_zero_is_no_source(self) -> None:
        opened: list[Chunk] = []
        assert _wait("o", "0", "\r", opened=opened) == actions.DONE
        assert opened == []

    @pytest.mark.parametrize("key", ["\x1b", "\r"])
    def test_another_key_or_enter_alone_gives_the_number_up(self, key: str) -> None:
        opened: list[Chunk] = []
        assert _wait("o", key, "\r", opened=opened) == actions.DONE
        assert opened == []

    def test_ctrl_c_in_the_number_stops(self) -> None:
        assert _wait("o", "\x03") == actions.STOPPED

    def test_an_answer_with_no_source_says_so(self, capsys) -> None:
        assert _wait("o", "\r", cited=[]) == actions.DONE
        assert "The answer names no source.\n" in capsys.readouterr().err

    def test_a_terminal_that_takes_color_shows_the_line_grey(self, monkeypatch) -> None:
        from ish.interfaces.cli.terminal import grey

        err = Terminal()
        monkeypatch.setattr(sys, "stderr", err)
        assert _wait("\r", settings=Settings(color="always")) == actions.DONE
        assert err.getvalue().startswith(f"\r\x1b[2K{grey(actions.LINE)}")

    def test_the_default_reader_and_opener_serve(self, monkeypatch) -> None:
        opened: list[Chunk] = []
        dropped: list[bool] = []
        monkeypatch.setattr(actions, "drop_typeahead", lambda: dropped.append(True))
        monkeypatch.setattr(actions, "read_key", Keys("o", "1", "\r"))
        monkeypatch.setattr(
            actions,
            "open_source",
            lambda session, settings, chunk: opened.append(chunk),
        )
        result = actions.wait(
            Settings(), FakeSession(), MARKDOWN, [_chunk(1)], kept=True
        )
        assert result == actions.DONE
        assert opened == [_chunk(1)]
        assert dropped == [True]


class TestOpenSource:
    @pytest.fixture()
    def runs(self, monkeypatch) -> list[list[str]]:
        ran: list[list[str]] = []
        monkeypatch.setattr(
            actions.subprocess, "run", lambda words, check: ran.append(words)
        )
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.delenv("EDITOR", raising=False)
        return ran

    @pytest.fixture()
    def started(self, monkeypatch) -> list[tuple]:
        from ish.interfaces import editor

        begun: list[tuple] = []
        monkeypatch.setattr(
            editor, "start", lambda words, file, cwd=None: begun.append((words, file))
        )
        return begun

    def test_the_editor_opens_the_file_at_its_line(self, runs, monkeypatch) -> None:
        monkeypatch.setenv("EDITOR", "nvim -p")
        actions.open_source(FakeSession(), Settings(), _chunk(1))
        assert runs == [["nvim", "-p", "+7", "/tree/docs/doc1.md"]]

    def test_visual_comes_before_editor(self, runs, monkeypatch) -> None:
        monkeypatch.setenv("EDITOR", "nano")
        monkeypatch.setenv("VISUAL", "vim")
        actions.open_source(FakeSession(), Settings(), _chunk(1))
        assert runs[0][0] == "vim"

    def test_the_shell_comes_before_the_editor_setting(
        self, runs, started, monkeypatch
    ) -> None:
        monkeypatch.setenv("VISUAL", "vim")
        settings = Settings(editor="ghostty -e nvim +{line} {file}")
        actions.open_source(FakeSession(), settings, _chunk(1))
        assert runs == [["vim", "+7", "/tree/docs/doc1.md"]]
        assert started == []

    def test_the_editor_setting_serves_with_no_shell_editor(
        self, runs, started
    ) -> None:
        settings = Settings(editor="nvim +{line} {file}")
        actions.open_source(FakeSession(), settings, _chunk(1))
        assert runs == [["nvim", "+7", "/tree/docs/doc1.md"]]
        assert started == []

    def test_an_editor_of_the_line_wins_over_the_shell(self, runs, monkeypatch) -> None:
        monkeypatch.setenv("VISUAL", "vim")
        settings = Settings(editor=EditorOfTheLine("nvim +{line} {file}"))
        actions.open_source(FakeSession(), settings, _chunk(1))
        assert runs == [["nvim", "+7", "/tree/docs/doc1.md"]]

    def test_an_office_file_opens_in_its_own_program(
        self, runs, started, monkeypatch
    ) -> None:
        monkeypatch.setenv("EDITOR", "vim")
        file = Path("/tree/docs/plan.docx")
        session = FakeSession(Opening(file, own_program=True))
        actions.open_source(session, Settings(), _chunk(1))
        assert started and started[0][1] == file
        assert runs == []

    def test_a_program_that_fails_soon_after_its_start_says_why(
        self, runs, monkeypatch, capsys
    ) -> None:
        from ish.interfaces import editor

        class Ran:
            said = "Started xdg-open."

            def failure(self, timeout: float = 0.0) -> str:
                return "xdg-open ended with code 4. Reason: no display."

        monkeypatch.setattr(editor, "start", lambda words, file, cwd=None: Ran())
        session = FakeSession(Opening(Path("/tree/docs/plan.docx"), own_program=True))
        actions.open_source(session, Settings(), _chunk(1))
        assert capsys.readouterr().err == (
            "xdg-open ended with code 4. Reason: no display.\n"
        )

    def test_a_program_that_starts_is_named(self, runs, monkeypatch, capsys) -> None:
        from ish.interfaces import editor

        class Ran:
            said = "Started xdg-open."

            def failure(self, timeout: float = 0.0) -> str:
                return ""

        monkeypatch.setattr(editor, "start", lambda words, file, cwd=None: Ran())
        session = FakeSession(Opening(Path("/tree/docs/plan.docx"), own_program=True))
        actions.open_source(session, Settings(), _chunk(1))
        assert capsys.readouterr().err == "Started xdg-open.\n"

    def test_with_no_editor_the_link_shows(self, runs, started, capsys) -> None:
        from ish.interfaces.editor import NO_EDITOR

        session = FakeSession(url="file:///tree/docs/doc1.md#L1-3")
        actions.open_source(session, Settings(), _chunk(1))
        shown = capsys.readouterr()
        assert shown.err == f"{NO_EDITOR}\n"
        assert shown.out == "file:///tree/docs/doc1.md#L1-3\n"
        assert runs == [] and started == []

    def test_with_no_editor_and_no_link_the_place_shows(self, runs, capsys) -> None:
        actions.open_source(FakeSession(), Settings(), _chunk(1))
        assert capsys.readouterr().out == "/tree/docs/doc1.md:1-3\n"

    def test_a_copy_of_the_chunk_alone_says_why_and_opens(
        self, runs, monkeypatch, capsys
    ) -> None:
        """A server that gives no whole file opens the chunk, and says so."""
        monkeypatch.setenv("EDITOR", "vim")
        note = "Only lines 1-3 of doc1.md open. The server has no read_file tool."
        copy = Path("/run/ish/open/doc1-1-3-0a1b2c3d.md")
        session = FakeSession(Opening(copy, note=note))
        actions.open_source(session, Settings(), _chunk(1))
        assert capsys.readouterr().err == f"{note}\n"
        assert runs == [["vim", "+1", str(copy)]]

    def test_a_source_with_no_text_says_why(self, runs, capsys) -> None:
        session = FakeSession(Opening(missing="The server sent no text."), url="u")
        actions.open_source(session, Settings(), _chunk(1))
        shown = capsys.readouterr()
        assert shown.err == "The server sent no text.\n"
        assert shown.out == "u\n"

    PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345"

    def test_a_web_page_opens_in_the_browser(self, runs, started, monkeypatch) -> None:
        """A source of a wiki opened as a copy of the text that ish read."""
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setenv("EDITOR", "vim")
        monkeypatch.setattr(sys, "platform", "linux")
        session = FakeSession(Opening(address=self.PAGE), url=self.PAGE)
        actions.open_source(session, Settings(), _chunk(1))
        assert started == [(["xdg-open", self.PAGE], self.PAGE)]
        assert runs == []

    def test_with_no_desktop_the_address_of_the_page_shows(
        self, runs, started, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.editor import NO_DESKTOP

        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.setenv("SSH_CONNECTION", "192.0.2.1 1 192.0.2.2 22")
        monkeypatch.setenv("EDITOR", "vim")
        session = FakeSession(Opening(address=self.PAGE))
        actions.open_source(session, Settings(), _chunk(1))
        shown = capsys.readouterr()
        assert shown.err == f"{NO_DESKTOP}\n"
        assert shown.out == f"{self.PAGE}\n"
        assert runs == [] and started == []

    def test_an_opener_that_is_not_installed_leaves_the_address(
        self, monkeypatch, capsys, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setenv("SSH_CONNECTION", "")
        monkeypatch.setenv("PATH", str(tmp_path))
        session = FakeSession(Opening(address=self.PAGE))
        actions.open_source(session, Settings(), _chunk(1))
        assert capsys.readouterr().err.startswith(f"Cannot open {self.PAGE}: ")

    def test_an_editor_that_does_not_start_says_so(self, monkeypatch, capsys) -> None:
        def missing(words, check):
            raise FileNotFoundError("no such file: vimx")

        monkeypatch.setattr(actions.subprocess, "run", missing)
        monkeypatch.setenv("VISUAL", "vimx")
        actions.open_source(FakeSession(), Settings(), _chunk(1))
        assert capsys.readouterr().err == (
            "Cannot open /tree/docs/doc1.md: no such file: vimx\n"
        )


class TestControlCharacters:
    """The terminal shows where a source is and why it did not open."""

    def test_the_place_the_reason_and_the_note(self, monkeypatch, capsys) -> None:
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.delenv("EDITOR", raising=False)
        found = Opening(missing="no\x1b[2J text", note="part\x9b only")
        session = FakeSession(found, url="https://example.com/\x1b[2J")
        actions.open_source(session, Settings(), _chunk(1))
        shown = capsys.readouterr()
        assert shown.err == "part only\nno[2J text\n"
        assert shown.out == "https://example.com/[2J\n"

    def test_a_program_that_cannot_start(self, monkeypatch, capsys) -> None:
        def missing(words, check):
            raise OSError("no\x1b[2J such\nprogram")

        monkeypatch.setattr(actions.subprocess, "run", missing)
        session = FakeSession(Opening(Path("/tree/a\x1b.md")))
        actions.open_source(session, Settings(editor="ed {file}"), _chunk(1))
        assert capsys.readouterr().err == (
            "Cannot open /tree/a.md: no[2J such program\n"
        )

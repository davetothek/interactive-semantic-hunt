"""Test logging configuration and the formatter."""

import contextlib
import logging
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from ish.interfaces import daemon
from ish.interfaces.cli import complete, main, remote, setup
from ish.interfaces.log import _Ansi, _DeltaFormatter, resolve_color, setup_logging
from ish.interfaces.mcp import server


def record(level: int, message: str) -> logging.LogRecord:
    return logging.LogRecord(
        name="ish",
        level=level,
        pathname="",
        lineno=0,
        msg=message,
        args=(),
        exc_info=None,
    )


class TestSetup:
    def test_setup_logging_creates_handler(self) -> None:
        setup_logging(verbosity=0, color=False)

        root = logging.getLogger("ish")
        assert root.level == logging.WARNING
        assert len(root.handlers) == 1
        handler = root.handlers[0]
        assert isinstance(handler, logging.StreamHandler)
        assert isinstance(handler.formatter, _DeltaFormatter)

    def test_verbosity_mapping(self) -> None:
        setup_logging(verbosity=1, color=False)
        assert logging.getLogger("ish").level == logging.INFO

        setup_logging(verbosity=2, color=False)
        assert logging.getLogger("ish").level == logging.DEBUG

    def test_handler_follows_a_replaced_stderr(self, capsys) -> None:
        """A handler pinned to the original stream would lose the record."""
        setup_logging(verbosity=0, color=False)
        logging.getLogger("ish.test").warning("visible message")
        assert "visible message" in capsys.readouterr().err

    def test_resolve_color_modes(self, monkeypatch) -> None:
        """Verify the tri-state color option resolves to a boolean."""
        assert resolve_color("always") is True
        assert resolve_color("never") is False

        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        assert resolve_color("auto") is True
        monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
        assert resolve_color("auto") is False

    def test_auto_reads_the_stream_it_colors(self, monkeypatch) -> None:
        """stdout piped to a file is plain while stderr is a terminal."""

        class Stream:
            def __init__(self, tty: bool) -> None:
                self.tty = tty

            def isatty(self) -> bool:
                return self.tty

        monkeypatch.delenv("NO_COLOR", raising=False)
        assert resolve_color("auto", Stream(True)) is True
        assert resolve_color("auto", Stream(False)) is False

    def test_no_color_turns_auto_off_and_always_still_wins(self, monkeypatch) -> None:
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        assert resolve_color("auto") is False
        assert resolve_color("always") is True


# Each program that reads its settings before they say how to log, with a
# line that ends the program soon after.
PROGRAMS: dict[str, tuple[Callable[[list[str]], int], list[str]]] = {
    "ish": (main.main, ["query", "no-such-directory"]),
    "ish --version": (main.main, ["--version"]),
    "ish remote": (remote.main, ["query"]),
    "ish setup": (setup.main, ["--status"]),
    "ish-complete": (complete.main, ["lang:"]),
    "ish-serve": (daemon.main, ["no-such-directory"]),
    "ish-mcp": (server.main, ["--http", "no-port"]),
}


class TestAWarningAboutAConfigFile:
    @pytest.mark.parametrize("name", PROGRAMS)
    def test_each_program_cleans_the_path_of_the_file(
        self, monkeypatch, tmp_path: Path, capsys, name: str
    ) -> None:
        """The settings warn while they load, and a tree can choose its path."""
        tree = tmp_path / "tree\x1b]52;c;QQ==\x07\x9b2J"
        (tree / ".ish").mkdir(parents=True)
        (tree / ".ish" / "config.toml").write_text('editor = "x"\n')
        monkeypatch.chdir(tree)
        # A new process has no handler.
        monkeypatch.setattr(logging.getLogger("ish"), "handlers", [])
        program, line = PROGRAMS[name]
        with contextlib.suppress(SystemExit):
            program(line)
        said = capsys.readouterr().err
        assert "A file in a tree may not set such an option" in said
        assert not {"\x1b", "\x07", "\x9b"} & set(said)


class TestFormatter:
    def test_without_color(self) -> None:
        output = _DeltaFormatter(use_color=False).format(
            record(logging.WARNING, "Test warning")
        )
        assert "[WAR] Test warning" in output
        assert _Ansi.YELLOW not in output

    def test_with_color(self) -> None:
        formatter = _DeltaFormatter(use_color=True)
        out_dbg = formatter.format(record(logging.DEBUG, "Test debug"))
        assert "Test debug" in out_dbg
        assert _Ansi.CYAN in out_dbg

        out_err = formatter.format(record(logging.ERROR, "Test err"))
        assert "Test err" in out_err
        assert _Ansi.RED in out_err

    @pytest.mark.parametrize("color", [True, False])
    def test_the_first_record_carries_the_clock(self, color: bool) -> None:
        out = _DeltaFormatter(use_color=color).format(record(logging.WARNING, "First"))
        assert "First" in out
        assert "+00:00" not in out
        assert (_Ansi.GREY in out) is color

    def test_later_records_carry_the_delta(self) -> None:
        formatter = _DeltaFormatter(use_color=False)
        formatter.format(record(logging.WARNING, "First"))
        assert "+00:00:00" in formatter.format(record(logging.WARNING, "Second"))

    def test_each_formatter_measures_from_its_own_start(self) -> None:
        """Two runs in one process must not share a clock."""
        first = _DeltaFormatter(use_color=False)
        first.format(record(logging.WARNING, "a"))
        second = _DeltaFormatter(use_color=False)
        assert "+00:00" not in second.format(record(logging.WARNING, "b"))

    @pytest.mark.parametrize(
        ("level", "color"),
        [
            (logging.CRITICAL, _Ansi.BOLD_RED),
            (logging.ERROR, _Ansi.RED),
            (logging.WARNING, _Ansi.YELLOW),
            (logging.INFO, ""),
            (logging.DEBUG, _Ansi.CYAN),
            (5, _Ansi.BLUE),
        ],
    )
    def test_every_level_has_a_color(self, level: int, color: str) -> None:
        assert color in _DeltaFormatter(use_color=True).format(record(level, "x"))

    @pytest.mark.parametrize(
        ("level", "tag"),
        [
            (logging.CRITICAL, "[FTL] "),
            (logging.ERROR, "[ERR] "),
            (logging.WARNING, "[WAR] "),
            (logging.INFO, "[INF] "),
            (logging.DEBUG, "[DBG] "),
            (5, "[TRC] "),
        ],
    )
    def test_every_level_has_a_tag(self, level: int, tag: str) -> None:
        assert tag in _DeltaFormatter(use_color=False).format(record(level, "x"))


def given(message: str, *args: object) -> logging.LogRecord:
    """Return a record of *message* with *args*, as a logger makes it."""
    return logging.LogRecord("ish", logging.WARNING, "", 0, message, args, None)


class TestControlCharacters:
    """A warning names a file or a heading, which must not steer the terminal."""

    @pytest.mark.parametrize(
        "value",
        ["a\x1b[2J\nb", Path("a\x1b[2J\nb"), ValueError("a\x1b[2J\nb")],
        ids=["text", "path", "error"],
    )
    def test_an_argument_is_one_line_of_text(self, value: object) -> None:
        shown = _DeltaFormatter(use_color=False).format(given("Cannot read %s.", value))
        assert shown.endswith("[WAR] Cannot read a[2J b.")

    def test_a_newline_of_the_message_itself_stays(self) -> None:
        shown = _DeltaFormatter(use_color=False).format(given("One: %s\nTwo.", "a\nb"))
        assert shown.endswith("One: a b\nTwo.")

    def test_a_message_with_no_argument_is_cleaned_and_keeps_its_percent(self) -> None:
        shown = _DeltaFormatter(use_color=False).format(given("50 %\x07 of it"))
        assert shown.endswith("50 % of it")

    def test_named_arguments_and_numbers_are_formatted(self) -> None:
        one = given("%(name)s holds %(count)03d", {"name": "a\nb", "count": 7})
        shown = _DeltaFormatter(use_color=False).format(one)
        assert shown.endswith("a b holds 007")

    def test_the_colors_of_ish_stay(self) -> None:
        shown = _DeltaFormatter(use_color=True).format(given("%s", "a\x1b[0mb"))
        assert shown.endswith(f"{_Ansi.YELLOW}a[0mb{_Ansi.RESET}")

    def test_the_record_keeps_what_it_was_given(self) -> None:
        """Another handler of the program gets the exact text."""
        one = given("%s", "a\x1b\nb")
        _DeltaFormatter(use_color=False).format(one)
        assert one.getMessage() == "a\x1b\nb"

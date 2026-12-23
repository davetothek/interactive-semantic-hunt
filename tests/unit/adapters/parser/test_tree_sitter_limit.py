"""Test the bound of the steps that a grammar takes for one file."""

import logging
import signal
import threading
from pathlib import Path

import pytest

from ish.adapters.parser import _tree_sitter
from ish.adapters.parser._limits import CountLimited
from ish.adapters.parser.cpp import cpp_parser
from ish.application.ports.parser import PastBound

SRC = Path("probe.cpp")
C_FILE = Path("probe.c")

# A name with a template at each level can be read in many ways.
AMBIGUOUS = "a<b>::" * 300

FUNCTION = "int f(int a) { return a + 1; }\n"

# The C++ grammar drops the first definition, and the C grammar reads it.
OLD_STYLE = "int add(a, b)\nint a;\nint b;\n{\n    return a + b;\n}\n" + FUNCTION * 60


@pytest.fixture
def parser():
    return cpp_parser()


def symbols(parser, path: Path, source: str) -> set[str | None]:
    return {chunk.symbol for chunk in parser.parse(path, source)}


class TestATextWithManyReadings:
    """40 KB of nested templates took 31 s and 2.4 GB for one file."""

    @pytest.fixture(autouse=True)
    def low(self, monkeypatch) -> None:
        monkeypatch.setattr(_tree_sitter, "BASE_CALLS", 100)

    def test_the_grammar_stops(self, parser) -> None:
        with pytest.raises(PastBound, match="too many steps"):
            parser.parse(SRC, AMBIGUOUS)

    def test_the_file_is_one_chunk_with_its_name(self, parser, caplog) -> None:
        limited = CountLimited(parser, limit=1_000, head=8_000)
        with caplog.at_level(logging.WARNING):
            (chunk,) = limited.parse(SRC, AMBIGUOUS)
        assert (chunk.kind, chunk.symbol) == ("file", "probe.cpp")
        assert "too many steps" in caplog.text

    def test_the_next_file_is_read_from_its_start(self, parser) -> None:
        with pytest.raises(PastBound):
            parser.parse(SRC, AMBIGUOUS)
        assert symbols(parser, SRC, FUNCTION) == {"f"}

    def test_each_file_gets_the_whole_bound(self, parser) -> None:
        for _ in range(5):
            assert symbols(parser, SRC, FUNCTION * 200) == {"f"}


class TestTheBoundFollowsTheBytes:
    """A long file of ordinary code takes more steps than a short one."""

    def test_the_bytes_add_steps(self, parser, monkeypatch) -> None:
        monkeypatch.setattr(_tree_sitter, "BASE_CALLS", 10)
        assert symbols(parser, SRC, FUNCTION * 1_000) == {"f"}

    def test_the_bytes_add_no_steps_past_the_end(self, parser, monkeypatch) -> None:
        monkeypatch.setattr(_tree_sitter, "MAX_CALLS", 10)
        with pytest.raises(PastBound):
            parser.parse(SRC, FUNCTION * 1_000)


class TestBothGrammarsShareTheBound:
    """A second reading of a file starts from the steps of the first one."""

    def test_the_second_reading_wins_within_the_bound(self, parser) -> None:
        assert symbols(parser, C_FILE, OLD_STYLE) == {"add", "f"}

    def test_a_second_reading_past_the_bound_keeps_the_first(
        self, parser, monkeypatch
    ) -> None:
        first = _tree_sitter._Allowance()
        first.parse(parser._ensure_parser(), OLD_STYLE.encode())
        assert first._calls > 1
        monkeypatch.setattr(_tree_sitter, "MAX_CALLS", first._calls)
        assert symbols(parser, C_FILE, OLD_STYLE) == {"f"}


class TestASignalDuringAParse:
    """An exception that leaves a callback of Tree-sitter ends the process.

    The handler of ctrl+c raised in the callback, and the process ended
    with a segmentation fault in place of a clean stop.
    """

    def test_the_handler_runs_after_the_parse(self, parser, monkeypatch) -> None:
        library = parser._ensure_parser()
        trees: list[object] = []

        class Interrupted:
            reset = library.reset

            def parse(self, read, progress_callback) -> object:
                signal.raise_signal(signal.SIGINT)
                trees.append(library.parse(read, progress_callback=progress_callback))
                return trees[0]

        monkeypatch.setattr(parser, "_parser", Interrupted())
        before = signal.getsignal(signal.SIGINT)
        with pytest.raises(KeyboardInterrupt):
            parser.parse(SRC, FUNCTION)
        assert len(trees) == 1
        assert signal.getsignal(signal.SIGINT) is before

    def test_another_thread_leaves_the_handlers_alone(
        self, parser, monkeypatch
    ) -> None:
        """Python runs a handler in the main thread, and sets one only there."""
        monkeypatch.setattr(
            signal, "signal", lambda *_: pytest.fail("a handler was set")
        )
        found: list[set[str | None]] = []
        thread = threading.Thread(
            target=lambda: found.append(symbols(parser, SRC, FUNCTION))
        )
        thread.start()
        thread.join()
        assert found == [{"f"}]

"""Test the bounds of the steps and the time that a grammar takes for a file."""

import logging
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from itertools import count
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
        first.parse(parser._grammar, OLD_STYLE.encode())
        assert first._calls > 1
        monkeypatch.setattr(_tree_sitter, "MAX_CALLS", first._calls)
        assert symbols(parser, C_FILE, OLD_STYLE) == {"f"}


class TestATextThatIsNoCode:
    """With no bound, 1 MB of ``a?b:`` in a SystemVerilog file takes 42 s."""

    @pytest.fixture
    def each_look(self, monkeypatch) -> Callable[[float], None]:
        """Return a function that sets what each look at the clock adds."""

        def seconds(step: float) -> None:
            ticks = count()
            monkeypatch.setattr(_tree_sitter, "thread_time", lambda: next(ticks) * step)

        return seconds

    def test_the_file_is_one_chunk_with_its_name(
        self, parser, each_look, caplog
    ) -> None:
        each_look(_tree_sitter.MAX_SECONDS / 4)
        limited = CountLimited(parser, limit=1_000, head=8_000)
        with caplog.at_level(logging.WARNING):
            (chunk,) = limited.parse(SRC, FUNCTION * 1_000)
        assert (chunk.kind, chunk.symbol) == ("file", "probe.cpp")
        assert "takes more than 20 seconds to read it" in caplog.text

    def test_a_file_within_the_time_is_read(self, parser, each_look) -> None:
        each_look(_tree_sitter.MAX_SECONDS / 1_000)
        assert symbols(parser, SRC, FUNCTION * 100) == {"f"}

    def test_a_second_reading_past_the_time_keeps_the_first(
        self, parser, each_look
    ) -> None:
        first = _tree_sitter._Allowance()
        first.parse(parser._grammar, OLD_STYLE.encode())
        looks = first._calls + 2
        each_look(_tree_sitter.MAX_SECONDS / looks)
        assert symbols(parser, C_FILE, OLD_STYLE) == {"f"}

    def test_each_file_gets_the_whole_time(self, parser, each_look) -> None:
        each_look(_tree_sitter.MAX_SECONDS / 100)
        for _ in range(20):
            assert symbols(parser, SRC, FUNCTION * 20) == {"f"}

    def test_the_slowest_real_file_is_far_below(self) -> None:
        """One header of a public tree takes 0.124 s."""
        assert 10 * 0.124 < _tree_sitter.MAX_SECONDS <= 60


class TestASignalDuringAParse:
    """Tree-sitter hides an exception of the callback that reads.

    A handler of ctrl+c that raises there gives a ``SystemError``. The file
    then counts as one that does not parse, and the run does not stop.
    """

    def test_the_handler_runs_after_the_parse(self, parser, monkeypatch) -> None:
        library = _tree_sitter._build_parser(parser._grammar)
        trees: list[object] = []

        class Interrupted:
            def parse(self, read, progress_callback) -> object:
                signal.raise_signal(signal.SIGINT)
                trees.append(library.parse(read, progress_callback=progress_callback))
                return trees[0]

        monkeypatch.setattr(_tree_sitter, "_build_parser", lambda _: Interrupted())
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


# Two threads that read a C++ and a C file with one parser. The short
# interval makes Python change the thread inside the callbacks.
THREADS = f"""
import sys, threading
from pathlib import Path
from ish.adapters.parser.cpp import cpp_parser

sys.setswitchinterval(1e-6)
parser = cpp_parser()
files = [(Path("a.cpp"), {FUNCTION!r} * 500), (Path("a.c"), {OLD_STYLE!r})]
found = []

def read():
    for path, source in files * 5:
        found.append(len(parser.parse(path, source)))

threads = [threading.Thread(target=read) for _ in range(4)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(sorted(found))
"""


def test_threads_can_share_one_parser() -> None:
    """A second parse inside a parser of Tree-sitter can end the process.

    Each callback runs Python, so another thread can start a parse while
    the first one is open. The threads run in a child, because the
    failure is a segmentation fault.
    """
    done = subprocess.run(
        [sys.executable, "-c", THREADS], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str([61] * 20 + [500] * 20)

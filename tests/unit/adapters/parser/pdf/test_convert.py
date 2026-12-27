"""Read a PDF in a child process within limits, and tell whose failure it is."""

import json
import logging
import os
import subprocess
import sys
import uuid
import zlib
from pathlib import Path

import pytest

from ish.adapters.parser.pdf import _convert
from ish.adapters.parser.pdf._child import (
    DOCUMENT_ERROR,
    MEMORY_ERROR,
    NO_LIMIT,
    READING,
)
from ish.adapters.parser.pdf._convert import (
    TEXT_LIMITS,
    ChildFailed,
    Limits,
    MissingExtra,
    PastLimit,
    child_command,
    read,
)
from ish.application.ports.parser import ParseError, ParserUnavailable
from tests.unit.adapters.parser.pdf.pdf_files import pdf

LIMITS = Limits(file_bytes=10**9, memory_bytes=2**34, wall=60)
WAIT = "import sys; sys.stdin.read()"


def _child(code: str) -> list[str]:
    """Return a command that runs *code* as the child."""
    return [sys.executable, "-I", "-c", code]


def _abort(reading: bool) -> str:
    """Return a child that aborts, after the end of its setup when *reading*."""
    said = f"import sys; print({READING!r}, file=sys.stderr, flush=True)\n"
    return (said if reading else "") + (
        "import os, resource, signal\n"
        "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "os.kill(os.getpid(), signal.SIGABRT)\n"
    )


def bomb(megabytes: int) -> bytes:
    """Return a PDF of one page whose content expands to *megabytes* of spaces.

    The file holds about a thousandth of that.
    """
    packer = zlib.compressobj(9)
    block = b" " * (1 << 20)
    stream = b"".join(packer.compress(block) for _ in range(megabytes))
    stream += packer.flush()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream)
        + stream
        + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        start,
    )
    return bytes(out)


class TestTheTextReader:
    """pypdfium2 runs in the child, so a PDF that expands cannot fill the machine."""

    def test_the_child_writes_the_outline_labels_and_pages(self) -> None:
        found = json.loads(
            read("text", pdf([["a"], ["b"]], labels=["i", "ii"]), TEXT_LIMITS)
        )
        assert found == {"outline": [], "labels": ["i", "ii"], "pages": ["a", "b"]}

    def test_a_decompression_bomb_stops_at_the_memory_limit(self) -> None:
        """A 1 MB PDF of a 1 GB stream took 2 GB in the process that indexed."""
        small = Limits(file_bytes=10**9, memory_bytes=160 * 1024**2, wall=60)
        assert read("text", pdf([["fits"]]), small)
        with pytest.raises(PastLimit, match="more than the 160 MB"):
            read("text", bomb(256), small)
        assert not Path("core").exists()

    def test_bytes_that_are_no_pdf_are_a_failure_of_the_document(self) -> None:
        with pytest.raises(
            ParseError, match="not a PDF that pdfium can read"
        ) as raised:
            read("text", b"no pdf", TEXT_LIMITS)
        assert not isinstance(raised.value, PastLimit)


class TestFailuresOfTheDocument:
    """These mark the file as read: it fails the same way next time."""

    def test_a_file_past_the_size_limit_is_refused_before_the_child(self) -> None:
        with pytest.raises(PastLimit, match="more than the 2 that the text reader"):
            read("text", b"abc", Limits(file_bytes=2, memory_bytes=1, wall=1), ["/no"])

    def test_a_child_past_its_memory_limit_fails_the_file(self) -> None:
        """The child sets the limit the parent gives it, as the real child does."""
        grab = (
            "import sys\n"
            "from ish.adapters.parser.pdf._child import MEMORY_ERROR, limit_memory\n"
            "limit_memory(512 * 1024**2)\n"
            "try:\n"
            "    held = bytearray(1024**3)\n"
            "except MemoryError:\n"
            "    sys.exit(MEMORY_ERROR)\n"
        )
        with pytest.raises(PastLimit, match="more than the 16384 MB"):
            read("docling", b"", LIMITS, command=[sys.executable, "-c", grab])

    def test_a_child_stopped_by_a_signal_while_it_reads_fails_the_file(
        self,
    ) -> None:
        """pdfium aborts when an allocation passes the limit."""
        with pytest.raises(PastLimit, match="stopped on signal 6"):
            read("text", b"", LIMITS, command=_child(_abort(reading=True)))

    def test_a_child_past_its_time_while_it_reads_fails_the_file(self) -> None:
        hang = f"import sys, time; print({READING!r}, file=sys.stderr, flush=True)\n"
        hang += "time.sleep(60)\n"
        with pytest.raises(PastLimit, match="took more than 0 s, and was stopped.$"):
            read("docling", b"", Limits(10, 1, 0.5), command=_child(hang))

    def test_the_text_of_a_document_takes_at_most_a_minute(self, monkeypatch) -> None:
        """157 KB of 1,000 pages on one content stream took 212 s."""

        def slow(child, data=None, timeout=None):
            """Answer as a child that needs 61 s for its document."""
            if timeout is not None and timeout < 61:
                raise subprocess.TimeoutExpired(child.args, timeout)
            child.stdin.close()
            child.wait()
            return b"", READING.encode()

        monkeypatch.setattr(subprocess.Popen, "communicate", slow)
        with pytest.raises(PastLimit, match="took more than 60 s, and was stopped.$"):
            read("text", b"", TEXT_LIMITS, command=_child(WAIT))

    def test_a_document_the_reader_refuses_names_why(self) -> None:
        code = (
            "import sys; print('encrypted', file=sys.stderr); "
            f"sys.exit({DOCUMENT_ERROR})"
        )
        with pytest.raises(ParseError, match="^encrypted$") as raised:
            read("docling", b"", LIMITS, command=_child(code))
        assert not isinstance(raised.value, ParserUnavailable)

    def test_the_memory_status_is_its_own(self) -> None:
        code = f"import sys; sys.exit({MEMORY_ERROR})"
        with pytest.raises(PastLimit):
            read("docling", b"", LIMITS, command=_child(code))


class TestFailuresOfTheEnvironment:
    """These leave the file for the next refresh."""

    def test_a_child_stopped_by_a_signal_in_its_setup_fails_no_file(self) -> None:
        """A model whose load passes the limit would mark every PDF read."""
        with pytest.raises(ChildFailed, match="before it read the document"):
            read("docling", b"", LIMITS, command=_child(_abort(reading=False)))

    def test_a_child_that_fails_names_its_last_line(self) -> None:
        code = "import sys; print('first'); sys.exit('torch: no weights')"
        with pytest.raises(
            ChildFailed, match="docling reader failed: torch: no"
        ) as raised:
            read("docling", b"", LIMITS, command=_child(code))
        assert not isinstance(raised.value, ParseError)

    def test_a_child_that_fails_in_silence_names_its_exit_status(self) -> None:
        with pytest.raises(ChildFailed, match="exit status 5"):
            read("docling", b"", LIMITS, command=_child("import sys; sys.exit(5)"))

    def test_no_docling_raises_an_error_that_names_the_install(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(_convert.importlib.util, "find_spec", lambda name: None)
        with pytest.raises(MissingExtra) as raised:
            read("docling", b"", LIMITS)
        assert isinstance(raised.value, ParserUnavailable)
        assert not isinstance(raised.value, ParseError)
        message = str(raised.value)
        assert "interactive-semantic-hunt[pdf]" in message
        assert "download.pytorch.org/whl/cpu" in message
        assert 'pdf_parser = "text"' in message


class TestWhatTheChildSays:
    def test_a_partial_document_is_kept_with_a_warning(self, caplog) -> None:
        code = (
            "import sys; print('{}', end=''); "
            "print('status partial_success', file=sys.stderr)"
        )
        with caplog.at_level(logging.WARNING):
            assert read("docling", b"", LIMITS, command=_child(code)) == b"{}"
        assert (
            "docling gave part of the document: status partial_success" in caplog.text
        )

    def test_a_child_with_no_memory_limit_is_named(self, caplog) -> None:
        code = (
            f"import sys; print({NO_LIMIT!r}, file=sys.stderr); "
            "print('status success', file=sys.stderr)"
        )
        with caplog.at_level(logging.INFO, logger=_convert.__name__):
            read("docling", b"", LIMITS, command=_child(code))
        assert "ran with no memory limit" in caplog.text
        assert "gave part" not in caplog.text

    def test_the_child_gets_the_arena_limit(self) -> None:
        code = "import os; print(os.environ['MALLOC_ARENA_MAX'], end='')"
        assert read("docling", b"", LIMITS, command=_child(code)) == b"2"


class TestTheChildCommand:
    def test_the_child_finds_ish_on_the_import_path_of_the_parent(
        self, tmp_path, monkeypatch
    ) -> None:
        """-I drops PYTHONPATH and the user site, so the path goes in as an argument."""
        monkeypatch.setattr(sys, "path", ["", "relative", str(tmp_path), *sys.path])
        command = child_command("text", Limits(1, 2, 3, seconds=4, pages=5))
        assert command[:3] == [sys.executable, "-I", "-c"]
        path = json.loads(command[4])
        assert path[0] == str(tmp_path)
        assert "" not in path and "relative" not in path
        assert command[5:] == ["text", "5", "1", "4", "2", str(os.getpid())]

    def test_the_child_starts_from_its_command(self) -> None:
        """The real child runs, from the path given, with no PYTHONPATH."""
        found = read("text", pdf([["start"]]), TEXT_LIMITS)
        assert json.loads(found)["pages"] == ["start"]

    def test_the_default_docling_child_is_this_interpreter(self, monkeypatch) -> None:
        seen: list[list[str]] = []

        class Done:
            returncode = 0
            pid = 0

            def __init__(self, command, **options) -> None:
                seen.append(command)

            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                return None

            def communicate(self, data=None, timeout=None):
                return b"{}", b""

        monkeypatch.setattr(_convert.importlib.util, "find_spec", lambda name: object())
        monkeypatch.setattr(_convert.subprocess, "Popen", Done)
        limits = Limits(8, 10, 11, seconds=9, pages=7)
        assert read("docling", b"", limits) == b"{}"
        assert seen == [child_command("docling", limits)]

    def test_a_platform_with_no_process_group_kills_the_child(
        self, monkeypatch
    ) -> None:
        killed: list[str] = []

        class Child:
            pid = 0

            def kill(self) -> None:
                killed.append("child")

        _convert._stop(Child(), posix=False)
        assert killed == ["child"]


def test_no_process_outlives_a_stopped_child() -> None:
    """The child starts a process that holds the pipes, as docling's workers do.

    The process group of the child is gone after the timeout. The marker is
    unique to this run, so a second suite on the machine cannot match it.
    """
    marker = f"ish-test-grandchild-{uuid.uuid4().hex}"
    hang = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', "
        f"{marker!r}])\n"
        "time.sleep(60)\n"
    )
    # It never read the document: a download that hangs, say.
    with pytest.raises(ChildFailed, match="took more than 0 s, and was stopped before"):
        read("docling", b"", Limits(10, 1, 0.5), command=_child(hang))
    listed = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True)
    assert marker not in listed.stdout


@pytest.mark.skipif(os.name != "posix", reason="Windows gives an orphan no new parent")
def test_no_child_outlives_the_process_that_started_it() -> None:
    """A document can take docling an hour, and a killed server reads no result.

    The test holds the input of the child open, so only the watch of its
    parent ends the child. Both processes write to one pipe, and its end
    says that both are gone.
    """
    started = (
        "import subprocess\n"
        "from ish.adapters.parser.pdf import _convert\n"
        "words = _convert.child_command('text', _convert.TEXT_LIMITS)\n"
        "child = subprocess.Popen(words, start_new_session=True)\n"
        "print('started', flush=True)\n"
        "child.wait()\n"
    )
    given, held = os.pipe()
    parent = subprocess.Popen(
        [sys.executable, "-c", started], stdin=given, stdout=subprocess.PIPE
    )
    os.close(given)
    assert parent.stdout is not None
    assert parent.stdout.readline() == b"started\n"
    parent.kill()
    out, _err = parent.communicate(timeout=30)
    os.close(held)
    assert out == b""

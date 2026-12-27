"""The child process: limit the memory, read the PDF, write JSON alone.

A stand-in for docling sits in ``sys.modules``, so no test needs torch.
The text reader runs here as it runs in the child.
"""

import io
import json
import os
import signal
import sys
import types
from contextlib import contextmanager
from typing import Any

import pytest

from ish import programs
from ish.adapters.parser.pdf import _child
from ish.adapters.parser.pdf._child import (
    DOCUMENT_ERROR,
    MEMORY_ERROR,
    NO_LIMIT,
    READING,
    limit_memory,
    main,
)
from tests.unit.adapters.parser.pdf.pdf_files import Entry, pdf

PDF = pdf([["1 Scope", "text"]], [Entry(1, "1 Scope", 0)])


class _Result:
    def __init__(self, document: dict[str, Any]) -> None:
        self.status = types.SimpleNamespace(value="success")
        self.document = types.SimpleNamespace(export_to_dict=lambda: document)


class _ConversionError(Exception):
    """The error docling raises for a conversion it refuses."""


@pytest.fixture
def docling(monkeypatch) -> dict[str, Any]:
    """Install a stand-in for docling, and return what the child asked of it."""
    seen: dict[str, Any] = {}

    class PdfPipelineOptions:
        def __init__(self, **options: Any) -> None:
            seen["options"] = options

    class DocumentStream:
        def __init__(self, name: str, stream: io.BytesIO) -> None:
            seen["stream"] = (name, stream.read())

    class PdfFormatOption:
        def __init__(self, pipeline_options: Any) -> None:
            self.pipeline_options = pipeline_options

    class DocumentConverter:
        def __init__(self, format_options: dict[str, Any]) -> None:
            seen["formats"] = list(format_options)

        def initialize_pipeline(self, kind: str) -> None:
            seen["loaded"] = kind
            failure = seen.get("setup")
            if failure is not None:
                raise failure

        def convert(self, source: Any, **limits: Any) -> Any:
            seen["limits"] = limits
            failure = seen.get("fail")
            if failure is not None:
                raise failure
            return _Result({"body": {"children": []}})

    modules = {
        "docling": types.ModuleType("docling"),
        "docling.datamodel": types.ModuleType("docling.datamodel"),
        "docling.datamodel.base_models": types.SimpleNamespace(
            DocumentStream=DocumentStream, InputFormat=types.SimpleNamespace(PDF="pdf")
        ),
        "docling.datamodel.pipeline_options": types.SimpleNamespace(
            PdfPipelineOptions=PdfPipelineOptions
        ),
        "docling.document_converter": types.SimpleNamespace(
            DocumentConverter=DocumentConverter, PdfFormatOption=PdfFormatOption
        ),
        "docling.exceptions": types.SimpleNamespace(ConversionError=_ConversionError),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(
        _child, "limit_memory", lambda limit: seen.setdefault("memory", limit) and True
    )
    return seen


def _run(argv: list[str], data: bytes = PDF) -> tuple[int, bytes, str]:
    out, err = io.BytesIO(), io.StringIO()
    code = main(argv, io.BytesIO(data), out, err)
    return code, out.getvalue(), err.getvalue()


class TestTheConversion:
    def test_the_outline_and_the_document_go_out_as_json(self, docling) -> None:
        code, out, err = _run(["docling", "7", "8", "9.5", "10"])
        assert code == 0
        assert json.loads(out) == {
            "outline": [[1, "1 Scope", 1]],
            "document": {"body": {"children": []}},
        }
        assert err.splitlines()[-2:] == [READING, "status success"]

    def test_ocr_is_off_and_the_limits_reach_docling(self, docling) -> None:
        _run(["docling", "7", "8", "9.5", "10"])
        assert docling["options"] == {
            "do_ocr": False,
            "do_table_structure": True,
            "document_timeout": 9.5,
        }
        assert docling["limits"] == {"max_num_pages": 7, "max_file_size": 8}
        assert docling["memory"] == 10
        assert docling["stream"] == ("document.pdf", PDF)
        assert (docling["formats"], docling["loaded"]) == (["pdf"], "pdf")

    def test_running_out_of_memory_exits_with_its_own_status(self, docling) -> None:
        docling["fail"] = MemoryError()
        code, out, err = _run(["docling", "1", "2", "3", "4"])
        assert (code, out) == (MEMORY_ERROR, b"")
        assert "MemoryError" in err

    def test_a_conversion_docling_refuses_is_a_failure_of_the_document(
        self, docling
    ) -> None:
        docling["fail"] = _ConversionError("status: skipped.\nToo many pages")
        code, out, err = _run(["docling", "1", "2", "3", "4"])
        assert (code, out) == (DOCUMENT_ERROR, b"")
        assert err.splitlines()[-1] == (
            "_ConversionError: status: skipped. Too many pages"
        )

    def test_any_error_while_reading_is_a_failure_of_the_document(
        self, docling
    ) -> None:
        """An error torch raises at the address limit is one, by its phase."""
        docling["fail"] = RuntimeError("DefaultCPUAllocator: can't allocate memory")
        code, out, err = _run(["docling", "1", "2", "3", "4"])
        assert (code, out) == (DOCUMENT_ERROR, b"")
        assert err.splitlines()[-1].startswith("RuntimeError: DefaultCPUAllocator")

    def test_an_error_while_setting_up_is_a_failure_of_the_environment(
        self, docling
    ) -> None:
        """A model that did not load or download is no fault of the file."""
        docling["setup"] = RuntimeError("cannot download the weights")
        err = io.StringIO()
        with pytest.raises(RuntimeError, match="weights"):
            main(["docling", "1", "2", "3", "4"], io.BytesIO(PDF), io.BytesIO(), err)
        assert "limits" not in docling
        assert READING not in err.getvalue()

    def test_a_docling_that_cannot_import_is_a_failure_of_the_environment(
        self, monkeypatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "docling", None)
        monkeypatch.setattr(_child, "limit_memory", lambda limit: True)
        with pytest.raises(ImportError):
            _run(["docling", "1", "2", "3", "4"])

    def test_a_platform_with_no_limit_says_so(self, docling, monkeypatch) -> None:
        monkeypatch.setattr(_child, "limit_memory", lambda limit: False)
        assert NO_LIMIT in _run(["text", "0", "2", "3", "4"])[2]

    def test_the_arguments_come_from_the_command_line(
        self, docling, monkeypatch
    ) -> None:
        monkeypatch.setattr(sys, "argv", ["child", "text", "1", "2", "3", "4"])
        out = io.BytesIO()
        assert main(stdin=io.BytesIO(PDF), stdout=out, stderr=io.StringIO()) == 0
        assert json.loads(out.getvalue())["pages"] == ["1 Scope\ntext"]


class TestTheTextReader:
    def test_the_text_reader_writes_outline_labels_and_pages(self, docling) -> None:
        data = pdf([["a"], ["b"]], [Entry(1, "B", 1)], labels=["i", "ii"])
        code, out, _err = _run(["text", "0", "2", "3", "4"], data)
        assert code == 0
        assert json.loads(out) == {
            "outline": [[1, "B", 2]],
            "labels": ["i", "ii"],
            "pages": ["a", "b"],
        }

    def test_bytes_that_are_no_pdf_are_a_failure_of_the_document(self, docling) -> None:
        code, _out, err = _run(["text", "0", "2", "3", "4"], b"no pdf")
        assert code == DOCUMENT_ERROR
        assert "not a PDF that pdfium can read" in err

    def test_any_error_while_reading_is_a_failure_of_the_document(
        self, docling, monkeypatch
    ) -> None:
        def broken(document):
            raise KeyError("a page pdfium cannot read")

        monkeypatch.setattr(_child, "_page_texts", broken)
        code, _out, err = _run(["text", "0", "2", "3", "4"])
        assert code == DOCUMENT_ERROR
        assert err.splitlines()[-1].startswith("KeyError:")

    def test_a_pypdfium2_that_cannot_import_is_a_failure_of_the_environment(
        self, docling, monkeypatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "pypdfium2", None)
        with pytest.raises(ImportError):
            _run(["text", "0", "2", "3", "4"])

    def test_running_out_of_memory_while_reading_is_its_own_status(
        self, docling, monkeypatch
    ) -> None:
        def grab(document):
            raise MemoryError

        monkeypatch.setattr(_child, "_page_texts", grab)
        assert _run(["text", "0", "2", "3", "4"])[0] == MEMORY_ERROR


class TestTheMemoryLimit:
    def test_linux_limits_the_address_space(self, monkeypatch) -> None:
        import resource

        seen: list[tuple[int, tuple[int, int]]] = []
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(
            resource, "setrlimit", lambda kind, pair: seen.append((kind, pair))
        )
        assert limit_memory(100) is True
        assert seen == [
            (resource.RLIMIT_AS, (100, 100)),
            (resource.RLIMIT_CORE, (0, 0)),
        ]

    def test_another_platform_has_no_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "darwin")
        assert limit_memory(100) is False


class TestStandardOutputHoldsTheDocumentAlone:
    """docling logs to standard output. The parent must read JSON alone."""

    def test_other_writes_to_standard_output_go_to_standard_error(self, capfd) -> None:
        saved = os.dup(1)
        try:
            stream = _child._document_stream()
            os.write(1, b"a log line\n")
            stream.write(b"{}")
            stream.close()
        finally:
            os.dup2(saved, 1)
            os.close(saved)
        out, err = capfd.readouterr()
        assert out == "{}"
        assert "a log line" in err

    def test_the_real_standard_streams_are_the_default(
        self, docling, monkeypatch
    ) -> None:
        out = io.BytesIO()
        monkeypatch.setattr(_child, "_document_stream", lambda: out)
        monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(PDF)))
        assert main(["text", "0", "2", "3", "4"]) == 0
        assert json.loads(out.getvalue())["outline"] == [[1, "1 Scope", 1]]


class TestADocumentTooLargeToWrite:
    """The JSON holds the text a second time, so the memory can end there.

    The parent rests every PDF after a failure of the environment. Such a
    document is its own fault, so the others are still read.
    """

    def test_running_out_of_memory_is_a_failure_of_the_document(
        self, docling, monkeypatch
    ) -> None:
        def grab(document):
            raise MemoryError("when serializing dict item 'pages'")

        monkeypatch.setattr(_child.json, "dumps", grab)
        code, out, err = _run(["text", "0", "2", "3", "4"])
        assert (code, out) == (MEMORY_ERROR, b"")
        assert err.splitlines()[-2:] == [READING, "MemoryError"]

    def test_what_json_cannot_hold_is_a_failure_of_the_document(
        self, docling, monkeypatch
    ) -> None:
        monkeypatch.setattr(_child, "_page_texts", lambda document: [object()])
        code, out, err = _run(["text", "0", "2", "3", "4"])
        assert (code, out) == (DOCUMENT_ERROR, b"")
        assert err.splitlines()[-1].startswith("TypeError:")

    def test_an_output_that_closed_is_no_failure_of_the_document(self, docling) -> None:
        class Closed(io.BytesIO):
            def write(self, data: Any) -> int:
                raise BrokenPipeError

        with pytest.raises(BrokenPipeError):
            main(["text", "0", "2", "3", "4"], io.BytesIO(PDF), Closed(), io.StringIO())


def test_the_child_ends_its_group_when_its_parent_goes(monkeypatch) -> None:
    """docling can start processes too, and nobody reads what they make."""
    sent: list[tuple[int, int]] = []
    watched: list[int | None] = []

    @contextmanager
    def watch(*, first, end):
        watched.append(first)
        end()
        yield

    monkeypatch.setattr(programs, "parent_watched", watch)
    monkeypatch.setattr(os, "killpg", lambda *words: sent.append(words))
    monkeypatch.setattr(_child, "main", lambda: 7)
    monkeypatch.setattr(sys, "argv", ["-c", "text", "1234"])
    assert _child.run() == 7
    assert watched == [1234]
    assert sent == [(0, signal.SIGKILL)]
    assert sys.argv == ["-c", "text"]

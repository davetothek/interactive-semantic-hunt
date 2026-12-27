"""Read one PDF in a child process: the child of ``_convert.py``.

Read the PDF on standard input, and write what it holds as JSON on
standard output, and nothing else there. The first argument is the
reader:

- ``text`` writes the outline, the page labels, and the text of each
  page, read with pypdfium2.
- ``docling`` writes the outline and the document docling makes. OCR
  is off, and the table structure is on.

The other arguments are the limits: the most pages, the most bytes, the
seconds docling may take, and the bytes of address space.

The child works in two phases, and the phase of a failure says whose
failure it is. The setup imports the reader and loads its models. It
does not depend on the document, so a failure there is a failure of the
environment, and the child exits with the status of the error. A
failure while the child reads the document, or makes the JSON of it, is
a failure of the document: ``MEMORY_ERROR`` when the memory ran out,
``DOCUMENT_ERROR`` for any other error. The last line on standard error
says why. After a success, it is the status of the conversion.
"""

import io
import json
import os
import signal
import sys
from collections.abc import Callable, Sequence
from typing import Any, BinaryIO, TextIO

MEMORY_ERROR = 3
"""The exit status of a child whose document took more memory than the limit."""

DOCUMENT_ERROR = 4
"""The exit status of a child that failed while it read the document."""

NO_LIMIT = "no memory limit"
"""The line on standard error of a child that runs with no memory limit."""

READING = "reading the document"
"""The line on standard error that ends the setup.

A child that dies before it is killed by what it loads, not by the
document.
"""

TEXT = "text"
DOCLING = "docling"

Reader = Callable[[bytes], tuple[str, dict[str, Any]]]
"""Read a PDF: return the status of the read and what it holds."""


def limit_memory(limit: int) -> bool:
    """Limit the address space of this process to *limit* bytes, on Linux.

    Write no core file either: pdfium aborts at the limit, and a core
    file would land in the folder the index runs from. Return False on
    a platform where the limit does not hold.
    """
    if not sys.platform.startswith("linux"):
        return False
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return True


def run() -> int:
    """Read one PDF, and end with the process that the last argument names.

    A document can take docling an hour, and nobody reads the result once
    that process is gone. End the whole group, because docling can start
    processes too.
    """
    from ish.programs import parent_watched

    def end() -> None:
        os.killpg(0, signal.SIGKILL)

    with parent_watched(first=int(sys.argv.pop()), end=end):
        return main()


def main(
    argv: Sequence[str] | None = None,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Read the PDF on *stdin* and write what it holds to *stdout*."""
    args = list(sys.argv[1:] if argv is None else argv)
    mode = args[0]
    pages, size, seconds, memory = (
        int(args[1]),
        int(args[2]),
        float(args[3]),
        int(args[4]),
    )
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or _document_stream()
    stderr = stderr or sys.stderr
    if not limit_memory(memory):
        print(NO_LIMIT, file=stderr)
    data = stdin.read()
    # The setup: an error here escapes, and the exit status says so.
    reader = _docling(pages, size, seconds) if mode == DOCLING else _text()
    print(READING, file=stderr, flush=True)
    try:
        status, document = reader(data)
        # The JSON holds the text of the document a second time, so the
        # memory can run out here too.
        found = json.dumps(document).encode("utf-8")
    except MemoryError:
        print("MemoryError", file=stderr)
        return MEMORY_ERROR
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}".replace("\n", " "), file=stderr)
        return DOCUMENT_ERROR
    stdout.write(found)
    stdout.flush()
    print(f"status {status}", file=stderr)
    return 0


def _text() -> Reader:
    """Set up the text reader."""
    import importlib

    # Import in the setup, so a reader that cannot load is no fault of
    # the document.
    importlib.import_module("pypdfium2")
    return lambda data: ("success", read_text(data))


def read_text(data: bytes) -> dict[str, Any]:
    """Return the outline, the labels, and the text of each page of *data*."""
    return _with_pdf(
        data,
        lambda document: {
            "outline": _outline(document),
            "labels": [document.get_page_label(i) for i in range(len(document))],
            "pages": _page_texts(document),
        },
    )


def read_outline(data: bytes) -> list[list[Any]]:
    """Return the outline of *data*: the level, title, and page of each entry."""
    return _with_pdf(data, _outline)


def _outline(document: Any) -> list[list[Any]]:
    from ish.adapters.parser.pdf._text import outline

    return [[entry.level, entry.title, entry.page] for entry in outline(document)]


def _page_texts(document: Any) -> list[str]:
    from ish.adapters.parser.pdf._text import page_texts

    return page_texts(document)


def _with_pdf(data: bytes, read: Any) -> Any:
    """Return what *read* finds in the PDF *data*, opened with pypdfium2."""
    import pypdfium2

    try:
        document = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as exc:
        raise ValueError(f"The file is not a PDF that pdfium can read: {exc}") from exc
    try:
        return read(document)
    finally:
        document.close()


def _document_stream() -> BinaryIO:
    """Return the standard output for the document alone.

    docling logs to standard output. Send every other write to that
    descriptor to standard error, so the parent reads JSON alone.
    """
    sys.stdout.flush()
    kept = os.dup(1)
    os.dup2(2, 1)
    return os.fdopen(kept, "wb")


def _docling(pages: int, size: int, seconds: float) -> Reader:
    """Set up docling: import it, and load its models.

    A model that cannot load, or cannot download, fails here, before any
    document is read.
    """
    from docling.datamodel.base_models import DocumentStream, InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions(
        do_ocr=False, do_table_structure=True, document_timeout=seconds
    )
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )
    converter.initialize_pipeline(InputFormat.PDF)

    def convert(data: bytes) -> tuple[str, dict[str, Any]]:
        result = converter.convert(
            DocumentStream(name="document.pdf", stream=io.BytesIO(data)),
            max_num_pages=pages,
            max_file_size=size,
        )
        status = getattr(result.status, "value", str(result.status))
        document = result.document.export_to_dict()
        return str(status), {"outline": read_outline(data), "document": document}

    return convert


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

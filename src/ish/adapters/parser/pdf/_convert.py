"""Read a PDF in a child process, within limits.

A PDF can hold a compressed stream that expands a thousand times: a
file of 1 MB took 2 GB as pdfium read it. docling loads torch and a
layout model, and held 2.4 GB. So both readers run in a child process,
``_child.py``, and the limits stop a document that would run for
hours or take all the memory:

- ``file_bytes``, and for docling ``pages``, refuse a file before the
  reader reads it.
- ``seconds`` stops docling inside the child. The parent kills the
  process group of the child after ``wall`` seconds, so no process
  that docling started outlives it. On POSIX the child also ends its
  group within a second after the parent goes, whatever ended the parent.
- On Linux the child limits its address space with ``RLIMIT_AS``, so
  an allocation past the limit fails in the child and not in the
  machine. Other platforms have no such limit that holds, and the
  child runs without one.

The child reads the PDF on its standard input and writes JSON on its
standard output, so no file of a tree is written to disk on the way.
It gets the import path of this process, so a child finds ish where
this process found it.

A failure while the child reads the document raises ``DocumentFailed``,
and the file is marked read with no chunks: a damaged or encrypted
file, or a file past a limit, ``PastLimit``. A failure of the
environment raises ``ChildFailed``, and a later refresh reads the file
again: a model that did not download, a missing extra, a reader that
cannot start. The child tells the two apart by the phase it failed in.
"""

import importlib.util
import json
import logging
import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from ish.adapters.parser.pdf._child import (
    DOCLING,
    DOCUMENT_ERROR,
    MEMORY_ERROR,
    NO_LIMIT,
    READING,
)
from ish.application.ports.parser import (
    MAX_FILE_BYTES,
    ParseError,
    ParserUnavailable,
)

log = logging.getLogger(__name__)

EXTRA = "pdf"
INSTALL = (
    "pip install 'interactive-semantic-hunt[pdf]' "
    "--extra-index-url https://download.pytorch.org/whl/cpu"
)

_BOOT = (
    "import json, sys\n"
    "sys.path[:] = json.loads(sys.argv[1])\n"
    "del sys.argv[1]\n"
    "from ish.adapters.parser.pdf._child import run\n"
    "sys.exit(run())\n"
)
"""Start the child on the import path the parent gives it."""

CHILD_ENV = {"MALLOC_ARENA_MAX": "2"}
"""Each thread of glibc may reserve an arena of 64 MB of address space.

Two arenas keep the address space of the child near the memory it uses,
so the address limit can sit close to it.
"""


class MissingExtra(ParserUnavailable):
    """Raise when ``pdf_parser`` is ``docling`` and the ``pdf`` extra is absent."""


class ChildFailed(ParserUnavailable):
    """Raise when the child failed for a reason outside the document."""


class DocumentFailed(ParseError):
    """Raise when the child failed while it read the document."""


class PastLimit(DocumentFailed):
    """Raise when a document passes a limit: its size, its time, or its memory."""


@dataclass(frozen=True, slots=True)
class Limits:
    """What one read of a PDF may take."""

    file_bytes: int
    """The largest file the reader reads."""

    memory_bytes: int
    """The address space of the child. It is not the memory in use."""

    wall: float
    """The seconds after which the parent kills the child."""

    seconds: float = 0
    """``document_timeout`` of docling."""

    pages: int = 0
    """``max_num_pages`` of docling."""


TEXT_LIMITS = Limits(file_bytes=MAX_FILE_BYTES, memory_bytes=512 * 1024**2, wall=60)
"""Text of 1,000 pages of FIPS 197 took 130 MB of address space in 1.6 s.

``wall`` protects the run from a small file whose pages share one long
content stream, because pdfium reads the stream again for each page.
"""

DOCLING_LIMITS = Limits(
    file_bytes=100 * 1024**2,
    memory_bytes=12 * 1024**3,
    wall=3_600 + 600,
    seconds=3_600,
    pages=1_000,
)
"""About an hour of a 4-core server at 3 s a page. ``wall`` adds the time
to load the models, and to fetch their weights on the first run."""


def docling_installed() -> bool:
    """Return True when the ``pdf`` extra, and docling with it, is installed.

    Find the module without an import. A call takes about 30 us, so a
    caller may ask once for each PDF.
    """
    return importlib.util.find_spec("docling") is not None


def read(
    mode: str,
    data: bytes,
    limits: Limits,
    command: Sequence[str] | None = None,
) -> bytes:
    """Return the JSON the child writes for the PDF in *data*.

    *mode* is the reader, ``text`` or ``docling``. *command* starts the
    child. The default is the child module, in this interpreter.
    """
    if len(data) > limits.file_bytes:
        raise PastLimit(
            f"The PDF holds {len(data)} bytes, more than the {limits.file_bytes} "
            f"that the {mode} reader may read."
        )
    if command is None:
        if mode == DOCLING and not docling_installed():
            raise MissingExtra(
                f'pdf_parser = "docling" needs the {EXTRA} extra of ish. Install '
                f'it with: {INSTALL}. Or set pdf_parser = "text".'
            )
        command = child_command(mode, limits)
    posix = os.name == "posix"
    with subprocess.Popen(
        list(command),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, **CHILD_ENV},
        start_new_session=posix,
    ) as child:
        try:
            out, err = child.communicate(data, timeout=limits.wall)
        except subprocess.TimeoutExpired as exc:
            _stop(child, posix)
            _out, err = child.communicate()
            stopped = (
                f"The {mode} reader took more than {limits.wall:.0f} s, and was stopped"
            )
            if READING not in _lines(err):
                raise ChildFailed(f"{stopped} before it read the document.") from exc
            raise PastLimit(f"{stopped}.") from exc
    said = _lines(err)
    last = said[-1] if said else f"exit status {child.returncode}"
    if child.returncode == MEMORY_ERROR:
        raise PastLimit(_memory(mode, limits))
    if child.returncode < 0:
        signal_stop = f"The {mode} reader stopped on signal {-child.returncode}"
        # A death in the setup is what the reader loads, the same for
        # every document. A death while it reads is the document's.
        if READING not in said:
            raise ChildFailed(f"{signal_stop} before it read the document.")
        raise PastLimit(f"{signal_stop}. " + _memory(mode, limits))
    if child.returncode == DOCUMENT_ERROR:
        raise DocumentFailed(last)
    if child.returncode != 0:
        raise ChildFailed(f"The {mode} reader failed: {last}")
    if NO_LIMIT in said:
        log.info("The %s reader ran with no memory limit on %s.", mode, sys.platform)
    if last.startswith("status ") and last != "status success":
        log.warning("docling gave part of the document: %s", last)
    return out


def _lines(err: bytes) -> list[str]:
    return err.decode("utf-8", "replace").strip().splitlines()


def _memory(mode: str, limits: Limits) -> str:
    return (
        f"The document needs more than the {limits.memory_bytes // 1024**2} MB "
        f"of address space that the {mode} reader may use."
    )


def _stop(child: subprocess.Popen, posix: bool) -> None:
    """Kill *child*, and on POSIX each process it started."""
    if posix:
        os.killpg(child.pid, signal.SIGKILL)
    else:
        child.kill()


def child_command(mode: str, limits: Limits) -> list[str]:
    """Return the command that runs the child as *mode* under *limits*.

    ``-I`` keeps the environment and the folder of the parent out of the
    child, and the import path of the parent goes in as an argument. The last
    argument is this process, which the child must not outlive.
    """
    path = [entry for entry in sys.path if entry and os.path.isabs(entry)]
    return [
        sys.executable,
        "-I",
        "-c",
        _BOOT,
        json.dumps(path),
        mode,
        str(limits.pages),
        str(limits.file_bytes),
        str(limits.seconds),
        str(limits.memory_bytes),
        str(os.getpid()),
    ]

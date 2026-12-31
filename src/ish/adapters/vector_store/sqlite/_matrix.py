"""The matrix a search scores, and its file beside an index, mapped.

Reading every blob out of SQLite and joining them cost a process 310 to
460 ms for 224 MB of vectors. Mapping the same bytes cost 18 ms. The file
is a cache. It carries a stamp of the index state it was built from, and
a file that does not match is read past and written again.

Each row of the matrix also carries the content hash of its vector, so a
store can bring a matrix it holds up to date from the rows that changed.
"""

import contextlib
import json
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# The matrix file beside an index: a header of this many bytes, then
# the chunk ids as int64, then the vectors as float32, one row each,
# then the content hash of each row as bytes of one fixed width. The
# header is JSON, padded with spaces, and names the format, the model,
# the width, the row count, the width of a hash, and the stamp of the
# index state.
MATRIX_SUFFIX = "-matrix-v2"
MATRIX_FORMAT = 2
MATRIX_HEADER_BYTES = 4096

# The file of format 1, which holds no hashes, and which releases before
# format 2 write and read. Each format has a name of its own, so an old
# process beside a new one keeps its own file current, and neither reads
# the file of the other as damaged and writes it again.
FORMAT_1_SUFFIX = "-matrix"

# Every matrix file that can sit beside an index.
MATRIX_SUFFIXES = (MATRIX_SUFFIX, FORMAT_1_SUFFIX)

# Who may read a file of an index: the user alone.
FILE_MODE = 0o600


def _private(path: str, flags: int) -> int:
    """Open a new file of an index, for ``open()``."""
    return os.open(path, flags, FILE_MODE)


def _header(path: Path) -> dict[str, Any] | None:
    """Return the header of the matrix file at *path*, or None for no valid one."""
    try:
        with path.open("rb") as handle:
            header = json.loads(handle.read(MATRIX_HEADER_BYTES))
    except (OSError, ValueError):
        return None
    return header if isinstance(header, dict) else None


@dataclass(frozen=True)
class Matrix:
    """The rows a search scores: a chunk id, a vector, and a content hash each.

    The rows of the chunks come first, in the order of their ids. The
    rows of the windows come next, in the order the index holds them.
    The hash of a row names its vector, as UTF-8.
    """

    identifiers: Any
    vectors: Any
    keys: Any

    def key_list(self) -> list[bytes]:
        """Return the content hash of each row as a list."""
        keys = self.keys
        return keys if isinstance(keys, list) else keys.tolist()


class MatrixFile:
    """Map and write the matrix file of one index, for one model."""

    def __init__(self, path: Path, model_id: str, format_1: Path) -> None:
        self.path = path
        self.model_id = model_id
        # The file of format 1 beside the index.
        self.format_1 = format_1
        # The index state the file was last mapped or written under.
        self.saved: tuple[int, int] | None = None

    def map(self, width: int, stamp: tuple[int, int], count: int) -> Matrix | None:
        """Map the matrix file beside the index, or return None.

        Return None for a file that is absent, that describes another
        model, another width, or another state of the index, or that is
        not the size its header claims. Return None too for a file that
        does not have the *count* of rows that the index has. Such a file
        lacks a vector that came later. The blobs are read then, and
        the file is written again.
        """
        import numpy

        path = self.path
        header = _header(path)
        if header is None:
            return None
        expected = {
            "format": MATRIX_FORMAT,
            "model_id": self.model_id,
            "dim": width,
            "stamp": list(stamp),
            "rows": count,
        }
        if count < 1 or {key: header.get(key) for key in expected} != expected:
            return None
        key_bytes = header.get("key_bytes")
        if not isinstance(key_bytes, int) or key_bytes < 1:
            return None
        size = MATRIX_HEADER_BYTES + count * (8 + 4 * width + key_bytes)
        vectors_at = MATRIX_HEADER_BYTES + count * 8
        try:
            if path.stat().st_size != size:
                return None
            identifiers = numpy.memmap(
                path,
                dtype=numpy.int64,
                mode="r",
                offset=MATRIX_HEADER_BYTES,
                shape=(count,),
            )
            matrix = numpy.memmap(
                path,
                dtype=numpy.float32,
                mode="r",
                offset=vectors_at,
                shape=(count, width),
            )
            keys = numpy.memmap(
                path,
                dtype=f"S{key_bytes}",
                mode="r",
                offset=vectors_at + count * 4 * width,
                shape=(count,),
            )
        except (OSError, ValueError) as exc:
            log.debug("Cannot map the matrix beside %s: %s", path, exc)
            return None
        self.saved = stamp
        return Matrix(identifiers, matrix, keys)

    def is_of_another_model(self) -> bool:
        """Return True when the file names a model, and not this one."""
        header = _header(self.path)
        return header is not None and header.get("model_id") != self.model_id

    def save(self, stamp: tuple[int, int], held: Matrix) -> None:
        """Write the matrix file beside the index, for the next process.

        Write a temporary file and rename it into place, so a reader
        never maps a file that is half written. A file that cannot be
        written costs nothing but the blobs it would have saved.

        Write no file when a hash ends with a NUL byte, because a field
        of fixed width cannot tell that byte from its padding.
        """
        import numpy

        keys = held.key_list()
        if any(key.endswith(b"\0") for key in keys):
            return
        key_bytes = max([1, *map(len, keys)])
        header = json.dumps(
            {
                "format": MATRIX_FORMAT,
                "model_id": self.model_id,
                "dim": int(held.vectors.shape[1]),
                "rows": int(held.vectors.shape[0]),
                "key_bytes": key_bytes,
                "stamp": list(stamp),
            }
        ).encode("utf-8")
        if len(header) > MATRIX_HEADER_BYTES:
            return
        path = self.path
        partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
        try:
            # A part that a stopped process left would keep its own mode.
            partial.unlink(missing_ok=True)
            with open(partial, "xb", opener=_private) as handle:
                handle.write(header.ljust(MATRIX_HEADER_BYTES))
                # Write the memory of each array. A copy of the matrix as
                # bytes costs as much again as the write itself.
                handle.write(
                    numpy.ascontiguousarray(held.identifiers, dtype=numpy.int64).data
                )
                handle.write(
                    numpy.ascontiguousarray(held.vectors, dtype=numpy.float32).data
                )
                handle.write(numpy.array(keys, dtype=f"S{key_bytes}").data)
            os.replace(partial, path)
        except OSError as exc:
            log.debug("Cannot write the matrix beside %s: %s", path, exc)
            with contextlib.suppress(OSError):
                partial.unlink()
            return
        self.saved = stamp
        self._remove_stale_format_1(stamp)

    def _remove_stale_format_1(self, stamp: tuple[int, int]) -> None:
        """Remove the file of format 1 unless it describes the index at *stamp*.

        No old process keeps a stale file current, so the removal costs an
        old process nothing, and gives back the space of a second matrix.
        Leave a current file to the old process that maps it.
        """
        try:
            with self.format_1.open("rb") as handle:
                header = json.loads(handle.read(MATRIX_HEADER_BYTES))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            header = None
        if isinstance(header, dict) and header.get("stamp") == list(stamp):
            return
        with contextlib.suppress(OSError):
            self.format_1.unlink()


def joined(rows: Sequence[tuple[int, bytes, int, bytes]], width: int) -> Matrix:
    """Return *rows* of id, hash, width, and vector as one matrix."""
    import numpy

    vectors = numpy.frombuffer(
        b"".join(row[3] for row in rows), dtype=numpy.float32
    ).reshape(len(rows), width)
    identifiers = numpy.asarray([row[0] for row in rows], dtype=numpy.int64)
    return Matrix(identifiers, vectors, [row[1] for row in rows])


def updated(
    held: Matrix,
    where: Mapping[bytes, int],
    keys: Sequence[tuple[int, bytes]],
    fetched: Mapping[bytes, bytes],
) -> Matrix:
    """Return the matrix of *keys*, from the rows of *held* and *fetched*.

    *keys* names the id and the hash of each row of the index as it is
    now, in the order of a matrix. *where* names a row of *held* for each
    hash it has. Copy the vector of such a hash from *held*. Take the
    vector of each other hash from *fetched*, and leave out a row whose
    hash has no vector in either.

    The caller proves that no stored vector changed or went away since
    *held* was read. A hash then stands for the same vector in both.
    """
    import numpy

    identifiers: list[int] = []
    hashes: list[bytes] = []
    slots: list[int] = []
    sources: list[int] = []
    added: list[int] = []
    for identifier, key in keys:
        row = where.get(key)
        if row is not None:
            slots.append(len(identifiers))
            sources.append(row)
        elif key in fetched:
            added.append(len(identifiers))
        else:
            continue
        identifiers.append(identifier)
        hashes.append(key)

    width = int(held.vectors.shape[1])
    vectors = numpy.empty((len(identifiers), width), dtype=numpy.float32)
    # Copy each run of rows that keeps its order as one slice. One file
    # that changed leaves a few long runs, and a slice copies its rows
    # once, where a gather copies them twice.
    at = numpy.asarray(slots, dtype=numpy.int64)
    rows = numpy.asarray(sources, dtype=numpy.int64)
    breaks = numpy.flatnonzero((numpy.diff(at) != 1) | (numpy.diff(rows) != 1)) + 1
    starts = [0, *breaks.tolist()] if slots else []
    ends = [*breaks.tolist(), len(slots)] if slots else []
    for start, end in zip(starts, ends, strict=True):
        slot, row = slots[start], sources[start]
        vectors[slot : slot + end - start] = held.vectors[row : row + end - start]
    vectors[added] = numpy.frombuffer(
        b"".join(fetched[hashes[slot]] for slot in added), dtype=numpy.float32
    ).reshape(len(added), width)
    return Matrix(numpy.asarray(identifiers, dtype=numpy.int64), vectors, hashes)

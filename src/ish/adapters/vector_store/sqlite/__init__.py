"""SQLite: the persistent vector store, its tables, and its matrix file.

``store.py`` holds the store that writes an index, and ``reader.py`` the one
that reads it alone. ``_queries.py`` holds the queries of both, and
``_open.py`` opens a file to read it. ``_schema.py`` holds the tables and their
version, ``_matrix.py`` the file of vectors mapped beside an index,
``_lock.py`` the lock that lets one writer into an index at a time, and
``_checked.py`` the time of the last complete check of an index.
"""

from ish.adapters.vector_store.sqlite._checked import CHECKED_SUFFIX, read_checked
from ish.adapters.vector_store.sqlite._lock import sweeping, writing
from ish.adapters.vector_store.sqlite._matrix import (
    FORMAT_1_SUFFIX,
    MATRIX_HEADER_BYTES,
    MATRIX_SUFFIX,
    MATRIX_SUFFIXES,
)
from ish.adapters.vector_store.sqlite._schema import (
    MIGRATES_FROM,
    SCHEMA_VERSION,
    SHARED_PREFIX,
    shared_name,
)
from ish.adapters.vector_store.sqlite.reader import SqliteReader
from ish.adapters.vector_store.sqlite.store import (
    SqliteVectorStore,
    chunk_paths,
    count_chunks,
    holds_below,
    holds_chunk,
    make_directory,
)

__all__ = [
    "CHECKED_SUFFIX",
    "FORMAT_1_SUFFIX",
    "MATRIX_HEADER_BYTES",
    "MATRIX_SUFFIX",
    "MATRIX_SUFFIXES",
    "MIGRATES_FROM",
    "SCHEMA_VERSION",
    "SHARED_PREFIX",
    "SqliteReader",
    "SqliteVectorStore",
    "chunk_paths",
    "count_chunks",
    "holds_below",
    "holds_chunk",
    "make_directory",
    "read_checked",
    "shared_name",
    "sweeping",
    "writing",
]

"""SQLite: the persistent vector store, its tables, and its matrix file.

``store.py`` holds the store. ``_schema.py`` holds the tables and their
version, ``_matrix.py`` the file of vectors mapped beside an index, and
``_lock.py`` the lock that lets one writer into an index at a time.
"""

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
from ish.adapters.vector_store.sqlite.store import (
    SqliteVectorStore,
    count_chunks,
    holds_below,
    holds_chunk,
    make_directory,
)

__all__ = [
    "FORMAT_1_SUFFIX",
    "MATRIX_HEADER_BYTES",
    "MATRIX_SUFFIX",
    "MATRIX_SUFFIXES",
    "MIGRATES_FROM",
    "SCHEMA_VERSION",
    "SHARED_PREFIX",
    "SqliteVectorStore",
    "count_chunks",
    "holds_below",
    "holds_chunk",
    "make_directory",
    "shared_name",
    "sweeping",
    "writing",
]

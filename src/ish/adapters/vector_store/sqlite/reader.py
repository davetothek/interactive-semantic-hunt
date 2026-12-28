"""Read an index that this program does not write.

A search of several indexes reads each through ``SqliteReader``. It makes,
converts, and drops no table, and writes no matrix file, so a search needs no
right to write. ``store.py`` holds the writer, and ``_queries.py`` the queries
of both. ``_open.py`` says how a file opens where this process may not write.
"""

import sqlite3
from collections.abc import Callable
from pathlib import Path

from ish.adapters.vector_store.sqlite._open import (
    NOT_PERMITTED,
    Look,
    attach_to_read,
    busy,
    code_of,
    connect_to_read,
    look_at,
)
from ish.adapters.vector_store.sqlite._queries import Queries
from ish.adapters.vector_store.sqlite._schema import (
    EVERY_PART,
    SCHEMA_VERSION,
    SHARED_META_SCHEMA,
    VECTORS_SCHEMA,
)
from ish.application.ports.vector_store import (
    Ranker,
    StoreBusy,
    StoreTooOld,
    StoreUnreadable,
)

READS = 5
"""How many times to run one read of a file that changes during each."""

NO_FILE = Look((0, 0, 0, 0), wal=False)
"""A look that no file gives."""


class SqliteReader(Queries):
    """Search and list one index file, and change nothing."""

    def __init__(
        self,
        db_path: Path,
        *,
        model_id: str,
        root: Path | None = None,
        shared: Path | None = None,
        ranker: Ranker,
    ) -> None:
        """Open the index at *db_path* of the tree at *root*.

        Find the vectors where ``SqliteVectorStore`` puts them: in *shared*,
        in the store that the index names, or in the index.

        Raise ``StoreTooNew`` for an index that a newer ish wrote,
        ``StoreTooOld`` for one whose tables a writer must convert first,
        ``StoreUnreadable`` for one with no tables yet, and ``StoreBusy`` for
        one that another program holds or deleted.
        """
        super().__init__(db_path, model_id=model_id, tree=root, ranker=ranker)
        self._shared = shared
        # How each file was before it opened whose changes the connection misses.
        self._still: dict[Path, Look] = {}
        self._open()

    def _open(self) -> None:
        """Open the index and the store of its vectors, each in its own way."""
        still: dict[Path, Look] = {}
        self._looked = self._matrix_cache = None
        try:
            before = look_at(self._path)
            self._db, immutable = connect_to_read(self._path)
            if immutable:
                still[self._path] = before
            try:
                still |= self._find_vectors(self._checked_meta().get("shared"))
            except BaseException:
                self._db.close()
                raise
        except sqlite3.OperationalError as exc:
            if not self._path.exists():
                # A forget can come between the listing and the open.
                raise StoreBusy(f"The index {self._path} is gone.") from exc
            if code_of(exc) in NOT_PERMITTED:
                tree = self._tree or self._path
                why = (
                    f"This program cannot read the index of {tree}: {exc}. Make sure "
                    f"that you can read and write {self._path} and its directory."
                )
                raise StoreUnreadable(why, {tree: why}) from exc
            raise busy(self._path, exc) from exc
        self._still = still

    def _checked_meta(self) -> dict[str, str]:
        """Return what the index says of itself. Raise for tables of another ish."""
        meta = self._meta()
        tree = self._tree or self._path
        if meta is None:
            # A program makes the file before the tables. A caller compares the
            # mark of an unreadable index, and so reads this one later.
            why = (
                f"The index of {tree} has no tables yet. "
                "Another ish program can be making it now."
            )
            raise StoreUnreadable(why, {tree: why})
        self._refuse_newer(meta)
        too_old = StoreTooOld(tree)
        if meta.get("schema_version") != SCHEMA_VERSION:
            raise too_old
        try:
            self._db.execute(EVERY_PART)
        except sqlite3.OperationalError as exc:
            raise too_old if code_of(exc) == sqlite3.SQLITE_ERROR else exc from None
        return meta

    def _find_vectors(self, named: str | None) -> dict[Path, Look]:
        """Attach the store of the vectors, if the index has one apart.

        *named* is the store that the index names. Return how the store was
        before it opened when this connection sees no later change of it, and
        else nothing.

        A store that is not there holds no vector, and a writer makes it. So
        attach an empty one in memory until then.
        """
        shared = self._shared or (Path(named) if named else None)
        self._vectors = "main.vectors" if shared is None else "shared.vectors"
        if shared is None:
            return {}
        before = look_at(shared)
        if before.file is None:
            self._db.execute("ATTACH DATABASE ':memory:' AS shared")
            self._db.executescript(
                VECTORS_SCHEMA.format(schema="shared") + SHARED_META_SCHEMA
            )
            return {shared: before}
        return {shared: before} if attach_to_read(self._db, shared, "shared") else {}

    def _reading[R](self, read: Callable[[], R]) -> R:
        """Run *read* as ``Queries`` does, on files that stay as they are.

        A connection sees no write of another program to an immutable file, and a
        write during a read can mix two states. So look at each such file before and
        after the read. Open the files and read again when one changed. No
        other thread reads meanwhile, because the connection can close.
        """
        if not self._still:
            return super()._reading(read)
        with self._lock:
            for _ in range(READS):
                if self._moved():
                    # An open that fails must lead to another open.
                    self._still = {self._path: NO_FILE}
                    self._db.close()
                    self._open()
                try:
                    found = super()._reading(read)
                except Exception:
                    if not self._moved():
                        raise
                    continue
                if not self._moved():
                    return found
        raise StoreBusy(
            f"Another process writes the index {self._path} again and again."
        )

    def _moved(self) -> bool:
        """Return True when such a file is not as it was before it opened."""
        return any(look_at(path) != seen for path, seen in self._still.items())

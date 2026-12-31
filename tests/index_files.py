"""Tell what a run left in an index directory."""

from pathlib import Path

# The files SQLite keeps beside an index while a connection reads it.
COMPANIONS = ("-wal", "-shm")


def listing(directory: Path) -> set[str]:
    """Return every path under *directory*, relative to it."""
    if not directory.exists():
        return set()
    return {str(p.relative_to(directory)) for p in directory.rglob("*")}


def new_files(directory: Path, before: set[str]) -> set[str]:
    """Return what a run added to *directory* since the listing *before*.

    Leave out the journal of an index that was there before. A reader of
    that index opens it, and opening is not a new index. Any file of a
    new index counts: the index, its matrix, its journal.
    """
    kept = {name for name in before if name.endswith(".db")}
    return {
        name
        for name in listing(directory) - before
        if not any(name == f"{db}{end}" for db in kept for end in COMPANIONS)
    }


def below_of(catalog, path: Path) -> dict[Path, Path]:
    """Map each tree the catalog lists at or below *path* to its index file."""
    from ish.application import stored

    return {e.tree: e.path for e in stored.below(catalog.entries(), path)}


def covering_of(catalog, path: Path, checkout: Path | None = None):
    """Return the tree and the index file that cover *path*, or None."""
    from ish.application import stored
    from ish.bootstrap import OuterTrees

    found = stored.covering(catalog.entries(), path, checkout, takes=OuterTrees())
    return None if found is None else (found.tree, found.path)

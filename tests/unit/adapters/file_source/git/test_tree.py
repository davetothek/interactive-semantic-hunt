"""Test the reader of the trees of a commit."""

import pytest

from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git._pack import BLOB, TREE, GitObject, object_id
from ish.adapters.file_source.git._tree import read_tree
from ish.application.ports.file_source import FileSourceError

URL = "https://git.example.invalid/hw/specs.git"
FILE, RUN, LINK, FOLDER, MODULE = "100644", "100755", "120000", "40000", "160000"
BLOB_ID = "ab" * 20


class Trees:
    """Make tree objects, and keep each by its id."""

    def __init__(self) -> None:
        self.objects: dict[str, GitObject] = {}

    def add(self, *entries: tuple[str, str, str]) -> str:
        """Return the id of a tree of *entries*: a mode, a name, and an id."""
        data = b"".join(
            f"{mode} {name}".encode() + b"\0" + bytes.fromhex(oid)
            for mode, name, oid in entries
        )
        made = GitObject(TREE, data)
        self.objects[object_id(made)] = made
        return object_id(made)

    def nested(self, folders: int) -> str:
        """Return the id of a tree with one file below *folders* folders."""
        tree = self.add((FILE, "a.md", BLOB_ID))
        for _ in range(folders):
            tree = self.add((FOLDER, "d", tree))
        return tree


class TestReadTree:
    """Verify the files of a tree come with their paths, in the order of git."""

    def test_each_file_comes_with_its_path(self) -> None:
        trees = Trees()
        docs = trees.add((FILE, "a.adoc", BLOB_ID), (RUN, "run.sh", BLOB_ID))
        empty = trees.add()
        top = trees.add(
            (FILE, "b.md", BLOB_ID),
            (FOLDER, "docs", docs),
            (FOLDER, "empty", empty),
            (LINK, "link.md", BLOB_ID),
            (MODULE, "module", BLOB_ID),
            (FILE, "z.md", BLOB_ID),
        )
        files = read_tree(URL, trees.objects, top)
        assert list(files) == ["b.md", "docs/a.adoc", "docs/run.sh", "z.md"]
        assert set(files.values()) == {BLOB_ID}

    def test_a_tree_that_did_not_come_fails(self) -> None:
        trees = Trees()
        top = trees.add((FOLDER, "docs", BLOB_ID))
        with pytest.raises(FileSourceError, match=f"sent no tree {BLOB_ID}"):
            read_tree(URL, trees.objects, top)

    def test_a_file_in_place_of_a_tree_fails(self) -> None:
        with pytest.raises(FileSourceError, match=f"sent no tree {BLOB_ID}"):
            read_tree(URL, {BLOB_ID: GitObject(BLOB, b"")}, BLOB_ID)


class TestATreePastALimit:
    """A server decided how deep and how wide the walk of a tree goes.

    A deep tree stopped the refresh with a RecursionError. Folders can
    share one tree, so the size of a pack does not bound the files. A
    tree past a limit fails, and never gives a short listing.
    """

    def test_a_tree_deeper_than_the_stack_is_listed(self) -> None:
        trees = Trees()
        top = trees.nested(limits.TREE_DEPTH)
        assert len(read_tree(URL, trees.objects, top)) == 1

    def test_a_tree_past_the_depth_fails(self) -> None:
        trees = Trees()
        top = trees.nested(limits.TREE_DEPTH + 1)
        with pytest.raises(limits.TooLarge) as caught:
            read_tree(URL, trees.objects, top)
        assert str(caught.value) == (
            f"{URL} sent a tree of more than 2048 folders one inside another, the "
            f"most that ish lists"
        )

    def test_folders_that_share_a_tree_stop_at_the_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(limits, "TREE_ENTRIES", 1000)
        trees = Trees()
        tree = trees.add((FILE, "a.md", BLOB_ID))
        for _ in range(60):
            tree = trees.add((FOLDER, "x", tree), (FOLDER, "y", tree))
        with pytest.raises(limits.TooLarge, match="a tree of more than 1000 entries"):
            read_tree(URL, trees.objects, tree)

    def test_a_tree_at_the_limit_of_entries_is_listed(self, monkeypatch) -> None:
        trees = Trees()
        top = trees.add(*((FILE, f"{n}.md", BLOB_ID) for n in range(10)))
        monkeypatch.setattr(limits, "TREE_ENTRIES", 10)
        assert len(read_tree(URL, trees.objects, top)) == 10
        monkeypatch.setattr(limits, "TREE_ENTRIES", 9)
        with pytest.raises(limits.TooLarge):
            read_tree(URL, trees.objects, top)

    def test_long_paths_stop_at_the_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(limits, "PATH_CHARACTERS", 100)
        trees = Trees()
        top = trees.add((FILE, "a" * 60, BLOB_ID), (FILE, "b" * 60, BLOB_ID))
        with pytest.raises(limits.TooLarge, match="hold more than 100 characters"):
            read_tree(URL, trees.objects, top)

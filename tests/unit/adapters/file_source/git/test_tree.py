"""Test the reader of the trees of a commit."""

import contextlib
import sys
import tracemalloc

import pytest

from ish.adapters.file_source._requests import TooLarge
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git._pack import BLOB, TREE, GitObject, object_id
from ish.adapters.file_source.git._tree import read_tree
from ish.adapters.file_source.git.source import stamp_of
from ish.application.ports.file_source import FileSourceError
from tests.unit.adapters.file_source.mutations import mutations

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
            f"{mode} {name}".encode("utf-8", "surrogateescape")
            + b"\0"
            + bytes.fromhex(oid)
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

    @pytest.mark.parametrize("mode", ["100664", "100600", "100640"])
    def test_a_file_with_another_mode_is_listed(self, mode) -> None:
        """A file whose mode git does not write was left out, with no error."""
        trees = Trees()
        top = trees.add((mode, "a.md", BLOB_ID), ("040000", "docs", trees.add()))
        assert read_tree(URL, trees.objects, top) == {"a.md": BLOB_ID}

    def test_a_name_that_is_not_utf_8_is_written_with_escapes(self) -> None:
        """The index holds text alone, so a raw byte of a name stopped the refresh."""
        trees = Trees()
        top = trees.add((FILE, "caf\udce9.md", BLOB_ID))
        (name,) = read_tree(URL, trees.objects, top)
        assert name == "caf\\xe9.md"
        assert name.encode()


class TestADamagedTree:
    """A tree could name a path out of its folder, or one path twice.

    A listing left an entry of an unknown mode out, and a file that a
    listing leaves out is pruned. Each of these trees fails.
    """

    @pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/etc"])
    @pytest.mark.parametrize("mode", [FILE, FOLDER])
    def test_a_name_that_leaves_its_folder_fails(self, mode, name) -> None:
        trees = Trees()
        top = trees.add((mode, name, trees.add()))
        with pytest.raises(FileSourceError) as caught:
            read_tree(URL, trees.objects, top)
        assert str(caught.value) == f"{URL} sent a damaged tree {top}"

    @pytest.mark.parametrize(
        "mode", ["", "0", "644", "100000644", "10064x", "+10064", "020000", "170000"]
    )
    def test_a_mode_of_no_kind_fails(self, mode) -> None:
        trees = Trees()
        top = trees.add((mode, "a.md", BLOB_ID))
        with pytest.raises(FileSourceError, match=f"sent a damaged tree {top}"):
            read_tree(URL, trees.objects, top)

    def test_a_path_named_twice_fails(self) -> None:
        trees = Trees()
        first = trees.add((FILE, "a\x1b.md", BLOB_ID))
        second = trees.add((FILE, "a\x1b.md", "cd" * 20))
        top = trees.add((FOLDER, "docs", first), (FOLDER, "docs", second))
        with pytest.raises(FileSourceError) as caught:
            read_tree(URL, trees.objects, top)
        assert str(caught.value) == (
            f"{URL} sent a tree that names docs/a\N{REPLACEMENT CHARACTER}.md twice"
        )


class TestAMutatedTree:
    """Verify a damaged tree raises no error of another kind."""

    def test_a_mutated_tree(self) -> None:
        trees = Trees()
        docs = trees.add((FILE, "a.adoc", BLOB_ID))
        top = trees.add((FILE, "b.md", BLOB_ID), (FOLDER, "docs", docs))
        whole = trees.objects[top].data
        for data in mutations(whole, 3000):
            trees.objects[top] = GitObject(TREE, data)
            with contextlib.suppress(FileSourceError):
                for name in read_tree(URL, trees.objects, top):
                    assert name.encode()
                    assert ".." not in name.split("/")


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
        with pytest.raises(TooLarge) as caught:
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
        with pytest.raises(TooLarge, match="a tree of more than 1000 entries"):
            read_tree(URL, trees.objects, tree)

    def test_a_tree_at_the_limit_of_entries_is_listed(self, monkeypatch) -> None:
        trees = Trees()
        top = trees.add(*((FILE, f"{n}.md", BLOB_ID) for n in range(10)))
        monkeypatch.setattr(limits, "TREE_ENTRIES", 10)
        assert len(read_tree(URL, trees.objects, top)) == 10
        monkeypatch.setattr(limits, "TREE_ENTRIES", 9)
        with pytest.raises(TooLarge):
            read_tree(URL, trees.objects, top)

    def test_long_paths_stop_at_the_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(limits, "PATH_BYTES", 2**20)
        trees = Trees()
        name = "a" * 2**19
        top = trees.add((FILE, name, BLOB_ID), (FILE, f"b{name}", BLOB_ID))
        with pytest.raises(TooLarge, match="whose paths take more than 1 MB"):
            read_tree(URL, trees.objects, top)

    def test_a_path_counts_as_the_bytes_it_takes(self, monkeypatch) -> None:
        """A count of characters gave such a listing four times the memory."""
        monkeypatch.setattr(limits, "PATH_BYTES", 2**20)
        trees = Trees()
        plain = trees.add((FILE, "a" * 2**19, BLOB_ID))
        assert len(read_tree(URL, trees.objects, plain)) == 1
        wide = trees.add((FILE, "\U0001f600" + "a" * 2**19, BLOB_ID))
        with pytest.raises(TooLarge, match="whose paths take more than 1 MB"):
            read_tree(URL, trees.objects, wide)

    def test_a_small_answer_makes_no_listing_of_a_gigabyte(self) -> None:
        """One folder that a tree names many times made a listing of gigabytes.

        A listing keeps each path once, and an id and a stamp for it.
        ``TREE_ENTRIES`` bounds what they take beside the path.
        """
        beside_the_path = 300
        most = limits.TREE_ENTRIES * beside_the_path + limits.PATH_BYTES
        assert most < 2**30
        trees = Trees()
        shared = trees.add(*((FILE, f"{n:04}.md", BLOB_ID) for n in range(2000)))
        top = trees.add(*((FOLDER, f"{n:04}", shared) for n in range(10)))
        tracemalloc.start()
        try:
            files = read_tree(URL, trees.objects, top)
            stamps = {path: stamp_of(oid) for path, oid in files.items()}
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert len(stamps) == 20_000
        size = sys.getsizeof("0000/0000.md")
        assert peak < 20_000 * (beside_the_path + size)

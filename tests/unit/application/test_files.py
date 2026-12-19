"""Test that a file is read from the disk, or from the source that holds it."""

from pathlib import Path

import pytest

from ish.application.files import Files, Readable, readable
from ish.application.ports.file_source import FileSource
from ish.domain.stamp import FileStamp
from tests.unit.application.fake_source import FakeSource

ROOT = Path("/data/ish/sources/specs")


@pytest.fixture()
def source() -> FakeSource:
    return FakeSource({"docs/a.adoc": b"= A\n", "b.md": b"# B\n"})


@pytest.fixture()
def files(source: FakeSource) -> Files:
    return Files({ROOT: source})


class TestTheDisk:
    """Verify a path under no source is read from the disk."""

    def test_a_file_is_read_and_stamped_from_the_disk(self, tmp_path: Path) -> None:
        path = tmp_path / "a.py"
        path.write_bytes(b"x = 1\n")
        files = Files()
        info = path.stat()
        assert files.read_bytes(path) == b"x = 1\n"
        assert files.stamp(path) == FileStamp(info.st_mtime_ns, info.st_size)
        assert files.version(path) == files.stamp(path)
        assert files.mount_of(path) is None
        assert files.roots == ()

    def test_a_missing_file_is_gone(self, tmp_path: Path) -> None:
        assert not Files().exists(tmp_path / "gone.py")
        with pytest.raises(FileNotFoundError):
            Files().read_bytes(tmp_path / "gone.py")

    def test_a_file_that_cannot_be_stamped_is_kept(self, monkeypatch, tmp_path) -> None:
        def refusing(self, **_kwargs):
            raise PermissionError("denied")

        monkeypatch.setattr(Path, "stat", refusing)
        assert Files().exists(tmp_path / "locked.py")


class TestASource:
    """Verify a path under the root of a source is read from the source."""

    def test_the_fake_satisfies_the_port(self, source: FakeSource) -> None:
        assert isinstance(source, FileSource)

    def test_a_file_is_read_from_the_source(self, files, source) -> None:
        assert files.read_bytes(ROOT / "docs/a.adoc") == b"= A\n"
        assert source.reads == ["docs/a.adoc"]
        assert files.mount_of(ROOT / "docs/a.adoc") == ROOT
        assert files.mount_of(ROOT) == ROOT
        assert files.roots == (ROOT,)
        assert files.url_of(ROOT) == source.url

    def test_the_root_itself_is_not_a_file(self, files) -> None:
        with pytest.raises(IsADirectoryError):
            files.read_bytes(ROOT)

    def test_the_listing_names_each_file_by_its_full_path(self, files) -> None:
        assert set(files.listing(ROOT)) == {ROOT / "docs/a.adoc", ROOT / "b.md"}

    def test_a_stamp_lists_the_source_once(self, files, source) -> None:
        assert files.stamp(ROOT / "b.md") == FileStamp(1, 4)
        assert files.stamp(ROOT / "docs/a.adoc") == FileStamp(1, 4)
        assert source.listed == 1

    def test_a_version_costs_no_listing(self, files, source) -> None:
        assert files.version(ROOT / "b.md") is None
        assert source.listed == 0
        files.listing(ROOT)
        assert files.version(ROOT / "b.md") == FileStamp(1, 4)

    def test_a_file_the_listing_lacks_is_gone(self, files) -> None:
        with pytest.raises(FileNotFoundError, match="is not in the source"):
            files.stamp(ROOT / "gone.md")
        assert not files.exists(ROOT / "gone.md")
        assert files.exists(ROOT / "b.md")

    def test_a_source_that_is_down_keeps_its_files(self, files, source) -> None:
        source.down = True
        assert files.exists(ROOT / "b.md")

    def test_each_source_hears_of_its_own_files(self, source) -> None:
        other = FakeSource()
        files = Files({ROOT: source, Path("/data/other"): other})
        files.prepare([ROOT / "b.md", Path("/home/a.py"), ROOT, ROOT / "docs/a.adoc"])
        assert source.prepared == [["b.md", "docs/a.adoc"]]
        assert other.prepared == []

    def test_each_source_gets_its_own_files_before_a_question_reads(
        self, source
    ) -> None:
        other = FakeSource()
        files = Files({ROOT: source, Path("/data/other"): other})
        files.prefetch([ROOT / "b.md", Path("/home/a.py"), ROOT / "docs/a.adoc"])
        assert source.prefetched == [["b.md", "docs/a.adoc"]]
        assert source.prefetch_stamps == [{}]
        assert other.prefetched == []
        assert source.reads == []

    def test_a_source_made_from_the_recipe_takes_a_prefetch(self) -> None:
        class Plain(FakeSource):
            def prefetch(self, paths) -> None:
                self.prefetched.append(list(paths))

        plain = Plain()
        Files({ROOT: plain}).prefetch([ROOT / "b.md"])
        assert plain.prefetched == [["b.md"]]


class TestNames:
    """Verify a path of a source reads as the name of its tree, and back."""

    def test_a_path_of_a_source_starts_with_the_name_of_its_tree(self, files) -> None:
        assert files.name_of(ROOT / "docs/a.adoc") == "specs/docs/a.adoc"
        assert files.name_of(ROOT) == "specs"

    def test_a_path_on_the_disk_has_no_name(self, files) -> None:
        assert files.name_of(Path("/home/a.py")) is None

    def test_a_name_gives_the_path_back(self, files) -> None:
        assert files.locate(Path("specs/docs")) == ROOT / "docs"
        assert files.locate(Path("specs")) == ROOT

    def test_a_path_under_a_root_stays_as_it_is(self, files) -> None:
        assert files.locate(ROOT / "docs") == ROOT / "docs"

    @pytest.mark.parametrize("named", ["other/docs", "/specs/docs", ""])
    def test_a_name_of_no_tree_gives_none(self, files, named) -> None:
        assert files.locate(Path(named)) is None


class TestFolders:
    """Verify a tree name with a folder, and a folder that holds several trees."""

    BASE = Path("/data/ish/trees")

    @pytest.fixture()
    def files(self, source: FakeSource) -> Files:
        mounts = {
            self.BASE / "hwe/fw": source,
            self.BASE / "hwe/specs": FakeSource({"a.md": b"# A\n"}),
            self.BASE / "sys": FakeSource({"b.md": b"# B\n"}),
        }
        return Files(mounts, base=self.BASE)

    def test_a_name_holds_the_folder(self, files) -> None:
        assert files.name_of(self.BASE / "hwe/fw/docs/a.adoc") == "hwe/fw/docs/a.adoc"
        assert files.name_of(self.BASE / "sys/b.md") == "sys/b.md"

    def test_a_name_with_a_folder_gives_the_path_back(self, files) -> None:
        assert files.locate(Path("hwe/fw/docs")) == self.BASE / "hwe/fw/docs"

    @pytest.mark.parametrize("named", ["hwe", "hwe/"])
    def test_a_folder_is_a_place_on_a_server(self, files, named) -> None:
        folder = files.locate(Path(named))
        assert folder == self.BASE / "hwe"
        assert files.virtual(folder)
        assert files.mount_of(folder) is None

    @pytest.mark.parametrize(
        "path", ["/data/ish", "/data", "/", "/data/ish/trees/swe", "/home/a.py"]
    )
    def test_a_path_above_the_base_or_beside_the_trees_is_not(self, files, path):
        assert not files.virtual(Path(path))

    def test_the_base_holds_every_tree(self, files) -> None:
        assert files.virtual(self.BASE)

    def test_a_folder_of_no_tree_gives_none(self, files) -> None:
        assert files.locate(Path("swe")) is None
        assert files.locate(Path("/data/ish/trees/swe")) is None

    def test_find_reads_the_disk_first(self, files, tmp_path) -> None:
        """A directory of the name of a source is the directory, not the source."""
        (tmp_path / "hwe").mkdir()
        assert files.find(tmp_path / "hwe") == tmp_path / "hwe"
        assert files.find(Path("hwe/fw")) == self.BASE / "hwe/fw"
        assert files.find(Path("swe")) is None

    def test_with_no_source_nothing_is_on_a_server(self) -> None:
        assert not Files().virtual(Path("hwe"))
        assert Files().locate(Path("hwe")) is None


class TestPlaces:
    """Verify a directory on the disk with a name, beside sources on a server."""

    BASE = Path("/data/ish/trees")
    OUTER = Path("/srv/hw")
    INNER = Path("/srv/hw/fw")

    @pytest.fixture()
    def files(self, source: FakeSource) -> Files:
        places = {self.OUTER: "hwe/hw", self.INNER: "sys/fw"}
        return Files({self.BASE / "hwe/specs": source}, base=self.BASE, places=places)

    def test_a_file_of_a_place_reads_by_its_name(self, files) -> None:
        assert files.name_of(self.OUTER / "a.c") == "hwe/hw/a.c"
        assert files.mount_of(self.OUTER / "a.c") is None

    def test_the_inner_place_gives_the_name(self, files) -> None:
        assert files.name_of(self.INNER / "main.c") == "sys/fw/main.c"

    def test_a_path_in_no_place_has_no_name(self, files) -> None:
        assert files.name_of(Path("/srv/other/a.c")) is None

    def test_a_name_gives_the_directory_back(self, files) -> None:
        assert files.locate(Path("hwe/hw/src")) == self.OUTER / "src"
        assert files.locate(Path("sys/fw")) == self.INNER

    def test_a_folder_holds_both_kinds(self, files) -> None:
        folder = files.locate(Path("hwe"))
        assert folder == self.BASE / "hwe"
        assert files.virtual(folder)
        assert sorted(files.held_by(folder)) == [self.BASE / "hwe/specs", self.OUTER]

    def test_a_folder_of_places_alone_is_a_folder(self, files) -> None:
        folder = files.locate(Path("sys"))
        assert folder == self.BASE / "sys"
        assert files.held_by(folder) == [self.INNER]

    def test_a_place_is_no_virtual_path(self, files) -> None:
        assert not files.virtual(self.OUTER)

    def test_every_root_with_a_name_is_listed(self, files) -> None:
        assert files.places == (self.OUTER, self.INNER)
        assert set(files.named) == {self.BASE / "hwe/specs", self.OUTER, self.INNER}


class TestLabels:
    """Verify the labels of a path come from every root that holds it."""

    def test_nested_places_stack_their_labels(self) -> None:
        files = Files(
            places={Path("/srv/hw"): "hw", Path("/srv/hw/fw"): "fw"},
            labels={Path("/srv/hw"): ("hwe",), Path("/srv/hw/fw"): ("specs",)},
        )
        assert files.labels_of(Path("/srv/hw/fw/a.c")) == {"hwe", "specs"}
        assert files.labels_of(Path("/srv/hw/b.c")) == {"hwe"}
        assert files.labels_of(Path("/home/c.c")) == frozenset()


class TestAReadAtTheIndexedVersion:
    """Verify Files for a search read a file of a source as the index holds it.

    A commit lands on the server before the next refresh. Read at the
    newest version, the lines of a chunk point into another text.
    """

    def _indexed(self, source: FakeSource, held: dict[Path, FileStamp]) -> Files:
        return Files({ROOT: source}, held.get)

    def test_a_read_gets_the_version_the_index_holds(self, source) -> None:
        held = {ROOT / "docs/a.adoc": FileStamp(1, 4)}
        source.put("docs/a.adoc", b"= A, again\n")
        indexed = self._indexed(source, held)
        assert indexed.read_bytes(ROOT / "docs/a.adoc") == b"= A\n"
        assert indexed.version(ROOT / "docs/a.adoc") == FileStamp(1, 4)
        assert source.listed == 0

    def test_a_file_the_index_lacks_reads_the_newest(self, source) -> None:
        source.put("docs/a.adoc", b"= A, again\n")
        indexed = self._indexed(source, {})
        assert indexed.read_bytes(ROOT / "docs/a.adoc") == b"= A, again\n"
        assert indexed.version(ROOT / "docs/a.adoc") is None

    def test_a_version_the_server_lost_reads_the_newest_with_a_warning(
        self, source, caplog
    ) -> None:
        held = {ROOT / "docs/a.adoc": FileStamp(1, 4)}
        source.put("docs/a.adoc", b"= A, again\n")
        source.forget()
        indexed = self._indexed(source, held)
        assert indexed.read_bytes(ROOT / "docs/a.adoc") == b"= A, again\n"
        assert "Cannot read specs/docs/a.adoc as the index holds it" in caplog.text

    def test_a_prefetch_asks_for_the_versions_the_index_holds(self, source) -> None:
        held = {ROOT / "docs/a.adoc": FileStamp(1, 4)}
        self._indexed(source, held).prefetch([ROOT / "docs/a.adoc", ROOT / "b.md"])
        assert source.prefetched == [["docs/a.adoc", "b.md"]]
        assert source.prefetch_stamps == [{"docs/a.adoc": FileStamp(1, 4)}]

    def test_a_file_on_the_disk_reads_as_it_is(self, source, tmp_path) -> None:
        on_disk = tmp_path / "a.txt"
        on_disk.write_bytes(b"disk")
        indexed = self._indexed(source, {on_disk: FileStamp(1, 1)})
        assert indexed.read_bytes(on_disk) == b"disk"


class TestAKeptSourceOutsideTheTreeIsNotRead:
    """A kept chat is a file anyone may write. Its paths named any file.

    A chat that named /etc/passwd, or a path with ``..`` out of the tree,
    showed that file in the window, with an Open button.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "tree" / "docs").mkdir(parents=True)
        (tmp_path / "outside").mkdir()
        (tmp_path / "outside" / "secret.md").write_text("the secret\n")
        return tmp_path / "tree"

    def test_a_path_of_the_tree_is_read(self, tree: Path) -> None:
        path = tree / "docs" / "a.md"
        assert readable(path, trees=[tree], sources=[]) == Readable(path, True)

    def test_a_path_with_dots_out_of_the_tree(self, tree: Path) -> None:
        found = readable(
            tree / ".." / "outside" / "secret.md", trees=[tree], sources=[]
        )
        assert found == Readable(tree.parent / "outside" / "secret.md", False)

    def test_dots_that_stay_in_the_tree_are_taken_out(self, tree: Path) -> None:
        found = readable(tree / "docs" / ".." / "a.md", trees=[tree], sources=[])
        assert found == Readable(tree / "a.md", True)

    def test_an_absolute_path_out_of_the_tree(self, tree: Path) -> None:
        for path in (tree.parent / "outside" / "secret.md", Path("/etc/hostname")):
            assert readable(path, trees=[tree], sources=[]) == Readable(path, False)

    def test_a_link_that_points_out_of_the_tree(self, tree: Path) -> None:
        link = tree / "linked.md"
        link.symlink_to(tree.parent / "outside" / "secret.md")
        assert readable(link, trees=[tree], sources=[]) == Readable(link, False)

    def test_a_tree_of_an_index_a_search_reads_is_read(self, tree: Path) -> None:
        """A search reads the index of a tree beside it, so its sources read."""
        secret = tree.parent / "outside" / "secret.md"
        found = readable(secret, trees=[tree, tree.parent / "outside"], sources=[])
        assert found == Readable(secret, True)

    def test_a_path_of_a_source_is_read_from_its_server(self, tree: Path) -> None:
        root = tree / "specs"
        path = root / "docs" / "a.adoc"
        found = readable(path, trees=[], sources=[root])
        assert found == Readable(path, True, mounted=True)
        assert readable(root, trees=[], sources=[root]).mounted

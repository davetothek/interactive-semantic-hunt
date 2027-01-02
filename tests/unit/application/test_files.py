"""Test that a file is read from the disk, or from the source that holds it."""

import contextlib
import io
import os
import time
from itertools import product
from pathlib import Path

import pytest

from ish.application import beneath
from ish.application import files as files_module
from ish.application.files import (
    RECENT_NS,
    Confined,
    Files,
    FileTooLarge,
    Holders,
    LabelsGiven,
    Readable,
    Served,
    Within,
    find_served,
    held_file,
    includes_within,
    read_all,
    readable,
    served,
)
from ish.application.ports.file_source import FileSource
from ish.domain.address import WORDS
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


class TestHolders:
    """A grep built each directory above each file, for each tree of a search."""

    ROOTS = (Path("/srv/plant/gen"), Path("/srv/plant"), Path("/"), Path("/other"))

    @pytest.mark.parametrize(
        ("path", "holder"),
        [
            ("/srv/plant/gen/map.inc", "/srv/plant/gen"),
            ("/srv/plant/gen", "/srv/plant/gen"),
            ("/srv/plant/general.c", "/srv/plant"),
            ("/srv/plants/a.c", "/"),
            ("/", "/"),
            # The first one counts, and not the nearest one.
            ("/other/a.c", "/"),
        ],
    )
    def test_the_first_one_that_holds_a_path(self, path: str, holder: str) -> None:
        assert Holders(self.ROOTS).of(Path(path)) == Path(holder)

    def test_none_holds_a_path_outside(self) -> None:
        holders = Holders(self.ROOTS[:2])
        assert holders.of(Path("/srv/plan/a.c")) is None
        assert holders.of(Path("/srv")) is None
        assert Holders(()).of(Path("/srv")) is None

    def test_it_agrees_with_the_directories_above_a_path(self) -> None:
        names = ["a", "ab", "a b", "b", "é"]
        paths = [Path("/", *parts) for parts in product(names, repeat=3)]
        for root in {above for path in paths for above in (path, *path.parents)}:
            held = Holders([root])
            for path in paths:
                above = path == root or root in path.parents
                assert (held.of(path) == root) is above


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


class TestAFileThatIsTooLarge:
    """Verify a file past the bound is refused, and its bytes stay unread."""

    @pytest.fixture(autouse=True)
    def _small(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("ish.application.files.MAX_FILE_BYTES", 100)
        monkeypatch.setattr("ish.application.files.HEAD_BYTES", 4)

    def test_a_file_at_the_bound_is_read(self, tmp_path: Path) -> None:
        (tmp_path / "a.json").write_bytes(b"x" * 100)
        assert Files().read_bytes(tmp_path / "a.json") == b"x" * 100

    def test_a_larger_one_gives_its_size_and_its_head(self, tmp_path: Path) -> None:
        target = tmp_path / "a.json"
        target.write_bytes(b"head" + b"x" * 1_000)
        with pytest.raises(FileTooLarge, match="holds 1,004 bytes.*at most 100") as at:
            Files().read_bytes(target)
        assert at.value.head == b"head"

    def test_a_caller_can_ask_for_a_lower_bound(self, tmp_path: Path) -> None:
        target = tmp_path / "a.md"
        target.write_bytes(b"x" * 51)
        source = FakeSource({"a.md": b"x" * 51})
        files = Files({ROOT: source})
        files.listing(ROOT)
        for path, top in ((target, tmp_path), (ROOT / "a.md", ROOT)):
            with pytest.raises(FileTooLarge, match="holds 51 bytes.*at most 50"):
                files.read_stamped(path, top, 50)
        assert source.reads == []
        assert files.read_stamped(target, tmp_path, 51)[0] == b"x" * 51
        assert files.read_stamped(ROOT / "a.md", ROOT, 51)[0] == b"x" * 51

    def test_the_error_carries_the_stamp_for_an_index_run(self, tmp_path: Path) -> None:
        target = tmp_path / "a.json"
        target.write_bytes(b"x" * 101)
        with pytest.raises(FileTooLarge) as at:
            Files().read_stamped(target, tmp_path)
        assert at.value.stamp == Files().stamp(target)

    @pytest.mark.parametrize(("size", "read"), [(50, 50), (100, 100)])
    def test_a_file_that_grows_is_read_up_to_the_bound(
        self, tmp_path: Path, size: int, read: int
    ) -> None:
        with Grown(tmp_path, b"x" * size) as handle:
            assert len(read_all(handle)) == read

    def test_a_file_that_grows_past_the_bound_is_refused(self, tmp_path: Path) -> None:
        with Grown(tmp_path, b"x" * 1_000) as handle:
            with pytest.raises(FileTooLarge) as at:
                read_all(handle)
            assert handle.tell() == 101
        assert at.value.head == b"xxxx"

    def test_a_server_is_not_asked_for_a_large_file(self) -> None:
        source = FakeSource({"a.json": b"x" * 101})
        files = Files({ROOT: source})
        files.listing(ROOT)
        with pytest.raises(FileTooLarge, match="holds 101 bytes") as at:
            files.read_stamped(ROOT / "a.json", ROOT)
        assert source.reads == []
        assert at.value.stamp == files.stamp(ROOT / "a.json")

    def test_the_version_an_index_holds_is_judged_too(self) -> None:
        source = FakeSource({"a.json": b"x" * 101})
        stamp = source.listing()["a.json"]
        source.put("a.json", b"short")
        with pytest.raises(FileTooLarge):
            Files({ROOT: source}, indexed=lambda _: stamp).read_bytes(ROOT / "a.json")
        assert source.reads == []

    def test_a_file_whose_stamp_has_no_size_is_judged_once_read(self) -> None:
        # A stamp of git names a blob, and its size counts no bytes.
        source = FakeSource({"a.json": b"head" + b"x" * 101})
        stamp = FileStamp(1, 0, "blob")
        for indexed in (None, lambda _: stamp):
            files = Files({ROOT: source}, indexed=indexed)
            with pytest.raises(FileTooLarge, match="holds 105 bytes") as at:
                files.read_bytes(ROOT / "a.json")
            assert at.value.head == b"head"


class Grown(io.BytesIO):
    """An open file that holds *data* now, and was empty when it was opened."""

    def __init__(self, directory: Path, data: bytes) -> None:
        super().__init__(data)
        self._empty = (directory / "empty").open("wb")

    def fileno(self) -> int:
        return self._empty.fileno()

    def close(self) -> None:
        self._empty.close()
        super().close()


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


class TestAPathOutsideTheServedTreesIsNotServed:
    """A server over HTTP read any directory of its disk that a call named.

    A client gave a ``path`` out of the tree, built an index of it, and
    read the text of its chunks. ``served()`` allows the tree, each place
    of the ``sources`` option, and each tree on a server, and no other path.
    """

    @pytest.fixture()
    def disk(self, tmp_path: Path) -> Path:
        for name in ("tree/docs", "place/src", "outside", "data/trees/hwe/fw"):
            (tmp_path / name).mkdir(parents=True)
        (tmp_path / "outside" / "secret.md").write_text("the secret\n")
        return tmp_path.resolve()

    @pytest.fixture()
    def files(self, disk: Path, source: FakeSource) -> Files:
        base = disk / "data" / "trees"
        return Files(
            {base / "hwe/fw": source}, base=base, places={disk / "place": "hwe/pl"}
        )

    @pytest.mark.parametrize(
        "name", ["tree", "tree/docs", "tree/docs/a.md", "tree/docs/../docs"]
    )
    def test_a_path_in_the_tree_is_served(self, disk, files, name) -> None:
        path = disk / name
        assert served(path, trees=[disk / "tree"], files=files) == path.resolve()

    @pytest.mark.parametrize("name", ["place", "place/src", "place/src/x.c"])
    def test_a_path_in_a_place_is_served(self, disk, files, name) -> None:
        path = disk / name
        assert served(path, trees=[disk / "tree"], files=files) == path

    @pytest.mark.parametrize(
        "name", ["data/trees/hwe/fw", "data/trees/hwe/fw/docs", "data/trees/hwe"]
    )
    def test_a_tree_on_a_server_and_its_folder_are_served(
        self, disk, files, name
    ) -> None:
        path = disk / name
        assert served(path, trees=[disk / "tree"], files=files) == path

    @pytest.mark.parametrize(
        "name",
        [
            "outside",
            "outside/secret.md",
            "tree/../outside",
            "place/../outside",
            "data/trees/hwe/fw/../../../../outside",
            "data",
            "data/trees/sys",
            ".",
        ],
    )
    def test_a_path_out_of_the_served_trees_is_not(self, disk, files, name) -> None:
        assert served(disk / name, trees=[disk / "tree"], files=files) is None

    def test_a_system_path_is_not_served(self, disk, files) -> None:
        for path in (Path("/"), Path("/etc"), Path("/etc/hostname")):
            assert served(path, trees=[disk / "tree"], files=files) is None

    def test_a_link_in_the_tree_that_points_out_is_not_served(
        self, disk, files
    ) -> None:
        link = disk / "tree" / "linked"
        link.symlink_to(disk / "outside")
        assert served(link, trees=[disk / "tree"], files=files) is None
        assert served(link / "secret.md", trees=[disk / "tree"], files=files) is None

    def test_a_link_in_the_tree_that_stays_in_it_is_served(self, disk, files) -> None:
        link = disk / "tree" / "alias"
        link.symlink_to(disk / "tree" / "docs")
        found = served(link, trees=[disk / "tree"], files=files)
        assert found == disk / "tree" / "docs"

    def test_with_no_source_only_the_tree_is_served(self, disk) -> None:
        tree = disk / "tree"
        assert served(tree / "docs", trees=[tree], files=Files()) == tree / "docs"
        assert served(disk / "place", trees=[tree], files=Files()) is None

    @pytest.mark.parametrize("error", [OSError, ValueError, RuntimeError])
    def test_a_path_that_cannot_be_resolved_is_not_served(
        self, disk, files, monkeypatch, error
    ) -> None:
        def fails(self, strict=False):
            raise error("no resolve")

        monkeypatch.setattr(Path, "resolve", fails)
        assert served(disk / "tree", trees=[disk / "tree"], files=files) is None

    def test_a_nul_is_not_served(self, disk, files) -> None:
        assert (
            served(disk / "tree" / "a\0b", trees=[disk / "tree"], files=files) is None
        )


class TestAnIncludeReadsOnlyInsideTheTree:
    """An include gave a parser any file that the process could read."""

    @pytest.fixture()
    def disk(self, tmp_path: Path) -> Path:
        for name in ("tree/docs", "place", "outside", "data/trees/hwe/fw"):
            (tmp_path / name).mkdir(parents=True)
        for name in ("tree/docs/a.adoc", "place/p.adoc", "outside/o.adoc"):
            (tmp_path / name).write_text(f"{name}\n")
        tree = tmp_path / "tree"
        (tree / "out.adoc").symlink_to(tmp_path / "outside" / "o.adoc")
        (tree / "linked").symlink_to(tmp_path / "outside")
        (tree / "in.adoc").symlink_to(tree / "docs" / "a.adoc")
        return tmp_path.resolve()

    @pytest.fixture()
    def files(self, disk: Path, source: FakeSource) -> Files:
        base = disk / "data" / "trees"
        return Files(
            {base / "hwe/fw": source}, base=base, places={disk / "place": "hwe/pl"}
        )

    @pytest.fixture()
    def includes(self, disk: Path, files: Files) -> Confined:
        return Confined(files, includes_within([disk / "tree"], files))

    @pytest.mark.parametrize(
        ("name", "text"),
        [
            ("tree/docs/a.adoc", "tree/docs/a.adoc\n"),
            ("tree/docs/../docs/a.adoc", "tree/docs/a.adoc\n"),
            ("tree/in.adoc", "tree/docs/a.adoc\n"),
            ("place/p.adoc", "place/p.adoc\n"),
            ("data/trees/hwe/fw/docs/a.adoc", "= A\n"),
        ],
    )
    def test_a_file_of_the_tree_or_a_source_is_read(
        self, disk, files, includes, name, text
    ) -> None:
        real = (disk / name).resolve()
        files.stamp(real)
        assert includes.version(disk / name) == files.version(real)
        assert includes.version(disk / name) is not None
        assert includes.read_bytes(disk / name) == text.encode()
        assert includes.refused == set()

    @pytest.mark.parametrize(
        "name",
        [
            "outside/o.adoc",
            "outside/gone.adoc",
            "tree/../outside/o.adoc",
            "tree/out.adoc",
            "tree/linked/o.adoc",
            "place/../outside/o.adoc",
            "data/trees/hwe/fw/../../../../outside/o.adoc",
            "tree/docs/a\0b.adoc",
        ],
    )
    def test_any_other_file_is_refused_and_named_nowhere_in_the_error(
        self, disk, includes, name
    ) -> None:
        for read in (includes.version, includes.read_bytes):
            with pytest.raises(PermissionError) as refused:
                read(disk / name)
            assert str(disk) not in str(refused.value)
        # A run counts the file once.
        assert includes.refused == {disk / name}

    def test_the_file_that_was_judged_is_the_file_that_is_read(
        self, disk, files, monkeypatch
    ) -> None:
        """A link is followed once, by the judge."""
        read: list[Path] = []
        monkeypatch.setattr(files, "read_bytes", lambda path: read.append(path) or b"")
        includes = Confined(files, includes_within([disk / "tree"], files))
        includes.read_bytes(disk / "tree" / "in.adoc")
        assert read == [disk / "tree" / "docs" / "a.adoc"]

    def test_a_prefetch_asks_a_source_for_no_file_outside(
        self, disk, includes, source
    ) -> None:
        root = disk / "data/trees/hwe/fw"
        out = [root / "../../../../outside/o.adoc", disk / "outside" / "o.adoc"]
        includes.prefetch([root / "docs/a.adoc", *out])
        assert source.prefetched == [["docs/a.adoc"]]
        # A guess that nothing reads is no include that stays as written.
        assert includes.refused == set()

    def test_with_no_source_a_prefetch_judges_nothing(self, disk) -> None:
        def judge(path):
            raise AssertionError("a file on the disk needs no prefetch")

        Confined(Files(), judge).prefetch([disk / "tree" / "docs" / "a.adoc"])

    def test_a_name_with_a_line_end_is_not_two_places(self, disk) -> None:
        """A place that joins or splits has to read each such include again."""
        one, two = disk / "place", disk / "tree"
        both = Path(f"{one}\n{two}")
        files = Files()
        two_places = includes_within([one, two], files)
        assert includes_within([both], files).mark != two_places.mark

    def test_a_tree_of_one_file_reads_its_directory(self, disk) -> None:
        files = Files()
        one = disk / "tree" / "docs" / "a.adoc"
        within = includes_within([one], files)
        assert within.roots == {disk / "tree" / "docs"}
        assert within(disk / "outside" / "o.adoc") is None


class TestAReadForAReplyOpensTheFileThatItJudged:
    """A server judged a path, and a link that came later led its read out.

    The gate resolves each path once a call, and the text is read later.
    ``Files.guarded()`` judges the path again at each read, and opens
    the file that it judged.
    """

    # A copy of each file of the tree lies outside, longer and other text.
    NAMES = ("sub/a.md", "sub/place/p.md")
    PARTS = ("sub", "sub/a.md", "sub/place", "sub/place/p.md")

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        home = tmp_path.resolve()
        for name in self.NAMES:
            for top, text in ((home / "tree", "in\n"), (home / "outside", "outside\n")):
                (top / name).parent.mkdir(parents=True, exist_ok=True)
                (top / name).write_text(text)
        return home / "tree"

    @pytest.fixture()
    def files(self, tree: Path) -> Files:
        """Return the guarded files of a tree with a place inside it."""
        plain = Files(places={tree / "sub" / "place": "place"})
        return plain.guarded(Within([tree], plain))

    def test_a_read_starts_from_the_outermost_root(
        self, tree: Path, files: Files, monkeypatch
    ) -> None:
        """A link can replace the root of the place inside the tree."""
        tops: list[Path] = []
        real = files_module.open_beneath
        monkeypatch.setattr(
            files_module,
            "open_beneath",
            lambda top, path: tops.append(top) or real(top, path),
        )
        files.read_bytes(tree / "sub" / "place" / "p.md")
        assert tops == [tree]

    @staticmethod
    def swap(tree: Path, part: str) -> None:
        """Put a link out of *tree* where *part* was."""
        (tree / part).rename(tree.parent / "kept")
        target = tree.parent / "outside" / part
        (tree / part).symlink_to(target, target_is_directory=target.is_dir())

    @pytest.fixture()
    def judged_then(self, monkeypatch):
        """Return what runs a step once, right after a path is resolved."""

        def arm(step) -> None:
            real = files_module._real
            waiting = [step]

            def resolved(path: Path) -> Path | None:
                found = real(path)
                while waiting:
                    waiting.pop()()
                return found

            monkeypatch.setattr(files_module, "_real", resolved)

        return arm

    READS = (Files.read_bytes, Files.stamp, Files.version, Files.open)

    @pytest.mark.parametrize("name", NAMES)
    def test_a_file_of_the_tree_reads_as_it_is(self, tree, files, name) -> None:
        plain = Files()
        assert files.read_bytes(tree / name) == b"in\n"
        assert files.stamp(tree / name) == plain.stamp(tree / name)
        assert files.version(tree / name) == plain.stamp(tree / name)

    def test_a_link_that_stays_in_the_tree_is_followed(self, tree, files) -> None:
        (tree / "link.md").symlink_to(tree / "sub" / "a.md")
        (tree / "linked").symlink_to(tree / "sub")
        assert files.read_bytes(tree / "link.md") == b"in\n"
        assert files.read_bytes(tree / "linked" / "a.md") == b"in\n"

    @pytest.mark.parametrize("part", PARTS)
    @pytest.mark.parametrize("read", READS)
    def test_a_link_out_is_refused_and_named_nowhere(
        self, tree, files, read, part
    ) -> None:
        self.swap(tree, part)
        name = self.NAMES["place" in part]
        with pytest.raises(PermissionError) as refused:
            read(files, tree / name)
        assert str(tree.parent) not in str(refused.value)

    @pytest.mark.parametrize("part", PARTS)
    @pytest.mark.parametrize("read", READS)
    def test_a_link_that_comes_after_the_judge_is_not_followed(
        self, tree, files, judged_then, read, part
    ) -> None:
        judged_then(lambda: self.swap(tree, part))
        name = self.NAMES["place" in part]
        with pytest.raises(OSError):
            read(files, tree / name)
        assert (tree / name).read_text() == "outside\n"

    @pytest.mark.parametrize("part", PARTS)
    def test_windows_does_not_follow_a_link_that_comes_after_the_judge(
        self, tree, files, judged_then, part, monkeypatch
    ) -> None:
        """Windows has another open. CI runs this test there, by its name."""
        monkeypatch.setattr(beneath, "_STEPS", False)
        judged_then(lambda: self.swap(tree, part))
        name = self.NAMES["place" in part]
        with pytest.raises(OSError):
            files.read_bytes(tree / name)

    @pytest.mark.parametrize("part", PARTS)
    def test_an_include_that_becomes_a_link_is_not_followed(
        self, tree, files, judged_then, part
    ) -> None:
        """An include is judged first, and its file is read after that."""
        includes = Confined(files, includes_within([tree], files))
        judged_then(lambda: self.swap(tree, part))
        name = self.NAMES["place" in part]
        with pytest.raises(OSError):
            includes.read_bytes(tree / name)
        assert (tree / name).read_text() == "outside\n"

    @pytest.mark.parametrize("name", ["gone.md", "sub"])
    def test_a_file_that_is_not_there_gives_an_error(self, tree, files, name) -> None:
        for read in self.READS:
            with pytest.raises(OSError):
                read(files, tree / name)

    def test_a_path_with_no_resolve_is_refused(self, tree, files) -> None:
        for read in self.READS:
            with pytest.raises(PermissionError):
                read(files, tree / "a\0b.md")

    def test_files_with_no_guard_follow_each_link(self, tree) -> None:
        """A link out of the tree of a local user is that user's own."""
        self.swap(tree, "sub")
        plain = Files()
        plain.guarded(Within([tree], plain))
        assert plain.read_bytes(tree / "sub" / "a.md") == b"outside\n"
        assert plain.stamp(tree / "sub" / "a.md").size == len("outside\n")

    def test_the_guarded_files_share_each_source(self, tree, source) -> None:
        plain = Files({ROOT: source})
        guarded = plain.guarded(Within([tree], plain))
        plain.listing(ROOT)
        assert guarded.stamp(ROOT / "b.md") == plain.stamp(ROOT / "b.md")
        assert guarded.read_bytes(ROOT / "b.md") == b"# B\n"
        # One listing served both.
        assert source.listed == 1


class TestAFoundPathCostsTheSameWorkServedOrNot:
    """A refused path that exists took more work than one that does not.

    ``Files.find()`` asks the disk first. A server over HTTP then asked
    ``served()`` only of a path that exists, so the time of a refusal
    told a client whether the path existed. ``find_served()`` asks
    ``served()`` first, and the disk only for a served path.
    """

    @pytest.fixture()
    def disk(self, tmp_path: Path) -> Path:
        for name in ("tree/docs", "place/src", "outside/deep"):
            (tmp_path / name).mkdir(parents=True)
        return tmp_path.resolve()

    @pytest.fixture()
    def files(self, disk: Path) -> Files:
        return Files(base=disk / "data" / "trees", places={disk / "place": "pl"})

    @pytest.fixture()
    def asked(self, monkeypatch) -> list[Path]:
        """Record each path whose existence the disk is asked about."""
        found: list[Path] = []
        exists = Path.exists

        def recorded(self, *, follow_symlinks=True):
            found.append(self)
            return exists(self, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(Path, "exists", recorded)
        return found

    def test_a_refused_path_is_never_asked_about(self, disk, files, asked) -> None:
        for name in ("outside/deep", "outside/nowhere", "tree/../outside"):
            assert find_served(disk / name, trees=[disk / "tree"], files=files) is None
        assert asked == []

    def test_a_served_path_on_the_disk_is_found_resolved(
        self, disk, files, asked
    ) -> None:
        found = find_served(disk / "tree/docs/..", trees=[disk / "tree"], files=files)
        assert found == disk / "tree"
        assert asked == [disk / "tree"]

    def test_a_served_path_that_is_not_there_is_none(self, disk, files) -> None:
        missing = disk / "tree" / "nowhere"
        assert find_served(missing, trees=[disk / "tree"], files=files) is None

    def test_a_place_is_found_by_its_name(self, disk, files, monkeypatch) -> None:
        monkeypatch.chdir(disk / "tree")
        found = find_served(Path("pl/src"), trees=[disk / "tree"], files=files)
        assert found == disk / "place" / "src"


class TestTheGateOfAServerOverHttp:
    """``Served`` gives the answer of ``served()``, and reads the disk little.

    A resolve of each path of each chunk in each call cost about 85 us a
    file: 261 ms against 10 ms on stdio for a search over 3,000 files.
    The gate now decides a path from its parts, reads each directory once
    a call, and keeps the links of a directory while its stamp stays.
    """

    OLD = 1_000_000_000  # An mtime far in the past, in ns.

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "tree" / "sub").mkdir(parents=True)
        (tmp_path / "tree" / "a.md").write_text("a\n")
        (tmp_path / "tree" / "sub" / "b.md").write_text("b\n")
        (tmp_path / "outside" / "sub").mkdir(parents=True)
        (tmp_path / "outside" / "secret.md").write_text("the secret\n")
        return tmp_path.resolve() / "tree"

    @pytest.fixture()
    def reads(self, monkeypatch) -> list[Path]:
        """Record each directory whose links the gate reads."""
        from ish.application import files as module

        found: list[Path] = []
        read = module._links_in

        def recorded(directory: Path):
            found.append(directory)
            return read(directory)

        monkeypatch.setattr(module, "_links_in", recorded)
        return found

    def settle(self, *directories: Path) -> None:
        """Give each of *directories* an mtime long ago.

        A change then gives each a new mtime, whatever the tick of the
        clock of the file system.
        """
        for directory in directories:
            os.utime(directory, ns=(self.OLD, self.OLD))

    @staticmethod
    def later() -> int:
        """Return a time long after each ctime of the test, for a gate to read."""
        return time.time_ns() + 10 * RECENT_NS

    @staticmethod
    def tick(directory: Path) -> None:
        """Wait until the clock of the file system passes the ctime of *directory*.

        The file system stamps a change with a coarse clock. A change in
        the same tick can keep the ctime, and the gate then reads it
        again for ``RECENT_NS``. The wait is for the next tick, not for a
        span of time.
        """
        before = os.lstat(directory).st_ctime_ns
        probe = directory.parent / "tick"
        probe.touch()
        while os.lstat(probe).st_ctime_ns <= before:
            os.chmod(probe, 0o644)
        probe.unlink()

    def test_a_path_in_the_tree_passes_and_a_link_out_does_not(self, tree) -> None:
        gate = Served([tree], Files())
        (tree / "linked.md").symlink_to(tree.parent / "outside" / "secret.md")
        assert gate(tree / "a.md")
        assert gate(tree / "sub" / "b.md")
        assert gate(tree)
        assert not gate(tree / "linked.md")
        assert not gate(tree.parent / "outside" / "secret.md")

    def test_a_link_that_stays_in_the_tree_passes(self, tree) -> None:
        (tree / "alias.md").symlink_to(tree / "a.md")
        assert Served([tree], Files())(tree / "alias.md")

    def test_a_path_through_a_link_into_the_tree_passes(self, tree) -> None:
        (tree.parent / "outside" / "back").symlink_to(tree)
        gate = Served([tree], Files())
        assert gate(tree.parent / "outside" / "back" / "a.md")

    @pytest.mark.parametrize(
        "name", ["sub/../../outside/secret.md", "../outside/secret.md"]
    )
    def test_dots_out_of_the_tree_do_not_pass(self, tree, name) -> None:
        assert not Served([tree], Files())(tree / name)

    def test_dots_that_stay_in_the_tree_pass(self, tree) -> None:
        assert Served([tree], Files())(tree / "sub" / ".." / "a.md")

    def test_a_path_with_no_resolve_does_not_pass(self, tree) -> None:
        assert not Served([tree], Files())(tree / "a\0b" / "c.md")

    def test_a_steady_directory_is_read_once(self, tree, reads) -> None:
        self.settle(tree, tree / "sub")
        gate = Served([tree], Files(), clock=self.later)
        assert gate(tree / "a.md") and gate(tree / "sub" / "b.md")
        gate.forget()
        assert gate(tree / "a.md") and gate(tree / "sub" / "b.md")
        assert reads == [tree, tree / "sub"]

    def test_a_file_made_a_link_is_judged_in_the_next_call(self, tree, reads) -> None:
        self.settle(tree, tree / "sub")
        gate = Served([tree], Files(), clock=self.later)
        assert gate(tree / "a.md")
        (tree / "a.md").unlink()
        (tree / "a.md").symlink_to(tree.parent / "outside" / "secret.md")
        assert gate(tree / "a.md"), "an answer holds for the call that made it"
        gate.forget()
        assert not gate(tree / "a.md")
        assert reads == [tree, tree]

    def test_a_directory_made_a_link_is_judged_in_the_next_call(self, tree) -> None:
        self.settle(tree, tree / "sub")
        gate = Served([tree], Files(), clock=self.later)
        assert gate(tree / "sub" / "b.md")
        (tree / "sub").rename(tree.parent / "moved")
        (tree / "sub").symlink_to(tree.parent / "moved")
        self.settle(tree)
        gate.forget()
        assert not gate(tree / "sub" / "b.md")

    def test_a_directory_changed_of_late_is_read_in_each_call(
        self, tree, reads
    ) -> None:
        gate = Served([tree], Files())
        assert gate(tree / "a.md")
        gate.forget()
        assert gate(tree / "a.md")
        assert reads == [tree, tree]

    def test_an_mtime_set_back_keeps_no_stale_answer(self, tree, reads) -> None:
        """A link made, then the mtime set back, as tar, rsync -a, or cp -a do."""
        self.settle(tree)
        gate = Served([tree], Files(), clock=self.later)
        assert gate(tree / "a.md")
        self.tick(tree)
        (tree / "a.md").unlink()
        (tree / "a.md").symlink_to(tree.parent / "outside" / "secret.md")
        self.settle(tree)
        gate.forget()
        assert not gate(tree / "a.md")
        assert reads == [tree, tree]

    def test_an_mtime_set_back_is_no_time_of_change(self, tree, reads) -> None:
        """The ctime of a directory, not its mtime, makes it new."""
        self.settle(tree)
        gate = Served([tree], Files())
        assert gate(tree / "a.md")
        gate.forget()
        assert gate(tree / "a.md")
        assert reads == [tree, tree]

    @pytest.fixture()
    def junction(self, tree, monkeypatch) -> Path:
        """Make ``tree/j`` a junction of Windows that points out of the tree.

        A junction is a directory to ``S_ISDIR`` and no link to
        ``is_symlink()``. Here it is a plain directory that
        ``isjunction()``, ``is_junction()``, and the resolve treat as one.
        """
        made = tree / "j"
        made.mkdir()
        (made / "x.md").write_text("x\n")
        outside = tree.parent / "outside"
        scandir = os.scandir

        class Entry:
            def __init__(self, entry: os.DirEntry) -> None:
                self.name = entry.name
                self._entry = entry

            def is_symlink(self) -> bool:
                return self._entry.is_symlink()

            def is_junction(self) -> bool:
                return Path(self._entry.path) == made

        @contextlib.contextmanager
        def entries(directory):
            with scandir(directory) as found:
                yield [Entry(entry) for entry in found]

        def isjunction(path) -> bool:
            return Path(path) == made

        real = files_module._real

        def resolved(path: Path) -> Path | None:
            if path == made or made in path.parents:
                return outside / path.relative_to(made)
            return real(path)

        monkeypatch.setattr(os, "scandir", entries)
        monkeypatch.setattr(os.path, "isjunction", isjunction)
        monkeypatch.setattr(files_module, "_real", resolved)
        return made

    def test_a_junction_is_judged_as_a_link(self, tree, junction) -> None:
        gate = Served([tree], Files())
        assert gate(tree / "a.md")
        assert not gate(junction)
        assert not gate(junction / "x.md")
        assert not gate(junction / "sub" / "y.md")

    def test_a_directory_nobody_can_read_resolves_each_path(
        self, tree, monkeypatch
    ) -> None:
        def refused(directory):
            raise PermissionError(13, "Permission denied", str(directory))

        monkeypatch.setattr(os, "scandir", refused)
        gate = Served([tree], Files())
        (tree / "linked.md").symlink_to(tree.parent / "outside" / "secret.md")
        assert gate(tree / "a.md")
        assert not gate(tree / "linked.md")

    def test_a_tree_on_a_server_and_a_folder_of_names_pass(
        self, tree, source, reads
    ) -> None:
        base = tree.parent / "data" / "trees"
        files = Files({base / "hwe" / "fw": source}, base=base)
        gate = Served([tree], files)
        assert gate(base / "hwe" / "fw" / "docs" / "a.adoc")
        assert gate(base / "hwe")
        assert not gate(base / "sys")
        assert reads == []

    @pytest.mark.parametrize(
        "name", ["../../../etc/passwd", "../../../../outside/secret.md"]
    )
    def test_dots_below_a_root_of_a_source_do_not_pass(
        self, tree, source, name
    ) -> None:
        base = tree.parent / "data" / "trees"
        files = Files({base / "hwe" / "fw": source}, base=base)
        path = base / "hwe" / "fw" / name
        assert served(path, trees=[tree], files=files) is None
        assert not Served([tree], files)(path)

    def test_dots_that_stay_in_a_source_pass(self, tree, source) -> None:
        base = tree.parent / "data" / "trees"
        files = Files({base / "hwe" / "fw": source}, base=base)
        gate = Served([tree], files)
        assert gate(base / "hwe" / "fw" / "docs" / ".." / "a.adoc")
        assert gate(base / "hwe" / "fw" / "docs" / "..")

    def test_a_place_passes(self, tree) -> None:
        place = tree.parent / "outside" / "sub"
        gate = Served([tree], Files(places={place: "pl"}))
        assert gate(place / "x.c")
        assert not gate(tree.parent / "outside" / "secret.md")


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


class LabeledSource(FakeSource):
    """A source that says what its files are about, and counts the questions."""

    def __init__(self, labels: dict[str, tuple[str, ...]]) -> None:
        super().__init__()
        self.given = labels
        self.asked = 0

    def labels(self) -> dict[str, tuple[str, ...]]:
        self.asked += 1
        return self.given


class TestTheLabelsOfASource:
    """Verify a source can give the labels of its files itself."""

    WIKI = Path("/data/ish/sources/hwe/wiki")

    def test_a_file_has_the_labels_of_the_user_and_of_the_source(self) -> None:
        source = LabeledSource({"docs/a.md": ("board", "old"), "b.md": ("board",)})
        files = Files({ROOT: source}, labels={ROOT: ("specs", "board")})
        assert files.labels_of(ROOT / "docs/a.md") == {"specs", "board", "old"}
        assert files.labels_of(ROOT / "c.md") == {"specs", "board"}
        assert files.labels_of(ROOT) == {"specs", "board"}

    def test_a_file_has_the_labels_of_the_source_that_holds_it_alone(self) -> None:
        """A search of several trees reads files of one name in two sources."""
        files = Files(
            {
                ROOT: LabeledSource({"a.md": ("board",)}),
                self.WIKI: LabeledSource({"a.md": ("draft",)}),
                Path("/data/ish/sources/specs-old"): FakeSource(),
            }
        )
        assert files.labels_of(ROOT / "a.md") == {"board"}
        assert files.labels_of(self.WIKI / "a.md") == {"draft"}
        for other in ("/data/ish/sources/specs-old/a.md", "/home/a.md"):
            assert files.labels_of(Path(other)) == frozenset()

    def test_one_question_asks_each_source_once(self) -> None:
        board, draft = LabeledSource({"a.md": ("board",)}), LabeledSource({})
        files = Files({ROOT: board, self.WIKI: draft})
        asked: LabelsGiven = {}
        for name in ("a.md", "b.md", "a.md"):
            files.labels_of(ROOT / name, asked)
        # Nobody asked about a file of the other source.
        assert (board.asked, draft.asked) == (1, 0)

    def test_the_next_question_sees_the_labels_that_changed(self) -> None:
        source = LabeledSource({"a.md": ("draft",)})
        files = Files({ROOT: source})
        assert files.labels_of(ROOT / "a.md", {}) == {"draft"}
        source.given = {"a.md": ("board",)}
        assert files.labels_of(ROOT / "a.md", {}) == {"board"}

    def test_a_label_counts_once_the_index_holds_a_file_with_it(self) -> None:
        """An option can keep a file out of the index, and a search never finds it."""
        wiki = {"a.md": ("draft", "old"), "docs/b.md": ("clutch",)}
        files = Files(
            {
                ROOT: LabeledSource({"a.md": ("board", "old"), "b.md": ("sys", "old")}),
                self.WIKI: LabeledSource(wiki),
            },
            labels={ROOT: ("specs",)},
        )
        held = {ROOT: ["a.md", "c.md"], self.WIKI: ["docs/b.md", "b.md"]}

        def paths(root: Path) -> set[str]:
            return {str(root / name) for name in held[root]}

        assert files.labels_given(paths) == {"board", "old", "clutch"}

    def test_a_source_with_no_label_reads_no_index(self) -> None:
        files = Files({ROOT: LabeledSource({}), self.WIKI: FakeSource()})

        def paths(root: Path) -> set[str]:
            raise AssertionError(f"nobody needs the files of {root}")

        assert files.labels_given(paths) == frozenset()


class TestTheCreditOfAPath:
    """Verify one function decides whom the text of a path comes from."""

    WIKI, NOTES = Path("/srv/wiki"), Path("/srv/wiki/notes")

    class Credited(FakeSource):
        credit = "Example Wiki, https://me:secret@example.com/license, CC BY 4.0"

    def test_the_credit_of_the_source_has_no_secret_and_no_control_character(
        self,
    ) -> None:
        source = self.Credited()
        files = Files({ROOT: source})
        shown = "Example Wiki, https://example.com/license, CC BY 4.0"
        assert files.credit_of(ROOT / "a.md") == files.credit_of(ROOT) == shown
        source.credit = "Example\x1b[2J\nWiki"
        assert files.credit_of(ROOT / "a.md") == "Example\ufffd[2J Wiki"
        source.credit = "x" * 9_000
        assert len(files.credit_of(ROOT / "a.md")) == WORDS + len("...")

    def test_the_credit_of_the_user_wins_and_asks_no_source(self) -> None:
        class Asked(FakeSource):
            @property
            def credit(self) -> str:
                raise AssertionError("a question can import a package")

        files = Files({ROOT: Asked()}, credits={ROOT: "The team"})
        assert files.credit_of(ROOT / "a.md") == "The team"

    def test_a_source_that_gives_none_and_a_path_of_no_source_have_none(self) -> None:
        files = Files({ROOT: FakeSource()}, credits={self.WIKI: "Example Wiki"})
        assert files.credit_of(ROOT / "a.md") == ""
        assert files.credit_of(Path("/srv/other.md")) == ""

    def test_an_inner_place_wins_and_one_with_none_has_the_outer_one(self) -> None:
        places = {self.WIKI: "wiki", self.NOTES: "notes"}
        outer = {self.WIKI: "Example Wiki"}
        page = self.NOTES / "a.md"
        assert Files(places=places, credits=outer).credit_of(page) == "Example Wiki"
        both = Files(places=places, credits=outer | {self.NOTES: "The team"})
        assert both.credit_of(page) == "The team"
        assert both.credit_of(self.WIKI / "b.md") == "Example Wiki"

    def test_the_credit_of_the_user_is_cleaned_too(self) -> None:
        given = "Example Wiki, https://me:secret@example.com/license \x1b[2J"
        shown = "Example Wiki, https://example.com/license \ufffd[2J"
        files = Files({ROOT: FakeSource()}, credits={ROOT: given, self.WIKI: given})
        assert files.credit_of(ROOT / "a.md") == shown
        assert files.credit_of(self.WIKI / "a.md") == shown

    def test_a_source_inside_a_place_has_no_credit_of_the_place(self) -> None:
        """The data directory of ish can be in a directory with a credit."""
        home = {Path("/data"): "My notes"}
        files = Files(
            {ROOT: self.Credited()}, places={Path("/data"): "me"}, credits=home
        )
        assert files.credit_of(ROOT / "a.md").startswith("Example Wiki")
        assert files.credit_of(Path("/data/b.md")) == "My notes"
        files = Files({ROOT: FakeSource()}, places={Path("/data"): "me"}, credits=home)
        assert files.credit_of(ROOT / "a.md") == ""

    def test_a_name_gives_its_root(self) -> None:
        files = Files({ROOT: FakeSource()}, places={self.WIKI: "wiki"})
        assert files.root_of("specs") == ROOT
        assert files.root_of("wiki") == self.WIKI
        assert files.root_of("other") is None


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

    def test_a_silent_server_is_asked_once(self, source, caplog, monkeypatch) -> None:
        """The newest version comes from the same server, which would wait again."""
        asked: list[str] = []

        def slow(path: str, stamp: FileStamp | None = None) -> bytes:
            asked.append(path)
            raise TimeoutError("no answer in 600 s")

        monkeypatch.setattr(source, "read", slow)
        indexed = self._indexed(source, {ROOT / "docs/a.adoc": FileStamp(1, 4)})
        with pytest.raises(TimeoutError, match="no answer"):
            indexed.read_bytes(ROOT / "docs/a.adoc")
        assert asked == ["docs/a.adoc"]
        assert caplog.records == []

    def test_a_prefetch_asks_for_the_versions_the_index_holds(self, source) -> None:
        held = {ROOT / "docs/a.adoc": FileStamp(1, 4)}
        self._indexed(source, held).prefetch([ROOT / "docs/a.adoc", ROOT / "b.md"])
        assert source.prefetched == [["docs/a.adoc", "b.md"]]
        assert source.prefetch_stamps == [{"docs/a.adoc": FileStamp(1, 4)}]

    def test_a_reader_of_many_files_names_the_versions_itself(self, source) -> None:
        """An index is asked once, and not once for each file."""
        path, other = ROOT / "docs/a.adoc", ROOT / "b.md"
        source.put("docs/a.adoc", b"= A, again\n")
        source.put("b.md", b"# B, again\n")
        indexed = self._indexed(source, {other: FileStamp(1, 4)})
        given = indexed.at({path: FileStamp(1, 4)})
        assert given.version(path) == FileStamp(1, 4)
        assert given.version(other) == FileStamp(1, 4)
        assert given.read_bytes(path) == b"= A\n"
        assert indexed.read_bytes(path) == b"= A, again\n"

    def test_files_with_no_index_take_versions_too(self, source) -> None:
        given = Files({ROOT: source}).at({ROOT / "docs/a.adoc": FileStamp(1, 4)})
        assert given.version(ROOT / "docs/a.adoc") == FileStamp(1, 4)
        assert given.version(ROOT / "b.md") is None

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


class TestANameGivesOnlyAFileTheIndexHolds:
    """A client names a file of a server to open it whole.

    The name comes over the network, so it gives a file that the index
    holds, or nothing: never a path that ``..`` or a whole path reaches.
    """

    BASE = Path("/srv/tree")
    HELD = frozenset(
        {BASE / "docs" / "a.md", ROOT / "docs" / "a.adoc", Path("/srv/beside/b.md")}
    )

    TREES = (BASE, ROOT, Path("/srv/beside"))

    def _held(self, files: Files, name: str) -> Path | None:
        return held_file(
            name, base=self.BASE, files=files, held=self.HELD, trees=self.TREES
        )

    def test_a_name_from_the_tree_gives_its_file(self, files) -> None:
        assert self._held(files, "docs/a.md") == self.BASE / "docs" / "a.md"

    def test_a_name_of_a_source_gives_its_file(self, files) -> None:
        assert self._held(files, "specs/docs/a.adoc") == ROOT / "docs" / "a.adoc"

    def test_a_whole_path_that_the_index_holds_gives_its_file(self, files) -> None:
        assert self._held(files, "/srv/beside/b.md") == Path("/srv/beside/b.md")

    def test_dots_that_stay_on_a_held_file_are_taken_out(self, files) -> None:
        assert self._held(files, "docs/../docs/a.md") == self.BASE / "docs" / "a.md"

    @pytest.mark.parametrize(
        "name",
        [
            "../../etc/passwd",
            "/etc/passwd",
            "docs/b.md",
            "docs",
            "specs/docs/../../../etc/passwd",
            "specs/b.md",
        ],
    )
    def test_any_other_name_gives_nothing(self, files, name: str) -> None:
        assert self._held(files, name) is None

    def test_a_file_of_a_server_outside_the_trees_of_the_session_gives_nothing(
        self, source: FakeSource
    ) -> None:
        """The index of a parent holds files beside the served root."""
        other = FakeSource({"other/secret.md": b"# Secret\n"})
        mount = Path("/data/ish/sources/specs")
        files = Files({mount: other})
        held = {mount / "other" / "secret.md", mount / "docs" / "a.md"}
        root = mount / "docs"
        for name in ("../other/secret.md", "specs/other/secret.md"):
            assert (
                held_file(name, base=root, files=files, held=held, trees=(root,))
                is None
            )
        assert held_file("a.md", base=root, files=files, held=held, trees=(root,)) == (
            root / "a.md"
        )

    def test_a_held_file_outside_the_trees_gives_nothing(self, files) -> None:
        assert (
            held_file(
                "/srv/beside/b.md",
                base=self.BASE,
                files=files,
                held=self.HELD,
                trees=(self.BASE,),
            )
            is None
        )


class TestALinkGivesOnlyAFileOfTheTrees:
    """A link in the tree that points out of it was given whole to a client.

    An index of a tree with ``git = false`` follows a link, so it holds
    the file. Its target is outside every tree a search reads.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.md").write_text("# A\n")
        (tmp_path / "out.md").write_text("# Out\n")
        (tree / "inside.md").symlink_to(tree / "a.md")
        (tree / "outside.md").symlink_to(tmp_path / "out.md")
        return tree

    def _held(self, tree: Path, name: str) -> Path | None:
        held = {tree / "a.md", tree / "inside.md", tree / "outside.md"}
        return held_file(name, base=tree, files=Files(), held=held, trees=(tree,))

    def test_a_link_to_a_file_of_the_tree_gives_it(self, tree: Path) -> None:
        assert self._held(tree, "inside.md") == tree / "inside.md"

    def test_a_link_out_of_the_tree_gives_nothing(self, tree: Path) -> None:
        assert self._held(tree, "outside.md") is None


class TestTheOriginalOfAPath:
    """Verify only a source that says so has web pages as its originals."""

    class Pages(FakeSource):
        web_original = True

    def test_the_source_of_the_path_decides(self) -> None:
        other = Path("/data/ish/trees/other")
        files = Files({ROOT: self.Pages(), other: FakeSource()})
        assert files.web_original(ROOT / "Notes (12345).md")
        assert not files.web_original(other / "a.md")

    def test_a_source_can_say_no(self) -> None:
        source = self.Pages()
        source.web_original = False
        assert not Files({ROOT: source}).web_original(ROOT / "a.md")

    def test_a_file_of_the_disk_is_its_own_original(self) -> None:
        files = Files({ROOT: self.Pages()}, places={Path("/srv/wiki"): "wiki"})
        assert not files.web_original(Path("/srv/wiki/a.md"))
        assert not files.web_original(Path("/srv/other.md"))

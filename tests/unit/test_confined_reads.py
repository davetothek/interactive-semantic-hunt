"""Test that a session with the gate of a server reads only what it serves.

The gate judges the path of a chunk, and the text is read later. A link
can come between the two. The wiring decides which reads are guarded, so
these tests run the real parsers through ``bootstrap`` and the session.
"""

import os
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.files import Files, Served, Within
from ish.application.scan import Scan
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from ish.interfaces.format import result_summaries
from ish.interfaces.python.api import Ish
from ish.settings import Settings

MARK = "OUTSIDE_MARK"
SETTINGS = Settings(git=False)

# Each file of the tree. A copy of each lies outside, with other words on
# the same lines.
PAGE = "# The {word} page\n\nThe watchdog {word} text.\n"
SPEC = "= The {word} spec\n\nThe {word} prose.\n\ninclude::rows.txt[]\n"
ROWS = "The {word} row.\n"
FILES = {"sub/page.md": PAGE, "sub/spec.adoc": SPEC, "sub/rows.txt": ROWS}


class Embedder:
    model_name = "fake"

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(len(text)), 1.0] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [float(len(text)), 1.0]


class World:
    """A tree, the copy of it outside, and the links that swap the two."""

    def __init__(self, home: Path) -> None:
        self.tree = home / "tree"
        self.outside = home / "outside"
        self._kept = home / "kept"
        for top, word in ((self.tree, "inner"), (self.outside, MARK)):
            for name, text in FILES.items():
                (top / name).parent.mkdir(parents=True, exist_ok=True)
                (top / name).write_text(text.format(word=word))

    def swap(self, part: str) -> None:
        """Put a link out of the tree where *part* was."""
        (self.tree / part).rename(self._kept)
        (self.tree / part).symlink_to(self.outside / part)

    def restore(self, part: str) -> None:
        """Put *part* back where its link is."""
        (self.tree / part).unlink()
        self._kept.rename(self.tree / part)


@pytest.fixture(autouse=True)
def _fake_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Embedder())


@pytest.fixture()
def world(tmp_path: Path) -> World:
    return World(tmp_path.resolve())


def session(world: World, settings: Settings = SETTINGS, *, gate: bool = True) -> Ish:
    """Return a session on the tree, with the gate of a server or as a local one."""
    served = bootstrap.build_served(settings, (world.tree,)) if gate else None
    return Ish(world.tree, settings=settings, served=served)


@pytest.fixture()
def server(world: World) -> Iterator[Ish]:
    with session(world) as made:
        made.index()
        yield made


def of(chunks: Sequence[Chunk], name: str) -> Chunk:
    """Return the first chunk of the file called *name*."""
    return next(chunk for chunk in chunks if chunk.path.name == name)


READS: dict[str, Callable[[Ish, Chunk], object]] = {
    "text_of": lambda ish, chunk: ish.text_of(chunk),
    "preview": lambda ish, chunk: ish.preview(chunk),
    "excerpt": lambda ish, chunk: ish.excerpt(chunk),
    "excerpts": lambda ish, chunk: ish.excerpts([chunk], "watchdog"),
    "summaries": lambda ish, chunk: result_summaries([chunk], ish.files),
}

# These take a name from a caller, and judge it by a resolve of their own.
NAMED: dict[str, Callable[[Ish, Chunk], object]] = {
    "reread": lambda ish, chunk: ish.reread(chunk),
    "whole_file": lambda ish, chunk: ish.whole_file("sub/page.md"),
    "cited_lines": lambda ish, chunk: ish.cited_lines("sub/page.md:1-3"),
}


class TestALinkThatComesAfterTheGateGivesNoText:
    """A file, or a directory above it, became a link between gate and read."""

    @pytest.mark.parametrize("part", ["sub/page.md", "sub"])
    @pytest.mark.parametrize("name", READS)
    def test_a_chunk_that_passed_the_gate_gives_no_text_of_the_link(
        self, world: World, server: Ish, name: str, part: str
    ) -> None:
        chunk = of(server.chunks(), "page.md")
        world.swap(part)
        assert MARK in (world.tree / "sub/page.md").read_text()
        assert MARK not in repr(READS[name](server, chunk))
        world.restore(part)
        assert "inner" in repr(READS[name](server, chunk))

    @pytest.mark.parametrize("part", ["sub/page.md", "sub"])
    @pytest.mark.parametrize("name", NAMED)
    def test_a_name_that_was_judged_gives_no_text_of_the_link(
        self,
        world: World,
        server: Ish,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        part: str,
    ) -> None:
        """The swap comes at the first read of the file, after each judge."""
        chunk = of(server.chunks(), "page.md")
        assert "inner" in repr(NAMED[name](server, chunk))
        waiting = [part]

        def swap_at(read: Callable) -> Callable:
            def called(files: Files, path: Path) -> object:
                while path.name == "page.md" and waiting:
                    world.swap(waiting.pop())
                return read(files, path)

            return called

        for read in ("read_bytes", "stamp"):
            monkeypatch.setattr(Files, read, swap_at(getattr(Files, read)))
        shown = repr(NAMED[name](server, chunk))
        assert not waiting
        assert MARK not in shown

    @pytest.mark.parametrize("part", ["sub/rows.txt", "sub"])
    def test_an_included_file_that_becomes_a_link_gives_no_text(
        self, world: World, server: Ish, monkeypatch: pytest.MonkeyPatch, part: str
    ) -> None:
        """Each judge of the include sees the file, and each open sees the link."""
        chunk = of(server.chunks(), "spec.adoc")
        judge = Within.__call__
        swapped: list[str] = []

        def judged(within: Within, path: Path) -> Path | None:
            if path.name != "rows.txt":
                return judge(within, path)
            while swapped:
                world.restore(swapped.pop())
            found = judge(within, path)
            assert found is not None
            world.swap(part)
            swapped.append(part)
            return found

        monkeypatch.setattr(Within, "__call__", judged)
        shown = server.text_of(chunk) or ""
        assert swapped
        assert (world.tree / "sub/rows.txt").read_text() == ROWS.format(word=MARK)
        assert "inner prose" in shown
        assert MARK not in shown

    def test_a_listing_reads_no_link_that_goes_before_the_gate(
        self, world: World, server: Ish, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A listing parses a file first, and asks the gate about it after that."""
        read_stamped = Files.read_stamped

        def read(files: Files, path: Path, *rest) -> tuple[bytes, FileStamp]:
            if path.name != "page.md":
                return read_stamped(files, path, *rest)
            world.swap("sub")
            try:
                return read_stamped(files, path, *rest)
            finally:
                world.restore("sub")

        monkeypatch.setattr(Files, "read_stamped", read)
        assert {chunk.path.name for chunk in server.scan()} == {"spec.adoc"}


class TestAnIndexInMemoryKeepsNoTextFromOutside:
    """An index in memory holds the text of each chunk, not only its place.

    The gate judges the path at the reply. A link that went before the
    reply had given its text to the index already.
    """

    def test_a_link_that_goes_after_the_index_run_left_no_text(
        self, world: World
    ) -> None:
        world.swap("sub/page.md")
        with session(world, Settings(git=False, no_cache=True)) as server:
            server.index()
            world.restore("sub/page.md")
            held = [*server.chunks(), *(chunk for chunk, _ in server.search("inner"))]
        assert "inner prose" in repr([chunk.text for chunk in held])
        assert MARK not in repr([(chunk.symbol, chunk.text) for chunk in held])


def stored(ish: Ish) -> set[str]:
    """Return the name of each file and heading that the stored index gives."""
    found = [*ish.chunks(stored=True), *(chunk for chunk, _ in ish.search("watchdog"))]
    return {name for chunk in found for name in (chunk.path.name, chunk.symbol)}


@pytest.fixture()
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Return a list that gets the name of each file that a run parses."""
    names: list[str] = []
    parse = Scan.parse_file

    def recorded(scan: Scan, path: Path) -> Sequence[Chunk] | None:
        names.append(path.name)
        return parse(scan, path)

    monkeypatch.setattr(Scan, "parse_file", recorded)
    return names


class TestARefreshSeesThatALinkBecameAFile:
    """The index kept the heading of a file outside after its link was gone.

    A stamp held the time and the size alone, and the file that replaced
    the link had both.
    """

    @pytest.fixture()
    def linked(self, world: World) -> World:
        world.swap("sub/page.md")
        return world

    def replace(self, world: World, target: Path | None = None) -> None:
        """Put a file, or a link to *target*, of the same time and size there."""
        page = world.tree / "sub/page.md"
        info = page.stat()
        page.unlink()
        place = target or page
        place.write_text(PAGE.format(word="inner".ljust(len(MARK), "_")))
        os.utime(place, ns=(info.st_atime_ns, info.st_mtime_ns))
        if target is not None:
            page.symlink_to(target)
        now = page.stat()
        assert (now.st_mtime_ns, now.st_size) == (info.st_mtime_ns, info.st_size)

    @pytest.mark.parametrize("gate", [True, False])
    @pytest.mark.parametrize("other", ["", "other.md"])
    def test_the_heading_goes_at_the_next_refresh(
        self, linked: World, gate: bool, other: str
    ) -> None:
        with session(linked, gate=gate) as ish:
            ish.index()
        with session(linked, gate=False) as local:
            assert f"The {MARK} page" in stored(local)
        self.replace(linked, linked.tree.parent / other if other else None)
        with session(linked, gate=gate) as ish:
            ish.index()
        with session(linked, gate=False) as local:
            assert "The inner_______ page" in stored(local)
            assert MARK not in repr(stored(local))

    def test_a_refresh_with_no_change_parses_no_file(
        self, linked: World, parsed: list[str]
    ) -> None:
        """A link that stays is no reason to read its file on each refresh.

        The stamp of ``alias.adoc`` names both what the link leads to and
        what its include could read.
        """
        rows = linked.outside / "sub/rows.txt"
        (linked.outside / "alias.adoc").write_text(f"= Alias\n\ninclude::{rows}[]\n")
        (linked.tree / "alias.adoc").symlink_to(linked.outside / "alias.adoc")
        with session(linked, gate=False) as local:
            local.index()
            assert sorted(parsed) == ["alias.adoc", "page.md", "spec.adoc"]
            parsed.clear()
            local.index()
        with session(linked) as server:
            server.index()
        assert parsed == []


class TestAnIndexRunEntersNoLinkThatComesWhileItRuns:
    """A directory became a link during an index run.

    The names of the files outside, and their headings, joined the index
    under paths of the tree, so no gate at a reply could tell them.
    """

    @pytest.fixture(autouse=True)
    def _secret(self, world: World) -> None:
        (world.outside / "sub/secret.md").write_text(PAGE.format(word=MARK))

    @pytest.mark.parametrize("gate", [True, False])
    def test_a_link_that_the_walk_lists(
        self, world: World, monkeypatch: pytest.MonkeyPatch, gate: bool
    ) -> None:
        scandir = os.scandir

        def listed(directory: Path):
            if Path(directory) != world.tree / "sub" or Path(directory).is_symlink():
                return scandir(directory)
            world.swap("sub")
            with scandir(directory) as found:
                assert "secret.md" in [entry.name for entry in found]
            return scandir(directory)

        monkeypatch.setattr(os, "scandir", listed)
        with session(world, gate=gate) as ish:
            ish.index()
        world.restore("sub")
        with session(world, gate=False) as local:
            found = stored(local)
        assert "secret.md" not in found
        assert MARK not in repr(found)

    @pytest.mark.parametrize("part", ["sub", "sub/page.md"])
    def test_a_link_that_goes_again_leaves_no_stamp_of_the_file(
        self, world: World, monkeypatch: pytest.MonkeyPatch, part: str
    ) -> None:
        """The run read the link under the stamp of the file, so it stayed."""
        parse = Scan.parse_file

        def swapped(scan: Scan, path: Path) -> Sequence[Chunk] | None:
            world.swap(part)
            try:
                return parse(scan, path)
            finally:
                world.restore(part)

        with monkeypatch.context() as during:
            during.setattr(Scan, "parse_file", swapped)
            with session(world, gate=False) as local:
                local.index()
        with session(world, gate=False) as local:
            local.index()
            assert {"The inner page", "The inner spec"} <= stored(local)
            assert MARK not in repr(stored(local))


class TestACompletionNamesNoDirectoryOutside:
    """A completion of `under:` listed a directory that a link had replaced."""

    def test_a_link_that_goes_again(
        self, world: World, server: Ish, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (world.tree / "sub/deep").mkdir()
        (world.outside / "sub/secret").mkdir()
        assert server.candidates("under:/") == ["/sub/", "/sub/deep/"]
        judge = Served.__call__
        swapped: list[str] = []

        def judged(served: Served, path: Path) -> bool:
            if swapped:
                world.restore(swapped.pop())
            passed = judge(served, path)
            if path == world.tree / "sub":
                world.swap("sub")
                swapped.append("sub")
            return passed

        monkeypatch.setattr(Served, "__call__", judged)
        assert "/sub/secret/" not in server.candidates("under:/")

    def test_a_link_to_a_served_directory_is_offered(
        self, world: World, server: Ish
    ) -> None:
        (world.tree / "alias").symlink_to(world.tree / "sub")
        (world.tree / "out").symlink_to(world.outside)
        assert server.candidates("under:/") == ["/alias/", "/sub/"]


class TestTheOtherReadsStayAsTheyAre:
    """The guard is for a reply. A local user follows each link of the tree."""

    @pytest.mark.parametrize("name", READS)
    def test_a_local_session_follows_a_link_out_of_the_tree(
        self, world: World, name: str
    ) -> None:
        world.swap("sub/page.md")
        with session(world, gate=False) as local:
            local.index()
            chunk = of(local.chunks(), "page.md")
            assert MARK in repr(READS[name](local, chunk))

    def test_a_server_writes_the_index_that_any_process_writes(
        self, world: World
    ) -> None:
        """A stored index has one content, whoever wrote it last."""
        world.swap("sub/page.md")
        with session(world) as server:
            server.index()
        with session(world, gate=False) as local:
            stored = {chunk.symbol for chunk in local.chunks(stored=True)}
        assert f"The {MARK} page" in stored

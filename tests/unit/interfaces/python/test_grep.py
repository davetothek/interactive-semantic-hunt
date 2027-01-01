"""Test which files a grep of a session reads, on the disk and on a server."""

import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.application import grep
from ish.application.files import Files, Served
from ish.application.grep import Common, Grepped
from ish.application.scan import Scan
from ish.interfaces.format import display_path
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.read_only import needs_modes
from tests.unit.application.fake_source import FakeSource
from tests.unit.interfaces.tree_world import _Embedder

TABLE = b"#define PUMP_MAX 40\n"


def names(found: Grepped, session: Ish) -> list[str]:
    """Return each line as ``place:number``, with the place as a search names it."""
    return [
        f"{display_path(line.path, session.path, session.files).as_posix()}"
        f":{line.number}"
        for group in found.groups
        for line in group
        if line.hit
    ]


@pytest.fixture()
def source() -> FakeSource:
    """A tree on a server: files for the index, and others of a generator."""
    return FakeSource(
        {
            "docs/guide.md": b"# Guide\n\nSet PUMP_MAX first.\n",
            "docs/none.py": b"PUMP_MAX = 40\n",
            "gen/map.inc": TABLE,
            "gen/old/map.inc": TABLE,
            "gen/table.py": b"def table():\n    return PUMP_MAX\n",
            "out/PUMP_MAX.md": b"# Out\n\nPUMP_MAX\n",
        }
    )


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    made = tmp_path / "proj"
    for name, text in {
        "a/one.py": "def one():\n    return PUMP_MAX\n",
        "gen/here.inc": "PUMP_MAX here\n",
        "gen/old/here.inc": "PUMP_MAX old\n",
        "out/lost.py": "def lost():\n    return PUMP_MAX\n",
        "a/data.bin": "PUMP_MAX in a file that no parser reads\n",
    }.items():
        (made / name).parent.mkdir(parents=True, exist_ok=True)
        (made / name).write_text(text)
    return made


@pytest.fixture()
def settings(tmp_path: Path, monkeypatch, source: FakeSource) -> Settings:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())
    monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
    return of_the_user(
        Settings(
            git=False,
            sources=("plant=svn+https://svn.example.invalid/plant=7",),
            grepable=(r"/gen/=tables of a generator",),
            exclude=("/old/", "/out/"),
        )
    )


@pytest.fixture()
def session(settings: Settings, project: Path) -> Iterator[Ish]:
    bootstrap.refresh_indexes(settings, project, create=True)
    with Ish(project, settings=settings) as made:
        yield made


class TestWhatAGrepReads:
    def test_the_files_of_the_index_and_the_grepable_ones(self, session: Ish) -> None:
        found = session.grep("pump_max")
        assert names(found, session) == [
            "a/one.py:2",
            "gen/here.inc:1",
            "plant/docs/guide.md:3",
            "plant/docs/none.py:1",
            "plant/gen/map.inc:1",
            "plant/gen/table.py:2",
        ]
        # No count speaks of a file that a rule leaves out.
        assert found == Grepped(found.groups, hits=6, read=6)

    def test_under_narrows_both_sets(self, session: Ish) -> None:
        found = session.grep("PUMP_MAX", under="plant/gen")
        assert names(found, session) == ["plant/gen/map.inc:1", "plant/gen/table.py:2"]
        assert found.read == 2

    def test_a_label_narrows_both_sets(self, settings: Settings, project: Path) -> None:
        labels = of_the_user(replace(settings, path_labels=("made=**/gen/**",)))
        bootstrap.refresh_indexes(labels, project, create=True)
        with Ish(project, settings=labels) as session:
            found = session.grep("PUMP_MAX", label=["made"])
            assert names(found, session) == [
                "gen/here.inc:1",
                "plant/gen/map.inc:1",
                "plant/gen/table.py:2",
            ]

    def test_the_options_reach_the_grep(self, session: Ish) -> None:
        found = session.grep("PUMP", case=True, word=True)
        assert found.hits == 0
        found = session.grep("PUMP_MAX", limit=1, context=1)
        assert [line.hit for (group) in found.groups for line in group] == [False, True]
        assert found.more
        with pytest.raises(ValueError, match="from 0 to 20 lines"):
            session.grep("PUMP_MAX", context=21)

    def test_a_directory_of_an_indexed_tree_reads_its_part(
        self, session: Ish, settings: Settings, project: Path
    ) -> None:
        with Ish(project / "gen", settings=settings) as part:
            assert names(part.grep("PUMP_MAX", under="here.inc"), part) == [
                "here.inc:1"
            ]

    def test_a_directory_of_a_tree_walks_no_other_part_of_it(
        self, session: Ish, settings: Settings, project: Path, monkeypatch
    ) -> None:
        walked = []
        walk = Scan.grepable_files

        def noted(scan: Scan, root: Path):
            walked.append(root)
            return walk(scan, root)

        monkeypatch.setattr(Scan, "grepable_files", noted)
        with Ish(project / "gen", settings=settings) as part:
            part.grep("PUMP_MAX", under="here.inc")
        assert walked == [project / "gen"]

    def test_a_tree_with_no_index_reads_the_sources_alone(
        self, session: Ish, settings: Settings, tmp_path: Path
    ) -> None:
        """A search of it reads them alone too, and says so."""
        bare = tmp_path / "bare"
        (bare / "gen").mkdir(parents=True)
        (bare / "gen" / "x.inc").write_text("PUMP_MAX\n")
        with Ish(bare, settings=settings) as found:
            assert all(
                name.startswith("plant/") for name in names(found.grep("PUMP"), found)
            )

    def test_an_index_in_memory_is_read_too(
        self, settings: Settings, project: Path
    ) -> None:
        settings = Settings(no_cache=True, git=False, grepable=("/gen/=tables",))
        with Ish(project, settings=settings) as session:
            session.index()
            assert names(session.grep("PUMP_MAX", under="gen"), session) == [
                "gen/here.inc:1",
                "gen/old/here.inc:1",
            ]

    def test_an_index_in_memory_is_filled_first(
        self, project: Path, monkeypatch
    ) -> None:
        """A grep is the first call of a session as often as a search is."""
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())
        with Ish(project, settings=Settings(no_cache=True, git=False)) as session:
            assert "a/one.py:2" in names(session.grep("PUMP_MAX"), session)

    def test_the_encodings_of_the_tree_read_its_files(
        self, settings: Settings, project: Path
    ) -> None:
        text = "def low():\n    return 'på PUMP_LOW'\n"
        (project / "a" / "low.py").write_bytes(text.encode("latin-1"))
        latin = of_the_user(replace(settings, encodings=("latin-1",)))
        bootstrap.refresh_indexes(latin, project, create=True)
        with Ish(project, settings=latin) as session:
            found = session.grep("PUMP_LOW", under="a")
            assert names(found, session) == ["a/low.py:2"]
            assert found.undecoded == 0

    def test_a_grep_tells_the_daemon_of_the_use(
        self, session: Ish, monkeypatch
    ) -> None:
        told = []
        monkeypatch.setattr(session, "used", lambda: told.append(1))
        session.grep("PUMP_MAX")
        assert told == [1]

    def test_a_document_is_counted_and_not_read(
        self, settings: Settings, project: Path
    ) -> None:
        """Its bytes hold no line, though its chunks are in the index."""
        from tests.unit.adapters.parser.ooxml_files import docx, para

        (project / "a" / "spec.docx").write_bytes(docx(para("Set PUMP_MAX first.")))
        bootstrap.refresh_indexes(settings, project, create=True)
        with Ish(project, settings=settings) as session:
            found = session.grep("PUMP_MAX", under="a")
            assert names(found, session) == ["a/one.py:2"]
            assert (found.read, found.no_text) == (1, 1)

    def test_an_inner_tree_is_judged_by_its_own_config(
        self, settings: Settings, project: Path
    ) -> None:
        (project / "inner" / "gen").mkdir(parents=True)
        (project / "inner" / "gen" / "x.inc").write_text("PUMP_MAX\n")
        (project / "inner" / "two.py").write_text("def two():\n    pass\n")
        (project / "inner" / ".ish").mkdir()
        (project / "inner" / ".ish" / "config.toml").write_text("exclude = ['/gen/']\n")
        # An inner tree keeps an index of its own when it had one first.
        bootstrap.refresh_indexes(settings, project / "inner", create=True)
        bootstrap.refresh_indexes(settings, project, create=True)
        with Ish(project, settings=settings) as session:
            assert names(session.grep("PUMP_MAX", under="inner"), session) == []

    @staticmethod
    def _with_two_indexes(settings: Settings, project: Path) -> None:
        """Index an inner tree, whose config hides a table, and the tree around it."""
        for name, text in {
            "gen/hid.inc": "PUMP_MAX hidden\n",
            "gen/seen.inc": "PUMP_MAX seen\n",
            ".ish/config.toml": "exclude = ['/hid']\n",
        }.items():
            (project / "inner" / name).parent.mkdir(parents=True, exist_ok=True)
            (project / "inner" / name).write_text(text)
        bootstrap.refresh_indexes(settings, project / "inner", create=True)
        bootstrap.refresh_indexes(settings, project, create=True, whole=True)

    def test_an_inner_index_decides_beside_the_one_around_it(
        self, settings: Settings, project: Path
    ) -> None:
        self._with_two_indexes(settings, project)
        with Ish(project, settings=settings) as session:
            found = session.grep("PUMP_MAX")
            assert [n for n in names(found, session) if n.startswith("inner")] == [
                "inner/gen/seen.inc:1"
            ]
            assert found.closed == 0

    def test_an_inner_index_that_no_ish_here_reads_keeps_its_files(
        self, settings: Settings, project: Path
    ) -> None:
        """The walk of the outer tree showed what the inner config leaves out."""
        self._with_two_indexes(settings, project)
        (index,) = (project.parent / "data").rglob("inner-*.db")
        with sqlite3.connect(index) as db:
            db.execute("UPDATE meta SET value = '99999' WHERE key = 'schema_version'")
        db.close()
        with Ish(project, settings=settings) as session:
            found = session.grep("PUMP_MAX")
            here = [n for n in names(found, session) if not n.startswith("plant/")]
            assert here == ["a/one.py:2", "gen/here.inc:1"]
            assert found.closed == 1
            assert session.grep("PUMP_MAX", under="a").closed == 0
        elsewhere = Served([project / "a"], Files())
        with Ish(project, settings=settings, served=elsewhere) as session:
            assert session.grep("PUMP_MAX").closed == 0


@needs_modes
class TestADirectoryThatNobodyCanList:
    """A grep said that no file holds a text of a table in such a directory."""

    @pytest.fixture()
    def shut(self, project: Path) -> Iterator[Path]:
        made = project / "gen" / "shut"
        made.mkdir()
        (made / "x.inc").write_text("PUMP_LOW\n")
        made.chmod(0)
        yield made
        made.chmod(0o755)

    def test_it_is_counted(self, shut: Path, session: Ish) -> None:
        assert session.grep("PUMP_LOW").directories == 1
        assert session.grep("PUMP_LOW", under="gen").directories == 1

    def test_an_under_that_does_not_reach_it_leaves_it_out(
        self, shut: Path, session: Ish
    ) -> None:
        assert session.grep("PUMP_LOW", under="a").directories == 0

    def test_the_gate_of_a_server_decides(
        self, shut: Path, settings: Settings, session: Ish, project: Path
    ) -> None:
        for name, count in (("gen", 1), ("a", 0)):
            served = Served([project / name], Files())
            with Ish(project, settings=settings, served=served) as part:
                assert part.grep("PUMP_LOW").directories == count

    def test_it_counts_for_its_innermost_tree_alone(
        self, settings: Settings, project: Path
    ) -> None:
        TestWhatAGrepReads._with_two_indexes(settings, project)
        shut = project / "inner" / "gen" / "shut"
        shut.mkdir()
        shut.chmod(0)
        try:
            with Ish(project, settings=settings) as session:
                assert session.grep("PUMP_LOW").directories == 1
        finally:
            shut.chmod(0o755)


class TestAFileWithNoChunk:
    """No search returns a module of constants, and a grep left its names out."""

    @pytest.fixture()
    def limits(self, settings: Settings, project: Path) -> Path:
        """Return a module of constants that the index of the project holds."""
        made = project / "a" / "limits.py"
        made.write_text("PUMP_LOW = 3\n")
        bootstrap.refresh_indexes(settings, project, create=True)
        return made

    @pytest.fixture()
    def session(self, limits: Path, settings: Settings, project: Path) -> Iterator[Ish]:
        with Ish(project, settings=settings) as made:
            yield made

    def test_it_is_read(self, session: Ish, limits: Path) -> None:
        assert session.chunks(under="a/limits.py") == []
        found = session.grep("PUMP_LOW", under="a")
        assert names(found, session) == ["a/limits.py:1"]
        assert found == Grepped(found.groups, hits=1, read=2)

    def test_it_is_read_as_the_path_of_a_call(
        self, session: Ish, limits: Path, settings: Settings
    ) -> None:
        with Ish(limits, settings=settings) as one:
            found = one.grep("PUMP_LOW")
            assert [line.path for (line,) in found.groups] == [limits]

    def test_one_of_a_server_is_read_at_the_version_of_its_index(
        self, session: Ish, source: FakeSource
    ) -> None:
        source.put("docs/none.py", b"\n\nPUMP_MAX = 50\n")
        found = session.grep("PUMP_MAX", under="plant/docs/none.py")
        assert names(found, session) == ["plant/docs/none.py:1"]

    def test_one_that_waits_to_be_read_again_is_read(
        self, session: Ish, limits: Path, settings: Settings, project: Path
    ) -> None:
        """A pass under a new stamp marks each file that it could not read."""
        capped = of_the_user(replace(settings, max_chunks=7))
        limits.chmod(0)
        try:
            bootstrap.refresh_indexes(capped, project, create=True)
        finally:
            limits.chmod(0o600)
        with Ish(project, settings=capped) as later:
            found = later.grep("PUMP_LOW", under="a")
            assert names(found, later) == ["a/limits.py:1"]

    def test_one_that_is_gone_is_counted_as_not_read(
        self, session: Ish, limits: Path
    ) -> None:
        limits.unlink()
        found = session.grep("PUMP_LOW", under="a")
        assert found == Grepped(read=1, unread=1)

    def test_one_that_a_pipe_replaces_is_counted_as_not_read(
        self, session: Ish, limits: Path
    ) -> None:
        limits.unlink()
        os.mkfifo(limits)
        found = session.grep("PUMP_LOW", under="a")
        assert found == Grepped(read=1, unread=1)

    @pytest.mark.parametrize("gated", [False, True])
    def test_one_that_a_link_out_of_the_tree_replaces_is_not_read(
        self, limits: Path, settings: Settings, project: Path, gated: bool
    ) -> None:
        outside = project.parent / "outside.py"
        outside.write_text("PUMP_LOW = 99\n")
        limits.unlink()
        limits.symlink_to(outside)
        served = Served([project], Files()) if gated else None
        with Ish(project, settings=settings, served=served) as session:
            assert session.grep("PUMP_LOW", under="a") == Grepped(read=1)

    def test_a_damaged_document_is_counted_as_no_text(
        self, limits: Path, settings: Settings, project: Path
    ) -> None:
        (project / "a" / "spec.docx").write_bytes(b"PUMP_LOW is no zip")
        bootstrap.refresh_indexes(settings, project, create=True)
        with Ish(project, settings=settings) as session:
            found = session.grep("PUMP_LOW", under="a")
            assert names(found, session) == ["a/limits.py:1"]
            assert (found.read, found.no_text) == (2, 1)


class TestATreeOnAServer:
    def test_each_file_is_read_at_the_version_of_its_index_or_its_listing(
        self, session: Ish, source: FakeSource
    ) -> None:
        source.put("docs/guide.md", b"# Guide\n\n\nSet PUMP_MAX second.\n")
        source.put("gen/map.inc", b"\n" + TABLE)
        found = names(session.grep("PUMP_MAX", under="plant"), session)
        assert "plant/docs/guide.md:3" in found
        assert "plant/gen/map.inc:2" in found

    def test_the_next_call_asks_the_server_for_nothing(
        self, session: Ish, source: FakeSource
    ) -> None:
        first = session.grep("PUMP_MAX")
        source.down = True
        assert session.grep("PUMP_MAX") == first

    def test_the_first_grep_after_a_warm_up_asks_the_server_for_nothing(
        self, session: Ish, source: FakeSource, monkeypatch
    ) -> None:
        """The first grep of a large tree ended at its limit, with files left."""
        used: list[bool] = []
        monkeypatch.setattr(session, "used", lambda: used.append(True))
        assert session.warm_grep(pytest.fail) == 4
        assert used == []
        source.down = True
        found = session.grep("PUMP_MAX")
        assert (found.hits, found.read, found.left) == (6, 6, 0)

    def test_a_warm_up_waits_for_a_listing_that_is_late(
        self, session: Ish, source: FakeSource, monkeypatch
    ) -> None:
        """It ended with no grepable file, and nothing said so."""
        go, listing = threading.Event(), source.listing

        def late() -> dict:
            assert go.wait(10)
            return listing()

        monkeypatch.setattr(source, "listing", late)
        monkeypatch.setattr(grep, "LISTING_WAIT", 0.05)
        waits: list[float] = []

        def pause(seconds: float) -> bool:
            waits.append(seconds)
            go.set()
            return time.sleep(0.05) is not None

        assert session.warm_grep(pause) == 4
        assert set(waits) == {grep.WARM_LISTING_PAUSE}

    def test_a_warm_up_goes_on_after_the_greps_of_others(
        self, session: Ish, monkeypatch
    ) -> None:
        """Two greps right after a start ended it for good."""
        monkeypatch.setattr(grep, "SECONDS", 0.05)
        session._greps = greps = Common()
        turns = [greps.turn(float("inf")) for _ in range(grep.AT_ONCE)]
        for turn in turns:
            turn.__enter__()
        waits: list[float] = []

        def pause(seconds: float) -> bool:
            waits.append(seconds)
            monkeypatch.setattr(grep, "SECONDS", 20.0)
            for turn in turns:
                turn.__exit__(None, None, None)
            return False

        assert session.warm_grep(pause) == 4
        assert waits == [grep.WARM_PAUSE]

    def test_a_warm_up_holds_no_turn_while_it_pauses(
        self, session: Ish, monkeypatch
    ) -> None:
        """A grep of a user that waited beside it never got a turn."""
        session._greps = greps = Common()
        monkeypatch.setattr(grep.Grep, "fetch", lambda self, wanted, until: True)
        free: list[int] = []

        def pause(seconds: float) -> bool:
            with greps.turn(0.0), greps.turn(0.0):
                free.append(grep.AT_ONCE)
            return len(free) == 2

        session.warm_grep(pause)
        assert free == [2, 2]

    def test_a_warm_up_of_a_silent_server_ends_and_says_so(
        self, session: Ish, monkeypatch, caplog
    ) -> None:
        waits: list[float] = []
        monkeypatch.setattr(grep.Grep, "fetch", lambda self, wanted, until: True)
        session.warm_grep(lambda seconds: bool(waits.append(seconds)))
        assert waits == [grep.WARM_PAUSE] * grep.WARM_ROUNDS
        assert "Not every file of the other servers came" in caplog.text

    def test_a_release_gives_the_memory_back(
        self, session: Ish, source: FakeSource
    ) -> None:
        session.release()
        first = session.grep("PUMP_MAX")
        session.release()
        source.reads.clear()
        assert session.grep("PUMP_MAX") == first
        assert set(source.reads) == {
            "docs/guide.md",
            "docs/none.py",
            "gen/map.inc",
            "gen/table.py",
        }

    def test_sessions_that_share_a_store_read_each_file_once(
        self, session: Ish, settings: Settings, source: FakeSource
    ) -> None:
        """Each directory that a call named kept a copy of each file of a server."""
        greps, reads = Common(), []
        source.listed = 0
        for path in (session.path, session.path / "gen", session.path / "a"):
            with Ish(path, settings=settings, greps=greps) as one:
                found = one.grep("PUMP_MAX", under="plant")
                assert found.read == 4
                one.release()
            reads.append(len(source.reads))
        assert reads[0] == reads[1] == reads[2]
        assert source.listed == 1

    def test_an_under_that_reaches_no_source_asks_it_nothing(
        self, session: Ish, source: FakeSource
    ) -> None:
        """A grep of one file here waited 10 s for the list of a source."""
        source.down = True
        source.listed = 0
        found = session.grep("PUMP_MAX", under="a/one.py")
        assert (found.read, found.unlisted) == (1, 0)
        source.down = False
        session.grep("PUMP_MAX", under="a/one.py")
        assert source.listed == 0
        session.grep("PUMP_MAX", under="plant/gen/map.inc")
        assert source.listed == 1

    def test_a_server_that_gives_no_answer_fails_no_grep(
        self, session: Ish, source: FakeSource
    ) -> None:
        source.down = True
        found = session.grep("PUMP_MAX")
        assert names(found, session) == ["a/one.py:2", "gen/here.inc:1"]
        assert (found.read, found.unread, found.unlisted) == (2, 2, 1)

    def test_the_listing_holds_no_later_read_at_its_commit(
        self, session: Ish, source: FakeSource, monkeypatch
    ) -> None:
        """A source object that lists its tree reads each file at that commit."""
        made = []

        def build(url, rev) -> FakeSource:
            made.append(FakeSource(source.files))
            return made[-1]

        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", build)
        with Ish(session.path, settings=session._given) as fresh:
            fresh.grep("PUMP_MAX")
        (listed,) = [one for one in made if one.listed]
        (read,) = [one for one in made if one.reads]
        assert listed is not read

    def test_a_slow_listing_is_counted(self, session: Ish, monkeypatch) -> None:
        go = threading.Event()
        listing = FakeSource.listing

        def slow(self):
            assert go.wait(10)
            return listing(self)

        monkeypatch.setattr(FakeSource, "listing", slow)
        monkeypatch.setattr(grep, "LISTING_WAIT", 0)
        try:
            found = session.grep("PUMP_MAX", under="plant")
            assert names(found, session) == [
                "plant/docs/guide.md:3",
                "plant/docs/none.py:1",
            ]
            assert found.unlisted == 1
        finally:
            go.set()


class TestALinkOutOfTheTree:
    def test_a_grep_reads_no_file_that_a_link_leads_out_to(
        self, session: Ish, tmp_path: Path
    ) -> None:
        """A search returns such a file, and the whole file of it is refused."""
        outside = tmp_path / "outside.inc"
        outside.write_text("PUMP_MAX outside\n")
        (session.path / "gen" / "link.inc").symlink_to(outside)
        found = session.grep("PUMP_MAX", under="gen")
        assert names(found, session) == ["gen/here.inc:1"]
        assert found.read == 1

    def test_a_file_of_no_tree_that_a_search_reads_does_not_pass(
        self, session: Ish, tmp_path: Path
    ) -> None:
        passes = session._in_reach(None)
        assert passes(session.path / "a" / "one.py")
        assert not passes(tmp_path / "other.py")

    def test_a_source_that_no_search_reads_does_not_pass(
        self, session: Ish, settings: Settings, monkeypatch
    ) -> None:
        """No link of the disk leads to it, so the tree alone decides."""
        file = bootstrap.index_dir(settings).resolve() / "trees/plant/docs/guide.md"
        assert session._in_reach(None)(file)
        monkeypatch.setattr(session, "_trees", lambda: [session.path])
        assert not session._in_reach(None)(file)

    def test_the_gate_of_a_server_decides_too(
        self, settings: Settings, session: Ish, project: Path
    ) -> None:
        served = Served([project / "gen"], Files())
        with Ish(project, settings=settings, served=served) as part:
            passes = part._in_reach(None)
            assert passes(project / "gen" / "here.inc")
            assert not passes(project / "a" / "one.py")


class TestTheLinesAroundAName:
    """What an answer of a client reads beside the results of a search."""

    def _found(self, session: Ish, query: str, count: int = 9, **narrowing):
        found = session.around_names(query, count, **narrowing)
        return [
            (display_path(e.chunk.path, session.path, session.files).as_posix(), e.text)
            for e in found
        ]

    def test_a_grepable_file_comes_before_those_of_the_index(
        self, session: Ish
    ) -> None:
        found = self._found(session, "what sets PUMP_MAX?")
        assert found[0] == ("gen/here.inc", "PUMP_MAX here")
        assert [path for path, _text in found] == [
            "gen/here.inc",
            "plant/gen/map.inc",
            "plant/gen/table.py",
            "a/one.py",
            "plant/docs/guide.md",
            "plant/docs/none.py",
        ]

    def test_a_chunk_says_where_the_lines_are(self, session: Ish) -> None:
        (entry,) = session.around_names("what sets pump_max?", 1, under="a")
        chunk = entry.chunk
        assert (chunk.start_line, chunk.end_line) == (1, 2)
        assert (chunk.kind, chunk.symbol, chunk.language) == (
            "lines",
            "pump_max",
            "python",
        )
        assert entry.score == 0.0

    def test_the_count_is_a_bound(self, session: Ish) -> None:
        assert len(self._found(session, "what sets PUMP_MAX?", 2)) == 2

    @pytest.mark.parametrize(
        ("query", "narrowing"),
        [
            ("PUMP_MAX", {"type": ["doc"]}),
            ("PUMP_MAX", {"lang": ["markdown"]}),
            ("PUMP_MAX type:doc", {}),
            ("PUMP_MAX under:plant/docs/guide.md", {}),
        ],
    )
    def test_the_filters_of_the_search_narrow_them(
        self, session: Ish, query: str, narrowing: dict
    ) -> None:
        found = self._found(session, query, **narrowing)
        assert [path for path, _text in found] == ["plant/docs/guide.md"]

    def test_a_query_with_no_name_reads_no_file(
        self, session: Ish, monkeypatch
    ) -> None:
        def refuse(*_args, **_options):
            raise AssertionError("the query names nothing")

        monkeypatch.setattr(Ish, "_grepping", refuse)
        assert self._found(session, "how does it start") == []

    def test_an_answer_goes_on_when_other_greps_take_the_time(
        self, session: Ish, monkeypatch, caplog
    ) -> None:
        from ish.application import excerpts

        monkeypatch.setattr(excerpts, "SECONDS", 0.01)
        session.grep("PUMP_MAX")
        greps = session._greps
        assert greps is not None
        until = time.monotonic() + 9
        with greps.turn(until), greps.turn(until):
            assert self._found(session, "what sets PUMP_MAX?") == []
        assert "Too many greps run now" in caplog.text

    def test_many_files_of_the_index_hide_no_grepable_file(
        self, session: Ish, monkeypatch
    ) -> None:
        """One grep of both ends at its most lines, in the order of the paths."""
        from ish.application import excerpts

        monkeypatch.setattr(excerpts, "MAX_LINES", 1)
        found = self._found(session, "what sets PUMP_MAX?")
        assert [path for path, _text in found] == ["gen/here.inc", "a/one.py"]

    def test_a_slow_listing_leaves_time_for_the_files_of_the_disk(
        self, session: Ish, monkeypatch
    ) -> None:
        """The listing took the whole time of the excerpts, and no file was read."""
        from ish.application import excerpts

        go = threading.Event()
        listing = FakeSource.listing

        def slow(self):
            assert go.wait(10)
            return listing(self)

        monkeypatch.setattr(FakeSource, "listing", slow)
        monkeypatch.setattr(excerpts, "SECONDS", 1.0)
        try:
            found = self._found(session, "what sets PUMP_MAX?")
            assert found[0] == ("gen/here.inc", "PUMP_MAX here")
        finally:
            go.set()

    def test_the_sources_of_a_search_carry_them(self, session: Ish) -> None:
        found = session.sources("what sets PUMP_MAX?", 2, excerpts=1)
        (entry,) = found.excerpts
        assert entry.text == "PUMP_MAX here"
        assert len(found.chunks) == 2
        assert session.sources("what sets PUMP_MAX?", 2).excerpts == ()

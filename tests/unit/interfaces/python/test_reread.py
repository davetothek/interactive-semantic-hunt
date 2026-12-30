"""Test how each session reads the lines of a source of a kept chat again."""

import os
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.files import Files
from ish.application.ports.chunk_source import ChunkSourceError, ChunkText, Sources
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from ish.interfaces.python.api import Ish
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import Settings


def _named(path: Path, start: int, end: int, symbol: str | None = None) -> Chunk:
    """Return a chunk as a kept chat names it: a path and lines, no text."""
    return Chunk(path, "", "", "", symbol, start, end)


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "docs").mkdir(parents=True)
    (root / "src.py").write_text("import os\n\n\ndef alpha():\n    return 1\n")
    (root / "docs" / "part.adoc").write_text("|===\n| REG | 0x10\n|===\n")
    (root / "docs" / "spec.adoc").write_text(
        "= Spec\n\n== Registers\n\ninclude::part.adoc[]\n"
    )
    return root


class TestIshRereadsTheFile:
    def test_the_lines_come_from_the_file_with_the_time_it_changed(
        self, tree: Path
    ) -> None:
        os.utime(tree / "src.py", (100.0, 100.0))
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(_named(tree / "src.py", 4, 5, "alpha"))
        assert again.text == "def alpha():\n    return 1\n"
        assert again.changed == 100.0
        assert again.reason == ""

    def test_a_section_shows_the_rows_its_includes_bring(self, tree: Path) -> None:
        """The lines are read as the index parses them, as an answer reads them."""
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(_named(tree / "docs" / "spec.adoc", 3, 5))
        assert again.text is not None and "| REG | 0x10" in again.text

    def test_a_file_that_is_gone_says_so(self, tree: Path) -> None:
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(_named(tree / "gone.py", 1, 2))
        assert again.text is None
        assert again.path is None
        assert again.reason == "gone.py is gone from the tree."

    def test_lines_past_the_end_say_so(self, tree: Path) -> None:
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(_named(tree / "src.py", 40, 42))
        assert again.text is None
        assert again.reason == "src.py has no lines 40-42 now."

    def test_a_file_that_cannot_be_read_says_why(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refused(self: Files, path: Path) -> None:
            raise PermissionError("no access")

        monkeypatch.setattr(Files, "stamp", refused)
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(_named(tree / "src.py", 4, 5))
        assert again.text is None
        assert again.reason == "Cannot read src.py: no access"


class Server:
    """A chunk source that answers ``sources`` with what the test set."""

    def __init__(self, found: Sources | Exception) -> None:
        self.found = found
        self.calls: list[tuple] = []

    def sources(self, query, limit, *, lang=(), under="", type=(), label=()):
        self.calls.append((query, limit, under))
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def _remote(monkeypatch: pytest.MonkeyPatch, server: Server) -> RemoteIsh:
    monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: server)
    return RemoteIsh(Settings(remote="https://docs.example.invalid/mcp"))


SECTION = Chunk(Path("specs/docs/clock.adoc"), "", "section", "asciidoc", "Clock", 4, 9)


class TestRemoteIshAsksTheServer:
    def test_the_chunk_with_the_same_path_and_lines_gives_the_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        other = Chunk(SECTION.path, "", "section", "asciidoc", "Clock", 10, 12)
        server = Server(
            Sources(
                (ChunkText(other, 0.9, "later"), ChunkText(SECTION, 0.8, "the clock")),
                (),
            )
        )
        session = _remote(monkeypatch, server)
        again = session.reread(_named(SECTION.path, 4, 9, "Clock"))
        assert again.text == "the clock"
        assert again.path == SECTION.path
        assert again.changed is None
        # One search of that file alone, by the name of the source.
        assert server.calls == [("Clock", 50, "specs/docs/clock.adoc")]

    def test_a_source_the_server_no_longer_holds_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = _remote(monkeypatch, Server(Sources((), ())))
        again = session.reread(_named(SECTION.path, 4, 9))
        assert again.text is None
        assert again.reason == (
            "The server holds no lines 4-9 of specs/docs/clock.adoc now."
        )
        # The server answered, so the next read waits for no failure.
        assert not again.down

    def test_a_server_that_fails_says_why(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = Server(ChunkSourceError("401: run ish remote login"))
        session = _remote(monkeypatch, server)
        again = session.reread(_named(SECTION.path, 4, 9))
        assert again.text is None
        assert again.reason == "The server did not answer: 401: run ish remote login"
        # The window stops its reads ahead on this failure.
        assert again.down
        # The name of the file is the query when the source has no name.
        assert server.calls[0][0] == "clock.adoc"


class TestAKeptSourceOutsideTheTreeIsNotRead:
    """A kept chat is a file anyone may write. Its paths read any file.

    A chat that named /etc/passwd, or a path with ``..`` out of the tree,
    showed that file in the window, with an Open button. ``readable()``
    decides, and its tests in ``tests/unit/application/test_files.py``
    cover each kind of path. Here the session reads nothing it refuses.
    """

    def test_a_refused_path_reads_nothing(self, tree: Path, tmp_path: Path) -> None:
        secret = tmp_path / "outside" / "secret.md"
        secret.parent.mkdir()
        secret.write_text("the secret\n")
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            for path in (tree / ".." / "outside" / "secret.md", Path("/etc/hostname")):
                again = session.reread(_named(path, 1, 2))
                assert again.text is None
                assert again.reason.endswith(" is outside the tree.")


class TestAKeptSourceOpensThePathItRead:
    """Open of a kept source opened a file that the window did not read.

    ``readable()`` takes each ``..`` out of a path before it reads. Open
    took the path as the kept chat wrote it, and the system follows a
    link before it takes ``..`` out. With ``lnk`` a link to a folder
    outside the tree, ``lnk/../secret.py`` read the file of the tree and
    opened the file beside the target of the link.
    """

    def test_the_path_that_read_is_the_path_that_opens(
        self, tree: Path, tmp_path: Path
    ) -> None:
        from ish.interfaces.conversation import kept_opening, read_kept

        outside = tmp_path / "outside"
        (outside / "dir").mkdir(parents=True)
        (outside / "secret.py").write_text("OUTSIDE = 1\n")
        (tree / "secret.py").write_text("def inside():\n    pass\n")
        (tree / "lnk").symlink_to(outside / "dir")
        kept = _named(tree / "lnk" / ".." / "secret.py", 1, 2, "inside")
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(kept)
            found = kept_opening(session, read_kept(session, kept, since=0.0))
        assert again.text == "def inside():\n    pass\n"
        assert again.path == tree / "secret.py"
        assert found.file == tree / "secret.py"


class TestATreeOnAServerGivesNoTime:
    """The stamp of a file of git or svn is no time, so a mark would mislead."""

    def test_a_file_of_a_mount_reads_with_no_time(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mount = tree / "docs"
        monkeypatch.setattr(Files, "roots", property(lambda self: (mount,)))
        monkeypatch.setattr(
            Files,
            "mount_of",
            lambda self, path: mount if mount in path.parents else None,
        )
        # The source of the mount gives a version, not a time.
        monkeypatch.setattr(Files, "stamp", lambda self, path: FileStamp(5, 1, "a1b2"))
        monkeypatch.setattr(Files, "read_bytes", lambda self, path: path.read_bytes())
        monkeypatch.setattr(Files, "name_of", lambda self, path: None)
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(_named(mount / "part.adoc", 1, 3))
        assert again.text is not None and "| REG | 0x10" in again.text
        assert again.changed is None


class TestManyFilesOfOneName:
    """A filter on the name alone let other README files fill the result."""

    def test_the_filter_names_the_whole_path(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wanted = Chunk(Path("specs/b/README.md"), "", "section", "markdown", "B", 1, 4)
        others = [
            ChunkText(
                Chunk(
                    Path(f"specs/{n}/README.md"), "", "section", "markdown", "B", 1, 4
                ),
                0.9,
                f"readme {n}",
            )
            for n in range(60)
        ]
        server = Server(Sources((*others, ChunkText(wanted, 0.5, "the b")), ()))
        session = _remote(monkeypatch, server)
        again = session.reread(_named(wanted.path, 1, 4, "B"))
        assert again.text == "the b"
        assert server.calls == [("B", 50, "specs/b/README.md")]


class TestAPathThatUnderRefusesNamesItsDirectory:
    """`under` takes no pattern, and a file name may hold a character of one."""

    def test_the_filter_names_the_deepest_directory_it_takes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wanted = Chunk(Path("lib/a*b/x.cpp"), "", "function", "cpp", "go", 1, 4)
        server = Server(Sources((ChunkText(wanted, 0.5, "the go"),), ()))
        session = _remote(monkeypatch, server)
        again = session.reread(_named(wanted.path, 1, 4, "go"))
        assert again.text == "the go"
        assert server.calls == [("go", 50, "lib")]


class TestAFileThatNobodyCanOpen:
    """A stamp needs no right to read the file, so a stamp alone does not tell."""

    def test_the_reason_is_the_one_of_the_read(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refused(self: Files, path: Path, most: int | None = None) -> bytes:
            raise PermissionError("no access")

        monkeypatch.setattr(Files, "read_bytes", refused)
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as session:
            again = session.reread(_named(tree / "src.py", 4, 5))
        assert again.text is None
        assert again.reason == "Cannot read src.py: no access"

"""Test the Scan use case with a fake parser."""

import inspect
import os
import zlib
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.files import Files
from ish.application.globs import SourceGlobs
from ish.application.ports.parser import ParseError, ParserUnavailable
from ish.application.scan import Scan, _is
from ish.domain.chunk import Chunk
from ish.domain.stamp import FileStamp
from tests.read_only import needs_modes


class FakeParser:
    """Return one chunk per file, recording every call for assertions."""

    language = "python"
    suffixes = frozenset({".py"})

    def __init__(self) -> None:
        self.calls: list[tuple[Path, str]] = []

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Record the call and return a single module-level chunk."""
        self.calls.append((path, source))
        return [
            Chunk(
                path=path,
                text=source,
                kind="module",
                language="python",
                symbol=None,
                start_line=1,
                end_line=source.count("\n") or 1,
            )
        ]


@pytest.fixture()
def fake_parser() -> FakeParser:
    return FakeParser()


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Create a small project tree for discovery tests.

    Layout::

        root/
        ├── foo.py
        ├── nested/
        │   └── bar.py
        ├── .git/
        │   └── hooks.py       (ignored)
        ├── __pycache__/
        │   └── cached.pyc     (ignored)
        ├── .venv/
        │   └── lib.py          (ignored)
        └── readme.txt          (not Python)
    """
    (tmp_path / "foo.py").write_text("x = 1\n")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "bar.py").write_text("y = 2\n")

    # Ignored directories.
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "hooks.py").write_text("z = 3\n")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "cached.pyc").write_text("")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "lib.py").write_text("a = 4\n")

    # Non-Python file.
    (tmp_path / "readme.txt").write_text("hello\n")

    return tmp_path


class TestRecursiveDiscovery:
    """Verify that Scan finds .py files in nested directories."""

    def test_finds_all_py_files(self, fake_parser: FakeParser, project: Path) -> None:
        scanner = Scan(parsers=[fake_parser])
        scanner.run(project)
        parsed_names = sorted(p.name for p, _ in fake_parser.calls)
        assert parsed_names == ["bar.py", "foo.py"]

    def test_returns_chunks(self, fake_parser: FakeParser, project: Path) -> None:
        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(project)
        assert len(chunks) == 2


class TestIgnoredDirectories:
    """Verify that .git, .venv, venv, and __pycache__ are skipped."""

    def test_git_ignored(self, fake_parser: FakeParser, project: Path) -> None:
        scanner = Scan(parsers=[fake_parser])
        scanner.run(project)
        parsed_paths = [p for p, _ in fake_parser.calls]
        assert not any("hooks.py" in str(p) for p in parsed_paths)

    def test_venv_ignored(self, fake_parser: FakeParser, project: Path) -> None:
        scanner = Scan(parsers=[fake_parser])
        scanner.run(project)
        parsed_paths = [p for p, _ in fake_parser.calls]
        assert not any("lib.py" in str(p) for p in parsed_paths)

    def test_pycache_ignored(self, fake_parser: FakeParser, project: Path) -> None:
        scanner = Scan(parsers=[fake_parser])
        scanner.run(project)
        parsed_paths = [p for p, _ in fake_parser.calls]
        assert not any("cached" in str(p) for p in parsed_paths)


class TestTheDocsOfATree:
    """Verify that a doc that says what a tree holds is no file of the tree."""

    @pytest.mark.parametrize("anchored", [True, False])
    def test_no_doc_gives_a_chunk(self, tmp_path: Path, anchored: bool) -> None:
        kept = [".ish/notes.py", ".ish/about.py", "about/a.py", "x.ish/about/a.py"]
        docs = [".ish/about/a.py", ".ish/about/board/b.py", "in/.ish/about/c.py"]
        for name in (*kept, *docs):
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text("x = 1\n")
        scanner = Scan(
            parsers=[FakeParser()],
            include=[r".*"],
            root=tmp_path,
            anchor=tmp_path if anchored else None,
        )

        found = {c.path.relative_to(tmp_path).as_posix() for c in scanner.run(tmp_path)}

        assert found == set(kept)
        # A run drops the chunks of a file that the scan does not accept.
        assert not any(scanner.accepts(tmp_path / name) for name in docs)
        assert not scanner.accepts(Path(".ish/about/a.py"))

    def test_the_doc_of_the_whole_tree_gives_none(self, tmp_path: Path) -> None:
        from ish.adapters.parser.markdown import markdown_parser

        for name in (".ish/about.md", ".ish/notes.md"):
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_text("# Title\n\nWords.\n")

        chunks = Scan(parsers=[markdown_parser()]).run(tmp_path)

        assert {chunk.path.name for chunk in chunks} == {"notes.md"}


class TestChunkAggregation:
    """Verify that chunks from multiple files are collected together."""

    def test_aggregates_all(self, fake_parser: FakeParser, project: Path) -> None:
        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(project)
        paths = {c.path.name for c in chunks}
        assert paths == {"foo.py", "bar.py"}


class TestSingleFile:
    """Verify that Scan works when given a single file instead of a directory."""

    def test_single_py_file(self, fake_parser: FakeParser, tmp_path: Path) -> None:
        f = tmp_path / "single.py"
        f.write_text("pass\n")
        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(f)
        assert len(chunks) == 1

    def test_single_non_py_file(self, fake_parser: FakeParser, tmp_path: Path) -> None:
        f = tmp_path / "data.txt"
        f.write_text("hello\n")
        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(f)
        assert len(chunks) == 0


class TestUnreadableFile:
    """Verify that unreadable files are skipped with a warning."""

    def test_skips_unreadable_file(
        self,
        fake_parser: FakeParser,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        f = tmp_path / "secret.py"
        f.write_text("x = 1\n")
        f.chmod(0o000)

        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(tmp_path)
        # Restore permissions for cleanup.
        f.chmod(0o644)

        assert len(chunks) == 0
        err = capsys.readouterr().err
        assert "could not be read" in err


class TestNonUtf8File:
    """Verify that a non-UTF-8 file is skipped with a warning."""

    def test_skips_non_utf8_file(
        self,
        fake_parser: FakeParser,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        good = tmp_path / "good.py"
        good.write_text("x = 1\n")
        bad = tmp_path / "latin1.py"
        bad.write_bytes(b"# caf\xe9\n")

        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(tmp_path)

        assert {c.path.name for c in chunks} == {"good.py"}
        err = capsys.readouterr().err
        assert "could not be read" in err


class TestEncodings:
    """Verify that a file that is not UTF-8 reads in the configured encodings."""

    def test_reads_a_file_in_the_first_encoding_that_fits(
        self, fake_parser: FakeParser, tmp_path: Path
    ) -> None:
        legacy = tmp_path / "legacy.py"
        legacy.write_bytes("# ウォッチドッグ\r\nx = 1\r\n".encode("shift_jis"))
        nordic = tmp_path / "nordic.py"
        nordic.write_bytes("# café\n".encode("cp1252"))

        scanner = Scan(parsers=[fake_parser], encodings=("shift_jis", "cp1252"))

        assert scanner.parse_file(legacy)[0].text == "# ウォッチドッグ\nx = 1\n"
        assert scanner.parse_file(nordic)[0].text == "# café\n"

    def test_reads_a_utf16_file_with_a_byte_order_mark(
        self, fake_parser: FakeParser, tmp_path: Path
    ) -> None:
        wide = tmp_path / "wide.py"
        wide.write_bytes("x = 'ø'\n".encode("utf-16"))

        chunks = Scan(parsers=[fake_parser]).parse_file(wide)

        assert chunks is not None and chunks[0].text == "x = 'ø'\n"

    def test_a_file_no_encoding_reads_is_unreadable(
        self,
        fake_parser: FakeParser,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        bad = tmp_path / "latin1.py"
        bad.write_bytes("# café\n".encode("cp1252"))

        chunks = Scan(parsers=[fake_parser], encodings=("shift_jis",)).run(tmp_path)

        assert chunks == []
        assert "could not be read" in capsys.readouterr().err

    def test_an_unknown_encoding_stops_the_scan_before_the_walk(
        self, fake_parser: FakeParser
    ) -> None:
        with pytest.raises(ValueError, match="'cp-1252'"):
            Scan(parsers=[fake_parser], encodings=("cp-1252",))


class TestSyntaxErrorFile:
    """Verify that a parse failure is reported and skipped."""

    class RaisingParser(FakeParser):
        """Raise ``ParseError`` for one file, parse the rest."""

        def parse(self, path: Path, source: str) -> Sequence[Chunk]:
            if path.name == "bad.py":
                raise ParseError("invalid syntax")
            return super().parse(path, source)

    def test_skips_and_reports(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "good.py").write_text("x = 1\n")
        (tmp_path / "bad.py").write_text("def broken(:\n")

        scanner = Scan(parsers=[self.RaisingParser()])
        chunks = scanner.run(tmp_path)

        assert {c.path.name for c in chunks} == {"good.py"}
        err = capsys.readouterr().err
        assert "could not be parsed" in err


class TestAParserThatCannotRunNow:
    """A missing extra is no fault of the file, so the file is not marked read."""

    class Unavailable(FakeParser):
        def parse(self, path: Path, source: str) -> Sequence[Chunk]:
            raise ParserUnavailable("The pdf extra is not installed.")

    def test_the_file_is_unread_and_asked_about_again(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "a.py").write_text("x = 1\n")
        scanner = Scan(parsers=[self.Unavailable()])
        assert scanner.parse_file(tmp_path / "a.py") is None
        assert scanner.run(tmp_path) == []
        assert "could not be read" in capsys.readouterr().err


class TestAParserThatFailsInAnyWay:
    """One file that broke its parser ended the run, and every other file with it.

    A YAML date of month 13 raised ``ValueError``, a deep expression
    raised ``RecursionError``, and a damaged package raised ``zlib.error``.
    """

    class Failing(FakeParser):
        """Raise *error* for ``bad.py``, and parse any other file."""

        def __init__(self, error: BaseException) -> None:
            super().__init__()
            self._error = error

        def parse(self, path: Path, source: str) -> Sequence[Chunk]:
            if path.name == "bad.py":
                raise self._error
            return super().parse(path, source)

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for name in ("aaa.py", "bad.py", "zzz.py"):
            (tmp_path / name).write_text("x = 1\n")
        return tmp_path

    @pytest.mark.parametrize(
        ("error", "said"),
        [
            (ValueError("month must be in 1..12"), "ValueError: month must be"),
            (RecursionError("too deep"), "RecursionError: too deep"),
            (AssertionError("a defect"), "AssertionError: a defect"),
            (zlib.error("invalid distance"), "error: invalid distance"),
        ],
    )
    def test_the_file_counts_as_unparsed_and_the_run_goes_on(
        self, tree: Path, caplog, error: Exception, said: str
    ) -> None:
        scanner = Scan(parsers=[self.Failing(error)])
        with caplog.at_level("INFO", logger="ish"):
            chunks = scanner.run(tree)
        assert [c.path.name for c in chunks] == ["aaa.py", "zzz.py"]
        assert "1 file(s) could not be parsed" in caplog.text
        assert f"Cannot parse {tree / 'bad.py'}: {said}" in caplog.text

    def test_the_file_was_read_and_holds_nothing(self, tree: Path) -> None:
        """An empty answer, not None, so the index stamps the file."""
        scanner = Scan(parsers=[self.Failing(RecursionError())])
        assert scanner.parse_file(tree / "bad.py") == ()

    def test_the_traceback_is_kept_for_a_debug_log(self, tree: Path, caplog) -> None:
        """A parser with a defect, such as a plugin, is found by it."""
        scanner = Scan(parsers=[self.Failing(ValueError("x"))])
        with caplog.at_level("DEBUG", logger="ish"):
            scanner.parse_file(tree / "bad.py")
        assert "Traceback" in caplog.text

    def test_a_file_the_parser_could_not_open_is_asked_about_again(
        self, tree: Path, caplog
    ) -> None:
        """An error of the disk or of a server says nothing about the file."""
        scanner = Scan(parsers=[self.Failing(PermissionError("denied"))])
        with caplog.at_level("INFO", logger="ish"):
            assert scanner.parse_file(tree / "bad.py") is None
        assert "Cannot parse" in caplog.text

    def test_a_shortage_of_memory_says_nothing_about_the_file(
        self, tree: Path, caplog
    ) -> None:
        """None, not an empty answer, so the index keeps the chunks it has."""
        scanner = Scan(parsers=[self.Failing(MemoryError())])
        with caplog.at_level("INFO", logger="ish"):
            assert scanner.parse_file(tree / "bad.py") is None
            assert [c.path.name for c in scanner.run(tree)] == ["aaa.py", "zzz.py"]
        assert "short of memory" in caplog.text
        assert "1 file(s) could not be read" in caplog.text

    def test_a_shortage_of_memory_in_the_read_is_the_same(
        self, tree: Path, monkeypatch
    ) -> None:
        scanner = Scan(parsers=[FakeParser()])

        def short(*_args: object) -> None:
            raise MemoryError

        monkeypatch.setattr(Files, "read_stamped", short)
        assert scanner.parse_file(tree / "bad.py") is None

    def test_an_interrupt_stops_the_run(self, tree: Path) -> None:
        scanner = Scan(parsers=[self.Failing(KeyboardInterrupt())])
        with pytest.raises(KeyboardInterrupt):
            scanner.run(tree)


class TestAFileThatIsTooLargeToRead:
    """Verify a file past the bound of a read keeps its name, and stops no run."""

    class Whole(FakeParser):
        """A parser that gives the one chunk of a file from its head."""

        def whole(self, path: Path, source: str) -> Chunk:
            return Chunk(path, source, "file", "python", path.name, 1, 1)

    @pytest.fixture(autouse=True)
    def _small(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("ish.application.scan.MAX_TEXT_BYTES", 100)
        monkeypatch.setattr("ish.application.files.HEAD_BYTES", 10)

    def test_it_is_one_chunk_with_the_head_of_its_text(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "large.py").write_text("0123456789" * 50)
        (tmp_path / "small.py").write_text("x = 1\n")
        parser = self.Whole()
        chunks = Scan(parsers=[parser]).run(tmp_path)
        assert [(c.symbol, c.text) for c in chunks] == [
            ("large.py", "0123456789"),
            (None, "x = 1\n"),
        ]
        assert [path.name for path, _ in parser.calls] == ["small.py"]
        printed = capsys.readouterr().err
        assert "large.py is indexed as one chunk. The file holds 500 bytes" in printed
        assert "skipped" not in printed

    @pytest.mark.parametrize("lead", range(4))
    def test_a_cut_inside_a_character_leaves_the_text_before_it(
        self, tmp_path: Path, lead: int
    ) -> None:
        text = "a" * lead + "\U0001f600" * 50
        (tmp_path / "large.py").write_text(text, encoding="utf-8")
        scan = Scan(parsers=[self.Whole()], encodings=("latin-1",))
        (chunk,) = scan.run(tmp_path)
        assert chunk.text == text[: lead + (10 - lead) // 4]

    def test_a_text_in_another_encoding_is_read_in_it(self, tmp_path: Path) -> None:
        (tmp_path / "large.py").write_bytes("é".encode("latin-1") * 200)
        scan = Scan(parsers=[self.Whole()], encodings=("latin-1",))
        (chunk,) = scan.run(tmp_path)
        assert chunk.text == "é" * 10

    @pytest.mark.parametrize("data", [b"x" * 101, b"\xff" * 101])
    def test_a_file_with_no_text_to_show_is_named_with_its_size(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], data: bytes
    ) -> None:
        (tmp_path / "large.py").write_bytes(data)
        parser = FakeParser() if data.startswith(b"x") else self.Whole()
        assert Scan(parsers=[parser]).run(tmp_path) == []
        assert "large.py is not indexed. The file holds 101" in capsys.readouterr().err

    def test_a_text_is_never_decoded_whole(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One emoji makes a text take four bytes for each character."""
        (tmp_path / "large.py").write_text("\U0001f600" + "a" * 200, encoding="utf-8")
        sizes: list[int] = []

        def decode(raw: bytes, encodings: Sequence[str]) -> str:
            sizes.append(len(raw))
            return raw.decode()

        monkeypatch.setattr("ish.application.scan.decode", decode)
        (chunk,) = Scan(parsers=[self.Whole()]).run(tmp_path)
        assert chunk.text == "\U0001f600aaaaaa"
        assert max(sizes) <= 10

    def test_a_file_of_bytes_has_the_bound_of_a_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("ish.application.files.MAX_FILE_BYTES", 200)
        (tmp_path / "at.pptx").write_bytes(b"x" * 200)
        (tmp_path / "past.pptx").write_bytes(b"x" * 201)
        parser = TestAFileThatIsNotText.Bytes()
        Scan(parsers=[parser]).run(tmp_path)
        assert parser.data == [b"x" * 200]

    def test_it_is_stamped(self, tmp_path: Path) -> None:
        target = tmp_path / "large.py"
        target.write_text("x" * 101)
        scan = Scan(parsers=[self.Whole()])
        assert scan.parse_file(target) != ()
        assert scan.parsed_stamp() == scan.stamps([target])[target]


class TestHalvesOfACharacter:
    """A title with an emoji ended the index run of its whole tree.

    ``json.dumps`` writes an emoji as two escapes, and PyYAML reads them as
    two halves that UTF-8 cannot hold. The hash of the chunk then raised
    ``UnicodeEncodeError``.
    """

    class Halves(FakeParser):
        """Name each chunk by a symbol with an emoji in two halves."""

        def parse(self, path: Path, source: str) -> Sequence[Chunk]:
            (chunk,) = super().parse(path, source)
            named = replace(chunk, symbol="go \ud83d\ude80", text="half \ud83d")
            return [chunk, named]

    def test_each_chunk_can_be_stored(self, tmp_path: Path) -> None:
        file = tmp_path / "a.py"
        file.write_text("x = 1\n")
        chunks = Scan(parsers=[self.Halves()]).parse_file(file)
        assert chunks is not None
        assert [(c.symbol, c.text) for c in chunks] == [
            (None, "x = 1\n"),
            ("go \N{ROCKET}", "half \N{REPLACEMENT CHARACTER}"),
        ]

    def test_a_scan_reads_a_file_whose_name_is_not_utf8(self, tmp_path: Path) -> None:
        """A scan stores nothing, so it needs no name that a database holds."""
        path = tmp_path / os.fsdecode(b"caf\xe9.py")
        try:
            path.write_text("pass\n")
        except (OSError, UnicodeError):
            pytest.skip("The file system takes no name that is not UTF-8")
        parser = FakeParser()
        assert Scan(parsers=[parser]).parse_file(path) is not None
        assert parser.calls == [(path, "pass\n")]


class TestParserRouting:
    """Verify that files reach the parser that claims their suffix."""

    class AdocParser(FakeParser):
        """Claim ``.adoc`` files."""

        language = "asciidoc"
        suffixes = frozenset({".adoc"})

    def test_routes_by_suffix(self, tmp_path: Path) -> None:
        py_parser = FakeParser()
        adoc_parser = self.AdocParser()
        (tmp_path / "app.py").write_text("pass\n")
        (tmp_path / "spec.adoc").write_text("= Title\n")
        (tmp_path / "notes.txt").write_text("plain\n")

        scanner = Scan(parsers=[py_parser, adoc_parser])
        chunks = scanner.run(tmp_path)

        assert [p.name for p, _ in py_parser.calls] == ["app.py"]
        assert [p.name for p, _ in adoc_parser.calls] == ["spec.adoc"]
        assert len(chunks) == 2

    def test_duplicate_suffix_names_both_languages(self) -> None:
        """The error must say which parsers clash and how to resolve it."""

        class Header(FakeParser):
            language = "cpp"
            suffixes = frozenset({".py"})

        with pytest.raises(ValueError) as exc_info:
            Scan(parsers=[FakeParser(), Header()])

        message = str(exc_info.value)
        assert "'python'" in message
        assert "'cpp'" in message
        assert "'.py'" in message
        assert "languages" in message


class TestSymlinkedDirectory:
    """Verify that directory symlinks are not followed."""

    def test_ancestor_symlink_no_duplicates(
        self, fake_parser: FakeParser, tmp_path: Path
    ) -> None:
        (tmp_path / "app.py").write_text("pass\n")
        (tmp_path / "loop").symlink_to(tmp_path, target_is_directory=True)

        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(tmp_path)

        assert len(chunks) == 1

    def test_a_junction_is_skipped_as_a_link(
        self, fake_parser: FakeParser, tmp_path: Path, monkeypatch
    ) -> None:
        # A junction of Windows is a directory, and no link to
        # is_symlink(). Here a plain directory stands for one.
        (tmp_path / "app.py").write_text("pass\n")
        junction = tmp_path / "joined"
        junction.mkdir()
        (junction / "app.py").write_text("pass\n")
        monkeypatch.setattr(Path, "is_junction", lambda path: path == junction)

        scanner = Scan(parsers=[fake_parser])

        assert scanner.discover(tmp_path) == [tmp_path / "app.py"]

    def test_symlinked_file_still_scanned(
        self, fake_parser: FakeParser, tmp_path: Path
    ) -> None:
        real = tmp_path / "real.py"
        real.write_text("pass\n")
        (tmp_path / "alias.py").symlink_to(real)

        scanner = Scan(parsers=[fake_parser])
        chunks = scanner.run(tmp_path)

        assert len(chunks) == 2


class TestUnreadableDirectory:
    """Verify that unreadable directories are skipped without crashing."""

    def test_skips_unreadable_directory(
        self, fake_parser: FakeParser, tmp_path: Path
    ) -> None:
        (tmp_path / "readable").mkdir()
        (tmp_path / "readable" / "a.py").write_text("pass\n")

        secret = tmp_path / "secret"
        secret.mkdir()
        (secret / "b.py").write_text("pass\n")
        secret.chmod(0o000)

        scanner = Scan(parsers=[fake_parser])
        scanner.run(tmp_path)

        # Restore permissions for cleanup
        secret.chmod(0o755)

        parsed_names = [p.name for p, _ in fake_parser.calls]
        assert "a.py" in parsed_names
        assert "b.py" not in parsed_names


class TestVenvDirectory:
    """Verify that a plain 'venv/' directory is also ignored."""

    def test_venv_ignored(self, fake_parser: FakeParser, tmp_path: Path) -> None:
        (tmp_path / "venv").mkdir()
        (tmp_path / "venv" / "activate.py").write_text("pass\n")
        (tmp_path / "app.py").write_text("pass\n")

        scanner = Scan(parsers=[fake_parser])
        scanner.run(tmp_path)

        parsed_names = [p.name for p, _ in fake_parser.calls]
        assert "activate.py" not in parsed_names
        assert "app.py" in parsed_names


class TestConfigurableIgnores:
    """Verify that the caller chooses which directory names to skip."""

    def test_custom_ignore_list(self, fake_parser: FakeParser, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("pass\n")
        (tmp_path / "build").mkdir()
        (tmp_path / "build" / "gen.py").write_text("pass\n")

        scanner = Scan(parsers=[fake_parser], ignored_dirs=["build"])
        scanner.run(tmp_path)

        parsed = [p.name for p, _ in fake_parser.calls]
        assert parsed == ["app.py"]

    def test_custom_list_replaces_defaults(
        self, fake_parser: FakeParser, tmp_path: Path
    ) -> None:
        """A caller-supplied list is the whole list, not an addition."""
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "hook.py").write_text("pass\n")

        scanner = Scan(parsers=[fake_parser], ignored_dirs=["build"])
        scanner.run(tmp_path)

        assert [p.name for p, _ in fake_parser.calls] == ["hook.py"]

    def test_empty_falls_back_to_defaults(
        self, fake_parser: FakeParser, tmp_path: Path
    ) -> None:
        (tmp_path / "__pycache__").mkdir()
        (tmp_path / "__pycache__" / "c.py").write_text("pass\n")
        (tmp_path / "app.py").write_text("pass\n")

        scanner = Scan(parsers=[fake_parser])
        scanner.run(tmp_path)

        assert [p.name for p, _ in fake_parser.calls] == ["app.py"]


class TestPathFilters:
    """Verify the include and exclude regular expressions."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "app.py").write_text("pass\n")
        (tmp_path / "app_test.py").write_text("pass\n")
        vendor = tmp_path / "vendor" / "lib"
        vendor.mkdir(parents=True)
        (vendor / "third.py").write_text("pass\n")
        generated = tmp_path / "gen"
        generated.mkdir()
        (generated / "api_pb2.py").write_text("pass\n")
        return tmp_path

    def _names(self, tree: Path, **kwargs) -> list[str]:
        scanner = Scan(parsers=[FakeParser()], root=tree, **kwargs)
        return sorted(p.name for p in scanner.discover(tree))

    def test_no_filter_takes_everything(self, tree: Path) -> None:
        assert self._names(tree) == [
            "api_pb2.py",
            "app.py",
            "app_test.py",
            "third.py",
        ]

    def test_exclude_a_directory(self, tree: Path) -> None:
        found = self._names(tree, exclude=["/vendor/"])
        assert "third.py" not in found
        assert "app.py" in found

    def test_exclude_a_suffix_pattern(self, tree: Path) -> None:
        found = self._names(tree, exclude=[r"_pb2\.py$"])
        assert "api_pb2.py" not in found

    def test_several_excludes_all_apply(self, tree: Path) -> None:
        found = self._names(tree, exclude=["/vendor/", r"_test\.py$"])
        assert found == ["api_pb2.py", "app.py"]

    def test_include_restricts_to_matches(self, tree: Path) -> None:
        assert self._names(tree, include=[r"gen/"]) == ["api_pb2.py"]

    def test_include_accepts_any_of_the_patterns(self, tree: Path) -> None:
        found = self._names(tree, include=[r"gen/", r"app\.py$"])
        assert found == ["api_pb2.py", "app.py"]

    def test_exclude_beats_include(self, tree: Path) -> None:
        """The safer rule wins, so a mistake keeps a file out."""
        found = self._names(tree, include=[r".*\.py$"], exclude=["/vendor/"])
        assert "third.py" not in found

    def test_regex_alternation(self, tree: Path) -> None:
        """A case a glob cannot express."""
        found = self._names(tree, exclude=[r"(_test|_pb2)\.py$"])
        assert found == ["app.py", "third.py"]

    def test_a_single_file_root_is_filtered_too(self, tree: Path) -> None:
        scanner = Scan(parsers=[FakeParser()], exclude=[r"_test\.py$"])
        assert scanner.discover(tree / "app_test.py") == []

    def test_accepts_agrees_with_discovery(self, tree: Path) -> None:
        """Pruning relies on this, so the two must never disagree."""
        scanner = Scan(parsers=[FakeParser()], exclude=["/vendor/"], root=tree)
        found = set(scanner.discover(tree))
        for path in tree.rglob("*.py"):
            assert scanner.accepts(path) == (path in found), path

    def test_invalid_regex_names_the_option(self) -> None:
        with pytest.raises(ValueError, match="'exclude'"):
            Scan(parsers=[FakeParser()], exclude=["(unclosed"])


class TestSourceGlobs:
    """The globs of a source match from its root, whatever the scan root is."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for name in ("app.py", "docs/a.py", "docs/old/b.py", "regs/r.py"):
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text("pass\n")
        return tmp_path

    def _names(self, tree: Path, root: Path | None = None, **kwargs) -> list[str]:
        include = tuple(kwargs.pop("source_include", ()))
        exclude = tuple(kwargs.pop("source_exclude", ()))
        scanner = Scan(
            parsers=[FakeParser()],
            root=root or tree,
            sources=[SourceGlobs(tree, include, exclude)],
            **kwargs,
        )
        found = scanner.discover(root or tree)
        return sorted(p.relative_to(tree).as_posix() for p in found)

    def test_an_include_glob_keeps_only_what_it_names(self, tree: Path) -> None:
        found = self._names(tree, source_include=["docs/**", "regs"])
        assert found == ["docs/a.py", "docs/old/b.py", "regs/r.py"]

    def test_an_exclude_glob_adds_to_the_exclude_patterns(self, tree: Path) -> None:
        found = self._names(tree, exclude=["/regs/"], source_exclude=["**/old/**"])
        assert found == ["app.py", "docs/a.py"]

    def test_an_include_glob_replaces_the_include_patterns(self, tree: Path) -> None:
        found = self._names(tree, include=[r"app\.py$"], source_include=["docs/*.py"])
        assert found == ["docs/a.py"]

    def test_a_source_with_only_exclude_globs_keeps_the_include_patterns(
        self, tree: Path
    ) -> None:
        found = self._names(tree, include=[r"docs/"], source_exclude=["docs/old"])
        assert found == ["docs/a.py"]

    def test_a_scan_of_a_folder_matches_from_the_source(self, tree: Path) -> None:
        found = self._names(tree, tree / "docs", source_exclude=["docs/old"])
        assert found == ["docs/a.py"]

    def test_a_path_in_no_source_keeps_the_plain_rules(self, tmp_path: Path) -> None:
        scanner = Scan(
            parsers=[FakeParser()],
            sources=[SourceGlobs(tmp_path / "x", (), ("**/b.py",))],
        )
        assert scanner.accepts(tmp_path / "b.py")
        assert not scanner.accepts(tmp_path / "x" / "b.py")

    def test_an_empty_glob_names_the_option(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="'source_exclude'"):
            Scan(parsers=[FakeParser()], sources=[SourceGlobs(tmp_path, (), ("/",))])


class TestAScanAboveTheSourcesAppliesTheirGlobs:
    """A scan of the folder that holds several sources read each one whole.

    ish-daemon refreshes /docs, which holds three sources, before it
    refreshes each source. That pass wrote back the 4,869 chunks of the
    files the sources exclude, and the pass of each source pruned them
    again, every 30 s.
    """

    def test_each_source_applies_its_own_globs(self, tmp_path: Path) -> None:
        for name in ("hw/keep.py", "hw/old/a.py", "sw/keep.py", "sw/gen/b.py"):
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text("pass\n")
        scanner = Scan(
            parsers=[FakeParser()],
            root=tmp_path,
            sources=[
                SourceGlobs(tmp_path / "hw", (), ("old/**",)),
                SourceGlobs(tmp_path / "sw", (), ("gen",)),
            ],
        )
        found = sorted(
            p.relative_to(tmp_path).as_posix() for p in scanner.discover(tmp_path)
        )
        assert found == ["hw/keep.py", "sw/keep.py"]

    def test_the_innermost_source_decides(self, tmp_path: Path) -> None:
        scanner = Scan(
            parsers=[FakeParser()],
            sources=[
                SourceGlobs(tmp_path, (), ("inner/a.py",)),
                SourceGlobs(tmp_path / "inner", (), ("b.py",)),
            ],
        )
        assert scanner.accepts(tmp_path / "inner" / "a.py")
        assert not scanner.accepts(tmp_path / "inner" / "b.py")


class TestFiltersJudgeFromTheCheckout:
    """Verify a tree is not rejected for where it sits.

    A worktree lives under .claude/worktrees/, and the config of the
    repository keeps .claude out of the main index. The same config
    serves the worktree, whose own files must still be indexed. The
    patterns are judged from the top of the checkout, so a pattern that
    names a directory of the tree still matches when that tree is the
    one scanned.
    """

    @pytest.fixture()
    def checkout(self, tmp_path: Path) -> Path:
        """A worktree checkout, under the directory the config ignores."""
        top = tmp_path / ".claude" / "worktrees" / "wt"
        src = top / "src"
        (src / "pkg").mkdir(parents=True)
        (src / "app.py").write_text("pass\n")
        (src / "pkg" / "deep.py").write_text("pass\n")
        (top / ".claude").mkdir()
        (top / ".claude" / "hidden.py").write_text("pass\n")
        (src / "vendor").mkdir()
        (src / "vendor" / "lib.py").write_text("pass\n")
        return top

    def _names(self, checkout: Path, root: Path, **kwargs) -> list[str]:
        scanner = Scan(parsers=[FakeParser()], root=root, anchor=checkout, **kwargs)
        return sorted(p.name for p in scanner.discover(root))

    def test_an_ignored_name_above_the_checkout_rejects_nothing(
        self, checkout: Path
    ) -> None:
        found = self._names(checkout, checkout, ignored_dirs=[".claude", "worktrees"])
        assert found == ["app.py", "deep.py", "lib.py"]

    def test_an_exclude_pattern_on_an_ancestor_rejects_nothing(
        self, checkout: Path
    ) -> None:
        found = self._names(checkout, checkout, exclude=[r"(?:^|/)\.claude(?:/|$)"])
        assert found == ["app.py", "deep.py", "lib.py"]

    def test_the_same_pattern_still_matches_inside(self, checkout: Path) -> None:
        found = self._names(checkout, checkout, exclude=["/vendor/"])
        assert found == ["app.py", "deep.py", "hidden.py"]

    def test_a_pattern_naming_the_tree_matches_when_the_tree_is_scanned(
        self, checkout: Path
    ) -> None:
        """The pattern names src/pkg from the top. Scanning src alone must honor it."""
        found = self._names(
            checkout, checkout / "src", exclude=[r"(?:^|/)src/pkg(?:/|$)"]
        )
        assert found == ["app.py", "lib.py"]

    def test_a_pattern_anchored_at_the_start_names_the_top_of_the_checkout(
        self, checkout: Path
    ) -> None:
        found = self._names(checkout, checkout / "src", exclude=[r"^/src/vendor/"])
        assert found == ["app.py", "deep.py"]

    def test_pruning_asks_the_same_question(self, checkout: Path) -> None:
        """Index pruning asks about a stored path. The answers must agree."""
        scanner = Scan(
            parsers=[FakeParser()],
            ignored_dirs=[".claude"],
            exclude=["/vendor/"],
            root=checkout,
            anchor=checkout,
        )
        found = set(scanner.discover(checkout))
        for path in checkout.rglob("*.py"):
            assert scanner.accepts(path) == (path in found), path
        assert scanner.accepts(checkout / "src" / "app.py") is True
        assert scanner.accepts(checkout / ".claude" / "hidden.py") is False

    def test_a_path_outside_the_checkout_is_judged_whole(self, checkout: Path) -> None:
        scanner = Scan(
            parsers=[FakeParser()], ignored_dirs=[".claude"], anchor=checkout
        )
        assert scanner.accepts(checkout.parent / "elsewhere.py") is False

    def test_without_an_anchor_the_whole_path_is_judged(self, checkout: Path) -> None:
        scanner = Scan(parsers=[FakeParser()], ignored_dirs=[".claude"])
        assert scanner.accepts(checkout / "src" / "app.py") is False


class TestIncludeIsAnchoredAtTheRoot:
    """Verify an include pattern names a place in the tree, not a segment.

    One firmware tree kept fourteen worktrees under `.claude/worktrees`,
    each with its own `core`, and `artifacts/core`
    beside them. A pattern matched at any depth admitted 168,763 files,
    about ten times the corpus it named.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for parent in ("", "artifacts", ".claude/worktrees/wt-1"):
            firmware = tmp_path / parent / "core"
            firmware.mkdir(parents=True)
            (firmware / "main.py").write_text("pass\n")
        return tmp_path

    def _found(self, tree: Path, pattern: str) -> list[str]:
        scanner = Scan(parsers=[FakeParser()], include=[pattern], root=tree)
        return sorted(str(p.relative_to(tree)) for p in scanner.discover(tree))

    def test_a_directory_name_matches_only_at_the_root(self, tree: Path) -> None:
        assert self._found(tree, r"core(?:/|$)") == ["core/main.py"]

    def test_the_old_segment_pattern_also_matches_only_at_the_root(
        self, tree: Path
    ) -> None:
        """`(?:^|/)` still matches, through the `^` branch, and only there."""
        assert self._found(tree, r"(?:^|/)core(?:/|$)") == ["core/main.py"]

    def test_any_depth_is_asked_for_explicitly(self, tree: Path) -> None:
        found = self._found(tree, r"(?:.*/)?core/")
        assert found == [
            ".claude/worktrees/wt-1/core/main.py",
            "artifacts/core/main.py",
            "core/main.py",
        ]

    def test_pruning_asks_the_same_question(self, tree: Path) -> None:
        scanner = Scan(parsers=[FakeParser()], include=[r"core/"], root=tree)
        assert scanner.accepts(tree / "core" / "main.py") is True
        assert scanner.accepts(tree / "artifacts" / "core" / "main.py") is False

    def test_a_path_outside_the_root_is_matched_whole(self, tree: Path) -> None:
        scanner = Scan(parsers=[FakeParser()], include=[r".*/other/"], root=tree)
        assert scanner.accepts(Path("/elsewhere/other/x.py")) is True

    def test_a_file_root_is_matched_by_its_name(self, tree: Path) -> None:
        one = tree / "core" / "main.py"
        scanner = Scan(parsers=[FakeParser()], include=[r"main\.py"], root=one)
        assert scanner.discover(one) == [one]

    def test_without_a_root_the_whole_path_is_matched(self, tree: Path) -> None:
        scanner = Scan(parsers=[FakeParser()], include=[r".*/core/"])
        assert scanner.accepts(tree / "artifacts" / "core" / "main.py")


class TestExcludePrunesTheWalk:
    """Verify an excluded directory is never entered.

    `ignore` pruned the walk and `exclude` did not, so every heavy
    directory named in `exclude` was still visited to learn that its
    files were unwanted. One query at the root of a 589,968-file tree
    cost 10 s that way and 1.8 s with the same names in `ignore`.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "app.py").write_text("pass\n")
        deep = tmp_path / "build" / "out" / "deep"
        deep.mkdir(parents=True)
        (deep / "gen.py").write_text("pass\n")
        return tmp_path

    def _visited(self, tree: Path, monkeypatch, **kwargs) -> list[str]:
        """Return the directories the walk read, in order."""
        read: list[str] = []
        original = os.scandir

        def watched(directory: Path):
            read.append(str(directory.relative_to(tree)) if directory != tree else ".")
            return original(directory)

        monkeypatch.setattr(os, "scandir", watched)
        Scan(parsers=[FakeParser()], root=tree, **kwargs).discover(tree)
        return read

    def test_an_excluded_directory_is_not_entered(self, tree: Path, monkeypatch):
        assert self._visited(tree, monkeypatch, exclude=["/build/"]) == ["."]

    def test_without_the_pattern_the_walk_goes_all_the_way(
        self, tree: Path, monkeypatch
    ) -> None:
        visited = self._visited(tree, monkeypatch)
        assert visited == [".", "build", "build/out", "build/out/deep"]

    def test_a_pattern_on_the_file_alone_prunes_nothing(
        self, tree: Path, monkeypatch
    ) -> None:
        r"""`gen\.py$` names files, so the directories are still read."""
        visited = self._visited(tree, monkeypatch, exclude=[r"gen\.py$"])
        assert "build/out/deep" in visited

    def test_the_files_beneath_are_gone_either_way(self, tree: Path) -> None:
        scanner = Scan(parsers=[FakeParser()], root=tree, exclude=["/build/"])
        assert [p.name for p in scanner.discover(tree)] == ["app.py"]


class TestTheWalkOfAnyTree:
    """Verify no directory of a tree stops the walk of the others.

    A walk that calls itself for each level raises ``RecursionError``
    on 1,100 nested directories.
    """

    def test_a_deep_file_needs_no_more_of_the_stack(self, tmp_path: Path) -> None:
        depths: list[int] = []

        def judged(path: Path) -> bool:
            depths.append(len(inspect.stack(0)))
            return False

        deep = tmp_path.joinpath(*["d"] * 40)
        deep.mkdir(parents=True)
        for directory in (tmp_path, deep):
            (directory / "a.py").write_text("pass\n")
        found = Scan(parsers=[FakeParser()], ignored_by=judged).discover(tmp_path)
        assert found == [tmp_path / "a.py", deep / "a.py"]
        assert len(depths) == 2
        assert depths[0] == depths[1]

    def test_the_files_come_in_the_order_of_the_tree(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The walk goes on with the directory above after it leaves one."""
        for name in ("a.py", "b/c/d.py", "b/e.py", "f/g.py", "h.py"):
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text("pass\n")
        asked: list[str] = []

        def judged(path: Path) -> bool:
            asked.append(path.relative_to(tmp_path).as_posix())
            return False

        Scan(parsers=[FakeParser()], ignored_by=judged).discover(tmp_path)
        assert asked == ["a.py", "b/c/d.py", "b/e.py", "f/g.py", "h.py"]

    def test_a_directory_nobody_may_enter_hides_no_other(self, tmp_path: Path) -> None:
        """``Path.is_dir`` raises ``PermissionError`` in it on Python 3.12."""
        shut = tmp_path / "shut"
        shut.mkdir()
        (shut / "a.py").write_text("pass\n")
        (tmp_path / "z.py").write_text("pass\n")
        shut.chmod(0o444)
        try:
            found = Scan(parsers=[FakeParser()]).discover(tmp_path)
        finally:
            shut.chmod(0o755)
        assert tmp_path / "z.py" in found


class TestUnignoreKeepsOneIgnoredTree:
    """Verify one ignored tree can join the index while git filters the rest.

    A repository kept an SVN checkout at `vendor_spec`, hidden by its
    `.gitignore`. Turning git off to reach it also reached a 386 MB
    virtual environment, 903 MB of build output, and a 621 MB cache,
    each found one crash at a time.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        for name in ("vendor_spec", ".venv2", "build"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "mod.py").write_text("pass\n")
        (tmp_path / "app.py").write_text("pass\n")
        return tmp_path

    @staticmethod
    def _git_ignores(path: Path) -> bool:
        """Stand in for git: everything but the tracked file is ignored."""
        return path.name != "app.py"

    def _found(self, tree: Path, **kwargs) -> list[str]:
        scanner = Scan(
            parsers=[FakeParser()], root=tree, ignored_by=self._git_ignores, **kwargs
        )
        return sorted(str(p.relative_to(tree)) for p in scanner.discover(tree))

    def test_git_alone_keeps_every_ignored_tree_out(self, tree: Path) -> None:
        assert self._found(tree) == ["app.py"]

    def test_the_named_tree_joins_and_the_rest_stay_out(self, tree: Path) -> None:
        found = self._found(tree, unignore=[r"vendor_spec/"])
        assert found == ["app.py", "vendor_spec/mod.py"]

    def test_the_pattern_is_anchored_at_the_root(self, tree: Path) -> None:
        nested = tree / "build" / "vendor_spec"
        nested.mkdir()
        (nested / "copy.py").write_text("pass\n")
        found = self._found(tree, unignore=[r"vendor_spec/"])
        assert "build/vendor_spec/copy.py" not in found

    def test_exclude_still_beats_it(self, tree: Path) -> None:
        found = self._found(tree, unignore=[r"vendor_spec/"], exclude=[r"mod\.py$"])
        assert found == ["app.py"]

    def test_pruning_asks_the_same_question(self, tree: Path) -> None:
        scanner = Scan(
            parsers=[FakeParser()],
            root=tree,
            ignored_by=self._git_ignores,
            unignore=[r"vendor_spec/"],
        )
        assert scanner.accepts(tree / "vendor_spec" / "mod.py") is True
        assert scanner.accepts(tree / "build" / "mod.py") is False

    def test_a_malformed_pattern_names_the_option(self) -> None:
        with pytest.raises(ValueError, match="'unignore'"):
            Scan(parsers=[FakeParser()], unignore=["(open"])


class TestFilteredPruning:
    """Verify that a newly excluded file leaves the index."""

    def test_excluded_file_is_no_longer_accepted(self, tmp_path: Path) -> None:
        (tmp_path / "keep.py").write_text("pass\n")
        vendor = tmp_path / "vendor"
        vendor.mkdir()
        (vendor / "drop.py").write_text("pass\n")

        scanner = Scan(parsers=[FakeParser()], exclude=["/vendor/"])
        assert scanner.accepts(tmp_path / "keep.py") is True
        assert scanner.accepts(vendor / "drop.py") is False


class TestSkippedFilesAreSummarised:
    """Verify a skipped file is counted, not printed one line each.

    A tree of headers holds many files that declare nothing, and one
    line each buries everything else the run has to say.
    """

    class Grumpy:
        language = "grumpy"
        suffixes = frozenset({".gr"})

        def parse(self, path, source):
            raise ParseError("nothing here")

    def _scan(self, root: Path) -> Scan:
        return Scan(parsers=[self.Grumpy()])

    def test_the_count_is_reported_once(self, tmp_path: Path, caplog) -> None:
        for index in range(5):
            (tmp_path / f"f{index}.gr").write_text("x")
        with caplog.at_level("WARNING"):
            assert self._scan(tmp_path).run(tmp_path) == []
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "5 file(s) could not be parsed" in warnings[0].getMessage()

    def test_the_names_are_kept_for_the_curious(self, tmp_path: Path, caplog) -> None:
        (tmp_path / "one.gr").write_text("x")
        with caplog.at_level("INFO", logger="ish"):
            self._scan(tmp_path).run(tmp_path)
        assert any("one.gr" in r.getMessage() for r in caplog.records)

    def test_nothing_is_said_when_nothing_is_skipped(
        self, tmp_path: Path, caplog
    ) -> None:
        with caplog.at_level("WARNING"):
            self._scan(tmp_path).run(tmp_path)
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_an_unreadable_file_is_counted_separately(
        self, tmp_path: Path, caplog
    ) -> None:
        bad = tmp_path / "locked.gr"
        bad.write_text("x")
        bad.chmod(0o000)
        try:
            with caplog.at_level("WARNING"):
                self._scan(tmp_path).run(tmp_path)
            said = " ".join(r.getMessage() for r in caplog.records)
            assert "could not be read" in said
        finally:
            bad.chmod(0o600)

    def test_a_second_run_starts_the_count_again(self, tmp_path: Path, caplog) -> None:
        """A count that accumulated would grow with every refresh."""
        (tmp_path / "one.gr").write_text("x")
        scan = self._scan(tmp_path)
        scan.run(tmp_path)
        with caplog.at_level("WARNING"):
            scan.run(tmp_path)
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert "1 file(s)" in warnings[0].getMessage()


class TestGrepable:
    """A grepable path stays out of the index, and the scan says what hides one."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "app.py").write_text("pass\n")
        tables = tmp_path / "res" / "tables" / "detail"
        tables.mkdir(parents=True)
        (tables / "one.py").write_text("pass\n")
        (tmp_path / "res" / "keep.py").write_text("pass\n")
        return tmp_path

    TABLES = r"(?:^|/)res/tables(?:/|$)"

    def _scan(self, tree: Path, **kwargs) -> Scan:
        return Scan(parsers=[FakeParser()], root=tree, anchor=tree, **kwargs)

    def _names(self, tree: Path, **kwargs) -> list[str]:
        return sorted(p.name for p in self._scan(tree, **kwargs).discover(tree))

    def test_a_grepable_file_is_not_discovered(self, tree: Path) -> None:
        assert self._names(tree, grepable=[self.TABLES]) == ["app.py", "keep.py"]

    def test_pruning_asks_the_same_question(self, tree: Path) -> None:
        """A file indexed before its path became grepable leaves the index."""
        scan = self._scan(tree, grepable=[self.TABLES])
        assert not scan.accepts(tree / "res" / "tables" / "detail" / "one.py")
        assert scan.accepts(tree / "res" / "keep.py")

    def test_a_grepable_directory_is_not_walked(self, tree: Path, monkeypatch) -> None:
        walked: list[Path] = []
        scan = self._scan(tree, grepable=[self.TABLES])
        walk = scan._walk

        def recording(directory: Path, result: list[Path]) -> None:
            walked.append(directory)
            walk(directory, result)

        monkeypatch.setattr(scan, "_walk", recording)
        scan.discover(tree)
        assert tree / "res" / "tables" not in walked

    def test_a_grepable_directory_is_never_listed(
        self, tree: Path, monkeypatch
    ) -> None:
        listed: list[Path] = []
        original = os.scandir

        def watched(directory: Path):
            listed.append(directory)
            return original(directory)

        monkeypatch.setattr(os, "scandir", watched)
        self._scan(tree, grepable=[self.TABLES]).discover(tree)
        assert tree / "res" in listed
        assert tree / "res" / "tables" not in listed

    def test_an_ignored_name_that_hides_a_grepable_path_is_reported(
        self, tree: Path, caplog
    ) -> None:
        with caplog.at_level("WARNING"):
            self._scan(tree, grepable=[self.TABLES], ignored_dirs=["tables"]).discover(
                tree
            )
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "'ignore'" in warnings[0] and "'tables'" in warnings[0]
        assert self.TABLES in warnings[0]

    def test_an_exclude_that_hides_a_grepable_path_is_reported(
        self, tree: Path, caplog
    ) -> None:
        with caplog.at_level("WARNING"):
            self._scan(tree, grepable=[self.TABLES], exclude=["/res/tables/"]).discover(
                tree
            )
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "'exclude'" in warnings[0] and "'/res/tables/'" in warnings[0]

    def test_a_filter_on_a_directory_above_is_not_seen(
        self, tree: Path, caplog
    ) -> None:
        """The walk stops at the directory above, before the grepable path."""
        with caplog.at_level("WARNING"):
            self._scan(tree, grepable=[self.TABLES], exclude=["/res/"]).discover(tree)
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_one_warning_for_each_entry_however_often_it_is_hidden(
        self, tree: Path, caplog
    ) -> None:
        other = tree / "more" / "res" / "tables"
        other.mkdir(parents=True)
        (other / "two.py").write_text("pass\n")
        with caplog.at_level("WARNING"):
            self._scan(tree, grepable=[self.TABLES], ignored_dirs=["tables"]).discover(
                tree
            )
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1

    def test_an_ignored_name_elsewhere_says_nothing(self, tree: Path, caplog) -> None:
        (tree / "build").mkdir()
        with caplog.at_level("WARNING"):
            self._scan(tree, grepable=[self.TABLES], ignored_dirs=["build"]).discover(
                tree
            )
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_a_second_walk_reports_again(self, tree: Path, caplog) -> None:
        """Each refresh is read on its own, so each says what hides a path."""
        scan = self._scan(tree, grepable=[self.TABLES], ignored_dirs=["tables"])
        scan.discover(tree)
        caplog.clear()
        with caplog.at_level("WARNING"):
            scan.discover(tree)
        assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1

    def test_an_invalid_expression_names_the_option(self) -> None:
        with pytest.raises(ValueError, match="'grepable'"):
            Scan(parsers=[FakeParser()], grepable=["(unclosed"])


class TestTheFilesThatAGrepReads:
    """A grep reads what a grepable entry alone keeps out of the index."""

    TABLES = r"(?:^|/)res/tables(?:/|$)"

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "app.py").write_text("pass\n")
        deep = tmp_path / "res" / "tables" / "detail"
        deep.mkdir(parents=True)
        (deep / "one.py").write_text("pass\n")
        (tmp_path / "res" / "tables" / "map.inc").write_text("PUMP\n")
        (tmp_path / "res" / "keep.py").write_text("pass\n")
        return tmp_path

    def _scan(self, tree: Path, **kwargs) -> Scan:
        rules = {"grepable": [self.TABLES]} | kwargs
        return Scan(parsers=[FakeParser()], root=tree, anchor=tree, **rules)

    def _names(self, tree: Path, **kwargs) -> list[str]:
        found = self._scan(tree, **kwargs).grepable_files(tree)
        return [path.relative_to(tree).as_posix() for path in found]

    def test_they_are_those_of_the_entry_with_any_suffix(self, tree: Path) -> None:
        assert self._names(tree) == ["res/tables/detail/one.py", "res/tables/map.inc"]

    def test_no_entry_gives_no_file(self, tree: Path) -> None:
        assert self._names(tree, grepable=[]) == []

    def test_no_file_is_both_in_the_index_and_grepable(self, tree: Path) -> None:
        scan = self._scan(tree)
        assert not set(scan.discover(tree)) & set(scan.grepable_files(tree))

    @pytest.mark.parametrize(
        "rule",
        [
            {"exclude": [r"\.inc$"]},
            {"exclude": [r"/map\."]},
            {"ignored_by": lambda path: path.name == "map.inc"},
            {"include": [r"res/tables/detail/"]},
        ],
    )
    def test_a_rule_that_leaves_a_file_out_keeps_it_unread(
        self, tree: Path, rule: dict
    ) -> None:
        assert self._names(tree, **rule) == ["res/tables/detail/one.py"]

    @pytest.mark.parametrize(
        "rule",
        [
            {"ignored_dirs": ["detail"]},
            {"exclude": ["/detail/"]},
            {"empty_dir": lambda path: path.name == "detail"},
        ],
    )
    def test_a_rule_that_prunes_a_directory_prunes_it_here(
        self, tree: Path, rule: dict
    ) -> None:
        assert self._names(tree, **rule) == ["res/tables/map.inc"]

    def test_unignore_takes_a_file_of_a_directory_that_git_ignores(
        self, tree: Path
    ) -> None:
        found = self._names(
            tree,
            unignore=[r"res/tables/"],
            ignored_by=lambda path: "tables" in path.parts,
            empty_dir=lambda path: path.name == "tables",
        )
        assert found == ["res/tables/detail/one.py", "res/tables/map.inc"]

    def test_a_glob_of_a_source_leaves_a_file_out(self, tree: Path) -> None:
        globs = [SourceGlobs(tree, (), ("**/*.inc",))]
        assert self._names(tree, sources=globs) == ["res/tables/detail/one.py"]

    def test_a_link_to_a_directory_is_not_entered(self, tree: Path) -> None:
        (tree / "more" / "res").mkdir(parents=True)
        (tree / "more" / "res" / "tables").symlink_to(tree / "res" / "tables")
        assert self._names(tree) == ["res/tables/detail/one.py", "res/tables/map.inc"]

    @needs_modes
    @pytest.mark.parametrize("name", ["res/tables/detail", "res", "."])
    def test_a_directory_that_nobody_can_list_is_told(
        self, tree: Path, name: str
    ) -> None:
        scan, shut = self._scan(tree), tree / name
        shut.chmod(0)
        try:
            scan.grepable_files(tree)
            assert scan.unlisted == [shut]
        finally:
            shut.chmod(0o755)
        scan.grepable_files(tree)
        assert scan.unlisted == []

    def test_a_file_as_the_root_is_judged(self, tree: Path) -> None:
        scan = self._scan(tree)
        table = tree / "res" / "tables" / "map.inc"
        assert scan.grepable_files(table) == [table]
        assert scan.grepable_files(tree / "app.py") == []

    def test_the_document_about_a_tree_stays_out(self, tree: Path) -> None:
        (tree / ".ish").mkdir()
        (tree / ".ish" / "about.md").write_text("About.\n")
        assert self._names(tree, grepable=["about"], ignored_dirs=[]) == []

    def test_what_hides_an_entry_is_not_reported(self, tree: Path, caplog) -> None:
        """An index run reports it, and a grep walks in each call."""
        self._scan(tree, ignored_dirs=["tables"]).grepable_files(tree)
        assert not caplog.records

    def test_a_tree_on_a_server_gives_them_from_its_listing(
        self, tmp_path: Path
    ) -> None:
        from tests.unit.application.fake_source import FakeSource

        names = ("a.py", "res/tables/b.inc", "res/tables/old/c.inc")
        source = FakeSource(dict.fromkeys(names, b"PUMP"))
        root = tmp_path / "trees" / "plant"
        scan = Scan(
            parsers=(),
            root=root,
            anchor=root,
            grepable=[self.TABLES],
            exclude=["/old/"],
            files=Files({root: source}),
        )
        found = scan.grepable_files(root)
        assert found == [root / "res/tables/b.inc"]
        assert scan.stamps(found) == {found[0]: FileStamp(1, 4)}


class TestAFileThatIsNotText:
    """Verify a binary parser gets the bytes of a file, never decoded."""

    class Bytes(FakeParser):
        language = "pptx"
        suffixes = frozenset({".pptx"})
        binary = True

        def __init__(self) -> None:
            super().__init__()
            self.data: list[bytes] = []

        def parse_bytes(self, path: Path, data: bytes) -> Sequence[Chunk]:
            if data.startswith(b"bad"):
                raise ParseError("not a zip file")
            self.data.append(data)
            return self.parse(path, "slide one\n")

    def test_the_parser_reads_bytes_that_are_not_utf8(self, tmp_path: Path) -> None:
        (tmp_path / "deck.pptx").write_bytes(b"PK\x03\x04\xff\xfe")
        parser = self.Bytes()
        chunks = Scan(parsers=[parser]).run(tmp_path)
        assert parser.data == [b"PK\x03\x04\xff\xfe"]
        assert [c.text for c in chunks] == ["slide one\n"]

    def test_a_file_the_parser_refuses_counts_as_unparsed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "broken.pptx").write_bytes(b"bad")
        assert Scan(parsers=[self.Bytes()]).run(tmp_path) == []
        assert "could not be parsed" in capsys.readouterr().err


class TestATreeFromASource:
    """Verify a tree from a source is listed rather than walked."""

    ROOT = Path("/data/ish/sources/specs")

    def scan(self, fake_parser, source, **options) -> Scan:
        from ish.application.files import Files

        files = Files({self.ROOT: source})
        return Scan(parsers=[fake_parser], files=files, root=self.ROOT, **options)

    def test_discovery_keeps_the_accepted_files_in_order(self, fake_parser) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource(
            {"z.py": b"", "a/b.py": b"", "notes.txt": b"", ".venv/x.py": b""}
        )
        found = self.scan(fake_parser, source).discover(self.ROOT)
        assert found == [self.ROOT / "a/b.py", self.ROOT / "z.py"]

    def test_discovery_of_a_folder_keeps_the_files_inside_it(self, fake_parser) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"z.py": b"", "a/b.py": b""})
        scan = self.scan(fake_parser, source)
        assert scan.discover(self.ROOT / "a") == [self.ROOT / "a/b.py"]

    def test_a_file_is_read_from_the_source(self, fake_parser) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"x = 1\n"})
        (chunk,) = self.scan(fake_parser, source).run(self.ROOT)
        assert (chunk.path, chunk.text) == (self.ROOT / "a.py", "x = 1\n")

    def test_a_file_the_source_cannot_give_is_unread(self, fake_parser) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"x = 1\n"})
        scan = self.scan(fake_parser, source)
        scan.discover(self.ROOT)
        source.down = True
        assert scan.parse_file(self.ROOT / "a.py") is None

    def test_stamps_leave_out_a_file_that_is_gone(self, fake_parser) -> None:
        from tests.unit.application.fake_source import FakeSource

        source = FakeSource({"a.py": b"x"})
        scan = self.scan(fake_parser, source)
        stamps = scan.stamps([self.ROOT / "a.py", self.ROOT / "gone.py"])
        assert list(stamps) == [self.ROOT / "a.py"]
        assert scan.present(self.ROOT / "a.py")
        assert not scan.present(self.ROOT / "gone.py")


class TestTheWalkReadsTheListing:
    """Verify the walk takes the type of an entry from the listing of its directory."""

    def test_a_directory_nobody_may_search_gives_no_file(self, tmp_path: Path) -> None:
        """The listing names a file there, and a stat of it fails."""
        shut = tmp_path / "shut"
        shut.mkdir()
        (shut / "a.py").write_text("pass\n")
        (tmp_path / "z.py").write_text("pass\n")
        shut.chmod(0o444)
        try:
            found = Scan(parsers=[FakeParser()]).discover(tmp_path)
        finally:
            shut.chmod(0o755)
        assert found == [tmp_path / "z.py"]

    def test_a_directory_nobody_may_search_gives_no_directory(
        self, tmp_path: Path, caplog
    ) -> None:
        """A name in it is not judged, so an ignored name there is not reported."""
        shut = tmp_path / "shut"
        (shut / "build").mkdir(parents=True)
        shut.chmod(0o444)
        try:
            with caplog.at_level("DEBUG", logger="ish.application.scan"):
                found = Scan(parsers=[FakeParser()], ignored_dirs=["build"]).discover(
                    tmp_path
                )
        finally:
            shut.chmod(0o755)
        assert found == []
        assert not [r for r in caplog.records if "build" in r.getMessage()]

    def test_a_link_into_a_directory_nobody_may_search_is_no_file(
        self, tmp_path: Path
    ) -> None:
        shut = tmp_path / "shut"
        shut.mkdir()
        (shut / "a.py").write_text("pass\n")
        (tmp_path / "alias.py").symlink_to(shut / "a.py")
        shut.chmod(0o000)
        try:
            found = Scan(parsers=[FakeParser()]).discover(tmp_path)
        finally:
            shut.chmod(0o755)
        assert found == []

    def test_a_failed_type_test_is_not_a_type(self) -> None:
        def refused() -> bool:
            raise PermissionError("no")

        assert _is(refused) is False
        assert _is(lambda: True) is True

    def test_a_link_to_a_directory_is_not_entered(self, tmp_path: Path) -> None:
        real = tmp_path / "real"
        real.mkdir()
        (real / "a.py").write_text("pass\n")
        (tmp_path / "alias").symlink_to(real, target_is_directory=True)
        assert Scan(parsers=[FakeParser()]).discover(tmp_path) == [real / "a.py"]

    def test_a_link_that_leads_nowhere_is_no_file(self, tmp_path: Path) -> None:
        (tmp_path / "gone.py").symlink_to(tmp_path / "missing.py")
        assert Scan(parsers=[FakeParser()]).discover(tmp_path) == []

    def test_a_directory_with_the_name_of_a_file_is_walked(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "pkg.py").mkdir()
        (tmp_path / "pkg.py" / "a.py").write_text("pass\n")
        (tmp_path / "notes.txt").write_text("pass\n")
        found = Scan(parsers=[FakeParser()]).discover(tmp_path)
        assert found == [tmp_path / "pkg.py" / "a.py"]

    def test_a_listing_that_fails_gives_no_entry(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        (tmp_path / "a.py").write_text("pass\n")

        def failing(directory: Path):
            raise OSError("cannot list")

        monkeypatch.setattr(os, "scandir", failing)
        assert Scan(parsers=[FakeParser()]).discover(tmp_path) == []

    def test_the_result_is_in_the_order_of_the_paths(self, tmp_path: Path) -> None:
        """A path sorts by its parts, so `a/x.py` comes before `a-b.py`."""
        for name in ("a-b.py", "a/x.py", "a.py", "B.py", "a/y/z.py"):
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text("pass\n")
        found = Scan(parsers=[FakeParser()]).discover(tmp_path)
        assert found == sorted(found)
        assert [p.relative_to(tmp_path).as_posix() for p in found] == [
            "B.py",
            "a/x.py",
            "a/y/z.py",
            "a-b.py",
            "a.py",
        ]

    def test_no_descriptor_stays_open_for_each_level(self, tmp_path: Path) -> None:
        """A tree of 1,100 levels walks with the descriptors of one level."""
        # One path of that depth is longer than the system allows, so
        # build the tree by relative steps.
        here = os.getcwd()
        os.chdir(tmp_path)
        try:
            for _ in range(1100):
                os.mkdir("d")
                os.chdir("d")
            Path("a.py").write_text("pass\n")
        finally:
            os.chdir(here)
        found = Scan(parsers=[FakeParser()]).discover(tmp_path)
        assert [p.name for p in found] == ["a.py"]
        assert len(found[0].parts) == len(tmp_path.parts) + 1101


class TestADirectoryThatBecomesALinkDuringTheWalk:
    """Verify the walk asks the path, not the listing, whether it enters a link."""

    def test_no_name_from_outside_joins_the_result(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        tree = tmp_path / "tree"
        (tree / "sub").mkdir(parents=True)
        (tree / "sub" / "inner.py").write_text("pass\n")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("pass\n")
        enters = Scan._enters

        def swapped(scan: Scan, directory: Path) -> bool:
            if directory == tree / "sub":
                (tree / "sub").rename(tmp_path / "kept")
                (tree / "sub").symlink_to(outside, target_is_directory=True)
            return enters(scan, directory)

        monkeypatch.setattr(Scan, "_enters", swapped)
        assert Scan(parsers=[FakeParser()]).discover(tree) == []


class TestTheJudgedPathOfAWindowsPlatform:
    """Verify a drive or a share is no segment, and a fold that changes the length."""

    @pytest.fixture()
    def windows(self, monkeypatch):
        import ntpath
        from pathlib import PureWindowsPath
        from types import SimpleNamespace

        from ish.application import scan as module

        monkeypatch.setattr(module, "Path", PureWindowsPath)
        monkeypatch.setattr(module, "os", SimpleNamespace(path=ntpath))
        return PureWindowsPath

    def test_a_share_is_no_segment(self, windows) -> None:
        scan = Scan(parsers=[FakeParser()], ignored_dirs=["build"])
        assert scan.accepts(windows("//server/build/proj/a.py"))
        assert scan.accepts(windows("//build/share/proj/a.py"))
        assert not scan.accepts(windows("//server/share/build/a.py"))

    def test_a_drive_is_no_name(self, windows) -> None:
        scan = Scan(parsers=[FakeParser()], ignored_dirs=["C:", "build"])
        assert scan.accepts(windows("C:/proj/a.py"))
        assert not scan.accepts(windows("C:/proj/build/a.py"))

    def test_the_root_as_a_name_is_kept(self, windows) -> None:
        scan = Scan(parsers=[FakeParser()], ignored_dirs=["/"], anchor=windows("C:/x"))
        assert not scan.accepts(windows("C:/x/a.py"))

    def test_a_fold_that_changes_the_length_cuts_nowhere_wrong(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from types import SimpleNamespace

        from ish.application import scan as module

        monkeypatch.setattr(
            module,
            "os",
            SimpleNamespace(path=SimpleNamespace(normcase=lambda text: text.lower())),
        )
        anchor = tmp_path / "\u0130"
        scan = Scan(parsers=[FakeParser()], anchor=anchor)
        assert scan._judged(anchor / "src" / "a.py") == "/src/a.py"
        assert scan._judged(anchor) == "/."
        outside = tmp_path / "\u0130x" / "a.py"
        assert scan._judged(outside) == outside.as_posix()


class TestTheJudgedPath:
    """Verify the text that an exclude pattern and an ignored name see."""

    def test_a_path_inside_the_anchor_is_written_from_it(self, tmp_path: Path) -> None:
        scan = Scan(parsers=[FakeParser()], anchor=tmp_path)
        assert scan._judged(tmp_path / "src" / "a.py") == "/src/a.py"

    def test_the_anchor_itself_is_the_top(self, tmp_path: Path) -> None:
        assert Scan(parsers=[FakeParser()], anchor=tmp_path)._judged(tmp_path) == "/."

    def test_a_path_outside_the_anchor_is_judged_whole(self, tmp_path: Path) -> None:
        anchor = tmp_path / "work"
        scan = Scan(parsers=[FakeParser()], anchor=anchor)
        other = tmp_path / "other" / "a.py"
        assert scan._judged(other) == other.as_posix()

    def test_a_sibling_whose_name_begins_alike_is_outside(self, tmp_path: Path) -> None:
        anchor = tmp_path / "work"
        scan = Scan(parsers=[FakeParser()], anchor=anchor)
        sibling = tmp_path / "work2" / "a.py"
        assert scan._judged(sibling) == sibling.as_posix()

    def test_without_an_anchor_the_whole_path_is_judged(self, tmp_path: Path) -> None:
        scan = Scan(parsers=[FakeParser()])
        assert scan._judged(tmp_path / "a.py") == (tmp_path / "a.py").as_posix()

    def test_the_root_of_a_checkout_is_the_top(self) -> None:
        scan = Scan(parsers=[FakeParser()], anchor=Path(Path.cwd().anchor))
        top = Path(Path.cwd().anchor) / "src" / "a.py"
        assert scan._judged(top) == "/src/a.py"

    def test_a_platform_that_folds_case_finds_the_anchor(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from types import SimpleNamespace

        from ish.application import scan as module

        folding = SimpleNamespace(
            path=SimpleNamespace(normcase=lambda text: text.lower()),
            access=os.access,
            X_OK=os.X_OK,
        )
        monkeypatch.setattr(module, "os", folding)
        scan = Scan(parsers=[FakeParser()], anchor=tmp_path / "Work")
        written = (tmp_path / "WORK" / "Src" / "a.py").as_posix()
        assert scan._judged(Path(written)) == "/Src/a.py"
        assert scan._judged(tmp_path / "work") == "/."

    def test_an_ignored_name_matches_one_segment(self, tmp_path: Path) -> None:
        scan = Scan(parsers=[FakeParser()], ignored_dirs=["build"], anchor=tmp_path)
        assert not scan.accepts(tmp_path / "x" / "build" / "a.py")
        assert scan.accepts(tmp_path / "x" / "builder" / "a.py")
        assert scan.accepts(tmp_path / "x" / "build.py")

    def test_a_name_above_the_anchor_is_not_seen(self, tmp_path: Path) -> None:
        anchor = tmp_path / "build" / "checkout"
        scan = Scan(parsers=[FakeParser()], ignored_dirs=["build"], anchor=anchor)
        assert scan.accepts(anchor / "a.py")

    def test_the_root_as_a_name_stops_every_absolute_path(self, tmp_path: Path) -> None:
        """The first part of an absolute path is its root, and no walk reaches it."""
        scan = Scan(parsers=[FakeParser()], ignored_dirs=["/"], anchor=tmp_path)
        assert not scan.accepts(tmp_path / "a.py")
        plain = Scan(parsers=[FakeParser()], ignored_dirs=["/"])
        assert not plain.accepts(tmp_path / "a.py")
        assert plain.accepts(Path("a.py"))

    def test_an_empty_name_and_a_dot_stop_nothing(self, tmp_path: Path) -> None:
        scan = Scan(
            parsers=[FakeParser()], ignored_dirs=["", ".", "x"], anchor=tmp_path
        )
        assert scan.accepts(tmp_path / "a.py")
        assert scan.accepts(tmp_path / "src" / "a.py")
        assert not scan.accepts(tmp_path / "x" / "a.py")
        assert scan.accepts(Path("a.py"))


class TestAnIgnoredFileStaysOutWithoutUnignore:
    """Verify the version control system alone rejects a file when nothing unignores."""

    def test_it_is_rejected(self, tmp_path: Path) -> None:
        scan = Scan(
            parsers=[FakeParser()],
            root=tmp_path,
            ignored_by=lambda path: path.name == "gen.py",
        )
        assert not scan.accepts(tmp_path / "gen.py")
        assert scan.accepts(tmp_path / "app.py")

    def test_unignore_still_lets_it_in(self, tmp_path: Path) -> None:
        scan = Scan(
            parsers=[FakeParser()],
            root=tmp_path,
            ignored_by=lambda path: path.name == "gen.py",
            unignore=["gen"],
        )
        assert scan.accepts(tmp_path / "gen.py")


class TestADirectoryThatHoldsNoVisibleFile:
    """Verify the walk skips a directory whose every file is ignored."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "app.py").write_text("pass\n")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "a.py").write_text("pass\n")
        (tmp_path / "build" / "out").mkdir(parents=True)
        (tmp_path / "build" / "gen.py").write_text("pass\n")
        (tmp_path / "build" / "out" / "deep.py").write_text("pass\n")
        return tmp_path

    @staticmethod
    def _ignores(path: Path) -> bool:
        return "build" in path.parts

    @staticmethod
    def _empty(directory: Path) -> bool:
        return directory.name == "build"

    def _listed(self, tree: Path, monkeypatch, **kwargs) -> tuple[list[str], list[str]]:
        listed: list[str] = []
        original = os.scandir

        def watched(directory: Path):
            listed.append(directory.name)
            return original(directory)

        monkeypatch.setattr(os, "scandir", watched)
        scan = Scan(
            parsers=[FakeParser()],
            root=tree,
            anchor=tree,
            ignored_by=self._ignores,
            empty_dir=self._empty,
            **kwargs,
        )
        found = scan.discover(tree)
        return listed, [p.relative_to(tree).as_posix() for p in found]

    def test_it_is_not_listed(self, tree: Path, monkeypatch) -> None:
        listed, found = self._listed(tree, monkeypatch)
        assert "build" not in listed
        assert found == ["app.py", "src/a.py"]

    def test_the_skip_is_said_at_debug(self, tree: Path, caplog) -> None:
        scan = Scan(
            parsers=[FakeParser()],
            root=tree,
            ignored_by=self._ignores,
            empty_dir=self._empty,
        )
        with caplog.at_level("DEBUG", logger="ish.application.scan"):
            scan.discover(tree)
        assert any("Skip directory" in r.getMessage() for r in caplog.records)

    def test_unignore_keeps_the_walk_inside_it(self, tree: Path, monkeypatch) -> None:
        listed, found = self._listed(tree, monkeypatch, unignore=[r"build/out/"])
        assert "out" in listed
        assert found == ["app.py", "build/out/deep.py", "src/a.py"]

    def test_a_grepable_entry_keeps_the_walk_inside_it(
        self, tree: Path, monkeypatch, caplog
    ) -> None:
        """An ignored name below it hides a grepable path, and the walk says so."""
        (tree / "build" / "docs").mkdir()
        with caplog.at_level("WARNING", logger="ish.application.scan"):
            listed, found = self._listed(
                tree,
                monkeypatch,
                grepable=[r"(?:^|/)build/docs(?:/|$)"],
                ignored_dirs=["docs"],
            )
        assert "build" in listed
        assert found == ["app.py", "src/a.py"]
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "'ignore'" in warnings[0] and "'docs'" in warnings[0]

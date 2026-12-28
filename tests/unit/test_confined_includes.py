"""Test that the includes of an AsciiDoc file read only the served places.

An include names any file of the machine, and its text enters the index
and the replies of a server under the path of the including file. The
wiring decides what an include may read, so these tests run the real
parser through ``bootstrap`` and the session.
"""

import contextlib
import logging
import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.adapters.parser import asciidoc
from ish.application.files import Within
from ish.application.ports.language_model import Passage, Reply, Selection
from ish.application.scan import Scan
from ish.domain.chunk import Chunk
from ish.interfaces.python import api
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.application.fake_source import FakeSource
from tests.unit.limited import limited

MARK = "OUTSIDE_MARK"
# A section with this many rows is a chunk of its own, so an index shows
# with a line span which files the parser read.
ROWS = 60


class RecordingEmbedder:
    """Embed each text by its length, and keep the texts."""

    model_name = "fake"

    def __init__(self) -> None:
        self.seen: list[str] = []

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.seen.extend(texts)
        return [[float(len(text)), 1.0] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [float(len(text)), 1.0]


class RecordingModel:
    """Rerank and answer, and keep each text that a call sends."""

    model_name = "fake"

    def __init__(self) -> None:
        self.judged: list[str] = []
        self.read: list[str] = []

    def select(self, question, candidates, limit) -> Selection:
        self.judged += [repr(candidate) for candidate in candidates]
        return Selection(ids=tuple(c.id for c in candidates)[:limit])

    def answer(self, question, sources, conversation="", **_rest) -> Reply:
        self.read += [repr(source) for source in sources]
        return Reply(passages=(Passage("ok", ("1",)),), covered=True)

    def step(self, question, sources, *_given, **_rest) -> Reply:
        return self.answer(question, sources)


@pytest.fixture(autouse=True)
def embedder(monkeypatch: pytest.MonkeyPatch) -> RecordingEmbedder:
    made = RecordingEmbedder()
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: made)
    return made


def write(path: Path, text: str) -> Path:
    """Write *text* to *path*, and make each directory above it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def scanned(tree: Path, **options) -> str:
    """Return the text of every chunk an index run of *tree* takes."""
    settings = Settings(git=False, **options)
    chunks = bootstrap.build_scan(settings, tree).run(tree)
    return "\n".join(chunk.text for chunk in chunks)


class TestAnIncludeOutOfTheTreeStaysAsWritten:
    """An AsciiDoc file gave the index the text of any file of the machine."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        write(tmp_path / "outside" / "x.adoc", f"The {MARK} text.\n")
        tree = tmp_path / "tree"
        write(tree / "part.adoc", "The inside text.\n")
        (tree / "link.txt").symlink_to(tmp_path / "outside" / "x.adoc")
        (tree / "linked").symlink_to(tmp_path / "outside")
        return tree

    @pytest.mark.parametrize(
        "lines",
        [
            "include::../outside/x.adoc[]",
            "include::{whole}/outside/x.adoc[]",
            "include::link.txt[]",
            "include::linked/x.adoc[]",
            "include::./linked/../outside/x.adoc[]",
            ":up: ../outside\n\ninclude::{up}/x.adoc[]",
            "include::nested.adoc[]",
        ],
    )
    def test_no_spelling_reads_a_file_out_of_the_tree(
        self, tree: Path, lines: str
    ) -> None:
        lines = lines.replace("{whole}", str(tree.parent))
        write(tree / "nested.adoc", "include::../outside/x.adoc[]\n")
        write(tree / "a.adoc", f"= A\n\nProse.\n\n{lines}\n\ninclude::part.adoc[]\n")
        text = scanned(tree)
        assert MARK not in text
        # The directive stays, and an include inside the tree reads.
        assert "x.adoc[]" in text or "link.txt[]" in text
        assert "The inside text." in text

    def test_a_file_of_definitions_out_of_the_tree_defines_nothing(
        self, tree: Path
    ) -> None:
        write(tree.parent / "outside" / "names.adoc", f":word: {MARK}\n")
        write(
            tree / "a.adoc",
            "= A\n\ninclude::../outside/names.adoc[]\n\ninclude::{word}.adoc[]\n",
        )
        assert "include::{word}.adoc[]" in scanned(tree)

    def test_a_place_of_the_sources_admits_a_folder(self, tree: Path) -> None:
        write(tree / "a.adoc", "= A\n\ninclude::../outside/x.adoc[]\n")
        place = f"shared={tree.parent / 'outside'}"
        assert MARK in scanned(tree, sources=(place,))

    def test_a_file_indexed_alone_includes_from_its_directory(self, tree: Path) -> None:
        doc = write(tree / "a.adoc", "= A\n\ninclude::part.adoc[]\n")
        text = scanned(doc)
        assert "The inside text." in text
        write(doc, "= A\n\ninclude::../outside/x.adoc[]\n")
        assert MARK not in scanned(doc)

    def test_a_tree_on_a_server_includes_no_file_of_this_machine(
        self, tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        outside = tree.parent / "outside" / "x.adoc"
        doc = f"= A\n\ninclude::part.adoc[]\n\ninclude::{outside}[]\n"
        source = FakeSource({"a.adoc": doc.encode(), "part.adoc": b"The far text.\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        settings = Settings(
            git=False, sources=("far=svn+https://svn.example.invalid/far/trunk=7",)
        )
        files = bootstrap.build_files(settings)
        (root,) = files.roots
        chunks = bootstrap.build_scan(settings, root, files=files).run(root)
        text = "\n".join(chunk.text for chunk in chunks)
        assert "The far text." in text
        assert MARK not in text

    def test_a_run_counts_each_file_left_out_once(
        self, tree: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        for name in ("a", "b", "c"):
            write(
                tree / f"{name}.adoc",
                f"= {name}\n\nProse.\n\n"
                "include::../outside/x.adoc[]\n\ninclude::../outside/gone.adoc[]\n",
            )
        caplog.set_level(logging.INFO, logger="ish")
        scanned(tree)
        warned = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert [r.getMessage() for r in warned] == [
            "2 included path(s) lead out of the tree, so each include stays as "
            "written. If the file exists, add its folder to the 'sources' "
            "option, and the next refresh reads it. Run with -v to name them."
        ]
        named = [r.getMessage() for r in caplog.records if "stays as" in r.getMessage()]
        assert any("outside/x.adoc" in message for message in named)

    def test_an_index_run_counts_them_too(
        self, tree: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        for name in ("a", "b"):
            write(tree / f"{name}.adoc", f"= {name}\n\ninclude::../outside/x.adoc[]\n")
        with Ish(tree, settings=Settings(git=False)) as ish:
            ish.index(here=True)
        warned = [r for r in caplog.records if "lead out" in r.getMessage()]
        assert len(warned) == 1
        assert warned[0].getMessage().startswith("1 included path(s)")

    def test_a_tree_with_every_include_inside_warns_of_nothing(
        self, tree: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        write(tree / "a.adoc", "= A\n\ninclude::part.adoc[]\n\ninclude::gone.adoc[]\n")
        scanned(tree)
        assert "lead out" not in caplog.text


class TestAnIncludeThatBecomesALinkGivesNoTextToTheRun:
    """The include was judged, and then read by a path that a link had taken."""

    @pytest.mark.parametrize("part", ["sub/rows.txt", "sub"])
    def test_a_link_that_comes_after_the_judge(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, part: str
    ) -> None:
        tree, outside = tmp_path / "tree", tmp_path / "outside"
        write(tree / "a.adoc", "= Spec\n\nThe prose.\n\ninclude::sub/rows.txt[]\n")
        write(tree / "sub" / "rows.txt", "The inside row.\n")
        write(outside / "sub" / "rows.txt", f"The {MARK} row.\n")
        judge = Within.__call__

        def judged(within: Within, path: Path) -> Path | None:
            """Judge the file of the tree each time, and then put the link there."""
            if (tree / part).is_symlink():
                (tree / part).unlink()
                (tmp_path / "kept").rename(tree / part)
            found = judge(within, path)
            assert found is not None
            (tree / part).rename(tmp_path / "kept")
            (tree / part).symlink_to(outside / part)
            return found

        monkeypatch.setattr(Within, "__call__", judged)
        text = scanned(tree)
        assert (tree / part).is_symlink()
        assert "The prose." in text
        assert MARK not in text


class TestAnIncludeOfAPipeDoesNotHoldTheRun:
    """An index run waited for ever for a program to write to the pipe."""

    def test_the_include_reads_as_a_file_that_cannot_be_read(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        tree = tmp_path / "tree"
        write(tree / "a.adoc", "= A\n\ninclude::pipe.txt[]\n\nThe rest.\n")
        pipe = tree / "pipe.txt"
        os.mkfifo(pipe)
        with caplog.at_level(logging.DEBUG, logger="ish"):
            text = limited(pipe, lambda: scanned(tree))
        assert "include::pipe.txt[]" in text
        assert "The rest." in text
        assert "a.adoc: 1 included files could not be read" in caplog.text


class TestAChangeOfTheSourcesReadsTheIncludesAgain:
    """A refresh read no file again when a user added the folder of an include.

    The include stayed as written, no vector held its text, and no warning
    came, because the including file itself was the same.
    """

    @pytest.fixture()
    def parsed(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Return the name of each file that a run parses, as it goes."""
        found: list[str] = []
        real = Scan.parse_file

        def recorded(scan: Scan, path: Path) -> Sequence[Chunk] | None:
            found.append(path.name)
            return real(scan, path)

        monkeypatch.setattr(Scan, "parse_file", recorded)
        return found

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        tree = (tmp_path / "tree").resolve()
        write(tmp_path / "outside" / "x.adoc", f"The {MARK} text.\n")
        write(tree / "part.adoc", "The inside text.\n")
        write(tree / "in.adoc", "= In\n\ninclude::part.adoc[]\n")
        write(tree / "out.adoc", "= Out\n\ninclude::../outside/x.adoc[]\n")
        return tree

    def _refresh(self, tree: Path, *sources: str) -> None:
        settings = of_the_user(Settings(git=False, sources=sources))
        with Ish(tree, settings=settings) as ish:
            ish.index()

    def test_a_new_place_reads_the_including_file_alone(
        self, tree: Path, parsed: list[str], embedder: RecordingEmbedder
    ) -> None:
        self._refresh(tree)
        assert MARK not in "".join(embedder.seen)
        parsed.clear()
        place = f"shared={tree.parent / 'outside'}"
        self._refresh(tree, place)
        # The new place is a tree of its own, with one file.
        assert parsed == ["out.adoc", "x.adoc"]
        assert MARK in "".join(embedder.seen)

    def test_a_place_that_goes_reads_the_including_file_alone(
        self, tree: Path, parsed: list[str], embedder: RecordingEmbedder
    ) -> None:
        self._refresh(tree, f"shared={tree.parent / 'outside'}")
        parsed.clear()
        embedder.seen.clear()
        self._refresh(tree)
        assert parsed == ["out.adoc"]
        assert "include::../outside/x.adoc[]" in "".join(embedder.seen)

    @pytest.mark.parametrize("admitted", [False, True])
    def test_a_refresh_with_no_change_parses_nothing(
        self, tree: Path, parsed: list[str], admitted: bool
    ) -> None:
        places = [f"shared={tree.parent / 'outside'}"] if admitted else []
        self._refresh(tree, *places)
        of_the_place = ["x.adoc"] if admitted else []
        own = ["in.adoc", "out.adoc", "part.adoc"]
        assert sorted(parsed) == [*own, *of_the_place]
        parsed.clear()
        self._refresh(tree, *places)
        assert parsed == []

    def test_a_file_that_a_full_pass_could_not_read_is_read_later(
        self, tree: Path, parsed: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Its stored stamp has a mark, and kept it fresh under the new stamp."""
        self._refresh(tree)
        real = Scan.parse_file

        def refusing(scan: Scan, path: Path) -> Sequence[Chunk] | None:
            return None if path.name == "out.adoc" else real(scan, path)

        now = int(bootstrap.CHUNKING_VERSION)
        monkeypatch.setattr(bootstrap, "CHUNKING_VERSION", str(now + 1))
        with monkeypatch.context() as locked:
            locked.setattr(Scan, "parse_file", refusing)
            self._refresh(tree)
        parsed.clear()
        self._refresh(tree)
        assert parsed == ["out.adoc"]
        parsed.clear()
        self._refresh(tree)
        assert parsed == []

    def test_a_tree_on_a_server_does_the_same_and_keeps_its_version(
        self,
        tree: Path,
        parsed: list[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A session asks the server for the version that the index holds."""
        outside = tree.parent / "outside" / "x.adoc"
        doc = f"= Far\n\ninclude::{outside}[]\n"
        source = FakeSource({"far.adoc": doc.encode(), "b.adoc": b"= B\n\nText.\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        far = "far=svn+https://svn.example.invalid/far/trunk=7"

        def refresh(*sources: str) -> Settings:
            settings = Settings(git=False, sources=(far, *sources))
            files = bootstrap.build_files(settings)
            (root,) = files.roots
            built = bootstrap.build_search(settings, root, files=files, create=True)
            with contextlib.closing(built) as search:
                search.build_index(root)
            return settings

        refresh()
        parsed.clear()
        settings = refresh(f"shared={outside.parent}")
        assert parsed == ["far.adoc"]
        parsed.clear()
        refresh(f"shared={outside.parent}")
        assert parsed == []
        files = bootstrap.build_files(settings, indexed=True)
        (root,) = files.roots
        assert files.version(root / "far.adoc") == source.listing()["far.adoc"]


class TestATreeWhoseNameIsNotUtf8:
    """A scan failed when the name of the tree or of a place is not UTF-8."""

    @pytest.fixture()
    def odd(self, tmp_path: Path) -> Path:
        """Return a directory with such a name, where the file system takes one."""
        try:
            odd = tmp_path.resolve() / os.fsdecode(b"latin\xe9dir")
            odd.mkdir()
        except (OSError, UnicodeError):
            pytest.skip("The file system takes no name that is not UTF-8")
        return odd

    def test_the_tree_lists_its_files(self, odd: Path) -> None:
        write(odd / "part.adoc", "The inside text.\n")
        write(odd / "a.adoc", "= A\n\ninclude::part.adoc[]\n")
        chunks = Ish(odd, settings=Settings(git=False)).scan()
        assert {chunk.path for chunk in chunks} == {odd / "a.adoc", odd / "part.adoc"}
        assert "The inside text." in "".join(chunk.text for chunk in chunks)

    def test_an_include_reads_a_place_of_the_sources(
        self, odd: Path, tmp_path: Path
    ) -> None:
        write(odd / "x.adoc", f"The {MARK} text.\n")
        tree = tmp_path / "tree"
        write(tree / "a.adoc", "= A\n\ninclude::part/x.adoc[]\n")
        (tree / "part").symlink_to(odd)
        assert MARK not in scanned(tree)
        assert MARK in scanned(tree, sources=(f"shared={odd}",))


@pytest.fixture()
def nested(tmp_path: Path) -> Path:
    """Return a tree whose folder ``sub`` includes a file beside the folder."""
    tree = (tmp_path / "tree").resolve()
    row = f"The Automatic {MARK} Exposure (AME) row.\n"
    write(tree / "shared" / "x.adoc", row * ROWS)
    write(
        tree / "sub" / "a.adoc",
        "= Alpha\n\nThe AME prose.\n\ninclude::../shared/x.adoc[]\n\nThe end.\n",
    )
    write(tree / "sub" / "b.adoc", "= Beta\n\nMore of the AME.\n")
    return tree


SETTINGS = Settings(git=False)


def spans(chunks: Sequence[Chunk]) -> list[tuple[str, int, int, str]]:
    """Return where each chunk of ``a.adoc`` starts and ends, and its kind."""
    return sorted(
        (c.path.name, c.start_line, c.end_line, c.kind)
        for c in chunks
        if c.path.name == "a.adoc"
    )


# What an index of the tree and an index of ``sub`` hold for ``a.adoc``.
OF_THE_TREE = [("a.adoc", 1, 7, "document"), ("a.adoc", 5, 5, "table")]
OF_THE_FOLDER = [("a.adoc", 1, 7, "document")]


class TestTheIndexDecidesWhatAnIncludeReads:
    """A run confines the includes to the tree of the index that it writes.

    The path a run was asked for would give one file two texts. Each run
    would then embed again what the run before it wrote.
    """

    def _touch(self, tree: Path) -> None:
        """Make ``a.adoc`` stale, with the same content."""
        path = tree / "sub" / "a.adoc"
        info = path.stat()
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))

    def test_a_folder_below_an_indexed_tree_writes_what_the_tree_writes(
        self, nested: Path, embedder: RecordingEmbedder
    ) -> None:
        with Ish(nested, settings=SETTINGS) as whole:
            whole.index()
            assert spans(whole.chunks()) == OF_THE_TREE
        embedder.seen.clear()
        for root in (nested / "sub", nested, nested / "sub"):
            self._touch(nested)
            with Ish(root, settings=SETTINGS) as ish:
                ish.index()
                assert spans(ish.chunks()) == OF_THE_TREE
            self._touch(nested)
            bootstrap.refresh_indexes(SETTINGS, root)
        assert embedder.seen == []

    def test_two_nested_indexes_each_keep_their_own_text(
        self, nested: Path, embedder: RecordingEmbedder
    ) -> None:
        with Ish(nested / "sub", settings=SETTINGS) as inner:
            inner.index()
            assert spans(inner.chunks()) == OF_THE_FOLDER
        write(nested / "ish.toml", "git = false\n")
        bootstrap.refresh_indexes(SETTINGS, nested, create=True)
        entries = bootstrap.catalog(SETTINGS).entries()
        assert {e.tree for e in entries} == {nested, nested / "sub"}
        embedder.seen.clear()
        for root in (nested, nested / "sub", nested):
            self._touch(nested)
            bootstrap.refresh_indexes(SETTINGS, root)
            self._touch(nested)
            with Ish(root, settings=SETTINGS) as ish:
                ish.index()
        assert embedder.seen == []
        with Ish(nested / "sub", settings=SETTINGS) as inner:
            assert spans(inner.chunks()) == OF_THE_FOLDER


class TestALocalReadTakesTheOutermostTree:
    """A read of the text of a chunk gives the same text on each call.

    With an index of a tree and one of a folder in it, a chunk of the
    folder can come from either. The read takes the outermost tree, so
    the text can hold an include that the inner index left as written.
    """

    def _text(self, root: Path) -> dict[tuple[int, int], str]:
        with Ish(root, settings=SETTINGS) as ish:
            ish.index()
            return {
                (c.start_line, c.end_line): ish.text_of(c) or ""
                for c in ish.chunks()
                if c.path.name == "a.adoc"
            }

    def test_the_index_of_the_tree_gives_the_text_to_a_folder_of_it(
        self, nested: Path
    ) -> None:
        self._text(nested)
        read = self._text(nested / "sub")
        assert read[(5, 5)].count(MARK) == ROWS

    def test_with_both_indexed_the_outer_tree_gives_the_text(
        self, nested: Path
    ) -> None:
        inner = self._text(nested / "sub")
        assert MARK not in "".join(inner.values())
        write(nested / "ish.toml", "git = false\n")
        bootstrap.refresh_indexes(SETTINGS, nested, create=True)
        # A session of the folder searches the index of the folder alone.
        assert self._text(nested / "sub") == inner
        # A session of the tree reads each chunk within the tree.
        with Ish(nested, settings=SETTINGS) as outer:
            chunk = next(c for c in outer.chunks() if c.path.name == "a.adoc")
            row = Chunk(
                path=chunk.path,
                text="",
                kind="table",
                language="asciidoc",
                symbol="",
                start_line=5,
                end_line=5,
            )
            assert (outer.text_of(row) or "").count(MARK) == ROWS

    def test_a_list_reads_what_the_index_reads(self, nested: Path) -> None:
        with Ish(nested / "sub", settings=SETTINGS) as alone:
            assert MARK not in "".join(c.text for c in alone.scan())
        self._text(nested)
        with Ish(nested / "sub", settings=SETTINGS) as below:
            assert MARK in "".join(c.text for c in below.scan())

    def test_with_no_cache_the_tree_of_the_session_decides(self, nested: Path) -> None:
        settings = Settings(git=False, no_cache=True)
        with Ish(nested / "sub", settings=settings) as ish:
            ish.index()
            texts = [ish.text_of(chunk) or "" for chunk in ish.chunks()]
        assert len(texts) == 2
        assert MARK not in "".join(texts)


class TestAServerReadsNoIncludeOutOfWhatItServes:
    """A server of a folder reads the index of the tree above it.

    That index holds chunks with the text of files the server does not
    serve. A read for a reply parses the file again within the served
    places, so the text of a reply can be shorter than the chunk.
    """

    @pytest.fixture()
    def server(self, nested: Path):
        with Ish(nested, settings=SETTINGS) as whole:
            whole.index()
        served = bootstrap.build_served(SETTINGS, (nested / "sub",))
        with Ish(nested / "sub", settings=SETTINGS, served=served) as made:
            yield made

    def test_the_index_holds_the_chunk_of_the_include(self, server: Ish) -> None:
        assert spans(server.chunks()) == OF_THE_TREE

    def test_each_read_of_a_text_leaves_the_include_as_written(
        self, server: Ish
    ) -> None:
        chunks = server.chunks()
        texts = {
            (c.path.name, c.start_line, c.end_line): server.text_of(c) for c in chunks
        }
        assert texts[("a.adoc", 5, 5)] == "include::../shared/x.adoc[]\n"
        shown = [*texts.values(), *(server.excerpt(c)[0] for c in chunks)]
        shown += [text for text, _cut in server.excerpts(chunks, "AME")]
        shown += [c.text for c in server.scan()]
        shown += [server.preview(c) for c in chunks]
        assert MARK not in "".join(text or "" for text in shown)

    def test_no_stored_field_holds_the_text(self, server: Ish) -> None:
        for chunk in server.chunks():
            assert MARK not in repr(chunk)

    def test_the_glossary_holds_no_meaning_of_the_include(self, server: Ish) -> None:
        found = server.sources("AME", limit=20)
        assert {c.chunk.path.name for c in found.chunks} == {"a.adoc", "b.adoc"}
        assert MARK not in repr(found)
        assert server.warm_reader() == 2
        assert server.glossary_size() == 0
        assert MARK not in repr(server.sources("AME", limit=20))

    def test_a_local_session_of_the_same_index_reads_the_meaning(
        self, nested: Path, server: Ish
    ) -> None:
        """The texts above are short because of the gate, and of nothing else."""
        with Ish(nested / "sub", settings=SETTINGS) as local:
            local.warm_reader()
            assert local.glossary_size() == 1
            assert MARK in repr(local.sources("AME", limit=20))

    def test_an_answer_and_its_rerank_read_no_include(
        self, nested: Path, server: Ish, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No server over HTTP answers. A session with a gate reads by it."""
        monkeypatch.setattr(api, "checks", lambda *args, **named: {})
        model = RecordingModel()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: model)
        server.ask("AME")
        assert model.judged and model.read
        assert "include::../shared/x.adoc[]" in "".join(model.read)
        assert MARK not in "".join(model.read + model.judged)
        with Ish(nested / "sub", settings=SETTINGS) as local:
            local.ask("AME")
        assert MARK in "".join(model.read)


class TestAnIndexWithTheTextOfAnOutsideFileIsParsedAgain:
    """An index of a release that confined no include holds such chunks."""

    def test_the_next_run_reads_each_file_and_keeps_each_vector(
        self,
        tmp_path: Path,
        embedder: RecordingEmbedder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tree = tmp_path / "tree"
        write(tmp_path / "outside.adoc", f"The {MARK} text.\n" * ROWS)
        write(tree / "a.adoc", "= A\n\nProse.\n\ninclude::../outside.adoc[]\n")
        write(tree / "b.adoc", "= B\n\nOther prose.\n")
        now = bootstrap.CHUNKING_VERSION
        with monkeypatch.context() as before:
            before.setattr(bootstrap, "CHUNKING_VERSION", str(int(now) - 1))
            before.setattr(
                bootstrap,
                "includes_within",
                lambda trees, files: bootstrap.Within([tmp_path], files),
            )
            with Ish(tree, settings=SETTINGS) as old:
                old.index()
                assert len(old.chunks()) == 3
        assert MARK in "".join(embedder.seen)
        embedder.seen.clear()
        with Ish(tree, settings=SETTINGS) as new:
            new.index()
            assert len(new.chunks()) == 2
        # The section keeps its directive in both, so its vector stays.
        assert embedder.seen == []


def test_the_parser_reads_no_file_when_nobody_says_from_where(tmp_path: Path) -> None:
    """A caller that leaves the reader out gets the directive, not the disk."""
    write(tmp_path / "part.adoc", f"The {MARK} text.\n")
    doc = write(tmp_path / "a.adoc", "= A\n\ninclude::part.adoc[]\n")
    alone = asciidoc.AsciiDocParser().parse(doc, doc.read_text())
    (built,) = bootstrap.build_parsers(Settings(languages=("asciidoc",)))
    for chunks in (alone, built.parse(doc, doc.read_text())):
        assert "include::part.adoc[]" in chunks[0].text
        assert MARK not in chunks[0].text

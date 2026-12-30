"""Test where a source opens, and the private copy of the text a server sent."""

import re
from pathlib import Path

import pytest

from ish.adapters.parser import PARSERS, documents
from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange
from ish.interfaces.copies import NO_TEXT, Opening, copy_of, opening

DOCUMENTS = documents(PARSERS)
DECK = Chunk(
    Path("talks/plan.pptx"), "", "slide", "pptx", "Plan", 1, 1, place=SlideRange(3, 3)
)
CODE = Chunk(Path("src/boot.c"), "", "function", "cpp", "arm", 12, 27)


@pytest.fixture(autouse=True)
def runtime(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def test_the_copy_keeps_the_name_the_lines_and_the_suffix_of_the_file() -> None:
    copy = copy_of(DECK, "text")
    assert copy.name.startswith("plan-1-1-")
    assert copy.suffix == ".pptx"


def test_the_text_of_an_office_file_is_named_as_text() -> None:
    """A copy named .pptx held text, which no program opened."""
    copy = copy_of(DECK, "the plan", ".txt")
    assert copy.suffix == ".txt"
    assert copy.read_text() == "the plan"


def test_two_files_of_one_name_get_two_copies() -> None:
    """Two README.md files of one line range shared a copy, so one showed the other."""
    first = Chunk(Path("a/README.md"), "", "section", "markdown", "A", 1, 20)
    second = Chunk(Path("b/README.md"), "", "section", "markdown", "B", 1, 20)
    one, two = copy_of(first, "text of a"), copy_of(second, "text of b")
    assert one != two
    assert (one.read_text(), two.read_text()) == ("text of a", "text of b")
    # The same source writes the same copy again.
    assert copy_of(first, "text of a, later") == one


def test_one_path_on_two_servers_gets_two_copies() -> None:
    """The hash held the path alone, so one server showed the text of the other."""
    here, there = "https://a.example.invalid/mcp", "https://b.example.invalid/mcp"
    for whole in (False, True):
        one = copy_of(CODE, "text of a", origin=here, whole=whole)
        two = copy_of(CODE, "text of b", origin=there, whole=whole)
        assert (one.read_text(), two.read_text()) == ("text of a", "text of b")
        # No part of the address shows in the name.
        assert re.fullmatch(r"boot(-12-27)?-[0-9a-f]{8}\.c", one.name)
        assert copy_of(CODE, "text of a", origin=here, whole=whole) == one


def test_only_this_user_reads_a_copy() -> None:
    copy = copy_of(CODE, "int arm(void);")
    assert copy.stat().st_mode & 0o777 == 0o600
    assert copy.parent.stat().st_mode & 0o777 == 0o700


class TestOpening:
    def test_a_source_of_this_machine_opens_its_file_at_its_line(self) -> None:
        assert opening(CODE, documents=DOCUMENTS, remote=False) == Opening(
            Path("src/boot.c"), 12
        )

    def test_an_office_file_of_this_machine_opens_in_its_own_program(self) -> None:
        assert opening(DECK, documents=DOCUMENTS, remote=False) == Opening(
            DECK.path, own_program=True
        )

    def test_a_source_of_a_server_opens_a_copy_of_the_text_it_sent(self) -> None:
        found = opening(CODE, documents=DOCUMENTS, remote=True, text="int arm(void);")
        assert found.file is not None
        assert found.file.read_text() == "int arm(void);"
        assert (found.line, found.own_program, found.missing) == (1, False, "")

    def test_an_office_file_of_a_server_opens_as_text(self) -> None:
        found = opening(DECK, documents=DOCUMENTS, remote=True, text="slide three")
        assert found.file is not None
        assert found.file.suffix == ".txt"

    @pytest.mark.parametrize("text", [None, ""])
    def test_a_source_of_a_server_with_no_text_opens_nothing(
        self, text: str | None
    ) -> None:
        """The page of the server asked a browser for a token, and gave 401."""
        assert opening(CODE, documents=DOCUMENTS, remote=True, text=text) == Opening(
            missing=NO_TEXT
        )


class TestAWholeFileOfAServer:
    """A source of a server opened as its chunk alone, not as its whole file.

    A person who opens a source wants the file around it, at the line.
    """

    FILE = "int boot(void);\n\nint arm(void)\n{\n    return 1;\n}\n"

    def test_the_whole_file_opens_at_the_line_of_the_chunk(self) -> None:
        found = opening(
            CODE,
            documents=DOCUMENTS,
            remote=True,
            text="int arm(void);",
            whole=lambda: Whole(self.FILE),
        )
        assert found.file is not None
        assert found.file.read_text() == self.FILE
        assert (found.line, found.own_program, found.note) == (12, False, "")

    def test_a_copy_of_the_whole_file_keeps_its_suffix_and_has_no_lines(self) -> None:
        whole = copy_of(CODE, self.FILE, whole=True)
        part = copy_of(CODE, "int arm(void);")
        assert whole.suffix == part.suffix == ".c"
        assert whole.name.startswith("boot-")
        assert "-12-27-" not in whole.name
        assert "-12-27-" in part.name
        assert whole != part

    def test_the_chunk_opens_with_a_note_when_the_whole_file_does_not(
        self,
    ) -> None:
        reason = "The server runs ish 0.22.1, which has no read_file tool."
        found = opening(
            CODE,
            documents=DOCUMENTS,
            remote=True,
            text="int arm(void);",
            whole=lambda: Whole(None, reason),
        )
        assert found.file is not None
        assert found.file.read_text() == "int arm(void);"
        assert found.line == 1
        assert found.note == f"Only lines 12-27 of boot.c open. {reason}"

    def test_the_text_of_the_chunk_is_read_only_when_the_whole_file_fails(
        self,
    ) -> None:
        read: list[str] = []

        def text() -> str:
            read.append("chunk")
            return "int arm(void);"

        opening(
            CODE, documents=DOCUMENTS, remote=True, text=text, whole=lambda: Whole("x")
        )
        assert read == []
        found = opening(
            CODE,
            documents=DOCUMENTS,
            remote=True,
            text=text,
            whole=lambda: Whole(None, "gone"),
        )
        assert read == ["chunk"]
        assert found.file is not None

    def test_a_document_opens_as_the_text_of_its_chunk(self) -> None:
        def whole() -> Whole:
            raise AssertionError("a document has no whole text to open")

        found = opening(
            DECK, documents=DOCUMENTS, remote=True, text="slide three", whole=whole
        )
        assert found.file is not None
        assert found.file.suffix == ".txt"
        assert found.note == ""

    def test_no_text_at_all_says_why_the_whole_file_did_not_open(self) -> None:
        found = opening(
            CODE,
            documents=DOCUMENTS,
            remote=True,
            text=lambda: None,
            whole=lambda: Whole(None, "The index holds no file src/boot.c."),
        )
        assert found == Opening(
            missing=f"{NO_TEXT} The index holds no file src/boot.c."
        )

    def test_the_lines_of_the_chunk_come_with_the_copy(self) -> None:
        """An editor marks them, and a copy of a chunk starts at its first line."""
        two = "int arm(void)\n{\n"
        whole = opening(
            CODE, documents=DOCUMENTS, remote=True, whole=lambda: Whole(self.FILE)
        )
        part = opening(
            CODE,
            documents=DOCUMENTS,
            remote=True,
            text=two,
            whole=lambda: Whole(None, "gone"),
        )
        slide = opening(DECK, documents=DOCUMENTS, remote=True, text="slide three")
        here = opening(CODE, documents=DOCUMENTS, remote=False)
        assert whole.lines == (12, 27)
        assert part.lines == (1, 2)
        assert slide.lines == (1, 1)
        assert here.lines is None
        # The name of a text can end in .txt too, so a client asks this field.
        assert slide.document
        assert not (whole.document or part.document or here.document)


class TestAWebPage:
    """A result of a wiki opens the page, and not a copy of the text ish read."""

    PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345"
    NOTES = Chunk(Path("Notes (12345).md"), "", "section", "markdown", "Boot", 3, 9)

    @pytest.mark.parametrize("remote", [True, False])
    @pytest.mark.parametrize("chunk", [NOTES, DECK])
    def test_the_page_opens_with_no_file_and_no_read(
        self, chunk: Chunk, remote: bool, runtime: Path
    ) -> None:
        def read() -> Whole:
            raise AssertionError("a page needs no text of ish")

        found = opening(
            chunk,
            documents=DOCUMENTS,
            remote=remote,
            text=lambda: str(read()),
            whole=read,
            page=self.PAGE,
        )
        assert found == Opening(address=self.PAGE)
        assert found.file is None
        assert list(runtime.iterdir()) == []

    @pytest.mark.parametrize("page", ["", "calc:///x", "file:///etc/passwd"])
    def test_an_address_that_no_browser_opens_leaves_the_copy(self, page: str) -> None:
        found = opening(
            self.NOTES, documents=DOCUMENTS, remote=True, text="# Boot", page=page
        )
        assert found.address == ""
        assert found.file is not None
        assert found.file.read_text() == "# Boot"


class TestAServerDoesNotChooseWhereACopyGoes:
    """A copy took its name from the path of the server, with each character.

    A server names each file of its tree, so the name can hold what an
    editor, a shell, or a file system reads as more than a name.
    """

    @pytest.mark.parametrize(
        "path",
        [
            "../../.bashrc",
            "/etc/passwd",
            "a/..",
            "..",
            ".",
            "",
            "src/a|quit.c",
            "src/`touch x`.c",
            "src/$(touch x).c",
            "src/a\nb.c",
            "src/a\x1b]0;x\x07.c",
            "src/a\x00b.c",
            "src/%{system('x')}.c",
            "src/# < > * ? [a] {b} ' \" \\.c",
            "term://sh",
            "src/a.c|quit",
            "src/a.`x`",
            "src/a\udcff.c",
            "src/a\u202ec.txt",
        ],
    )
    @pytest.mark.parametrize("whole", [True, False], ids=["whole", "chunk"])
    def test_the_copy_stays_in_its_directory_under_a_plain_name(
        self, path: str, whole: bool
    ) -> None:
        chunk = Chunk(Path(path), "", "function", "cpp", "arm", 1, 2)
        copy = copy_of(chunk, "int arm(void);", whole=whole)
        folder = copy_of(CODE, "x").parent
        assert copy.parent == folder
        assert copy.resolve().parent == folder.resolve()
        assert re.fullmatch(r"[\w.+ -]+", copy.name)
        assert copy.read_text() == "int arm(void);"

    def test_a_very_long_name_is_cut_and_keeps_two_files_apart(self) -> None:
        """A name past 255 bytes gave an error of the file system."""
        long = "\u00e5" * 5_000
        paths = [Path(f"{long}{end}.{long}") for end in ("a", "b")]
        one, two = (
            copy_of(Chunk(path, "", "function", "cpp", "arm", 1, 2), "x")
            for path in paths
        )
        assert one != two
        assert len(one.name.encode()) < 255

    def test_a_text_with_half_a_character_is_written(self) -> None:
        """A JSON reply can hold one half of an emoji, which UTF-8 cannot."""
        assert copy_of(CODE, "a\ud83db").read_text() == "a?b"

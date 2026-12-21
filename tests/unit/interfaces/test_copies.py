"""Test where a source opens, and the private copy of the text a server sent."""

from pathlib import Path

import pytest

from ish.adapters.parser import PARSERS, documents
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

"""Test the private copy of the text of a source of a server."""

from pathlib import Path

from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange
from ish.interfaces.copies import copy_of

DECK = Chunk(
    Path("talks/plan.pptx"), "", "slide", "pptx", "Plan", 1, 1, place=SlideRange(3, 3)
)


def test_the_copy_keeps_the_suffix_of_the_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert copy_of(DECK, "text").name == "plan-1-1.pptx"


def test_the_text_of_an_office_file_is_named_as_text(tmp_path, monkeypatch) -> None:
    """A copy named .pptx held text, which no program opened."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    copy = copy_of(DECK, "the plan", ".txt")
    assert copy.name == "plan-1-1.txt"
    assert copy.read_text() == "the plan"

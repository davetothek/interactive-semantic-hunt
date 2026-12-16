"""Give each test of a PDF reader a fresh record of outages, on a clock it moves."""

import pytest

from ish.adapters.parser.pdf import parser as parser_module


class Clock:
    """A clock a test moves by hand."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch) -> Clock:
    """Return the clock of a fresh ``OUTAGES``."""
    ticking = Clock()
    monkeypatch.setattr(parser_module, "OUTAGES", parser_module.Outages(ticking))
    return ticking

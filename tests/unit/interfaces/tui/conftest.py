"""Fixtures that every test of a Textual interface gets."""

import time

import pytest


@pytest.fixture(autouse=True)
def lasting_notices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep each notice until its test ends, however slow the machine is.

    A notice lasts a few real seconds, and a read of the notices drops one
    that expired. The toast of a notice also starts a real timer, for the
    time that the notice has left, and then removes it. Hold the time that
    Textual reads for both an hour back, so each notice has an hour left.
    """
    held = time.time() - 3600
    monkeypatch.setattr("textual.notifications.time", lambda: held)

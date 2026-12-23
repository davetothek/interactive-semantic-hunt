"""Fixtures that every test of a Textual interface gets."""

import time

import pytest
from textual.app import App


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


@pytest.fixture(autouse=True)
def workers_end_before_the_widgets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel the workers of a window before its widgets go, as a real quit does.

    `App.run_async` cancels the workers, and then removes the widgets. At
    the end of a test, `App.run_test` removes the widgets alone. A worker
    that draws after that finds no widget, and its NoMatches fails the test.
    """
    shutdown = App._shutdown

    async def shut_down(app: App) -> None:
        app.workers.cancel_all()
        await shutdown(app)

    monkeypatch.setattr(App, "_shutdown", shut_down)

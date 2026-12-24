"""Test the source view of ``ish gui``: a whole file, with the lines of a result marked.

A click on a result of Search, and a button of a source in Chat, open the
view. It shows the file the session reads, in a part around the result
when the file is long, and it marks the lines of the result.
"""

import threading
from dataclasses import replace
from pathlib import Path

import pytest
from nicegui.testing.user import User

from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.interfaces.conversation import READING_AGAIN
from ish.interfaces.gui import app, source_view, theme
from ish.interfaces.palettes import contrast
from ish.interfaces.python.session import Reread
from ish.settings import Settings
from tests.unit.interfaces.gui.test_app import (
    FakeRemote,
    FakeSession,
    Opened,
    chunk,
    every_chunk,
    opened_all,
    simulate,
    view_read,
    with_server,
)
from tests.unit.interfaces.gui.test_chat import token_of
from tests.unit.interfaces.gui.test_search import press

SMALL = "def alpha():\n    pass\n\ndef beta():\n    x = 1\n    y = 2\n"
LONG = "".join(f"line {n}\n" for n in range(1, 5001))


def shown(user: User, marker: str) -> str:
    """Return the content, or the text, of the element of *marker*."""
    element = max(user.find(marker=marker).elements, key=lambda e: e.id)
    return getattr(element, "content", None) or element.text


async def read_beta(user: User, window: app.Window, session: FakeSession) -> str:
    """Click the second result twice, and return the code the view draws."""
    await every_chunk(window)
    user.find(marker="result-1").click()
    user.find(marker="result-1").click()
    await view_read()
    return shown(user, "view-code")


def reading(text: str, **kw) -> FakeSession:
    """Return a session whose files all read as *text*."""
    session = FakeSession(**kw)
    session.whole = lambda _chunk: Whole(text)  # type: ignore[method-assign]
    return session


class TestPartOfAFile:
    def test_a_short_file_shows_whole_and_says_nothing(self) -> None:
        part = source_view.part_of(SMALL, 5, 6)
        assert (part.text, part.first, part.last, part.total) == (SMALL, 1, 6, 6)
        assert source_view.part_note(part) == ""

    def test_an_empty_file_has_no_part_and_no_note(self) -> None:
        part = source_view.part_of("", 1, 1)
        assert (part.text, part.total) == ("", 0)
        assert source_view.part_note(part) == ""

    def test_a_long_file_shows_the_context_above_the_result_and_then_ends(
        self,
    ) -> None:
        part = source_view.part_of(LONG, 3000, 3001)
        assert part.first == 3000 - source_view.CONTEXT_LINES
        assert part.last == part.first + source_view.MAX_LINES - 1
        assert part.text.startswith(f"line {part.first}\n")
        assert part.total == 5000
        note = source_view.part_note(part)
        assert note.startswith("Showing lines 2800-4799 of 5000.")
        assert "editor" in note

    def test_a_result_near_the_end_keeps_its_lines(self) -> None:
        part = source_view.part_of(LONG, 4999, 5000)
        assert part.last == 5000
        assert part.text.endswith("line 5000\n")

    def test_a_result_past_the_end_is_held_to_the_last_line(self) -> None:
        part = source_view.part_of(SMALL, 90, 91)
        assert part.last == 6

    def test_a_long_line_is_cut_and_the_note_says_so(self) -> None:
        text = "short\n" + "x" * 5000 + "\nshort\n"
        part = source_view.part_of(text, 1, 1)
        line = part.text.split("\n")[1]
        assert line == "x" * source_view.MAX_LINE_CHARS + "…"
        assert source_view.part_note(part).startswith("Showing lines 1-3 of 3.")
        assert "cuts a long line" in source_view.part_note(part)

    def test_lines_past_the_character_bound_leave_from_the_end(self) -> None:
        wide = "y" * 1000 + "\n"
        text = wide * 1000
        part = source_view.part_of(text, 1, 1)
        assert part.first == 1
        assert len(part.text) <= source_view.MAX_CHARS
        assert part.last == source_view.MAX_CHARS // len(wide)

    def test_context_above_the_result_leaves_first_when_the_budget_is_spent(
        self,
    ) -> None:
        wide = "y" * 1000 + "\n"
        part = source_view.part_of(wide * 1000, 300, 300)
        assert len(part.text) <= source_view.MAX_CHARS
        assert part.first <= 300 <= part.last


class TestTheViewOpens:
    def test_a_second_click_on_a_result_draws_its_file_with_its_lines_marked(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            code = await read_beta(user, window, session)
            # The lines of beta, 5 and 6, are marked, and no other.
            assert code.count('<span class="hll">') == 2
            assert "linenos" in code
            assert shown(user, "view-note") == ""
            assert shown(user, "view-path") == "src/beta.py"
            assert shown(user, "view-lines") == "lines 5-6"
            assert window.source_view.dialog.value

        session = reading(SMALL)
        simulate(session, test, tmp_path)

    def test_the_view_says_that_it_reads_until_the_file_comes(
        self, tmp_path: Path
    ) -> None:
        hold = threading.Event()
        session = FakeSession()

        def slow(_chunk: Chunk) -> Whole:
            hold.wait(5)
            return Whole(SMALL)

        session.whole = slow  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="result-1").click()
            user.find(marker="result-1").click()
            assert shown(user, "view-note") == source_view.READING
            hold.set()
            await view_read()
            assert shown(user, "view-note") == ""

        simulate(session, test, tmp_path)

    def test_a_long_file_shows_a_part_and_says_so(self, tmp_path: Path) -> None:
        far = replace(chunk("beta"), start_line=3000, end_line=3001)
        session = FakeSession([far])
        session.whole = lambda _chunk: Whole(LONG)  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="result-0").click()
            user.find(marker="result-0").click()
            await view_read()
            code = shown(user, "view-code")
            assert '<span class="linenos">3000</span>' in code
            assert '<span class="linenos">100</span>' not in code
            assert code.count('<span class="hll">') == 2
            assert shown(user, "view-note").startswith(
                "Showing lines 2800-4799 of 5000."
            )

        simulate(session, test, tmp_path)

    def test_a_file_reaches_the_page_only_as_escaped_html(self, tmp_path: Path) -> None:
        hostile = "<script>alert(1)</script>\n<img src=x onerror=alert(2)>\n"
        session = reading(hostile)

        async def test(user: User, window: app.Window) -> None:
            code = await read_beta(user, window, session)
            assert "<script>" not in code
            assert "<img" not in code
            assert "&lt;" in code and "&gt;" in code

        simulate(session, test, tmp_path)

    def test_the_button_opens_the_source_in_the_editor(self, tmp_path: Path) -> None:
        opened = Opened()
        settings = Settings(editor="code -g {file}:{line}")
        session = reading(SMALL, settings=settings)

        async def test(user: User, window: app.Window) -> None:
            await read_beta(user, window, session)
            assert opened.commands == []
            user.find(marker="view-edit").click()
            await opened_all()
            assert [words for words, _file in opened.commands] == [
                ["code", "-g", "/tree/src/beta.py:5"]
            ]
            # The view stays open behind the program.
            assert window.source_view.dialog.value

        simulate(session, test, tmp_path, start=opened)

    def test_the_read_file_button_and_the_v_key_open_the_view(
        self, tmp_path: Path
    ) -> None:
        session = reading(SMALL)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            assert window.source_view.dialog.value
            window.source_view.dialog.close()
            assert not window.source_view.dialog.value
            press(user, "j")
            press(user, "v")
            await view_read()
            assert window.source_view.dialog.value
            assert window.search_view.selected == 1
            assert shown(user, "view-lines") == "lines 5-6"

        simulate(session, test, tmp_path)

    def test_nothing_marked_reads_nothing(self, tmp_path: Path) -> None:
        session = FakeSession([])

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            window.search_view.read_selected()
            assert window.source_view.dialog is None

        simulate(session, test, tmp_path)


class TestTheViewCloses:
    def test_escape_closes_it_and_the_keys_of_search_work_again(
        self, tmp_path: Path
    ) -> None:
        session = reading(SMALL)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            view.select(0)
            user.find(marker="result-0").click()
            await view_read()
            assert window.source_view.dialog.value
            # A key of Search does nothing while the view shows.
            press(user, "j")
            assert view.selected == 0
            window.source_view.dialog.close()
            press(user, "j")
            assert view.selected == 1

        simulate(session, test, tmp_path)

    def test_a_second_open_while_the_view_shows_changes_nothing(
        self, tmp_path: Path
    ) -> None:
        session = reading(SMALL)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            first = window.source_view.dialog
            user.find(marker="read-file").click()
            assert window.source_view.dialog is first

        simulate(session, test, tmp_path)

    def test_a_view_closed_while_it_reads_draws_nothing(self, tmp_path: Path) -> None:
        hold = threading.Event()
        session = FakeSession()

        def slow(_chunk: Chunk) -> Whole:
            hold.wait(5)
            return Whole(SMALL)

        session.whole = slow  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            window.source_view.dialog.delete()
            hold.set()
            await view_read()
            assert window.source_view.dialog.is_deleted

        simulate(session, test, tmp_path)


class TestAFileThatDoesNotShowWhole:
    def test_a_document_shows_the_text_of_the_result_and_opens_in_its_program(
        self, tmp_path: Path
    ) -> None:
        opened = Opened()
        session = FakeSession(settings=Settings(editor="code -g {file}:{line}"))
        reason = "src/alpha.py is a document that is not text."
        session.whole = lambda _chunk: Whole(None, reason, document=True)  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            assert shown(user, "view-note") == source_view.DOCUMENT_NOTE
            (button,) = user.find(marker="view-edit").elements
            assert button.text == "Open the document"
            code = shown(user, "view-code")
            assert "alpha" in code
            assert '<span class="hll">' not in code
            user.find(marker="view-edit").click()
            await opened_all()
            assert len(opened.commands) == 1

        simulate(session, test, tmp_path, start=opened)

    def test_a_file_that_does_not_read_shows_the_lines_and_the_reason(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.whole = lambda _chunk: Whole(None, "alpha.py holds 5,000,000 bytes.")  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            assert shown(user, "view-note") == (
                "alpha.py holds 5,000,000 bytes. Lines 1-2 show."
            )
            code = shown(user, "view-code")
            assert "alpha" in code
            assert code.count('<span class="hll">') == 2
            (button,) = user.find(marker="view-edit").elements
            assert button.text == "Open in editor"

        simulate(session, test, tmp_path)

    def test_a_read_that_fails_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()

        def broken(_chunk: Chunk) -> Whole:
            raise RuntimeError("the disk went away")

        session.whole = broken  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            assert shown(user, "view-note").startswith(
                "Cannot read the source: the disk went away"
            )

        simulate(session, test, tmp_path)


class TestAFileOfAServer:
    def test_the_view_shows_the_whole_text_the_server_gives(
        self, tmp_path: Path
    ) -> None:
        server = FakeRemote()
        session = with_server()
        whole = "import os\n\n\ndef remote():\n    pass\n"
        server.wholes[Path("/tree/src/remote.py")] = whole

        async def test(user: User, window: app.Window) -> None:
            from tests.unit.interfaces.gui.test_app import ready, typed

            await ready(window)
            user.find(marker="side-server").click()
            await typed(window, "rem", "remote")
            user.find(marker="read-file").click()
            await view_read()
            code = shown(user, "view-code")
            assert "import" in code
            assert code.count('<span class="hll">') == 2
            assert shown(user, "view-note") == ""

        simulate(session, test, tmp_path, connect=lambda: server)

    def test_a_server_with_no_read_file_tool_shows_the_lines_and_says_why(
        self, tmp_path: Path
    ) -> None:
        server = FakeRemote()
        session = with_server()

        async def test(user: User, window: app.Window) -> None:
            from tests.unit.interfaces.gui.test_app import ready, typed

            await ready(window)
            user.find(marker="side-server").click()
            await typed(window, "rem", "remote")
            user.find(marker="read-file").click()
            await view_read()
            assert "has no read_file tool" in shown(user, "view-note")
            assert '<span class="hll">' in shown(user, "view-code")

        simulate(session, test, tmp_path, connect=lambda: server)


class TestASourceOfAnAnswer:
    TURN_SOURCE = chunk("alpha")

    def test_the_card_has_a_button_that_shows_the_file(self, tmp_path: Path) -> None:
        from tests.unit.interfaces.gui.test_app import answered, sent

        session = reading(SMALL)
        session.answer = answered([self.TURN_SOURCE])

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            window.chat_view.select_source(window.chat_view.turns[-1].number, 0)
            await user.should_see(marker="read-source")
            user.find(marker="read-source").click()
            await view_read()
            assert window.source_view.dialog.value
            assert shown(user, "view-code").count('<span class="hll">') == 2

        simulate(session, test, tmp_path)

    def test_a_source_of_a_kept_chat_shows_the_file_at_the_path_read_again(
        self, tmp_path: Path
    ) -> None:
        from ish.application.ports.chat_store import (
            StoredChat,
            StoredSource,
            StoredTurn,
        )

        turn = StoredTurn(
            "what resets?",
            "# what resets?\n\nIt resets [^1].\n\n## Sources\n\n"
            "[^1]: alpha.py:1-2\n    code · alpha\n",
            "It resets.",
            (StoredSource("/tree/src/alpha.py", 1, 2, "alpha"),),
        )
        session = FakeSession()
        session.rereads[Path("/tree/src/alpha.py")] = Reread(
            "def alpha():\n    pass\n", language="python"
        )
        asked: list[Path] = []

        def whole(found: Chunk) -> Whole:
            asked.append(found.path)
            return Whole("def alpha():\n    pass\n\nmore\n")

        session.whole = whole  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(StoredChat("c1", "/tree", 100.0, 200.0, (turn,)))
            await user.should_see("what resets?", marker="chat-title")
            user.find(marker="messages").trigger("click", token_of(view, 1))
            await user.should_see(READING_AGAIN, marker="kept-note")
            await user.should_see(marker="read-source")
            user.find(marker="read-source").click()
            await view_read()
            assert asked == [Path("/tree/src/alpha.py")]
            code = shown(user, "view-code")
            assert code.count('<span class="hll">') == 2
            assert "more" in code

        simulate(session, test, tmp_path)


class TestTheLookOfTheMark:
    @pytest.mark.parametrize("name", sorted(theme.SCHEMES))
    def test_the_bar_of_a_marked_line_shows_on_the_highlight_in_each_scheme(
        self, name: str
    ) -> None:
        for palette in theme.SCHEMES[name]:
            assert contrast(palette.primary, palette.highlight) >= 3.0
            assert contrast(palette.text, palette.highlight) >= 4.5

    def test_the_line_numbers_stay_out_of_a_selection(self) -> None:
        css = theme.css()
        rule = css[css.index(".ish-view-code .ish-code .linenos") :]
        rule = rule[: rule.index("}")]
        assert "user-select: none" in rule


class TestCopyLines:
    """The view copies the text of the marked lines, with no line number."""

    def _copying(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        from ish.interfaces import clipboard

        system: list[str] = []
        monkeypatch.setattr(clipboard, "copy", system.append)
        return system

    def test_the_button_copies_the_marked_lines_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        system = self._copying(monkeypatch)
        session = reading(SMALL)

        async def test(user: User, window: app.Window) -> None:
            await read_beta(user, window, session)
            user.find(marker="view-copy").click()
            await user.should_see(source_view.COPIED)
            assert system == ["    x = 1\n    y = 2\n"]

        simulate(session, test, tmp_path, native=True)

    def test_a_document_copies_the_text_of_the_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        system = self._copying(monkeypatch)
        session = FakeSession()
        session.whole = lambda _chunk: Whole(None, "x is a document.", document=True)  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            user.find(marker="view-copy").click()
            await user.should_see(source_view.COPIED)
            assert system == ["def alpha():\n    pass\n"]

        simulate(session, test, tmp_path, native=True)

    def test_a_file_that_does_not_read_copies_the_lines_of_the_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        system = self._copying(monkeypatch)
        session = FakeSession()
        session.whole = lambda _chunk: Whole(None, "alpha.py is too large.")  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            user.find(marker="view-copy").click()
            await user.should_see(source_view.COPIED)
            assert system == ["def alpha():\n    pass\n"]

        simulate(session, test, tmp_path, native=True)

    def test_the_button_waits_for_the_text(self, tmp_path: Path) -> None:
        hold = threading.Event()
        session = FakeSession()

        def slow(_chunk: Chunk) -> Whole:
            hold.wait(5)
            return Whole(SMALL)

        session.whole = slow  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            (button,) = user.find(marker="view-copy").elements
            assert not button.enabled
            hold.set()
            await view_read()
            assert button.enabled

        simulate(session, test, tmp_path)

    def test_a_view_with_no_text_keeps_the_button_off(self, tmp_path: Path) -> None:
        session = FakeSession()

        def broken(_chunk: Chunk) -> Whole:
            raise RuntimeError("gone")

        session.whole = broken  # type: ignore[method-assign]
        session.preview = lambda _chunk, _sent=None: ""  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            (button,) = user.find(marker="view-copy").elements
            assert not button.enabled

        simulate(session, test, tmp_path)


class TestTheFileGoesOnAboveTheFirstMarkedLine:
    def test_the_view_scrolls_to_three_lines_above_the_mark(self) -> None:
        assert source_view.LINES_ABOVE == 3
        script = source_view.SCROLL_SCRIPT
        assert "ABOVE * line.offsetHeight" in script
        assert "Math.max(0," in script

    def test_the_script_the_page_gets_names_the_box_and_the_lines(
        self, tmp_path: Path
    ) -> None:
        session = reading(SMALL)
        sent: list[str] = []

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            client = window.search_view.listing.client
            original = client.run_javascript
            client.run_javascript = lambda script, *a, **k: (
                sent.append(script),
                original(script, *a, **k),
            )[1]
            user.find(marker="result-1").click()
            user.find(marker="result-1").click()
            await view_read()
            ours = [s for s in sent if "querySelector" in s]
            assert ours
            assert "3 * line.offsetHeight" in ours[-1]
            assert "ABOVE" not in ours[-1]

        simulate(session, test, tmp_path)

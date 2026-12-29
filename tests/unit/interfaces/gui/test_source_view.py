"""Test the source view of ``ish gui``: a whole file, with the lines of a result marked.

A click on a result of Search, and a button of a source in Chat, open the
view. It shows the file the session reads, in a part around the result
when the file is long, and it marks the lines of the result.
"""

import ast
import re
import threading
from dataclasses import replace
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from nicegui.testing.user import User

from ish.application.preview import Whole
from ish.domain.chunk import Chunk
from ish.domain.text import split_lines
from ish.interfaces.conversation import READING_AGAIN
from ish.interfaces.gui import app, source_view, theme
from ish.interfaces.palettes import READABLE, InkStyle, PaperStyle, contrast
from ish.interfaces.plain import plain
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

    def test_a_file_that_fits_shows_whole_for_a_result_far_down(self) -> None:
        """The view began 200 lines above the result, whatever the file held."""
        text = "".join(f"line {n}\n" for n in range(1, source_view.MAX_LINES + 1))
        part = source_view.part_of(text, 1500, 1510)
        assert (part.text, part.first, part.last) == (text, 1, source_view.MAX_LINES)
        assert source_view.part_note(part) == ""

    def test_a_file_of_few_wide_lines_keeps_the_result_and_the_bound(self) -> None:
        wide = "y" * 200 + "\n"
        part = source_view.part_of(wide * 1500, 1200, 1210)
        assert len(part.text) <= source_view.MAX_CHARS
        # The lines far above the result leave first, so its end stays.
        assert part.first <= 1200 - source_view.CONTEXT_LINES
        assert part.last == 1500
        assert source_view.part_note(part).startswith(f"Showing lines {part.first}-")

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
            assert code.count('<span class="ish-mark">') == 2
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
            assert code.count('<span class="ish-mark">') == 2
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
            # The text of a document is the whole result, so it carries
            # both marks, as the preview of Search draws them.
            assert '<span class="ish-mark">' in code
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
            assert code.count('<span class="ish-mark">') == 2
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
            assert code.count('<span class="ish-mark">') == 2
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
            assert '<span class="ish-mark">' in shown(user, "view-code")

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
            assert shown(user, "view-code").count('<span class="ish-mark">') == 2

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
            assert code.count('<span class="ish-mark">') == 2
            assert "more" in code

        simulate(session, test, tmp_path)


class TestTheLookOfTheMark:
    @pytest.mark.parametrize("name", sorted(theme.SCHEMES))
    def test_the_number_of_a_marked_line_reads_in_each_scheme(self, name: str) -> None:
        for palette in theme.SCHEMES[name]:
            for ground in (palette.panel, palette.background):
                assert contrast(palette.primary, ground) >= READABLE, (name, ground)
                assert contrast(palette.text, ground) >= READABLE, (name, ground)

    @pytest.mark.parametrize("style", [PaperStyle, InkStyle])
    def test_each_token_color_reads_on_the_panel_and_the_page(self, style: Any) -> None:
        palette = next(
            p for p in theme.SCHEMES["ish"] if p.panel == style.background_color
        )
        grounds = (palette.panel, palette.background)
        for token, spec in style.styles.items():
            found = re.search(r"#[0-9a-f]{6}", spec)
            if found is None:
                continue
            color = found.group()
            for ground in grounds:
                assert contrast(color, ground) >= READABLE, (token, color, ground)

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

    def test_a_text_that_the_mouse_selected_is_copied_and_the_view_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        system = self._copying(monkeypatch)
        session = reading(SMALL)

        async def test(user: User, window: app.Window) -> None:
            await read_beta(user, window, session)
            # The page gives the selected text once the button is up.
            code = user.find(marker="view-code")
            code.trigger("mousedown", "x = 1\x1b[2J\n    y")
            await user.should_see(source_view.COPIED_SELECTION)
            assert system == ["x = 1[2J\n    y"]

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


def rows(html: str) -> list[tuple[int, bool, str]]:
    """Return each row that the page draws: its number, its mark, and its text."""
    body = html.split("<pre>", 1)[1].rsplit("</pre>", 1)[0]
    found = []
    for row in body.split("\n"):
        match = re.search(r'<span class="linenos">\s*(\d+)</span>', row)
        if match is None:
            continue
        before, after = row.split(match.group(0), 1)
        text = unescape(re.sub(r"<[^>]+>", "", after))
        found.append((int(match.group(1)), '<span class="ish-mark">' in before, text))
    return found


def drawn(
    text: str, first: int, last: int, language: str = "python"
) -> source_view.Drawn:
    """Draw lines *first* to *last* of *text*, as the view does."""
    found = Chunk(Path("f.py"), "", "function", language, "f", first, last)
    return source_view.draw(found, Whole(text), "", app.code_html)


class TestTheMarkSitsOnTheLinesOfTheResult:
    """Pygments dropped the blank lines at the start and split at a lone CR.

    The page then numbered and marked other lines than the result, and Copy
    lines copied a line the page did not mark.
    """

    def test_a_part_that_starts_with_blank_lines_keeps_each_number(self) -> None:
        shown = drawn("\n\n\ndef f():\n    return 1\n", 4, 5)
        assert rows(shown.html) == [
            (1, False, ""),
            (2, False, ""),
            (3, False, ""),
            (4, True, "def f():"),
            (5, True, "    return 1"),
        ]
        assert shown.lines == "def f():\n    return 1\n"

    def test_a_lone_cr_splits_no_line(self) -> None:
        shown = drawn("a = 1\rb = 2\nc = 3\nTARGET = 4\n", 3, 3)
        assert rows(shown.html) == [
            (1, False, "a = 1␍b = 2"),
            (2, False, "c = 3"),
            (3, True, "TARGET = 4"),
        ]
        assert shown.lines == "TARGET = 4\n"

    def test_a_crlf_ends_a_line_once(self) -> None:
        shown = drawn("a = 1\r\nb = 2\r\n", 2, 2)
        assert [(n, m) for n, m, _ in rows(shown.html)] == [(1, False), (2, True)]

    def test_the_first_and_the_last_line_of_a_file(self) -> None:
        text = "first\nmiddle\nlast"
        first = drawn(text, 1, 1)
        assert rows(first.html) == [
            (1, True, "first"),
            (2, False, "middle"),
            (3, False, "last"),
        ]
        assert first.lines == "first\n"
        last = drawn(text, 3, 3)
        assert [(n, m) for n, m, _ in rows(last.html)] == [
            (1, False),
            (2, False),
            (3, True),
        ]
        assert last.lines == "last"

    def test_a_file_of_blank_lines_alone_keeps_them(self) -> None:
        shown = drawn("\n\n\n", 2, 2)
        assert [(n, m) for n, m, _ in rows(shown.html)] == [
            (1, False),
            (2, True),
            (3, False),
        ]

    def test_the_preview_of_search_numbers_blank_lines_too(self) -> None:
        html = app.code_html("\n\nx = 1\n", "python", 10, [3])
        assert rows(html) == [(10, False, ""), (11, False, ""), (12, True, "x = 1")]

    def test_each_definition_of_real_files_marks_its_own_text(self) -> None:
        root = Path(__file__).parents[4] / "src" / "ish"
        names = ["domain/text.py", "interfaces/plain.py", "interfaces/format.py"]
        names += ["interfaces/gui/source_view.py", "application/preview.py"]
        checked = 0
        for name in names:
            text = (root / name).read_text()
            lines = split_lines(text)
            for node in ast.walk(ast.parse(text)):
                if not isinstance(
                    node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
                ):
                    continue
                start, end = node.lineno, node.end_lineno or node.lineno
                shown = drawn(text, start, end)
                marked = [(n, t) for n, m, t in rows(shown.html) if m]
                part = source_view.part_of(text, start, end)
                want = [
                    (n, lines[n - 1].rstrip("\n"))
                    for n in range(start, end + 1)
                    if part.first <= n <= part.last
                ]
                assert marked == want, (name, start)
                assert shown.lines == plain("".join(lines[n - 1] for n, _ in want))
                checked += 1
        assert checked > 100


class TestCopyLinesHoldsNoControlCharacter:
    """A paste into a terminal can run what a pasted escape sequence ends."""

    HOSTILE = "a\x00b\n\x1b]52;c;ZWNobyBoaQ==\x07\n\x1b[201~echo run\n"
    CLEAN = "ab\n]52;c;ZWNobyBoaQ==\n[201~echo run\n"

    def test_the_text_to_copy_has_no_control_character(self) -> None:
        shown = drawn(self.HOSTILE, 1, 3)
        assert shown.lines == self.CLEAN
        assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f]", shown.lines)

    def test_the_text_of_a_file_that_does_not_read_is_clean_too(self) -> None:
        found = Chunk(Path("f.py"), "", "function", "python", "f", 1, 3)
        reason = Whole(None, "too large")
        shown = source_view.draw(found, reason, self.HOSTILE, app.code_html)
        assert shown.lines == self.CLEAN

    def test_the_button_puts_the_clean_text_on_the_clipboard(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ish.interfaces import clipboard

        system: list[str] = []
        monkeypatch.setattr(clipboard, "copy", system.append)
        session = reading(self.HOSTILE)
        far = replace(chunk("alpha"), start_line=1, end_line=3)
        session._chunks = [far]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            user.find(marker="view-copy").click()
            await user.should_see(source_view.COPIED)
            assert system == [self.CLEAN]

        simulate(session, test, tmp_path, native=True)


class TestTheWorkRunsOffTheLoop:
    """The cut and the coloring took up to 1.8 s on the loop of the window."""

    def test_the_cut_and_the_coloring_run_on_the_thread_that_reads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        threads: dict[str, set[int]] = {"part_of": set(), "code_html": set()}
        part_of, code_html = source_view.part_of, app.code_html

        def spy_part(*args: Any) -> Any:
            threads["part_of"].add(threading.get_ident())
            return part_of(*args)

        def spy_html(*args: Any) -> Any:
            threads["code_html"].add(threading.get_ident())
            return code_html(*args)

        monkeypatch.setattr(source_view, "part_of", spy_part)
        monkeypatch.setattr(app, "code_html", spy_html)
        session = reading(SMALL)

        async def test(user: User, window: app.Window) -> None:
            loop = threading.get_ident()
            await every_chunk(window)
            user.find(marker="result-1").click()
            # The preview of Search colors on the loop. The view is apart.
            for seen in threads.values():
                seen.clear()
            user.find(marker="result-1").click()
            await view_read()
            assert threads["part_of"]
            assert threads["code_html"]
            assert loop not in threads["part_of"] | threads["code_html"]

        simulate(session, test, tmp_path)

    def test_the_text_of_a_file_that_does_not_read_is_colored_off_the_loop_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        threads: set[int] = set()
        code_html = app.code_html

        def spy_html(*args: Any) -> Any:
            threads.add(threading.get_ident())
            return code_html(*args)

        monkeypatch.setattr(app, "code_html", spy_html)
        session = FakeSession()
        session.whole = lambda _chunk: Whole(None, "too large")  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            loop = threading.get_ident()
            await every_chunk(window)
            threads.clear()
            user.find(marker="read-file").click()
            await view_read()
            assert threads
            assert loop not in threads

        simulate(session, test, tmp_path)


class TestAHugeTextCostsNoList:
    """A text of 126 MiB in 33 million lines took 1.7 s and 2.1 GB."""

    def test_the_part_comes_from_the_count_of_the_lines_alone(self) -> None:
        text = "a\n" * 2_000_000
        part = source_view.part_of(text, 1_000_000, 1_000_000)
        assert part.total == 2_000_000
        assert part.first == 1_000_000 - source_view.CONTEXT_LINES
        assert part.last - part.first + 1 == source_view.MAX_LINES
        assert source_view.part_note(part).startswith("Showing lines")

    def test_a_text_with_no_final_newline_counts_its_last_line(self) -> None:
        assert source_view.part_of("a\nb", 1, 1).total == 2
        assert source_view.part_of("a\nb\n", 1, 1).total == 2


class TestTheViewDrawsTheQuery:
    """The view marks each hit, a line that holds a word of the query of Search."""

    TEXT = "def f():\n    rank = 1\n    other = 2\n    return rank\n"

    def draw(self, query: str) -> source_view.Drawn:
        found = Chunk(Path("f.py"), "", "function", "python", "f", 1, 4)
        return source_view.draw(found, Whole(self.TEXT), "", app.code_html, query)

    def test_a_word_of_the_query_is_a_hit_on_its_lines_alone(self) -> None:
        shown = self.draw("rank")
        assert shown.html.count('class="ish-mark"') == 4
        assert shown.html.count('class="ish-lit"') == 2
        assert shown.lines == self.TEXT

    def test_no_query_gives_no_hit(self) -> None:
        shown = self.draw("")
        assert shown.html.count('class="ish-mark"') == 4
        assert "ish-lit" not in shown.html

    def test_a_document_is_marked_and_the_query_picks_its_hits(self) -> None:
        found = Chunk(Path("d.pdf"), "", "page", "pdf", "p", 1, 1)
        shown = source_view.draw(
            found,
            Whole(None, "not text", document=True),
            "one\nrank\nthree\n",
            app.code_html,
            "rank",
        )
        assert shown.html.count('class="ish-mark"') == 3
        assert shown.html.count('class="ish-lit"') == 1

    def test_search_hands_its_query_to_the_view(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            seen: list[tuple[Chunk, str]] = []
            window.read_in_window = lambda chunk, query="": seen.append((chunk, query))  # type: ignore[method-assign]
            await window.search_view.search_now("alpha")
            window.search_view.select(0)
            window.search_view.read_selected()
            assert [query for _chunk, query in seen] == ["alpha"]

        simulate(FakeSession(), test, tmp_path)


class TestAMessageInPlaceOfASource:
    """A text that says why the source does not read gets no mark."""

    def test_draw_leaves_a_message_with_no_mark_and_nothing_to_copy(self) -> None:
        found = Chunk(Path("f.py"), "", "function", "python", "f", 5, 9)
        shown = source_view.draw(
            found,
            Whole(None, "Cannot read f.py."),
            "f.py no longer exists.\nRe-index to drop it.",
            app.code_html,
            "exists",
            lambda text: False,
        )
        assert "ish-mark" not in shown.html
        assert 'class="ish-lit"' not in shown.html
        assert shown.note == "Cannot read f.py."
        assert shown.lines == ""

    def test_the_view_of_a_file_that_is_gone_draws_no_mark(
        self, tmp_path: Path
    ) -> None:
        gone = replace(chunk("alpha"), text="")
        session = FakeSession([gone])
        session.whole = lambda _chunk: Whole(None, "src/gone.py is gone.")  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            user.find(marker="read-file").click()
            await view_read()
            code = shown(user, "view-code")
            assert "exists" in code
            assert "ish-mark" not in code
            assert 'class="ish-lit"' not in code
            assert shown(user, "view-note") == "src/gone.py is gone."

        simulate(session, test, tmp_path)

    def test_a_document_that_is_gone_draws_no_mark_in_the_preview_or_the_view(
        self, tmp_path: Path
    ) -> None:
        from ish.domain.location import SlideRange

        deck = replace(chunk("alpha"), text="", place=SlideRange(1, 1))
        session = FakeSession([deck])
        session.text_of = lambda _chunk: None  # type: ignore[method-assign]
        session.whole = lambda _chunk: Whole(None, "deck.pptx is gone.", document=True)  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            assert "ish-mark" not in window.search_view.preview.content
            user.find(marker="read-file").click()
            await view_read()
            assert "ish-mark" not in shown(user, "view-code")
            assert shown(user, "view-note") == "deck.pptx is gone."

        simulate(session, test, tmp_path)


class TestALineOfADocumentWraps:
    """A paragraph on one line ran 3,771 px past the edge of the view."""

    PROSE = "# Rules\n\n" + "Close the guard first. " * 30 + "\nThen start.\n"

    def session(self, kind: str) -> FakeSession:
        session = reading(self.PROSE)
        session.kind_of = lambda _chunk: kind  # type: ignore[method-assign]
        session.preview = lambda _chunk, _sent=None: self.PROSE  # type: ignore[method-assign]
        return session

    @pytest.mark.parametrize(("kind", "wraps"), [("doc", True), ("code", False)])
    def test_the_kind_of_the_source_decides_in_search_and_in_the_view(
        self, kind: str, wraps: bool, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            code = await read_beta(user, window, session)
            for html in (code, window.search_view.preview.content):
                assert (f'class="ish-code {theme.WRAP_CLASS}"' in html) is wraps
                assert html.count('<span class="ish-row">') == (4 if wraps else 0)

        session = self.session(kind)
        simulate(session, test, tmp_path)

    @pytest.mark.parametrize("kind", ["test", ""])
    @pytest.mark.parametrize(
        ("language", "wraps"), [("markdown", True), ("python", False), ("", False)]
    )
    def test_the_language_says_it_where_the_type_does_not(
        self, kind: str, language: str, wraps: bool, tmp_path: Path
    ) -> None:
        """A specification in ``specs/`` has the type of a test."""

        async def test(_user: User, window: app.Window) -> None:
            chunk = replace(session._chunks[0], language=language)
            assert window.wraps(chunk) is wraps

        session = self.session(kind)
        simulate(session, test, tmp_path)

    def test_the_window_loads_the_parsers_once_for_the_same_settings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[object] = []

        def languages(settings: Settings) -> frozenset[str]:
            asked.append(settings)
            return frozenset({"markdown"})

        async def test(_user: User, window: app.Window) -> None:
            monkeypatch.setattr(app.bootstrap, "document_languages", languages)
            first = session.settings
            prose = replace(session._chunks[0], language="markdown")
            assert window.wraps(prose) and window.wraps(prose)
            session.settings = replace(first, limit=7)
            assert window.wraps(prose)
            assert asked == [first, session.settings]

        session = self.session("test")
        simulate(session, test, tmp_path)

    def test_a_line_that_wraps_keeps_its_number_its_mark_and_its_text(self) -> None:
        plain_rows = rows(app.code_html(self.PROSE, "markdown", 5, [3], [3]))
        wrapped = app.code_html(self.PROSE, "markdown", 5, [3], [3], wrap=True)
        assert rows(wrapped) == plain_rows
        assert [number for number, _mark, _text in rows(wrapped)] == [5, 6, 7, 8]

    def test_a_text_read_again_and_a_message_wrap_too(self) -> None:
        assert theme.WRAP_CLASS in app.marked_code("a\n", "text", 1, wrap=True)
        said = app.marked_code("a\n", "text", 1, source=False, wrap=True)
        assert theme.WRAP_CLASS in said

    def test_the_sheet_wraps_a_document_and_scrolls_code(self) -> None:
        sheet = theme.css()
        pane = f".{theme.CODE_PANE} .{theme.CODE_CLASS}"
        assert f"{pane} pre {{ white-space: pre; }}" in sheet
        assert f"{pane}.{theme.WRAP_CLASS} pre {{ white-space: pre-wrap; }}" in sheet

    def test_a_number_wider_than_the_gutter_stays_on_one_row(self) -> None:
        selector = f"\n.{theme.CODE_CLASS}.{theme.WRAP_CLASS} .linenos {{"
        rule = theme.css().split(selector, 1)[1].split("}", 1)[0]
        assert "white-space: pre;" in rule

    def test_a_copy_holds_no_line_number(self) -> None:
        selector = f"\n.{theme.CODE_PANE} .{theme.CODE_CLASS} .linenos {{"
        rule = theme.css().split(selector, 1)[1].split("}", 1)[0]
        assert "user-select: none;" in rule

    def test_a_high_paragraph_leaves_the_mark_in_view(self) -> None:
        assert "box.clientHeight / 4" in source_view.SCROLL_SCRIPT


class TestALongHeading:
    """A long heading ran over Open in editor and Copy lines."""

    NAME = "Rules for the workshop > " + "Duties of the person in charge " * 8

    def test_the_heading_gives_way_and_the_buttons_do_not(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await read_beta(user, window, session)
            (title,) = user.find(marker="view-title").elements
            assert "ish-view-title" in title.classes
            assert title.props["title"] == title.text
            assert title.parent_slot is not None
            assert "w-full" in title.parent_slot.parent.classes
            for marker in ("view-lines", "view-edit", "view-copy", "view-close"):
                (part,) = user.find(marker=marker).elements
                assert "shrink-0" in part.classes, marker

        session = reading(SMALL)
        session._chunks = [replace(c, symbol=self.NAME) for c in session._chunks]
        simulate(session, test, tmp_path)

    def test_the_heading_has_two_rows_at_most(self) -> None:
        rule = theme.css().split(".ish-view-title {", 1)[1].split("}", 1)[0]
        assert "-webkit-line-clamp: 2" in rule
        assert "min-width: 0" in rule

    @pytest.mark.parametrize(("kind", "text_font"), [("doc", True), ("code", False)])
    def test_a_document_has_its_heading_in_the_font_of_text(
        self, kind: str, text_font: bool, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await read_beta(user, window, session)
            (title,) = user.find(marker="view-title").elements
            assert ("ish-title-doc" in title.classes) is text_font

        session = reading(SMALL)
        session.kind_of = lambda _chunk: kind  # type: ignore[method-assign]
        simulate(session, test, tmp_path)

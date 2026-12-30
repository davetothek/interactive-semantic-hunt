"""Test the chat of ``ish chat`` on a terminal, through Textual's pilot.

A fake session answers each question from one chunk, so no model runs.
"""

import asyncio
import subprocess
import threading
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from rich.segment import Segment
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.widgets import (
    Collapsible,
    Markdown,
    OptionList,
    SelectionList,
    Static,
)
from textual.widgets.markdown import MarkdownBlock

from ish import bootstrap
from ish.application.about import About, doc_from
from ish.application.answer import (
    SEARCHING,
    Answer,
    AnswerBlock,
    AnswerPart,
    AnswerStep,
)
from ish.application.filters import Filters
from ish.application.overview import Contents
from ish.application.ports.chat_store import StoredChat
from ish.application.progress import DISCOVER, EMBED, Progress
from ish.domain.chunk import Chunk
from ish.domain.location import PageRange, SlideRange
from ish.interfaces.conversation import (
    COUNTING,
    DELETE_WHILE_REPLYING,
    reply_text,
)
from ish.interfaces.copies import NO_TEXT, OPENING
from ish.interfaces.editor import EditorError
from ish.interfaces.format import CLOSEST_LEAD
from ish.interfaces.palettes import READABLE, contrast
from ish.interfaces.plain import plain
from ish.interfaces.python.api import Reach
from ish.interfaces.python.session import Reread
from ish.interfaces.tui.chat import ChatApp, CitedMarkdown, CitedParagraph, as_text
from ish.interfaces.tui.frame import StatusLine
from ish.interfaces.tui.question import QuestionField
from ish.interfaces.tui.source import Source
from ish.settings import EditorOfTheLine, Settings, user_config_path
from tests.unit.interfaces import copy_rule
from tests.unit.interfaces.tui.fakes import (
    WATCHDOG,
    Editor,
    Server,
    Session,
    _until,
    ask,
    drawn_parts,
    lines,
    listed,
    open_marked,
    replies,
    unreadable,
)


def drawn_replies(app: ChatApp) -> list[Segment]:
    """Return each part that holds text, as Textual draws the replies."""
    drawn = []
    for reply in app.query(Markdown):
        for block in reply.query(MarkdownBlock):
            for y in range(block.size.height):
                drawn += [s for s in block.render_line(y) if s.text.strip()]
    return drawn


def run(body) -> None:
    """Run one async body. The suite has no asyncio plugin."""
    asyncio.run(body())


class TestReplies:
    def test_a_reply_shows_and_its_sources_are_listed_apart(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "what resets the board?", 1)
                (reply,) = replies(app)
                assert "The watchdog resets the board. [1]" in reply
                assert "boot.md" not in reply
                assert listed(app) == [
                    "what resets the board?",
                    "[1] Watchdog docs/boot.md:1-3 doc",
                ]
                assert "what resets the board?" in lines(app, ".question")

        run(body)

    def test_a_full_reply_streams_and_more_writes_it_again(self) -> None:
        session = Session()
        session.stream = True

        async def body() -> None:
            app = ChatApp(session, brief=False)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                assert "The watchdog resets the board." in replies(app)[0]
                await ask(app, pilot, "/more", 2)
                assert session.asked[-1][1] is False

        run(body)

    def test_more_before_an_answer_says_so(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "/more", 1)
                assert replies(app) == ["There is no answer yet. Ask a question first."]

        run(body)

    def test_a_follow_up_names_what_it_searched_for(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "and how?", 2)
                assert "Searched for: the watchdog: and how?" in lines(app, ".question")

        run(body)


class TestAChatWithNoRefresh:
    """The chat of a server has no refresh, and stays open past an update."""

    def test_it_loads_what_a_later_question_needs(self, monkeypatch) -> None:
        threads: list[str] = []
        loaded = threading.Event()

        def load() -> None:
            threads.append(threading.current_thread().name)
            loaded.set()

        monkeypatch.setattr(bootstrap, "load_readers", load)

        async def body() -> None:
            async with ChatApp(Session()).run_test():
                assert await asyncio.to_thread(loaded.wait, 10)

        run(body)
        assert threads == ["ish-readers"]


class TestFailures:
    def test_no_language_model_names_the_settings(self) -> None:
        session = Session()
        session.no_model = True

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                assert "allowed_language_models" in replies(app)[0]

        run(body)

    def test_a_login_the_server_refused_says_how_to_sign_in(self) -> None:
        session = Session(remote=True)
        session.failure = RuntimeError("refused your login. Run: ish remote login")

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                assert "Sign in with: `ish remote login`" in replies(app)[0]

        run(body)

    def test_a_failure_says_why(self) -> None:
        session = Session()
        session.failure = RuntimeError("timeout")

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                assert replies(app) == ["The question failed: timeout"]

        run(body)


class TestCommands:
    def test_new_starts_again_and_an_unknown_command_is_named(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#question", QuestionField).value = "/later"
                await pilot.press("enter")
                app.query_one("#question", QuestionField).value = "  "
                await pilot.press("enter")
                app.query_one("#question", QuestionField).value = "/new"
                await pilot.press("enter")
                await pilot.pause()
                assert replies(app) == []
                assert listed(app) == []
                assert app.conversation.chat.last is None

        run(body)

    @pytest.mark.parametrize("typed", ["/quit", ":q"])
    def test_quit_ends_the_chat(self, typed: str) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                app.query_one("#question", QuestionField).value = typed
                await pilot.press("enter")
                await pilot.pause()
            assert app.return_code == 0

        run(body)


class Described(Session):
    """A session that says what its tree holds, once its *gate* is open."""

    def __init__(self) -> None:
        super().__init__()
        self.described_with: list[tuple[str, dict]] = []
        self.gate = threading.Event()
        self.gate.set()

    def described(self, line: str = "", **narrowing: Any) -> About:
        self.gate.wait(10)
        self.described_with.append((line, narrowing))
        if line == "dcos":
            raise ValueError("There is no part `dcos` here.")
        return About(Contents(other=3), doc_from("# Docs\n\nThe specifications."))


async def settled(app: ChatApp, pilot, words: str) -> None:
    """Wait until the last reply of the chat shows *words*."""
    for _ in range(100):
        await pilot.pause(0.02)
        if words in app.query(CitedMarkdown).last()._markdown:
            return
    raise AssertionError(app.query(CitedMarkdown).last()._markdown)


async def typed(app: ChatApp, pilot, line: str) -> None:
    """Send *line*, a command that writes no reply, and let the window settle."""
    app.query_one("#question", QuestionField).value = line
    await pilot.press("enter")
    await pilot.pause()


class TestSteering:
    """/retry, /edit, /model, and the filter commands, in the window."""

    def test_retry_takes_the_place_of_the_last_turn(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "first", 1)
                await ask(app, pilot, "why?", 2)
                await ask(app, pilot, "/retry", 2)
                await pilot.pause()
                # The retry reads the history before the turn it replaces.
                first, asked, again = (text for text, _brief in session.asked)
                assert (first, again) == ("first", asked)
                assert asked.endswith("Question: why?")
                assert lines(app, ".question") == [
                    "first",
                    "why?",
                    "Searched for: the watchdog: why?",
                ]
                assert len(replies(app)) == 2
                assert listed(app) == [
                    "first",
                    "[1] Watchdog docs/boot.md:1-3 doc",
                    "why?",
                    "[1] Watchdog docs/boot.md:1-3 doc",
                ]
                assert len(app.conversation.chat.turns) == 2

        run(body)

    def test_retry_drops_every_reply_of_the_turn_it_replaces(self) -> None:
        """A /more and a failed retry stayed beside the turn that replaced them."""
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "/more", 2)
                session.failure = RuntimeError("The server is down.")
                await ask(app, pilot, "/retry", 3)
                assert replies(app)[-1] == "The question failed: The server is down."
                await ask(app, pilot, "/retry", 1)
                await pilot.pause()
                assert len(replies(app)) == 1
                assert lines(app, ".question")[0] == "why?"
                assert "/more" not in lines(app, ".question")
                assert listed(app) == ["why?", "[1] Watchdog docs/boot.md:1-3 doc"]
                assert len(app.conversation.chat.turns) == 1

        run(body)

    def test_retry_after_a_failed_answer_shows_a_new_turn(self) -> None:
        """The window replaced the turn before a failed answer, and lost it."""
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "first", 1)
                session.failure = RuntimeError("The server is down.")
                await ask(app, pilot, "second", 2)
                assert replies(app)[-1] == "The question failed: The server is down."
                await ask(app, pilot, "/retry", 2)
                await pilot.pause()
                assert [t.question for t in app.conversation.chat.turns] == [
                    "first",
                    "second",
                ]
                assert "The question failed: The server is down." not in replies(app)
                assert len(replies(app)) == 2
                questions = [
                    q for q in lines(app, ".question") if q in ("first", "second")
                ]
                assert questions == ["first", "second"]
                assert listed(app)[0::2] == ["first", "second"]

        run(body)

    def test_edit_after_a_failed_answer_shows_a_new_turn(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "first", 1)
                session.failure = RuntimeError("The server is down.")
                await ask(app, pilot, "secnd", 2)
                await typed(app, pilot, "/edit")
                assert app.query_one("#question", QuestionField).value == "secnd"
                await ask(app, pilot, "second", 2)
                await pilot.pause()
                assert [t.question for t in app.conversation.chat.turns] == [
                    "first",
                    "second",
                ]
                assert len(replies(app)) == 2

        run(body)

    def test_retry_before_an_answer_says_so(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "/retry", 1)
                assert replies(app) == ["There is no answer yet. Ask a question first."]

        run(body)

    def test_edit_puts_the_question_in_the_field_and_replaces_the_turn(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "what does the watchdog doo", 1)
                await typed(app, pilot, "/edit")
                field = app.query_one("#question", QuestionField)
                assert field.value == "what does the watchdog doo"
                assert app.editing
                await ask(app, pilot, "what does the watchdog do", 1)
                await pilot.pause()
                assert not app.editing
                assert lines(app, ".question") == ["what does the watchdog do"]
                assert [t.question for t in app.conversation.chat.turns] == [
                    "what does the watchdog do"
                ]

        run(body)

    @pytest.mark.parametrize("cancel", ["escape", "enter"])
    def test_esc_or_an_empty_line_cancels_an_edit(self, cancel: str) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await typed(app, pilot, "/edit")
                field = app.query_one("#question", QuestionField)
                if cancel == "enter":
                    field.value = ""
                await pilot.press(cancel)
                await pilot.pause()
                assert not app.editing
                assert field.value == ""
                # Esc with no edit under way changes nothing.
                await pilot.press("escape")
                assert len(session.asked) == 1

        run(body)

    def test_a_command_during_an_edit_runs_and_ends_the_edit(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await typed(app, pilot, "/edit")
                await typed(app, pilot, "/type doc")
                assert not app.editing
                assert app.conversation.chat.filters == Filters(type=("doc",))

        run(body)

    def test_edit_before_an_answer_says_so(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await typed(app, pilot, "/edit")
                assert not app.editing
                assert app.query_one("#question", QuestionField).value == ""

        run(body)

    def test_model_chooses_the_model_of_the_next_questions(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await typed(app, pilot, "/model")
                await typed(app, pilot, "/model haiku")
                await typed(app, pilot, "/model opus")
                await ask(app, pilot, "why?", 1)
                assert session.models_used == ["haiku"]
                assert app.conversation.chat.model == "haiku"

        run(body)

    def test_model_with_no_model_set_warns(self) -> None:
        session = Session()
        session.no_model = True

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await typed(app, pilot, "/model")
                assert app.conversation.chat.model == ""

        run(body)

    def test_a_filter_command_ticks_its_list_and_names_it(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                assert await offered(app, "#types", 2) == ["code", "doc"]
                await typed(app, pilot, "/type doc")
                await typed(app, pilot, "/label specs")
                await typed(app, pilot, "/under src/")
                await pilot.pause()
                types = app.query_one("#types", SelectionList)
                labels = app.query_one("#labels", SelectionList)
                assert list(types.selected) == ["doc"]
                assert "specs" in await offered(app, "#labels", 3)
                assert list(labels.selected) == ["specs"]
                box = app.query_one("#filters-box", Collapsible)
                assert box.title == "Filters: type:doc label:specs under:src/"
                await ask(app, pilot, "why?", 1)
                assert session.narrowed[-1] == {
                    "type": ("doc",),
                    "label": ("specs",),
                    "under": "src/",
                }
                await typed(app, pilot, "/type")
                await typed(app, pilot, "/under *")
                await pilot.pause()
                assert list(types.selected) == []
                assert box.title == "Filters: label:specs under:src/"

        run(body)

    def test_a_path_of_the_line_is_a_filter_the_chat_clears(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session, narrowing={"under": "src/", "lang": ["cpp"]})
            async with app.run_test() as pilot:
                box = app.query_one("#filters-box", Collapsible)
                assert box.title == "Filters: under:src/"
                await typed(app, pilot, "/under")
                await ask(app, pilot, "why?", 1)
                assert session.narrowed[-1] == {"lang": ["cpp"]}

        run(body)

    def test_each_reply_shows_what_it_took(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                assert lines(app, ".usage") == ["0.0 s · read 1 chunk"]

        run(body)


class TestSources:
    async def marked(self, app: ChatApp, pilot) -> None:
        await ask(app, pilot, "why?", 1)
        app.query_one("#sources", OptionList).highlighted = 1
        await pilot.pause()

    @pytest.mark.parametrize(
        "theme", ["ish-paper", "ish-ink", "ansi-dark", "ansi-light"]
    )
    def test_each_part_of_the_marked_source_reads(self, theme: str) -> None:
        """Issue #361: under ansi-dark the green number faded into the highlight.

        The number keeps the accent where the accent reads on the
        highlight, and takes the foreground of the highlight elsewhere.
        """

        async def body() -> None:
            app = ChatApp(Session(), theme=theme)
            async with app.run_test() as pilot:
                await self.marked(app, pilot)
                found = app.query_one("#sources", OptionList)
                assert unreadable(found, 1) == []
                number = dict(drawn_parts(found, 1))["[1]"]
                cursor = found.get_component_rich_style(
                    "option-list--option-highlighted"
                )
                accent = found.get_component_rich_style("result-list--bar")
                if theme.startswith("ansi"):
                    assert accent.color != cursor.color
                    assert number.color == cursor.color
                else:
                    assert number.color == accent.color

        run(body)

    def test_a_marked_source_shows_its_lines_below_the_list(self, tmp_path) -> None:
        page = tmp_path / "boot.md"
        page.write_text("# Watchdog\n\nIt resets the board.\n")
        chunk = replace(WATCHDOG, path=page)

        async def body() -> None:
            app = ChatApp(Session(chunk))
            async with app.run_test() as pilot:
                await self.marked(app, pilot)
                preview = app.query_one("#preview", Static)
                assert str(preview.border_title).endswith("boot.md:1-3 · markdown")
                assert preview.border_subtitle == "Watchdog"
                assert "resets the board" in app.text_of(chunk)
                # The preview reads its text as the picker does, from line 1.
                shown = preview.content
                assert isinstance(shown, Source)
                assert shown.first == 1
                assert shown.plain(40)[2].rstrip().endswith("It resets the board.")
                app.action_cycle_theme()
                app.query_one("#sources", OptionList).highlighted = 0
                await pilot.pause()
                app.action_cycle_theme()

        run(body)

    def test_a_slide_shows_the_text_its_parser_gives(self) -> None:
        slide = replace(WATCHDOG, place=SlideRange(2, 2))
        session = Session(slide)
        session.texts[slide] = "slide two"

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await self.marked(app, pilot)
                assert app.text_of(slide) == "slide two"

        run(body)

    def test_a_source_of_a_server_shows_the_text_it_sent(self) -> None:
        session = Session(remote=True)
        session.texts[WATCHDOG] = "sent by the server"
        bare = replace(WATCHDOG, symbol="Other")

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await self.marked(app, pilot)
                assert app.text_of(WATCHDOG) == "sent by the server"
                assert app.text_of(bare) == "The server sent no text of this chunk."

        run(body)

    def test_ctrl_s_grows_the_list_and_shows_the_marked_source(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                listed_rows = app.query_one("#sources", OptionList)
                preview = app.query_one("#preview", Static)
                await pilot.pause()
                assert listed_rows.styles.max_height.value == 6
                assert preview.display is False
                assert "^s more sources" in str(app.query_one("#keys", Static).content)
                await pilot.press("ctrl+s")
                await pilot.pause()
                assert app.grown
                # Two thirds of the 25 rows, less the rows of the preview.
                assert listed_rows.styles.max_height.value == 9
                assert preview.display is True
                assert preview.region.height > 3
                assert "^s fewer sources" in str(app.query_one("#keys", Static).content)
                await pilot.press("ctrl+s")
                await pilot.pause()
                assert listed_rows.styles.max_height.value == 6
                assert preview.display is False

        run(body)

    def test_a_reply_marks_its_first_source_and_shows_it_in_the_short_list(
        self,
    ) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            # A terminal of 19 rows gives the short list three rows.
            async with app.run_test(size=(80, 19)) as pilot:
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "and then?", 2)
                await pilot.pause()
                listed_rows = app.query_one("#sources", OptionList)
                # The question of the newest reply, then its source.
                assert listed_rows.highlighted == 3
                # As far down as the list scrolls: the newest source shows.
                assert listed_rows.scroll_offset.y == listed_rows.max_scroll_y == 1
                box = app.query_one("#sources-box")
                assert box.border_subtitle == "1 cited"

        run(body)

    def test_the_theme_of_the_settings_is_taken(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), theme="gruvbox")
            async with app.run_test():
                assert app.theme == "gruvbox"
            app = ChatApp(Session(), theme="no-such-theme")
            async with app.run_test():
                assert app.theme != "no-such-theme"

        run(body)

    def test_the_themes_of_ish_are_registered(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), theme="ish-ink")
            async with app.run_test():
                assert app.theme == "ish-ink"
                assert "ish-paper" in app.available_themes

        run(body)

    def test_the_chat_keeps_its_theme_as_it_ends(self, tmp_path) -> None:
        async def body() -> str:
            app = ChatApp(Session(), theme="ish-ink", tree=tmp_path, environ={})
            async with app.run_test() as pilot:
                await pilot.press("ctrl+t")
                assert not user_config_path().exists()
                chosen = app.theme
                await pilot.press("ctrl+q")
            return chosen

        chosen = asyncio.run(body())
        assert user_config_path().read_text() == f'tui_theme = "{chosen}"\n'

    def test_the_tree_of_the_chat_decides_who_sets_the_theme(self, tmp_path) -> None:
        """ish chat PATH loads the settings of PATH, not of the working directory."""
        tree_file = tmp_path / ".ish" / "config.toml"
        tree_file.parent.mkdir()
        tree_file.write_text('tui_theme = "ish-paper"\n')

        async def body() -> list[str]:
            app = ChatApp(Session(), theme="ish-ink", tree=tmp_path, environ={})
            async with app.run_test() as pilot:
                await pilot.press("ctrl+t")
                said = [n.message for n in app._notifications]
                await pilot.press("ctrl+q")
            return said

        said = asyncio.run(body())
        assert (
            f"{tree_file} sets tui_theme, so the next start takes that theme." in said
        )
        assert not user_config_path().exists()

    def test_a_chat_with_no_tree_reads_the_working_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        """A chat of a server has no tree here."""
        monkeypatch.chdir(tmp_path)
        app = ChatApp(Session())
        assert app._themes.tree == tmp_path


class TestOpen:
    def test_a_source_opens_at_its_line_in_the_editor(self) -> None:
        editor = Editor()

        async def body() -> None:
            app = ChatApp(
                Session(), environ={"EDITOR": "nvim -R"}, run=editor, leave=nullcontext
            )
            async with app.run_test() as pilot:
                await open_marked(app)
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
                assert editor.calls == [["nvim", "-R", "+1", "docs/boot.md"]]

        run(body)

    def test_the_shell_comes_before_the_editor_setting(self) -> None:
        """The window asks `editor.launch`, as `o N` and `/open N` do."""
        editor = Editor()
        session = Session()
        session.settings = Settings(editor="hx {file}:{line}")

        async def body() -> None:
            app = ChatApp(
                session, environ={"EDITOR": "vi"}, run=editor, leave=nullcontext
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
                assert editor.calls == [["vi", "+1", "docs/boot.md"]]

        run(body)

    def test_an_editor_of_the_line_comes_before_the_shell(self) -> None:
        editor = Editor()
        session = Session()
        session.settings = Settings(editor=EditorOfTheLine("hx {file}:{line}"))

        async def body() -> None:
            app = ChatApp(
                session, environ={"EDITOR": "vi"}, run=editor, leave=nullcontext
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
                assert editor.calls == [["hx", "docs/boot.md:1"]]

        run(body)

    def test_a_source_of_a_server_opens_from_a_copy(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        editor = Editor()
        session = Session(remote=True)
        session.texts[WATCHDOG] = "sent by the server"

        async def body() -> None:
            app = ChatApp(
                session,
                environ={"VISUAL": "vi"},
                run=editor,
                leave=nullcontext,
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
                (words,) = editor.calls
                assert words[:2] == ["vi", "+1"]
                assert Path(words[2]).read_text() == "sent by the server"

        run(body)

    def test_a_source_of_a_server_opens_its_whole_file_at_its_line(
        self, tmp_path, monkeypatch
    ) -> None:
        """A source of a server opened as the text of its chunk alone."""
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        editor = Editor()
        notices: list[str] = []
        chunk = replace(WATCHDOG, start_line=4, end_line=6)
        session = Session(chunk, remote=True)
        session.texts[chunk] = "## Watchdog\n"
        session.wholes[chunk.path] = "# Boot\n\nIt starts.\n## Watchdog\n"

        async def body() -> None:
            app = ChatApp(
                session, environ={"VISUAL": "vi"}, run=editor, leave=nullcontext
            )
            app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)

        run(body)
        ((vi, line, file),) = editor.calls
        assert (vi, line) == ("vi", "+4")
        assert Path(file).read_text() == "# Boot\n\nIt starts.\n## Watchdog\n"
        assert notices == [OPENING]

    def test_a_server_that_gives_no_whole_file_opens_the_chunk_with_a_note(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        editor = Editor()
        notices: list[str] = []
        session = Session(remote=True)
        session.texts[WATCHDOG] = "sent by the server"

        async def body() -> None:
            app = ChatApp(
                session, environ={"VISUAL": "vi"}, run=editor, leave=nullcontext
            )
            app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)

        run(body)
        assert [words[:2] for words in editor.calls] == [["vi", "+1"]]
        assert notices == [
            OPENING,
            "Only lines 1-3 of boot.md open. The server runs ish 0.22.1, which "
            "has no read_file tool.",
        ]

    def test_a_slow_read_runs_off_the_loop_of_the_window(self) -> None:
        """Open of a source of a server froze the chat while the server read it.

        The read of a whole file is a call to a server, which can take
        seconds. The chat reads on the thread of the lists, says so, and
        takes keys while it waits.
        """
        editor = Editor()
        notices: list[str] = []
        started, go = threading.Event(), threading.Event()
        threads: list[str] = []
        session = Session()
        here = session.opening

        def opening(chunk: Chunk, sent: str | None = None):
            threads.append(threading.current_thread().name)
            started.set()
            go.wait(5)
            return here(chunk, sent)

        session.opening = opening  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(
                session, environ={"VISUAL": "vi"}, run=editor, leave=nullcontext
            )
            app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                app.action_open_source()
                for _ in range(200):
                    if started.is_set():
                        break
                    await asyncio.sleep(0.01)
                # The read waits, and the chat still takes a key.
                await pilot.press("x")
                assert app.query_one("#question", QuestionField).value == "x"
                assert editor.calls == []
                go.set()
                await app.workers.wait_for_complete(
                    [w for w in app.workers if w.group == "open"]
                )

        run(body)
        assert threads == ["ish-chat-filters"]
        assert notices == [OPENING]
        assert editor.calls == [["vi", "+1", "docs/boot.md"]]

    def test_a_second_open_of_a_source_that_still_reads_starts_no_second_editor(
        self,
    ) -> None:
        """Each ctrl+o started an editor while the read of the first still ran."""
        editor = Editor()
        started, go = threading.Event(), threading.Event()
        reads: list[Chunk] = []
        session = Session()
        here = session.opening

        def opening(chunk: Chunk, sent: str | None = None):
            reads.append(chunk)
            started.set()
            go.wait(5)
            return here(chunk, sent)

        session.opening = opening  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(
                session, environ={"VISUAL": "vi"}, run=editor, leave=nullcontext
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                app.action_open_source()
                for _ in range(200):
                    if started.is_set():
                        break
                    await asyncio.sleep(0.01)
                app.action_open_source()
                app.action_open_source()
                go.set()
                await app.workers.wait_for_complete(
                    [w for w in app.workers if w.group == "open"]
                )
                await open_marked(app)

        run(body)
        assert len(reads) == 2
        assert [words[:2] for words in editor.calls] == [["vi", "+1"], ["vi", "+1"]]

    def test_a_read_that_fails_says_why_and_opens_nothing(self) -> None:
        editor = Editor()
        notices: list[str] = []
        session = Session()

        def opening(chunk: Chunk, sent: str | None = None):
            raise OSError("the server went away")

        session.opening = opening  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(
                session, environ={"VISUAL": "vi"}, run=editor, leave=nullcontext
            )
            app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)

        run(body)
        assert notices == [OPENING, "Cannot open the source: the server went away"]
        assert editor.calls == []

    def test_no_editor_and_an_editor_that_cannot_start_say_so(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), environ={})
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
            broken = Editor(OSError("no such program"))
            app = ChatApp(
                Session(), environ={"EDITOR": "hx"}, run=broken, leave=nullcontext
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)

        run(body)


class TestTheEditorTakesTheTerminal:
    """A text source opens in the editor in the terminal of the chat."""

    def test_the_chat_waits_while_the_editor_runs(self) -> None:
        seen: list[str] = []

        @contextmanager
        def leave():
            seen.append("suspend")
            yield
            seen.append("resume")

        def editor(words, **_kw) -> subprocess.CompletedProcess:
            seen.append(" ".join(words))
            return subprocess.CompletedProcess(words, 0)

        async def body() -> None:
            app = ChatApp(
                Session(), environ={"VISUAL": "nvim"}, run=editor, leave=leave
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)

        run(body)
        assert seen == ["suspend", "nvim +1 docs/boot.md", "resume"]

    def test_a_pdf_goes_to_the_system_opener_and_not_the_editor(self, tmp_path) -> None:
        pdf = replace(WATCHDOG, path=tmp_path / "fips.pdf", place=PageRange(4, 5))
        session = Session(pdf)
        session.settings = Settings(editor="nvim +{line} {file}")
        editor = Editor()
        opened: list[tuple] = []

        async def body() -> None:
            app = ChatApp(
                session,
                environ={"VISUAL": "nvim"},
                run=editor,
                leave=nullcontext,
                open_default=lambda words, file: opened.append((words, file)),
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)

        run(body)
        assert editor.calls == []
        assert opened == [(["xdg-open", str(pdf.path)], pdf.path)]

    def test_the_chat_gives_the_terminal_away_by_suspending(self) -> None:
        app = ChatApp(Session())
        assert app._leave == app.suspend


def test_the_conversation_reads_the_session(monkeypatch) -> None:
    """The line mode and the window run one Conversation of the same session."""
    seen: list[Any] = []
    monkeypatch.setattr(ChatApp, "run", lambda self: seen.append(self.session))
    from ish.interfaces.cli import chat

    session = Session()
    assert chat.in_a_window(session, brief=True) == 0
    assert seen == [session]


def test_a_terminal_that_cannot_be_given_away_says_so() -> None:
    from textual.app import SuspendNotSupported

    def cannot() -> Any:
        raise SuspendNotSupported("headless")

    async def body() -> None:
        editor = Editor()
        app = ChatApp(Session(), environ={"EDITOR": "vi"}, run=editor, leave=cannot)
        async with app.run_test() as pilot:
            await ask(app, pilot, "why?", 1)
            app.query_one("#sources", OptionList).highlighted = 1
            await open_marked(app)
        assert editor.calls == []

    run(body)


def test_the_conversation_answers_with_no_window() -> None:
    from ish.interfaces.conversation import Conversation

    conversation = Conversation(Session(), brief=True)
    answered = conversation.reply("why?")
    assert answered.cited == [WATCHDOG]
    assert "resets the board" in answered.text


async def offered(app: ChatApp, widget: str, count: int) -> list[str]:
    """Wait until the list *widget* offers *count* values, and return them."""
    listed = app.query_one(widget, SelectionList)
    for _ in range(200):
        if listed.option_count >= count:
            break
        await asyncio.sleep(0.02)
    return [
        str(listed.get_option_at_index(i).value) for i in range(listed.option_count)
    ]


class TestFilters:
    """A label of the command line starts ticked, and the person can untick it."""

    def test_the_tree_offers_its_types_and_labels(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test():
                assert await offered(app, "#types", 2) == ["code", "doc"]
                assert await offered(app, "#labels", 2) == ["hwe", "sys"]
                assert app.query_one("#filters-box", Collapsible).collapsed

        run(body)

    def test_a_label_of_the_line_starts_ticked_and_can_be_unticked(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(
                session,
                narrowing={"label": ("specs",), "lang": ["markdown"], "type": ["doc"]},
            )
            async with app.run_test() as pilot:
                # Folded, with what is ticked on its heading.
                assert app.query_one("#filters-box", Collapsible).collapsed
                labels = await offered(app, "#labels", 3)
                assert labels == ["specs", "hwe", "sys"]
                await ask(app, pilot, "why?", 1)
                assert session.narrowed[-1] == {
                    "type": ("doc",),
                    "label": ("specs",),
                    "lang": ["markdown"],
                }
                box = app.query_one("#filters-box", Collapsible)
                assert box.title == "Filters: type:doc label:specs"
                app.query_one("#labels", SelectionList).deselect("specs")
                app.query_one("#types", SelectionList).deselect("doc")
                await pilot.pause()
                assert box.title == "Filters: none"
                await ask(app, pilot, "and?", 2)
                assert session.narrowed[-1] == {"lang": ["markdown"]}

        run(body)

    def test_a_label_left_out_shows_and_can_be_unticked(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session, narrowing={"label": ("-sys",)})
            async with app.run_test() as pilot:
                assert await offered(app, "#labels", 3) == ["-sys", "hwe", "sys"]
                labels = app.query_one("#labels", SelectionList)
                box = app.query_one("#filters-box", Collapsible)
                assert list(labels.selected) == ["-sys"]
                await ask(app, pilot, "why?", 1)
                assert session.narrowed[-1] == {"label": ("-sys",)}
                labels.deselect("-sys")
                await pilot.pause()
                assert box.title == "Filters: none"
                await typed(app, pilot, "/label hwe,-old")
                await pilot.pause()
                assert list(labels.selected) == ["hwe,-old"]
                assert box.title == "Filters: label:hwe,-old"

        run(body)

    def test_a_sign_lists_each_label_to_leave_out(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test():
                await offered(app, "#labels", 2)
                app.show_slash("/label -")
                assert [s.text for s in app._slash] == ["/label -hwe", "/label -sys"]

        run(body)

    def test_a_single_label_of_the_line_is_one_word(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), narrowing={"label": "specs", "type": 3})
            async with app.run_test():
                assert app.conversation.chat.filters == Filters(label=("specs",))

        run(body)

    def test_a_server_lists_its_types_and_labels(self) -> None:
        async def body() -> None:
            app = ChatApp(Server())
            async with app.run_test():
                assert await offered(app, "#types", 1) == ["spec"]

        run(body)

    def test_a_listing_that_fails_only_warns(self) -> None:
        session = Session()
        session.listing_fails = True

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await pilot.pause()
                assert app.query_one("#types", SelectionList).option_count == 0
                await ask(app, pilot, "why?", 1)

        run(body)

    def test_ctrl_f_opens_the_filters_and_moves_there(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                app.action_filters()
                await pilot.pause()
                assert not app.query_one("#filters-box", Collapsible).collapsed
                assert app.focused is app.query_one("#types", SelectionList)
                app.action_filters()
                assert app.query_one("#filters-box", Collapsible).collapsed

        run(body)


class TestFollow:
    """The chat stayed where it was while a reply grew below the screen."""

    def test_a_reply_shows_from_its_question_unless_the_person_scrolled_up(
        self,
    ) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(80, 16)) as pilot:
                for n in range(4):
                    await ask(app, pilot, f"question {n}?", n + 1)
                await pilot.pause()
                messages = app.query_one("#messages", VerticalScroll)
                # The reply is taller than the pane, so its question is at the
                # top, and the end is below the pane.
                question = app.query(".question").exclude(".aside").last()
                assert "question 3?" in str(question.render())
                for _ in range(500):
                    if question.region.y == messages.content_region.y:
                        break
                    await pilot.pause(0.02)
                assert question.region.y == messages.content_region.y
                assert 0 < messages.scroll_y < messages.max_scroll_y
                # The person scrolls up, and a growing reply leaves them there.
                messages.release_anchor()
                messages.scroll_home(animate=False)
                await pilot.pause()
                last = app.query(Markdown).last()
                await last.update(last.source + "\n\nMore text." * 10)
                await pilot.pause()
                assert messages.scroll_y == 0
                # Back at the end, the chat follows the reply again.
                messages.scroll_end(animate=False)
                await pilot.pause()
                await last.update(last.source + "\n\nEven more." * 10)
                await pilot.pause()
                assert messages.scroll_y == messages.max_scroll_y

        run(body)


class TestPanes:
    def test_keys_resize_the_sidebar_and_the_list_within_bounds(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.press("alt+right")
                assert app.side_percent == 55
                for _ in range(20):
                    app.action_side(5)
                assert app.side_percent == 70
                for _ in range(20):
                    app.action_side(-5)
                assert app.side_percent == 20
                assert app.query_one("#side").styles.width.value == 20
                await pilot.press("alt+down")
                assert app.list_lines == 15
                for _ in range(20):
                    app.action_list(-3)
                assert app.list_lines == 3

        run(body)


class TestPreviewLanguage:
    def test_the_title_names_the_language_and_asciidoc_is_highlighted(self) -> None:
        spec = replace(WATCHDOG, path=Path("spec/wdt.adoc"), language="asciidoc")
        session = Session(spec, remote=True)
        session.texts[spec] = "= Watchdog\n\nIt *resets* the board."

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await pilot.pause()
                preview = app.query_one("#preview", Static)
                assert preview.border_title == "spec/wdt.adoc:1-3 · asciidoc"
                assert preview.content.syntax.lexer.name == "Markdown"

        run(body)


def status_of(app: ChatApp) -> str:
    return app.query_one(StatusLine).render().plain


def with_model(session: Session) -> Session:
    session.settings = replace(session.settings, answer_model="sonnet")
    return session


class TestTheLayout:
    """The chat fits 80 columns, and stands its panes side by side from 120."""

    def test_at_80_columns_the_boxes_stand_one_above_the_other(self) -> None:
        async def body() -> None:
            app = ChatApp(with_model(Session()))
            async with app.run_test(size=(80, 30)) as pilot:
                assert status_of(app).startswith("ish chat  tree  a new chat")
                await ask(app, pilot, "what resets the board?", 1)
                await pilot.pause()
                status = status_of(app)
                assert status.startswith("ish chat  tree  what resets the board?")
                assert status.endswith("this machine · sonnet")
                chat = app.query_one("#messages").region
                sources = app.query_one("#sources-box").region
                field = app.query_one("#ask-box").region
                keys = app.query_one("#keys").region
                assert not app.query_one("#main").has_class("wide")
                assert chat.width == sources.width == field.width == 80
                assert chat.bottom <= sources.y < sources.bottom <= field.y
                assert (field.height, keys.y) == (3, 29)
                assert app.query_one("#preview").display is False
                assert app.query_one("#messages").border_title == "Chat"
                assert app.query_one("#ask-box").border_title == "Ask"
                assert app.query_one("#ask-box").border_subtitle == "↵ send"
                bar = str(app.query_one("#keys", Static).content)
                assert bar.startswith(
                    "^o open  ^y copy  ↵ ask  f1 keys  ^l chats  ^n new"
                )
                assert lines(app, ".who") == ["you", "ish"]

        run(body)

    def test_a_citation_shows_in_the_accent(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                (paragraph,) = app.query(CitedParagraph)
                content = paragraph.content
                assert isinstance(content, Content)
                cited = [
                    content.plain[span.start : span.end]
                    for span in content.spans
                    if span.style == "bold $accent"
                ]
                assert cited == ["[1]"]

        run(body)

    def test_a_bracket_on_a_word_or_in_code_is_no_citation(self) -> None:
        """A register index such as x[2] took the accent of a citation."""
        session = Session()
        real = session.ask

        def indexed(question: str, **kw: Any) -> Answer:
            answer = real(question, **kw)
            part = AnswerPart("Reg x[2] and `a [3]` hold it.", (session.chunk,))
            return replace(answer, parts=(part,))

        session.ask = indexed  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                (paragraph,) = app.query(CitedParagraph)
                content = paragraph.content
                assert isinstance(content, Content)
                assert "x[2]" in content.plain
                cited = [
                    content.plain[span.start : span.end]
                    for span in content.spans
                    if span.style == "bold $accent"
                ]
                assert cited == ["[1]"]

        run(body)

    def test_at_120_columns_the_sources_stand_beside_the_chat(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(120, 32)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                chat = app.query_one("#messages").region
                side = app.query_one("#side").region
                preview = app.query_one("#preview")
                assert app.query_one("#main").has_class("wide")
                assert chat.right <= side.x
                assert side.width == 60
                assert preview.display is True
                assert preview.region.y > app.query_one("#sources-box").region.y
                # The sources go below the chat again on a narrow terminal.
                await pilot.resize_terminal(80, 30)
                await pilot.pause()
                assert not app.query_one("#main").has_class("wide")
                assert app.query_one("#side").region.width == 80

        run(body)

    def test_a_chat_of_a_server_names_its_host(self) -> None:
        session = Server()
        session.place = "https://ish.example.com/mcp"

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test(size=(80, 30)):
                assert status_of(app).endswith("ish.example.com · no model")

        run(body)

    def test_the_status_line_names_the_model_of_model(self) -> None:
        async def body() -> None:
            app = ChatApp(with_model(Session()))
            async with app.run_test(size=(80, 30)) as pilot:
                await typed(app, pilot, "/model haiku")
                assert status_of(app).endswith("this machine · haiku")

        run(body)

    def test_a_filter_of_the_chat_shows_on_the_ask_box(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), narrowing={"type": ["doc"]})
            async with app.run_test(size=(80, 30)):
                box = app.query_one("#ask-box")
                assert box.border_subtitle == "type:doc · ↵ send"

        run(body)


class TestOfficeFiles:
    """A deck went to the editor at a line, as a zip it cannot read."""

    def deck(self, tmp_path: Path) -> Chunk:
        return replace(
            WATCHDOG,
            path=tmp_path / "plan.pptx",
            language="pptx",
            place=SlideRange(3, 3),
        )

    def test_a_local_deck_opens_in_its_own_program(self, tmp_path) -> None:
        deck = self.deck(tmp_path)
        session = Session(deck)
        session.texts[deck] = "slide three"
        opened: list[tuple] = []

        async def body() -> None:
            app = ChatApp(
                session,
                environ={},
                open_default=lambda words, file: opened.append((words, file)),
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
            assert opened == [(["xdg-open", str(deck.path)], deck.path)]

        run(body)

    def test_a_program_that_fails_soon_after_its_start_says_why(self, tmp_path) -> None:
        """The window said nothing when xdg-open ended with an error."""
        deck = self.deck(tmp_path)
        session = Session(deck)
        session.texts[deck] = "slide three"

        class Ran:
            said = "Started xdg-open."

            def failure(self, timeout: float = 0.0) -> str:
                return "xdg-open ended with code 4. Reason: no display."

        async def body() -> None:
            app = ChatApp(session, environ={}, open_default=lambda w, f: Ran())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
                await app.workers.wait_for_complete()
                said = [n.message for n in app._notifications]
                assert "xdg-open ended with code 4. Reason: no display." in said

        run(body)

    def test_a_program_that_starts_is_named(self, tmp_path) -> None:
        deck = self.deck(tmp_path)
        session = Session(deck)
        session.texts[deck] = "slide three"

        class Ran:
            said = "Started xdg-open."

            def failure(self, timeout: float = 0.0) -> str:
                return ""

        async def body() -> None:
            app = ChatApp(session, environ={}, open_default=lambda w, f: Ran())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
                await app.workers.wait_for_complete()
                assert "Started xdg-open." in [n.message for n in app._notifications]

        run(body)

    def test_a_deck_that_cannot_open_says_why(self, tmp_path) -> None:
        deck = self.deck(tmp_path)
        session = Session(deck)
        session.texts[deck] = "slide three"

        def fail(words, file) -> None:
            raise EditorError("Cannot run xdg-open")

        async def body() -> None:
            app = ChatApp(session, environ={}, open_default=fail)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)

        run(body)

    def test_a_deck_of_a_server_opens_as_text(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        deck = self.deck(tmp_path)
        session = Session(deck, remote=True)
        session.texts[deck] = "slide three"
        editor = Editor()

        async def body() -> None:
            app = ChatApp(
                session,
                environ={"EDITOR": "vi"},
                run=editor,
                leave=nullcontext,
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
            ((_vi, _line, path),) = editor.calls
            assert Path(path).name.startswith("plan-1-3-")
            assert path.endswith(".txt")

        run(body)

    def test_a_source_the_server_sent_no_text_for_opens_nothing(
        self, tmp_path, monkeypatch
    ) -> None:
        """A copy held the words that no text came, and opened in the editor."""
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        editor = Editor()
        notices: list[str] = []

        async def body() -> None:
            app = ChatApp(
                Session(remote=True),
                environ={"EDITOR": "vi"},
                run=editor,
                leave=nullcontext,
            )
            async with app.run_test() as pilot:
                app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                await open_marked(app)
            assert editor.calls == []
            assert notices == [
                OPENING,
                f"{NO_TEXT} The server runs ish 0.22.1, which has no read_file tool.",
            ]

        run(body)


class TestTickMarks:
    """A ticked and an unticked filter differed by color alone."""

    def test_a_ticked_filter_reads_x_and_an_unticked_one_reads_blank(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), narrowing={"label": ["specs"]})
            async with app.run_test(size=(120, 40)) as pilot:
                app.action_filters()
                await offered(app, "#labels", 3)
                await pilot.pause()
                labels = app.query_one("#labels", SelectionList)
                lines = [labels.render_line(y).text for y in range(3)]
                assert lines[0].startswith("[X] specs")
                assert lines[1].startswith("[ ] hwe")
                # A line below the last option draws no box.
                assert "[" not in labels.render_line(10).text

        run(body)


class TestTheWindowWhileAnAnswerGathers:
    """A resize waited behind the answer, and the screen showed garbage."""

    def test_keys_work_and_a_new_turn_waits_for_the_reply(self) -> None:
        session = Session()
        gate = threading.Event()
        answer = session.ask

        def slow(question, **kw):
            gate.wait(5)
            return answer(question, **kw)

        session.ask = slow  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test(size=(100, 30)) as pilot:
                field = app.query_one("#question", QuestionField)
                field.value = "why?"
                await pilot.press("enter")
                await pilot.pause()
                assert app.answering
                # The app handles a resize and a key while the answer gathers.
                await pilot.resize_terminal(80, 24)
                await pilot.press("alt+down")
                assert app.short_lines == 7
                field.value = "and then?"
                await pilot.press("enter")
                assert field.value == "and then?"
                app.action_new_chat()
                await pilot.pause()
                assert len(replies(app)) == 1
                gate.set()
                field.value = ""
                await ask(app, pilot, "and then?", 2)
                # The second turn ran after the first, with it as history.
                first, second = [q for q, _ in session.asked]
                assert first == "why?"
                assert second.endswith("Question: and then?")

        run(body)

    def test_ctrl_c_ends_the_chat_with_130(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await pilot.press("ctrl+c")
                await pilot.pause()
            assert app.return_code == 130

        run(body)

    def test_ctrl_c_with_text_selected_copies_it_and_the_chat_goes_on(self) -> None:
        from textual.widgets.text_area import Selection

        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                field = app.query_one("#question", QuestionField)
                field.value = "watchdog"
                field.selection = Selection((0, 0), (0, 5))
                await pilot.press("ctrl+c")
                await pilot.pause()
                assert app.is_running
                assert app.clipboard == "watch"

        run(body)

    def test_quit_works_while_an_answer_gathers(self) -> None:
        session = Session()
        gate = threading.Event()
        session.ask = lambda question, **kw: gate.wait(5)  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                app.query_one("#question", QuestionField).value = "why?"
                await pilot.press("enter")
                app.query_one("#question", QuestionField).value = "/quit"
                await pilot.press("enter")
                await pilot.pause()
            gate.set()
            assert app.return_code == 0

        run(body)


class TestKeptChats:
    def test_chats_lists_and_resume_shows_and_goes_on(self, tmp_path) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#question", QuestionField).value = "/chats"
                await pilot.press("enter")
                await pilot.pause()
                assert any(
                    "1 question  why?" in line for line in lines(app, ".question")
                )
                app.query_one("#question", QuestionField).value = "/resume 1"
                await pilot.press("enter")
                await pilot.pause()
                assert len(replies(app)) == 1
                assert app.conversation.chat is not None
                assert app.conversation.chat.id == store.chats()[0].id
                app.query_one("#question", QuestionField).value = "/resume 7"
                await pilot.press("enter")
                await pilot.pause()

        run(body)

    def test_a_kept_answer_shows_on_open_and_the_next_question_reads_it(
        self, tmp_path
    ) -> None:
        """`ish chat --continue` opens the window on the last kept chat."""
        from ish.adapters.chat_store import ChatFolder
        from ish.interfaces import chat_log

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        answer = Answer(
            parts=(AnswerPart("The watchdog resets the board.", (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG,),
        )
        assert chat_log.keep_answer(session, "why?", answer, brief=False)
        [kept] = store.chats()

        async def body() -> None:
            app = ChatApp(session, resumed=kept)
            async with app.run_test() as pilot:
                await pilot.pause()
                assert replies(app) == [reply_text(kept.turns[0].answer)]
                assert "why?" in lines(app, ".question")
                assert session.asked == []
                app.query_one("#question", QuestionField).value = "/more"
                await pilot.press("enter")
                for _ in range(100):
                    if "Ask a question to go on" in replies(app)[-1]:
                        break
                    await asyncio.sleep(0.02)
                assert "Ask a question to go on" in replies(app)[-1]
                await ask(app, pilot, "and then?", 3)
                [(asked, _brief)] = session.asked
                assert "Q: why?\nA: The watchdog resets the board." in asked
                assert asked.endswith("Question: and then?")

        run(body)

    def kept_chat(self, tmp_path) -> tuple[Session, StoredChat]:
        """Return a session that keeps one chat, and that chat."""
        from ish.adapters.chat_store import ChatFolder
        from ish.interfaces import chat_log

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        answer = Answer(
            parts=(AnswerPart("The watchdog resets the board.", (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG,),
        )
        assert chat_log.keep_answer(session, "why?", answer, brief=False)
        [kept] = store.chats()
        assert "## Sources" in kept.turns[0].answer
        return session, kept

    @pytest.mark.parametrize("width", [100, 140])
    def test_a_kept_reply_lists_no_sources_and_cites_as_a_new_one(
        self, tmp_path, width: int
    ) -> None:
        """Issue #362: a kept reply listed the sources the panel lists.

        Below 120 columns Textual hid the list as link definitions, and a
        citation showed as ``^1``. The reply shows ``[1]`` in the accent
        at every width, as a new reply does.
        """
        session, kept = self.kept_chat(tmp_path)

        async def body() -> None:
            app = ChatApp(session, resumed=kept, theme="ish-ink")
            async with app.run_test(size=(width, 30)) as pilot:
                await pilot.pause()
                assert app.query_one("#main").has_class("wide") is (width >= 120)
                shown = drawn_replies(app)
                text = "".join(segment.text for segment in shown)
                assert "The watchdog resets the board." in text
                assert "^1" not in text
                assert "Sources" not in text
                assert "boot.md" not in text
                [cited] = [s for s in shown if s.text.strip() == "[1]"]
                assert cited.style is not None
                assert cited.style.color is not None
                accent = app.theme_variables["accent"].lower()
                assert cited.style.color.get_truecolor().hex == accent
                assert listed(app) == ["why?", "[1] Watchdog docs/boot.md:1-3 doc"]

        run(body)

    def test_a_resize_keeps_the_list_out_of_a_kept_reply(self, tmp_path) -> None:
        session, kept = self.kept_chat(tmp_path)

        async def body() -> None:
            app = ChatApp(session, resumed=kept)
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                [shown] = replies(app)
                assert "## Sources" not in shown
                await pilot.resize_terminal(140, 30)
                await _until(lambda: app.query_one("#main").has_class("wide"))
                assert replies(app) == [shown]

        run(body)

    def test_a_new_reply_lists_no_sources_at_any_width(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(140, 30)) as pilot:
                await ask(app, pilot, "what resets the board?", 1)
                assert "boot.md" not in replies(app)[0]
                await pilot.resize_terminal(100, 30)
                await pilot.pause()
                assert "boot.md" not in replies(app)[0]

        run(body)

    def test_the_window_shows_why_it_starts_empty(self) -> None:
        """The window hides stderr, so it shows why no kept chat goes on."""
        notices: list[str] = []

        async def body() -> None:
            app = ChatApp(Session(), notice="No chat of this tree is kept.")
            app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
            async with app.run_test() as pilot:
                await pilot.pause()

        run(body)
        assert notices == ["No chat of this tree is kept."]

    def test_no_kept_chat_says_so(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                app.query_one("#question", QuestionField).value = "/chats"
                await pilot.press("enter")
                await pilot.pause()
                assert "No chat of this tree is kept." in lines(app, ".question")

        run(body)


class Answers(Session):
    """Answer each question with one *answer*."""

    def __init__(self, answer: Answer) -> None:
        super().__init__()
        self.answer = answer

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        return self.answer


class TestCopyOfAReopenedChat:
    """Issue #375: yy of a reopened chat said there was no answer yet.

    The chat showed its kept replies, but only a reply of this run set
    the text that yy copies. yy copies the last reply that the chat
    shows, new or kept, by one rule: ``copy_text()`` of issue #395. It gives
    the answer and the list of its sources.
    """

    NOTHING = "There is no answer yet. Ask a question first."

    def vim_store(
        self, tmp_path, session: Session | None = None
    ) -> tuple[Session, Any]:
        """Return a session under vim that keeps its chats, and the store."""
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = session or Session()
        session.settings = Settings(tui_keymap="vim")
        session.chat_store = lambda: store
        return session, store

    async def copy(self, app: ChatApp, pilot) -> list[str]:
        """Press yy in the normal mode, and return the notices."""
        await pilot.press("escape", "y", "y")
        await pilot.pause()
        return [str(n.message) for n in app._notifications]

    @pytest.mark.parametrize("how", ["continue", "/resume", "ctrl+l"])
    def test_yy_copies_the_last_kept_reply(self, tmp_path, how: str) -> None:
        from ish.interfaces.conversation import Conversation

        session, store = self.vim_store(tmp_path)
        conversation = Conversation(session)
        conversation.reply("why?")
        conversation.reply("and then?")
        [kept] = store.chats()
        copied: list[str] = []

        async def body() -> None:
            app = ChatApp(session, resumed=kept if how == "continue" else None)
            app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
            async with app.run_test(size=(120, 30)) as pilot:
                if how == "/resume":
                    for line in ("/chats", "/resume 1"):
                        app.query_one("#question", QuestionField).value = line
                        await pilot.press("enter")
                        await pilot.pause()
                elif how == "ctrl+l":
                    await pilot.press("ctrl+l")
                    await pilot.pause()
                    await pilot.press("enter")
                await _until(lambda: len(replies(app)) == 2)
                notices = await self.copy(app, pilot)
                assert self.NOTHING not in notices
                assert "Copied the answer" in notices

        run(body)
        assert copied == [
            "# and then?\n\nThe watchdog resets the board. [^1]\n\n"
            "## Sources\n\n[^1]: boot.md:1-3\n    Watchdog\n    docs/"
        ]

    @pytest.mark.parametrize("name", copy_rule.NAMES)
    def test_a_new_and_a_kept_reply_copy_by_one_rule(self, tmp_path, name) -> None:
        other = replace(WATCHDOG, start_line=40, end_line=50, symbol="Other")
        answer, brief = copy_rule.replies(WATCHDOG, other)[name]
        session, _store = self.vim_store(tmp_path, Answers(answer))
        copied: list[str] = []
        shown: list[str] = []

        async def body() -> None:
            app = ChatApp(session, brief=brief)
            app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
            async with app.run_test(size=(120, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await self.copy(app, pilot)
                await pilot.press("ctrl+n")
                await pilot.pause()
                assert self.NOTHING in await self.copy(app, pilot)
                await pilot.press("ctrl+l")
                await pilot.pause()
                await pilot.press("enter")
                await _until(lambda: len(replies(app)) == 1)
                shown.extend(replies(app))
                await self.copy(app, pilot)

        run(body)
        assert len(copied) == 2
        for text in copied:
            copy_rule.follows_the_copy_rule(name, text)
        if not brief:
            assert copied[0] == copied[1]
        # The kept reply shows no sentence that leads into nothing.
        assert CLOSEST_LEAD not in shown[0]


class TestTheStepsOfAReply:
    """One line that named the last step read as stuck for half a minute."""

    def test_the_steps_show_with_their_time_until_the_answer(self) -> None:
        import threading

        session = Session()
        gate = threading.Event()
        answer = session.ask

        def slow(question, **kw):
            kw["on_step"](AnswerStep(SEARCHING))
            gate.wait(timeout=5)
            return answer(question, **kw)

        session.ask = slow

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                app.query_one("#question", QuestionField).value = "why?"
                await pilot.press("enter")
                for _ in range(50):
                    await asyncio.sleep(0.05)
                    if any("Searching ·" in r for r in replies(app)):
                        break
                shown = replies(app)[-1]
                assert "Searching ·" in shown
                assert "s in all" in shown
                gate.set()
                for _ in range(100):
                    if not app.answering:
                        break
                    await asyncio.sleep(0.02)
                await pilot.pause(0.3)
                assert "watchdog resets the board" in replies(app)[-1]

        run(body)


class TestATreeWithNoIndex:
    """The chat window shows what reach() of the session gives.

    The window answered from a place beside a tree with no index with no
    word of it, and the warning went to stderr behind the window.
    """

    def test_a_partial_answer_shows_the_note(self) -> None:
        from ish.application.freshness import no_index

        session = Session()
        note = no_index(Path("/tree"))
        session.reached = Reach(note, beside=True)

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "what resets the board?", 1)
                (reply,) = replies(app)
                assert "The watchdog resets the board. [1]" in reply
                assert reply.endswith(f"> {note}")

        run(body)

    def test_a_tree_that_reaches_nothing_asks_no_model(self) -> None:
        from ish.application.freshness import no_index

        session = Session()
        note = no_index(Path("/tree"))
        session.reached = Reach(note)

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "what resets the board?", 1)
                assert replies(app) == [note]
                assert session.asked == []

        run(body)


def test_ctrl_c_in_the_window_gives_130_to_the_shell(monkeypatch) -> None:
    def interrupted(self) -> None:
        self._return_code = 130

    monkeypatch.setattr(ChatApp, "run", interrupted)
    from ish.interfaces.cli import chat

    assert chat.in_a_window(Session(), brief=True) == 130


class TestTheCommandsThatKeepAChat:
    """/pin, /unpin, /why, /fork, /export, and the title, in the window."""

    def test_a_pin_names_itself_and_reaches_the_next_question(self) -> None:
        session = Session()

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await typed(app, pilot, "/pin 1")
                assert app.conversation.chat.pins == ()
                await ask(app, pilot, "why?", 1)
                await typed(app, pilot, "/pin 1")
                assert app.conversation.chat.pins == (WATCHDOG,)
                box = app.query_one("#filters-box", Collapsible)
                assert box.title == "Filters: none · 1 pinned"
                assert app.query_one("#ask-box").border_subtitle == (
                    "1 pinned · ↵ send"
                )
                said = [n.message for n in app._notifications]
                assert "Pinned: docs/boot.md:1-3" in said
                await typed(app, pilot, "/unpin")
                assert app.conversation.chat.pins == ()
                assert box.title == "Filters: none"

        run(body)

    def test_why_shows_its_lines_in_the_chat(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await typed(app, pilot, "/why")
                assert "The last answer read no source." in lines(app, ".question")

        run(body)

    def test_about_says_what_the_tree_holds_and_is_no_turn(self) -> None:
        async def body() -> None:
            session = Described()
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await typed(app, pilot, "/label hwe")
                await typed(app, pilot, "/about docs")
                await settled(app, pilot, "The specifications.")
                assert session.described_with == [("docs", {"label": ("hwe",)})]
                assert "/about docs" in lines(app, ".question")
                assert [t.question for t in app.conversation.chat.turns] == ["why?"]
                # Each command about the last answer still means that answer.
                assert app._answer.startswith("# why?")
                await typed(app, pilot, "/pin 1")
                assert app.conversation.chat.pins == (WATCHDOG,)
                await typed(app, pilot, "/more")
                await pilot.pause()
                assert session.asked[-1] == ("why?", False)

        run(body)

    def test_about_shows_what_its_counts_leave_out(self) -> None:
        async def body() -> None:
            session = Described()
            session.reached = Reach(unread="A newer ish wrote the index of docs.")
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await typed(app, pilot, "/about docs")
                await settled(app, pilot, "\n\n> A newer ish wrote the index of docs.")

        run(body)

    def test_about_an_unknown_part_says_so_in_its_place(self) -> None:
        async def body() -> None:
            app = ChatApp(Described())
            async with app.run_test() as pilot:
                await typed(app, pilot, "/about dcos")
                await settled(app, pilot, "There is no part `dcos` here.")
                assert app.query(CitedMarkdown).last().has_class("failed")

        run(body)

    def test_about_of_a_chat_that_the_person_left_shows_nothing(self) -> None:
        async def body() -> None:
            session = Described()
            session.gate.clear()
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await typed(app, pilot, "/about docs")
                assert app.query(CitedMarkdown).last()._markdown == COUNTING
                app.action_new_chat()
                await pilot.pause()
                session.gate.set()
                await app.workers.wait_for_complete()
                assert not app.query(CitedMarkdown)

        run(body)

    def test_fork_goes_on_with_the_new_chat(self, tmp_path) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "and then?", 2)
                first = app.conversation.chat.id
                await typed(app, pilot, "/fork 1")
                assert app.conversation.chat.id != first
                assert len(replies(app)) == 1
                assert len(store.chats()) == 2
                said = [n.message for n in app._notifications]
                assert "A new chat goes on from turn 1: why? (fork)" in said

        run(body)

    def test_export_writes_the_chat_and_a_failure_warns(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)

        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await typed(app, pilot, "/export")
                await ask(app, pilot, "why?", 1)
                await typed(app, pilot, "/export chat.md")
                said = [n.message for n in app._notifications]
                assert "The chat has no turn yet. Ask a question first." in said
                assert f"Wrote the chat to {tmp_path / 'chat.md'}" in said

        run(body)

    def test_the_status_line_takes_the_title_when_it_lands(self, tmp_path) -> None:
        """The title showed one answer late, at the next reply."""
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        go = threading.Event()

        def title(_turn: object) -> str:
            go.wait(10)
            return "Watchdog reset"

        session.title = title  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                assert app._title == "why?"
                go.set()
                # The title comes on its own thread, and the window hears it.
                for _ in range(200):
                    if app._title != "why?":
                        break
                    await pilot.pause(0.05)
                assert app._title == "Watchdog reset"
                await typed(app, pilot, "/chats")
                assert any("Watchdog reset" in line for line in lines(app, ".question"))

        run(body)

    def test_a_title_of_another_chat_changes_nothing(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.show_title("another chat", "Elsewhere")
                assert app._title == "why?"

        run(body)

    def test_a_title_after_the_window_closed_shows_nowhere(self) -> None:
        app = ChatApp(Session())
        app._title_landed("abc", "Late")
        assert app._title == ""

    def test_a_title_as_the_window_stops_raises_nothing(self) -> None:
        """A window that stopped between the test and the call raised on the thread."""

        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)

                def stopped(*args: Any) -> None:
                    raise RuntimeError("App is not running")

                app.call_from_thread = stopped  # type: ignore[method-assign]
                app._title_landed(app.conversation.chat.id, "Late")
                assert app._title == "why?"

        run(body)


class TestBracketsAreText:
    """/why mounted its lines as markup: a symbol with [/] ended the window."""

    def test_why_and_chats_show_brackets_as_written(
        self, tmp_path, monkeypatch
    ) -> None:
        from ish.adapters.chat_store import ChatFolder
        from ish.application.answer import Reason
        from ish.interfaces import chat_log

        monkeypatch.setattr(chat_log, "_spawn", lambda work: work())
        draft = Chunk(
            Path("docs/[draft].md"), "", "section", "markdown", "Reset [/] notes", 1, 3
        )

        class Bracketed(Session):
            def ask(self, question: str, **kw: Any) -> Answer:
                answer = super().ask(question, **kw)
                return replace(answer, reasons=(Reason(draft, 0.8, "doc", "haiku"),))

        store = ChatFolder(tmp_path)
        session = Bracketed(draft)
        session.chat_store = lambda: store
        session.titled = "Reset [bold]notes[/]"

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await typed(app, pilot, "/why")
                await typed(app, pilot, "/chats")
                shown = "\n".join(lines(app, ".question"))
                assert "[1] docs/[draft].md:1-3  doc  Reset [/] notes" in shown
                assert "Reset [bold]notes[/]" in shown
                assert app.is_running

        run(body)

    def test_a_typed_question_shows_as_written(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why [/] is it [bold]so[/]", 1)
                assert "why [/] is it [bold]so[/]" in lines(app, ".question")
                assert app.is_running

        run(body)

    def test_a_kept_question_shows_as_written(self, tmp_path) -> None:
        from ish.adapters.chat_store import ChatFolder
        from ish.application.ports.chat_store import StoredChat, StoredTurn

        store = ChatFolder(tmp_path, clock=lambda: 2.0)
        kept = StoredChat(
            "abc",
            "/tree",
            1.0,
            2.0,
            (StoredTurn("why [/] is it [bold]so[/]", "It is.", "It is."),),
        )
        store.save(kept)
        session = Session()
        session.chat_store = lambda: store

        async def body() -> None:
            app = ChatApp(session, resumed=kept)
            async with app.run_test() as pilot:
                await pilot.pause()
                assert "why [/] is it [bold]so[/]" in lines(app, ".question")
                assert app.is_running

        run(body)

    def test_a_backslash_of_a_filter_stays_one(self) -> None:
        """The escape of Textual showed C:\\docs\\ with its last backslash twice."""
        assert Content.from_markup(as_text("label:C:\\docs\\")).plain == (
            "label:C:\\docs\\"
        )
        assert Content.from_markup(as_text("docs/[ab] [/]")).plain == "docs/[ab] [/]"

    def test_a_filter_with_brackets_names_itself_as_written(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await typed(app, pilot, "/label docs[ab]")
                # Each holds markup that renders the text as it was typed.
                box = app.query_one("#filters-box", Collapsible)
                assert Content.from_markup(box.title).plain == (
                    "Filters: label:docs[ab]"
                )
                border = app.query_one("#ask-box").border_subtitle
                assert Content.from_markup(str(border)).plain == (
                    "label:docs[ab] · ↵ send"
                )
                said = [n.message for n in app._notifications]
                assert "Filters: label:docs[ab]" in said
                assert app.is_running

        run(body)


class TestAFencedBlockShowsItsLines:
    """The chat showed the code of a reply as one line of a paragraph."""

    CODE = "```python\ndef f(a):\n    x = [2]\n\n    return a[2]\n```"

    def _session(self, *, stream: bool) -> Session:
        code = self.CODE

        class Fenced(Session):
            def ask(self, question: str, **kw: Any) -> Answer:
                answer = super().ask(question, **kw)
                part = AnswerPart(f"Call it so:\n\n{code}", (self.chunk,))
                blocks: tuple[AnswerBlock, ...] = ()
                if stream:
                    blocks = (AnswerBlock("prose", parts=(part,)),)
                    kw["on_block"](blocks[0])
                return replace(answer, parts=(part,), blocks=blocks)

        return Fenced()

    @pytest.mark.parametrize("stream", [False, True])
    def test_the_reply_shows_the_code_as_a_block(self, stream: bool) -> None:
        from textual.widgets._markdown import MarkdownFence

        async def body() -> None:
            app = ChatApp(self._session(stream=stream), brief=False)
            async with app.run_test() as pilot:
                await ask(app, pilot, "how?", 1)
                (reply,) = replies(app)
                assert f"{self.CODE}\n[1]" in reply
                assert "searched again" not in reply
                (fence,) = app.query(MarkdownFence)
                assert fence.code == "def f(a):\n    x = [2]\n\n    return a[2]"
                # The brackets of the code stay out of each paragraph, so
                # none of them is marked as a citation.
                shown = [p.content.plain for p in app.query(CitedParagraph)]
                assert shown == ["Call it so:", "[1]"]

        run(body)

    def test_a_cited_step_and_gap_that_end_in_code_close_it(self) -> None:
        from textual.widgets._markdown import MarkdownFence

        code = "```python\nx = [2]\n```"

        class Laid(Session):
            def ask(self, question: str, **kw: Any) -> Answer:
                answer = super().ask(question, **kw)
                step = AnswerPart(f"Set:\n{code}", (self.chunk,))
                gap = AnswerPart(f"Unset:\n{code}", (self.chunk,))
                blocks = (
                    AnswerBlock("steps", parts=(step,)),
                    AnswerBlock("gaps", parts=(gap,)),
                )
                return replace(answer, parts=(step, gap), blocks=blocks)

        async def body() -> None:
            app = ChatApp(Laid(), brief=False)
            async with app.run_test() as pilot:
                await ask(app, pilot, "how?", 1)
                fences = list(app.query(MarkdownFence))
                assert [fence.code for fence in fences] == ["x = [2]", "x = [2]"]
                shown = [p.content.plain for p in app.query(CitedParagraph)]
                assert shown == ["Set:", "[1]", "Not in the documents", "Unset:", "[1]"]

        run(body)


class TestASourceOfAKeptChatIsReadAgain:
    """A reopened chat listed no source, so none of its sources could show.

    A kept chat keeps the path and the lines of each source it cited,
    and no text. The window lists them under each kept question, and
    shows the lines that the session reads again.
    """

    @staticmethod
    def _kept() -> Any:
        from ish.application.ports.chat_store import (
            StoredChat,
            StoredSource,
            StoredTurn,
        )

        turn = StoredTurn(
            "why?",
            "It resets [1].",
            "It resets.",
            (StoredSource("/tree/docs/boot.md", 1, 3, "Boot > Watchdog"),),
        )
        return StoredChat("abc", "/tree", 100.0, 200.0, (turn,))

    def _shown(self, session: Session, check: Any) -> None:
        async def body() -> None:
            app = ChatApp(session, resumed=self._kept())
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                assert listed(app)[-1] == "[1] Watchdog /tree/docs/boot.md:1-3 doc"
                check(await kept_read(app, pilot))

        run(body)

    def test_the_lines_read_again_show_with_a_line_that_says_so(self) -> None:
        from ish.interfaces.conversation import READ_AGAIN

        session = Session()
        session.rereads[Path("/tree/docs/boot.md")] = Reread(
            "# Watchdog\n\nIt resets the board.\n", changed=50.0, language="markdown"
        )

        def check(preview: Static) -> None:
            assert preview.border_subtitle == READ_AGAIN
            assert str(preview.border_title).endswith("boot.md:1-3 · markdown")
            shown = preview.content
            assert isinstance(shown, Source)
            assert shown.plain(40)[2].rstrip().endswith("It resets the board.")

        self._shown(session, check)

    def test_a_file_that_changed_after_the_chat_began_is_marked(self) -> None:
        from ish.interfaces.conversation import MAY_HAVE_CHANGED

        session = Session()
        session.rereads[Path("/tree/docs/boot.md")] = Reread(
            "# Watchdog\n", changed=150.0
        )

        def check(preview: Static) -> None:
            assert preview.border_subtitle == MAY_HAVE_CHANGED

        self._shown(session, check)

    def test_a_file_that_is_gone_says_so(self) -> None:
        from ish.interfaces.conversation import NOT_READ_AGAIN

        def check(preview: Static) -> None:
            assert preview.border_subtitle == NOT_READ_AGAIN
            shown = preview.content
            assert isinstance(shown, Source)
            assert (
                shown.plain(60)[0].rstrip().endswith("boot.md is gone from the tree.")
            )
            # A message in place of the source gets no mark.
            assert shown.marked == range(0)
            assert shown.lit_lines() == []

        self._shown(Session(), check)

    def test_a_new_chat_forgets_the_kept_sources(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), resumed=self._kept())
            async with app.run_test() as pilot:
                await pilot.pause()
                assert app._kept
                app.action_new_chat()
                assert not app._kept

        run(body)


async def kept_read(app: ChatApp, pilot) -> Static:
    """Wait until the preview shows a source of a kept chat read again."""
    from ish.interfaces.conversation import READING_AGAIN

    preview = app.query_one("#preview", Static)
    for _ in range(100):
        await pilot.pause(0.02)
        if preview.border_subtitle not in (None, READING_AGAIN):
            break
    return preview


class TestAKeptSourceIsReadOffTheLoopOnce:
    """The preview read a kept source on the loop of the window at each mark.

    For a server, that was one request a key, and the window waited.
    """

    KEPT = TestASourceOfAKeptChatIsReadAgain._kept()

    @staticmethod
    def _counted(session: Session, again: Reread | Exception) -> list[str]:
        """Make *session* reread as *again*, and return the thread of each read."""
        threads: list[str] = []

        def reread(chunk: Chunk) -> Reread:
            threads.append(threading.current_thread().name)
            if isinstance(again, Exception):
                raise again
            return again

        session.reread = reread  # type: ignore[method-assign]
        return threads

    def test_the_read_runs_on_the_thread_of_the_lists_and_once(self) -> None:
        session = Session()
        threads = self._counted(session, Reread("# Watchdog\n", changed=50.0))

        async def body() -> None:
            app = ChatApp(session, resumed=self.KEPT)
            async with app.run_test(size=(120, 40)) as pilot:
                await kept_read(app, pilot)
                assert threads == ["ish-chat-filters"]
                app.redraw_preview()
                await pilot.pause()
                assert threads == ["ish-chat-filters"]

        run(body)

    def test_a_read_that_fails_says_why(self) -> None:
        session = Session()
        self._counted(session, RuntimeError("the store is gone"))

        async def body() -> None:
            app = ChatApp(session, resumed=self.KEPT)
            async with app.run_test(size=(120, 40)) as pilot:
                preview = await kept_read(app, pilot)
                shown = preview.content
                assert isinstance(shown, Source)
                assert "Cannot read the source: the store is gone" in shown.plain(80)[0]

        run(body)

    def test_marking_the_source_whose_read_failed_reads_it_again(self) -> None:
        """A failed read stayed stored, so no mark read the source again."""
        from types import SimpleNamespace

        session = Session()
        answers = [
            Reread(None, "The server did not answer: x", down=True),
            Reread("# Watchdog\n", changed=50.0),
        ]
        reads: list[int] = []

        def reread(chunk: Chunk) -> Reread:
            reads.append(1)
            return answers[min(len(reads), 2) - 1]

        session.reread = reread  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(session, resumed=self.KEPT)
            async with app.run_test(size=(120, 40)) as pilot:
                await kept_read(app, pilot)
                (chunk,) = app._kept
                assert app._kept[chunk] is not None and app._kept[chunk].retry
                # A redraw of the preview alone starts no read.
                app.redraw_preview()
                await pilot.pause()
                assert len(reads) == 1
                # Marking the source again reads it again.
                app.on_option_list_option_highlighted(
                    SimpleNamespace(option_index=app._sources.index(chunk))  # type: ignore[arg-type]
                )
                await _until(lambda: len(reads) == 2 and app._kept[chunk] is not None)
                assert app._kept[chunk].read  # type: ignore[union-attr]

        run(body)

    def test_a_read_after_a_new_chat_is_dropped(self) -> None:
        session = Session()
        self._counted(session, Reread("# Watchdog\n"))

        async def body() -> None:
            app = ChatApp(session, resumed=self.KEPT)
            async with app.run_test(size=(120, 40)) as pilot:
                await kept_read(app, pilot)
                (chunk,) = app._kept
                app.action_new_chat()
                await app._read_kept(chunk)
                assert app._kept == {}

        run(body)

    def test_ctrl_o_opens_no_source_whose_lines_did_not_read(self) -> None:
        """A path outside the tree must never reach the editor."""
        from ish.interfaces.conversation import READING_AGAIN

        notices: list[str] = []
        session = Session()
        self._counted(session, Reread(None, "/etc/passwd is outside the tree."))

        async def body() -> None:
            app = ChatApp(session, resumed=self.KEPT)
            app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
            async with app.run_test(size=(120, 40)) as pilot:
                await kept_read(app, pilot)
                await open_marked(app)
                (chunk,) = app._kept
                app._kept[chunk] = None
                await open_marked(app)

        run(body)
        assert "/etc/passwd is outside the tree." in notices
        assert READING_AGAIN in notices


class TestCtrlOOpensTheLinesOfAKeptSourceReadAgain:
    """ctrl+o on a source of a kept chat of a server said that it sent no text.

    A kept chat keeps no text. The preview showed the lines read again,
    and ctrl+o asked for the text the chat kept, which is none.
    """

    KEPT = TestASourceOfAKeptChatIsReadAgain._kept()

    READ = Reread("# Watchdog\nIt resets.\n")

    def _opened(self, session: Session, again: Reread = READ) -> list[list[str]]:
        """Open the source of the kept chat with ctrl+o, and return the commands.

        The session reads the source again as *again*.
        """
        editor = Editor()
        session.reread = lambda chunk: again  # type: ignore[method-assign]

        async def body() -> None:
            app = ChatApp(
                session,
                resumed=self.KEPT,
                environ={"VISUAL": "vi"},
                run=editor,
                leave=nullcontext,
            )
            async with app.run_test(size=(120, 40)) as pilot:
                await kept_read(app, pilot)
                await open_marked(app)

        run(body)
        return editor.calls

    def test_a_source_of_a_server_opens_a_copy_of_its_lines(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        ((vi, line, file),) = self._opened(Session(remote=True))
        assert (vi, line) == ("vi", "+1")
        assert Path(file).read_text() == "# Watchdog\nIt resets.\n"

    def test_a_source_of_a_tree_here_opens_its_file(self) -> None:
        assert self._opened(Session()) == [["vi", "+1", "/tree/docs/boot.md"]]

    def test_the_path_that_read_is_the_path_that_opens(self) -> None:
        """ctrl+o opened the path that the kept chat wrote, not the one read.

        For ``lnk/../boot.md``, with ``lnk`` a link out of the tree, the
        session reads ``boot.md`` of the tree, and the system opens the
        file beside the target of the link.
        """
        again = Reread("# Watchdog\n", path=Path("/tree/boot.md"))
        assert self._opened(Session(), again) == [["vi", "+1", "/tree/boot.md"]]


class TestAReadInProgressIsNotStartedAgain:
    """A mark during a read started another, one request of a server a key."""

    KEPT = TestASourceOfAKeptChatIsReadAgain._kept()

    @staticmethod
    def _held(session: Session) -> tuple[threading.Event, list[Chunk]]:
        """Make each reread of *session* wait for the event, and count them."""
        go = threading.Event()
        read: list[Chunk] = []

        def reread(chunk: Chunk) -> Reread:
            read.append(chunk)
            go.wait(5)
            return Reread("# Watchdog\n", changed=50.0)

        session.reread = reread  # type: ignore[method-assign]
        return go, read

    def test_two_marks_during_a_read_make_one_read(self) -> None:
        session = Session()
        go, read = self._held(session)

        async def body() -> None:
            app = ChatApp(session, resumed=self.KEPT)
            async with app.run_test(size=(120, 40)) as pilot:
                for _ in range(100):
                    if read:
                        break
                    await pilot.pause(0.02)
                app.redraw_preview()
                app.redraw_preview()
                go.set()
                await kept_read(app, pilot)
                assert len(read) == 1

        run(body)

    def test_a_read_for_a_chat_that_is_gone_keeps_nothing(self) -> None:
        session = Session()
        go, read = self._held(session)

        async def body() -> None:
            app = ChatApp(session, resumed=self.KEPT)
            async with app.run_test(size=(120, 40)) as pilot:
                for _ in range(100):
                    if read:
                        break
                    await pilot.pause(0.02)
                (chunk,) = app._kept
                app.action_new_chat()
                await app.go_on(self.KEPT)
                go.set()
                await kept_read(app, pilot)
                # The first read was for the chat before, and kept nothing.
                # The chat open now read the source again, once.
                assert len(read) == 2
                assert app._reading == set()
                assert app._kept[chunk] is not None


def slashed(app: ChatApp) -> list[str]:
    """Return what each line of the list of the commands shows."""
    listed = app.query_one("#slash", OptionList)
    if not listed.has_class("shown"):
        return []
    return [s.label for s in app._slash]


class Relabeled(Session):
    """A session whose labels change, and that counts each list of them."""

    def __init__(self) -> None:
        super().__init__()
        self.labels = ["hwe"]
        self.listed = 0

    def listing(self, kind: str) -> list[dict]:
        if kind != "labels":
            return super().listing(kind)
        self.listed += 1
        return [{"name": name, "chunks": 1} for name in self.labels]


class TestTheListOfTheCommands:
    """A / at the start of the question lists the commands, over the field."""

    @pytest.mark.parametrize(
        "theme", ["ish-paper", "ish-ink", "ansi-dark", "ansi-light"]
    )
    def test_each_part_of_the_marked_command_reads(self, theme: str) -> None:
        """Issue #361: the accent of a command faded into the highlight."""

        async def body() -> None:
            app = ChatApp(Session(), theme=theme)
            async with app.run_test() as pilot:
                await pilot.press("slash")
                found = app.query_one("#slash", OptionList)
                assert found.highlighted == 0
                assert unreadable(found, 0) == []
                command = dict(drawn_parts(found, 0))["/more"]
                cursor = found.get_component_rich_style(
                    "option-list--option-highlighted"
                )
                accent = found.get_component_rich_style("result-list--bar")
                if theme.startswith("ansi"):
                    assert command.color == cursor.color
                else:
                    assert command.color == accent.color

        run(body)

    def test_a_part_keeps_its_color_where_the_foreground_reads_less(self) -> None:
        """Under solarized-dark the highlight pairs two colors below 4.5:1.

        What a command does reads better on the highlight in its own
        color than in the foreground of the highlight, so it keeps its
        color. The command reads less well in the accent, so it takes
        the foreground.
        """

        async def body() -> None:
            app = ChatApp(Session(), theme="solarized-dark")
            async with app.run_test() as pilot:
                await pilot.press("slash")
                found = app.query_one("#slash", OptionList)
                assert unreadable(found, 0) == []
                parts = drawn_parts(found, 0)
                cursor = found.get_component_rich_style(
                    "option-list--option-highlighted"
                )
                assert cursor.color is not None
                assert cursor.bgcolor is not None
                behind = cursor.bgcolor.get_truecolor().hex
                theirs = contrast(cursor.color.get_truecolor().hex, behind)
                assert theirs < READABLE
                command = dict(parts)["/more"]
                assert command.color == cursor.color
                [does] = [style for text, style in parts if text.startswith("the ")]
                assert does.color is not None
                assert does.color != cursor.color
                own = contrast(does.color.get_truecolor().hex, behind)
                assert theirs < own < READABLE

        run(body)

    def test_a_slash_lists_the_commands_and_typing_narrows_them(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await pilot.press("slash")
                assert slashed(app)[:3] == ["/more", "/retry", "/edit"]
                assert app.query_one("#slash", OptionList).highlighted == 0
                await pilot.press("u", "n")
                assert slashed(app) == ["/under PATH", "/unpin"]
                await pilot.press("down")
                assert app.query_one("#slash", OptionList).highlighted == 1
                await pilot.press("down")
                assert app.query_one("#slash", OptionList).highlighted == 1
                await pilot.press("up", "up")
                assert app.query_one("#slash", OptionList).highlighted == 0

        run(body)

    def test_tab_takes_a_command_and_its_values_follow(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.press("slash", "t", "y")
                await pilot.press("tab")
                field = app.query_one("#question", QuestionField)
                assert field.value == "/type "
                assert field.has_focus
                for _ in range(100):
                    if slashed(app):
                        break
                    await pilot.pause(0.02)
                assert slashed(app) == ["code", "doc"]
                assert app.query_one("#slash", OptionList).highlighted is None
                await pilot.press("tab")
                assert field.value == "/type code"
                # A whole value lists nothing, so Enter sends the command.
                assert slashed(app) == []
                await pilot.press("enter")
                await pilot.pause()
                assert app.conversation.chat.filters.type == ("code",)

        run(body)

    def test_the_labels_that_came_later_follow_label(self) -> None:
        """The chat stays open while another process refreshes a source."""

        async def body() -> None:
            session = Relabeled()
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await app.workers.wait_for_complete()
                session.labels.append("clutch")
                field = app.query_one("#question", QuestionField)
                for line in ("/label ", "/label c"):
                    field.value = line
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                assert slashed(app) == ["clutch"]
                # One question for one command, whatever number of keys it has.
                assert session.listed == 2

        run(body)

    def test_the_filters_that_open_again_hold_the_labels_that_came_later(self) -> None:
        async def body() -> None:
            session = Relabeled()
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await app.workers.wait_for_complete()
                session.labels.append("clutch")
                app.action_filters()
                await app.workers.wait_for_complete()
                await pilot.pause()
                listed = app.query_one("#labels", SelectionList)
                shown = [
                    listed.get_option_at_index(i).value
                    for i in range(listed.option_count)
                ]
                assert shown == ["hwe", "clutch"]
                app.action_filters()
                assert session.listed == 2

        run(body)

    def test_the_filters_drop_a_label_that_the_tree_no_longer_has(self) -> None:
        """A label stays while it is ticked, or when only the command line gave it."""

        async def body() -> None:
            session = Relabeled()
            session.labels = ["hwe", "draft", "old"]
            app = ChatApp(session, narrowing={"label": ("specs",)})
            async with app.run_test() as pilot:
                listed = app.query_one("#labels", SelectionList)

                async def reopened() -> list[str]:
                    box = app.query_one("#filters-box", Collapsible)
                    for _ in range(1 if box.collapsed else 2):
                        app.action_filters()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    return [
                        listed.get_option_at_index(i).value
                        for i in range(listed.option_count)
                    ]

                assert await reopened() == ["specs", "hwe", "draft", "old"]
                listed.deselect("specs")
                listed.select("old")
                session.labels = ["hwe"]
                assert await reopened() == ["specs", "hwe", "old"]
                assert listed.selected == ["old"]
                listed.deselect("old")
                assert await reopened() == ["specs", "hwe"]

        run(body)

    def test_enter_on_a_part_of_a_name_finishes_it_and_runs_nothing(self) -> None:
        """/ then Enter ran /more, and a command can cost a model call."""

        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                field = app.query_one("#question", QuestionField)
                await pilot.press("slash", "enter")
                assert field.value == "/more"
                field.value = ""
                await pilot.press("slash", "r", "e", "t", "enter")
                assert field.value == "/retry"
                await pilot.pause()
                assert len(app.session.asked) == 1
                # The whole name is written now, so Enter runs it.
                await pilot.press("enter")
                for _ in range(100):
                    if len(app.session.asked) == 2:
                        break
                    await pilot.pause(0.02)
                assert [q for q, _ in app.session.asked] == ["why?", "why?"]
                assert field.value == ""
                assert slashed(app) == []

        run(body)

    def test_enter_runs_a_command_the_arrows_chose(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("slash", "r", "down", "up", "enter")
                for _ in range(100):
                    if len(app.session.asked) == 2:
                        break
                    await pilot.pause(0.02)
                assert [q for q, _ in app.session.asked] == ["why?", "why?"]

        run(body)

    def test_the_models_follow_model(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await pilot.press("slash", "m", "o", "d", "tab")
                for _ in range(100):
                    if slashed(app):
                        break
                    await pilot.pause(0.02)
                assert slashed(app) == ["sonnet", "haiku"]

        run(body)

    def test_models_that_cannot_be_named_say_why(self) -> None:
        notices: list[str] = []
        session = Session()
        session.no_model = True

        async def body() -> None:
            app = ChatApp(session)
            app.notify = lambda message, **_kw: notices.append(message)  # type: ignore[method-assign]
            async with app.run_test() as pilot:
                await pilot.press("slash", "m", "o", "d", "tab")
                for _ in range(100):
                    if notices:
                        break
                    await pilot.pause(0.02)
                assert slashed(app) == []

        run(body)
        assert any("Cannot name the models" in n for n in notices)

    def test_esc_closes_the_list_and_stays_in_the_field(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await pilot.press("slash", "r")
                await pilot.press("escape")
                assert slashed(app) == []
                field = app.query_one("#question", QuestionField)
                assert field.value == "/r"
                assert field.has_focus
                await pilot.press("e")
                assert slashed(app) == ["/retry", "/resume N"]

        run(body)

    def test_vim_esc_closes_the_list_and_keeps_the_insert_mode(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), environ={})
            app.modes.use("vim")
            async with app.run_test() as pilot:
                await pilot.press("slash", "r")
                assert slashed(app) == ["/retry", "/resume N"]
                await pilot.press("escape")
                assert slashed(app) == []
                assert not app.modes.normal
                # A second Esc goes to the normal mode, which shows no list.
                await pilot.press("escape")
                assert app.modes.normal
                # Esc leaves the cursor on the last letter, so ``a`` types after it.
                await pilot.press("a")
                assert not app.modes.normal
                await pilot.press("e")
                assert slashed(app) == ["/retry", "/resume N"]
                await pilot.press("escape")
                await pilot.press("escape")
                assert app.modes.normal
                assert slashed(app) == []

        run(body)

    def test_with_no_list_the_keys_do_what_they_did(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("up", "down")
                assert app.query_one("#question", QuestionField).value == ""
                await pilot.press("tab")
                # Tab moves the focus to the sources, as before.
                assert not app.query_one("#question", QuestionField).has_focus

        run(body)


def chats_rows(app: ChatApp) -> list[str]:
    """Return each row of the list of kept chats that ctrl+l shows."""
    listed = app.screen.query_one("#kept-chats", OptionList)
    return [
        " ".join(listed.get_option_at_index(i).prompt.plain.split()[4:])
        for i in range(listed.option_count)
    ]


def kept_store(tmp_path, session: Session, *names: str):
    """Keep a chat of one turn for each of *names*, the last one newest."""
    import time

    from ish.adapters.chat_store import ChatFolder
    from ish.application.ports.chat_store import StoredChat, StoredTurn

    store = ChatFolder(tmp_path)
    now = time.time()
    for number, name in enumerate(names):
        turn = StoredTurn(name, f"About {name}.", f"About {name}.")
        # In the past, so an unpin, which counts as an update now, is newer.
        store.save(StoredChat(name, "/tree", now - 100, now - 100 + number, (turn,)))
    session.chat_store = lambda: store
    return store


class TestTheListOfKeptChats:
    """ctrl+l lists the kept chats, to open, pin, or delete one."""

    def test_p_pins_a_chat_first_and_p_again_unpins_it(self, tmp_path) -> None:
        from ish.interfaces.tui.screens import ChatsScreen

        session = Session()
        store = kept_store(tmp_path, session, "boot", "reset")

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.press("ctrl+l")
                await pilot.pause()
                assert isinstance(app.screen, ChatsScreen)
                assert chats_rows(app) == ["reset", "boot"]
                assert "↑↓ move" in str(app.screen.query_one(Vertical).border_subtitle)
                await pilot.press("down", "p")
                await pilot.pause()
                assert chats_rows(app) == ["pinned boot", "reset"]
                assert store.load("boot").pinned
                assert app.screen.marked().id == "boot"
                await pilot.press("p")
                await pilot.pause()
                # An unpin counts as an update, so boot lists first now.
                assert chats_rows(app) == ["boot", "reset"]
                assert not store.load("boot").pinned
                await pilot.press("k", "j", "escape")
                await pilot.pause()
                assert not isinstance(app.screen, ChatsScreen)

        run(body)

    def test_d_asks_and_only_y_deletes(self, tmp_path) -> None:
        from ish.interfaces.tui.screens import ChatsScreen, ConfirmScreen

        session = Session()
        store = kept_store(tmp_path, session, "boot", "reset", "clock")

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.press("ctrl+l")
                await pilot.pause()
                await pilot.press("down", "d")
                await pilot.pause()
                assert isinstance(app.screen, ConfirmScreen)
                said = str(app.screen.query_one("#question-text", Static).content)
                assert "reset" in said and "You cannot undo it." in said
                await pilot.press("n")
                await pilot.pause()
                assert isinstance(app.screen, ChatsScreen)
                assert store.load("reset") is not None
                await pilot.press("d", "y")
                await pilot.pause()
                assert store.load("reset") is None
                assert chats_rows(app) == ["clock", "boot"]
                # The chat below the deleted one is marked.
                assert app.screen.marked().id == "boot"
                # The last row goes, and the one above it is marked.
                await pilot.press("d", "y")
                await pilot.pause()
                assert app.screen.marked().id == "clock"
                await pilot.press("d", "y")
                await pilot.pause()
                # No chat is left, so the list closes.
                assert not isinstance(app.screen, (ChatsScreen, ConfirmScreen))
                assert store.chats() == []

        run(body)

    def test_enter_opens_a_chat_and_a_delete_of_the_open_chat_clears_it(
        self, tmp_path
    ) -> None:
        session = Session()
        store = kept_store(tmp_path, session, "boot", "reset")

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.press("ctrl+l")
                await pilot.pause()
                await pilot.press("enter")
                await pilot.pause()
                assert app.conversation.chat.id == "reset"
                assert replies(app) == ["About reset."]
                # Enter on the open chat keeps it as it is.
                await pilot.press("ctrl+l")
                await pilot.pause()
                await pilot.press("enter")
                await pilot.pause()
                assert replies(app) == ["About reset."]
                await pilot.press("ctrl+l")
                await pilot.pause()
                await pilot.press("d", "y")
                await pilot.pause()
                assert store.load("reset") is None
                assert app.conversation.chat.id != "reset"
                assert replies(app) == []
                await pilot.press("escape")
                await ask(app, pilot, "why?", 1)
                ids = {c.id for c in store.chats()}
                assert "reset" not in ids and len(ids) == 2

        run(body)

    def test_a_reply_that_runs_keeps_its_chat_and_a_failure_says_why(
        self, tmp_path
    ) -> None:
        from ish.interfaces.tui.screens import ChatsScreen

        session = Session()
        store = kept_store(tmp_path, session, "boot", "reset")
        said: list[str] = []

        async def body() -> None:
            app = ChatApp(session)
            app.notify = lambda message, **_kw: said.append(message)  # type: ignore[method-assign]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.press("ctrl+l")
                await pilot.pause()
                await pilot.press("enter")
                await pilot.pause()
                app.answering = True
                app.conversation._replying = True
                await pilot.press("ctrl+l")
                await pilot.pause()
                screen = app.screen
                assert isinstance(screen, ChatsScreen)
                screen.notify = lambda message, **_kw: said.append(message)  # type: ignore[method-assign]
                await pilot.press("d", "y")
                await pilot.pause()
                assert store.load("reset") is not None
                assert said[-1] == DELETE_WHILE_REPLYING
                # Another chat opens only once the reply ends.
                await pilot.press("down", "enter")
                await pilot.pause()
                assert app.conversation.chat.id == "reset"
                assert said[-1] == "Wait for the reply to finish."
                app.answering = False
                app.conversation._replying = False
                await pilot.press("ctrl+l")
                await pilot.pause()
                screen = app.screen
                screen.notify = lambda message, **_kw: said.append(message)  # type: ignore[method-assign]

                def broken(_chat):
                    raise OSError("disk full")

                screen._pin = broken
                await pilot.press("p")
                await pilot.pause()
                assert said[-1] == "disk full"

        run(body)

    def test_the_keys_of_the_list_are_named_under_each_keymap(self) -> None:
        from ish.interfaces.tui.chat import (
            CHAT_KEYS,
            CHAT_STANDARD_KEYS,
            CHAT_VIM_KEYS,
        )
        from ish.interfaces.vocabulary import HelpGroup

        keys = dict(CHAT_KEYS[HelpGroup.CHATS])
        assert "pin" in keys["ctrl+l then p"]
        assert "y confirms" in keys["ctrl+l then d"]
        assert "ctrl+l then up, down" in dict(CHAT_STANDARD_KEYS[HelpGroup.CHATS])
        assert "ctrl+l then j, k" in dict(CHAT_VIM_KEYS[HelpGroup.CHATS])

    def test_the_vim_keymap_names_j_and_k_on_the_list(self, tmp_path) -> None:
        session = Session()
        session.settings = Settings(tui_keymap="vim")
        kept_store(tmp_path, session, "boot")

        async def body() -> str:
            app = ChatApp(session)
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.press("ctrl+l")
                await pilot.pause()
                return str(app.screen.query_one(Vertical).border_subtitle)

        assert "j/k move" in asyncio.run(body())


class Refreshing:
    """Stand in for the refresh behind the chat.

    The test gives each step and the end of the refresh on a thread, as
    the real refresh does, through ``call``.
    """

    def __init__(self) -> None:
        self.given: dict[str, Any] = {}
        self.stopped = False

    def start(self, **given: Any) -> None:
        self.given = given

    def stop(self) -> None:
        self.stopped = True

    async def call(self, name: str, *arguments: Any) -> None:
        await asyncio.to_thread(self.given[name], *arguments)


class TestTheChatStartsBeforeTheRefresh:
    """The chat opens on what the index holds, and refreshes behind it.

    ``ish chat`` refreshed the index before it showed the window. After an
    upgrade that read every file again, a person waited minutes for the
    question field.
    """

    def test_the_field_takes_a_question_while_the_refresh_runs(self) -> None:
        from ish.application.freshness import REFRESHING

        session = Session()
        refresh = Refreshing()

        async def body() -> None:
            app = ChatApp(session, refresher=refresh)  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                assert refresh.given["name"] == "ish-refresh"
                await refresh.call("on_step", Progress(EMBED, done=0, total=867))
                await pilot.pause()
                assert "Embedding 867 chunks (0 reused)…" in status_of(app)
                # The session reads what is stored while a refresh runs,
                # and its reach says so.
                session.reached = Reach(stale=True)
                await ask(app, pilot, "what resets the board?", 1)
                (reply,) = replies(app)
                assert reply.endswith(f"> {REFRESHING}")
                assert app.query_one("#question", QuestionField).has_focus

        run(body)

    def test_the_end_of_a_refresh_that_embedded_says_so(self) -> None:
        refresh = Refreshing()

        async def body() -> None:
            app = ChatApp(Session(), refresher=refresh)  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await refresh.call("on_step", Progress(EMBED, done=8, total=16))
                await refresh.call("on_ready", Reach())
                await pilot.pause()
                assert "Embed" not in status_of(app)
                said = [n.message for n in app._notifications]
                assert said == ["The index is up to date."]

        run(body)

    def test_the_status_line_names_the_state_of_the_index(self) -> None:
        refresh = Refreshing()

        async def body() -> list[str]:
            app = ChatApp(Session(), refresher=refresh)  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                seen = [status_of(app)]
                await refresh.call("on_ready", Reach())
                await pilot.pause()
                seen.append(status_of(app))
                await refresh.call("on_ready", Reach(left="A newer ish."))
                await pilot.pause()
                assert "left as it is" in status_of(app)
                assert [n.message for n in app._notifications][-1:] == ["A newer ish."]
                await refresh.call("on_ready", Reach(missing="Run ish index."))
                await pilot.pause()
                seen.append(status_of(app))
                await refresh.call("on_error", RuntimeError("disk full"))
                await pilot.pause()
                seen.append(status_of(app))
                return seen

        before, current, none, failed = asyncio.run(body())
        assert "up to date" not in before
        assert "up to date  ·  this machine" in current
        assert "no index  ·  this machine" in none
        assert "index failed  ·  this machine" in failed

    def test_a_refresh_with_nothing_to_do_ends_with_no_word(self) -> None:
        refresh = Refreshing()

        async def body() -> None:
            app = ChatApp(Session(), refresher=refresh)  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await refresh.call("on_step", Progress(DISCOVER))
                await pilot.pause()
                assert "Looking for source files…" in status_of(app)
                await refresh.call("on_ready", Reach())
                await pilot.pause()
                assert "Looking" not in status_of(app)
                assert [n.message for n in app._notifications] == []

        run(body)

    def test_a_failed_refresh_says_why(self) -> None:
        refresh = Refreshing()

        async def body() -> None:
            app = ChatApp(Session(), refresher=refresh)  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await refresh.call("on_step", Progress(DISCOVER))
                await refresh.call("on_error", RuntimeError("disk full"))
                await pilot.pause()
                assert "Looking" not in status_of(app)
                said = [n.message for n in app._notifications]
                assert said == ["The refresh of the index failed: disk full"]

        run(body)

    def test_a_model_that_fails_to_load_says_so_apart(self) -> None:
        refresh = Refreshing()

        async def body() -> None:
            app = ChatApp(Session(), refresher=refresh)  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await refresh.call("on_ready", Reach())
                await refresh.call("on_model_error", RuntimeError("no daemon"))
                await pilot.pause()
                said = [n.message for n in app._notifications]
                assert said == ["Could not load the model: no daemon"]

        run(body)

    def test_the_end_of_the_window_stops_the_refresh(self) -> None:
        refresh = Refreshing()

        async def body() -> None:
            app = ChatApp(Session(), refresher=refresh)  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)):
                assert not refresh.stopped

        run(body)
        assert refresh.stopped

    def test_a_step_after_the_window_closed_shows_nowhere(self) -> None:
        app = ChatApp(Session())
        app._refresh_step(Progress(DISCOVER))
        assert app._refreshing is None

    def test_a_chat_with_no_refresher_starts_none(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(120, 30)):
                assert "…" not in status_of(app)

        run(body)


class TestControlCharacters:
    """Textual draws a character as it is, so the chat takes them out first."""

    HOSTILE = "a\x1b[2J\x9bb"

    def test_a_reply_its_search_and_its_sources(self) -> None:
        source = replace(
            WATCHDOG, symbol=self.HOSTILE, path=Path(f"docs/{self.HOSTILE}.md")
        )
        session = Session(source)
        session.titled = self.HOSTILE
        session.place = f"/srv/{self.HOSTILE}"
        session.query_for = lambda question, history, stop=None: self.HOSTILE

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, f"why {self.HOSTILE}?", 1)
                await ask(app, pilot, "and how?", 2)
                shown = [*lines(app, ".question"), *lines(app, ".usage")]
                assert "why a[2Jb?" in shown
                assert "Searched for: a[2Jb" in shown
                shown += [*replies(app), *listed(app), status_of(app)]
                assert not [text for text in shown if plain(text) != text]
                assert "a[2Jb docs/a[2Jb.md:1-3" in " ".join(listed(app))
                app.notify(self.HOSTILE, title=self.HOSTILE)
                await pilot.pause()
                (notice,) = app._notifications
                assert (notice.message, notice.title) == ("a[2Jb", "a[2Jb")

        run(body)

    def test_a_reply_that_fails(self) -> None:
        async def body() -> None:
            session = Session()
            session.failure = RuntimeError(f"The server said {self.HOSTILE}")
            app = ChatApp(session)
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                assert "The server said a[2Jb" in replies(app)[0]

        run(body)

    def test_the_filters_and_the_kept_chats(self, tmp_path) -> None:
        session = Session()
        session.listing = lambda kind: [{"name": self.HOSTILE, "chunks": 1}]
        store = kept_store(tmp_path, session, "boot")
        store.save(replace(store.chats()[0], title=self.HOSTILE))

        async def body() -> None:
            app = ChatApp(session)
            async with app.run_test(size=(140, 40)) as pilot:
                ticks = app.query_one("#types", SelectionList)
                await _until(lambda: ticks.option_count)
                option = ticks.get_option_at_index(0)
                assert option.prompt.plain == "a[2Jb"
                assert option.value == self.HOSTILE
                await pilot.press("ctrl+l")
                await pilot.pause()
                (row,) = chats_rows(app)
                assert "a[2Jb" in row and row.isprintable()
                await pilot.press("escape")

        run(body)

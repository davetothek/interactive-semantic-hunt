"""Test the chat of ``ish chat`` on a terminal, through Textual's pilot.

A fake session answers each question from one chunk, so no model runs.
"""

import asyncio
import subprocess
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

from textual.widgets import Collapsible, Input, Markdown, OptionList, Static

from ish.application.answer import (
    SEARCHING,
    Answer,
    AnswerBlock,
    AnswerPart,
    AnswerStep,
)
from ish.application.files import Files
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange
from ish.interfaces.tui.chat import ChatApp
from ish.settings import Settings

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """Answer each question from one chunk, and record what was asked."""

    def __init__(self, chunk: Chunk = WATCHDOG) -> None:
        self.chunk = chunk
        self.settings = Settings()
        self.files = Files()
        self.asked: list[tuple[str, bool]] = []
        self.failure: BaseException | None = None
        self.no_model = False
        self.texts: dict[Chunk, str] = {}
        self.stream = False

    def prepare(self, brief: bool = False) -> None:
        if self.no_model:
            raise LanguageModelError("No language model is set.")

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        self.asked.append((question, brief))
        if kw.get("on_step"):
            kw["on_step"](AnswerStep(SEARCHING))
        if self.failure is not None:
            failure, self.failure = self.failure, None
            raise failure
        part = AnswerPart("The watchdog resets the board.", (self.chunk,))
        blocks: tuple[AnswerBlock, ...] = ()
        if self.stream and not brief:
            blocks = (AnswerBlock("prose", parts=(part,)),)
            kw["on_block"](blocks[0])
        return Answer(parts=(part,), covered=True, sources=(self.chunk,), blocks=blocks)

    def query_for(self, question: str, history: str) -> str:
        return f"the watchdog: {question}"

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def text_of(self, chunk: Chunk) -> str | None:
        return self.texts.get(chunk)


def run(body) -> None:
    """Run one async body. The suite has no asyncio plugin."""
    asyncio.run(body())


async def ask(app: ChatApp, pilot, line: str, replies: int) -> None:
    """Type *line*, and wait until the chat shows *replies* replies."""
    field = app.query_one("#question", Input)
    field.value = line
    await pilot.press("enter")
    for _ in range(200):
        shown = [m.source for m in app.query(Markdown)]
        if len(shown) >= replies and not shown[-1].startswith("*"):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"no reply to {line!r}: {shown}")


def replies(app: ChatApp) -> list[str]:
    return [m.source for m in app.query(Markdown)]


def lines(app: ChatApp, selector: str) -> list[str]:
    return [str(s.content) for s in app.query(selector).results(Static)]


def listed(app: ChatApp) -> list[str]:
    sources = app.query_one("#sources", OptionList)
    return [
        str(sources.get_option_at_index(i).prompt) for i in range(sources.option_count)
    ]


class TestReplies:
    def test_a_reply_shows_and_its_sources_are_listed_apart(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                await ask(app, pilot, "what resets the board?", 1)
                (reply,) = replies(app)
                assert "The watchdog resets the board. [1]" in reply
                assert "boot.md" not in reply
                assert listed(app) == ["what resets the board?", "[1] docs/boot.md:1-3"]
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
        session = Session()
        session.failure = RuntimeError("refused your login. Run: ish remote login")

        async def body() -> None:
            app = ChatApp(session, remote=True)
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
                app.query_one("#question", Input).value = "/later"
                await pilot.press("enter")
                app.query_one("#question", Input).value = "  "
                await pilot.press("enter")
                app.query_one("#question", Input).value = "/new"
                await pilot.press("enter")
                await pilot.pause()
                assert replies(app) == []
                assert listed(app) == []
                assert app.conversation.chat.last is None

        run(body)

    def test_quit_ends_the_chat(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                app.query_one("#question", Input).value = "/quit"
                await pilot.press("enter")
                await pilot.pause()
            assert app.return_code == 0

        run(body)


class TestSources:
    async def marked(self, app: ChatApp, pilot) -> None:
        await ask(app, pilot, "why?", 1)
        app.query_one("#sources", OptionList).highlighted = 1
        await pilot.pause()

    def test_a_marked_source_shows_its_lines_below_the_list(self, tmp_path) -> None:
        page = tmp_path / "boot.md"
        page.write_text("# Watchdog\n\nIt resets the board.\n")
        chunk = replace(WATCHDOG, path=page)

        async def body() -> None:
            app = ChatApp(Session(chunk))
            async with app.run_test() as pilot:
                await self.marked(app, pilot)
                title = app.query_one("#source-title", Static).content
                assert str(title).endswith("boot.md:1-3")
                assert "resets the board" in app.text_of(chunk)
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
        session = Session()
        session.texts[WATCHDOG] = "sent by the server"
        bare = replace(WATCHDOG, symbol="Other")

        async def body() -> None:
            app = ChatApp(session, remote=True)
            async with app.run_test() as pilot:
                await self.marked(app, pilot)
                assert app.text_of(WATCHDOG) == "sent by the server"
                assert app.text_of(bare) == "The server sent no text of this chunk."

        run(body)

    def test_the_list_folds_away(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test():
                box = app.query_one("#sources-box", Collapsible)
                app.action_toggle_sources()
                assert box.collapsed
                app.action_toggle_sources()
                assert not box.collapsed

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


class Editor:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[list[str]] = []

    def __call__(self, words, **_kw) -> subprocess.CompletedProcess:
        if self.error is not None:
            raise self.error
        self.calls.append(words)
        return subprocess.CompletedProcess(words, 0)


class TestOpen:
    def test_a_source_opens_at_its_line_in_the_editor(self) -> None:
        editor = Editor()

        async def body() -> None:
            app = ChatApp(
                Session(), environ={"EDITOR": "nvim -R"}, run=editor, leave=nullcontext
            )
            async with app.run_test() as pilot:
                app.action_open_source()
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                app.action_open_source()
                assert editor.calls == [["nvim", "-R", "+1", "docs/boot.md"]]

        run(body)

    def test_a_source_of_a_server_opens_from_a_copy(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        editor = Editor()
        session = Session()
        session.texts[WATCHDOG] = "sent by the server"

        async def body() -> None:
            app = ChatApp(
                session,
                remote=True,
                environ={"VISUAL": "vi"},
                run=editor,
                leave=nullcontext,
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                app.action_open_source()
                (words,) = editor.calls
                assert words[:2] == ["vi", "+1"]
                assert Path(words[2]).read_text() == "sent by the server"

        run(body)

    def test_no_editor_and_an_editor_that_cannot_start_say_so(self) -> None:
        async def body() -> None:
            app = ChatApp(Session(), environ={})
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                app.action_open_source()
            broken = Editor(OSError("no such program"))
            app = ChatApp(
                Session(), environ={"EDITOR": "hx"}, run=broken, leave=nullcontext
            )
            async with app.run_test() as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources", OptionList).highlighted = 1
                app.action_open_source()

        run(body)


def test_the_conversation_reads_the_session(monkeypatch) -> None:
    """The line mode and the window run one Conversation of the same session."""
    seen: list[Any] = []
    monkeypatch.setattr(ChatApp, "run", lambda self: seen.append(self.session))
    from ish.interfaces.cli import chat

    session = Session()
    assert chat.in_a_window(session, brief=True, remote=True) == 0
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
            app.action_open_source()
        assert editor.calls == []

    run(body)


def test_the_conversation_answers_with_no_window() -> None:
    from ish.interfaces.conversation import Conversation

    conversation = Conversation(Session(), brief=True)
    answered = conversation.reply("why?")
    assert answered.cited == [WATCHDOG]
    assert "resets the board" in answered.text

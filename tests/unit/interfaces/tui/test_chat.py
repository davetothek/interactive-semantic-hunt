"""Test the chat of ``ish chat`` on a terminal, through Textual's pilot.

A fake session answers each question from one chunk, so no model runs.
"""

import asyncio
import json
import subprocess
import threading
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual.containers import VerticalScroll
from textual.widgets import (
    Collapsible,
    Input,
    Markdown,
    OptionList,
    SelectionList,
    Static,
)

from ish.application.answer import (
    SEARCHING,
    Answer,
    AnswerBlock,
    AnswerPart,
    AnswerStep,
)
from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange
from ish.interfaces.copies import NO_TEXT
from ish.interfaces.editor import EditorError
from ish.interfaces.python.api import Ish, Reach
from ish.interfaces.python.remote import RemoteIsh
from ish.interfaces.tui.chat import ChatApp
from ish.settings import Settings, user_config_path

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """Answer each question from one chunk, and record what was asked."""

    def __init__(self, chunk: Chunk = WATCHDOG, *, remote: bool = False) -> None:
        self.chunk = chunk
        # A session of a server shows and opens the text it sent.
        self.remote = remote
        self.settings = Settings()
        self.files = Files()
        self.asked: list[tuple[str, bool]] = []
        self.failure: BaseException | None = None
        self.no_model = False
        self.texts: dict[Chunk, str] = {}
        self.stream = False
        self.narrowed: list[dict] = []
        # The model each question asked for, empty for the default.
        self.models_used: list[str] = []
        self.listing_fails = False

    def prepare(self, brief: bool = False) -> None:
        if self.no_model:
            raise LanguageModelError("No language model is set.")

    def models(self) -> tuple[str, ...]:
        if self.no_model:
            raise LanguageModelError("No language model is set.")
        return ("sonnet", "haiku")

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        self.asked.append((question, brief))
        self.models_used.append(reading.model if reading else "")
        self.narrowed.append(
            {k: v for k, v in kw.items() if k in ("type", "label", "lang", "under")}
        )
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

    # No test keeps a chat unless it gives a store.
    place = "/tree"

    def chat_store(self):
        return None

    def reach(self) -> Reach:
        return getattr(self, "reached", Reach())

    def query_for(self, question: str, history: str) -> str:
        return f"the watchdog: {question}"

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def text_of(self, chunk: Chunk) -> str | None:
        return self.texts.get(chunk)

    def entries(self, kind: str) -> list[dict]:
        return self.listing(kind, stored=True)

    # Show and open a source as the real session of each place does.
    _sent = RemoteIsh._sent

    def preview(self, chunk: Chunk, sent: str | None = None) -> str:
        return (RemoteIsh if self.remote else Ish).preview(self, chunk, sent)  # type: ignore[arg-type]

    def opening(self, chunk: Chunk, sent: str | None = None):
        return (RemoteIsh if self.remote else Ish).opening(self, chunk, sent)  # type: ignore[arg-type]

    def listing(self, kind: str, stored: bool = False) -> list[dict]:
        if self.listing_fails:
            raise RuntimeError("no index")
        names = {"types": ["code", "doc"], "labels": ["hwe", "sys"]}[kind]
        return [{"name": name, "chunks": 1} for name in names]


class Server(Session):
    """A server lists its types and labels as the JSON of its list tool."""

    def __init__(self, chunk: Chunk = WATCHDOG) -> None:
        super().__init__(chunk, remote=True)

    def entries(self, kind: str) -> list[dict]:
        return json.loads(self.listing(kind))["entries"]

    def listing(self, kind: str, stored: bool = False) -> str:  # type: ignore[override]
        names = {"types": ["spec"], "labels": ["specs"]}[kind]
        entries = [{"name": name, "chunks": 3} for name in names]
        return json.dumps({"kind": kind, "entries": entries})


def run(body) -> None:
    """Run one async body. The suite has no asyncio plugin."""
    asyncio.run(body())


async def ask(app: ChatApp, pilot, line: str, replies: int) -> None:
    """Type *line*, and wait until the chat shows *replies* replies."""
    field = app.query_one("#question", Input)
    for _ in range(200):
        if not app.answering:
            break
        await asyncio.sleep(0.02)
    field.value = line
    await pilot.press("enter")
    for _ in range(200):
        shown = [m.source for m in app.query(Markdown)]
        if len(shown) >= replies and not shown[-1].startswith("*"):
            if not app.answering:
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

    @pytest.mark.parametrize("typed", ["/quit", ":q"])
    def test_quit_ends_the_chat(self, typed: str) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                app.query_one("#question", Input).value = typed
                await pilot.press("enter")
                await pilot.pause()
            assert app.return_code == 0

        run(body)


async def typed(app: ChatApp, pilot, line: str) -> None:
    """Send *line*, a command that writes no reply, and let the window settle."""
    app.query_one("#question", Input).value = line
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
                    "[1] docs/boot.md:1-3",
                    "why?",
                    "[1] docs/boot.md:1-3",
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
                assert listed(app) == ["why?", "[1] docs/boot.md:1-3"]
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
                assert app.query_one("#question", Input).value == "secnd"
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
                field = app.query_one("#question", Input)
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
                field = app.query_one("#question", Input)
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
                assert app.query_one("#question", Input).value == ""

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
                await typed(app, pilot, "/under (")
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

    def test_a_marked_source_shows_its_lines_below_the_list(self, tmp_path) -> None:
        page = tmp_path / "boot.md"
        page.write_text("# Watchdog\n\nIt resets the board.\n")
        chunk = replace(WATCHDOG, path=page)

        async def body() -> None:
            app = ChatApp(Session(chunk))
            async with app.run_test() as pilot:
                await self.marked(app, pilot)
                title = app.query_one("#source-title", Static).content
                assert str(title).endswith("boot.md:1-3 · markdown")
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

    def test_the_editor_setting_comes_before_the_shell(self) -> None:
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
                app.action_open_source()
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
            app.action_open_source()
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

    def test_the_chat_follows_the_end_unless_the_person_scrolled_up(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(80, 16)) as pilot:
                for n in range(4):
                    await ask(app, pilot, f"question {n}?", n + 1)
                await pilot.pause()
                messages = app.query_one("#messages", VerticalScroll)
                assert messages.max_scroll_y > 0
                assert messages.scroll_y == messages.max_scroll_y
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
                assert app.side_percent == 39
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
                title = str(app.query_one("#source-title", Static).content)
                assert title == "spec/wdt.adoc:1-3 · asciidoc"
                preview = app.query_one("#preview", Static).content
                assert preview.lexer.name == "Markdown"

        run(body)


class TestDrag:
    def test_dragging_the_dividers_resizes_the_panes(self) -> None:
        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test(size=(100, 40)) as pilot:
                side = app.query_one("#side-divider")
                # Each divider draws a line as long as itself.
                assert str(side.render()) == "\n".join("│" * side.size.height)
                assert side.size.height > 1
                along = app.query_one("#list-divider")
                assert str(along.render()) == "─" * along.size.width
                await pilot.mouse_down(side)
                await pilot.hover(side, offset=(-20, 0))
                await pilot.mouse_up(side)
                assert app.side_percent > 34
                listed = app.query_one("#list-divider")
                before = app.list_lines
                await pilot.mouse_down(listed)
                await pilot.hover(listed, offset=(0, 6))
                await pilot.mouse_up(listed)
                assert app.list_lines != before
                # A move with no button down changes nothing.
                held = app.side_percent
                await pilot.hover(side, offset=(-5, 0))
                assert app.side_percent == held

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
                app.action_open_source()
            assert opened == [(["xdg-open", str(deck.path)], deck.path)]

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
                app.action_open_source()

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
                app.action_open_source()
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
                app.action_open_source()
            assert editor.calls == []
            assert notices == [NO_TEXT]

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
                field = app.query_one("#question", Input)
                field.value = "why?"
                await pilot.press("enter")
                await pilot.pause()
                assert app.answering
                # The app handles a resize and a key while the answer gathers.
                await pilot.resize_terminal(80, 24)
                await pilot.press("alt+right")
                assert app.side_percent == 39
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
        from textual.widgets.input import Selection

        async def body() -> None:
            app = ChatApp(Session())
            async with app.run_test() as pilot:
                field = app.query_one("#question", Input)
                field.value = "watchdog"
                field.selection = Selection(0, 5)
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
                app.query_one("#question", Input).value = "why?"
                await pilot.press("enter")
                app.query_one("#question", Input).value = "/quit"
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
                app.query_one("#question", Input).value = "/chats"
                await pilot.press("enter")
                await pilot.pause()
                assert any(
                    "1 question  why?" in line for line in lines(app, ".question")
                )
                app.query_one("#question", Input).value = "/resume 1"
                await pilot.press("enter")
                await pilot.pause()
                assert len(replies(app)) == 1
                assert app.conversation.chat is not None
                assert app.conversation.chat.id == store.chats()[0].id
                app.query_one("#question", Input).value = "/resume 7"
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
                assert replies(app) == [kept.turns[0].answer]
                assert "why?" in lines(app, ".question")
                assert session.asked == []
                app.query_one("#question", Input).value = "/more"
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
                app.query_one("#question", Input).value = "/chats"
                await pilot.press("enter")
                await pilot.pause()
                assert "No chat of this tree is kept." in lines(app, ".question")

        run(body)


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
                app.query_one("#question", Input).value = "why?"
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
        from ish.application.index import no_index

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
        from ish.application.index import no_index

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

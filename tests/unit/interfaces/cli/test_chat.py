"""Test the loop of `ish chat`: the questions, the commands, and the failures."""

import logging
import os
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from ish.adapters.chat_store import ChatFolder
from ish.adapters.parser import PARSERS, documents
from ish.application.about import About, doc_from
from ish.application.answer import SEARCHING, Answer, AnswerPart, AnswerStep, Reason
from ish.application.files import Files
from ish.application.overview import Contents
from ish.application.ports.language_model import LanguageModelError
from ish.application.progress import DISCOVER, EMBED, Progress
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.cli.chat import HELP, PROMPT, converse, edited
from ish.interfaces.conversation import EDIT_CANCELLED, NO_PIN, copy_text
from ish.interfaces.copies import NO_TEXT, Opening, opening
from ish.interfaces.places import (
    NO_SERVER,
    ONE_PLACE,
    Carried,
    Known,
    Opened,
    Place,
    Places,
    Switch,
    in_turn,
)
from ish.interfaces.plain import plain
from ish.interfaces.python.api import Ish, Reach
from ish.settings import EditorOfTheLine, Settings
from tests.aged import Case, arrange, each_text, old_tree

__all__ = ["old_tree"]

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """A session that answers each question from one chunk, and records it."""

    def __init__(self, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.asked: list[tuple[str, bool, object]] = []
        # The filters each question asked with.
        self.narrowed: list[dict] = []
        self.prepared: list[bool] = []
        self.no_model = False
        self.queried: list[tuple[str, str]] = []
        self.query_failure: Exception | None = None
        self.settings = Settings()
        self.files = Files()
        # The text of each chunk the session holds, as a server sent it.
        self.texts: dict[Chunk, str] = {}

    def prepare(self, brief: bool = False) -> None:
        if self.no_model:
            raise LanguageModelError(
                "No language model is set. Set language_model to answer questions."
            )
        self.prepared.append(brief)

    def models(self) -> tuple[str, ...]:
        if getattr(self, "models_fail", False):
            raise LanguageModelError("No language model is set.")
        return ("sonnet", "haiku")

    def ask(
        self, question, *, on_step=None, brief=False, reading=None, on_block=None, **kw
    ) -> Answer:
        self.asked.append((question, brief, reading))
        self.narrowed.append(kw)
        if on_step:
            on_step(AnswerStep(SEARCHING))
        if self.failure is not None:
            failure, self.failure = self.failure, None
            raise failure
        return Answer(
            parts=(AnswerPart("The watchdog resets the board.", (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG,),
        )

    # No test keeps a chat unless it gives a store.
    place = "/tree"

    def chat_store(self):
        return None

    def reach(self) -> Reach:
        return getattr(self, "reached", Reach())

    def title(self, turn: object) -> str:
        return getattr(self, "titled", "")

    def query_for(self, question: str, history: str, stop=None) -> str:
        self.queried.append((question, history))
        if self.query_failure is not None:
            raise self.query_failure
        return f"the watchdog: {question}"

    def link(self, chunk: Chunk) -> str:
        return "https://docs.example.invalid/tree/docs/boot.md#L1-3"

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def text_of(self, chunk: Chunk) -> str | None:
        return self.texts.get(chunk)

    # A session of a server opens a copy of the text. A tree here opens its file.
    remote = True

    def opening(self, chunk: Chunk, sent: str | None = None) -> Opening:
        found = documents(PARSERS)
        return opening(
            chunk, remote=self.remote, documents=found, text=self.text_of(chunk)
        )


def _lines(*typed: str | BaseException):
    """Return a reader that gives *typed* in turn, then ends the input."""
    left = list(typed)
    prompts: list[str] = []

    def read(prompt: str) -> str:
        prompts.append(prompt)
        if not left:
            raise EOFError
        item = left.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    read.prompts = prompts
    return read


def _chat(session: Session, *typed, brief: bool = True) -> int:
    steps: list[object] = []
    return converse(
        session,
        brief=brief,
        report=lambda ticker, step: steps.append(step),
        read_line=_lines(*typed),
    )


URL = "https://docs.example.invalid/tree/docs/boot.md#L1-3"
BRIEF = f"The watchdog resets the board. [1]\n\n1. [docs/boot.md:1-3]({URL})\n\n"


class TestQuestions:
    def test_a_question_gets_a_brief_cited_reply(self, capsys) -> None:
        session = Session()
        assert _chat(session, "what does the watchdog do") == 0
        assert capsys.readouterr().out == BRIEF + "\n"
        assert session.asked[0][:2] == ("what does the watchdog do", True)
        assert session.prepared == [True]

    def test_full_mode_replies_with_the_full_answer(self, capsys) -> None:
        session = Session()
        assert _chat(session, "why", brief=False) == 0
        out = capsys.readouterr().out
        assert out.startswith("# why\n")
        assert "## Sources" in out
        assert session.prepared == [False]

    def test_an_empty_line_asks_nothing(self, capsys) -> None:
        session = Session()
        assert _chat(session, "", "   ") == 0
        assert session.asked == []

    def test_the_prompt_names_ish(self) -> None:
        read = _lines()
        converse(Session(), brief=True, report=lambda t, s: None, read_line=read)
        assert read.prompts == [PROMPT]


class TestCommands:
    def test_more_writes_the_full_answer_of_the_last_question(self, capsys) -> None:
        session = Session()
        assert _chat(session, "why", "/more") == 0
        out = capsys.readouterr().out
        assert out.startswith(BRIEF)
        assert "# why\n" in out
        question, brief, reading = session.asked[1]
        assert (question, brief) == ("why", False)
        assert reading.only == (WATCHDOG,)

    def test_more_before_an_answer_says_so(self, capsys) -> None:
        session = Session()
        assert _chat(session, "/more") == 0
        assert "There is no answer yet" in capsys.readouterr().err
        assert session.asked == []

    def test_sources_lists_what_the_last_answer_read(self, capsys) -> None:
        assert _chat(Session(), "why", "/sources") == 0
        assert capsys.readouterr().out.endswith(
            "1. docs/boot.md:1-3  section  Watchdog\n\n"
        )

    def test_sources_before_an_answer_says_so(self, capsys) -> None:
        assert _chat(Session(), "/sources") == 0
        assert "There is no answer yet" in capsys.readouterr().err

    def test_sources_of_an_answer_that_read_nothing(self, capsys, monkeypatch) -> None:
        session = Session()
        monkeypatch.setattr(
            session,
            "ask",
            lambda *a, **k: Answer(parts=(), covered=False, sources=()),
        )
        assert _chat(session, "why", "/sources") == 0
        assert "The last answer read no chunk." in capsys.readouterr().err

    def test_copy_sends_the_last_answer_to_the_terminal(self, monkeypatch) -> None:
        from ish.interfaces.cli import chat

        copied: list[tuple[str, str]] = []
        monkeypatch.setattr(
            chat, "copy_answer", lambda settings, text: copied.append((settings, text))
        )
        session = Session()
        assert _chat(session, "why?", "/copy", "/quit") == 0
        [(settings, text)] = copied
        assert settings is session.settings
        assert text.startswith("# why?\n\n")

    def test_copy_before_an_answer_says_so(self, capsys, monkeypatch) -> None:
        from ish.interfaces.cli import chat

        monkeypatch.setattr(chat, "copy_answer", None)
        _chat(Session(), "/copy", "/quit")
        assert (
            "There is no answer yet. Ask a question first." in capsys.readouterr().err
        )

    def test_new_forgets_the_chat(self, capsys) -> None:
        session = Session()
        assert _chat(session, "first", "/new", "second") == 0
        assert "The chat starts again." in capsys.readouterr().err
        assert session.asked[1][0] == "second"

    def test_help_names_the_commands(self, capsys) -> None:
        assert _chat(Session(), "/help") == 0
        # The newline after the help is the one the end of the input writes.
        assert capsys.readouterr().out == HELP + "\n"

    def test_quit_ends_the_chat(self) -> None:
        session = Session()
        assert _chat(session, "/quit", "never asked") == 0
        assert session.asked == []

    def test_an_unknown_command_names_help(self, capsys) -> None:
        session = Session()
        assert _chat(session, "/what now") == 0
        assert "/what is no command of the chat. /help names them." in (
            capsys.readouterr().err
        )
        assert session.asked == []


class TestSteering:
    """/retry, /edit, /model, /type, /label, and /under steer the next question."""

    @staticmethod
    def _converse(session: Session, *typed, **given) -> list[str]:
        read = _lines(*typed)
        converse(
            session,
            brief=True,
            report=lambda ticker, step: None,
            read_line=read,
            terminal=given.pop("terminal", False),
            **given,
        )
        return read.prompts

    def test_retry_asks_the_last_question_again_in_its_place(self, capsys) -> None:
        session = Session()
        assert _chat(session, "why", "/retry") == 0
        assert [asked[0] for asked in session.asked] == ["why", "why"]
        # A new search, with no history of the turn it replaces.
        assert session.asked[1][2].queries == ("why",)
        assert capsys.readouterr().out == BRIEF + BRIEF + "\n"

    def test_retry_after_a_failed_answer_asks_that_question(self, capsys) -> None:
        """/retry asked the question before the failed one again, and lost it."""
        session = Session()
        answer = session.ask
        calls = [0]

        def ask(question, **kw):
            calls[0] += 1
            if calls[0] == 2:
                raise LanguageModelError("The model is down.")
            return answer(question, **kw)

        session.ask = ask
        self._converse(session, "first question", "second question", "/retry")
        asked = [text.rsplit("Question: ", 1)[-1] for text, _b, _r in session.asked]
        assert asked == ["first question", "second question"]
        assert capsys.readouterr().out.count("The watchdog resets the board.") == 2

    def test_retry_before_an_answer_says_so(self, capsys) -> None:
        session = Session()
        assert _chat(session, "/retry") == 0
        assert "There is no answer yet" in capsys.readouterr().err
        assert session.asked == []

    def test_edit_shows_the_question_and_answers_the_new_one(self, capsys) -> None:
        session = Session()
        prompts = self._converse(session, "what does the watchdog doo", "/edit", "why")
        assert prompts[-2] == "edit> "
        assert "Change the question: what does the watchdog doo" in (
            capsys.readouterr().err
        )
        assert [asked[0] for asked in session.asked] == [
            "what does the watchdog doo",
            "why",
        ]
        assert session.asked[1][2].queries == ("why",)

    @pytest.mark.parametrize("ending", ["", EOFError(), KeyboardInterrupt()])
    def test_an_empty_edit_cancels_and_the_turn_stays(self, ending, capsys) -> None:
        session = Session()
        self._converse(session, "why", "/edit", ending)
        assert EDIT_CANCELLED in capsys.readouterr().err
        assert len(session.asked) == 1

    def test_edit_before_an_answer_says_so(self, capsys) -> None:
        session = Session()
        self._converse(session, "/edit")
        assert "There is no answer yet" in capsys.readouterr().err

    @staticmethod
    def _edit_on(monkeypatch, *, stdout_tty: bool, backend: str = "") -> tuple:
        """Run /edit with a stand-in for readline, and return what it saw."""
        import sys
        import types

        hooks: list[object] = []
        inserted: list[str] = []
        fake = types.ModuleType("readline")
        if backend:
            fake.backend = backend
        fake.set_startup_hook = lambda hook=None: hooks.append(hook)
        fake.insert_text = inserted.append
        fake.set_completer = lambda f: None
        fake.set_completer_delims = lambda d: None
        fake.parse_and_bind = lambda s: None
        monkeypatch.setitem(sys.modules, "readline", fake)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout_tty)
        typed = iter(["why", "/edit", "why not"])

        def read(prompt: str) -> str:
            if prompt == "edit> " and hooks:
                hooks[-1]()
            return next(typed)

        session = Session()
        converse(
            session,
            brief=True,
            report=lambda ticker, step: None,
            read_line=lambda prompt: _or_end(read, prompt),
            terminal=True,
        )
        assert session.asked[1][0] == "why not"
        return hooks, inserted

    def test_edit_on_a_terminal_starts_the_line_with_the_question(
        self, monkeypatch, capsys
    ) -> None:
        hooks, inserted = self._edit_on(monkeypatch, stdout_tty=True)
        assert inserted == ["why"]
        # The hook goes once the line is read.
        assert hooks[-1] is None
        assert "Change the question: why\n" in capsys.readouterr().err

    def test_edit_shows_the_question_when_stdout_is_no_terminal(
        self, monkeypatch, capsys
    ) -> None:
        """Input from a terminal and output to a file showed no question at all.

        readline put the text in a line that the person could not see.
        """
        hooks, inserted = self._edit_on(monkeypatch, stdout_tty=False)
        assert (hooks, inserted) == ([], [])
        assert "Change the question: why\n" in capsys.readouterr().err

    def test_edit_on_libedit_shows_the_question_and_fills_no_line(
        self, monkeypatch, capsys
    ) -> None:
        hooks, inserted = self._edit_on(
            monkeypatch, stdout_tty=True, backend="editline"
        )
        assert (hooks, inserted) == ([], [])
        assert "Change the question: why\n" in capsys.readouterr().err

    def test_model_names_the_choices_and_chooses_one(self, capsys) -> None:
        session = Session()
        self._converse(session, "/model", "/model haiku", "why", "/model opus")
        err = capsys.readouterr().err
        assert "Model: sonnet. Choices: sonnet, haiku.\n" in err
        assert "Model: haiku. Choices: sonnet, haiku.\n" in err
        assert "opus is no model of this chat. Choose one of: sonnet, haiku.\n" in err
        assert session.asked[0][2].model == "haiku"

    def test_model_with_no_model_to_name_says_so(self, capsys) -> None:
        session = Session()
        session.models_fail = True
        self._converse(session, "/model", "why")
        assert "No language model is set.\n" in capsys.readouterr().err
        assert len(session.asked) == 1

    def test_a_filter_narrows_the_next_questions_and_the_prompt_shows_it(
        self, capsys
    ) -> None:
        session = Session()
        prompts = self._converse(
            session,
            "/type doc",
            "/label hwe",
            "why",
            "/type",
            "/label",
            "/under src/*",
            "and?",
        )
        assert prompts == [
            "ish> ",
            "ish type:doc> ",
            "ish type:doc label:hwe> ",
            "ish type:doc label:hwe> ",
            "ish label:hwe> ",
            "ish> ",
            "ish> ",
            "ish> ",
        ]
        assert session.narrowed == [{"type": ("doc",), "label": ("hwe",)}, {}]
        err = capsys.readouterr().err
        assert "Filters: type:doc label:hwe\n" in err
        assert "Filters: none\n" in err
        assert "takes a directory path" in err

    def test_a_filter_of_the_line_is_a_filter_of_the_chat(self) -> None:
        session = Session()
        prompts = self._converse(
            session,
            "why",
            "/under",
            "and?",
            narrowing={"lang": ("cpp",), "under": "src/"},
        )
        assert prompts[0] == "ish under:src/> "
        assert session.narrowed == [
            {"lang": ("cpp",), "under": "src/"},
            {"lang": ("cpp",)},
        ]

    def test_a_kept_chat_goes_on_with_the_model_and_the_filters(
        self, tmp_path, capsys
    ) -> None:
        session = TestKeptChats.kept(tmp_path)
        _kept_answer(session)
        self._converse(
            session, "/model haiku", "/type doc", "/chats", "/resume 1", "and?"
        )
        assert session.asked[-1][2].model == "haiku"
        assert session.narrowed[-1] == {"type": ("doc",)}

    def test_each_turn_shows_what_it_took_in_grey(self, capsys) -> None:
        from ish.interfaces.cli.terminal import grey

        self._converse(Session(), "why", color=True)
        assert grey("0.0 s · read 1 chunk") in capsys.readouterr().err

    def test_timing_shows_the_table_under_each_turn(self, capsys) -> None:
        session = Session()
        session.settings = Settings(timing=True)
        self._converse(session, "why")
        assert "total  0.0 s" in capsys.readouterr().err

    def test_a_footer_on_a_terminal_fits_its_width(self, capsys, monkeypatch) -> None:
        import shutil
        import sys

        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        monkeypatch.setattr(
            shutil, "get_terminal_size", lambda: os.terminal_size((80, 24))
        )
        self._converse(Session(), "why")
        assert "0.0 s · read 1 chunk  --timing for the table\n" in (
            capsys.readouterr().err
        )


def _or_end(read, prompt: str) -> str:
    """Return what *read* gives, and end the input when it has no more."""
    try:
        return read(prompt)
    except StopIteration:
        raise EOFError from None


class TestFailures:
    def test_no_language_model_stops_before_any_question(self, caplog) -> None:
        session = Session()
        session.no_model = True
        assert _chat(session, "why") == 1
        assert "Set language_model" in caplog.text
        assert session.asked == []

    def test_a_failed_reply_says_why_and_the_chat_goes_on(self, capsys, caplog) -> None:
        session = Session(RuntimeError("Cannot reach the server."))
        with caplog.at_level(logging.ERROR):
            assert _chat(session, "first", "second") == 0
        assert "Cannot reach the server." in caplog.text
        assert capsys.readouterr().out == BRIEF + "\n"
        assert len(session.asked) == 2

    def test_ctrl_c_during_a_reply_stops_it_and_the_chat_goes_on(self, capsys) -> None:
        session = Session(KeyboardInterrupt())
        assert _chat(session, "first", "second") == 0
        captured = capsys.readouterr()
        assert "ish: stopped" in captured.err
        assert captured.out == BRIEF + "\n"

    def test_retry_asks_the_stopped_question_and_the_next_ctrl_c_ends(
        self, capsys
    ) -> None:
        session = Session(KeyboardInterrupt())
        assert _chat(session, "first", "/retry", KeyboardInterrupt()) == 130
        captured = capsys.readouterr()
        assert captured.err.count("ish: stopped") == 1
        assert captured.out.startswith(BRIEF)
        assert [question for question, *_ in session.asked] == ["first", "first"]

    def test_ctrl_d_at_the_prompt_ends_the_chat(self, capsys) -> None:
        assert _chat(Session(), EOFError()) == 0
        assert capsys.readouterr().out == "\n"

    def test_ctrl_c_at_the_prompt_ends_the_chat_with_130(self, capsys) -> None:
        assert _chat(Session(), KeyboardInterrupt()) == 130
        assert capsys.readouterr().out == "\n"


class TestCompletion:
    @pytest.mark.parametrize(
        ("text", "line", "found"),
        [
            ("/mo", "/mo", ["/more", "/model"]),
            ("/r", "/r", ["/retry", "/resume"]),
            (
                "/",
                "/",
                [
                    "/more",
                    "/retry",
                    "/edit",
                    "/model",
                    "/type",
                    "/label",
                    "/under",
                    "/pin",
                    "/unpin",
                    "/why",
                    "/about",
                    "/sources",
                    "/open",
                    "/copy",
                    "/new",
                    "/chats",
                    "/resume",
                    "/fork",
                    "/export",
                    "/tree",
                    "/server",
                    "/search",
                    "/help",
                    "/quit",
                ],
            ),
            ("/x", "/x", []),
            ("wat", "wat", []),
            ("/mo", "how /mo", []),
            ("1", "/open 1", []),
        ],
    )
    def test_tab_finishes_the_first_word_of_a_command(self, text, line, found) -> None:
        from ish.interfaces.cli.chat import complete

        choices = []
        for state in range(40):
            choice = complete(text, state, line)
            if choice is None:
                break
            choices.append(choice)
        assert choices == found

    def test_readline_is_set_up_with_no_history_file(self, monkeypatch) -> None:
        import sys
        import types

        from ish.interfaces.cli import chat

        calls: list[tuple] = []
        fake = types.ModuleType("readline")
        fake.set_completer = lambda f: calls.append(("completer", f("/mo", 0)))
        fake.set_completer_delims = lambda d: calls.append(("delims", d))
        fake.parse_and_bind = lambda s: calls.append(("bind", s))
        fake.get_line_buffer = lambda: "/mo"
        monkeypatch.setitem(sys.modules, "readline", fake)
        chat._use_readline()
        assert calls == [
            ("completer", "/more"),
            ("delims", " \t\n"),
            ("bind", "tab: complete"),
        ]

    @pytest.mark.parametrize(
        ("backend", "doc"),
        [("editline", ""), ("", "Importing this module enables libedit readline.")],
    )
    def test_tab_completes_on_a_python_built_on_libedit(
        self, backend, doc, monkeypatch
    ) -> None:
        """A Python that uv installs reads key bindings in the syntax of libedit.

        Bound as GNU readline binds it, Tab did nothing in the chat.
        """
        import sys
        import types

        from ish.interfaces.cli import chat

        bound: list[str] = []
        fake = types.ModuleType("readline", doc)
        if backend:
            fake.backend = backend
        fake.set_completer = lambda f: None
        fake.set_completer_delims = lambda d: None
        fake.parse_and_bind = bound.append
        fake.get_line_buffer = lambda: ""
        monkeypatch.setitem(sys.modules, "readline", fake)
        chat._use_readline()
        assert bound == ["bind ^I rl_complete"]

    def test_no_readline_reads_lines_as_before(self, monkeypatch) -> None:
        import sys

        from ish.interfaces.cli import chat

        monkeypatch.setitem(sys.modules, "readline", None)
        chat._use_readline()

    def test_a_terminal_sets_up_readline(self, monkeypatch) -> None:
        from ish.interfaces.cli import chat

        used: list[bool] = []
        monkeypatch.setattr(chat, "_use_readline", lambda: used.append(True))
        converse(
            Session(),
            brief=True,
            report=lambda t, s: None,
            read_line=_lines(),
            terminal=True,
        )
        assert used == [True]


class TestColor:
    def test_a_rendered_reply_greys_its_sources_and_links_them(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("TERM", "xterm-256color")
        converse(
            Session(),
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("why"),
            color=True,
            render=True,
            terminal=False,
        )
        out = capsys.readouterr().out
        body, sources = out.split("\n\n")[:2]
        assert body.startswith("The watchdog resets the board. ")
        assert "\x1b]8;id=" in body and URL in body
        assert "\x1b[90m" not in body
        assert "\x1b[90mdocs/boot.md:1-3\x1b[0m" in sources
        assert "](" not in out

    def test_a_rendered_reply_takes_the_theme_of_the_settings(
        self, monkeypatch, capsys
    ) -> None:
        drawn: list[str] = []

        def fake(text: str, **kwargs: object) -> str:
            drawn.append(str(kwargs["theme"]))
            return text

        monkeypatch.setattr("ish.interfaces.cli.chat.rendered", fake)
        session = Session()
        session.settings = Settings(render_theme="accent")
        converse(
            session,
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("why"),
            render=True,
            terminal=False,
        )
        assert drawn == ["accent"]

    def test_a_rendered_reply_with_no_color_keeps_the_layout(self, capsys) -> None:
        converse(
            Session(),
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("why"),
            render=True,
            terminal=False,
        )
        out = capsys.readouterr().out
        assert "\x1b" not in out
        assert out.startswith("The watchdog resets the board. [1]\n\n 1 ")
        assert URL in out

    def test_a_sent_question_turns_grey_where_it_was_typed(self, capsys) -> None:
        from ish.interfaces.cli.terminal import grey

        converse(
            Session(),
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("/help"),
            color=True,
            terminal=True,
        )
        assert capsys.readouterr().out.startswith(
            f"\x1b[1A\r\x1b[2K{grey('ish> /help')}\n"
        )

    def test_no_color_writes_plain_lines(self, capsys) -> None:
        converse(
            Session(), brief=True, report=lambda t, s: None, read_line=_lines("why")
        )
        assert "\x1b" not in capsys.readouterr().out

    def test_a_long_question_clears_each_row_it_took(self, monkeypatch, capsys) -> None:
        import os

        monkeypatch.setattr(
            "shutil.get_terminal_size", lambda: os.terminal_size((10, 24))
        )
        converse(
            Session(),
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("/help " + "x" * 10),
            color=True,
            terminal=True,
        )
        assert capsys.readouterr().out.startswith("\x1b[1A\r\x1b[2K" * 3)


class TestOpen:
    def _open(
        self, monkeypatch, *typed, link: str | None = None, here: bool = False
    ) -> list:
        session = Session()
        session.remote = not here
        if link is not None:
            monkeypatch.setattr(session, "link", lambda chunk: link)
        ran: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, *typed)
        return ran

    def test_a_source_of_this_machine_opens_in_the_editor(self, monkeypatch) -> None:
        monkeypatch.setenv("EDITOR", "nvim -R")
        monkeypatch.delenv("VISUAL", raising=False)
        ran = self._open(monkeypatch, "why", "/open 1", here=True)
        assert ran == [["nvim", "-R", "+1", "docs/boot.md"]]

    def test_visual_wins_over_editor(self, monkeypatch) -> None:
        monkeypatch.setenv("EDITOR", "vi")
        monkeypatch.setenv("VISUAL", "code -g")
        ran = self._open(monkeypatch, "why", "/open 1", here=True)
        assert ran == [["code", "-g", "+1", "docs/boot.md"]]

    def test_the_shell_wins_over_the_editor_setting(self, monkeypatch) -> None:
        """`/open` asks `editor.launch`, as `o N` after an answer does."""
        monkeypatch.setenv("VISUAL", "vi")
        session = Session()
        session.remote = False
        session.settings = Settings(editor="hx {file}:{line}")
        ran: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, "why", "/open 1")
        assert ran == [["vi", "+1", "docs/boot.md"]]

    def test_an_editor_of_the_line_wins_over_the_shell(self, monkeypatch) -> None:
        monkeypatch.setenv("VISUAL", "vi")
        session = Session()
        session.remote = False
        session.settings = Settings(editor=EditorOfTheLine("hx {file}:{line}"))
        ran: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, "why", "/open 1")
        assert ran == [["hx", "docs/boot.md:1"]]

    def test_a_source_of_a_server_shows_its_link(self, monkeypatch, capsys) -> None:
        monkeypatch.setenv("EDITOR", "vi")
        monkeypatch.delenv("VISUAL", raising=False)
        assert self._open(monkeypatch, "why", "/open 1") == []
        assert capsys.readouterr().out.endswith(
            "https://docs.example.invalid/tree/docs/boot.md#L1-3\n\n"
        )

    def test_a_source_with_no_text_says_why_before_its_link(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("EDITOR", "vi")
        monkeypatch.delenv("VISUAL", raising=False)
        assert self._open(monkeypatch, "why", "/open 1") == []
        shown = capsys.readouterr()
        assert NO_TEXT in shown.err
        assert shown.out.endswith(URL + "\n\n")

    def test_a_source_of_a_server_opens_its_text_in_the_editor(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setenv("EDITOR", "nvim -R")
        monkeypatch.delenv("VISUAL", raising=False)
        session = Session()
        session.texts[WATCHDOG] = "# Watchdog\n\nIt resets the board.\n"
        ran: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, "why", "/open 1")
        (argv,) = ran
        assert argv[:3] == ["nvim", "-R", "+1"]
        copy = Path(argv[3])
        assert copy.name.startswith("boot-1-3-")
        assert copy.suffix == ".md"
        assert copy.parent == tmp_path / "ish" / "open"
        assert copy.read_text() == "# Watchdog\n\nIt resets the board.\n"
        assert copy.stat().st_mode & 0o777 == 0o600
        assert copy.parent.stat().st_mode & 0o777 == 0o700

    def test_a_tree_here_with_a_base_url_opens_the_file_and_writes_no_copy(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setenv("EDITOR", "vi")
        monkeypatch.delenv("VISUAL", raising=False)
        session = Session()
        session.remote = False
        session.texts[WATCHDOG] = "# Watchdog\n"
        ran: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, "why", "/open 1")
        assert ran == [["vi", "+1", "docs/boot.md"]]
        assert not (tmp_path / "ish" / "open").exists()

    def test_a_file_of_its_own_program_opens_in_it(self, monkeypatch) -> None:
        from ish.interfaces import editor

        monkeypatch.setenv("EDITOR", "vi")
        monkeypatch.delenv("VISUAL", raising=False)
        session = Session()
        session.remote = False
        monkeypatch.setattr(
            session,
            "opening",
            lambda chunk: Opening(Path("deck.pptx"), own_program=True),
        )
        ran: list = []
        started: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        monkeypatch.setattr(
            editor, "start", lambda words, file, cwd=None: started.append(words)
        )
        _chat(session, "why", "/open 1")
        assert ran == []
        assert started == [editor.system_default(Path("deck.pptx"))]

    def test_a_source_of_a_server_with_no_editor_shows_its_link(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.delenv("EDITOR", raising=False)
        monkeypatch.delenv("VISUAL", raising=False)
        session = Session()
        session.texts[WATCHDOG] = "# Watchdog\n"
        ran: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, "why", "/open 1")
        assert ran == []
        assert capsys.readouterr().out.endswith(URL + "\n\n")

    def test_a_source_with_no_link_shows_its_place(self, monkeypatch, capsys) -> None:
        monkeypatch.setenv("EDITOR", "vi")
        assert self._open(monkeypatch, "why", "/open 1", link="") == []
        assert capsys.readouterr().out.endswith("docs/boot.md:1-3\n\n")

    def test_no_editor_shows_the_link(self, monkeypatch, capsys) -> None:
        monkeypatch.delenv("EDITOR", raising=False)
        monkeypatch.delenv("VISUAL", raising=False)
        assert self._open(monkeypatch, "why", "/open 1", link="file:///srv/a.md") == []
        assert "file:///srv/a.md\n" in capsys.readouterr().out

    @pytest.mark.parametrize("typed", ["/open", "/open 2", "/open x", "/open 0"])
    def test_a_number_that_names_no_source(self, typed, monkeypatch, capsys) -> None:
        assert self._open(monkeypatch, "why", typed) == []
        assert "Give the number of a source: /open 1 to /open 1." in (
            capsys.readouterr().err
        )

    def test_before_a_reply_and_after_new_there_is_none(
        self, monkeypatch, capsys
    ) -> None:
        assert self._open(monkeypatch, "/open 1", "why", "/new", "/open 1") == []
        assert capsys.readouterr().err.count("The last reply names no source.") == 2

    def test_an_editor_that_cannot_start(self, monkeypatch, capsys) -> None:
        monkeypatch.setenv("EDITOR", "no-such-editor-EXAMPLE")
        monkeypatch.delenv("VISUAL", raising=False)

        def fail(argv, check):
            raise FileNotFoundError("no-such-editor-EXAMPLE")

        session = Session()
        session.remote = False
        monkeypatch.setattr("subprocess.run", fail)
        assert _chat(session, "why", "/open 1") == 0
        assert (
            "Cannot open docs/boot.md: no-such-editor-EXAMPLE\n"
            in capsys.readouterr().err
        )


class TestTheSearchOfAFollowUp:
    """A person sees what a follow-up searched for, so a reply can be judged."""

    def test_a_follow_up_names_its_search_and_the_first_question_does_not(
        self, capsys
    ) -> None:
        session = Session()
        _chat(session, "what does the watchdog do", "and how often?")
        err = capsys.readouterr().err
        assert err.count("Searched for:") == 1
        assert "Searched for: the watchdog: and how often?\n" in err
        assert session.queried[0][0] == "and how often?"
        assert session.queried[0][1].startswith("Q: what does the watchdog do")

    def test_with_color_the_search_is_grey(self, capsys) -> None:
        from ish.interfaces.cli.terminal import grey

        converse(
            Session(),
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("one", "two"),
            color=True,
            terminal=False,
        )
        assert grey("Searched for: the watchdog: two") in capsys.readouterr().err

    def test_a_model_that_cannot_write_it_leaves_the_two_searches(self, capsys) -> None:
        session = Session()
        session.query_failure = LanguageModelError("claude did not answer.")
        _chat(session, "one", "two")
        assert "Searched for: two | one two" in capsys.readouterr().err


class StreamingSession(Session):
    """A session whose model streams each block of a full answer."""

    def ask(
        self, question, *, on_step=None, brief=False, reading=None, on_block=None
    ) -> Answer:
        from ish.application.answer import AnswerBlock

        self.asked.append((question, brief, reading))
        self.streamed = on_block is not None
        blocks = (
            AnswerBlock("summary", parts=(AnswerPart("It resets.", (WATCHDOG,)),)),
            AnswerBlock(
                "prose", heading="When", parts=(AnswerPart("At boot.", (WATCHDOG,)),)
            ),
        )
        for block in blocks if on_block else ():
            on_block(block)
        return Answer(
            parts=tuple(p for b in blocks for p in b.parts),
            covered=True,
            sources=(WATCHDOG,),
            blocks=blocks,
        )


class TestAFullReplyStreams:
    """A full reply shows on a terminal block by block, as it is written."""

    def _converse(self, session, *typed, brief: bool) -> None:
        converse(
            session,
            brief=brief,
            report=lambda t, s: None,
            read_line=_lines(*typed),
            render=True,
            terminal=False,
        )

    def test_a_full_reply_streams_and_reads_as_one_drawn_whole(self, capsys) -> None:
        session = StreamingSession()
        self._converse(session, "why", brief=False)
        out = capsys.readouterr().out
        assert session.streamed is True
        assert out.count("It resets. [1]") == 1
        assert out.index("It resets.") < out.index("At boot.") < out.index("Sources")

    def test_more_streams_and_open_finds_the_streamed_sources(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.delenv("EDITOR", raising=False)
        session = StreamingSession()
        self._converse(session, "why", "/more", "/open 1", brief=True)
        out = capsys.readouterr().out
        assert session.streamed is True
        assert out.rstrip().endswith(
            "https://docs.example.invalid/tree/docs/boot.md#L1-3"
        )

    def test_a_brief_reply_does_not_stream(self, capsys) -> None:
        session = StreamingSession()
        self._converse(session, "why", brief=True)
        assert session.streamed is False

    def test_a_model_that_streams_nothing_replies_as_before(self, capsys) -> None:
        self._converse(Session(), "why", brief=False)
        assert "The watchdog resets the board. [1]" in capsys.readouterr().out


class TestTheCreditInTheLineChat:
    """Each reply ends its sources with the credit, a streamed one too."""

    LINE = "Credit: Example Wiki, CC BY 4.0"

    @pytest.mark.parametrize("made", [Session, StreamingSession])
    @pytest.mark.parametrize("brief", [True, False])
    def test_a_reply_and_more_show_it_once_each(
        self, capsys, made: type[Session], brief: bool
    ) -> None:
        session = made()
        session.credits = {WATCHDOG.path: "Example Wiki, CC BY 4.0"}
        converse(
            session,
            brief=brief,
            report=lambda t, s: None,
            read_line=_lines("why", "/more"),
            render=True,
            terminal=False,
        )
        shown = [line.strip() for line in capsys.readouterr().out.splitlines()]
        assert shown.count(self.LINE) == 2


class TestTheChatTakesItsSettings:
    def test_the_history_budgets_come_from_the_settings(self, monkeypatch) -> None:
        # Every chat front end starts its chat in conversation.start_chat().
        from ish.interfaces import conversation as module

        given: list[dict] = []
        real = module.Chat

        def recorded(ask, **kwargs):
            given.append(kwargs)
            return real(ask, **kwargs)

        monkeypatch.setattr(module, "Chat", recorded)
        session = Session()
        session.settings = Settings(chat_history_tokens=500, chat_query_tokens=50)
        _chat(session)
        assert (given[0]["budget_tokens"], given[0]["query_tokens"]) == (500, 50)

    def test_render_off_streams_the_markdown_as_it_is(self, capsys) -> None:
        """A terminal still sees a full reply as it is written, undrawn."""
        session = StreamingSession()
        session.settings = Settings(render=False)
        converse(
            session,
            brief=False,
            report=lambda t, s: None,
            read_line=_lines("why"),
            render=True,
            terminal=False,
        )
        out = capsys.readouterr().out
        assert session.streamed is True
        assert "](" in out and "\x1b" not in out

    def test_a_pipe_gets_the_markdown_whatever_the_setting(self, capsys) -> None:
        session = StreamingSession()
        converse(
            session,
            brief=False,
            report=lambda t, s: None,
            read_line=_lines("why"),
            render=False,
            terminal=False,
        )
        assert session.streamed is False
        assert "](" in capsys.readouterr().out

    def test_a_chat_has_a_cache_of_its_own(self) -> None:
        from ish.interfaces.cli.opening import for_chat

        chosen = for_chat(Settings(prompt_cache="5m", chat_prompt_cache="off"))
        assert chosen.prompt_cache == "off"


class TestACompactingChat:
    def test_a_chat_compacts_at_its_own_size(self) -> None:
        from ish.interfaces.cli.opening import for_chat

        chosen = for_chat(Settings(autocompact=0, chat_autocompact=200_000))
        assert chosen.autocompact == 200_000


class DescribedSession(Session):
    """A session that says what its tree holds, and records what was asked."""

    def __init__(self) -> None:
        super().__init__()
        self.described_with: list[tuple[str, dict]] = []

    def described(self, line: str = "", **narrowing) -> About:
        self.described_with.append((line, narrowing))
        if line == "dcos":
            raise ValueError("There is no part `dcos` here.")
        if line == "slow":
            raise KeyboardInterrupt
        if line == "damaged":
            raise sqlite3.DatabaseError("file is not a database")
        return About(Contents(other=3), doc_from("# Docs\x1b[2J\n\nThe\u202e words."))


class TestAbout:
    """``/about`` says what the tree holds, with no model and no turn."""

    SAID = (
        "# Docs(2J\n\nThe words.\n\n"
        "| Part        | Chunks |\n"
        "|-------------|--------|\n"
        "| other files | 3      |\n\n"
    )

    def test_it_writes_the_doc_and_the_table(self, capsys) -> None:
        session = DescribedSession()
        assert _chat(session, "/about docs") == 0
        assert capsys.readouterr().out == self.SAID + "\n"
        assert session.described_with == [("docs", {})]
        assert session.asked == []

    def test_it_counts_under_the_filters_of_the_chat_and_of_the_line(self) -> None:
        session = DescribedSession()
        converse(
            session,
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("/label board", "/about", "/label", "/about"),
            narrowing={"lang": ("python",), "label": ("docs",), "turns": 2},
        )
        assert session.described_with == [
            ("", {"lang": ("python",), "label": ("board",)}),
            ("", {"lang": ("python",)}),
        ]

    def test_the_last_answer_stays_the_last_one(self, capsys) -> None:
        session = DescribedSession()
        assert _chat(session, "why", "/about", "/sources", "/pin 1", "/more") == 0
        said = capsys.readouterr()
        assert "1. docs/boot.md:1-3  section  Watchdog" in said.out
        assert "Pinned: docs/boot.md:1-3" in said.err
        assert [asked[0] for asked in session.asked] == ["why", "why"]

    def test_an_unknown_name_and_a_ctrl_c_keep_the_chat(self, capsys) -> None:
        session = DescribedSession()
        assert _chat(session, "/about dcos", "/about slow", "why") == 0
        said = capsys.readouterr()
        assert "There is no part `dcos` here." in said.err
        assert "ish: stopped" in said.err
        assert said.out == BRIEF + "\n"

    def test_an_index_that_no_read_opens_keeps_the_chat(self, capsys, caplog) -> None:
        """An index that is held or damaged ended the chat."""
        assert _chat(DescribedSession(), "/about damaged", "why") == 0
        assert "file is not a database" in caplog.text
        assert capsys.readouterr().out == BRIEF + "\n"

    def test_it_warns_once_of_what_the_counts_leave_out(self, capsys, caplog) -> None:
        session = DescribedSession()
        session.reached = Reach(unread="A newer ish wrote the index of docs.")
        assert _chat(session, "/about", "/about docs") == 0
        assert caplog.text.count("A newer ish wrote the index of docs.") == 1
        assert capsys.readouterr().out == self.SAID * 2 + "\n"

    def test_a_terminal_draws_it(self, capsys) -> None:
        """A doc draws as a reply does: no marks of Markdown, and a real table."""
        converse(
            DescribedSession(),
            brief=True,
            report=lambda t, s: None,
            read_line=_lines("/about"),
            color=False,
            render=True,
        )
        out = capsys.readouterr().out
        assert "other files" in out
        assert "# Docs" not in out and "|---" not in out


class TestKeptChats:
    """A chat is kept as it goes, and /chats and /resume go back to one."""

    @staticmethod
    def kept(tmp_path) -> Session:
        from ish.adapters.chat_store import ChatFolder

        session = Session()
        store = ChatFolder(tmp_path)
        session.chat_store = lambda: store
        return session

    def test_a_chat_is_kept_and_listed(self, tmp_path, capsys) -> None:
        session = self.kept(tmp_path)
        assert _chat(session, "what does the watchdog do", "/chats") == 0
        out = capsys.readouterr().out
        assert "  1  " in out
        assert "1 question  what does the watchdog do" in out

    def test_resume_goes_on_with_a_kept_chat(self, tmp_path, capsys) -> None:
        session = self.kept(tmp_path)
        _chat(session, "what does the watchdog do")
        capsys.readouterr()
        assert _chat(session, "/chats", "/resume 1", "and then?") == 0
        captured = capsys.readouterr()
        assert "Going on with: what does the watchdog do" in captured.err
        asked = session.asked[-1][0]
        assert "Q: what does the watchdog do" in asked
        assert asked.endswith("Question: and then?")
        assert len(session.chat_store().chats()) == 1

    def test_copy_takes_the_kept_answer_until_a_new_chat(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        from ish.interfaces.cli import chat

        copied: list[str] = []
        monkeypatch.setattr(
            chat, "copy_answer", lambda _settings, text: copied.append(text)
        )
        session = self.kept(tmp_path)
        _chat(session, "what does the watchdog do")
        [kept] = session.chat_store().chats()
        _chat(session, "/chats", "/resume 1", "/copy", "/new", "/copy")
        assert copied == [copy_text(kept.turns[-1].answer)]
        assert "There is no answer yet." in capsys.readouterr().err

    @pytest.mark.parametrize("typed", ["/resume", "/resume x", "/resume 9"])
    def test_resume_needs_a_number_of_chats(self, tmp_path, capsys, typed) -> None:
        _chat(self.kept(tmp_path), "/chats", typed)
        assert "Name a chat by its number in /chats" in capsys.readouterr().err

    def test_no_kept_chat_says_so(self, capsys) -> None:
        _chat(Session(), "/chats")
        assert "No chat of this tree is kept." in capsys.readouterr().err


ASKED = "what does the watchdog do"


def _kept_answer(session: Session) -> str:
    """Keep an answer of `ish ask` for *session*, and return the text kept."""
    from ish.interfaces import chat_log

    answer = Answer(
        parts=(AnswerPart("The watchdog resets the board.", (WATCHDOG,)),),
        covered=True,
        sources=(WATCHDOG,),
    )
    assert chat_log.keep_answer(session, ASKED, answer, brief=False)
    [kept] = session.chat_store().chats()
    return kept.turns[0].answer


def _typed_input(monkeypatch, session: Session, *typed: str) -> list[int]:
    """Give *typed* to ``input``, and record how many questions each prompt saw."""
    left = list(typed)
    seen: list[int] = []

    def read(prompt: str) -> str:
        seen.append(len(session.asked))
        if not left:
            raise EOFError
        return left.pop(0)

    monkeypatch.setattr("builtins.input", read)
    return seen


def test_the_line_chat_asks_the_terminal_for_nothing(monkeypatch, capsys) -> None:
    """A terminal that gets no question sends no late reply into a question."""
    from ish.interfaces.cli import chat, terminal

    asked: list[str] = []
    monkeypatch.setattr(terminal, "background_reply", lambda: asked.append("asked"))
    session = Session()
    _typed_input(monkeypatch, session, "why")
    assert chat.run(session, Settings(), full=False, terminal=False) == 0
    assert [question for question, *_ in session.asked] == ["why"]
    assert asked == []


class TestContinue:
    """`ish chat --continue` goes on with the last kept chat, an answer of ask too."""

    def test_the_kept_text_shows_with_no_model_call_and_the_next_question_reads_it(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        from ish.interfaces.cli.chat import run

        session = TestKeptChats.kept(tmp_path)
        shown = _kept_answer(session)
        seen = _typed_input(monkeypatch, session, "and then?")
        assert run(session, Settings(), full=False, terminal=False, go_on=True) == 0
        out, err = capsys.readouterr()
        assert out.startswith(f"{shown}\n")
        assert f"Going on with: {ASKED}" in err
        # No model read the kept answer again before the next question.
        assert seen[0] == 0
        [(asked, _brief, _reading)] = session.asked
        assert f"Q: {ASKED}\nA: The watchdog resets the board." in asked
        assert asked.endswith("Question: and then?")

    def test_nothing_kept_says_so_and_starts_an_empty_chat(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        from ish.interfaces.cli.chat import run

        session = TestKeptChats.kept(tmp_path)
        _typed_input(monkeypatch, session, "why")
        assert run(session, Settings(), full=False, terminal=False, go_on=True) == 0
        err = capsys.readouterr().err
        assert "No chat of this tree is kept. A new chat starts.\n" in err
        assert session.asked[0][0] == "why"

    def test_keep_chats_off_says_so_and_starts_an_empty_chat(
        self, capsys, monkeypatch
    ) -> None:
        from ish.interfaces.cli.chat import run

        session = Session()
        session.settings = Settings(keep_chats=False)
        _typed_input(monkeypatch, session, "why")
        assert run(session, Settings(), full=False, terminal=False, go_on=True) == 0
        err = capsys.readouterr().err
        assert "No chat is kept: keep_chats is off. A new chat starts.\n" in err
        assert session.asked[0][0] == "why"

    def test_the_window_gets_the_kept_chat(self, tmp_path, monkeypatch) -> None:
        from ish.interfaces.cli import chat

        session = TestKeptChats.kept(tmp_path)
        _kept_answer(session)
        given: list = []
        monkeypatch.setattr(
            chat, "in_a_window", lambda s, **kw: given.append(kw["resumed"]) or 0
        )
        assert chat.run(session, Settings(), full=False, terminal=True, go_on=True) == 0
        assert given[0].name == ASKED

    def test_the_window_gets_the_question_that_the_picker_asked(
        self, tmp_path, monkeypatch
    ) -> None:
        from ish.interfaces.cli import chat

        session = TestKeptChats.kept(tmp_path)
        given: list = []
        monkeypatch.setattr(
            chat, "in_a_window", lambda s, **kw: given.append(kw["question"]) or 0
        )
        chat.run(
            session, Settings(), full=False, terminal=True, question="lang:c reset?"
        )
        assert given == ["lang:c reset?"]

    def test_chats_lists_a_kept_ask_and_resume_reaches_it(
        self, tmp_path, capsys
    ) -> None:
        session = TestKeptChats.kept(tmp_path)
        _kept_answer(session)
        assert _chat(session, "/chats", "/resume 1", "and then?") == 0
        out = capsys.readouterr().out
        assert f"1 question  {ASKED}" in out
        assert session.asked[-1][0].startswith("This is a chat.")


class TestContinuedChatKeepsItsTurns:
    """A chat that went on with a kept chat kept only its new turns.

    The next ``--continue`` or ``/resume`` then read no history of the
    turns before them.
    """

    def test_continue_twice_reads_the_ask_and_the_follow_up(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        from ish.interfaces.cli.chat import run

        session = TestKeptChats.kept(tmp_path)
        _kept_answer(session)
        _typed_input(monkeypatch, session, "and then?")
        assert run(session, Settings(), full=False, terminal=False, go_on=True) == 0
        _typed_input(monkeypatch, session, "and after?")
        assert run(session, Settings(), full=False, terminal=False, go_on=True) == 0
        asked = session.asked[-1][0]
        assert f"Q: {ASKED}\n" in asked
        assert "Q: and then?\n" in asked
        assert asked.endswith("Question: and after?")
        [kept] = session.chat_store().chats()
        assert [t.question for t in kept.turns] == [ASKED, "and then?", "and after?"]

    def test_resume_twice_reads_every_turn_before(self, tmp_path, capsys) -> None:
        session = TestKeptChats.kept(tmp_path)
        _chat(session, "first")
        _chat(session, "/chats", "/resume 1", "second")
        _chat(session, "/chats", "/resume 1", "third")
        asked = session.asked[-1][0]
        assert "Q: first\n" in asked and "Q: second\n" in asked
        [kept] = session.chat_store().chats()
        assert [t.question for t in kept.turns] == ["first", "second", "third"]


class TestTheEndOfAContinuedChat:
    """What `--continue` and the end of a chat say, and when."""

    @staticmethod
    def _run(session, monkeypatch, *typed, tty=True, **kw) -> int:
        import sys

        from ish.interfaces.cli.chat import run

        monkeypatch.setattr(sys.stderr, "isatty", lambda: tty)
        _typed_input(monkeypatch, session, *typed)
        settings = Settings(color="never")
        return run(session, settings, full=False, terminal=False, **kw)

    def test_more_right_after_continue_says_to_ask(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        session = TestKeptChats.kept(tmp_path)
        _kept_answer(session)
        assert self._run(session, monkeypatch, "/more", go_on=True) == 0
        err = capsys.readouterr().err
        assert "Ask a question to go on." in err
        assert "There is no answer yet" not in err
        assert session.asked == []

    def test_a_server_says_no_chat_of_this_server(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        session = TestKeptChats.kept(tmp_path)
        self._run(session, monkeypatch, go_on=True, where="server")
        assert "No chat of this server is kept." in capsys.readouterr().err

    def test_a_chat_that_kept_a_turn_names_the_line_that_goes_on(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        session = TestKeptChats.kept(tmp_path)
        follow_up = "ish chat --continue docs"
        assert self._run(session, monkeypatch, "why", follow_up=follow_up) == 0
        # The busy line clears its row, and what the turn took ends with a
        # blank line, so the line starts a row of its own.
        err = capsys.readouterr().err
        assert err.endswith(
            f"\r\x1b[2K0.0 s · read 1 chunk  --timing for the table\n\n"
            f"Continue later: {follow_up}\n"
        )

    def test_a_chat_that_kept_nothing_names_no_line(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        session = TestKeptChats.kept(tmp_path)
        _kept_answer(session)
        self._run(session, monkeypatch, "/help", follow_up="ish chat --continue")
        assert "Continue later" not in capsys.readouterr().err

    def test_a_chat_another_process_keeps_meanwhile_names_no_line(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        """An editor ask during a chat with no question showed the line."""
        import sys

        from ish.interfaces.cli.chat import run

        session = TestKeptChats.kept(tmp_path)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)

        def read(prompt: str) -> str:
            # Another process keeps a chat of the same tree, then the
            # person leaves this chat with no question.
            if not session.chat_store().chats():
                _kept_answer(session)
            raise EOFError

        monkeypatch.setattr("builtins.input", read)
        follow_up = "ish chat --continue"
        settings = Settings(color="never")
        assert (
            run(session, settings, full=False, terminal=False, follow_up=follow_up) == 0
        )
        assert len(session.chat_store().chats()) == 1
        assert "Continue later" not in capsys.readouterr().err

    def test_a_pipe_gets_no_line(self, tmp_path, capsys, monkeypatch) -> None:
        session = TestKeptChats.kept(tmp_path)
        self._run(session, monkeypatch, "why", tty=False, follow_up="ish chat")
        assert "Continue later" not in capsys.readouterr().err
        assert len(session.chat_store().chats()) == 1

    def test_keep_chats_off_names_no_line(self, capsys, monkeypatch) -> None:
        session = Session()
        session.settings = Settings(keep_chats=False)
        self._run(session, monkeypatch, "why", follow_up="ish chat --continue")
        assert "Continue later" not in capsys.readouterr().err

    def test_the_window_shows_the_notice_and_the_line_comes_after_it(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        """The window hides stderr, so it shows the notice itself."""
        import sys

        from ish.interfaces.cli import chat

        session = TestKeptChats.kept(tmp_path)
        given: list = []

        def window(s, **kw):
            given.append(kw["notice"])
            # The window keeps a turn of its own chat.
            kw["saved"].add("this-window")
            return 130

        monkeypatch.setattr(chat, "in_a_window", window)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        code = chat.run(
            session,
            Settings(color="never"),
            full=False,
            terminal=True,
            go_on=True,
            follow_up="ish chat --continue",
        )
        assert code == 130
        assert given == ["No chat of this tree is kept. A new chat starts."]
        err = capsys.readouterr().err
        assert err.endswith("\nContinue later: ish chat --continue\n")


class TestAKeptChatWithNoTurns:
    """A chat file with no turn made --continue and /resume fail with IndexError."""

    @staticmethod
    def _empty(tmp_path) -> Session:
        import json

        session = TestKeptChats.kept(tmp_path)
        made = {"id": "hand", "place": "/tree", "started": 1.0, "updated": 9.0}
        (tmp_path / "hand.json").write_text(json.dumps({**made, "turns": []}))
        return session

    def test_continue_leaves_it_out(self, tmp_path, capsys, monkeypatch) -> None:
        session = self._empty(tmp_path)
        _typed_input(monkeypatch, session, "why")
        from ish.interfaces.cli.chat import run

        assert run(session, Settings(), full=False, terminal=False, go_on=True) == 0
        assert "No chat of this tree is kept." in capsys.readouterr().err
        assert session.asked[0][0] == "why"

    def test_chats_leaves_it_out(self, tmp_path, capsys) -> None:
        session = self._empty(tmp_path)
        assert _chat(session, "/chats", "/resume 1") == 0
        err = capsys.readouterr().err
        assert "No chat of this tree is kept." in err
        assert "Name a chat by its number" in err


class TestAThemeThatCannotBeKept:
    """Textual holds stderr while the chat runs, so a log line there was lost."""

    def test_the_reason_is_shown_after_the_window(self, monkeypatch, capsys) -> None:
        import sys

        from ish.interfaces.cli import chat
        from ish.interfaces.tui import chat as window

        class Window:
            theme_failure = "Cannot keep the theme ish-ink: no file"
            return_code = 0

            def __init__(self, *args, **kwargs) -> None:
                self.given = kwargs

            def run(self) -> None:
                return None

        monkeypatch.setattr(window, "ChatApp", Window)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        session = Session()
        session.settings = Settings(color="never")
        assert chat.in_a_window(session, brief=False) == 0
        err = capsys.readouterr().err
        assert err == "Cannot keep the theme ish-ink: no file\n"


class ReasonedSession(Session):
    """A session whose answers say why they read each source."""

    def ask(self, question, **kw) -> Answer:
        answer = super().ask(question, **kw)
        return replace(answer, reasons=(Reason(WATCHDOG, 0.75, "doc", "haiku"),))


class TestTheCommandsThatKeepAChat:
    """/pin, /unpin, /why, /fork, and /export run as in every chat front end."""

    def test_a_pin_reaches_the_next_question_and_the_prompt(self, capsys) -> None:
        session = Session()
        read = _lines("what does the watchdog do", "/pin 1", "and then?", "/unpin", "x")
        converse(session, brief=True, report=lambda t, s: None, read_line=read)
        assert [reading.pinned for _, _, reading in session.asked] == [
            (),
            (WATCHDOG,),
            (),
        ]
        assert read.prompts[2] == "ish 1 pinned> "
        err = capsys.readouterr().err
        assert "Pinned: docs/boot.md:1-3" in err
        assert NO_PIN in err

    def test_a_pin_before_an_answer_says_to_ask(self, capsys) -> None:
        assert _chat(Session(), "/pin 1") == 0
        assert "There is no answer yet" in capsys.readouterr().err

    def test_why_lists_each_source_with_its_reason(self, capsys) -> None:
        assert _chat(ReasonedSession(), "what does the watchdog do", "/why") == 0
        out = capsys.readouterr().out
        assert "[1] docs/boot.md:1-3  doc  Watchdog  score 0.750  slot doc" in out
        assert "chosen by haiku" in out

    def test_fork_goes_on_with_a_new_kept_chat(self, tmp_path, capsys) -> None:
        session = TestKeptChats.kept(tmp_path)
        typed = ("what does the watchdog do", "and then?", "/fork 1", "and now?")
        assert _chat(session, *typed) == 0
        err = capsys.readouterr().err
        assert "A new chat goes on from turn 1: what does the watchdog do (fork)" in err
        assert len(session.chat_store().chats()) == 2
        asked = session.asked[-1][0]
        assert "Q: what does the watchdog do" in asked
        assert "Q: and then?" not in asked

    def test_export_writes_the_chat_to_the_exports_folder(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        monkeypatch.chdir(tree)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        assert _chat(Session(), "what does the watchdog do", "/export json") == 0
        [written] = (tmp_path / "data").rglob("*.json")
        assert written.parent.name == "exports"
        assert list(tree.iterdir()) == []
        assert f"Wrote the chat to {written}" in capsys.readouterr().err

    def test_export_of_a_form_no_export_writes_says_so(self, capsys) -> None:
        assert _chat(Session(), "what does the watchdog do", "/export xml a.xml") == 0
        assert "/export writes md or json, not xml." in capsys.readouterr().err

    def test_a_pin_the_answer_did_not_read_shows_below_the_reply(self, capsys) -> None:
        other = Chunk(Path("docs/other.md"), "", "section", "markdown", "Other", 1, 2)

        class Crowded(Session):
            """Read the pin first, then find no room for it."""

            def ask(self, question, **kw) -> Answer:
                answer = super().ask(question, **kw)
                if len(self.asked) == 1:
                    return answer
                part = AnswerPart("It resets.", (other,))
                return replace(answer, parts=(part,), sources=(other,))

        typed = ("what does the watchdog do", "/pin 1", "and then?")
        assert _chat(Crowded(), *typed) == 0
        assert " · 1 pinned not read" in capsys.readouterr().err

    def test_export_of_no_turn_says_so(self, capsys) -> None:
        assert _chat(Session(), "/export") == 0
        assert "no turn yet" in capsys.readouterr().err

    def test_the_title_the_rerank_model_wrote_names_a_kept_chat(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        monkeypatch.setattr(chat_log, "_spawn", lambda work: work())
        session = TestKeptChats.kept(tmp_path)
        session.titled = "Watchdog reset"
        assert _chat(session, "what does the watchdog do", "/chats") == 0
        assert "1 question  Watchdog reset" in capsys.readouterr().out

    def test_chat_titles_off_asks_for_no_title(
        self, tmp_path, capsys, monkeypatch
    ) -> None:
        monkeypatch.setattr(chat_log, "_spawn", lambda work: work())
        session = TestKeptChats.kept(tmp_path)
        session.settings = Settings(chat_titles=False)
        session.titled = "Watchdog reset"
        assert _chat(session, "what does the watchdog do", "/chats") == 0
        assert "1 question  what does the watchdog do" in capsys.readouterr().out

    def test_help_names_the_commands(self) -> None:
        for command in ("/pin N", "/unpin", "/why", "/fork N", "/export"):
            assert command in HELP


class Refreshing:
    """Stand in for the refresh behind the chat, and record how it started."""

    def __init__(self) -> None:
        self.given: dict = {}
        self.stopped = False

    def start(self, **given) -> None:
        self.given = given

    def stop(self) -> None:
        self.stopped = True

    def step(self, stage: str = EMBED) -> None:
        self.given["on_step"](Progress(stage, done=1, total=2))


def _refreshed_chat(
    session: Session, refresh: Refreshing, *typed, terminal: bool = False
) -> int:
    """Chat with *refresh* behind, and run each callable of *typed* as it comes."""
    left = list(typed)

    def read(prompt: str) -> str:
        while left and callable(left[0]):
            left.pop(0)()
        if not left:
            raise EOFError
        return left.pop(0)

    return converse(
        session,
        brief=True,
        report=lambda ticker, step: None,
        read_line=read,
        terminal=terminal,
        refresher=refresh,  # type: ignore[arg-type]
    )


class TestTheLineChatStartsBeforeTheRefresh:
    """The line chat reads at once, and shows the refresh on stderr.

    ``ish chat`` refreshed the index before it read the first question.
    After an upgrade that read every file again, that took minutes.
    """

    @staticmethod
    def _terminal(monkeypatch) -> None:
        """Make stderr a terminal. Call it in the test, where capsys holds it."""
        import sys

        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)

    def test_a_step_shows_on_stderr_before_the_first_question(
        self, capsys, monkeypatch
    ) -> None:
        self._terminal(monkeypatch)
        refresh = Refreshing()
        _refreshed_chat(Session(), refresh, refresh.step)
        assert refresh.given["name"] == "ish-refresh"
        assert "Embedded 1 of 2 chunks" in capsys.readouterr().err

    def test_a_reply_says_that_the_refresh_runs(self, caplog) -> None:
        from ish.application.freshness import REFRESHING

        session = Session()
        session.reached = Reach(stale=True)
        with caplog.at_level(logging.WARNING):
            _refreshed_chat(session, Refreshing(), "why")
        assert REFRESHING in caplog.text
        assert session.asked

    def test_a_step_during_a_reply_leaves_the_busy_line_alone(
        self, capsys, monkeypatch
    ) -> None:
        self._terminal(monkeypatch)
        refresh = Refreshing()
        session = Session()
        asked = session.ask

        def ask(*args, **named):
            refresh.step()
            refresh.given["on_ready"](Reach())
            return asked(*args, **named)

        session.ask = ask  # type: ignore[method-assign]
        _refreshed_chat(session, refresh, "why")
        err = capsys.readouterr().err
        assert "Embedded 1 of 2" not in err
        # The busy line of the reply carries the notice.
        assert "The index is up to date." in err

    def test_the_end_of_a_refresh_that_embedded_says_so(
        self, capsys, monkeypatch
    ) -> None:
        self._terminal(monkeypatch)
        refresh = Refreshing()
        _refreshed_chat(
            Session(), refresh, refresh.step, lambda: refresh.given["on_ready"](Reach())
        )
        assert "The index is up to date." in capsys.readouterr().err

    @each_text
    def test_an_index_that_is_not_current_says_so(
        self, old_tree: Path, case: Case, capsys
    ) -> None:
        """The refresh of the session gives the reach that the chat shows."""
        said = arrange(case, old_tree)
        with Ish(old_tree) as ish:
            ish.refresh()
            reach = ish.reach()
        refresh = Refreshing()
        _refreshed_chat(Session(), refresh, lambda: refresh.given["on_ready"](reach))
        assert said in capsys.readouterr().err

    def test_a_refresh_with_nothing_to_do_ends_with_no_word(
        self, capsys, monkeypatch
    ) -> None:
        self._terminal(monkeypatch)
        refresh = Refreshing()
        _refreshed_chat(
            Session(),
            refresh,
            lambda: refresh.step(DISCOVER),
            lambda: refresh.given["on_ready"](Reach()),
        )
        assert "up to date" not in capsys.readouterr().err

    def test_a_failed_refresh_says_why_and_the_chat_goes_on(
        self, caplog, monkeypatch
    ) -> None:
        self._terminal(monkeypatch)
        refresh = Refreshing()
        session = Session()
        with caplog.at_level(logging.ERROR):
            _refreshed_chat(
                session,
                refresh,
                lambda: refresh.given["on_error"](RuntimeError("disk full")),
                "why",
            )
        assert "The refresh of the index failed: disk full" in caplog.text
        assert session.asked

    def test_a_failure_during_a_reply_keeps_the_busy_line(self, caplog) -> None:
        refresh = Refreshing()
        session = Session()
        asked = session.ask

        def ask(*args, **named):
            refresh.given["on_error"](RuntimeError("disk full"))
            return asked(*args, **named)

        session.ask = ask  # type: ignore[method-assign]
        with caplog.at_level(logging.ERROR):
            _refreshed_chat(session, refresh, "why")
        assert "disk full" in caplog.text

    def test_nothing_shows_after_the_chat_ended(
        self, capsys, caplog, monkeypatch
    ) -> None:
        self._terminal(monkeypatch)
        refresh = Refreshing()
        _refreshed_chat(Session(), refresh)
        capsys.readouterr()
        with caplog.at_level(logging.ERROR):
            refresh.step()
            refresh.given["on_ready"](Reach())
            refresh.given["on_error"](RuntimeError("closed"))
        assert capsys.readouterr().err == ""
        assert "closed" not in caplog.text

    def test_no_step_draws_over_a_question_typed_at_a_terminal(
        self, capsys, monkeypatch
    ) -> None:
        """Input at a terminal and output to a file: the step line erased the text."""
        self._terminal(monkeypatch)
        refresh = Refreshing()
        _refreshed_chat(
            Session(),
            refresh,
            refresh.step,
            lambda: refresh.given["on_ready"](Reach()),
            terminal=True,
        )
        err = capsys.readouterr().err
        assert "Embedded" not in err
        assert "up to date" not in err
        assert "\r" not in err

    def test_a_failure_at_a_terminal_waits_for_the_next_reply(
        self, caplog, monkeypatch
    ) -> None:
        """A log line over the prompt erased the question a person typed."""
        from ish.application.freshness import not_refreshed

        self._terminal(monkeypatch)
        refresh = Refreshing()
        session = Session()

        def fail() -> None:
            refresh.given["on_error"](RuntimeError("disk full"))
            refresh.given["on_model_error"](RuntimeError("no daemon"))
            # The session keeps why the refresh failed, for the next reply.
            session.reached = Reach(failed="disk full")
            assert caplog.text == ""

        with caplog.at_level(logging.WARNING):
            _refreshed_chat(session, refresh, fail, "why", terminal=True)
        assert not_refreshed("disk full") in caplog.text
        assert "no daemon" not in caplog.text

    def test_a_model_that_fails_to_load_says_so_apart(self, caplog) -> None:
        refresh = Refreshing()
        with caplog.at_level(logging.WARNING):
            _refreshed_chat(
                Session(),
                refresh,
                lambda: refresh.given["on_model_error"](RuntimeError("no daemon")),
            )
        assert "Could not load the model: no daemon" in caplog.text
        assert "refresh of the index failed" not in caplog.text

    def test_the_end_of_the_chat_stops_the_refresh(self) -> None:
        refresh = Refreshing()
        _refreshed_chat(Session(), refresh)
        assert refresh.stopped


class TestControlCharacters:
    """A model, a tree, and a server give these texts to the terminal."""

    HOSTILE = Chunk(
        Path("docs/a\x1b[2J.md"), "", "section", "markdown", "W\x9b\nd", 1, 3
    )

    class Hostile(Session):
        def ask(self, question, **kw) -> Answer:
            super().ask(question, **kw)
            part = AnswerPart("It\x1b]52;c;eA==\x07 resets.", (WATCHDOG,))
            source = TestControlCharacters.HOSTILE
            return Answer(parts=(part,), covered=True, sources=(source,))

        def query_for(self, question: str, history: str, stop=None) -> str:
            return "the\x1b[2J dog"

    def test_a_reply_its_search_and_its_sources(self, capsys) -> None:
        typed = ("why?", "and\x1b[2J?", "/sources", "/bad\x1b[2J")
        assert _chat(self.Hostile(), *typed) == 0
        shown = capsys.readouterr()
        assert "It]52;c;eA== resets." in shown.out
        assert "1. docs/a[2J.md:1-3  section  W d\n" in shown.out
        assert "Searched for: the[2J dog\n" in shown.err
        assert "/bad[2J is no command of the chat." in shown.err
        assert plain(shown.out) == shown.out
        assert plain(shown.err) == shown.err

    def test_the_question_that_a_person_edits(self, capsys) -> None:
        assert edited(lambda prompt: "", "why\x1b[2J?", terminal=False) == ""
        assert capsys.readouterr().err == "Change the question: why[2J?\n"


HOST = "ish.example.com:8443"
SERVER = f"https://me:secret@{HOST}/mcp?token=abc"


class Spot(Session):
    """A session of one place, which keeps its chats, for a chat that moves."""

    def __init__(self, place: str, folder: Path) -> None:
        super().__init__()
        self.place = place
        self.closed = threading.Event()
        self.store = ChatFolder(folder)

    def chat_store(self) -> ChatFolder | None:
        return self.store if self.settings.keep_chats else None

    def held(self) -> int:
        return 1

    def read(self, tool: str, arguments: dict) -> str:
        return "{}"

    def close(self) -> None:
        self.closed.set()


class Walk:
    """The line chat on a tree that can go on in another place."""

    def __init__(self, folder: Path, *, remote: str = SERVER) -> None:
        self.folder = folder
        self.opened: dict[str, Spot] = {}
        # What the next place that opens fails with, and whether it has a model.
        self.failure: BaseException | None = None
        self.no_model = False
        self.known = Known()
        for name in ("app", "docs"):
            (folder / name).mkdir()
        self.start = self._spot(str(folder / "app"))
        self.places = Places(
            Opened(self.start),
            open_tree=lambda path: self._open(str(path)),
            open_server=lambda _url: self._open(remote),
            remote=remote,
            known=lambda: self.known,
        )

    def _spot(self, place: str) -> Spot:
        self.opened[place] = Spot(place, self.folder / "chats")
        return self.opened[place]

    def _open(self, place: str) -> Opened:
        if self.failure is not None:
            raise self.failure
        spot = self._spot(place)
        spot.no_model = self.no_model
        return Opened(spot)

    def tree(self, name: str) -> Spot:
        return self.opened[str(self.folder / name)]

    def run(self, *typed: str | BaseException) -> list[str]:
        """Chat with *typed*, and return the prompts."""
        read = _lines(*typed)

        def chat(carried: Carried) -> object:
            return converse(
                self.places.shown.session,
                brief=True,
                report=lambda ticker, step: None,
                read_line=read,
                places=self.places,
                carried=carried,
            )

        assert in_turn(self.places, chat) == 0
        return read.prompts


class TestTheLineChatGoesToAnotherPlace:
    """`/tree` and `/server` go on in the same program, each place with its chat."""

    def test_the_next_question_reads_the_new_tree(self, tmp_path, capsys) -> None:
        walk = Walk(tmp_path)
        walk.run("why", f"/tree {tmp_path / 'docs'}", "how")
        assert [asked[0] for asked in walk.start.asked] == ["why"]
        assert [asked[0] for asked in walk.tree("docs").asked] == ["how"]
        told = capsys.readouterr().err
        assert "opening docs…\n" in told
        assert "Reading docs. The chat of app is kept: /chats lists it there.\n" in told
        assert walk.start.closed.wait(10)

    def test_the_server_reads_and_no_line_names_the_user_of_the_url(
        self, tmp_path, capsys
    ) -> None:
        walk = Walk(tmp_path)
        walk.run("/server", "how")
        assert [asked[0] for asked in walk.opened[SERVER].asked] == ["how"]
        shown = capsys.readouterr()
        assert f"connecting to {HOST}…\nAsk about" in shown.err
        assert f"Reading {HOST}.\n" in shown.err
        assert "secret" not in shown.out + shown.err
        assert "token" not in shown.out + shown.err
        # The tree stays open for the way back.
        assert not walk.start.closed.is_set()

    def test_with_several_servers_the_line_names_one(self, tmp_path, capsys) -> None:
        walk = Walk(tmp_path)
        walk.places.remote = ""
        walk.places.servers = [
            Place(SERVER, "docs"),
            Place("https://lab.example.invalid/mcp", "lab"),
        ]
        walk.run("/server", "/server nope", "/server docs", "how")
        told = capsys.readouterr().err
        assert "Several servers are set. Name one: docs, lab.\n" in told
        assert "No server has the name 'nope'. Name one of: docs, lab.\n" in told
        assert "connecting to docs…" in told
        assert [asked[0] for asked in walk.opened[SERVER].asked] == ["how"]

    def test_the_way_back_goes_on_with_the_chat_its_filters_and_its_model(
        self, tmp_path
    ) -> None:
        walk = Walk(tmp_path)
        prompts = walk.run(
            "why",
            "/type doc",
            "/model haiku",
            "/server",
            "how",
            f"/tree {tmp_path / 'app'}",
            "and then?",
        )
        question, _brief, reading = walk.start.asked[-1]
        assert "Q: why" in question
        assert reading.model == "haiku"
        assert list(walk.start.narrowed[-1]["type"]) == ["doc"]
        assert "doc" in prompts[3]
        assert "doc" not in prompts[4]
        # One chat of the tree, not one for each visit.
        kept = walk.start.store.chats()
        assert sorted(len(chat.turns) for chat in kept) == [1, 2]

    def test_a_tree_with_no_index_says_so_when_it_opens(self, tmp_path, capsys) -> None:
        walk = Walk(tmp_path)
        opened = walk._spot

        def bare(place: str) -> Spot:
            spot = opened(place)
            spot.reached = Reach(missing="This tree has no index.")
            return spot

        walk._spot = bare
        walk.run(f"/tree {tmp_path / 'docs'}")
        told = capsys.readouterr().err
        assert told.count("This tree has no index.") == 1

    def test_tree_alone_lists_the_places_one_on_each_line(
        self, tmp_path, capsys
    ) -> None:
        walk = Walk(tmp_path)
        walk.run("/tree")
        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("app  This machine · ")
        assert lines[0].endswith(" · open")
        assert lines[1].startswith(f"{HOST}  Team server")
        assert len(walk.opened) == 1

    def test_tree_alone_says_why_a_tree_of_the_service_is_missing(
        self, tmp_path, capsys
    ) -> None:
        walk = Walk(tmp_path)
        walk.known = Known(unread="The list has no tree of watch_trees: no TOML.")
        walk.run("/tree")
        shown = capsys.readouterr()
        assert shown.out.startswith("app  This machine · ")
        assert "Team server" in shown.out
        assert f"{walk.known.unread}\n" in shown.err

    def test_with_no_server_both_commands_say_how_to_set_one(
        self, tmp_path, capsys
    ) -> None:
        walk = Walk(tmp_path, remote="")
        walk.run("/tree", "/server")
        shown = capsys.readouterr()
        assert shown.err.count(NO_SERVER) == 2
        assert "Team server" not in shown.out
        assert len(walk.opened) == 1

    def test_a_chat_with_one_place_says_so(self, capsys) -> None:
        assert _chat(Session(), "/tree", "/server") == 0
        assert capsys.readouterr().err.count(ONE_PLACE) == 2

    @pytest.mark.parametrize(
        "typed", ["~no-such-user/x", "/srv/a\0b", "/" + "x" * 5000]
    )
    def test_a_path_that_does_not_resolve_leaves_the_line_chat(
        self, tmp_path, capsys, typed
    ) -> None:
        """The error of such a path ended the chat."""
        walk = Walk(tmp_path)
        walk.run(f"/tree {typed}", "why")
        assert "Cannot read " in capsys.readouterr().err
        assert [asked[0] for asked in walk.start.asked] == ["why"]
        assert len(walk.opened) == 1

    def test_the_open_tree_and_a_folder_that_is_gone_open_nothing(
        self, tmp_path, capsys
    ) -> None:
        walk = Walk(tmp_path)
        gone = tmp_path / "go\x1b[31mne"
        walk.run(f"/tree {tmp_path / 'app'}", f"/tree {gone}")
        told = capsys.readouterr().err
        assert "Reading app.\n" in told
        assert f"{tmp_path}/go[31mne is no folder.\n" in told
        assert len(walk.opened) == 1


class TestAPlaceThatDoesNotOpenLeavesTheLineChat:
    """The chat goes on where it is, whatever the new place does."""

    @pytest.mark.parametrize(
        ("failure", "told"),
        [
            (
                OSError(f"{SERVER} answered HTTP 500."),
                f"Cannot open {HOST}: https://{HOST}/mcp answered HTTP 500.",
            ),
            (KeyboardInterrupt(), "The chat stays on app."),
        ],
    )
    def test_a_failure_and_ctrl_c_stay(self, tmp_path, capsys, failure, told) -> None:
        walk = Walk(tmp_path)
        walk.failure = failure
        walk.run("why", "/server", "and then?")
        assert f"{told}\n" in capsys.readouterr().err
        assert "Q: why" in walk.start.asked[-1][0]
        assert not walk.start.closed.is_set()

    def test_a_tree_with_no_model_closes_again(self, tmp_path, capsys) -> None:
        walk = Walk(tmp_path)
        walk.no_model = True
        walk.run(f"/tree {tmp_path / 'docs'}", "why")
        assert "Cannot open docs: No language model is set." in capsys.readouterr().err
        assert walk.tree("docs").closed.is_set()
        assert len(walk.start.asked) == 1


class TestTheLineChatAsksBeforeItLeavesAnUnkeptChat:
    @pytest.mark.parametrize(
        "answer", ["", "n", "yes", EOFError(), KeyboardInterrupt()]
    )
    def test_only_y_leaves(self, tmp_path, answer) -> None:
        walk = Walk(tmp_path)
        walk.start.settings = Settings(keep_chats=False)
        prompts = walk.run("why", "/server", answer, "and then?")
        assert f"{chat_log.LEAVE_UNKEPT} [y/N] " in prompts
        assert len(walk.start.asked) == 2
        assert len(walk.opened) == 1

    def test_y_leaves(self, tmp_path) -> None:
        walk = Walk(tmp_path)
        walk.start.settings = Settings(keep_chats=False)
        walk.run("why", "/server", "y", "how")
        assert [asked[0] for asked in walk.opened[SERVER].asked] == ["how"]

    def test_a_chat_whose_save_failed_asks_and_is_not_called_kept(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        """The chat of the next place said that such a chat is kept."""
        walk = Walk(tmp_path)

        def full(_chat: object) -> None:
            raise OSError("Read-only file system")

        monkeypatch.setattr(walk.start.store, "save", full)
        prompts = walk.run("why", "/server", "y")
        assert f"{chat_log.LEAVE_UNKEPT} [y/N] " in prompts
        told = capsys.readouterr().err
        assert f"Reading {HOST}.\n" in told
        assert "is kept" not in told

    def test_a_chat_with_no_turn_leaves_at_once(self, tmp_path) -> None:
        walk = Walk(tmp_path)
        walk.start.settings = Settings(keep_chats=False)
        assert chat_log.LEAVE_UNKEPT not in "".join(walk.run("/server"))
        assert SERVER in walk.opened


class TestTheProgramRunsOneChatAfterAnother:
    """`chat.run` starts the next app, and ends with the code of the last one."""

    @staticmethod
    def _apps(monkeypatch, walk: Walk, *ends: object) -> list[dict]:
        """Give each window the next of *ends*, and record what it was given."""
        from ish.interfaces.cli import chat

        given: list[dict] = []
        left = list(ends)

        def window(session, **kw) -> object:
            given.append({"session": session, **kw})
            kw["saved"].add(f"chat {len(given)}")
            return left.pop(0)

        monkeypatch.setattr(chat, "in_a_window", window)
        monkeypatch.setattr("ish.interfaces.cli.main.sys.stderr.isatty", lambda: True)
        return given

    @staticmethod
    def _run(walk: Walk, **given) -> int:
        from ish.interfaces.cli import chat

        return chat.run(
            walk.start,
            Settings(color="never"),
            full=False,
            terminal=True,
            tree=walk.folder / "app",
            follow_up="ish chat --continue",
            places=walk.places,
            **given,
        )

    def test_the_question_of_the_line_goes_to_the_first_window_alone(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        walk = Walk(tmp_path)
        docs = walk._spot(str(tmp_path / "docs"))
        there = walk._spot(SERVER)
        carried = Carried(text="half a question")
        monkeypatch.chdir(tmp_path / "app")
        refresh = object()
        given = self._apps(
            monkeypatch,
            walk,
            Switch(Opened(there), carried),
            Switch(Opened(docs, {"type": ["doc"]}, refresh)),
            130,
        )
        assert self._run(walk, question="why", narrowing={"under": "src"}) == 130
        assert [one["session"] for one in given] == [walk.start, there, docs]
        assert [one["question"] for one in given] == ["why", "", ""]
        assert [one["tree"] for one in given] == [
            tmp_path / "app",
            None,
            tmp_path / "docs",
        ]
        assert [one["narrowing"] for one in given] == [
            {"under": "src"},
            {},
            {"type": ["doc"]},
        ]
        assert given[1]["carried"] == carried
        assert given[2]["refresher"] is refresh
        told = capsys.readouterr().err
        assert "Continue later: ish chat --continue\n" in told
        assert "Continue later: ish remote chat --continue\n" in told
        assert "Continue later: ish chat --continue ../docs\n" in told
        assert "secret" not in told

    def test_a_window_with_one_place_runs_once(self, tmp_path, monkeypatch) -> None:
        from ish.interfaces.cli import chat

        walk = Walk(tmp_path)
        given = self._apps(monkeypatch, walk, 0)
        assert chat.run(walk.start, Settings(), full=False, terminal=True) == 0
        assert given[0]["places"] is None

    def test_a_place_that_kept_no_turn_names_no_line(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.cli import chat

        walk = Walk(tmp_path)
        self._apps(monkeypatch, walk)
        there = walk._spot(SERVER)
        ends: list[object] = [Switch(Opened(there)), 0]
        monkeypatch.setattr(chat, "in_a_window", lambda session, **kw: ends.pop(0))
        assert self._run(walk) == 0
        assert "Continue later" not in capsys.readouterr().err

    def test_the_window_hands_its_switch_on(self, monkeypatch, tmp_path) -> None:
        from ish.interfaces.cli import chat

        walk = Walk(tmp_path)
        switch = Switch(Opened(walk.start))
        given: list[dict] = []

        class Window:
            theme_failure = ""
            return_code = 0

            def __init__(self, session, **kw) -> None:
                given.append(kw)

            def run(self) -> object:
                return switch

        monkeypatch.setattr("ish.interfaces.tui.chat.ChatApp", Window)
        carried = Carried(text="half")
        ended = chat.in_a_window(
            walk.start, brief=False, places=walk.places, carried=carried
        )
        assert ended is switch
        assert given[0]["places"] is walk.places
        assert given[0]["carried"] is carried

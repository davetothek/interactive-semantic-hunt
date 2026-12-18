"""Test the loop of `ish chat`: the questions, the commands, and the failures."""

import logging
from pathlib import Path

import pytest

from ish.application.answer import SEARCHING, Answer, AnswerPart, AnswerStep
from ish.application.files import Files
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.interfaces.cli.chat import HELP, PROMPT, converse
from ish.interfaces.copies import NO_TEXT, Opening, opening
from ish.interfaces.python.api import Reach
from ish.settings import Settings

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """A session that answers each question from one chunk, and records it."""

    def __init__(self, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.asked: list[tuple[str, bool, object]] = []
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

    def ask(
        self, question, *, on_step=None, brief=False, reading=None, on_block=None
    ) -> Answer:
        self.asked.append((question, brief, reading))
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

    def query_for(self, question: str, history: str) -> str:
        self.queried.append((question, history))
        if self.query_failure is not None:
            raise self.query_failure
        return f"the watchdog: {question}"

    def link(self, chunk: Chunk) -> str:
        return "https://docs.example.invalid/tree/docs/boot.md#L1-3"

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def text_of(self, chunk: Chunk) -> str | None:
        return self.texts.get(chunk)

    # A session of a server opens a copy of the text. A tree here opens its file.
    remote = True

    def opening(self, chunk: Chunk, sent: str | None = None) -> Opening:
        return opening(chunk, remote=self.remote, text=self.text_of(chunk))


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
            ("/mo", "/mo", ["/more"]),
            (
                "/",
                "/",
                [
                    "/more",
                    "/sources",
                    "/open",
                    "/new",
                    "/chats",
                    "/resume",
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
        for state in range(10):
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
    def _open(self, monkeypatch, *typed, link: str | None = None) -> list:
        session = Session()
        if link is not None:
            monkeypatch.setattr(session, "link", lambda chunk: link)
        ran: list = []
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, *typed)
        return ran

    def test_a_source_of_this_machine_opens_in_the_editor(self, monkeypatch) -> None:
        monkeypatch.setenv("EDITOR", "nvim -R")
        monkeypatch.delenv("VISUAL", raising=False)
        ran = self._open(
            monkeypatch, "why", "/open 1", link="file:///srv/docs/boot%20page.md#L1-3"
        )
        assert ran == [["nvim", "-R", "+1", "/srv/docs/boot page.md"]]

    def test_visual_wins_over_editor(self, monkeypatch) -> None:
        monkeypatch.setenv("EDITOR", "vi")
        monkeypatch.setenv("VISUAL", "code -g")
        ran = self._open(monkeypatch, "why", "/open 1", link="file:///srv/a.md")
        assert ran == [["code", "-g", "+1", "/srv/a.md"]]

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

    def test_a_file_of_its_own_program_shows_its_link(
        self, monkeypatch, capsys
    ) -> None:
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
        monkeypatch.setattr("subprocess.run", lambda argv, check: ran.append(argv))
        _chat(session, "why", "/open 1")
        assert ran == []
        assert capsys.readouterr().out.endswith(URL + "\n\n")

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

    def test_an_editor_that_cannot_start(self, monkeypatch, caplog) -> None:
        monkeypatch.setenv("EDITOR", "no-such-editor-EXAMPLE")
        monkeypatch.delenv("VISUAL", raising=False)

        def fail(argv, check):
            raise FileNotFoundError("no-such-editor-EXAMPLE")

        session = Session()
        monkeypatch.setattr(session, "link", lambda chunk: "file:///srv/a.md")
        monkeypatch.setattr("subprocess.run", fail)
        assert _chat(session, "why", "/open 1") == 0
        assert "Cannot start no-such-editor-EXAMPLE" in caplog.text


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
        from ish.interfaces.cli.chat import for_chat

        chosen = for_chat(Settings(prompt_cache="5m", chat_prompt_cache="off"))
        assert chosen.prompt_cache == "off"


class TestACompactingChat:
    def test_a_chat_compacts_at_its_own_size(self) -> None:
        from ish.interfaces.cli.chat import for_chat

        chosen = for_chat(Settings(autocompact=0, chat_autocompact=200_000))
        assert chosen.autocompact == 200_000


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
        assert given[0].title == ASKED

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
        # The busy line clears its row, so the line starts a row of its own.
        assert capsys.readouterr().err.endswith(f"\x1b[2KContinue later: {follow_up}\n")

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

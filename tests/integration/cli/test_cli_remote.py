"""Run `ish remote search` and `ish remote ask` against a real server."""

import logging

import pytest

from ish import bootstrap
from ish.application.ports.language_model import Passage, Reply
from ish.interfaces.cli import remote as program
from ish.interfaces.cli import run
from ish.interfaces.cli.args import installed_version
from ish.interfaces.protocol import Tool
from ish.settings import (
    CONFIG_FILENAME,
    MCP_TOKEN_ENV_VAR,
    REMOTE_ENV_VAR,
    Settings,
    user_config_path,
)
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_ask import FakeModel, _model
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running

QUESTION = "what does the watchdog do"
ANSWER = "The watchdog resets the board [^1]."

# A server nothing listens on. A run that reaches for it fails.
NOWHERE = "http://127.0.0.1:9/mcp"

FIRST = "[1.00] docs/boot.md:1-3  document  Watchdog"


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]


def _user_config(text: str) -> None:
    """Write the config file of the user, which the test isolates."""
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _names_the_server(served: Served) -> str:
    return f"ish {installed_version()} · server 0 at {served.host}"


class Silent:
    """A model that fails the test when a command asks it."""

    model_name = "silent"

    def answer(self, question, sources, conversation=""):
        raise AssertionError("the command asked the model")

    def step(self, question, sources, *_given, on_block=None, conversation="", **_rest):
        # A model that asks for no further search answers at once.
        named = {"conversation": conversation}
        if on_block is not None:
            named["on_block"] = on_block
        return self.answer(question, sources, **named)


class TestSearch:
    def test_it_prints_the_lines_of_the_server(self, served: Served, capsys) -> None:
        assert run(["remote", "search", "watchdog"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert lines[0] == FIRST
        assert len(lines) == 2

    def test_stderr_names_the_server_that_answered(
        self, served: Served, capsys
    ) -> None:
        assert run(["remote", "search", "watchdog"]) == 0
        assert capsys.readouterr().err == f"{_names_the_server(served)}\n"

    def test_it_asks_with_the_limit_and_the_format_of_this_machine(
        self, served: Served
    ) -> None:
        assert run(["remote", "search", "watchdog"]) == 0
        arguments = {"query": "watchdog", "limit": Settings().limit, "format": "plain"}
        assert served.calls == [("search_code", arguments)]

    def test_the_limit_and_the_format_travel(self, served: Served, capsys) -> None:
        argv = ["remote", "search", "watchdog", "--limit", "1", "--format", "grep"]
        assert run(argv) == 0
        assert capsys.readouterr().out == "docs/boot.md:1:1:[1.00] document  Watchdog\n"

    def test_a_filter_on_the_line_travels(self, served: Served, capsys) -> None:
        argv = ["remote", "search", "watchdog", "--under", "docs", "--type", "doc"]
        assert run([*argv, "--lang", "markdown"]) == 0
        (_name, arguments) = served.calls[0]
        assert (arguments["lang"], arguments["under"], arguments["type"]) == (
            ["markdown"],
            "docs",
            ["doc"],
        )
        assert capsys.readouterr().out.splitlines()[0] == FIRST

    def test_a_language_this_machine_does_not_know_travels(
        self, served: Served, capsys
    ) -> None:
        # The server knows the languages of its tree. This machine has no list.
        assert run(["remote", "search", "watchdog", "--lang", "klingon"]) == 0
        assert served.calls[0][1]["lang"] == ["klingon"]
        assert capsys.readouterr().out == ""

    def test_a_filter_of_this_machine_stays_here(
        self, served: Served, tmp_path, monkeypatch
    ) -> None:
        # A filter in the environment or a config file is for a local tree.
        monkeypatch.setenv("ISH_UNDER", "src")
        (tmp_path / CONFIG_FILENAME).write_text('type = ["test"]\n')
        assert run(["remote", "search", "watchdog"]) == 0
        (_name, arguments) = served.calls[0]
        assert "under" not in arguments
        assert "type" not in arguments

    def test_nothing_found_prints_nothing(self, served: Served, capsys) -> None:
        assert run(["remote", "search", "watchdog", "--type", "test"]) == 0
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == f"{_names_the_server(served)}\n"

    def test_an_option_may_stand_before_the_query(self, served: Served, capsys) -> None:
        assert run(["remote", "search", "--limit", "1", "watchdog"]) == 0
        assert capsys.readouterr().out == f"{FIRST}\n"

    def test_color_always_greys_the_line_about_the_server(
        self, served: Served, capsys
    ) -> None:
        assert run(["remote", "search", "watchdog", "--color", "always"]) == 0
        captured = capsys.readouterr()
        assert captured.err.startswith("\x1b[")
        assert "\x1b[" not in captured.out


class TestWhichServer:
    def test_the_url_option_wins_over_the_environment(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv(REMOTE_ENV_VAR, NOWHERE)
        assert run(["remote", "search", "watchdog", "--url", served.url]) == 0
        assert capsys.readouterr().out.splitlines()[0] == FIRST

    def test_the_environment_wins_over_the_user_config_file(
        self, served: Served, capsys
    ) -> None:
        _user_config(f'remote = "{NOWHERE}"\n')
        assert run(["remote", "search", "watchdog"]) == 0
        assert capsys.readouterr().out.splitlines()[0] == FIRST

    def test_the_user_config_file_names_the_server(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        monkeypatch.delenv(REMOTE_ENV_VAR)
        _user_config(f'remote = "{served.url}"\n')
        assert run(["remote", "search", "watchdog"]) == 0
        assert capsys.readouterr().out.splitlines()[0] == FIRST

    def test_a_named_config_file_names_the_server(
        self, served: Served, tmp_path, monkeypatch, capsys
    ) -> None:
        monkeypatch.delenv(REMOTE_ENV_VAR)
        named = tmp_path / "docs.toml"
        named.write_text(f'remote = "{served.url}"\n')
        assert run(["remote", "search", "watchdog", "--config", str(named)]) == 0
        assert capsys.readouterr().out.splitlines()[0] == FIRST


class TestAFileInATreeNamesNoServer:
    """A tree that names the server would choose where the token goes."""

    def test_the_file_is_named_and_no_request_is_sent(
        self, served: Served, tmp_path, monkeypatch, caplog
    ) -> None:
        monkeypatch.delenv(REMOTE_ENV_VAR)
        project = tmp_path / CONFIG_FILENAME
        project.write_text(f'remote = "{served.url}"\n')
        assert run(["remote", "search", "watchdog"]) == 1
        warnings = [
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        ]
        assert warnings == [
            f"Ignore remote in {project}. A file in a tree may not set such an "
            f"option. Put it in the config file of the user, {user_config_path()}.",
            f"Ignore remote in {project}. A file in a tree does not name a server. "
            f"Give --url, set {REMOTE_ENV_VAR}, or set remote in {user_config_path()}.",
        ]
        assert _errors(caplog) == [
            "No server is set. Give --url URL, or set ISH_REMOTE."
        ]
        assert served.calls == []

    def test_a_file_above_the_tree_names_no_server_either(
        self, served: Served, tmp_path, monkeypatch, caplog
    ) -> None:
        monkeypatch.delenv(REMOTE_ENV_VAR)
        (tmp_path / CONFIG_FILENAME).write_text(f'remote = "{served.url}"\n')
        below = tmp_path / "docs"
        below.mkdir()
        monkeypatch.chdir(below)
        assert run(["remote", "search", "watchdog"]) == 1
        assert served.calls == []

    def test_the_other_options_of_the_file_still_apply(
        self, served: Served, tmp_path, capsys
    ) -> None:
        (tmp_path / CONFIG_FILENAME).write_text(f'remote = "{NOWHERE}"\nlimit = 1\n')
        assert run(["remote", "search", "watchdog"]) == 0
        assert capsys.readouterr().out.splitlines() == [FIRST]


class TestAsk:
    def test_the_model_of_this_machine_answers_from_the_server(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        model = FakeModel()
        _model(monkeypatch, model)
        assert run(["remote", "ask", QUESTION]) == 0
        assert model.questions == [QUESTION]
        assert served.calls == [("sources", {"query": QUESTION, "limit": 10})]
        heading, answer, sources_heading, source = [
            block.strip() for block in capsys.readouterr().out.split("\n\n")
        ]
        assert heading == f"# {QUESTION}"
        assert answer == ANSWER
        assert sources_heading == "## Sources"
        link, about, where = source.split("\n")
        # The server gives the link and the type. No file of this machine does.
        assert link == (
            "[^1]: [boot.md:1-3](https://docs.example.invalid/tree/docs/boot.md#L1-3)"
        )
        assert about.strip() == "doc · Watchdog"
        assert where.strip() == "docs/"

    def test_a_server_with_no_model_and_no_api_key_serves_the_answer(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        assert "ask" not in served.tool_names()
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", QUESTION]) == 0
        assert [name for name, _ in served.calls] == ["sources"]
        assert ANSWER in capsys.readouterr().out

    def test_stderr_ends_with_the_table_and_names_the_server(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", QUESTION]) == 0
        lines = capsys.readouterr().err.splitlines()
        assert lines[0] == ""
        assert lines[1].split() == ["stage", "time", "model", "in", "out"]
        assert any(line.startswith("answer ") for line in lines)
        assert lines[-2:] == ["", _names_the_server(served)]

    def test_brief_prints_the_short_answer_alone(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        kinds: list[bool] = []

        def build(settings, *, brief=False, **_):
            kinds.append(brief)
            return FakeModel()

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        assert run(["remote", "ask", QUESTION, "--brief"]) == 0
        assert capsys.readouterr().out == "The watchdog resets the board.\n"
        assert kinds == [True]

    def test_an_uncovered_question_exits_two(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel(covered=False))
        assert run(["remote", "ask", QUESTION]) == 2
        assert capsys.readouterr().out.startswith(f"# {QUESTION}\n")

    def test_a_search_that_finds_nothing_asks_no_model(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, Silent())
        assert run(["remote", "ask", QUESTION, "--type", "test"]) == 2
        assert [name for name, _arguments in served.calls] == ["sources"]
        assert ANSWER not in capsys.readouterr().out

    def test_a_filter_on_the_line_travels(self, served: Served, monkeypatch) -> None:
        _model(monkeypatch, FakeModel())
        argv = ["remote", "ask", QUESTION, "--under", "docs", "--type", "doc"]
        assert run([*argv, "--lang", "markdown"]) == 0
        assert served.calls == [
            (
                "sources",
                {
                    "query": QUESTION,
                    "limit": 10,
                    "lang": ["markdown"],
                    "under": "docs",
                    "type": ["doc"],
                },
            )
        ]

    def test_a_follow_up_search_goes_to_the_server(
        self, served: Served, monkeypatch
    ) -> None:
        notes: list[str] = []

        class Recorder:
            def show(self, text: str) -> None:
                pass

            def note(self, text: str) -> None:
                notes.append(text)

            def stop(self) -> None:
                pass

        class Agent:
            model_name = "agent"

            def step(self, question, sources, searched, turns_left, conversation=""):
                if not searched and turns_left:
                    return Reply(passages=(), covered=False, searches=("the sky",))
                return Reply(passages=(Passage("Found.", ("1",)),), covered=True)

        monkeypatch.setattr(program, "Ticker", Recorder)
        _model(monkeypatch, Agent())
        # The test is about the searches a model asks for. The check of the
        # claims and the challenge each add turns of their own.
        alone = ["--no-check-claims", "--no-challenge"]
        assert run(["remote", "ask", QUESTION, *alone, "--ask-turns", "2"]) == 0
        assert [arguments["query"] for _name, arguments in served.calls] == [
            QUESTION,
            "the sky",
        ]
        assert notes == ["Searching again: the sky"]

    def test_ctrl_c_exits_130_with_no_traceback(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        class Interrupted:
            model_name = "interrupted"

            def answer(self, question, sources, conversation=""):
                raise KeyboardInterrupt

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

        _model(monkeypatch, Interrupted())
        assert run(["remote", "ask", QUESTION]) == 130
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.endswith("ish: interrupted\n")
        assert "Traceback" not in captured.err


class TestTheModelOfThisMachine:
    """The machine that asks decides which model reads the text of a server."""

    def test_no_language_model_refuses_before_any_request(
        self, served: Served, capsys, caplog
    ) -> None:
        assert run(["remote", "ask", QUESTION]) == 1
        assert _errors(caplog) == [
            "No language model is set. Set language_model to answer questions."
        ]
        assert served.calls == []
        assert capsys.readouterr().out == ""

    def test_a_model_the_allowlist_does_not_name_refuses_before_any_request(
        self, served: Served, capsys, caplog
    ) -> None:
        argv = ["remote", "ask", QUESTION, "--language-model", "claude-cli"]
        assert run(argv) == 1
        (error,) = _errors(caplog)
        assert error.startswith("Language model 'claude-cli' is not allowed.")
        assert "allowed_language_models" in error
        assert served.calls == []
        assert capsys.readouterr().out == ""


class TestALongTextOfAPerson:
    """A person pastes a log into a question, and asks for every result.

    A server bounds a call. The bound leaves room for both, and a text
    past it gets an answer that a person can act on.
    """

    LOG = "10:02:11 WARNING boot.watchdog: the watchdog resets the board\n"
    REFUSED = (
        "The query or question holds 36000 characters. "
        "This server takes at most 32000. Send a shorter one."
    )

    @staticmethod
    def _typed(monkeypatch, *lines: str) -> None:
        left = list(lines)
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: left.pop(0) if left else (_ for _ in ()).throw(EOFError()),
        )

    def test_a_question_that_holds_a_log_is_answered(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", f"{QUESTION}\n{self.LOG * 500}"]) == 0
        assert "The watchdog resets the board" in capsys.readouterr().out

    def test_a_search_for_a_log_with_a_large_limit(
        self, served: Served, capsys
    ) -> None:
        argv = ["remote", "search", self.LOG * 500, "--limit", "5000"]
        assert run(argv) == 0
        assert len(capsys.readouterr().out.splitlines()) == 2

    @pytest.mark.parametrize("command", ["search", "ask"])
    def test_a_text_past_the_bound_says_what_to_do(
        self, served: Served, monkeypatch, caplog, command: str
    ) -> None:
        _model(monkeypatch, Silent())
        assert run(["remote", command, "x" * 36_000]) == 1
        # The server runs in this process, so its own line comes first.
        assert _errors(caplog)[-1] == self.REFUSED

    def test_a_limit_past_the_bound_says_what_the_most_is(
        self, served: Served, caplog
    ) -> None:
        assert run(["remote", "search", "watchdog", "--limit", "5001"]) == 1
        assert _errors(caplog)[-1] == (
            "The limit is 5001 results. "
            "This server gives from 1 to 5000 for one search."
        )

    def test_a_chat_answers_two_logs_and_goes_on_past_a_refusal(
        self, served: Served, monkeypatch, capsys, caplog
    ) -> None:
        _model(monkeypatch, FakeModel())
        logs = [f"{QUESTION} {self.LOG.strip() * 400}", f"why {self.LOG.strip() * 400}"]
        self._typed(monkeypatch, *logs, "x" * 36_000, QUESTION)
        assert run(["remote", "chat"]) == 0
        out = capsys.readouterr().out
        assert out.count("The watchdog resets the board [1].") == 3
        # The model of the test writes "watchdog" before the question.
        assert _errors(caplog)[-1] == self.REFUSED.replace("36000", "36009")

    def test_a_tool_on_stdio_that_reads_the_server_gives_the_text(
        self, served: Served, monkeypatch
    ) -> None:
        from ish.interfaces.mcp.remote import RemoteTools
        from ish.settings import load_settings

        _model(monkeypatch, FakeModel())
        tools = RemoteTools(load_settings({}, start=user_config_path().parent))
        named = {tool.name: tool.handler for tool in tools.tools()}
        for name, argument in (("ask", "question"), ("chat", "question")):
            assert "resets the board" in named[name]({argument: self.LOG * 500})
            with pytest.raises(Exception, match="at most 32000") as failed:
                named[name]({argument: "x" * 36_000})
            assert str(failed.value) == self.REFUSED
        with pytest.raises(Exception, match="at most 32000") as failed:
            named["search_code"]({"query": "x" * 36_000})
        assert str(failed.value) == self.REFUSED


class TestFailures:
    """Each failure is one line on stderr and exit 1, with stdout empty."""

    @pytest.mark.parametrize("command", [["search", "watchdog"], ["ask", QUESTION]])
    def test_no_token(
        self, command: list[str], served: Served, monkeypatch, capsys, caplog
    ) -> None:
        _model(monkeypatch, Silent())
        monkeypatch.delenv(MCP_TOKEN_ENV_VAR)
        assert run(["remote", *command]) == 1
        assert _errors(caplog) == [
            f"Set {MCP_TOKEN_ENV_VAR} to the token of {served.url}, "
            "or run: ish remote login"
        ]
        assert served.calls == []
        assert capsys.readouterr().out == ""

    def test_a_token_the_server_refuses(
        self, served: Served, monkeypatch, capsys, caplog
    ) -> None:
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, "wrong-token-EXAMPLE")
        assert run(["remote", "search", "watchdog"]) == 1
        assert _errors(caplog) == [
            f"{served.url} refused the token in {MCP_TOKEN_ENV_VAR}."
        ]
        assert "wrong-token-EXAMPLE" not in caplog.text
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("command", [["search", "watchdog"], ["ask", QUESTION]])
    def test_a_server_nothing_reaches(
        self, command: list[str], served: Served, monkeypatch, capsys, caplog
    ) -> None:
        _model(monkeypatch, Silent())
        assert run(["remote", *command, "--url", NOWHERE]) == 1
        (error,) = _errors(caplog)
        assert error.startswith(f"Cannot reach {NOWHERE}: ")
        assert capsys.readouterr().out == ""

    def test_a_server_with_no_sources_tool(self, monkeypatch, capsys, caplog) -> None:
        old = Running([Tool("hello", "Say hello.", {"type": "object"}, lambda a: "hi")])
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
        _model(monkeypatch, Silent())
        try:
            code = run(["remote", "ask", QUESTION, "--url", f"{old.url}/mcp"])
        finally:
            old.close()
        assert code == 1
        (error,) = _errors(caplog)
        assert error.endswith("has no sources tool. Update ish on the server.")
        assert capsys.readouterr().out == ""

    def test_verbose_adds_the_traceback(self, served: Served, capsys) -> None:
        assert run(["remote", "search", "watchdog", "--url", NOWHERE, "-vv"]) == 1
        assert "Traceback" in capsys.readouterr().err


class TestChat:
    """`ish remote chat` gets chunks from the server and answers here."""

    def test_a_terminal_gets_the_chat_of_the_tui(
        self, served: Served, monkeypatch
    ) -> None:
        from ish.interfaces.cli import chat

        opened: list[dict] = []
        monkeypatch.setattr(chat, "on_a_terminal", lambda: True)
        monkeypatch.setattr(
            chat,
            "in_a_window",
            lambda session, **kw: opened.append({"session": session, **kw}) or 0,
        )
        assert run(["remote", "chat", "--label", "specs"]) == 0
        # The window gets the session of the server, which shows its texts.
        assert type(opened[0]["session"]).__name__ == "RemoteIsh"
        assert tuple(opened[0]["narrowing"]["label"]) == ("specs",)

    def test_a_chat_with_the_server(self, served: Served, monkeypatch, capsys) -> None:
        model = FakeModel()
        _model(monkeypatch, model)
        left = [QUESTION, "/more"]
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: left.pop(0) if left else (_ for _ in ()).throw(EOFError()),
        )
        assert run(["remote", "chat"]) == 0
        out = capsys.readouterr().out
        assert "The watchdog resets the board [1]." in out
        assert f"# {QUESTION}\n" in out
        # /more reads what the answer read: no second call to the server.
        assert [name for name, _ in served.calls] == ["sources"]
        assert len(model.questions) == 2

    def test_a_filter_of_the_line_narrows_every_question(
        self, served: Served, monkeypatch
    ) -> None:
        """A follow-up searches for a query the model writes, with no filter word."""
        _model(monkeypatch, FakeModel())
        left = [QUESTION, "and the reset?"]
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: left.pop(0) if left else (_ for _ in ()).throw(EOFError()),
        )
        assert run(["remote", "chat", "--label", "specs", "--type", "doc"]) == 0
        searched = [args for name, args in served.calls if name == "sources"]
        assert len(searched) == 2
        for arguments in searched:
            assert arguments["label"] == ["specs"]
            assert arguments["type"] == ["doc"]

    def test_a_chat_keeps_the_cache_of_a_chat(
        self, served: Served, monkeypatch
    ) -> None:
        from ish import bootstrap

        built: list = []

        def build(settings, **_):
            built.append(settings.prompt_cache)
            return FakeModel()

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        monkeypatch.setattr(
            "builtins.input", lambda prompt: (_ for _ in ()).throw(EOFError())
        )
        assert run(["remote", "chat"]) == 0
        assert built and set(built) == {"1h"}

    def test_a_server_that_cannot_be_named(self, tmp_path, monkeypatch, caplog) -> None:
        monkeypatch.chdir(tmp_path)
        assert run(["remote", "chat", "--url", "ftp://docs.example.invalid/mcp"]) == 1
        assert "not an http or https URL" in caplog.text


class TestAnAskOfAServerGoesOnAsAChat:
    """`ish remote ask` keeps its answer, and `ish remote chat --continue` goes on."""

    def test_the_kept_text_shows_and_the_follow_up_reads_it(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        import sys

        model = FakeModel()
        _model(monkeypatch, model)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        assert run(["remote", "ask", QUESTION, "--color", "never"]) == 0
        assert capsys.readouterr().err.endswith(
            "\nFollow up: ish remote chat --continue\n"
        )
        [kept] = bootstrap.build_chat_store(Settings()).chats()
        assert [t.question for t in kept.turns] == [QUESTION]
        left = ["and how often?"]
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: left.pop(0) if left else (_ for _ in ()).throw(EOFError()),
        )
        assert run(["remote", "chat", "--continue"]) == 0
        out, err = capsys.readouterr()
        assert out.startswith(f"{kept.turns[0].answer}\n")
        assert f"Going on with: {QUESTION}" in err
        first, second = model.questions
        assert first == QUESTION
        assert f"Q: {QUESTION}\nA: The watchdog resets the board" in second
        assert second.endswith("Question: and how often?")

    def test_a_server_of_the_line_is_named_in_the_follow_up_line(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        """The line works as it is pasted, with no variable that names the server."""
        import sys

        _model(monkeypatch, FakeModel())
        monkeypatch.delenv(REMOTE_ENV_VAR)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        argv = ["remote", "ask", QUESTION, "--url", served.url, "--color", "never"]
        assert run(argv) == 0
        assert capsys.readouterr().err.endswith(
            f"\nFollow up: ish remote chat --continue --url {served.url}\n"
        )

    def test_a_chat_of_the_server_names_the_server(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        import sys

        _model(monkeypatch, FakeModel())
        monkeypatch.delenv(REMOTE_ENV_VAR)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        left = [QUESTION]
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: left.pop(0) if left else (_ for _ in ()).throw(EOFError()),
        )
        argv = ["remote", "chat", "--continue", "--url", served.url]
        assert run([*argv, "--color", "never"]) == 0
        err = capsys.readouterr().err
        assert "No chat of this server is kept. A new chat starts." in err
        assert err.endswith(
            f"Continue later: ish remote chat --continue --url {served.url}\n"
        )

    def test_a_pipe_gets_no_follow_up_line(
        self, served: Served, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", QUESTION]) == 0
        assert "Follow up" not in capsys.readouterr().err


NOTE = "The tree of the server has no index. This answer reads the sources beside it."


@pytest.fixture()
def partial(served: Served, monkeypatch) -> Served:
    """Make the server answer as for a tree with no index, from the sources beside."""
    from ish.interfaces.mcp import server as server_module
    from ish.interfaces.python.session import Reach

    reading = server_module.IshTools._reading

    def beside(self, root):
        session, _reach = reading(self, root)
        return session, Reach(missing=NOTE, beside=True)

    monkeypatch.setattr(server_module.IshTools, "_reading", beside)
    return served


class TestThePartialAnswerOfAServer:
    """A server sends the text of a partial answer, and ish remote shows it."""

    def test_ask_shows_the_note_and_exits_three(
        self, partial: Served, monkeypatch, capsys, caplog
    ) -> None:
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", QUESTION]) == 3
        assert ANSWER in capsys.readouterr().out
        assert NOTE in caplog.text

    def test_the_age_of_an_index_is_no_partial_answer(
        self, served: Served, monkeypatch, capsys, caplog
    ) -> None:
        from ish.application.freshness import Freshness, State
        from ish.interfaces.mcp import server as server_module
        from ish.interfaces.python.session import Reach

        reading, aged = (
            server_module.IshTools._reading,
            "The index was checked 3 h ago.",
        )
        old = Freshness(State.BEHIND, aged)
        monkeypatch.setattr(
            server_module.IshTools,
            "_reading",
            lambda self, root: (reading(self, root)[0], Reach(freshness=old)),
        )
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", QUESTION]) == 0
        assert ANSWER in capsys.readouterr().out
        assert aged in caplog.text

    def test_ask_of_a_server_that_sends_no_note_shows_none(
        self, served: Served, monkeypatch, capsys, caplog
    ) -> None:
        _model(monkeypatch, FakeModel())
        assert run(["remote", "ask", QUESTION]) == 0
        assert "sources beside" not in caplog.text

    @pytest.mark.parametrize(("fixture", "shown"), [("partial", 1), ("served", 0)])
    def test_chat_shows_the_note_once(
        self, fixture: str, shown: int, request, monkeypatch, caplog
    ) -> None:
        request.getfixturevalue(fixture)
        _model(monkeypatch, FakeModel())
        left = [QUESTION, "and then?"]
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: left.pop(0) if left else (_ for _ in ()).throw(EOFError()),
        )
        assert run(["remote", "chat"]) == 0
        assert caplog.text.count(NOTE) == shown


class TestAnAnswerOfAServerReadsNoFileHere:
    """A chunk of a server holds the path of the server, not a path of this disk."""

    def test_a_file_here_of_the_same_path_is_not_read(
        self, served: Served, tmp_path, monkeypatch, capsys
    ) -> None:
        local = tmp_path / "docs"
        local.mkdir()
        (local / "boot.md").write_text("# Watchdog\n\nLOCAL COPY of the watchdog.\n")
        read: list[str] = []

        class Reading(FakeModel):
            def answer(self, question, sources, on_block=None, conversation=""):
                read.extend(source.text for source in sources)
                return super().answer(question, sources, on_block, conversation)

        _model(monkeypatch, Reading())
        assert run(["remote", "ask", QUESTION]) == 0
        assert any("The watchdog resets the board." in text for text in read)
        assert not any("LOCAL COPY" in text for text in read)
        assert "LOCAL COPY" not in capsys.readouterr().out

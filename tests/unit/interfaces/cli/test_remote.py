"""Test the line of `ish remote`: its commands, its options, and its errors."""

import io
import json
import logging

import pytest

from ish import bootstrap
from ish.application.ports.chunk_source import ChunkSourceError
from ish.interfaces.cli import remote as remote_program
from ish.interfaces.cli import run
from ish.interfaces.cli.remote import OPTIONS, build_parser
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import CONFIG_FILENAME, REMOTE_ENV_VAR, user_config_path

# A server nothing listens on. A line that is refused never reaches for it.
NOWHERE = "http://127.0.0.1:9/mcp"

USE = (
    "Use: ish remote search QUERY, ish remote ask QUESTION, ish remote chat, "
    "ish remote list, ish remote mcp, ish remote login, or ish remote logout"
)
NO_SERVER = "No server is set. Give --url URL, or set ISH_REMOTE."


@pytest.fixture()
def nowhere(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REMOTE_ENV_VAR, NOWHERE)
    monkeypatch.chdir(tmp_path)


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]


class TestNoServer:
    @pytest.mark.parametrize(
        "line", [[], ["search", "watchdog"], ["ask", "what does the watchdog do"]]
    )
    def test_the_error_shows_the_option_and_the_variable(
        self, line: list[str], tmp_path, monkeypatch, caplog
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert run(["remote", *line]) == 1
        assert _errors(caplog) == [NO_SERVER]


class TestAUrlWithAPassword:
    """No line of a run shows a password that the URL of the server holds."""

    PASSWORD = "hunter2-EXAMPLE"

    @pytest.mark.parametrize("detail", [[], ["-vv"]])
    @pytest.mark.parametrize("command", [["search", "watchdog"], ["ask", "why"]])
    def test_the_run_stops_and_shows_no_password(
        self, command: list[str], detail: list[str], tmp_path, monkeypatch, capsys
    ) -> None:
        monkeypatch.chdir(tmp_path)
        url = f"https://reader:{self.PASSWORD}@docs.example.invalid/mcp"
        assert run(["remote", *command, "--url", url, *detail]) == 1
        shown = capsys.readouterr()
        assert shown.out == ""
        assert "holds a user name or a password" in shown.err
        assert self.PASSWORD not in shown.err

    def test_a_password_from_the_environment_stays_out_of_the_log(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        monkeypatch.chdir(tmp_path)
        url = f"https://reader:{self.PASSWORD}@docs.example.invalid/mcp"
        monkeypatch.setenv(REMOTE_ENV_VAR, url)
        assert run(["remote", "search", "watchdog", "-vv"]) == 1
        assert self.PASSWORD not in caplog.text


class TestTheCommand:
    def test_the_bare_command_names_its_commands(self, nowhere, caplog) -> None:
        assert run(["remote"]) == 1
        assert _errors(caplog) == [f"ish remote needs a command. {USE}"]

    def test_a_query_with_no_command_shows_ish_remote_search(
        self, nowhere, caplog
    ) -> None:
        assert run(["remote", "watchdog"]) == 1
        assert _errors(caplog) == [f"'watchdog' is not a command of ish remote. {USE}"]

    def test_a_word_that_is_no_command_comes_before_the_server(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        # The line is wrong with a server or with none, so say that first.
        monkeypatch.chdir(tmp_path)
        assert run(["remote", "watchdog"]) == 1
        assert _errors(caplog) == [f"'watchdog' is not a command of ish remote. {USE}"]

    @pytest.mark.parametrize(
        ("command", "text"), [("search", "query"), ("ask", "question")]
    )
    def test_a_command_needs_its_text(
        self, command: str, text: str, nowhere, caplog
    ) -> None:
        assert run(["remote", command]) == 1
        assert run(["remote", command, " "]) == 1
        assert _errors(caplog) == [f"ish remote {command} needs a {text}."] * 2

    @pytest.mark.parametrize(
        ("command", "text"), [("search", "query"), ("ask", "question")]
    )
    def test_a_path_is_refused(
        self, command: str, text: str, nowhere, tmp_path, caplog
    ) -> None:
        assert run(["remote", command, "watchdog", str(tmp_path)]) == 1
        assert _errors(caplog) == [
            f"ish remote {command} takes one {text} and no path. "
            "The server searches its own tree. Use --under to narrow a search."
        ]

    def test_brief_is_for_an_answer(self, nowhere, caplog) -> None:
        assert run(["remote", "search", "watchdog", "--brief"]) == 1
        assert _errors(caplog) == ["--brief is an option of ish remote ask."]

    def test_a_config_file_that_does_not_parse(self, nowhere, tmp_path, capsys) -> None:
        (tmp_path / CONFIG_FILENAME).write_text("remote = [\n")
        assert run(["remote", "search", "watchdog"]) == 1
        assert capsys.readouterr().err.startswith("ish: ")


class TestTheOptions:
    def test_the_help_shows_both_commands(self, capsys) -> None:
        with pytest.raises(SystemExit):
            run(["remote", "--help"])
        text = capsys.readouterr().out
        assert text.startswith("usage: ish remote search QUERY [options]\n")
        assert "ish remote ask QUESTION [--brief] [options]" in text
        assert "ish remote mcp [options]" in text

    def test_url_names_the_server(self) -> None:
        args = build_parser().parse_intermixed_args(["search", "q", "--url", NOWHERE])
        assert args.remote == NOWHERE

    def test_the_name_of_the_bare_command_is_not_an_option(self, capsys) -> None:
        with pytest.raises(SystemExit):
            build_parser().parse_intermixed_args(["search", "q", "--remote", NOWHERE])
        assert "--remote" in capsys.readouterr().err

    @pytest.mark.parametrize("option", ["--no-cache", "--embedder", "--refresh"])
    def test_an_option_for_a_tree_of_this_machine_is_refused(
        self, option: str, capsys
    ) -> None:
        with pytest.raises(SystemExit):
            build_parser().parse_intermixed_args(["search", "q", option])
        assert "unrecognized arguments" in capsys.readouterr().err

    def test_every_option_is_one_of_the_list(self) -> None:
        args = build_parser().parse_intermixed_args(["search", "q"])
        own = {
            "command",
            "words",
            "brief",
            "copy",
            "config",
            "method",
            "user",
            "full",
            "continue_chat",
        }
        assert set(vars(args)) == set(OPTIONS) | own

    def test_lang_takes_a_name_this_machine_does_not_know(self) -> None:
        args = build_parser().parse_intermixed_args(["search", "q", "--lang", "ada"])
        assert args.lang == ["ada"]


LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


class Served:
    """A chunk source that a test of `ish remote mcp` may build and not call."""

    host = "docs.example.invalid"
    version = "1.2.3"


class TestMcp:
    """`ish remote mcp` serves two tools on stdio for the tree of a server."""

    @pytest.fixture()
    def built(self, tmp_path, monkeypatch) -> list[str]:
        seen: list[str] = []
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            bootstrap,
            "build_chunk_source",
            lambda settings: seen.append(settings.remote) or Served(),
        )
        return seen

    def _serve(self, monkeypatch, argv: list[str], *lines: dict) -> tuple[int, list]:
        stdout = io.StringIO()
        text = "".join(f"{json.dumps(line)}\n" for line in lines)
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        monkeypatch.setattr("sys.stdout", stdout)
        code = run(argv)
        return code, [json.loads(line) for line in stdout.getvalue().splitlines()]

    def test_url_names_the_server_and_its_tools_are_served(
        self, built: list[str], monkeypatch
    ) -> None:
        code, replies = self._serve(
            monkeypatch, ["remote", "mcp", "--url", NOWHERE], LIST
        )
        assert code == 0
        ((reply),) = replies
        names = [tool["name"] for tool in reply["result"]["tools"]]
        assert names == [
            "search_code",
            "ask",
            "chat",
            "chats",
            "list_chunks",
            "list",
            "index_status",
            "complete_filter",
            "about",
            "grep",
            "open_source",
        ]
        assert built == [NOWHERE]

    def test_it_loads_what_a_later_question_needs_before_it_serves(
        self, built: list[str], monkeypatch
    ) -> None:
        """An update moves no module between the start and the first question."""
        monkeypatch.setattr(bootstrap, "load_readers", lambda: built.append("load"))
        code, _replies = self._serve(
            monkeypatch, ["remote", "mcp", "--url", NOWHERE], LIST
        )
        assert code == 0
        assert built == ["load", NOWHERE]

    def test_the_handshake_gives_the_keymap_of_this_machine(
        self, built: list[str], monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_KEYMAP", "vim")
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        code, replies = self._serve(
            monkeypatch, ["remote", "mcp", "--url", NOWHERE], hello
        )
        assert code == 0
        assert replies[0]["result"]["_meta"] == {"keymap": "vim"}

    def test_ish_remote_names_the_server(self, built: list[str], monkeypatch) -> None:
        monkeypatch.setenv(REMOTE_ENV_VAR, NOWHERE)
        assert self._serve(monkeypatch, ["remote", "mcp"])[0] == 0
        assert built == [NOWHERE]

    def test_no_server_shows_the_option_and_the_variable(
        self, built: list[str], caplog
    ) -> None:
        assert run(["remote", "mcp"]) == 1
        assert _errors(caplog) == [NO_SERVER]
        assert built == []

    @pytest.mark.parametrize(
        ("extra", "error"),
        [
            (
                ["watchdog"],
                "ish remote mcp takes no query. Each call of a tool brings its own.",
            ),
            (["--brief"], "--brief is an option of ish remote ask."),
            (
                ["--under", "docs"],
                "ish remote mcp takes no --lang, --under, --type, or --label. "
                "Each call of a tool brings its own.",
            ),
            (
                ["--lang", "markdown"],
                "ish remote mcp takes no --lang, --under, --type, or --label. "
                "Each call of a tool brings its own.",
            ),
            (
                ["--type", "doc"],
                "ish remote mcp takes no --lang, --under, --type, or --label. "
                "Each call of a tool brings its own.",
            ),
            (
                ["--label", "hwe"],
                "ish remote mcp takes no --lang, --under, --type, or --label. "
                "Each call of a tool brings its own.",
            ),
        ],
    )
    def test_the_line_takes_no_text_and_no_filter(
        self, extra: list[str], error: str, built: list[str], caplog
    ) -> None:
        assert run(["remote", "mcp", "--url", NOWHERE, *extra]) == 1
        assert _errors(caplog) == [error]
        assert built == []

    def test_a_client_error_at_start_is_one_line(
        self, tmp_path, monkeypatch, capsys, caplog
    ) -> None:
        def refuse(settings):
            raise ChunkSourceError("Set ISH_MCP_TOKEN to the token of the server.")

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(bootstrap, "build_chunk_source", refuse)
        assert run(["remote", "mcp", "--url", NOWHERE]) == 1
        assert _errors(caplog) == ["Set ISH_MCP_TOKEN to the token of the server."]
        assert capsys.readouterr().out == ""

    def test_ctrl_c_stops_the_server(self, built: list[str], monkeypatch) -> None:
        from ish.interfaces.protocol import Server

        def interrupted(self, transport):
            raise KeyboardInterrupt

        monkeypatch.setattr(Server, "serve_on", interrupted)
        assert run(["remote", "mcp", "--url", NOWHERE]) == 0


PASSWORD = "hunter2-EXAMPLE"


class FakeLogin:
    """A server to sign in to, which records each sign-in."""

    host = "docs.example.invalid"

    def __init__(self, methods=("directory",), problem: str = "") -> None:
        self._methods = list(methods)
        self._problem = problem
        self.signed: list[tuple[str, str, str]] = []
        self.kept = True

    def methods(self) -> list[str]:
        return self._methods

    def password_problem(self) -> str:
        return self._problem

    def sign_in(self, method: str, user: str, password: str):
        from ish.application.ports.login import LoginError, SignedIn

        self.signed.append((method, user, password))
        if password != PASSWORD:
            raise LoginError("The directory refused the user name or the password.")
        return SignedIn(user, 2_000_000_000.0)

    def sign_out(self) -> bool:
        kept, self.kept = self.kept, False
        return kept


class TestLogin:
    """`ish remote login` asks for what it needs, and keeps no password."""

    @pytest.fixture()
    def server(self, nowhere, monkeypatch) -> FakeLogin:
        made = FakeLogin()
        monkeypatch.setattr(bootstrap, "build_login", lambda settings: made)
        monkeypatch.setattr("getpass.getpass", lambda prompt: PASSWORD)
        return made

    def _answers(self, monkeypatch, *answers: str) -> list[str]:
        asked: list[str] = []
        left = list(answers)

        def answer(prompt: str) -> str:
            asked.append(prompt)
            return left.pop(0)

        monkeypatch.setattr("builtins.input", answer)
        return asked

    def test_one_method_and_a_user_need_only_the_password(
        self, server: FakeLogin, monkeypatch, capsys
    ) -> None:
        asked = self._answers(monkeypatch)
        assert run(["remote", "login", "--user", "reader"]) == 0
        assert server.signed == [("directory", "reader", PASSWORD)]
        assert asked == []
        assert capsys.readouterr().err == (
            "Signed in to docs.example.invalid as reader until 2033-05-18 03:33 UTC.\n"
        )

    def test_the_user_name_is_asked_for(self, server: FakeLogin, monkeypatch) -> None:
        asked = self._answers(monkeypatch, " reader ")
        assert run(["remote", "login"]) == 0
        assert asked == ["User name at docs.example.invalid: "]
        assert server.signed == [("directory", "reader", PASSWORD)]

    def test_an_empty_user_name_stops_before_the_password(
        self, server: FakeLogin, monkeypatch, caplog
    ) -> None:
        def refuse(prompt):
            raise AssertionError("the password was asked for")

        monkeypatch.setattr("getpass.getpass", refuse)
        self._answers(monkeypatch, "  ")
        assert run(["remote", "login"]) == 1
        assert _errors(caplog) == ["Give a user name."]
        assert server.signed == []

    def test_the_password_prompt_names_the_user_and_the_server(
        self, server: FakeLogin, monkeypatch
    ) -> None:
        prompts: list[str] = []
        monkeypatch.setattr(
            "getpass.getpass", lambda prompt: prompts.append(prompt) or PASSWORD
        )
        assert run(["remote", "login", "--user", "reader"]) == 0
        assert prompts == ["Password of reader at docs.example.invalid: "]

    def test_method_selects_one_of_several_with_no_prompt(
        self, server: FakeLogin, monkeypatch
    ) -> None:
        server._methods = ["directory", "other"]
        asked = self._answers(monkeypatch)
        assert run(["remote", "login", "--method", "other", "--user", "reader"]) == 0
        assert server.signed == [("other", "reader", PASSWORD)]
        assert asked == []

    def test_several_methods_on_a_terminal_ask_which(
        self, server: FakeLogin, monkeypatch
    ) -> None:
        server._methods = ["directory", "other"]
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        asked = self._answers(monkeypatch, "other", "reader")
        assert run(["remote", "login"]) == 0
        assert asked[0] == "Sign-in method at docs.example.invalid (directory, other): "
        assert server.signed == [("other", "reader", PASSWORD)]

    def test_an_answer_that_is_no_method_stops(
        self, server: FakeLogin, monkeypatch, caplog
    ) -> None:
        server._methods = ["directory", "other"]
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        self._answers(monkeypatch, "magic")
        assert run(["remote", "login"]) == 1
        assert _errors(caplog) == [
            "'magic' is not a sign-in method of docs.example.invalid. "
            "It offers: directory, other."
        ]
        assert server.signed == []

    def test_several_methods_with_no_terminal_name_the_option(
        self, server: FakeLogin, monkeypatch, caplog
    ) -> None:
        server._methods = ["directory", "other"]
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        assert run(["remote", "login"]) == 1
        assert _errors(caplog) == [
            "docs.example.invalid offers several sign-in methods: directory, other. "
            "Give --method NAME."
        ]

    def test_a_method_the_server_does_not_offer(
        self, server: FakeLogin, caplog
    ) -> None:
        assert run(["remote", "login", "--method", "magic"]) == 1
        assert _errors(caplog) == [
            "docs.example.invalid offers no sign-in method 'magic'. "
            "It offers: directory."
        ]

    def test_a_server_with_no_sign_in_names_the_token(
        self, server: FakeLogin, caplog
    ) -> None:
        server._methods = []
        assert run(["remote", "login"]) == 1
        assert _errors(caplog) == [
            "docs.example.invalid offers no sign-in. Ask its operator for a token, "
            "and set ISH_MCP_TOKEN."
        ]

    def test_no_password_is_asked_for_a_server_that_may_get_none(
        self, server: FakeLogin, monkeypatch, caplog
    ) -> None:
        server._problem = (
            "ish sends no password to docs.example.invalid over plain http."
        )

        def refuse(prompt):
            raise AssertionError("the password was asked for")

        monkeypatch.setattr("getpass.getpass", refuse)
        assert run(["remote", "login", "--user", "reader"]) == 1
        assert _errors(caplog) == [server._problem]

    def test_ctrl_d_at_a_prompt_signs_nobody_in(
        self, server: FakeLogin, monkeypatch, capsys
    ) -> None:
        def closed(prompt):
            raise EOFError

        monkeypatch.setattr("getpass.getpass", closed)
        assert run(["remote", "login", "--user", "reader"]) == 130
        assert capsys.readouterr().err.endswith("ish: no sign-in\n")
        assert server.signed == []

    def test_a_refusal_is_one_line_that_holds_no_password(
        self, server: FakeLogin, monkeypatch, capsys, caplog
    ) -> None:
        monkeypatch.setattr("getpass.getpass", lambda prompt: "wrong-EXAMPLE")
        assert run(["remote", "login", "--user", "reader", "-vv"]) == 1
        assert _errors(caplog) == [
            "The directory refused the user name or the password."
        ]
        shown = capsys.readouterr()
        assert "wrong-EXAMPLE" not in shown.err + shown.out + caplog.text

    def test_a_server_that_cannot_be_read(self, nowhere, monkeypatch, caplog) -> None:
        from ish.application.ports.login import LoginError

        def refuse(settings):
            raise LoginError("The URL of the server ends in /mcp.")

        monkeypatch.setattr(bootstrap, "build_login", refuse)
        assert run(["remote", "login"]) == 1
        assert _errors(caplog) == ["The URL of the server ends in /mcp."]


class TestLogout:
    @pytest.fixture()
    def server(self, nowhere, monkeypatch) -> FakeLogin:
        made = FakeLogin()
        monkeypatch.setattr(bootstrap, "build_login", lambda settings: made)
        return made

    def test_logout_deletes_the_token(self, server: FakeLogin, capsys) -> None:
        assert run(["remote", "logout"]) == 0
        assert capsys.readouterr().err == "Signed out of docs.example.invalid.\n"
        assert run(["remote", "logout"]) == 0
        assert capsys.readouterr().err == (
            "No login token of docs.example.invalid is kept here.\n"
        )

    def test_a_token_file_that_cannot_be_read(
        self, server: FakeLogin, monkeypatch, caplog
    ) -> None:
        from ish.application.ports.login import LoginError

        def broken():
            raise LoginError("Cannot delete the login token: no such file")

        monkeypatch.setattr(server, "sign_out", broken)
        assert run(["remote", "logout"]) == 1
        assert _errors(caplog) == ["Cannot delete the login token: no such file"]


class TestTheLineOfLoginAndLogout:
    @pytest.mark.parametrize(
        ("line", "error"),
        [
            (["login", "reader"], "ish remote login takes no query."),
            (["logout", "x"], "ish remote logout takes no query."),
            (
                ["login", "--under", "docs"],
                "ish remote login takes no --lang, --under, --type, or --label.",
            ),
            (["logout", "--brief"], "--brief is an option of ish remote ask."),
            (
                ["logout", "--method", "x"],
                "--method and --user are options of ish remote login.",
            ),
            (
                ["mcp", "--user", "x"],
                "--method and --user are options of ish remote login.",
            ),
            (
                ["search", "watchdog", "--method", "x"],
                "--method and --user are options of ish remote login.",
            ),
        ],
    )
    def test_the_line_is_refused(
        self, line: list[str], error: str, nowhere, caplog
    ) -> None:
        assert run(["remote", *line]) == 1
        assert _errors(caplog) == [error]

    @pytest.mark.parametrize("command", ["login", "logout"])
    def test_no_server_shows_the_option_and_the_variable(
        self, command: str, tmp_path, monkeypatch, caplog
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert run(["remote", command]) == 1
        assert _errors(caplog) == [NO_SERVER]


class TestTheLineOfChat:
    @pytest.mark.parametrize(
        ("line", "error"),
        [
            (["chat", "why"], "ish remote chat takes no query."),
            (
                ["search", "watchdog", "--full"],
                "--full is an option of ish remote chat.",
            ),
            (["mcp", "--full"], "--full is an option of ish remote chat."),
            (
                ["ask", "why", "--continue"],
                "--continue is an option of ish remote chat.",
            ),
            (["logout", "--continue"], "--continue is an option of ish remote chat."),
            (
                ["list", "--continue"],
                "ish remote list takes no --brief, --full, --continue, --method, "
                "or --user.",
            ),
        ],
    )
    def test_the_line_is_refused(self, line, error, nowhere, caplog) -> None:
        assert run(["remote", *line]) == 1
        assert _errors(caplog) == [error]


class Listed:
    """A server that answers the list tools of `ish remote list`."""

    host = "docs.example.invalid"
    version = "1.2.3"

    def __init__(self) -> None:
        self.reads: list[tuple[str, dict]] = []

    def read(self, tool: str, arguments: dict) -> str:
        self.reads.append((tool, dict(arguments)))
        if tool == "list_chunks":
            return "docs/a.md:1-2  section  A"
        if arguments["kind"] == "sources":
            source = {"name": "hw", "server": "git", "revision": "", "labels": []}
            return json.dumps({"kind": "sources", "entries": [source | {"chunks": 4}]})
        entries = [{"name": "doc", "chunks": 12}, {"name": "regmap", "chunks": 3}]
        return json.dumps({"kind": arguments["kind"], "entries": entries})


class TestList:
    @pytest.fixture()
    def listed(self, nowhere, monkeypatch) -> Listed:
        made = Listed()
        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: made)
        return made

    def test_types_print_in_columns_and_name_the_server(
        self, listed: Listed, capsys
    ) -> None:
        assert run(["remote", "list", "types", "--type", "doc"]) == 0
        out, err = capsys.readouterr()
        assert out == "doc     12\nregmap  3\n"
        assert "docs.example.invalid" in err
        assert listed.reads == [("list", {"kind": "types", "type": ["doc"]})]

    def test_a_source_of_the_server_names_no_place(
        self, listed: Listed, capsys
    ) -> None:
        assert run(["remote", "list", "sources"]) == 0
        assert capsys.readouterr().out == "hw  4  git\n"

    def test_chunks_are_the_default_and_keep_the_format(
        self, listed: Listed, capsys
    ) -> None:
        assert run(["remote", "list", "--lang", "markdown"]) == 0
        assert capsys.readouterr().out == "docs/a.md:1-2  section  A\n"
        assert listed.reads == [
            ("list_chunks", {"lang": ["markdown"], "format": "plain"})
        ]

    @pytest.mark.parametrize(
        "words",
        [["bananas"], ["types", "src"], ["types", "--brief"], ["--full"]],
    )
    def test_a_wrong_line_is_refused(self, listed: Listed, words, caplog) -> None:
        assert run(["remote", "list", *words]) == 1
        assert listed.reads == []
        assert _errors(caplog)[0].startswith("ish remote list takes")

    def test_a_failure_of_the_server_is_reported(self, nowhere, monkeypatch, caplog):
        class Down(Listed):
            def read(self, tool: str, arguments: dict) -> str:
                raise ChunkSourceError("docs.example.invalid has no list tool.")

        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: Down())
        assert run(["remote", "list", "labels"]) == 1
        assert "has no list tool" in caplog.text


class TestHelp:
    """The help of ish remote showed the tuning of answers to every reader."""

    def test_the_help_shows_the_options_a_person_sets(self) -> None:
        text = remote_program.build_parser("ask").format_help()
        assert "--answer-model" in text
        assert "--check-model" not in text
        assert "--help-all" in text

    @pytest.mark.parametrize(
        ("command", "shown", "hidden"),
        [
            (
                "list",
                ("--label", "--format", "--url"),
                ("--limit", "--answer-model", "--render", "--brief", "--method"),
            ),
            ("login", ("--method", "--user", "--url"), ("--label", "--brief")),
            ("ask", ("--brief", "--render", "--limit"), ("--format", "--full")),
            ("chat", ("--full", "--language-model"), ("--method", "--format")),
            ("search", ("--limit", "--format"), ("--answer-model", "--brief")),
        ],
    )
    def test_a_command_shows_the_options_it_reads(
        self, command: str, shown: tuple[str, ...], hidden: tuple[str, ...]
    ) -> None:
        """ish remote list --help showed the options of all seven commands."""
        text = remote_program.build_parser(command).format_help()
        assert text.startswith(f"usage: ish remote {command} ")
        assert all(flag in text for flag in shown), command
        assert not any(flag in text for flag in hidden), command

    def test_the_overview_names_every_command(self) -> None:
        text = remote_program.build_parser().format_help()
        assert all(f"ish remote {name}" in text for name in remote_program.COMMANDS)
        assert "ish remote COMMAND --help" in text
        assert "--brief" in text

    def test_the_line_gets_the_help_of_its_command(self, capsys) -> None:
        with pytest.raises(SystemExit):
            run(["remote", "list", "--help"])
        text = capsys.readouterr().out
        assert text.startswith("usage: ish remote list ")
        assert "--answer-model" not in text

    def test_help_all_of_a_command_shows_every_option(self, capsys) -> None:
        with pytest.raises(SystemExit):
            remote_program.build_parser("list").parse_args(["--help-all"])
        assert "--answer-model" in capsys.readouterr().out

    def test_help_all_shows_every_option(self, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            remote_program.build_parser().parse_args(["--help-all"])
        assert stopped.value.code == 0
        assert "--check-model" in capsys.readouterr().out


class TestControlCharacters:
    """A terminal acts on an escape sequence, and the server gives these texts."""

    TEXT = "docs/a.md:1-2  section  A\x1b]52;c;eA==\x07\x9b2J"
    SHOWN = "docs/a.md:1-2  section  A]52;c;eA==2J"

    def test_the_list_and_its_counts(self, nowhere, monkeypatch, capsys) -> None:
        listed = Listed()
        entry = {"name": "d\x1b[2Joc", "chunks": 12}
        replies = {"list_chunks": self.TEXT, "list": json.dumps({"entries": [entry]})}
        listed.read = lambda tool, arguments: replies[tool]
        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: listed)
        assert run(["remote", "list"]) == 0
        assert capsys.readouterr().out == f"{self.SHOWN}\n"
        assert run(["remote", "list", "types"]) == 0
        assert capsys.readouterr().out == "d[2Joc  12\n"

    def test_a_search(self, nowhere, monkeypatch, capsys) -> None:
        monkeypatch.setenv("ISH_MCP_TOKEN", "example-token")
        monkeypatch.setattr(RemoteIsh, "search", lambda *a, **kw: self.TEXT)
        assert run(["remote", "search", "watchdog"]) == 0
        assert capsys.readouterr().out == f"{self.SHOWN}\n"

    @pytest.mark.parametrize("terminal", [True, False])
    def test_an_editor_behind_a_pipe_gets_the_exact_text(
        self, nowhere, monkeypatch, capsys, terminal: bool
    ) -> None:
        listed = Listed()
        listed.read = lambda tool, arguments: self.TEXT
        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: listed)
        monkeypatch.setattr(RemoteIsh, "search", lambda *a, **kw: self.TEXT)
        monkeypatch.setattr("sys.stdout.isatty", lambda: terminal)
        shown = f"{self.SHOWN if terminal else self.TEXT}\n"
        assert run(["remote", "search", "watchdog", "--format", "grep"]) == 0
        assert capsys.readouterr().out == shown
        assert run(["remote", "list", "--format", "grep"]) == 0
        assert capsys.readouterr().out == shown

    def test_a_sign_in(self, nowhere, monkeypatch, capsys) -> None:
        server = FakeLogin(methods=("d\x1b[2J", "b"))
        server.host = "docs\x1b[2J"
        asked: list[str] = []

        def answer(prompt: str) -> str:
            asked.append(prompt)
            return "b" if "method" in prompt else "ali\x1b[2Jce"

        def password(prompt: str) -> str:
            asked.append(prompt)
            return PASSWORD

        monkeypatch.setattr(bootstrap, "build_login", lambda settings: server)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("builtins.input", answer)
        monkeypatch.setattr("getpass.getpass", password)
        assert run(["remote", "login"]) == 0
        assert len(asked) == 3
        assert all(prompt.isprintable() for prompt in asked)
        assert "Signed in to docs[2J as ali[2Jce until" in capsys.readouterr().err


class TestTheNameOfAServer:
    """`ish remote lab search QUERY` reads the server lab."""

    LAB = "https://lab.example.invalid/mcp"
    DOCS = "https://docs.example.invalid/mcp"

    @pytest.fixture()
    def read(self, tmp_path, monkeypatch) -> list[str]:
        """Give two servers a name, and return the URL of each one that a line reads."""
        path = user_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'[remotes]\nlab = "{self.LAB}"\ndocs = "{self.DOCS}"\n')
        monkeypatch.delenv(REMOTE_ENV_VAR, raising=False)
        monkeypatch.chdir(tmp_path)
        found: list[str] = []

        def refuse(settings):
            found.append(settings.remote)
            raise ChunkSourceError("nobody answers")

        monkeypatch.setattr(bootstrap, "build_chunk_source", refuse)
        return found

    @pytest.mark.parametrize(
        "line",
        [["docs", "search", "watchdog"], ["search", "watchdog", "--url", "docs"]],
    )
    def test_the_name_goes_first_or_in_url(self, read, line: list[str]) -> None:
        assert run(["remote", *line]) == 1
        assert read == [self.DOCS]

    def test_a_line_with_no_name_reads_no_server(self, read, caplog) -> None:
        assert run(["remote", "search", "watchdog"]) == 1
        assert _errors(caplog) == [
            "Several servers are set. Name one of: lab, docs. "
            "Use: ish remote NAME COMMAND"
        ]
        assert read == []

    def test_remote_names_the_server_of_a_line_with_no_name(
        self, read, monkeypatch
    ) -> None:
        monkeypatch.setenv(REMOTE_ENV_VAR, "lab")
        assert run(["remote", "search", "watchdog"]) == 1
        assert read == [self.LAB]

    def test_an_unknown_name_shows_the_known_ones(self, read, caplog) -> None:
        assert run(["remote", "other", "search", "watchdog"]) == 1
        (said,) = _errors(caplog)
        assert said.startswith(
            "No server has the name 'other'. Name one of: lab, docs."
        )
        assert read == []

    def test_a_name_with_no_command_asks_for_one(self, read, caplog) -> None:
        assert run(["remote", "lab"]) == 1
        (said,) = _errors(caplog)
        assert said.startswith("ish remote lab needs a command. Use: ")

    def test_a_server_is_named_once(self, read, capsys) -> None:
        with pytest.raises(SystemExit):
            run(["remote", "lab", "search", "watchdog", "--url", "docs"])
        assert "give the server once: lab or --url" in capsys.readouterr().err

    def test_with_no_names_set_the_error_says_where_to_set_one(
        self, nowhere, caplog
    ) -> None:
        assert run(["remote", "lab", "search", "watchdog"]) == 1
        (said,) = _errors(caplog)
        assert said.startswith("No server has the name 'lab'. Give a server a name")


@pytest.mark.parametrize("label", [["-old"], ["board", "-hwe"]])
def test_a_label_after_a_space_says_how_to_leave_it_out(
    label: list[str], capsys
) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(["remote", "search", "watchdog", "--url", NOWHERE, "--label", *label])
    assert stopped.value.code == 2
    assert "write --label=-old" in capsys.readouterr().err

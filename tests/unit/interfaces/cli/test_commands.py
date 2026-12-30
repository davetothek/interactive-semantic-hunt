"""Test the commands of the search program: search, ask, and pick."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ish.application.answer import Answer, AnswerPart
from ish.application.files import Files
from ish.interfaces.cli.args import (
    ASK,
    CHAT,
    COMMANDS,
    INDEX,
    LIST,
    PICK,
    SEARCH,
    CliArgs,
    build_parser,
)
from ish.settings import Settings, option_names


class TestSearch:
    def test_the_first_word_is_the_query(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        args = CliArgs.from_args(["search", "parse config", "."])
        assert args.command == SEARCH
        assert args.query == "parse config"
        assert args.path == tmp_path.resolve()
        assert not args.ask
        assert not args.interactive

    @pytest.mark.parametrize(
        "word", [*COMMANDS, "remote", "watch", "unwatch", "mcp", "daemon", "complete"]
    )
    def test_a_query_can_be_the_name_of_a_command(self, word: str) -> None:
        assert CliArgs.from_args(["search", word]).query == word

    def test_a_query_written_as_a_path_stays_a_query(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "src").mkdir()
        args = CliArgs.from_args(["search", "src/"])
        assert args.query == "src/"
        assert args.path == tmp_path.resolve()

    def test_a_query_is_required(self, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(["search"])
        assert stopped.value.code == 2
        assert "usage: ish search [options] query [path]" in capsys.readouterr().err

    @pytest.mark.parametrize("flag", ["--ask", "--brief", "-i"])
    def test_the_flags_of_other_commands_are_refused(self, flag: str, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(["search", "query", flag])
        assert stopped.value.code == 2
        assert flag in capsys.readouterr().err


class TestAsk:
    def test_the_first_word_is_the_question(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "docs").mkdir()
        args = CliArgs.from_args(["ask", "what resets the board", "docs"])
        assert args.command == ASK
        assert args.ask
        assert not args.brief
        assert args.query == "what resets the board"
        assert args.path == (tmp_path / "docs").resolve()

    def test_brief_asks_for_a_short_answer(self) -> None:
        args = CliArgs.from_args(["ask", "what resets the board", "--brief"])
        assert args.ask
        assert args.brief

    def test_a_question_is_required(self, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(["ask"])
        assert stopped.value.code == 2
        assert "usage: ish ask [options] question [path]" in capsys.readouterr().err


class TestPick:
    def test_the_one_positional_is_the_path(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "log").mkdir()
        args = CliArgs.from_args(["pick", "log"])
        assert args.command == PICK
        assert args.interactive
        assert args.query == ""
        assert args.path == (tmp_path / "log").resolve()

    def test_the_path_defaults_to_the_working_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert CliArgs.from_args(["pick"]).path == tmp_path.resolve()

    def test_a_second_positional_is_refused(self, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(["pick", "query", "src"])
        assert stopped.value.code == 2
        assert "usage: ish pick [options] [path]" in capsys.readouterr().err


class TestTheLineWithNoCommand:
    def test_it_names_no_command(self) -> None:
        args = CliArgs.from_args(["parse config"])
        assert args.command == ""
        assert args.query == "parse config"

    @pytest.mark.parametrize("word", COMMANDS)
    def test_two_dashes_make_a_command_word_a_query(self, word: str) -> None:
        args = CliArgs.from_args(["--", word])
        assert args.command == ""
        assert args.query == word

    def test_a_command_is_read_only_as_the_first_word(self) -> None:
        args = CliArgs.from_args(["-v", "pick"])
        assert args.command == ""
        assert args.query == "pick"
        assert not args.interactive

    def test_the_flags_still_ask(self) -> None:
        assert CliArgs.from_args(["--ask", "why"]).ask
        brief = CliArgs.from_args(["--brief", "why"])
        assert brief.ask
        assert brief.brief
        assert CliArgs.from_args(["-i"]).interactive

    def test_the_command_line_of_the_process_is_the_default(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "argv", ["ish", "ask", "why"])
        args = CliArgs.from_args()
        assert args.command == ASK
        assert args.query == "why"


class TestEveryCommand:
    @pytest.mark.parametrize("command", COMMANDS)
    def test_it_takes_every_option(self, command: str) -> None:
        destinations = {a.dest for a in build_parser(command)._actions}
        assert set(option_names()) <= destinations

    @pytest.mark.parametrize("command", COMMANDS)
    def test_an_option_reaches_the_settings(self, command: str) -> None:
        words = (
            [command] if command in (PICK, INDEX, CHAT, LIST) else [command, "query"]
        )
        assert CliArgs.from_args([*words, "--limit", "17"]).settings.limit == 17

    @pytest.mark.parametrize("command", COMMANDS)
    def test_the_version_names_the_program_alone(self, command: str, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args([command, "--version"])
        assert stopped.value.code == 0
        assert capsys.readouterr().out.startswith("ish ")

    def test_the_help_lists_every_command(self) -> None:
        text = build_parser().format_help()
        for word in (
            *COMMANDS,
            "remote",
            "watch",
            "unwatch",
            "mcp",
            "daemon",
            "complete",
        ):
            assert f"\n  {word} " in text

    def test_a_tree_to_forget_is_the_path(self, tmp_path: Path) -> None:
        gone = tmp_path / "gone"
        args = CliArgs.from_args(["search", str(gone), "--forget"])
        assert args.path == gone
        assert args.query == ""


class TestIndexCommand:
    def test_it_takes_the_path_alone(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        args = CliArgs.from_args(["index"])
        assert (args.command, args.query, args.path) == (INDEX, "", tmp_path.resolve())
        (tmp_path / "src").mkdir()
        assert CliArgs.from_args(["index", "src"]).path == (tmp_path / "src").resolve()

    def test_a_query_is_refused(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit):
            CliArgs.from_args(["index", "query", "src"])


class TestChatCommand:
    def test_it_takes_the_path_and_full(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        args = CliArgs.from_args(["chat", "--full"])
        assert (args.command, args.full, args.path) == (CHAT, True, tmp_path.resolve())
        assert CliArgs.from_args(["chat"]).full is False


class TestListCommand:
    def test_the_kind_comes_first_and_defaults_to_chunks(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "src").mkdir()
        args = CliArgs.from_args(["list", "labels", "src"])
        assert (args.command, args.listed) == (LIST, "labels")
        assert args.path == (tmp_path / "src").resolve()
        assert CliArgs.from_args(["list"]).listed == "chunks"

    def test_a_word_that_names_no_kind_is_the_path(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "src").mkdir()
        args = CliArgs.from_args(["list", "src"])
        assert (args.listed, args.path) == ("chunks", (tmp_path / "src").resolve())

    def test_a_word_that_names_no_kind_before_a_path_is_refused(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit):
            CliArgs.from_args(["list", "bananas", "src"])
        assert "invalid choice: 'bananas'" in capsys.readouterr().err


class TestTheLineThatGoesOnWithAChat:
    """The hints of an ask and of the end of a chat name one line, to paste."""

    def test_the_working_directory_is_not_named(self, tmp_path, monkeypatch) -> None:
        from ish.interfaces.cli.main import continue_line

        monkeypatch.chdir(tmp_path)
        assert continue_line(path=tmp_path) == "ish chat --continue"
        assert continue_line(path=tmp_path / "my docs") == (
            "ish chat --continue 'my docs'"
        )

    def test_a_path_on_another_drive_is_named_whole(self, monkeypatch) -> None:
        from ish.interfaces.cli import main

        def other_drive(path):
            raise ValueError("path is on mount 'D:', start on mount 'C:'")

        monkeypatch.setattr(main.os.path, "relpath", other_drive)
        assert main.continue_line(path=Path("/srv/docs")) == (
            "ish chat --continue /srv/docs"
        )

    def test_the_config_file_of_the_line_is_named(self, tmp_path, monkeypatch) -> None:
        from ish.interfaces.cli.main import continue_line

        monkeypatch.chdir(tmp_path)
        assert continue_line(path=tmp_path, config="my ish.toml") == (
            "ish chat --continue -c 'my ish.toml'"
        )

    def test_a_server_is_named_only_when_the_line_named_it(self) -> None:
        from ish.interfaces.cli.main import continue_line

        assert continue_line(server=True) == "ish remote chat --continue"
        url = "https://ish.example.com/mcp"
        assert continue_line(server=True, url=url, config="c.toml") == (
            f"ish remote chat --continue --url {url} -c c.toml"
        )


class TestControlCharacters:
    """An answer, a path, and a server give a part of each of these texts."""

    @pytest.mark.parametrize("brief", [True, False])
    def test_an_answer(self, brief: bool) -> None:
        from ish.interfaces.cli.main import answer_markdown

        part = AnswerPart("It\x1b[2J resets.", ())
        answer = Answer((part,), covered=True, sources=())
        session = SimpleNamespace(
            link=None,
            kind_of=None,
            files=Files(),
            credit_of=lambda path: "",
            page_of=lambda chunk: "",
        )
        text, _ = answer_markdown(session, "why?", answer, brief=brief)
        assert "It[2J resets." in text
        assert "\x1b" not in text

    def test_the_line_below_an_answer(self, monkeypatch, capsys) -> None:
        from ish.interfaces.cli.main import hint

        monkeypatch.setattr("sys.stderr.isatty", lambda: True)
        hint(Settings(color="never"), "Go on with: ish chat 'a\x1b[2J'")
        assert capsys.readouterr().err == "Go on with: ish chat 'a[2J'\n"

    def test_the_versions(self) -> None:
        from ish.interfaces.cli.main import versions

        line = versions("1.2\x1b[2J", "docs\x9b.example.com")
        assert line.endswith("server 1.2[2J at docs.example.com")

    def test_the_trees_that_a_run_forgets(self, monkeypatch, capsys) -> None:
        from ish.interfaces.cli import main

        removed = {Path("/srv/a\x1b[2J"): [Path("index.db")]}
        monkeypatch.setattr(main.Ish, "forget", lambda session: removed)
        assert main.main(["--forget", "/srv/a"]) == 0
        assert capsys.readouterr().err == "Removed the index of /srv/a[2J: 1 file(s).\n"

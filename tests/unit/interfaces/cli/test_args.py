"""Test CLI argument parsing."""

from pathlib import Path

import pytest

from ish.interfaces.cli.args import CliArgs
from ish.settings import Settings


def test_default_args(tmp_path, monkeypatch):
    # A config file beside the tree, such as the one of this repository,
    # would change the defaults, so read them in an empty directory.
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ISH_DAEMON")
    args = CliArgs.from_args([])
    assert args.path == Path(".").resolve()
    assert args.query == ""
    assert args.interactive is False
    assert args.settings == Settings()


def test_custom_path():
    args = CliArgs.from_args(["", "src/ish"])
    assert args.path == Path("src/ish").resolve()
    assert args.query == ""


def test_verbosity_flags():
    assert CliArgs.from_args(["-v"]).settings.verbosity == 1
    assert CliArgs.from_args(["-vv"]).settings.verbosity == 2


def test_color_flag():
    assert CliArgs.from_args(["--color=never"]).settings.color == "never"
    assert CliArgs.from_args(["--color=always"]).settings.color == "always"
    assert CliArgs.from_args([]).settings.color == "auto"


def test_limit_flag():
    assert CliArgs.from_args(["--limit", "17"]).settings.limit == 17


def test_ignore_flag():
    args = CliArgs.from_args(["--ignore", "build", "dist"])
    assert args.settings.ignore == ("build", "dist")


def test_cli_beats_project_config(tmp_path, monkeypatch):
    """Confirm a flag overrides the same key in ish.toml."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ish.toml").write_text("limit = 3\n")

    assert CliArgs.from_args(["q", "."]).settings.limit == 3
    assert CliArgs.from_args(["q", ".", "--limit", "8"]).settings.limit == 8


def test_path_like_query_becomes_path(tmp_path, monkeypatch):
    """A single positional written as a path scans that path."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()

    args = CliArgs.from_args(["src/"])
    assert args.path == (tmp_path / "src").resolve()
    assert args.query == ""


def test_py_file_query_becomes_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.py").write_text("pass\n")

    args = CliArgs.from_args(["app.py"])
    assert args.path == (tmp_path / "app.py").resolve()
    assert args.query == ""


def test_bare_word_stays_query(tmp_path, monkeypatch):
    """A bare word stays a query even when a directory of that name exists."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "log").mkdir()

    args = CliArgs.from_args(["log"])
    assert args.query == "log"
    assert args.path == tmp_path.resolve()


def test_missing_path_like_query_stays_query(tmp_path, monkeypatch):
    """A path-shaped value that does not exist stays a query."""
    monkeypatch.chdir(tmp_path)

    args = CliArgs.from_args(["auth/session handling"])
    assert args.query == "auth/session handling"


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc_info:
        CliArgs.from_args(["--version"])

    assert exc_info.value.code == 0
    assert "ish" in capsys.readouterr().out


def test_a_run_without_the_flag_reads_no_metadata(monkeypatch):
    """Every run builds the parser. Only --version pays for the metadata."""
    import importlib.metadata

    def forbidden(name):
        raise AssertionError("the package metadata was read")

    monkeypatch.setattr(importlib.metadata, "version", forbidden)

    assert CliArgs.from_args(["--color=never"]).settings.color == "never"


def test_config_flag_names_the_file(tmp_path, monkeypatch):
    """The named file stands in for the file beside the tree."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ish.toml").write_text("limit = 3\n")
    named = tmp_path / "other.toml"
    named.write_text("limit = 9\n")

    args = CliArgs.from_args(["q", ".", "--config", str(named)])
    assert args.settings.limit == 9


def test_short_config_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    named = tmp_path / "other.toml"
    named.write_text("limit = 6\n")

    assert CliArgs.from_args(["q", ".", "-c", str(named)]).settings.limit == 6


def test_the_config_flag_travels_with_the_overrides(tmp_path, monkeypatch):
    """A tree below must resolve from the file the caller named."""
    monkeypatch.chdir(tmp_path)
    named = tmp_path / "other.toml"
    named.write_text("limit = 6\n")

    args = CliArgs.from_args(["q", ".", "-c", str(named)])
    assert args.overrides["config"] == str(named)


class TestHelpSections:
    """The help groups the options by what a reader wants to do."""

    def test_every_setting_names_a_section_of_the_help(self) -> None:
        from dataclasses import fields

        from ish.settings import SECTIONS

        for f in fields(Settings):
            assert f.metadata["section"] in SECTIONS, f.name

    def test_every_section_holds_an_option(self) -> None:
        from dataclasses import fields

        from ish.settings import SECTIONS

        used = {f.metadata["section"] for f in fields(Settings)}
        assert used == set(SECTIONS)

    def test_the_usage_is_two_short_lines(self) -> None:
        from ish.interfaces.cli.args import build_parser

        usage = build_parser().format_usage()
        assert usage.strip().splitlines() == [
            "usage: ish [options] [query] [path]",
            "       ish command ...",
        ]

    def test_the_sections_show_in_order(self) -> None:
        from ish.interfaces.cli.args import build_parser
        from ish.settings import SECTIONS

        text = build_parser(everything=True).format_help()
        places = [text.index(f"\n{title}:\n") for title in SECTIONS]
        assert places == sorted(places)
        assert "--color WHEN" in text

    @pytest.mark.parametrize(
        ("command", "shown", "hidden"),
        [
            ("chat", ("--language-model", "--label"), ("--embedder", "--tui-theme")),
            (
                "ask",
                ("--answer-model", "--render"),
                ("--embedder", "--prompt-cache", "--format"),
            ),
            (
                "list",
                ("filters:", "--label", "--format"),
                ("--limit", "--render", "--federate", "--no-hybrid", "\nsearch:"),
            ),
            ("index", ("--embedder", "--include"), ("--answer-model", "--limit")),
            ("pick", ("--tui-theme", "--label"), ("--answer-model", "--embedder")),
            ("", ("--config",), ("--label", "--answer-model", "--embedder")),
        ],
    )
    def test_a_command_shows_the_options_it_reads(
        self, command: str, shown: tuple[str, ...], hidden: tuple[str, ...]
    ) -> None:
        """ish chat --help printed 367 lines, every option of every command."""
        from ish.interfaces.cli.args import build_parser

        text = build_parser(command).format_help()
        assert all(flag in text for flag in shown), command
        assert not any(flag in text for flag in hidden), command
        assert "--help-all" in text

    def test_a_command_takes_an_option_its_help_does_not_show(self) -> None:
        from ish.interfaces.cli.args import build_parser

        parsed = build_parser("chat").parse_args(["--embedder", "st", "."])
        assert parsed.embedder == "st"

    def test_help_all_shows_every_option_of_the_command(self, capsys) -> None:
        from ish.interfaces.cli.args import build_parser

        with pytest.raises(SystemExit) as stopped:
            build_parser("chat").parse_args(["--help-all"])
        assert stopped.value.code == 0
        text = capsys.readouterr().out
        assert text.startswith("usage: ish chat ")
        assert "--embedder" in text
        assert "tuning of answers:" in text

    def test_the_help_with_no_command_names_every_program(self) -> None:
        """ish --help named no gui, install, service, or doctor."""
        from ish.interfaces.cli.args import build_parser

        text = build_parser().format_help()
        for word in (
            "gui",
            "install",
            "uninstall",
            "watch",
            "unwatch",
            "daemon",
            "doctor",
            "remote",
        ):
            assert f"\n  {word} " in text, word


class TestVersionNamesAnUpdate:
    """--version names a newer ish from what is kept, and asks PyPI nothing."""

    @staticmethod
    def kept(latest: str) -> None:
        import json
        import time

        from ish.interfaces import updates

        path = updates.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked": time.time(), "latest": latest}))

    def test_a_newer_version_kept_is_named(self, capsys, monkeypatch) -> None:
        """The notice compares with the version updates reads, whatever ish is."""
        from ish.interfaces import installed, updates

        monkeypatch.setattr(installed, "version", lambda: "0.17.0")
        monkeypatch.setattr(updates, "version", lambda: "0.17.0")
        self.kept("0.18.0")
        with pytest.raises(SystemExit):
            CliArgs.from_args(["--version"])
        out = capsys.readouterr().out.splitlines()
        assert out[0] == "ish 0.17.0"
        assert out[1].startswith("ish 0.18.0 is out, and this is 0.17.0.")

    def test_check_updates_off_names_nothing(
        self, capsys, monkeypatch, tmp_path
    ) -> None:
        from ish.interfaces import installed

        monkeypatch.setattr(installed, "version", lambda: "0.17.0")
        monkeypatch.setenv("ISH_CHECK_UPDATES", "false")
        self.kept("0.18.0")
        with pytest.raises(SystemExit):
            CliArgs.from_args(["--version"])
        assert capsys.readouterr().out == "ish 0.17.0\n"

    def test_a_config_that_cannot_be_read_names_the_version_alone(
        self, capsys, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "ish.toml").write_text("not toml [")
        self.kept("99.0.0")
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(["--version"])
        assert stopped.value.code == 0
        assert len(capsys.readouterr().out.splitlines()) == 1


class TestAPathAfterAnOption:
    """argparse of Python 3.12.3 gives the path no value when an option is before it."""

    @pytest.mark.parametrize(
        ("line", "query", "limit"),
        [
            (["reset", "-i", "src"], "reset", None),
            (["reset", "--limit", "5", "src"], "reset", 5),
            (["--limit", "5", "reset", "src"], "reset", 5),
            (["ask", "reset", "--brief", "src"], "reset", None),
            (["", "-i", "src"], "", None),
        ],
    )
    def test_the_line_keeps_its_path(self, line, query, limit) -> None:
        args = CliArgs.from_args(line)
        assert (args.query, args.path) == (query, Path("src").resolve())
        assert args.overrides["limit"] == limit

    def test_the_words_after_two_dashes_are_no_option(self) -> None:
        args = CliArgs.from_args(["--limit", "5", "--", "--brief", "src"])
        assert (args.query, args.path) == ("--brief", Path("src").resolve())
        assert args.brief is False


class TestALabelToLeaveOut:
    """argparse reads "-old" after a space as a flag. The error says what to write."""

    ADVICE = (
        "To leave out a label, write --label=-old, or --label board,-old beside "
        "another label."
    )

    @pytest.mark.parametrize(
        ("line", "label"),
        [
            (["x", "--label=-old"], ("-old",)),
            (["x", "--label=-old,-draft"], ("-old,-draft",)),
            (["x", "--label", "board,-old", "specs"], ("board,-old", "specs")),
            # argparse reads a whole number with a sign as a value.
            (["x", "--label", "-2024"], ("-2024",)),
        ],
    )
    def test_the_forms_that_the_line_takes(
        self, line: list[str], label: tuple[str, ...]
    ) -> None:
        assert CliArgs.from_args(line).settings.label == label

    @pytest.mark.parametrize(
        "line",
        [
            ["search", "x", "--label", "-old"],
            ["search", "x", "--label", "board", "-old"],
            ["--label", "-old", "x"],
            ["chat", "--label", "-old", "-v"],
            ["list", "labels", "--label", "-old"],
            # argparse reads the first letter of each as a flag: the help, the
            # version, and the config file. No error came.
            ["search", "x", "--label", "board", "-hwe"],
            ["search", "x", "--label", "board", "-Vendor"],
            ["search", "x", "--label", "board", "-ci"],
            ["search", "x", "--label=board", "-hwe"],
            ["search", "x", "--label", "board", "--label", "specs", "-hwe"],
            ["search", "x", "--lab", "-old"],
            ["search", "x", "--label", "-v"],
        ],
    )
    def test_the_error_says_how_to_write_it(self, line: list[str], capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(line)
        assert stopped.value.code == 2
        assert self.ADVICE in capsys.readouterr().err

    @pytest.mark.parametrize(
        "line",
        [
            ["search", "x", "--label"],
            ["search", "x", "--label", "--limit", "3"],
            ["search", "x", "--label", "board", "--nope"],
            ["search", "x", "-old"],
            ["search", "x", "--label", "board", "--limit", "3", "-old"],
            ["search", "x", "--label", "board", "--", "a", "b", "-old"],
            ["search", "x", "--lang", "-old"],
        ],
    )
    def test_another_error_gets_no_such_advice(self, line: list[str], capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(line)
        assert stopped.value.code == 2
        assert "To leave out a label" not in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("flags", "verbosity"), [(["-v"], 1), (["-vv"], 2), (["-v", "-v"], 2)]
    )
    def test_a_flag_after_the_labels_is_a_flag(
        self, flags: list[str], verbosity: int
    ) -> None:
        settings = CliArgs.from_args(["x", "--label", "board", *flags]).settings
        assert (settings.label, settings.verbosity) == (("board",), verbosity)

    def test_the_file_of_a_flag_after_the_labels_is_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "mine.toml").write_text("limit = 3\n")
        monkeypatch.chdir(tmp_path)
        for flag in (["-cmine.toml"], ["-c", "mine.toml"], ["-vcmine.toml"]):
            settings = CliArgs.from_args(["x", "--label", "board", *flag]).settings
            assert (settings.limit, settings.label) == (3, ("board",))

    def test_the_help_after_the_labels_is_the_help(self, capsys) -> None:
        with pytest.raises(SystemExit) as stopped:
            CliArgs.from_args(["search", "x", "--label", "board", "-h"])
        assert stopped.value.code == 0
        assert "usage: ish search" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("line", "label"),
        [
            (["--label=-old", "--label=-draft"], ("-old", "-draft")),
            (["--label", "board", "--label=-old"], ("board", "-old")),
            (["--label", "a", "b", "--limit", "3", "--label", "c"], ("a", "b", "c")),
        ],
    )
    def test_each_label_option_adds_to_the_ones_before_it(
        self, line: list[str], label: tuple[str, ...]
    ) -> None:
        """The last one alone applied, so the files of "-old" showed, with no word."""
        assert CliArgs.from_args(["search", "x", *line]).settings.label == label

    def test_a_label_of_the_line_takes_the_place_of_one_of_a_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "ish.toml").write_text('label = ["specs"]\n')
        monkeypatch.chdir(tmp_path)
        assert CliArgs.from_args(["x", "--label=-old"]).settings.label == ("-old",)

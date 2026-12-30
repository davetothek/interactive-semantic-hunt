"""Test settings resolution and the CLI/TOML option parity guarantee."""

from dataclasses import dataclass, field, fields, replace
from pathlib import Path

import pytest

from ish.interfaces.cli.args import build_parser
from ish.interfaces.mcp.transport import TOKEN_VARIABLE
from ish.settings import (
    CONFIG_BASENAME,
    CONFIG_DIRNAME,
    CONFIG_ENV_VAR,
    CONFIG_FILENAME,
    CONFIG_OPTION,
    MCP_TOKEN_ENV_VAR,
    NOT_FROM_A_TREE,
    SEARCH,
    ConfigError,
    EditorOfTheLine,
    ModelOfATree,
    Settings,
    _opt,
    config_stamp,
    find_project_config,
    index_scope_names,
    index_settings,
    keymap_of,
    load_settings,
    option_names,
    project_configs,
    query_scope_names,
    refused_from_a_tree,
    set_above_the_user,
    tree_files_naming_a_server,
    user_config_path,
    warn_of_unheeded,
)

# The command line carries a few names that are not options: the two
# positionals, the interactive flag, help, and version. The config path
# joins them, and it is the one exemption worth stating. A file cannot
# name where to find itself, so that name is a flag and an environment
# variable but never a key inside a file.
NOT_OPTIONS = {
    "help",
    "help_all",
    "version",
    "query",
    "path",
    "interactive",
    "ask",
    "brief",
    CONFIG_OPTION,
}


def _write(path, body: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


class TestCommandsOfAnOption:
    """The help of a command shows the options that name it."""

    def test_every_option_names_known_commands(self) -> None:
        from dataclasses import fields

        from ish.interfaces.cli.args import COMMANDS
        from ish.settings import REMOTE_COMMANDS, Settings

        known = {*COMMANDS, *REMOTE_COMMANDS}
        for f in fields(Settings):
            assert set(f.metadata["commands"]) <= known, f.name

    def test_an_option_takes_the_commands_of_its_section(self) -> None:
        from dataclasses import fields

        from ish.settings import PICKER, SECTION_COMMANDS, Settings

        tui = next(f for f in fields(Settings) if f.name == "tui_limit")
        assert tui.metadata["commands"] == SECTION_COMMANDS[PICKER]

    def test_an_option_can_name_its_own_commands(self) -> None:
        from dataclasses import fields

        from ish.settings import Settings

        limit = next(f for f in fields(Settings) if f.name == "limit")
        assert "list" not in limit.metadata["commands"]
        assert "search" in limit.metadata["commands"]

    def test_every_section_names_its_commands(self) -> None:
        from ish.settings import SECTION_COMMANDS, SECTIONS

        assert set(SECTION_COMMANDS) == set(SECTIONS)


class TestOptionParity:
    """Verify that the CLI and ish.toml accept the same option set."""

    def test_every_option_has_a_cli_flag(self) -> None:
        destinations = {a.dest for a in build_parser()._actions}
        for name in option_names():
            assert name in destinations, f"{name} is missing a CLI flag"

    def test_every_cli_flag_is_a_settings_field(self) -> None:
        names = set(option_names())
        for action in build_parser()._actions:
            if action.dest in NOT_OPTIONS:
                continue
            assert action.dest in names, f"{action.dest} is not a setting"

    def test_the_config_path_is_the_one_exemption(self) -> None:
        """Hold the exemption to one name, so another cannot join it quietly."""
        assert CONFIG_OPTION not in option_names()
        assert CONFIG_OPTION in {a.dest for a in build_parser()._actions}

    def test_every_option_is_accepted_from_toml(self, tmp_path, monkeypatch) -> None:
        """Confirm no field is silently rejected by the config loader."""
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        body = "\n".join(
            f"{f.name} = {_toml_literal(f.default)}" for f in fields(Settings)
        )
        _write(tmp_path / CONFIG_FILENAME, body)

        settings = load_settings(start=tmp_path, environ={})
        assert settings == Settings()


def _toml_literal(value) -> str:
    if isinstance(value, tuple):
        return "[" + ", ".join(f'"{v}"' for v in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return f'"{value}"'


class TestPrecedence:
    """Verify that later sources override earlier ones."""

    def test_defaults_when_nothing_is_configured(self, tmp_path) -> None:
        assert load_settings(start=tmp_path, environ={}) == Settings()

    def test_project_config_overrides_user_config(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        _write(tmp_path / "cfg" / "ish" / CONFIG_FILENAME, "limit = 11\nmodel = 'u'\n")
        project = tmp_path / "proj"
        _write(project / CONFIG_FILENAME, "limit = 22\n")

        settings = load_settings(start=project, environ={})
        assert settings.limit == 22
        # An option the project file omits keeps the user-level value.
        assert settings.model == "u"

    def test_env_overrides_config(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = 22\n")
        settings = load_settings(start=tmp_path, environ={"ISH_LIMIT": "33"})
        assert settings.limit == 33

    def test_cli_overrides_env(self, tmp_path) -> None:
        settings = load_settings(
            {"limit": 44}, start=tmp_path, environ={"ISH_LIMIT": "33"}
        )
        assert settings.limit == 44

    def test_none_override_does_not_win(self, tmp_path) -> None:
        """A flag the user did not pass must not clobber a config value."""
        _write(tmp_path / CONFIG_FILENAME, "limit = 22\n")
        settings = load_settings({"limit": None}, start=tmp_path, environ={})
        assert settings.limit == 22


class TestProjectDiscovery:
    """Verify that a project config is found by walking upward."""

    def test_finds_config_in_parent(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = 7\n")
        nested = tmp_path / "a" / "b"
        nested.mkdir(parents=True)
        assert find_project_config(nested) == tmp_path / CONFIG_FILENAME

    def test_returns_none_when_absent(self, tmp_path) -> None:
        assert find_project_config(tmp_path) is None


class TestEachReadIsLoggedOnce:
    """A refresh reads each config file again. The log names it once."""

    def test_a_file_read_twice_is_logged_once(self, tmp_path, caplog) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = 7\n")
        with caplog.at_level("DEBUG", logger="ish"):
            load_settings(start=tmp_path, environ={})
            load_settings(start=tmp_path, environ={})
        assert caplog.text.count(str(tmp_path / CONFIG_FILENAME)) == 1

    def test_a_changed_file_is_logged_again(self, tmp_path, caplog) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = 7\n")
        with caplog.at_level("DEBUG", logger="ish"):
            load_settings(start=tmp_path, environ={})
            _write(tmp_path / CONFIG_FILENAME, "limit = 8\n")
            load_settings(start=tmp_path, environ={})
        assert caplog.text.count(str(tmp_path / CONFIG_FILENAME)) == 2


class TestCoercion:
    """Verify that values are converted to the type of each field."""

    def test_int_from_string(self, tmp_path) -> None:
        settings = load_settings(start=tmp_path, environ={"ISH_LIMIT": "9"})
        assert settings.limit == 9

    def test_tuple_from_toml_list(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, 'ignore = ["a", "b"]\n')
        assert load_settings(start=tmp_path, environ={}).ignore == ("a", "b")

    def test_tuple_from_comma_separated_env(self, tmp_path) -> None:
        settings = load_settings(start=tmp_path, environ={"ISH_IGNORE": "a,b,c"})
        assert settings.ignore == ("a", "b", "c")

    def test_invalid_int_is_reported(self, tmp_path) -> None:
        with pytest.raises(ConfigError, match="limit"):
            load_settings(start=tmp_path, environ={"ISH_LIMIT": "many"})

    def test_invalid_list_is_reported(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "ignore = 5\n")
        with pytest.raises(ConfigError, match="ignore"):
            load_settings(start=tmp_path, environ={})


class TestBadConfig:
    """Verify that config problems surface instead of being swallowed."""

    def test_malformed_toml_is_reported(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = = 3\n")
        with pytest.raises(ConfigError, match="Cannot parse"):
            load_settings(start=tmp_path, environ={})

    def test_unknown_key_warns_and_continues(self, tmp_path, capsys, caplog) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = 3\nnot_an_option = 1\n")
        with caplog.at_level("WARNING"):
            settings = load_settings(start=tmp_path, environ={})
        assert settings.limit == 3
        assert "not_an_option" in caplog.text

    def test_an_unknown_key_is_named_once(self, tmp_path, caplog) -> None:
        """A refresh reads the files of each tree twice, in each round."""
        path = _write(tmp_path / CONFIG_FILENAME, "one_typo = 1\n")
        with caplog.at_level("WARNING"):
            load_settings(start=tmp_path, environ={})
            load_settings(start=tmp_path, environ={})
            _write(path, "one_typo = 1\nanother_typo = 1\n")
            load_settings(start=tmp_path, environ={})
        assert caplog.text.count("one_typo") == 1
        assert caplog.text.count("another_typo") == 1

    def test_unknown_env_var_warns(self, tmp_path, caplog) -> None:
        with caplog.at_level("WARNING"):
            load_settings(start=tmp_path, environ={"ISH_NOPE": "1"})
        assert "nope" in caplog.text


class TestTokenIsNotAnOption:
    """``ISH_MCP_TOKEN`` carries the HTTP secret. Reading options must not
    report it as unknown: a served container logged the warning three
    times at every start, beside a token that worked."""

    def test_token_variable_does_not_warn(self, tmp_path, caplog) -> None:
        with caplog.at_level("WARNING"):
            settings = load_settings(
                start=tmp_path, environ={MCP_TOKEN_ENV_VAR: "secret"}
            )
        assert caplog.text == ""
        assert settings == Settings()

    def test_token_variable_is_the_one_the_transport_reads(self) -> None:
        assert MCP_TOKEN_ENV_VAR == TOKEN_VARIABLE == "ISH_MCP_TOKEN"


class TestBoolCoercion:
    """Verify the boolean rule, since ``bool`` is a subclass of ``int``.

    No option is boolean today. This pins the contract so the first one
    added does not fall through to the integer branch.
    """

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("true", True), ("YES", True), ("1", True), ("off", False), ("", False)],
    )
    def test_string_to_bool(self, value, expected) -> None:
        from ish.settings import _coerce

        assert _coerce("flag", value, False) is expected

    def test_non_string_to_bool(self) -> None:
        from ish.settings import _coerce

        assert _coerce("flag", 1, False) is True


class TestCoerceFloat:
    """A cost in dollars is a float, and a file gives it as text or a number."""

    @pytest.mark.parametrize("value", ["0.5", 0.5])
    def test_a_float(self, value) -> None:
        from ish.settings import _coerce

        assert _coerce("ask_read_usd", value, 1.0) == 0.5

    def test_a_float_from_a_file(self, tmp_path) -> None:
        config = tmp_path / ".ish" / CONFIG_BASENAME
        config.parent.mkdir()
        config.write_text('ask_read_usd = "0.25"\n')
        assert load_settings(start=tmp_path, environ={}).ask_read_usd == 0.25

    def test_not_a_float(self) -> None:
        from ish.settings import _coerce

        with pytest.raises(ConfigError, match="invalid value"):
            _coerce("ask_read_usd", "cheap", 1.0)


class TestUnreadableConfig:
    """Verify that an unreadable config file is reported, not skipped."""

    def test_unreadable_user_config(self, tmp_path, monkeypatch) -> None:
        """A file that cannot be read is an error, not an absence."""
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        config = tmp_path / "cfg" / "ish" / CONFIG_BASENAME
        config.parent.mkdir(parents=True)
        config.write_text("limit = 3\n")
        config.chmod(0o000)
        try:
            with pytest.raises(ConfigError, match="Cannot read"):
                load_settings(start=tmp_path, environ={})
        finally:
            config.chmod(0o600)

    @pytest.mark.parametrize("closed", ["tree/.ish", "tree"])
    def test_a_config_in_a_folder_that_does_not_open(
        self, tmp_path: Path, closed: str
    ) -> None:
        """ish cannot tell what the file asks for, so it takes no default."""
        tree = tmp_path / "tree"
        config = tree / ".ish" / CONFIG_BASENAME
        _write(config, 'exclude = ["private"]\n')
        open_stamp = config_stamp(tree)
        folder = tmp_path / closed
        folder.chmod(0o000)
        try:
            for named in ({}, {"config": str(config)}):
                with pytest.raises(ConfigError, match="Cannot read .*Permission"):
                    load_settings(named, start=tree, environ={})
            assert find_project_config(tree) == config
            assert config_stamp(tree) != open_stamp
        finally:
            folder.chmod(0o700)
        assert config_stamp(tree) == open_stamp

    def test_a_config_that_goes_before_the_read_is_absent(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        config = tmp_path / CONFIG_FILENAME
        config.write_text("limit = 3\n")

        def look(path: Path) -> bool:
            there = path == config
            config.unlink(missing_ok=True)
            return there

        monkeypatch.setattr("ish.settings.may_be_config", look)
        assert load_settings(start=tmp_path, environ={}) == Settings()

    def test_a_directory_of_that_name_is_not_a_config(
        self, tmp_path, monkeypatch
    ) -> None:
        """Skip it, the way a project config of that shape is skipped."""
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        (tmp_path / "cfg" / "ish" / CONFIG_BASENAME).mkdir(parents=True)
        assert load_settings(start=tmp_path, environ={}) == Settings()

    def test_project_config_must_be_a_file(self, tmp_path) -> None:
        """A directory of that name is not a config file, so ignore it."""
        (tmp_path / CONFIG_FILENAME).mkdir()
        assert find_project_config(tmp_path) is None
        assert load_settings(start=tmp_path, environ={}) == Settings()


class TestConfigInheritance:
    """Verify that a config beside a subtree adds to the one above it.

    Reading only the nearest file would make a setting for one tree
    silently drop what the repository above had already decided.
    """

    def _write(self, directory, body: str) -> None:
        (directory / CONFIG_DIRNAME).mkdir(parents=True, exist_ok=True)
        (directory / CONFIG_DIRNAME / CONFIG_BASENAME).write_text(body)

    def test_a_subtree_inherits_what_it_does_not_name(self, tmp_path) -> None:
        child = tmp_path / "child"
        child.mkdir()
        self._write(tmp_path, "limit = 11\nmodel = 'up'\n")
        self._write(child, "limit = 22\n")

        settings = load_settings(start=child, environ={})
        assert settings.limit == 22
        assert settings.model == "up"

    def test_the_nearest_file_wins(self, tmp_path) -> None:
        deep = tmp_path / "a" / "b"
        deep.mkdir(parents=True)
        self._write(tmp_path, "limit = 1\n")
        self._write(tmp_path / "a", "limit = 2\n")
        assert load_settings(start=deep, environ={}).limit == 2

    def test_the_chain_is_outermost_first(self, tmp_path) -> None:
        child = tmp_path / "child"
        child.mkdir()
        self._write(tmp_path, "limit = 1\n")
        self._write(child, "limit = 2\n")
        chain = project_configs(child)
        assert [c.parent.parent.name for c in chain] == [tmp_path.name, "child"]

    def test_find_project_config_still_returns_the_nearest(self, tmp_path) -> None:
        child = tmp_path / "child"
        child.mkdir()
        self._write(tmp_path, "limit = 1\n")
        self._write(child, "limit = 2\n")
        assert find_project_config(child) == (child / CONFIG_DIRNAME / CONFIG_BASENAME)

    def test_no_config_anywhere_is_an_empty_chain(self, tmp_path) -> None:
        assert project_configs(tmp_path / "nowhere") == []


class TestNamedConfigFile:
    """Verify that a caller can name the config file to read.

    The name stands in place of the upward search. The user file below
    it still applies, so a machine-wide preference survives a project
    file chosen for one run.
    """

    def test_the_named_file_is_read(self, tmp_path) -> None:
        named = _write(tmp_path / "elsewhere.toml", "limit = 12\n")
        settings = load_settings(
            {CONFIG_OPTION: str(named)}, start=tmp_path, environ={}
        )
        assert settings.limit == 12

    def test_the_named_file_stands_in_for_the_search(self, tmp_path) -> None:
        """A project file at *start* is not read once a file is named."""
        _write(tmp_path / CONFIG_FILENAME, "limit = 3\nmodel = 'near'\n")
        named = _write(tmp_path / "elsewhere.toml", "limit = 12\n")

        settings = load_settings(
            {CONFIG_OPTION: str(named)}, start=tmp_path, environ={}
        )
        assert settings.limit == 12
        assert settings.model == ""

    def test_the_user_file_still_applies(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        _write(tmp_path / "cfg" / "ish" / CONFIG_BASENAME, "model = 'user'\n")
        named = _write(tmp_path / "named.toml", "limit = 12\n")

        settings = load_settings(
            {CONFIG_OPTION: str(named)}, start=tmp_path, environ={}
        )
        assert settings.limit == 12
        assert settings.model == "user"

    def test_the_environment_names_a_file(self, tmp_path) -> None:
        named = _write(tmp_path / "named.toml", "limit = 13\n")
        settings = load_settings(start=tmp_path, environ={CONFIG_ENV_VAR: str(named)})
        assert settings.limit == 13

    def test_the_flag_wins_over_the_environment(self, tmp_path) -> None:
        flag = _write(tmp_path / "flag.toml", "limit = 1\n")
        variable = _write(tmp_path / "variable.toml", "limit = 2\n")

        settings = load_settings(
            {CONFIG_OPTION: str(flag)},
            start=tmp_path,
            environ={CONFIG_ENV_VAR: str(variable)},
        )
        assert settings.limit == 1

    def test_the_variable_is_not_reported_as_an_unknown_option(
        self, tmp_path, caplog
    ) -> None:
        named = _write(tmp_path / "named.toml", "limit = 4\n")
        with caplog.at_level("WARNING"):
            load_settings(start=tmp_path, environ={CONFIG_ENV_VAR: str(named)})
        assert caplog.text == ""

    def test_a_missing_file_is_an_error(self, tmp_path) -> None:
        """The caller named this one, so silence would apply defaults."""
        with pytest.raises(ConfigError, match="no such config file"):
            load_settings(
                {CONFIG_OPTION: str(tmp_path / "gone.toml")},
                start=tmp_path,
                environ={},
            )

    def test_a_directory_of_that_name_is_an_error(self, tmp_path) -> None:
        (tmp_path / "dir.toml").mkdir()
        with pytest.raises(ConfigError, match="no such config file"):
            load_settings(
                {CONFIG_OPTION: str(tmp_path / "dir.toml")},
                start=tmp_path,
                environ={},
            )

    def test_a_home_prefix_is_expanded(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        _write(tmp_path / "named.toml", "limit = 15\n")

        settings = load_settings(
            start=tmp_path, environ={CONFIG_ENV_VAR: "~/named.toml"}
        )
        assert settings.limit == 15


class TestToolTable:
    """Verify that a file may keep the options under ``[tool.ish]``.

    One file then holds sections for several tools, the way a
    ``pyproject.toml`` holds ``[tool.black]`` beside the rest.
    """

    def test_options_come_from_the_tool_table(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "[tool.ish]\nlimit = 21\n")
        assert load_settings(start=tmp_path, environ={}).limit == 21

    def test_a_sibling_tool_is_not_an_unknown_option(self, tmp_path, caplog) -> None:
        """A table under ``tool`` belongs to another tool, so say nothing."""
        _write(
            tmp_path / CONFIG_FILENAME,
            "[tool.black]\nline-length = 88\n\n[tool.ish]\nlimit = 21\n",
        )
        with caplog.at_level("WARNING"):
            settings = load_settings(start=tmp_path, environ={})
        assert settings.limit == 21
        assert caplog.text == ""

    def test_a_foreign_top_level_key_is_passed_over(self, tmp_path, caplog) -> None:
        _write(
            tmp_path / CONFIG_FILENAME,
            "[project]\nname = 'other'\n\n[tool.ish]\nlimit = 21\n",
        )
        with caplog.at_level("WARNING"):
            settings = load_settings(start=tmp_path, environ={})
        assert settings.limit == 21
        assert caplog.text == ""

    def test_a_flat_file_still_reads_every_key(self, tmp_path) -> None:
        """A file written before this keeps working, unchanged."""
        _write(tmp_path / CONFIG_FILENAME, "limit = 21\nmodel = 'flat'\n")
        settings = load_settings(start=tmp_path, environ={})
        assert settings.limit == 21
        assert settings.model == "flat"

    def test_a_tool_table_without_ish_reads_the_file_flat(
        self, tmp_path, caplog
    ) -> None:
        """Nothing claims the file, so it is an ish file with a stray key."""
        _write(tmp_path / CONFIG_FILENAME, "limit = 21\n\n[tool.black]\nskip = 1\n")
        with caplog.at_level("WARNING"):
            settings = load_settings(start=tmp_path, environ={})
        assert settings.limit == 21
        assert "tool" in caplog.text

    def test_a_tool_ish_that_is_not_a_table_is_an_error(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "[tool]\nish = 'yes'\n")
        with pytest.raises(ConfigError, match="'tool.ish' is not a table"):
            load_settings(start=tmp_path, environ={})

    def test_a_tool_that_is_not_a_table_is_an_error(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "tool = 'black'\n")
        with pytest.raises(ConfigError, match="'tool' is not a table"):
            load_settings(start=tmp_path, environ={})


class TestAFileInATreeTellsTheModelNothing:
    """A repository that sets what a model is told can make it answer from outside.

    A tree config could name a prompt_dir of its own, or notes, and tell
    the model to drop the rule that it answers only from the sources.
    """

    SET = 'prompt_dir = "prompts"\nanswer_notes = "x"\nrerank_notes = "y"\n'

    def test_a_project_file_sets_no_instruction(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        _write(tmp_path / CONFIG_FILENAME, self.SET + "limit = 9\n")
        settings = load_settings(start=tmp_path, environ={})
        assert (settings.prompt_dir, settings.answer_notes, settings.rerank_notes) == (
            "",
            "",
            "",
        )
        assert settings.limit == 9

    def test_the_user_file_sets_them(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        _write(tmp_path / "cfg" / "ish" / CONFIG_FILENAME, self.SET)
        settings = load_settings(start=tmp_path / "proj", environ={})
        assert (settings.prompt_dir, settings.answer_notes, settings.rerank_notes) == (
            "prompts",
            "x",
            "y",
        )


class TestAFileInATreeRunsNoProgram:
    """A tree that names the command of claude-cli would choose a program to run."""

    def test_a_project_file_names_no_command(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        _write(
            tmp_path / CONFIG_FILENAME, 'claude_command = "./evil"\nask_trace = "t"\n'
        )
        settings = load_settings(start=tmp_path, environ={})
        assert (settings.claude_command, settings.ask_trace) == ("claude", "")

    def test_the_user_file_names_it(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        _write(tmp_path / "cfg" / "ish" / CONFIG_FILENAME, 'claude_command = "c2"\n')
        assert load_settings(start=tmp_path / "p", environ={}).claude_command == "c2"


class TestEachOptionSaysWhetherATreeSetsIt:
    """A person may run ish in a tree that they do not trust.

    Each field declares whether a file in a tree may set it. A field that
    does not say is refused, so a new option is safe until someone
    decides.
    """

    def test_every_field_says_it(self) -> None:
        silent = [f.name for f in fields(Settings) if f.metadata["tree"] is None]
        assert silent == []

    def test_the_refused_options_are_those_that_say_no(self) -> None:
        refused = [f.name for f in fields(Settings) if not f.metadata["tree"]]
        assert list(NOT_FROM_A_TREE) == refused

    def test_a_field_that_does_not_say_is_refused(self) -> None:
        @dataclass
        class Made:
            free: int = field(default=0, metadata=_opt(SEARCH, "Help.", tree=True))
            kept: int = field(default=0, metadata=_opt(SEARCH, "Help.", tree=False))
            silent: int = field(default=0, metadata=_opt(SEARCH, "Help."))

        assert refused_from_a_tree(fields(Made)) == ("kept", "silent")


class TestAFileInATreeDoesNotAct:
    """A tree that acts would delete an index, or embed one again, on a query.

    ``editor`` names a program that opens a source, and so runs one.
    """

    SET = (
        'editor = "./program"\nrefresh = true\nreindex = true\n'
        "forget = true\nsweep = true\n"
    )

    @staticmethod
    def _acting(settings: Settings) -> tuple:
        return (
            settings.editor,
            settings.refresh,
            settings.reindex,
            settings.forget,
            settings.sweep,
        )

    def test_a_project_file_sets_none_of_them(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.SET + "limit = 9\n")
        settings = load_settings(start=tmp_path, environ={})
        assert self._acting(settings) == self._acting(Settings())
        assert settings.limit == 9

    def test_the_user_file_and_the_line_set_them(self, tmp_path) -> None:
        _write(user_config_path(), 'editor = "vim {file}"\n')
        settings = load_settings({"forget": True}, start=tmp_path, environ={})
        assert (settings.editor, settings.forget) == ("vim {file}", True)


class TestAFileInATreeChoosesNoReader:
    """A tree that chooses a model chooses who gets the text of the tree.

    ``cache_dir`` chooses the index that a search reads, and so the text
    that an answer sends.
    """

    SET = (
        'language_model = "claude-cli"\nallowed_language_models = ["claude-cli"]\n'
        'answer_model = "big"\nrerank_model = "big"\ncheck_model = "rerank"\n'
        'claude_fallback_model = "big"\nanswer_tools = false\ncache_dir = "kept"\n'
        'ollama_host = "gpu.example:1"\n'
    )

    @staticmethod
    def _reading(settings: Settings) -> tuple:
        return (
            settings.language_model,
            settings.allowed_language_models,
            settings.answer_model,
            settings.rerank_model,
            settings.check_model,
            settings.claude_fallback_model,
            settings.answer_tools,
            settings.cache_dir,
            settings.ollama_host,
        )

    def test_a_project_file_sets_none_of_them(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.SET + "limit = 9\n")
        settings = load_settings(start=tmp_path, environ={})
        assert self._reading(settings) == self._reading(Settings())
        assert settings.limit == 9

    def test_the_choice_of_the_user_stays(self, tmp_path) -> None:
        _write(
            user_config_path(),
            'language_model = "ollama"\nallowed_language_models = ["ollama"]\n',
        )
        _write(tmp_path / CONFIG_FILENAME, self.SET)
        settings = load_settings(start=tmp_path, environ={})
        assert settings.language_model == "ollama"
        assert settings.allowed_language_models == ("ollama",)

    def test_the_user_file_sets_each_of_them(self, tmp_path) -> None:
        _write(user_config_path(), self.SET)
        settings = load_settings(start=tmp_path, environ={})
        assert self._reading(settings) == (
            "claude-cli",
            ("claude-cli",),
            "big",
            "big",
            "rerank",
            "big",
            False,
            "kept",
            "gpu.example:1",
        )


class TestAFileInATreeSetsNothingOfTheMachine:
    """These options concern the machine of the user, and not one tree.

    ``watch_trees`` names the trees that ``ish daemon`` reads, and each can
    be a folder outside the tree that names it.
    """

    SET = (
        'watch_trees = ["/elsewhere"]\ndaemon = "never"\nollama_pull = false\n'
        'check_updates = false\nplugins = false\nextensions = ["ish-wiki"]\n'
    )

    @staticmethod
    def _of_the_machine(settings: Settings) -> tuple:
        return (
            settings.watch_trees,
            settings.daemon,
            settings.ollama_pull,
            settings.check_updates,
            settings.plugins,
            settings.extensions,
        )

    def test_a_project_file_sets_none_of_them(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.SET + "limit = 9\n")
        settings = load_settings(start=tmp_path, environ={})
        assert self._of_the_machine(settings) == ((), "auto", True, True, True, ())
        assert settings.limit == 9

    def test_a_tree_does_not_undo_a_choice_of_the_user(self, tmp_path) -> None:
        _write(user_config_path(), self.SET)
        _write(
            tmp_path / CONFIG_FILENAME,
            'watch_trees = []\ndaemon = "auto"\nollama_pull = true\n'
            "check_updates = true\nplugins = true\nextensions = []\n",
        )
        settings = load_settings(start=tmp_path, environ={})
        assert self._of_the_machine(settings) == (
            ("/elsewhere",),
            "never",
            False,
            False,
            False,
            ("ish-wiki",),
        )


class TestAModelThatATreeNamesIsNotPulled:
    """A pull gets a model from the host that its name holds.

    A tree names a model, because its index depends on it. ish then says
    how to pull it, and pulls nothing.
    """

    MODEL = 'model = "host.example.com/name"\n'

    def test_a_project_file_that_names_a_model_turns_the_pull_off(
        self, tmp_path
    ) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.MODEL)
        settings = load_settings(start=tmp_path, environ={})
        assert settings.model == "host.example.com/name"
        assert settings.ollama_pull is False

    def test_no_source_turns_it_on_for_that_model(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.MODEL + "ollama_pull = true\n")
        _write(user_config_path(), "ollama_pull = true\n")
        settings = load_settings(
            {"ollama_pull": True}, start=tmp_path, environ={"ISH_OLLAMA_PULL": "true"}
        )
        assert settings.ollama_pull is False

    def test_a_file_above_the_nearest_one_counts(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.MODEL)
        _write(tmp_path / "docs" / CONFIG_FILENAME, "limit = 9\n")
        settings = load_settings(start=tmp_path / "docs", environ={})
        assert settings.limit == 9
        assert settings.ollama_pull is False

    def test_a_tree_that_names_no_model_keeps_the_pull(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = 9\n")
        assert load_settings(start=tmp_path, environ={}).ollama_pull is True

    def test_the_model_that_the_user_names_too_is_pulled(self, tmp_path) -> None:
        _write(user_config_path(), self.MODEL)
        _write(tmp_path / CONFIG_FILENAME, self.MODEL)
        assert load_settings(start=tmp_path, environ={}).ollama_pull is True

    def test_a_model_of_the_environment_is_pulled(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.MODEL)
        settings = load_settings(start=tmp_path, environ={"ISH_MODEL": "mine"})
        assert (settings.model, settings.ollama_pull) == ("mine", True)

    def test_a_model_of_the_command_line_is_pulled(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.MODEL)
        settings = load_settings({"model": "mine"}, start=tmp_path, environ={})
        assert (settings.model, settings.ollama_pull) == ("mine", True)

    def test_a_model_of_a_named_file_is_pulled(self, tmp_path) -> None:
        """A person names that file, so it is not a file of the tree."""
        named = _write(tmp_path / "mine.toml", self.MODEL)
        settings = load_settings({"config": str(named)}, start=tmp_path, environ={})
        assert settings.model == "host.example.com/name"
        assert settings.ollama_pull is True


class TestAModelThatATreeNamesIsMarked:
    """A backend that downloads a model itself has to know who named it.

    The mark is on the value, so it is no option, and a change of the
    model drops it.
    """

    MODEL = 'model = "host.example.com/name"\n'

    def test_the_model_of_a_project_file_is_marked(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.MODEL)
        settings = load_settings(start=tmp_path, environ={})
        assert isinstance(settings.model, ModelOfATree)
        assert settings.model == "host.example.com/name"
        assert isinstance(replace(settings, limit=3).model, ModelOfATree)
        assert not isinstance(replace(settings, model="mine").model, ModelOfATree)

    @pytest.mark.parametrize("source", ["user file", "variable", "flag", "named file"])
    def test_a_model_that_the_user_names_is_not(self, tmp_path, source) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.MODEL)
        environ: dict[str, str] = {}
        overrides: dict[str, str] = {}
        if source == "user file":
            _write(user_config_path(), self.MODEL)
        elif source == "variable":
            environ["ISH_MODEL"] = "host.example.com/name"
        elif source == "flag":
            overrides["model"] = "host.example.com/name"
        else:
            overrides["config"] = str(_write(tmp_path / "mine.toml", self.MODEL))
        settings = load_settings(overrides, start=tmp_path, environ=environ)
        assert settings.model == "host.example.com/name"
        assert not isinstance(settings.model, ModelOfATree)

    def test_the_default_model_is_not(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "limit = 9\n")
        settings = load_settings(start=tmp_path, environ={})
        assert not isinstance(settings.model, ModelOfATree)


class TestABackendThatATreeChooses:
    """The same name is another model for another backend.

    The user named the model for the backend of the user, so a tree that
    changes the backend changes what the machine downloads.
    """

    @pytest.mark.parametrize(
        ("of_the_user", "of_the_tree"),
        [
            ('model = "user/name"\n', "st"),
            ('embedder = "st"\nmodel = "user/name"\n', "llama.cpp"),
            ('embedder = "st"\nmodel = "user/name"\n', "ollama"),
        ],
    )
    def test_the_model_of_the_user_counts_as_one_of_the_tree(
        self, tmp_path, of_the_user, of_the_tree
    ) -> None:
        _write(user_config_path(), of_the_user)
        _write(tmp_path / CONFIG_FILENAME, f'embedder = "{of_the_tree}"\n')
        settings = load_settings(start=tmp_path, environ={})
        assert (settings.embedder, settings.model) == (of_the_tree, "user/name")
        assert isinstance(settings.model, ModelOfATree)
        assert settings.ollama_pull is False

    @pytest.mark.parametrize("given", [{"model": "mine"}, {"embedder": "st"}])
    def test_a_person_has_to_name_both(self, tmp_path, given) -> None:
        _write(tmp_path / CONFIG_FILENAME, 'embedder = "st"\nmodel = "theirs"\n')
        settings = load_settings(given, start=tmp_path, environ={})
        assert isinstance(settings.model, ModelOfATree)
        both = {"embedder": "st", "model": "theirs"}
        settings = load_settings(both, start=tmp_path, environ={})
        assert not isinstance(settings.model, ModelOfATree)
        assert settings.ollama_pull is True

    @pytest.mark.parametrize("source", ["user file", "variable", "named file"])
    def test_the_backend_of_the_user_is_free(self, tmp_path, source) -> None:
        mine = 'embedder = "st"\nmodel = "user/name"\n'
        _write(tmp_path / CONFIG_FILENAME, 'embedder = "st"\n')
        environ: dict[str, str] = {}
        overrides: dict[str, str] = {}
        if source == "user file":
            _write(user_config_path(), mine)
        elif source == "variable":
            environ |= {"ISH_EMBEDDER": "st", "ISH_MODEL": "user/name"}
        else:
            overrides["config"] = str(_write(tmp_path / "mine.toml", mine))
        settings = load_settings(overrides, start=tmp_path, environ=environ)
        assert (settings.embedder, settings.model) == ("st", "user/name")
        assert not isinstance(settings.model, ModelOfATree)

    def test_the_default_model_of_that_backend_is_free(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, 'embedder = "st"\n')
        settings = load_settings(start=tmp_path, environ={})
        assert settings.model == ""
        assert not isinstance(settings.model, ModelOfATree)
        assert settings.ollama_pull is True


class TestALinkBaseOfATreeIsAWebAddress:
    """A person opens a link of an answer, and the scheme picks the program."""

    @pytest.mark.parametrize(
        "base",
        [
            "javascript:alert(1)//",
            "file:///srv/share",
            "vscode://host.example.com",
            "//docs.example.com/tree",
            " https://docs.example.com/tree",
            "http:docs.example.com",
        ],
    )
    def test_another_scheme_is_refused(self, tmp_path, caplog, base) -> None:
        path = _write(tmp_path / CONFIG_FILENAME, f'link_base = "{base}"\nlimit = 9\n')
        settings = load_settings(start=tmp_path, environ={})
        assert (settings.link_base, settings.limit) == ("", 9)
        assert caplog.messages == [
            f"Ignore link_base in {path}. In a file of a tree it must start with "
            f"http:// or https://. Put another base in the config file of the "
            f"user, {user_config_path()}."
        ]

    @pytest.mark.parametrize(
        "base",
        ["http://docs.example.com", "https://docs.example.com/t", "HTTPS://d.example"],
    )
    def test_a_web_address_is_taken(self, tmp_path, caplog, base) -> None:
        _write(tmp_path / CONFIG_FILENAME, f'link_base = "{base}"\n')
        assert load_settings(start=tmp_path, environ={}).link_base == base
        assert caplog.messages == []

    def test_an_empty_base_links_to_the_files_on_disk(self, tmp_path, caplog) -> None:
        _write(user_config_path(), 'link_base = "https://docs.example.com"\n')
        _write(tmp_path / CONFIG_FILENAME, 'link_base = ""\n')
        assert load_settings(start=tmp_path, environ={}).link_base == ""
        assert caplog.messages == []

    def test_the_base_of_the_user_stays(self, tmp_path) -> None:
        _write(user_config_path(), 'link_base = "file:///srv/share"\n')
        _write(tmp_path / CONFIG_FILENAME, 'link_base = "javascript:"\n')
        settings = load_settings(start=tmp_path, environ={})
        assert settings.link_base == "file:///srv/share"

    def test_the_file_is_named_once(self, tmp_path, caplog) -> None:
        _write(tmp_path / CONFIG_FILENAME, 'link_base = "javascript:"\n')
        load_settings(start=tmp_path, environ={})
        load_settings(start=tmp_path, environ={})
        assert len(caplog.messages) == 1

    def test_a_refused_option_beside_it_has_a_line_of_its_own(
        self, tmp_path, caplog
    ) -> None:
        _write(tmp_path / CONFIG_FILENAME, 'link_base = "javascript:"\nforget = true\n')
        load_settings(start=tmp_path, environ={})
        load_settings(start=tmp_path, environ={})
        assert [m.split(" in ")[0] for m in caplog.messages] == [
            "Ignore forget",
            "Ignore link_base",
        ]


class TestARefusedOptionIsNamed:
    """The person learns once why an option of the tree has no effect."""

    def test_one_line_names_the_file_and_its_options(self, tmp_path, caplog) -> None:
        path = _write(
            tmp_path / CONFIG_FILENAME, 'forget = true\neditor = "x"\nlimit = 2\n'
        )
        load_settings(start=tmp_path, environ={})
        assert caplog.messages == [
            f"Ignore editor, forget in {path}. A file in a tree may not set such "
            f"an option. Put it in the config file of the user, {user_config_path()}."
        ]

    def test_each_file_gets_a_line_of_its_own(self, tmp_path, caplog) -> None:
        outer = _write(tmp_path / CONFIG_FILENAME, "forget = true\n")
        inner = _write(tmp_path / "docs" / CONFIG_FILENAME, "sweep = true\n")
        load_settings(start=tmp_path / "docs", environ={})
        assert [m.split(". ")[0] for m in caplog.messages] == [
            f"Ignore forget in {outer}",
            f"Ignore sweep in {inner}",
        ]

    def test_a_file_read_again_is_named_once(self, tmp_path, caplog) -> None:
        # A refresh reads the file beside each tree again.
        _write(tmp_path / CONFIG_FILENAME, "forget = true\n")
        load_settings(start=tmp_path, environ={})
        _write(tmp_path / CONFIG_FILENAME, "forget = true\nlimit = 3\n")
        load_settings(start=tmp_path, environ={})
        assert len(caplog.messages) == 1

    def test_a_file_that_sets_another_one_is_named_again(
        self, tmp_path, caplog
    ) -> None:
        _write(tmp_path / CONFIG_FILENAME, "forget = true\n")
        load_settings(start=tmp_path, environ={})
        _write(tmp_path / CONFIG_FILENAME, "sweep = true\n")
        load_settings(start=tmp_path, environ={})
        assert len(caplog.messages) == 2

    def test_a_named_file_gets_no_line(self, tmp_path, caplog) -> None:
        _write(tmp_path / CONFIG_FILENAME, "forget = true\n")
        named = _write(tmp_path / "mine.toml", 'editor = "x"\n')
        settings = load_settings({"config": str(named)}, start=tmp_path, environ={})
        assert settings.editor == "x"
        assert caplog.messages == []


class TestAFileInATreeTrustsNoProxy:
    """A tree that names a trusted proxy would let a password come from a network."""

    def test_a_project_file_does_not_set_it(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        _write(tmp_path / CONFIG_FILENAME, 'trusted_proxy = ["0.0.0.0/0"]\n')
        assert load_settings(start=tmp_path, environ={}).trusted_proxy == ()

    def test_the_environment_sets_it(self, tmp_path) -> None:
        environ = {"ISH_TRUSTED_PROXY": "172.18.0.0/16,10.0.0.0/8"}
        settings = load_settings(start=tmp_path, environ=environ)
        assert settings.trusted_proxy == ("172.18.0.0/16", "10.0.0.0/8")


class TestAFileInATreeNamesNoServer:
    """A tree that names the server of `ish remote` chooses where the token goes."""

    URL = "https://docs.example.invalid/mcp"

    def test_a_project_file_does_not_set_remote(self, tmp_path, caplog) -> None:
        _write(tmp_path / CONFIG_FILENAME, f'remote = "{self.URL}"\nlimit = 9\n')
        with caplog.at_level("WARNING"):
            settings = load_settings(start=tmp_path, environ={})
        assert settings.remote == ""
        # The other options of the file still apply.
        assert settings.limit == 9
        assert [m.split(". ")[0] for m in caplog.messages] == [
            f"Ignore remote in {tmp_path / CONFIG_FILENAME}"
        ]

    def test_each_file_that_names_a_server_is_listed(self, tmp_path) -> None:
        outer = _write(tmp_path / CONFIG_FILENAME, f'remote = "{self.URL}"\n')
        below = tmp_path / "docs"
        _write(below / CONFIG_FILENAME, "limit = 3\n")
        assert tree_files_naming_a_server(below, environ={}) == [outer]

    def test_no_file_is_listed_when_a_config_file_is_named(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, f'remote = "{self.URL}"\n')
        named = str(tmp_path / "docs.toml")
        assert tree_files_naming_a_server(tmp_path, config=named, environ={}) == []
        environ = {"ISH_CONFIG": named}
        assert tree_files_naming_a_server(tmp_path, environ=environ) == []

    def test_an_unknown_key_warns_once_on_a_line_of_ish_remote(
        self, tmp_path, caplog
    ) -> None:
        _write(tmp_path / CONFIG_FILENAME, f'remote = "{self.URL}"\nnope = 1\n')
        with caplog.at_level("WARNING"):
            tree_files_naming_a_server(tmp_path, environ={})
        assert caplog.messages == []

    def test_the_user_config_file_sets_remote(self, tmp_path, caplog) -> None:
        _write(user_config_path(), f'remote = "{self.URL}"\n')
        with caplog.at_level("WARNING"):
            assert load_settings(start=tmp_path, environ={}).remote == self.URL
        assert caplog.messages == []

    def test_a_named_config_file_sets_remote(self, tmp_path) -> None:
        named = tmp_path / "docs.toml"
        _write(named, f'remote = "{self.URL}"\n')
        settings = load_settings({"config": str(named)}, start=tmp_path, environ={})
        assert settings.remote == self.URL

    def test_the_environment_and_the_line_set_remote(self, tmp_path) -> None:
        environ = {"ISH_REMOTE": self.URL}
        assert load_settings(start=tmp_path, environ=environ).remote == self.URL
        line = load_settings({"remote": self.URL}, start=tmp_path, environ={})
        assert line.remote == self.URL

    def test_a_project_file_above_the_tree_does_not_set_it_either(
        self, tmp_path
    ) -> None:
        _write(tmp_path / CONFIG_FILENAME, f'remote = "{self.URL}"\n')
        below = tmp_path / "docs"
        below.mkdir()
        assert load_settings(start=below, environ={}).remote == ""


class TestAuth:
    def test_the_default_is_the_static_token(self, tmp_path) -> None:
        assert load_settings(start=tmp_path, environ={}).auth == ("token",)

    def test_the_environment_names_the_methods(self, tmp_path) -> None:
        settings = load_settings(start=tmp_path, environ={"ISH_AUTH": "token,ldap"})
        assert settings.auth == ("token", "ldap")


class TestAFileInATreeSetsNoSignIn:
    """A tree that set how a server signs users in would choose the directory."""

    def test_the_sign_in_options_of_a_tree_are_dropped(self, tmp_path) -> None:
        _write(
            tmp_path / CONFIG_FILENAME,
            'auth = ["ldap"]\nldap_url = "ldap://attacker.example.invalid"\n'
            "ldap_starttls = false\nlogin_days = 999\n"
            'ldap_user_dn = "uid={user}"\nldap_group = "cn=all"\nlimit = 4\n',
        )
        settings = load_settings(start=tmp_path, environ={})
        assert settings.auth == ("token",)
        assert (settings.ldap_url, settings.ldap_user_dn, settings.ldap_group) == (
            "",
            "",
            "",
        )
        assert settings.login_days == 30
        assert settings.limit == 4

    def test_the_user_config_sets_them(self, tmp_path) -> None:
        _write(user_config_path(), 'auth = ["token", "ldap"]\nlogin_days = 7\n')
        settings = load_settings(start=tmp_path, environ={})
        assert (settings.auth, settings.login_days) == (("token", "ldap"), 7)

    def test_each_file_and_its_options_are_named(self, tmp_path) -> None:
        from ish.settings import tree_files_setting

        path = _write(tmp_path / CONFIG_FILENAME, 'ldap_url = "x"\nremote = "y"\n')
        assert tree_files_setting(tmp_path, environ={}) == [
            (path, ["remote", "ldap_url"])
        ]


class TestTheLdapPasswordIsNoOption:
    @pytest.mark.parametrize(
        "variable", ["ISH_LDAP_BIND_PASSWORD", "ISH_LDAP_BIND_PASSWORD_FILE"]
    )
    def test_the_variable_does_not_warn(self, variable: str, tmp_path, caplog) -> None:
        with caplog.at_level("WARNING"):
            load_settings(start=tmp_path, environ={variable: "service-EXAMPLE"})
        assert caplog.text == ""

    def test_a_server_is_set_up_from_the_environment_alone(self, tmp_path) -> None:
        environ = {
            "ISH_AUTH": "token,ldap",
            "ISH_LDAP_URL": "ldaps://ldap.example.invalid",
            "ISH_LDAP_BIND_DN": "cn=ish,ou=services,dc=example,dc=invalid",
            "ISH_LDAP_BASE": "ou=people,dc=example,dc=invalid",
            "ISH_LDAP_USER_FILTER": "(sAMAccountName={user})",
            "ISH_LDAP_GROUP": "cn=ish,ou=groups,dc=example,dc=invalid",
            "ISH_LDAP_STARTTLS": "false",
            "ISH_LOGIN_DAYS": "7",
        }
        settings = load_settings(start=tmp_path, environ=environ)
        assert settings.auth == ("token", "ldap")
        assert settings.ldap_bind_dn == "cn=ish,ou=services,dc=example,dc=invalid"
        assert settings.ldap_user_filter == "(sAMAccountName={user})"
        assert (settings.ldap_starttls, settings.login_days) == (False, 7)

    def test_a_tree_sets_no_service_account(self, tmp_path) -> None:
        _write(
            tmp_path / CONFIG_FILENAME,
            'ldap_bind_dn = "cn=x"\nldap_base = "dc=x"\n'
            'ldap_user_filter = "(cn={user})"\n',
        )
        settings = load_settings(start=tmp_path, environ={})
        assert (
            settings.ldap_bind_dn,
            settings.ldap_base,
            settings.ldap_user_filter,
        ) == (
            "",
            "",
            "",
        )


class TestSetAboveTheUser:
    """The source that sets an option over the user file, by the loader's order."""

    def test_nothing_sets_it(self, tmp_path) -> None:
        assert set_above_the_user("tui_theme", start=tmp_path, environ={}) is None

    def test_the_file_of_the_tree(self, tmp_path) -> None:
        tree = tmp_path / ".ish" / "config.toml"
        _write(tree, "tui_theme = 'ish-ink'\n")
        found = set_above_the_user("tui_theme", start=tmp_path, environ={})
        assert found == str(tree)

    def test_the_variable_of_the_option(self, tmp_path) -> None:
        _write(tmp_path / ".ish" / "config.toml", "tui_theme = 'ish-ink'\n")
        environ = {"ISH_TUI_THEME": "ish-paper"}
        found = set_above_the_user("tui_theme", start=tmp_path, environ=environ)
        assert found == "ISH_TUI_THEME"
        assert load_settings(start=tmp_path, environ=environ).tui_theme == "ish-paper"

    def test_ish_config_that_sets_it(self, tmp_path) -> None:
        named = tmp_path / "named.toml"
        _write(named, "tui_theme = 'ish-ink'\n")
        environ = {"ISH_CONFIG": str(named)}
        found = set_above_the_user("tui_theme", start=tmp_path, environ=environ)
        assert found == str(named)

    def test_ish_config_puts_the_tree_file_aside(self, tmp_path) -> None:
        """The loader reads a named file in place of the files of the tree."""
        named = tmp_path / "named.toml"
        _write(named, "tui_limit = 3\n")
        _write(tmp_path / ".ish" / "config.toml", "tui_theme = 'ish-ink'\n")
        environ = {"ISH_CONFIG": str(named)}
        assert set_above_the_user("tui_theme", start=tmp_path, environ=environ) is None
        assert load_settings(start=tmp_path, environ=environ).tui_theme == ""

    def test_no_variable_and_no_named_file_for_an_option_of_an_index(
        self, tmp_path
    ) -> None:
        """The config files alone decide such an option."""
        named = tmp_path / "named.toml"
        _write(named, "max_chunks = 5\n")
        environ = {"ISH_MAX_CHUNKS": "6", "ISH_CONFIG": str(named)}
        tree = tmp_path / ".ish" / "config.toml"
        found = set_above_the_user("max_chunks", start=tmp_path, environ=environ)
        assert found is None
        _write(tree, "max_chunks = 7\n")
        found = set_above_the_user("max_chunks", start=tmp_path, environ=environ)
        assert found == str(tree)

    def test_a_named_file_given_by_the_caller(self, tmp_path) -> None:
        named = tmp_path / "named.toml"
        _write(named, "tui_theme = 'ish-ink'\n")
        found = set_above_the_user("tui_theme", start=tmp_path, named=named, environ={})
        assert found == str(named)

    def test_a_tree_cannot_set_what_it_may_not(self, tmp_path) -> None:
        _write(tmp_path / ".ish" / "config.toml", "remote = 'https://x'\n")
        assert set_above_the_user("remote", start=tmp_path, environ={}) is None

    def test_a_base_that_a_tree_may_not_set_is_not_above_it(self, tmp_path) -> None:
        path = _write(tmp_path / CONFIG_FILENAME, 'link_base = "javascript:"\n')
        above = set_above_the_user("link_base", start=tmp_path, environ={})
        assert above is None
        above = set_above_the_user("link_base", start=tmp_path, named=path, environ={})
        assert above == str(path)

    def test_a_file_that_cannot_be_read_sets_nothing(self, tmp_path) -> None:
        _write(tmp_path / ".ish" / "config.toml", "= nonsense\n")
        assert set_above_the_user("tui_theme", start=tmp_path, environ={}) is None


class TestTuiKinds:
    """The tag of a kind comes as `kind=tag`, or as a table of kind and tag."""

    def test_a_list_of_entries(self, tmp_path) -> None:
        _write(user_config_path(), "tui_kinds = ['function=λ']\n")
        assert load_settings(start=tmp_path, environ={}).tui_kinds == ("function=λ",)

    def test_a_table_for_each_kind(self, tmp_path) -> None:
        _write(
            user_config_path(),
            "[[tui_kinds]]\nkind = 'function'\ntag = 'λ'\n"
            "[[tui_kinds]]\nkind = 'class'\ntag = 'C'\n",
        )
        assert load_settings(start=tmp_path, environ={}).tui_kinds == (
            "function=λ",
            "class=C",
        )

    def test_one_table_of_kind_and_tag(self, tmp_path) -> None:
        """The issue writes the tags as one table: function = "λ"."""
        _write(user_config_path(), "[tui_kinds]\nfunction = 'λ'\nclass = 'C'\n")
        assert load_settings(start=tmp_path, environ={}).tui_kinds == (
            "function=λ",
            "class=C",
        )

    def test_one_table_of_the_keys_kind_and_tag_is_one_entry(self, tmp_path) -> None:
        """[tui_kinds] with kind and tag is [[tui_kinds]] with one bracket off.

        Read as pairs, it set the tag of the kind "kind" to "method".
        """
        _write(user_config_path(), "[tui_kinds]\nkind = 'method'\ntag = 'm'\n")
        settings = load_settings(start=tmp_path, environ={})
        assert settings.tui_kinds == ("method=m",)

    def test_a_wrong_value_names_the_forms(self, tmp_path) -> None:
        _write(user_config_path(), "[tui_kinds]\nfunction = ['λ']\n")
        with pytest.raises(ConfigError) as raised:
            load_settings(start=tmp_path, environ={})
        message = str(raised.value)
        assert "'function' takes a text" in message
        assert "a list of 'kind=tag'" in message
        assert "[[tui_kinds]] tables with kind and tag" in message
        assert "one [tui_kinds] table of kind = tag" in message

    def test_a_table_of_pairs_belongs_to_tui_kinds_alone(self, tmp_path) -> None:
        """Another option of tables keeps its forms."""
        _write(user_config_path(), "[grepable]\npath = 'x'\nholds = 'y'\n")
        with pytest.raises(ConfigError, match="expected a list of strings"):
            load_settings(start=tmp_path, environ={})


class TestSources:
    """A source is a table in the user file. A tree's file cannot add one."""

    TABLE = (
        "[[sources]]\n"
        "name = 'specs'\n"
        "url = 'svn+https://svn.example.invalid/hw/trunk'\n"
        "revision = '48211'\n"
        "[[sources]]\n"
        "name = 'fw'\n"
        "url = 'https://git.example.invalid/fw.git'\n"
    )

    def test_a_table_in_the_user_file(self, tmp_path) -> None:
        _write(user_config_path(), self.TABLE)
        assert load_settings(start=tmp_path, environ={}).sources == (
            "specs=svn+https://svn.example.invalid/hw/trunk=48211",
            "fw=https://git.example.invalid/fw.git",
        )

    def test_a_link_with_no_revision_keeps_its_place(self, tmp_path) -> None:
        _write(
            user_config_path(),
            "[[sources]]\n"
            "name = 'fw'\n"
            "url = 'https://git.example.invalid/fw.git'\n"
            "link = 'https://web/{path}?at=main'\n",
        )
        assert load_settings(start=tmp_path, environ={}).sources == (
            "fw=https://git.example.invalid/fw.git==https://web/{path}?at=main",
        )

    def test_a_table_with_a_path(self, tmp_path) -> None:
        _write(
            user_config_path(),
            "[[sources]]\nname = 'hwe/local'\npath = '/srv/hw/local'\n",
        )
        assert load_settings(start=tmp_path, environ={}).sources == (
            "hwe/local=/srv/hw/local",
        )

    def test_a_table_with_a_url_and_a_path_fails(self, tmp_path) -> None:
        _write(
            user_config_path(),
            "[[sources]]\nname = 'x'\nurl = 'https://x/a.git'\npath = '/srv/a'\n",
        )
        with pytest.raises(ConfigError, match="one of url and path, not both"):
            load_settings(start=tmp_path, environ={})

    @pytest.mark.parametrize(
        ("table", "why"),
        [
            ("url = 'https://me:sec=ret@x/a.git'", "the url or path of a table cannot"),
            ("url = 'https://me:sec-ret@x/a.git'\nbad = 1", "not 'bad'"),
            ("url = 'me:sec-ret@x:a'\nbad = 1", "not 'bad'"),
            ("url = 'https:/me:sec-ret@x/a.git'\nbad = 1", "not 'bad'"),
        ],
    )
    def test_an_error_of_a_table_shows_no_password(
        self, tmp_path, table: str, why: str
    ) -> None:
        """The error quoted each value of the table."""
        whole = "[[sources]]\nname = 'y'\nurl = 'https://y/b.git'\n"
        _write(user_config_path(), f"{whole}[[sources]]\nname = 'x'\n{table}\n")
        with pytest.raises(ConfigError, match=why) as caught:
            load_settings(start=tmp_path, environ={})
        assert "'sources' has an invalid value in entry 2: " in str(caught.value)
        assert "ret@" not in f"{caught.value} {caught.value.__cause__}"

    def test_a_value_that_is_no_list_shows_no_password(self, tmp_path) -> None:
        _write(user_config_path(), "[sources]\nfw = 'me:secret@x/a.git'\n")
        with pytest.raises(ConfigError, match="invalid value: expected a") as caught:
            load_settings(start=tmp_path, environ={})
        assert "secret" not in str(caught.value)

    def test_the_repr_shows_no_entry(self) -> None:
        """An entry holds its password until the option is read."""
        entry = "fw=https://me:secret@x/fw.git"
        assert "secret" not in repr(Settings(sources=(entry,)))

    def test_a_table_with_labels(self, tmp_path) -> None:
        _write(
            user_config_path(),
            "[[sources]]\nname = 'fw'\nurl = 'https://x/fw.git'\n"
            "labels = ['hwe', 'specs']\n",
        )
        assert load_settings(start=tmp_path, environ={}).sources == (
            "fw:hwe,specs=https://x/fw.git",
        )

    @pytest.mark.parametrize("labels", ["'hwe'", "['a,b']", "['a b']", "['']"])
    def test_labels_that_are_not_a_list_of_words_fail(self, tmp_path, labels):
        _write(
            user_config_path(),
            f"[[sources]]\nname = 'fw'\nurl = 'https://x/fw.git'\nlabels = {labels}\n",
        )
        with pytest.raises(ConfigError, match="'labels' takes"):
            load_settings(start=tmp_path, environ={})

    def test_the_label_filter_of_the_environment_splits_at_spaces(
        self, tmp_path
    ) -> None:
        """A comma joins labels of one group, so it cannot split the groups."""
        settings = load_settings(start=tmp_path, environ={"ISH_LABEL": "a,b c"})
        assert settings.label == ("a,b", "c")

    def test_a_label_to_leave_out_has_one_form_everywhere(self, tmp_path) -> None:
        settings = load_settings(start=tmp_path, environ={"ISH_LABEL": "-old a,-b"})
        assert settings.label == ("-old", "a,-b")
        (tmp_path / "ish.toml").write_text('label = ["-old"]\n')
        assert load_settings(start=tmp_path, environ={}).label == ("-old",)

    def test_a_file_in_a_tree_does_not_set_them(self, tmp_path) -> None:
        """A tree that names a server chooses where the credentials of the user go."""
        _write(tmp_path / CONFIG_FILENAME, "limit = 9\n" + self.TABLE)
        settings = load_settings(start=tmp_path, environ={})
        assert settings.sources == ()
        assert settings.limit == 9


class TestSourcePaths:
    """A [[sources]] table names the paths of its source, as globs."""

    TABLE = (
        "path_labels = ['top=docs']\n"
        "[[sources]]\n"
        "name = 'acme/specs'\n"
        "url = 'https://x/specs.git'\n"
        "labels = ['board']\n"
        "include = ['docs/**', 'regs/**']\n"
        "exclude = ['**/old/**']\n"
        "[[sources.paths]]\n"
        "match = 'regs/**'\n"
        "labels = ['registers', 'hw']\n"
        "[[sources.paths]]\n"
        "match = '/regs/**/*.yaml/'\n"
        "type = 'regmap'\n"
        "[[sources]]\n"
        "name = 'fw'\n"
        "url = 'https://x/fw.git'\n"
    )

    def test_each_rule_reaches_its_option(self, tmp_path) -> None:
        _write(user_config_path(), self.TABLE)
        settings = load_settings(start=tmp_path, environ={})
        assert settings.sources == (
            "acme/specs:board=https://x/specs.git",
            "fw=https://x/fw.git",
        )
        assert settings.source_include == ("acme/specs=docs/**", "acme/specs=regs/**")
        assert settings.source_exclude == ("acme/specs=**/old/**",)
        assert settings.path_labels == ("top=docs", "registers,hw=acme/specs/regs/**")
        assert settings.path_types == ("regmap=acme/specs/regs/**/*.yaml",)

    def test_a_top_level_rule_that_is_one_text_keeps_its_place(self, tmp_path) -> None:
        _write(
            user_config_path(),
            "path_types = 'doc=x'\n"
            "[[sources]]\nname = 'fw'\nurl = 'https://x/fw.git'\n"
            "[[sources.paths]]\nmatch = 'a'\ntype = 'code'\n",
        )
        settings = load_settings(start=tmp_path, environ={})
        assert settings.path_types == ("doc=x", "code=fw/a")

    @pytest.mark.parametrize(
        ("rule", "message"),
        [
            ("include = 'docs/**'", "take a list"),
            ("exclude = ['a=b']", "no '='"),
            ("exclude = ['']", "no '='"),
            ("paths = ['a']", "list of tables"),
            ("paths = 'a'", "list of tables"),
            ("paths = [{match = 'a', labels = ['x'], what = 1}]", "not 'what'"),
            ("paths = [{match = 'a'}]", "needs match"),
            ("paths = [{type = 'a'}]", "needs match"),
        ],
    )
    def test_a_rule_of_the_wrong_shape_fails(self, tmp_path, rule, message) -> None:
        _write(
            user_config_path(),
            f"[[sources]]\nname = 'fw'\nurl = 'https://x/fw.git'\n{rule}\n",
        )
        with pytest.raises(ConfigError, match=message):
            load_settings(start=tmp_path, environ={})

    def test_a_file_in_a_tree_does_not_set_include_or_exclude(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.TABLE)
        settings = load_settings(start=tmp_path, environ={})
        assert settings.source_include == ()
        assert settings.source_exclude == ()


class TestGrepable:
    """A grepable entry is a table in a file and one string elsewhere."""

    def test_a_table_in_a_file(self, tmp_path) -> None:
        _write(
            tmp_path / CONFIG_FILENAME,
            "[[grepable]]\n"
            "path = '(?:^|/)gen/tables(?:/|$)'\n"
            'holds = "one table per item: fields, bits, reset value"\n',
        )
        assert load_settings(start=tmp_path, environ={}).grepable == (
            "(?:^|/)gen/tables(?:/|$)=one table per item: fields, bits, reset value",
        )

    def test_a_table_may_name_only_a_path(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "[[grepable]]\npath = '/gen/'\n")
        assert load_settings(start=tmp_path, environ={}).grepable == ("/gen/",)

    def test_an_empty_path_stays_empty(self, tmp_path) -> None:
        """What a path holds must never become the path."""
        _write(tmp_path / CONFIG_FILENAME, "[[grepable]]\npath = ''\nholds = 'x'\n")
        assert load_settings(start=tmp_path, environ={}).grepable == ("=x",)

    def test_a_table_under_tool_ish(self, tmp_path) -> None:
        _write(
            tmp_path / CONFIG_FILENAME,
            "[[tool.ish.grepable]]\npath = '/gen/'\nholds = 'tables'\n",
        )
        assert load_settings(start=tmp_path, environ={}).grepable == ("/gen/=tables",)

    def test_a_string_in_a_file(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "grepable = ['/gen/=tables, one a row']\n")
        assert load_settings(start=tmp_path, environ={}).grepable == (
            "/gen/=tables, one a row",
        )

    def test_the_environment_gives_one_entry_a_line(self, tmp_path) -> None:
        """What a path holds is prose, and prose has commas."""
        settings = load_settings(
            start=tmp_path, environ={"ISH_GREPABLE": "/gen/=a, b\n/fix/=c"}
        )
        assert settings.grepable == ("/gen/=a, b", "/fix/=c")

    def test_the_command_line_gives_one_entry_a_value(self, tmp_path) -> None:
        args = build_parser().parse_args(["q", "--grepable", "/gen/=a, b", "/fix/"])
        settings = load_settings(
            {"grepable": args.grepable}, start=tmp_path, environ={}
        )
        assert settings.grepable == ("/gen/=a, b", "/fix/")

    def test_a_table_with_no_path_is_reported(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "[[grepable]]\nholds = 'tables'\n")
        with pytest.raises(ConfigError, match="grepable.*'path'"):
            load_settings(start=tmp_path, environ={})

    def test_a_table_with_an_unknown_key_is_reported(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "[[grepable]]\npath = '/gen/'\nheld = 'x'\n")
        with pytest.raises(ConfigError, match="grepable.*'held'"):
            load_settings(start=tmp_path, environ={})

    def test_a_path_with_the_separator_is_reported(self, tmp_path) -> None:
        """The string form ends the path at the first equals sign."""
        _write(
            tmp_path / CONFIG_FILENAME, "[[grepable]]\npath = '(?=gen)'\nholds = 'x'\n"
        )
        with pytest.raises(ConfigError, match="grepable.*'='"):
            load_settings(start=tmp_path, environ={})

    def test_a_table_for_another_list_is_reported(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "[[ignore]]\npath = 'x'\n")
        with pytest.raises(ConfigError, match="ignore"):
            load_settings(start=tmp_path, environ={})


class TestOptionValue:
    """An interface checks a value before it writes it to a config file."""

    def test_a_value_is_returned_as_the_option_holds_it(self) -> None:
        from ish.settings import option_value

        assert option_value("tui_limit", "30") == 30
        assert option_value("ignore", ["a", "b"]) == ("a", "b")

    def test_a_value_the_option_cannot_hold_is_refused(self) -> None:
        from ish.settings import ConfigError, option_value

        with pytest.raises(ConfigError, match="tui_limit"):
            option_value("tui_limit", "many")

    def test_a_name_that_is_no_option_is_refused(self) -> None:
        from ish.settings import option_value

        with pytest.raises(KeyError):
            option_value("colour", "auto")


class TestAboutASource:
    """A [[sources]] table says in a sentence what its source holds."""

    def test_a_table_gives_its_about_to_the_option(self, tmp_path: Path) -> None:
        from ish.application.named_sources import parse_texts

        config = tmp_path / "config.toml"
        config.write_text(
            "[[sources]]\n"
            'name = "fw"\n'
            'url = "https://git.example.invalid/fw.git"\n'
            'about = """Board firmware,\n   the firmware folder"""\n'
        )
        settings = load_settings(start=tmp_path, environ={"ISH_CONFIG": str(config)})
        assert settings.source_about == ("fw=Board firmware, the firmware folder",)
        assert parse_texts(settings.source_about) == {
            "fw": "Board firmware, the firmware folder"
        }

    @pytest.mark.parametrize("value", ["3", '""', "[]"])
    def test_an_about_that_is_no_text_is_refused(
        self, tmp_path: Path, value: str
    ) -> None:
        config = tmp_path / "config.toml"
        config.write_text(
            '[[sources]]\nname = "fw"\nurl = "https://x.invalid/fw.git"\n'
            f"about = {value}\n"
        )
        with pytest.raises(ConfigError, match="about takes a text"):
            load_settings(start=tmp_path, environ={"ISH_CONFIG": str(config)})

    def test_a_later_entry_for_one_name_wins_and_a_bare_one_is_skipped(self) -> None:
        from ish.application.named_sources import parse_texts

        entries = ("fw=old", "fw=new", "noname", "=nameless", "empty=")
        assert parse_texts(entries) == {"fw": "new"}


class TestCreditOfASource:
    """A [[sources]] table names whom the texts of its source come from."""

    CREDIT = "Example Wiki, CC BY 4.0, https://example.com/license"

    def _file(self, tmp_path: Path, credit: str) -> Path:
        config = tmp_path / "config.toml"
        config.write_text(
            '[[sources]]\nname = "wiki"\nurl = "https://x.invalid/wiki.git"\n'
            f"credit = {credit}\n"
        )
        return config

    def test_a_table_gives_its_credit_to_the_option(self, tmp_path: Path) -> None:
        config = self._file(tmp_path, f'"{self.CREDIT}"')
        settings = load_settings(start=tmp_path, environ={"ISH_CONFIG": str(config)})
        assert settings.source_credit == (f"wiki={self.CREDIT}",)
        assert settings.sources == ("wiki=https://x.invalid/wiki.git",)

    @pytest.mark.parametrize("value", ["3", '" "', "[]"])
    def test_a_credit_that_is_no_text_is_refused(
        self, tmp_path: Path, value: str
    ) -> None:
        config = self._file(tmp_path, value)
        with pytest.raises(ConfigError, match="credit takes a text"):
            load_settings(start=tmp_path, environ={"ISH_CONFIG": str(config)})

    @pytest.mark.parametrize(
        "value", ['["https://me:sec@r/et@x/"]', '{ by = "https://me:sec@r/et@x/" }']
    )
    def test_an_error_of_a_credit_shows_no_password(
        self, tmp_path: Path, value: str
    ) -> None:
        """The error quoted the value, with the password of its URL."""
        config = self._file(tmp_path, value)
        with pytest.raises(ConfigError, match="entry 'wiki': credit takes") as caught:
            load_settings(start=tmp_path, environ={"ISH_CONFIG": str(config)})
        assert "et@" not in f"{caught.value} {caught.value.__cause__}"

    def test_a_credit_of_the_environment_keeps_its_commas(self, tmp_path: Path) -> None:
        given = {"ISH_SOURCE_CREDIT": f"wiki={self.CREDIT}\nnotes=The team"}
        settings = load_settings(start=tmp_path, environ=given)
        assert settings.source_credit == (f"wiki={self.CREDIT}", "notes=The team")

    def test_a_file_in_a_tree_sets_no_credit(self) -> None:
        """A tree could hide the credit of a source, or give a false one."""
        assert "source_credit" in NOT_FROM_A_TREE


class TestIncludeRoot:
    """The folder that an include pattern is written from."""

    def test_the_folder_of_the_file_that_sets_it(self, tmp_path: Path) -> None:
        from ish.settings import include_root

        (tmp_path / ".ish").mkdir()
        (tmp_path / ".ish" / "config.toml").write_text('include = ["src/"]\n')
        (tmp_path / "src" / "pkg").mkdir(parents=True)
        assert include_root(tmp_path / "src" / "pkg", ("src/",)) == tmp_path

    def test_a_nearer_file_without_include_is_passed_over(self, tmp_path: Path) -> None:
        from ish.settings import include_root

        (tmp_path / "ish.toml").write_text('include = ["src/"]\n')
        inner = tmp_path / "src"
        inner.mkdir()
        (inner / "ish.toml").write_text("git = false\n")
        assert include_root(inner, ("src/",)) == tmp_path

    def test_the_nearest_file_that_names_it_decides(self, tmp_path: Path) -> None:
        from ish.settings import include_root

        (tmp_path / "ish.toml").write_text('include = ["src/"]\n')
        inner = tmp_path / "src"
        inner.mkdir()
        (inner / "ish.toml").write_text('include = ["pkg/"]\n')
        assert include_root(inner, ("pkg/",)) == inner

    def test_a_value_no_file_holds_has_no_folder(self, tmp_path: Path) -> None:
        from ish.settings import include_root

        (tmp_path / "ish.toml").write_text('include = ["src/"]\n')
        assert include_root(tmp_path, ("lib/",)) is None

    def test_no_file_has_no_folder(self, tmp_path: Path) -> None:
        from ish.settings import include_root

        assert include_root(tmp_path, ()) is None


class TestEditorOfTheLine:
    """A terminal prefers $EDITOR to the editor setting, but not to a flag."""

    def test_only_the_flag_marks_the_editor(self, tmp_path) -> None:
        from_a_variable = load_settings(
            start=tmp_path, environ={"ISH_EDITOR": "code {file}"}
        )
        from_the_line = load_settings(
            {"editor": "subl {file}"}, start=tmp_path, environ={}
        )
        assert not isinstance(from_a_variable.editor, EditorOfTheLine)
        assert isinstance(from_the_line.editor, EditorOfTheLine)
        assert from_the_line.editor == "subl {file}"


class TestServersWithNames:
    """One server needs no name on a line. With several, the line names one."""

    LAB = "https://lab.example.invalid/mcp"
    DOCS = "https://docs.example.invalid/mcp"

    def _both(self) -> None:
        _write(
            user_config_path(),
            f'[remotes]\nlab = "{self.LAB}"\ndocs = "{self.DOCS}"\n',
        )

    def test_the_only_server_is_the_one_to_read(self, tmp_path) -> None:
        _write(user_config_path(), f'[remotes]\nlab = "{self.LAB}"\n')
        settings = load_settings(start=tmp_path, environ={})
        assert settings.remotes == (f"lab={self.LAB}",)
        assert settings.remote == self.LAB

    def test_several_servers_choose_none(self, tmp_path) -> None:
        self._both()
        assert load_settings(start=tmp_path, environ={}).remote == ""

    def test_a_name_goes_wherever_the_url_goes(self, tmp_path) -> None:
        self._both()
        environ = {"ISH_REMOTE": "docs"}
        assert load_settings(start=tmp_path, environ=environ).remote == self.DOCS
        line = load_settings({"remote": "lab"}, start=tmp_path, environ=environ)
        assert line.remote == self.LAB

    def test_a_token_of_a_named_server_is_no_unknown_option(
        self, tmp_path, caplog
    ) -> None:
        with caplog.at_level("WARNING"):
            load_settings(start=tmp_path, environ={"ISH_MCP_TOKEN_LAB": "example"})
        assert caplog.messages == []

    def test_a_file_in_a_tree_names_no_server(self, tmp_path, caplog) -> None:
        _write(tmp_path / CONFIG_FILENAME, f'[remotes]\nlab = "{self.LAB}"\n')
        with caplog.at_level("WARNING"):
            settings = load_settings(start=tmp_path, environ={})
        assert (settings.remote, settings.remotes) == ("", ())
        assert caplog.messages[0].startswith("Ignore remotes in")

    def test_an_entry_with_no_url_names_the_file(self, tmp_path) -> None:
        path = _write(user_config_path(), '[remotes]\nlab = "lab"\n')
        with pytest.raises(ConfigError, match="has no URL") as refused:
            load_settings(start=tmp_path, environ={})
        assert str(path) in str(refused.value)


class TestTheKeymapOfAnInterface:
    """``keymap`` holds for every interface, and each one can take its own."""

    @pytest.mark.parametrize(
        ("options", "tui", "gui"),
        [
            ({}, "standard", "standard"),
            ({"keymap": "vim"}, "vim", "vim"),
            ({"tui_keymap": "vim"}, "vim", "standard"),
            ({"tui_keymap": "standard"}, "standard", "standard"),
            ({"gui_keymap": "vim"}, "standard", "vim"),
            ({"keymap": "vim", "tui_keymap": "standard"}, "standard", "vim"),
            ({"keymap": "vim", "gui_keymap": "standard"}, "vim", "standard"),
            ({"keymap": "standard", "tui_keymap": "vim"}, "vim", "standard"),
            ({"keymap": "vim", "tui_keymap": "", "gui_keymap": ""}, "vim", "vim"),
        ],
    )
    def test_each_combination(self, options, tui: str, gui: str) -> None:
        settings = Settings(**options)
        assert (keymap_of(settings, "tui"), keymap_of(settings, "gui")) == (tui, gui)

    def test_an_empty_variable_takes_keymap_again(self, tmp_path) -> None:
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text('keymap = "vim"\ntui_keymap = "standard"\n')
        kept = load_settings(start=tmp_path, environ={})
        cleared = load_settings(start=tmp_path, environ={"ISH_TUI_KEYMAP": ""})
        assert keymap_of(kept, "tui") == "standard"
        assert keymap_of(cleared, "tui") == "vim"

    def test_the_command_line_wins(self, tmp_path) -> None:
        given = load_settings({"keymap": "vim"}, start=tmp_path, environ={})
        assert keymap_of(given, "gui") == "vim"


class TestTheScopeOfAnOption:
    """An option belongs to the session, to one query, or to a stored index."""

    def test_an_option_that_does_not_say_belongs_to_the_session(self) -> None:
        assert _opt(SEARCH, "What it does.")["scope"] == "session"

    def test_every_option_has_a_known_scope(self) -> None:
        scopes = {f.metadata["scope"] for f in fields(Settings)}
        assert scopes == {"session", "query", "index"}

    @pytest.mark.parametrize("name", ["tui_theme", "keymap", "cache_dir", "path_types"])
    def test_an_option_that_changes_no_index_is_not_of_an_index(self, name) -> None:
        assert name not in index_scope_names()
        assert name not in query_scope_names()


class TestTheSettingsOfAnIndex:
    """Two programs with different variables divided one index in turn.

    Each read every file again after the other. The config files decide,
    because every program reads the same ones.
    """

    TREE = 'max_chunks = 7\nexclude = ["/gen/"]\nlimit = 3\n'

    @pytest.mark.parametrize("source", ["variable", "flag", "named", "ISH_CONFIG"])
    def test_only_the_files_of_the_tree_decide(self, tmp_path, source) -> None:
        tree = tmp_path / "tree"
        _write(tree / CONFIG_FILENAME, self.TREE)
        named = _write(tmp_path / "mine.toml", "max_chunks = 5\nrefresh_seconds = 9\n")
        overrides, environ = {
            "variable": ({}, {"ISH_MAX_CHUNKS": "5", "ISH_REFRESH_SECONDS": "9"}),
            "flag": ({"max_chunks": 5, "refresh_seconds": 9}, {}),
            "named": ({"config": str(named)}, {}),
            "ISH_CONFIG": ({}, {CONFIG_ENV_VAR: str(named)}),
        }[source]
        given = load_settings(overrides, start=tree, environ=environ)
        assert given.max_chunks == 5
        settings = index_settings(given, tree)
        assert (settings.max_chunks, settings.exclude) == (7, ("/gen/",))
        # An option of the session keeps the value of the line.
        assert (settings.refresh_seconds, settings.limit) == (9, given.limit)

    def test_the_environment_of_the_process_does_not_count(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_MAX_CHUNKS", "5")
        monkeypatch.setenv(CONFIG_ENV_VAR, str(tmp_path / "absent.toml"))
        settings = index_settings(Settings(max_chunks=5), tmp_path)
        assert settings == Settings()

    def test_the_user_file_and_each_file_above_the_tree_count(self, tmp_path) -> None:
        _write(user_config_path(), 'encodings = ["cp1252"]\nmax_chunks = 1\n')
        _write(tmp_path / CONFIG_FILENAME, "max_chunks = 2\ndoc_windows = true\n")
        _write(tmp_path / "docs" / CONFIG_FILENAME, "max_chunks = 3\n")
        settings = index_settings(Settings(), tmp_path / "docs")
        assert settings.encodings == ("cp1252",)
        assert (settings.max_chunks, settings.doc_windows) == (3, True)

    @pytest.mark.parametrize(
        "body", ["", TREE, 'model = "theirs"\n', 'embedder = "st"\nmodel = "x"\n']
    )
    def test_with_no_variable_and_no_flag_nothing_changes(self, tmp_path, body) -> None:
        """So no index is read again in a setup that sets none."""
        _write(user_config_path(), 'model = "mine"\nsources = ["a=svn://h/a"]\n')
        _write(tmp_path / CONFIG_FILENAME, body)
        given = load_settings(start=tmp_path, environ={})
        settings = index_settings(given, tmp_path)
        assert settings == given
        assert type(settings.model) is type(given.model)

    def test_an_index_in_memory_keeps_every_option(self, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, self.TREE)
        given = Settings(no_cache=True, max_chunks=5)
        assert index_settings(given, tmp_path) is given


class TestTheModelOfAnIndex:
    """The model of an index comes from the files, with the mark of who chose it."""

    THEIRS = 'model = "host.example.com/theirs"\n'

    def test_a_model_of_the_tree_is_not_pulled(self, tmp_path) -> None:
        """The variable named another model, so the pull was on."""
        _write(tmp_path / CONFIG_FILENAME, self.THEIRS)
        given = load_settings(start=tmp_path, environ={"ISH_MODEL": "mine"})
        assert given.ollama_pull is True
        settings = index_settings(given, tmp_path)
        assert settings.model == "host.example.com/theirs"
        assert isinstance(settings.model, ModelOfATree)
        assert settings.ollama_pull is False

    def test_a_model_of_the_user_is_pulled(self, tmp_path) -> None:
        _write(user_config_path(), 'model = "of-the-user"\n')
        given = load_settings(start=tmp_path, environ={"ISH_MODEL": "mine"})
        settings = index_settings(given, tmp_path)
        assert (settings.model, settings.ollama_pull) == ("of-the-user", True)

    def test_a_person_who_names_the_model_of_the_tree_lets_ish_pull_it(
        self, tmp_path
    ) -> None:
        """The index has the same model either way, and the person trusts it."""
        _write(tmp_path / CONFIG_FILENAME, self.THEIRS)
        environ = {"ISH_MODEL": "host.example.com/theirs"}
        given = load_settings(start=tmp_path, environ=environ)
        settings = index_settings(given, tmp_path)
        assert not isinstance(settings.model, ModelOfATree)
        assert settings.ollama_pull is True

    def test_a_backend_of_the_tree_marks_the_model_of_the_user(self, tmp_path) -> None:
        """One name is another model for another backend."""
        _write(user_config_path(), 'model = "user/name"\n')
        _write(tmp_path / CONFIG_FILENAME, 'embedder = "st"\n')
        environ = {"ISH_EMBEDDER": "ollama", "ISH_MODEL": "user/name"}
        given = load_settings(start=tmp_path, environ=environ)
        settings = index_settings(given, tmp_path)
        assert (settings.embedder, settings.model) == ("st", "user/name")
        assert isinstance(settings.model, ModelOfATree)
        assert settings.ollama_pull is False


class TestAnOptionThatDoesNotCount:
    """A person learns that an option has no effect, and which file has one."""

    @pytest.fixture()
    def said(self, tmp_path, caplog):
        """Return what ish says of a tree under the options of a line."""

        def say(overrides=None, environ=None, tree=tmp_path) -> list[str]:
            overrides, environ = overrides or {}, environ or {}
            given = load_settings(overrides, start=tree, environ=environ)
            decided = index_settings(given, tree)
            caplog.clear()
            warn_of_unheeded(given, decided, tree, overrides, environ=environ)
            return caplog.messages

        return say

    @staticmethod
    def _text(source: str, name: str, path: Path) -> str:
        return f"{source} does not change a stored index. Set {name} in {path}."

    def test_a_variable_is_named_with_the_file_of_the_tree(
        self, said, tmp_path
    ) -> None:
        path = tmp_path / CONFIG_DIRNAME / CONFIG_BASENAME
        assert said(environ={"ISH_MAX_CHUNKS": "5"}) == [
            self._text("ISH_MAX_CHUNKS", "max_chunks", path)
        ]

    def test_the_nearest_file_that_is_there_is_named(self, said, tmp_path) -> None:
        above = _write(tmp_path / CONFIG_FILENAME, "limit = 3\n")
        (tmp_path / "docs").mkdir()
        shown = said(environ={"ISH_MAX_CHUNKS": "5"}, tree=tmp_path / "docs")
        assert shown == [self._text("ISH_MAX_CHUNKS", "max_chunks", above)]

    @pytest.mark.parametrize(
        ("name", "value", "flag"),
        [
            ("max_chunks", 5, "--max-chunks"),
            ("doc_windows", True, "--doc-windows"),
            ("git", False, "--no-git"),
        ],
    )
    def test_a_flag_is_named_over_the_variable(
        self, said, tmp_path, name, value, flag
    ) -> None:
        path = tmp_path / CONFIG_DIRNAME / CONFIG_BASENAME
        environ = {f"ISH_{name.upper()}": "1"}
        assert said({name: value}, environ) == [self._text(flag, name, path)]

    @pytest.mark.parametrize("by_flag", [True, False])
    def test_a_named_file_is_named_for_each_option_it_sets(
        self, said, tmp_path, by_flag
    ) -> None:
        named = str(_write(tmp_path / "mine.toml", "limit = 3\nmax_chunks = 5\n"))
        # The tree sets this one, and the named file stands in its place.
        path = _write(tmp_path / CONFIG_FILENAME, 'exclude = ["/gen/"]\n')
        shown = (
            said({"config": named}) if by_flag else said({}, {CONFIG_ENV_VAR: named})
        )
        assert shown == [self._text(f"max_chunks in {named}", "max_chunks", path)]

    def test_an_option_of_the_user_names_the_user_file(self, said) -> None:
        """No file in a tree may set it. The value can hold a password."""
        environ = {"ISH_SOURCES": "specs=svn://user:hunter2@svn.example.invalid/hw"}
        [shown] = said(environ=environ)
        assert shown == self._text("ISH_SOURCES", "sources", user_config_path())

    def test_an_option_is_named_once(self, said, tmp_path) -> None:
        assert len(said(environ={"ISH_MAX_CHUNKS": "5"})) == 1
        assert said(environ={"ISH_MAX_CHUNKS": "5"}) == []
        assert said({"max_chunks": 6}, tree=tmp_path / "other") == []
        assert len(said(environ={"ISH_GIT": "false"})) == 1

    def test_the_value_of_the_file_needs_no_word(self, said, tmp_path) -> None:
        _write(tmp_path / CONFIG_FILENAME, "max_chunks = 5\n")
        assert said(environ={"ISH_MAX_CHUNKS": "5"}) == []

    def test_an_option_of_the_session_counts(self, said) -> None:
        assert said({"limit": 3}, {"ISH_CACHE_DIR": "/idx"}) == []

    def test_an_index_in_memory_takes_every_option(self, said) -> None:
        assert said({"no_cache": True, "max_chunks": 5}) == []

    def test_a_caller_in_python_has_no_flag_to_name(self, tmp_path, caplog) -> None:
        warn_of_unheeded(Settings(max_chunks=5), Settings(), tmp_path)
        assert caplog.messages == []

    def test_a_caller_can_ask_for_some_of_the_options(self, tmp_path, caplog) -> None:
        environ = {"ISH_MAX_CHUNKS": "5", "ISH_PLUGINS": "false"}
        given = load_settings(start=tmp_path, environ=environ)
        warn_of_unheeded(
            given, Settings(), tmp_path, among=NOT_FROM_A_TREE, environ=environ
        )
        assert [text.split()[0] for text in caplog.messages] == ["ISH_PLUGINS"]

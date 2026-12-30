"""Test completing a filter word typed into a query."""

from pathlib import Path

import pytest

from ish.application.filters import parse_under
from ish.interfaces.cli.complete import main
from ish.interfaces.completion import KEYS, candidates, complete, values
from ish.settings import Settings
from tests.config_files import of_the_user


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "src" / "deep").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / ".hidden").mkdir()
    return tmp_path


def grow(text: str, project: Path) -> str:
    return complete(text, Settings(), project)


class TestKeys:
    """Verify the filter words themselves complete."""

    def test_a_prefix_of_one_key_finishes_it(self, project: Path) -> None:
        assert grow("ty", project) == "type:"

    def test_a_key_takes_no_trailing_space(self, project: Path) -> None:
        """The value goes straight after the colon."""
        assert not grow("un", project).endswith(" ")

    def test_an_ambiguous_prefix_grows_as_far_as_it_can(self, project: Path) -> None:
        """`lang:` and `under:` share nothing, so nothing grows."""
        assert grow("", project) == ""

    def test_a_word_that_is_no_key_is_left_alone(self, project: Path) -> None:
        assert grow("exposure", project) == "exposure"

    def test_only_the_last_word_is_touched(self, project: Path) -> None:
        assert grow("state machine ty", project) == "state machine type:"

    @pytest.mark.parametrize("space", ["\n", "\t", "\n\n", "\u00a0", " \n "])
    def test_any_white_space_starts_a_word_and_stays(
        self, project: Path, space: str
    ) -> None:
        """A question of a chat can have more than one line."""
        assert grow(f"why{space}ty", project) == f"why{space}type:"
        assert grow(f"why{space}type:d", project) == f"why{space}type:doc "
        assert grow(f"why{space}exposure", project) == f"why{space}exposure"

    @pytest.mark.parametrize("text", ["", " ", "why ", "why\n"])
    def test_a_text_that_ends_a_word_is_left_alone(
        self, project: Path, text: str
    ) -> None:
        assert grow(text, project) == text

    def test_every_key_is_offered(self) -> None:
        assert set(KEYS) == {"lang:", "type:", "label:", "under:"}


class TestTypeValues:
    def test_one_match_finishes_and_spaces(self, project: Path) -> None:
        assert grow("type:d", project) == "type:doc "

    def test_several_matches_grow_to_what_they_share(self, project: Path) -> None:
        assert grow("type:co", project) == "type:co"

    def test_an_exact_value_is_kept(self, project: Path) -> None:
        assert grow("type:test", project) == "type:test "

    def test_an_unknown_value_is_left_alone(self, project: Path) -> None:
        assert grow("type:zebra", project) == "type:zebra"


class TestLanguageValues:
    def test_a_registered_name_finishes(self, project: Path) -> None:
        assert grow("lang:mark", project) == "lang:markdown "

    def test_an_alias_finishes(self, project: Path) -> None:
        assert grow("lang:ad", project) == "lang:adoc "

    def test_shared_openings_grow_together(self, project: Path) -> None:
        """c, c++, cc, cpp and cxx all begin with c, so c is as far as it goes."""
        assert grow("lang:c", project) == "lang:c"

    def test_one_more_character_makes_progress(self, project: Path) -> None:
        assert grow("lang:cp", project) == "lang:cpp "


class TestLabelValues:
    def test_each_label_of_the_sources_is_offered(self, project: Path) -> None:
        settings = Settings(
            sources=(
                "fw:hwe,specs=https://git.example.invalid/fw.git",
                "sys:sys,specs=https://git.example.invalid/sys.git",
            ),
        )
        assert candidates("label:", settings, project) == ["hwe", "specs", "sys"]
        assert complete("label:h", settings, project) == "label:hwe "

    def test_a_label_of_a_glob_is_offered(self, project: Path) -> None:
        settings = Settings(path_labels=("registers, regs=hw/regs", "gen=gen"))
        assert candidates("label:", settings, project) == ["gen", "registers", "regs"]

    def test_a_type_a_rule_names_is_offered(self, project: Path) -> None:
        settings = Settings(path_types=("regmap=regs",), type_patterns=("bench:/b/",))
        assert complete("type:reg", settings, project) == "type:regmap "
        assert candidates("type:", settings, project) == [
            "bench",
            "code",
            "config",
            "doc",
            "regmap",
            "test",
        ]

    def test_a_source_of_a_variable_is_not_offered(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        """A search reads the sources of the user file, so the word finds nothing."""
        of_the_user(Settings(sources=("specs:hwe=svn://svn.example.invalid/hw",)))
        monkeypatch.setenv("ISH_SOURCES", "other:sys=svn://svn.example.invalid/sys")
        assert main(["--values", "label:", str(project)]) == 0
        assert capsys.readouterr().out.split() == ["hwe"]
        assert main(["label:", str(project)]) == 0
        assert capsys.readouterr().out == "label:hwe "

    def test_no_source_offers_no_label(self, project: Path) -> None:
        assert grow("label:", project) == "label:"


class TestALabelLeftOut:
    """A ``-`` starts the name of a label that a search leaves out."""

    SETTINGS = Settings(path_labels=("board, boot=a/**", "old=b/**"))

    @pytest.mark.parametrize(
        ("text", "offered"),
        [
            ("label:-", ["-board", "-boot", "-old"]),
            ("x label:-b", ["-board", "-boot"]),
            ("label:board,-", ["board,-boot", "board,-old"]),
            ("label:board,", ["board,boot", "board,old"]),
            ("label:-old,-", ["-old,-board", "-old,-boot"]),
            ("label:-old", []),
            ("label:-draft", []),
        ],
    )
    def test_each_label_is_offered(
        self, project: Path, text: str, offered: list[str]
    ) -> None:
        assert candidates(text, self.SETTINGS, project) == offered

    @pytest.mark.parametrize(
        ("text", "grown"),
        [
            ("label:-", "label:-"),
            ("label:-b", "label:-bo"),
            ("x label:-o", "x label:-old "),
            ("label:board,-o", "label:board,-old "),
            ("label:board,-b", "label:board,-boot "),
            ("label:board,o", "label:board,old "),
            ("label:-old", "label:-old "),
            ("label:board,-old", "label:board,-old "),
            ("label:-draft", "label:-draft"),
        ],
    )
    def test_a_word_grows(self, project: Path, text: str, grown: str) -> None:
        assert complete(text, self.SETTINGS, project) == grown

    def test_the_names_of_the_labels_hold_no_sign(self, project: Path) -> None:
        assert values("label:", self.SETTINGS, project) == ["board", "boot", "old"]

    @pytest.mark.parametrize("text", ["type:-", "type:doc,", "lang:-", "under:-"])
    def test_no_other_filter_takes_the_sign_or_a_list(
        self, project: Path, text: str
    ) -> None:
        assert complete(text, self.SETTINGS, project) == text
        assert candidates(text, self.SETTINGS, project) == []


class TestPathValues:
    def test_a_subtree_is_offered_in_the_written_form(self, project: Path) -> None:
        assert grow("under:/s", project) == "under:/src/"

    def test_a_nested_subtree_is_offered(self, project: Path) -> None:
        assert grow("under:/src/d", project) == "under:/src/deep/ "

    def test_only_a_value_that_under_takes_is_offered(self, project: Path) -> None:
        for name in ("c++", "(old)", "a,b", "x*y", "q?", "p|q", "b\\s"):
            (project / "src" / name).mkdir()
        offered = candidates("under:/src/", Settings(), project)
        assert offered == ["/src/", "/src/(old)/", "/src/c++/", "/src/deep/"]
        for value in offered:
            parse_under(value)

    def test_a_hidden_directory_is_not_offered(self, project: Path) -> None:
        assert grow("under:/.h", project) == "under:/.h"

    def test_a_tree_on_a_server_is_offered_by_its_name(
        self, project: Path, tmp_path_factory
    ) -> None:
        settings = Settings(
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            sources=("specs=https://git.example.invalid/specs.git",),
        )
        assert complete("under:/sp", settings, project) == "under:/specs/ "
        assert "/specs/" in candidates("under:/s", settings, project)

    def test_a_folder_of_trees_is_offered_with_each_tree(
        self, project: Path, tmp_path_factory
    ) -> None:
        settings = Settings(
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            sources=(
                "hwe/fw=https://git.example.invalid/fw.git",
                "hwe/specs=https://git.example.invalid/specs.git",
            ),
        )
        assert complete("under:/hw", settings, project) == "under:/hwe/"
        assert candidates("under:/hwe/", settings, project) == [
            "/hwe/",
            "/hwe/fw/",
            "/hwe/specs/",
        ]

    def test_a_place_is_offered_by_its_name(
        self, project: Path, tmp_path_factory
    ) -> None:
        place = tmp_path_factory.mktemp("local")
        settings = Settings(
            cache_dir=str(tmp_path_factory.mktemp("idx")),
            sources=(f"hwe/local={place}",),
        )
        assert candidates("under:/hwe/", settings, project) == [
            "/hwe/",
            "/hwe/local/",
        ]

    def test_an_unreadable_directory_is_skipped(self, project: Path) -> None:
        locked = project / "locked"
        locked.mkdir()
        locked.chmod(0o000)
        try:
            assert grow("under:/l", project) == "under:/locked/ "
        finally:
            locked.chmod(0o700)


class TestCandidates:
    def test_nothing_is_offered_when_one_answer_fits(self, project: Path) -> None:
        assert candidates("type:d", Settings(), project) == []

    def test_the_choices_are_named_when_several_fit(self, project: Path) -> None:
        assert candidates("type:", Settings(), project) == [
            "code",
            "config",
            "doc",
            "test",
        ]

    def test_a_word_at_the_start_of_a_line_has_its_choices(self, project: Path) -> None:
        assert candidates("why\ntype:co", Settings(), project) == ["code", "config"]
        assert candidates("why\n", Settings(), project) == list(KEYS)

    def test_keys_are_named_too(self, project: Path) -> None:
        assert candidates("", Settings(), project) == list(KEYS)


class TestTheCommand:
    def test_it_prints_the_completion(self, project: Path, capsys) -> None:
        assert main(["type:d", str(project)]) == 0
        assert capsys.readouterr().out == "type:doc "

    def test_it_prints_the_choices_when_asked(self, project: Path, capsys) -> None:
        assert main(["--candidates", "type:", str(project)]) == 0
        assert "code" in capsys.readouterr().out

    def test_no_query_is_no_output(self, project: Path, capsys) -> None:
        assert main([]) == 0
        assert capsys.readouterr().out == ""

    def test_a_failure_gives_the_query_back(self, project: Path, capsys, monkeypatch):
        """A completion that fails must never eat what was typed."""
        from ish.interfaces.cli import complete as module

        monkeypatch.setattr(
            module, "load_settings", lambda **k: (_ for _ in ()).throw(OSError("no"))
        )
        assert main(["type:d", str(project)]) == 1
        assert capsys.readouterr().out == "type:d"

    def test_a_failure_offers_no_choices(self, project: Path, capsys, monkeypatch):
        from ish.interfaces.cli import complete as module

        monkeypatch.setattr(
            module, "load_settings", lambda **k: (_ for _ in ()).throw(OSError("no"))
        )
        assert main(["--candidates", "type:", str(project)]) == 1
        assert capsys.readouterr().out == ""

    def test_a_long_list_is_cut_short(self, project: Path, capsys) -> None:
        from ish.interfaces.cli import complete as module

        for index in range(module.MOST_SHOWN + 5):
            (project / f"dir{index}").mkdir()
        main(["--candidates", "under:/d", str(project)])
        shown, marker, tail = capsys.readouterr().out.partition("  ... and ")
        assert marker, "a long list must say how much it left out"
        assert len(shown.split("  ")) == module.MOST_SHOWN
        assert tail.endswith("more")

    def test_a_word_with_one_answer_offers_nothing(self, project: Path, capsys) -> None:
        """Nothing to choose between means nothing to show."""
        assert main(["--candidates", "type:doc", str(project)]) == 0
        assert capsys.readouterr().out == ""


class TestValues:
    """An editor needs every value of a key, not the line that a picker shows."""

    def test_a_single_match_and_an_exact_match_are_listed(
        self, project: Path, capsys
    ) -> None:
        assert main(["--values", "type:", str(project)]) == 0
        assert capsys.readouterr().out.split() == ["code", "config", "doc", "test"]

    def test_the_list_is_not_cut(self, project: Path, capsys) -> None:
        from ish.interfaces.cli import complete as module

        assert main(["--values", "lang:", str(project)]) == 0
        listed = capsys.readouterr().out.split()
        assert len(listed) > module.MOST_SHOWN
        assert {"cpp", "python", "py"} <= set(listed)

    def test_a_folder_value_is_listed(self, project: Path, capsys) -> None:
        assert main(["--values", "under:", str(project)]) == 0
        assert "/src/" in capsys.readouterr().out.split()

    def test_a_word_that_is_no_key_has_no_value(self, project: Path, capsys) -> None:
        assert main(["--values", "word", str(project)]) == 1
        assert capsys.readouterr().out == ""
        assert values("lang", Settings(), project) == []

    def test_no_key_has_no_value(self, capsys) -> None:
        assert main(["--values"]) == 1
        assert capsys.readouterr().out == ""

    def test_the_folder_defaults_to_the_working_directory(
        self, project: Path, capsys, monkeypatch
    ) -> None:
        monkeypatch.chdir(project)
        assert main(["--values", "under:"]) == 0
        assert "/docs/" in capsys.readouterr().out.split()

    def test_a_failure_prints_nothing(self, project: Path, capsys, monkeypatch):
        from ish.interfaces.cli import complete as module

        monkeypatch.setattr(
            module, "load_settings", lambda **k: (_ for _ in ()).throw(OSError("no"))
        )
        assert main(["--values", "type:", str(project)]) == 1
        assert capsys.readouterr().out == ""


class TestWords:
    """`ish <Tab>` offered the four filter keys and no command."""

    @pytest.mark.parametrize(
        ("line", "offered"),
        [
            ("re", ["remote"]),
            ("remote l", ["login", "logout", "list"]),
            ("remote list ", ["chunks", "sources", "labels", "types"]),
            ("list s", ["sources"]),
            ("setup ", ["embedding", "answers", "server"]),
            ("daemon st", ["status", "stop"]),
            ("service st", []),
            ("daemon ", ["status", "stop", "restart"]),
            ("ty", ["type:"]),
            ("search ", list(KEYS)),
            ("remote search watchdog ", list(KEYS)),
            ("state machine lab", ["label:"]),
        ],
    )
    def test_the_last_word_is_offered_what_fits_it(
        self, line: str, offered: list[str]
    ) -> None:
        from ish.interfaces.cli.complete import words

        assert words(line) == offered

    def test_an_empty_line_offers_each_program_and_key(self) -> None:
        from ish.interfaces.cli import PROGRAMS
        from ish.interfaces.cli.complete import words

        assert words("") == [*PROGRAMS, *KEYS]

    @pytest.mark.parametrize(
        "line", ["index ", "remote login ", "doctor ", "remote ", "exposure:x"]
    )
    def test_no_key_where_no_query_goes(self, line: str) -> None:
        from ish.interfaces.cli.complete import words

        assert not set(words(line)) & set(KEYS)

    def test_a_target_is_offered_once(self) -> None:
        from ish.interfaces.cli.complete import words

        offered = words("install vscode ")
        assert "vscode" not in offered
        assert "nvim" in offered

    @pytest.mark.parametrize(
        ("line", "shown", "hidden"),
        [
            ("--li", ["--limit"], []),
            ("-", ["-V", "--label"], ["--url"]),
            ("remote list --", ["--label", "--url"], ["--limit", "--brief"]),
            ("remote login -", ["--method", "--user"], ["--label"]),
            ("remote -", ["--brief", "--method"], ["--label"]),
            ("install -", ["--dry-run"], ["--label"]),
            ("search watchdog --l", ["--limit", "--lang", "--label"], ["--url"]),
        ],
    )
    def test_a_flag_is_one_the_help_of_its_command_names(
        self, line: str, shown: list[str], hidden: list[str]
    ) -> None:
        from ish.interfaces.cli.complete import words

        offered = words(line)
        assert all(flag in offered for flag in shown), offered
        assert not any(flag in offered for flag in hidden), offered

    def test_the_command_prints_one_word_a_line(self, capsys) -> None:
        assert main(["--words", "remote list "]) == 0
        assert capsys.readouterr().out == "chunks\nsources\nlabels\ntypes\n"

    def test_the_command_takes_an_empty_line(self, capsys) -> None:
        assert main(["--words"]) == 0
        assert capsys.readouterr().out.startswith("search\nask\n")


class TestControlCharacters:
    """A shell prints a completion, and a directory can have any name.

    A completion with a control character taken out matches no directory,
    so ish offers no such value.
    """

    @pytest.mark.parametrize("name", ["odd\x1b[2J", "odd\nname", "odd\tname"])
    @pytest.mark.parametrize(
        ("line", "said"),
        [
            (["under:/od"], "under:/od"),
            (["under:/o"], "under:/over/ "),
            (["--candidates", "under:/o"], ""),
        ],
    )
    def test_a_directory(
        self, name: str, line: list[str], said: str, project: Path, monkeypatch, capsys
    ) -> None:
        for directory in (name, "over"):
            (project / directory).mkdir()
        monkeypatch.chdir(project)
        assert main(line) == 0
        assert capsys.readouterr().out == said

    def test_a_label(self, project: Path) -> None:
        settings = Settings(path_labels=("odd\x1b[2J=docs/**", "over=src/**"))
        assert complete("label:o", settings, project) == "label:over "


class TestTheNameOfAServer:
    """The name of a server stands between `ish remote` and its command."""

    @pytest.fixture(autouse=True)
    def servers(self, monkeypatch) -> None:
        from ish.interfaces.cli import complete as module

        remotes = (
            "lab=" + "https://lab.example.invalid/mcp",
            "docs=" + "https://docs.example.invalid/mcp",
        )
        monkeypatch.setattr(
            module, "load_settings", lambda **_: Settings(remotes=remotes)
        )

    def test_a_name_is_offered_beside_the_commands(self) -> None:
        from ish.interfaces.cli.complete import words

        assert words("remote la") == ["lab"]
        assert {"lab", "docs", "search"} <= set(words("remote "))

    def test_after_a_name_the_line_goes_on_as_without_it(self) -> None:
        from ish.interfaces.cli.complete import words

        assert words("remote lab l") == words("remote l")[:3]
        assert words("remote lab search ") == words("remote search ")

    def test_a_config_with_a_mistake_offers_the_commands_alone(
        self, monkeypatch
    ) -> None:
        from ish.interfaces.cli import complete as module
        from ish.interfaces.cli.complete import words

        monkeypatch.setattr(
            module, "load_settings", lambda **_: Settings(remotes=("lab",))
        )
        assert words("remote l") == ["login", "logout", "list"]

"""Test how the GUI writes one option to the config file of the user."""

import os
import tomllib
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from ish.interfaces.gui import config
from ish.settings import ConfigError, Settings

KEPT = """\
# My settings.
embedder = "ollama"  # the daemon

# Results.
tui_limit = 20
"""


def test_a_link_to_a_file_that_does_not_open_stays(tmp_path: Path) -> None:
    kept = tmp_path / "closed" / "config.toml"
    kept.parent.mkdir()
    kept.write_text(KEPT)
    path = tmp_path / "config.toml"
    path.symlink_to(kept)
    kept.parent.chmod(0o000)
    try:
        for change in (
            lambda: config.write(path, "limit", 5),
            lambda: config.remove(path, "limit"),
        ):
            with pytest.raises(ConfigError, match="Cannot read"):
                change()
    finally:
        kept.parent.chmod(0o700)
    assert path.is_symlink()
    assert kept.read_text() == KEPT


class TestAList:
    def test_the_comments_beside_the_items_that_stay_stay(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text('exclude = [\n  "gen",  # made\n  "old",  # dead\n]\n')
        config.write(path, "exclude", ("gen", "new"))
        assert path.read_text() == 'exclude = [\n  "gen",  # made\n  "new",\n]\n'

    def test_another_order_is_written_too(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text('exclude = ["a", "b"]\n')
        config.write(path, "exclude", ("b", "a"))
        assert path.read_text() == 'exclude = ["b", "a"]\n'

    @pytest.mark.parametrize("comment", ["# end", '# "old",'])
    def test_a_comment_after_a_last_item_with_no_comma(
        self, tmp_path: Path, comment: str
    ) -> None:
        """The file left behind had no comma there, and no command read it."""
        path = tmp_path / "config.toml"
        path.write_text(f'# Mine.\nexclude = [\n  "a"\n  {comment}\n]\nlimit = 9\n')
        config.write(path, "exclude", ("a", "b"))
        assert path.read_text() == '# Mine.\nexclude = ["a", "b"]\nlimit = 9\n'
        # A remove needs no comma, so the comment stays.
        path.write_text(f'exclude = [\n  "a",\n  "b"\n  {comment}\n]\n')
        config.write(path, "exclude", ("a",))
        assert tomllib.loads(path.read_text()) == {"exclude": ["a"]}
        assert comment in path.read_text()


class TestWrite:
    def test_a_new_file_holds_the_one_option(self, tmp_path: Path) -> None:
        path = tmp_path / "ish" / "config.toml"
        assert config.write(path, "tui_limit", "30") == 30
        assert path.read_text(encoding="utf-8") == "tui_limit = 30\n"

    def test_a_write_keeps_every_comment_and_other_key(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text(KEPT, encoding="utf-8")
        config.write(path, "tui_limit", 40)
        config.write(path, "editor", "nvim")
        assert path.read_text(encoding="utf-8") == (
            KEPT.replace("tui_limit = 20", "tui_limit = 40") + 'editor = "nvim"\n'
        )

    def test_a_list_is_written_as_a_list(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        config.write(path, "ignore", ["build", "dist"])
        assert path.read_text(encoding="utf-8") == 'ignore = ["build", "dist"]\n'

    def test_a_value_the_option_cannot_hold_writes_nothing(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "config.toml"
        path.write_text(KEPT, encoding="utf-8")
        with pytest.raises(ConfigError, match="tui_limit"):
            config.write(path, "tui_limit", "many")
        assert path.read_text(encoding="utf-8") == KEPT

    def test_two_programs_that_write_at_one_time_leave_a_whole_file(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Both wrote one partial file, and the slower one failed."""
        path, replace = tmp_path / "config.toml", os.replace
        pids = iter([1, 2])

        def after_the_other(partial: Path, target: Path) -> None:
            monkeypatch.setattr(os, "replace", replace)
            config.write(path, "tui_limit", 2)
            replace(partial, target)

        monkeypatch.setattr(os, "getpid", lambda: next(pids))
        monkeypatch.setattr(os, "replace", after_the_other)
        config.write(path, "tui_limit", 1)
        assert path.read_text(encoding="utf-8") == "tui_limit = 1\n"
        assert list(tmp_path.iterdir()) == [path]

    def test_a_file_that_is_not_toml_is_not_written(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text("tui_limit = = 3\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="Cannot read"):
            config.write(path, "tui_limit", 4)
        assert path.read_text(encoding="utf-8") == "tui_limit = = 3\n"


class TestRemove:
    def test_remove_drops_the_key_and_keeps_the_rest(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text(KEPT, encoding="utf-8")
        config.remove(path, "tui_limit")
        text = path.read_text(encoding="utf-8")
        assert "tui_limit" not in text
        assert 'embedder = "ollama"  # the daemon' in text

    def test_no_file_is_nothing_to_remove(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        config.remove(path, "tui_limit")
        assert not path.exists()

    def test_a_key_the_file_lacks_leaves_the_file_alone(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text(KEPT, encoding="utf-8")
        before = path.stat().st_mtime_ns
        config.remove(path, "editor")
        assert path.stat().st_mtime_ns == before


class TestOverriddenBy:
    def test_the_nearest_file_of_the_tree_that_sets_the_key(
        self, tmp_path: Path
    ) -> None:
        inner = tmp_path / "fw"
        (inner / ".ish").mkdir(parents=True)
        (tmp_path / "ish.toml").write_text("tui_limit = 3\n", encoding="utf-8")
        nearest = inner / ".ish" / "config.toml"
        nearest.write_text("tui_limit = 4\n", encoding="utf-8")
        assert config.overridden_by(inner, "tui_limit") == str(nearest)
        assert config.overridden_by(inner, "editor") is None

    def test_a_file_that_is_not_toml_sets_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "ish.toml").write_text("= nonsense", encoding="utf-8")
        assert config.overridden_by(tmp_path, "tui_limit") is None

    def test_the_variable_of_the_option_is_named(self, tmp_path: Path) -> None:
        """The window and the picker ask the same rule of the settings."""
        found = config.overridden_by(
            tmp_path, "tui_limit", environ={"ISH_TUI_LIMIT": "3"}
        )
        assert found == "ISH_TUI_LIMIT"


def option(name: str) -> Any:
    return next(f for f in fields(Settings) if f.name == name)


class TestForm:
    def test_an_option_of_tables_is_left_out(self) -> None:
        names = {f.name for f in config.editable()}
        assert "tui_limit" in names
        assert "sources" not in names

    def test_a_list_shows_as_words_and_commas(self) -> None:
        assert config.shown(option("ignore"), ("a", "b")) == "a, b"
        assert config.shown(option("tui_limit"), 3) == "3"
        assert config.items(option("ignore"), "a, b ,") == ["a", "b"]

    def test_a_list_of_credits_shows_one_entry_on_a_line(self) -> None:
        """A credit holds commas of its own."""
        entries = ("wiki=Example Wiki, CC BY 4.0", "notes=The team")
        text = config.shown(option("source_credit"), entries)
        assert text == "wiki=Example Wiki, CC BY 4.0\nnotes=The team"
        assert config.items(option("source_credit"), f"{text}\n \n") == list(entries)

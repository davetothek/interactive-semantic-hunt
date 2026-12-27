"""Run the CLI on a project beside a tree on a server.

A file of the tree reads as the name of the tree and its path, in every
shape, and a path that names the tree searches it.
"""

from pathlib import Path

import pytest

from ish.interfaces.cli.main import main
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.interfaces.tree_world import World, make_world


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    made = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(made.project)
    return made


def _run(world: World, *words: str) -> int:
    return main([*words, "--no-git", "--sources", world.entry])


def test_a_result_names_the_tree(world: World, capsys) -> None:
    assert _run(world, "watchdog", ".") == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(
        line.endswith("specs/docs/spec.py:1-2  function  watchdog") for line in lines
    )
    assert any("a/one.py:1-2" in line for line in lines)


def test_a_text_result_reads_the_server(world: World, capsys) -> None:
    assert _run(world, "watchdog", "specs", "--format", "text") == 0
    out = capsys.readouterr().out
    assert "    return 'reset'" in out
    assert "a/one.py" not in out


def test_a_path_in_the_tree_searches_that_place(world: World, capsys) -> None:
    assert _run(world, "watchdog", "specs/docs", "--format", "grep") == 0
    out = capsys.readouterr().out.splitlines()
    assert sorted(line.split(":")[0] for line in out) == [
        "specs/docs/guide.md",
        "specs/docs/spec.py",
    ]


def test_a_search_of_the_tree_asks_no_server(world: World, capsys) -> None:
    listed = world.source.listed
    assert _run(world, "watchdog", "specs") == 0
    assert world.source.listed == listed


def test_a_listing_of_the_tree_names_it(world: World, capsys) -> None:
    assert _run(world, "specs/docs") == 0
    out = capsys.readouterr().out
    assert "specs/docs/guide.md:1-3  document  Guide" in out


def test_a_lone_name_of_a_place_in_a_tree_lists_it(world: World, capsys) -> None:
    """A lone word written as a path moves to the path, as on the disk.

    The test asked whether the working directory exists, so the word
    stayed a query, and a search for it printed every tree.
    """
    assert _run(world, "specs/docs") == 0
    out = capsys.readouterr().out
    assert "a/one.py" not in out
    assert "[" not in out


def test_a_place_in_no_tree_does_not_exist(world: World, caplog) -> None:
    assert _run(world, "watchdog", "other/docs") == 1
    assert "Path does not exist:" in caplog.text
    assert caplog.text.rstrip().endswith("other/docs")


class TestFolders:
    """Run the CLI on trees whose names put them in folders."""

    @pytest.fixture()
    def folders(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from tests.unit.interfaces.tree_world import make_folders

        made = make_folders(tmp_path, monkeypatch)
        monkeypatch.chdir(made.project)
        return made

    @staticmethod
    def _shown(folders, capsys, *words: str) -> list[str]:
        trees = ["--sources", *folders.settings.sources]
        assert main([*words, "--no-git", "--format", "grep", *trees]) == 0
        return sorted(
            line.split(":")[0] for line in capsys.readouterr().out.splitlines()
        )

    def test_a_folder_searches_every_tree_in_it(self, folders, capsys) -> None:
        assert self._shown(folders, capsys, "watchdog", "hwe/") == [
            "hwe/fw/fw.py",
            "hwe/specs/hwe_spec.md",
        ]

    def test_under_names_several_folders(self, folders, capsys) -> None:
        found = self._shown(
            folders, capsys, "watchdog", ".", "--under", "^/hwe/specs/,/sys/specs/"
        )
        assert found == ["hwe/specs/hwe_spec.md", "sys/specs/sys_spec.md"]


class TestAPlace:
    """Run the CLI on a directory that the sources option names."""

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from tests.unit.interfaces.tree_world import make_folders

        made = make_folders(tmp_path, monkeypatch, place=True)
        monkeypatch.chdir(made.project)
        return made

    @staticmethod
    def _lines(world, capsys, *words: str) -> list[str]:
        sources = ["--sources", *world.settings.sources]
        assert main([*words, "--no-git", "--limit", "50", *sources]) == 0
        return capsys.readouterr().out.splitlines()

    def test_a_line_names_the_file_of_the_place(self, world, capsys) -> None:
        lines = self._lines(world, capsys, "watchdog", ".")
        assert any("hwe/local/src/local.py:1-2  function" in line for line in lines)
        assert not any(str(world.place) in line for line in lines)

    def test_a_grep_line_gives_a_path_an_editor_opens(self, world, capsys) -> None:
        lines = self._lines(world, capsys, "watchdog", ".", "--format", "grep")
        local = [line for line in lines if "local.py" in line]
        assert local
        assert all(
            line.startswith(f"{world.place}/src/local.py:1:1:") for line in local
        )

    def test_a_listing_of_the_folder_names_each_file(self, world, capsys) -> None:
        paths = sorted(
            line.split(":")[0] for line in self._lines(world, capsys, "hwe/")
        )
        assert paths == [
            "hwe/fw/fw.py",
            "hwe/local/src/local.py",
            "hwe/local/top.py",
            "hwe/specs/hwe_spec.md",
        ]

    def test_label_narrows_to_the_sources_with_it(self, world, capsys) -> None:
        sources = [
            entry.replace("=", ":disk=", 1) if entry.startswith("hwe/local=") else entry
            for entry in world.settings.sources
        ]
        of_the_user(Settings(git=False, sources=tuple(sources)))
        words = ["watchdog", ".", "--limit", "50", "--label", "disk"]
        assert main(words) == 0
        lines = capsys.readouterr().out.splitlines()
        assert len(lines) == 2
        assert any("hwe/local/src/local.py:1-2" in line for line in lines)
        assert any("hwe/local/top.py:1-2" in line for line in lines)


class TestAnInvalidSourceIsOneErrorLine:
    """An invalid entry of ``sources`` gives one line, and never a traceback."""

    @pytest.fixture()
    def project(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        (tmp_path / "one.py").write_text("def one():\n    pass\n")
        monkeypatch.chdir(tmp_path)
        return tmp_path

    @pytest.mark.parametrize(
        "words",
        [
            ["search", "one", "."],
            ["one", "."],
            ["index", "."],
            ["list", "."],
            ["list", "sources", "."],
            ["ask", "what is one", "."],
            ["chat", "."],
            ["pick", "."],
            ["--refresh", "."],
            ["search", "one", "gone/away"],
        ],
        ids=" ".join,
    )
    def test_each_command_names_the_option_and_the_entry(
        self, project: Path, capsys, words: list[str]
    ) -> None:
        of_the_user(Settings(sources=("nourl",)))
        assert main(words) == 1
        shown = capsys.readouterr()
        assert shown.out == ""
        assert len(shown.err.splitlines()) == 1
        assert "The 'sources' option entry 'nourl' has no URL" in shown.err

    def test_each_error_of_the_option_is_one_line(self, project: Path, capsys) -> None:
        of_the_user(Settings(sources=("a=/one", "a=/two")))
        assert main(["search", "one", "."]) == 1
        shown = capsys.readouterr().err
        assert len(shown.splitlines()) == 1
        assert "The 'sources' option names 'a' twice." in shown

    def test_a_home_of_an_unknown_user_names_the_entry(
        self, project: Path, capsys
    ) -> None:
        of_the_user(Settings(sources=("fw=~nosuchuser/fw",)))
        assert main(["search", "one", "."]) == 1
        shown = capsys.readouterr().err
        assert len(shown.splitlines()) == 1
        assert "The 'sources' option entry 'fw' starts with '~'" in shown

    @pytest.mark.parametrize("verbose", [[], ["-vv"]], ids=["plain", "debug"])
    def test_a_password_in_a_url_shows_nowhere(
        self, project: Path, capsys, verbose: list[str]
    ) -> None:
        entry = "fw=svn+https://me:secret@svn.example.invalid/hw"
        of_the_user(Settings(sources=(entry,)))
        assert main(["search", "one", ".", *verbose]) == 1
        shown = capsys.readouterr()
        assert "option entry 'fw' has a password in its URL" in shown.err
        assert "secret" not in shown.out + shown.err
        assert "example.invalid" not in shown.out + shown.err

    def test_the_traceback_shows_at_debug_verbosity(
        self, project: Path, capsys
    ) -> None:
        of_the_user(Settings(sources=("nourl",)))
        assert main(["search", "one", ".", "-vv"]) == 1
        assert "Traceback:" in capsys.readouterr().err

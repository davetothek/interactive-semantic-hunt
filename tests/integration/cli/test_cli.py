"""Integration test — run the CLI against a temporary project."""

import contextlib
import os
import sqlite3
import time
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.daemon import Phase, TreeState
from ish.application.progress import EMBED, Progress
from ish.interfaces.cli.main import main
from ish.settings import Settings
from tests.config_files import of_the_user


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Create a temporary project with nested Python files.

    Layout::

        project/
        ├── foo.py          (function + class with method)
        └── nested/
            └── bar.py      (async function)
    """
    foo = tmp_path / "foo.py"
    foo.write_text(
        "def load_config() -> dict[str, str]:\n"
        "    return {}\n"
        "\n"
        "\n"
        "class Client:\n"
        "    def connect(self) -> None:\n"
        '        print("connected")\n'
    )

    nested = tmp_path / "nested"
    nested.mkdir()
    bar = nested / "bar.py"
    bar.write_text("async def fetch(url: str) -> str:\n    return ''\n")

    return tmp_path


class TestCLIOutput:
    """Verify that the CLI produces the expected output format."""

    def test_lists_all_chunks(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        exit_code = main(["", str(project)])
        out = capsys.readouterr().out
        assert exit_code == 0
        assert "function" in out
        assert "class" in out
        assert "method" in out
        assert "async_function" in out

    def test_shows_symbols(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["", str(project)])
        out = capsys.readouterr().out
        assert "load_config" in out
        assert "Client" in out
        assert "Client.connect" in out
        assert "fetch" in out

    def test_shows_line_ranges(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["", str(project)])
        out = capsys.readouterr().out
        # Each line must have a "path:N-M" pattern.
        for line in out.strip().splitlines():
            assert ":" in line
            path_part = line.split()[0]
            assert "-" in path_part

    def test_recursive_discovery(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Confirm the CLI finds files in nested directories."""
        main(["", str(project)])
        out = capsys.readouterr().out
        assert "bar.py" in out
        assert "foo.py" in out


class TestCLIEdgeCases:
    """Verify error handling and defaults."""

    def test_nonexistent_path(self, capsys: pytest.CaptureFixture[str]) -> None:
        exit_code = main(["", "/no/such/path"])
        assert exit_code == 1
        err = capsys.readouterr().err
        assert "does not exist" in err

    def test_default_path(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Passing no arguments defaults to '.' and does not crash."""
        exit_code = main([""])
        assert exit_code == 0

    def test_single_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "one.py"
        f.write_text("def hello(): pass\n")
        exit_code = main(["", str(f)])
        out = capsys.readouterr().out
        assert exit_code == 0
        assert "hello" in out

    def test_syntax_error_is_reported_and_skipped(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "bad.py"
        f.write_text("def broken(:\n")
        exit_code = main(["", str(f)])
        assert exit_code == 0
        err = capsys.readouterr().err
        assert "could not be parsed" in err

    def test_embedder_failure_exits_cleanly(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A backend failure yields exit code 1 and no traceback on stdout."""

        class Boom:
            @classmethod
            def from_option(
                cls, model: str, context_tokens=None, pull=False, runtime=None
            ) -> None:
                raise ConnectionError("Failed to connect to Ollama")

        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", Boom)
        (tmp_path / "app.py").write_text("pass\n")

        exit_code = main(["index", "--here", str(tmp_path), "--embedder", "ollama"])
        assert exit_code == 1
        captured = capsys.readouterr()
        assert "Failed to connect to Ollama" in captured.err
        assert captured.out == ""

    def test_missing_backend_exits_cleanly(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A missing optional dependency yields a clean install hint."""

        class Boom:
            @classmethod
            def from_option(
                cls, model: str, context_tokens=None, pull=False, runtime=None
            ) -> None:
                raise ModuleNotFoundError("No module named 'sentence_transformers'")

        monkeypatch.setitem(bootstrap.EMBEDDERS, "st", Boom)
        (tmp_path / "app.py").write_text("pass\n")

        of_the_user(Settings(embedder="st"))
        exit_code = main(["index", str(tmp_path)])
        assert exit_code == 1
        err = capsys.readouterr().err
        assert "not installed" in err


def test_interactive_tui(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify that the -i flag successfully triggers the TUI app."""
    from unittest.mock import MagicMock

    from ish.domain.chunk import Chunk

    mock_app_class = MagicMock()
    mock_app_instance = MagicMock()
    mock_app_class.return_value = mock_app_instance

    # Simulate user selecting a chunk
    c1 = Chunk(
        kind="function",
        language="python",
        symbol="dummy",
        path=Path("dummy.py"),
        start_line=10,
        end_line=15,
        text="pass",
    )
    mock_app_instance.run.return_value = (c1, 0.99)

    monkeypatch.setattr("ish.interfaces.tui.app.IshApp", mock_app_class)

    exit_code = main(["", str(project), "-i"])
    assert exit_code == 0

    out = capsys.readouterr().out
    assert "dummy.py:10" in out


def test_interactive_tui_ollama(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    mock_app_class = MagicMock()
    mock_app_instance = MagicMock()
    mock_app_class.return_value = mock_app_instance
    mock_app_instance.run.return_value = None
    monkeypatch.setattr("ish.interfaces.tui.app.IshApp", mock_app_class)
    exit_code = main(["", str(project), "-i", "--embedder", "ollama"])
    assert exit_code == 0


def test_interactive_tui_takes_the_theme(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The theme reaches the picker, resolved like any other option."""
    from unittest.mock import MagicMock

    mock_app_class = MagicMock()
    mock_app_class.return_value.run.return_value = None
    monkeypatch.setattr("ish.interfaces.tui.app.IshApp", mock_app_class)

    assert main(["", str(project), "-i", "--tui-theme", "nord"]) == 0
    assert mock_app_class.call_args.kwargs["theme"] == "nord"


def test_interactive_tui_st(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    mock_app_class = MagicMock()
    mock_app_instance = MagicMock()
    mock_app_class.return_value = mock_app_instance
    mock_app_instance.run.return_value = None
    monkeypatch.setattr("ish.interfaces.tui.app.IshApp", mock_app_class)
    exit_code = main(["", str(project), "-i", "--embedder", "st"])
    assert exit_code == 0


class TestConfigFile:
    """Verify that ish.toml reaches the running command."""

    def test_project_config_changes_behavior(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A config-file ignore rule prunes the scan."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "app.py").write_text("def keep(): pass\n")
        (tmp_path / "build").mkdir()
        (tmp_path / "build" / "gen.py").write_text("def drop(): pass\n")
        (tmp_path / "ish.toml").write_text('ignore = ["build"]\n')

        exit_code = main(["", str(tmp_path)])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "keep" in out
        assert "drop" not in out

    def test_broken_config_exits_cleanly(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "ish.toml").write_text("limit = = 3\n")

        exit_code = main(["", str(tmp_path)])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "Cannot parse" in captured.err
        assert captured.out == ""


class TestNamedConfigFile:
    """Verify that --config and ISH_CONFIG reach the running command.

    Each case builds the same tree and asks whether `build` was pruned,
    so the assertion says whether the named file was read.
    """

    def _tree(self, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("def keep(): pass\n")
        (tmp_path / "build").mkdir()
        (tmp_path / "build" / "gen.py").write_text("def drop(): pass\n")

    def test_a_named_file_with_a_tool_table(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)
        self._tree(tmp_path)
        named = tmp_path / "elsewhere.toml"
        named.write_text('[tool.ish]\nignore = ["build"]\n')

        exit_code = main(["", str(tmp_path), "--config", str(named)])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "keep" in out
        assert "drop" not in out

    def test_a_named_file_with_flat_keys(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A file written before the tool table keeps working."""
        monkeypatch.chdir(tmp_path)
        self._tree(tmp_path)
        named = tmp_path / "elsewhere.toml"
        named.write_text('ignore = ["build"]\n')

        exit_code = main(["", str(tmp_path), "-c", str(named)])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "keep" in out
        assert "drop" not in out

    def test_a_foreign_section_is_not_reported(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A `pyproject.toml` holds other tools. They are not ish options."""
        monkeypatch.chdir(tmp_path)
        self._tree(tmp_path)
        named = tmp_path / "pyproject.toml"
        named.write_text(
            "[project]\nname = 'thing'\n\n"
            "[tool.black]\nline-length = 88\n\n"
            '[tool.ish]\nignore = ["build"]\n'
        )

        exit_code = main(["", str(tmp_path), "--config", str(named)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "drop" not in captured.out
        assert "black" not in captured.err
        assert "project" not in captured.err

    def test_the_environment_names_the_file(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)
        self._tree(tmp_path)
        named = tmp_path / "elsewhere.toml"
        named.write_text('[tool.ish]\nignore = ["build"]\n')
        monkeypatch.setenv("ISH_CONFIG", str(named))

        exit_code = main(["", str(tmp_path)])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "keep" in out
        assert "drop" not in out

    def test_a_tool_ish_that_is_not_a_table_exits_cleanly(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)
        self._tree(tmp_path)
        named = tmp_path / "elsewhere.toml"
        named.write_text("[tool]\nish = 'yes'\n")

        exit_code = main(["", str(tmp_path), "--config", str(named)])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "'tool.ish' is not a table" in captured.err
        assert captured.out == ""

    def test_a_missing_named_file_exits_cleanly(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A mistyped path must not run quietly on the defaults."""
        monkeypatch.chdir(tmp_path)
        self._tree(tmp_path)

        exit_code = main(["", str(tmp_path), "--config", str(tmp_path / "gone.toml")])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "no such config file" in captured.err
        assert captured.out == ""


class TestGrepFormat:
    """Verify the shape an editor picker consumes, end to end."""

    def test_scan_output_is_grep_shaped(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        exit_code = main(["", str(project), "--format", "grep"])
        out = capsys.readouterr().out

        assert exit_code == 0
        for line in out.strip().splitlines():
            parts = line.split(":")
            assert parts[1].isdigit(), line
            assert parts[2] == "1", line

    def test_plain_remains_the_default(
        self, project: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["", str(project)])
        assert "-" in capsys.readouterr().out.split()[0]


class TestAPathWithAControlCharacter:
    """A terminal gets clean text, and an editor behind a pipe the exact path."""

    NAME = "a\x1b[2Jb.py"
    SHOWN = "a[2Jb.py"

    @pytest.fixture()
    def tree(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[1.0, 0.0] for _ in texts]

            def embed_query(self, text):
                return [1.0, 0.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())
        (tmp_path / self.NAME).write_text("def watchdog():\n    return '\x1b[2J'\n")
        monkeypatch.chdir(tmp_path)
        return tmp_path

    @pytest.mark.parametrize("query", ["", "watchdog"])
    @pytest.mark.parametrize("shape", ["plain", "text", "grep"])
    @pytest.mark.parametrize("terminal", [True, False])
    def test_a_result(
        self, tree: Path, monkeypatch, capsys, query: str, shape: str, terminal: bool
    ) -> None:
        monkeypatch.setattr("sys.stdout.isatty", lambda: terminal)
        assert main([query, str(tree), "--no-cache", "--format", shape]) == 0
        out = capsys.readouterr().out
        exact = shape == "grep" and not terminal
        assert (self.NAME if exact else self.SHOWN) in out
        assert ("\x1b" in out) == exact

    @pytest.mark.parametrize("terminal", [True, False])
    def test_the_result_that_a_person_picks(
        self, tree: Path, monkeypatch, capsys, terminal: bool
    ) -> None:
        from unittest.mock import MagicMock

        from ish.domain.chunk import Chunk

        chunk = Chunk(
            kind="function",
            language="python",
            symbol="watchdog",
            path=tree / self.NAME,
            start_line=1,
            end_line=2,
            text="",
        )
        app = MagicMock()
        app.return_value.run.return_value = (chunk, 0.99)
        app.return_value.theme_failure = ""
        monkeypatch.setattr("ish.interfaces.tui.app.IshApp", app)
        monkeypatch.setattr("ish.interfaces.cli.main._sync_terminal_size", lambda: None)
        monkeypatch.setattr("sys.stdout.isatty", lambda: terminal)
        assert main(["", str(tree), "-i"]) == 0
        name = self.SHOWN if terminal else self.NAME
        assert capsys.readouterr().out == f"{name}:1\n"

    def test_a_picker_that_asks_starts_the_chat_with_the_query(
        self, tree: Path, monkeypatch, capsys
    ) -> None:
        from unittest.mock import MagicMock

        from ish.interfaces.tui.app import AskThis

        app = MagicMock()
        app.return_value.run.return_value = AskThis("lang:python what resets?")
        app.return_value.theme_failure = ""
        monkeypatch.setattr("ish.interfaces.tui.app.IshApp", app)
        monkeypatch.setattr("ish.interfaces.cli.main._sync_terminal_size", lambda: None)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        started: list[tuple[str, bool]] = []

        def chat(args, question: str = "") -> int:
            started.append((question, bool(args.path)))
            return 0

        monkeypatch.setattr("ish.interfaces.cli.main._run_chat", chat)
        assert main(["", str(tree), "-i"]) == 0
        assert started == [("lang:python what resets?", True)]
        assert app.call_args.kwargs["asks"] is True
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("no_cache", [True, False])
    def test_a_picker_that_asks_hands_its_session_over_only_without_a_cache(
        self, tree: Path, monkeypatch, no_cache: bool
    ) -> None:
        from unittest.mock import MagicMock

        from ish.interfaces.cli import chat as chat_program
        from ish.interfaces.tui.app import AskThis

        app = MagicMock()
        app.return_value.run.return_value = AskThis("what resets?")
        app.return_value.theme_failure = ""
        monkeypatch.setattr("ish.interfaces.tui.app.IshApp", app)
        monkeypatch.setattr("ish.interfaces.cli.main._sync_terminal_size", lambda: None)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        monkeypatch.setattr("ish.interfaces.cli.main._reached", lambda ish: 0)
        seen: list[tuple[object, object, str]] = []

        def run(session, settings, **given) -> int:
            seen.append((session, session.settings, given["question"]))
            return 0

        monkeypatch.setattr(chat_program, "run", run)
        line = ["", str(tree), "-i"] + (["--no-cache"] if no_cache else [])
        assert main(line) == 0
        ((session, settings, question),) = seen
        assert question == "what resets?"
        assert settings.type == ()
        picker = app.call_args.args[0]
        assert (session is picker) == no_cache


class TestRefreshReportsProgress:
    """Verify a refresh of several trees names each one.

    The line itself is tested with the busy module. Here the steps a
    refresh reports must carry the tree they belong to.
    """

    def test_every_tree_is_announced(self, tmp_path, monkeypatch) -> None:
        from ish import bootstrap

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))

        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[1.0, 0.0] for _ in texts]

            def embed_query(self, text):
                return [1.0, 0.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())
        root = tmp_path / "proj"
        (root / "a").mkdir(parents=True)
        (root / "a" / "one.py").write_text("def one():\n    pass\n")

        said: list[Progress] = []
        bootstrap.refresh_indexes(
            Settings(git=False), root, on_progress=said.append, create=True
        )
        assert any("Refreshing 1 of 1: proj" == str(step) for step in said)
        assert all(step.tree == root.resolve() for step in said)


class TestAQueryBesideAServer:
    """Verify a query reads what ish-daemon wrote, and says when it is still writing.

    A run that refreshed the index itself would walk and embed beside
    the server. One that said nothing would answer from an index that
    is still catching up and look complete.
    """

    @pytest.fixture()
    def offline(self, monkeypatch) -> None:
        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[float(len(t)), 1.0] for t in texts]

            def embed_query(self, text):
                return [float(len(text)), 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())

    @pytest.fixture()
    def stored(self, project: Path, offline, capsys) -> Path:
        assert main(["index", str(project)]) == 0
        capsys.readouterr()
        return project

    @staticmethod
    def _keep(project: Path, refreshing: str | None) -> None:
        from ish.interfaces import heartbeat

        heartbeat.write(
            heartbeat.status_for(project),
            heartbeat.Status(
                tree=project.resolve(),
                pid=4242,
                updated=time.time(),
                refreshing=refreshing,
            ),
        )

    @staticmethod
    def _terminal(monkeypatch) -> None:
        from ish.interfaces import busy

        monkeypatch.setattr(busy.sys.stderr, "isatty", lambda: True, raising=False)

    def test_the_run_refreshes_nothing_and_names_the_step(
        self, stored: Path, monkeypatch, capsys
    ) -> None:
        from ish.application.search import Search

        daemon = bootstrap.build_daemon()
        daemon.runs()
        daemon.says[stored] = TreeState(
            stored, Phase.REFRESHING, stage=EMBED, done=8, total=16, reused=0
        )
        walked: list[Path] = []
        monkeypatch.setattr(
            Search,
            "build_index",
            lambda self, root, on_progress=None: walked.append(root) or 0,
        )
        assert main(["config", str(stored)]) == 0
        err = capsys.readouterr().err
        assert walked == []
        step = "embedded 8 of 16 chunks"
        assert f"The ish daemon refreshes the index of {stored}: {step}" in err

    def test_a_server_between_refreshes_is_not_mentioned(
        self, stored: Path, monkeypatch, capsys
    ) -> None:
        self._keep(stored, None)
        self._terminal(monkeypatch)
        assert main(["config", str(stored)]) == 0
        assert "ish-daemon" not in capsys.readouterr().err

    def test_without_a_server_the_run_shows_its_own_progress(
        self, project: Path, offline, monkeypatch, capsys
    ) -> None:
        self._terminal(monkeypatch)
        assert main(["config", str(project), "--no-cache"]) == 0
        captured = capsys.readouterr()
        assert "Looking for source files" in captured.err
        assert "Embedded 4 of 4 chunks" in captured.err
        assert "ish-daemon" not in captured.err
        assert "load_config" in captured.out

    @pytest.mark.parametrize("refreshing", [None, "Embedded 8 of 16 chunks"])
    def test_a_run_with_no_cache_reads_its_own_index(
        self, project: Path, offline, monkeypatch, capsys, refreshing: str | None
    ) -> None:
        """The run left its index in memory to the server, and found nothing."""
        self._terminal(monkeypatch)
        line = ["config", str(project), "--no-cache"]
        assert main(line) == 0
        alone = capsys.readouterr().out
        assert "load_config" in alone
        self._keep(project, refreshing)
        assert main(line) == 0
        beside = capsys.readouterr()
        assert beside.out == alone
        assert "ish-daemon" not in beside.err

    @pytest.mark.parametrize("words", [["index"], ["--refresh", "config"]])
    def test_a_run_with_no_cache_asks_nothing_of_the_server(
        self, project: Path, offline, capsys, words: list[str]
    ) -> None:
        from ish.interfaces import heartbeat

        self._keep(project, None)
        assert main([*words, str(project), "--no-cache"]) == 0
        said = capsys.readouterr()
        assert "4 chunks" in said.err or "load_config" in said.out
        assert "ish-daemon" not in said.err
        assert not heartbeat.nudge_for(project).exists()


class TestTerminalSizeForPiping:
    """Verify `nvim $(ish -i src/)` sees the real terminal, not a pipe.

    Textual measures the terminal through stdout, which command
    substitution redirects to a pipe. COLUMNS and LINES override that
    reading, so the picker must set them from a stream that is still the
    terminal.
    """

    @pytest.fixture(autouse=True)
    def _clean_environ(self, monkeypatch) -> None:
        """Give each test an environment of its own.

        ``monkeypatch.delenv`` records nothing to undo for a variable
        that was already absent, so a COLUMNS written by the code under
        test would outlive the test and decide what a later one measures.
        """
        from ish.interfaces.cli import main as cli

        monkeypatch.setattr(
            cli.os,
            "environ",
            {k: v for k, v in os.environ.items() if k not in ("COLUMNS", "LINES")},
        )

    def test_a_terminal_on_stdout_is_left_alone(self, monkeypatch) -> None:
        """Leave a terminal Textual can already measure alone.

        Answer as a terminal on stdin as well, so that losing the stdout
        guard fails here: without it, stdin is what would be measured.
        """
        from ish.interfaces.cli import main as cli

        monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "fileno", lambda: 0, raising=False)
        monkeypatch.setattr(
            cli.os, "get_terminal_size", lambda fd: cli.os.terminal_size((132, 43))
        )
        cli._sync_terminal_size()
        assert "COLUMNS" not in cli.os.environ

    def test_a_piped_stdout_reads_stdin_s_terminal(self, monkeypatch) -> None:
        from ish.interfaces.cli import main as cli

        monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "fileno", lambda: 0, raising=False)
        monkeypatch.setattr(
            cli.os, "get_terminal_size", lambda fd: cli.os.terminal_size((132, 43))
        )
        cli._sync_terminal_size()
        assert cli.os.environ["COLUMNS"] == "132"
        assert cli.os.environ["LINES"] == "43"

    def test_falls_back_to_stderr_s_terminal(self, monkeypatch) -> None:
        from ish.interfaces.cli import main as cli

        monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
        monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(cli.sys.stderr, "fileno", lambda: 2, raising=False)
        monkeypatch.setattr(
            cli.os, "get_terminal_size", lambda fd: cli.os.terminal_size((100, 30))
        )
        cli._sync_terminal_size()
        assert cli.os.environ["COLUMNS"] == "100"
        assert cli.os.environ["LINES"] == "30"

    def test_a_stream_that_cannot_be_measured_is_skipped(self, monkeypatch) -> None:
        """Treat a stream that claims a terminal but cannot be measured
        as no terminal at all."""
        from ish.interfaces.cli import main as cli

        monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "fileno", lambda: 0, raising=False)
        monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: False, raising=False)

        def boom(fd):
            raise OSError("not a terminal")

        monkeypatch.setattr(cli.os, "get_terminal_size", boom)
        cli._sync_terminal_size()
        assert "COLUMNS" not in cli.os.environ

    def test_no_terminal_anywhere_leaves_no_trace(self, monkeypatch) -> None:
        """Write nothing when no stream names a terminal at all."""
        from ish.interfaces.cli import main as cli

        monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False, raising=False)
        monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
        monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: False, raising=False)
        cli._sync_terminal_size()
        assert "COLUMNS" not in cli.os.environ


class TestRefreshFromTheCommandLine:
    """Verify --refresh visits the trees before the query runs."""

    def _offline(self, monkeypatch) -> None:
        from ish import bootstrap

        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[1.0, 0.0] for _ in texts]

            def embed_query(self, text):
                return [1.0, 0.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())

    def test_refresh_runs_before_the_query(self, tmp_path, monkeypatch) -> None:
        from ish import bootstrap

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        self._offline(monkeypatch)
        (tmp_path / "a.py").write_text("def one():\n    pass\n")

        visited: list = []
        original = bootstrap.refresh_indexes

        def watched(settings, root, on_progress=None, overrides=None, **named):
            visited.append(root)
            return original(settings, root, on_progress, overrides, **named)

        monkeypatch.setattr(bootstrap, "refresh_indexes", watched)
        assert main(["one", str(tmp_path), "--refresh", "--here", "--no-git"]) == 0
        assert visited == [tmp_path.resolve()]

    def test_without_the_flag_nothing_is_refreshed(self, tmp_path, monkeypatch) -> None:
        from ish import bootstrap

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        self._offline(monkeypatch)
        (tmp_path / "a.py").write_text("def one():\n    pass\n")
        assert main(["index", str(tmp_path), "--no-git"]) == 0

        visited: list = []
        monkeypatch.setattr(
            bootstrap,
            "refresh_indexes",
            lambda *a, **k: visited.append(a),
        )
        assert main(["one", str(tmp_path), "--no-git"]) == 0
        assert visited == []

    def test_a_flag_that_does_not_count_is_named_once(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        """A flag of one line gave a stored index a division of its own."""
        self._offline(monkeypatch)
        for name in ("a", "b"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "one.py").write_text("def one():\n    pass\n")
            assert main(["index", str(tmp_path / name)]) == 0
        capsys.readouterr()
        words = ["--refresh", "--max-chunks", "5", "--limit", "3", "one"]
        assert main([*words, str(tmp_path)]) == 0
        shown = capsys.readouterr()
        said = (
            "--max-chunks does not change a stored index. "
            f"Set max_chunks in {tmp_path / 'a' / '.ish' / 'config.toml'}."
        )
        assert shown.err.count("does not change a stored index") == 1
        assert said in shown.err
        assert "one.py" in shown.out
        # An index in memory takes the flag, and nobody hears of a file.
        assert main([*words, str(tmp_path), "--no-cache"]) == 0
        assert "stored index" not in capsys.readouterr().err

    @pytest.mark.parametrize("words", [["one"], ["list", "types"], ["", "-i"]])
    def test_the_run_after_the_refresh_does_not_divide_the_index_again(
        self, tmp_path, monkeypatch, capsys, words
    ) -> None:
        """The flag that did not count then divided the index in the same line."""
        from ish.interfaces.cli import main as program

        class Picker:
            theme_failure = ""

            def __init__(self, session, *_args, **_given) -> None:
                self.session = session

            def run(self) -> None:
                # The refresh behind the field of the picker does this.
                assert self.session.refresh() == 2

        monkeypatch.setattr("ish.interfaces.tui.app.IshApp", Picker)
        monkeypatch.setattr(program, "_sync_terminal_size", lambda: None)
        self._offline(monkeypatch)
        text = "def one():\n    pass\n\n\ndef two():\n    pass\n"
        (tmp_path / "one.py").write_text(text)
        assert main(["index", str(tmp_path)]) == 0
        index = bootstrap.catalog(Settings()).path_for(tmp_path)

        def state() -> list[tuple[str, str]]:
            with contextlib.closing(sqlite3.connect(index)) as db:
                return db.execute(
                    "SELECT key, value FROM meta "
                    "WHERE key IN ('chunking', 'generation') ORDER BY key"
                ).fetchall()

        before = state()
        flags = [str(tmp_path), "--refresh", "--max-chunks", "1"]
        assert main([*words, *flags]) == 0
        assert state() == before
        assert bootstrap.count_index(index) == 2
        capsys.readouterr()
        # An index in memory belongs to the run, which fills it itself.
        assert main(["one", *flags, "--no-cache"]) == 0
        assert "one.py:1-6  file" in capsys.readouterr().out

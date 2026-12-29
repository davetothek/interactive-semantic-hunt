"""Test the entry point of `ish`: the first word names the program to run."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.language_model import LANGUAGE_MODELS
from ish.adapters.parser import PARSERS
from ish.interfaces import daemon, installed, updates
from ish.interfaces.cli import complete, run
from ish.interfaces.cli import main as search_program
from ish.interfaces.mcp import server
from ish.interfaces.mcp.transport import TOKEN_VARIABLE


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "foo.py").write_text("def load_config():\n    return {}\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path


class TestComplete:
    def test_it_finishes_a_filter_word(self, project: Path, capsys) -> None:
        assert run(["complete", "ty", str(project)]) == 0
        assert capsys.readouterr().out == "type:"

    def test_it_prints_what_ish_complete_prints(self, project: Path, capsys) -> None:
        words = ["--candidates", "type:", str(project)]
        assert run(["complete", *words]) == 0
        through_ish = capsys.readouterr().out
        assert complete.main(words) == 0
        assert through_ish == capsys.readouterr().out
        assert through_ish


class TestDaemon:
    def test_it_starts_the_program_of_ish_daemon(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        def interrupted(*_given) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(daemon.Keeping, "run", interrupted)
        assert run(["daemon"]) == 0
        assert "watch_trees names no path" in capsys.readouterr().err

    def test_the_usage_names_the_command_given(self, capsys) -> None:
        with pytest.raises(SystemExit):
            run(["daemon", "--help"])
        assert capsys.readouterr().out.startswith("usage: ish daemon ")
        with pytest.raises(SystemExit):
            daemon.main(["--help"])
        assert capsys.readouterr().out.startswith("usage: ish-daemon ")


class TestMcp:
    def test_it_starts_the_server_of_ish_mcp(
        self, project: Path, monkeypatch, caplog
    ) -> None:
        monkeypatch.delenv(TOKEN_VARIABLE, raising=False)
        assert run(["mcp", "--http", "127.0.0.1:0"]) == 1
        assert TOKEN_VARIABLE in caplog.text

    def test_the_usage_names_the_command_given(self, capsys) -> None:
        with pytest.raises(SystemExit):
            run(["mcp", "--help"])
        assert capsys.readouterr().out.startswith("usage: ish mcp ")
        with pytest.raises(SystemExit):
            server.main(["--help"])
        assert capsys.readouterr().out.startswith("usage: ish-mcp ")


class TestRemote:
    def test_it_starts_the_program_that_reads_a_server(
        self, project: Path, caplog
    ) -> None:
        assert run(["remote", "search", "load_config"]) == 1
        assert "No server is set" in caplog.text

    def test_the_usage_names_the_command_given(self, capsys) -> None:
        with pytest.raises(SystemExit):
            run(["remote", "--help"])
        assert capsys.readouterr().out.startswith("usage: ish remote ")

    def test_the_rest_of_the_line_reaches_it(self, monkeypatch) -> None:
        from ish.interfaces.cli import remote

        seen: list[list[str]] = []
        monkeypatch.setattr(remote, "main", lambda argv: seen.append(argv) or 0)
        assert run(["remote", "ask", "why"]) == 0
        assert seen == [["ask", "why"]]


class TestTheSearchProgram:
    def test_a_line_with_no_command_reaches_it(self, project: Path, capsys) -> None:
        assert run([str(project), "--no-git"]) == 0
        assert "foo.py:1-2  function  load_config" in capsys.readouterr().out

    @pytest.mark.parametrize("word", ["search", "ask", "pick"])
    def test_its_commands_reach_it_whole(self, word: str, monkeypatch) -> None:
        seen: list[list[str]] = []
        monkeypatch.setattr(search_program, "main", lambda argv: seen.append(argv) or 0)
        assert run([word, "why"]) == 0
        assert seen == [[word, "why"]]

    def test_two_dashes_make_a_program_word_a_query(self, monkeypatch) -> None:
        seen: list[list[str]] = []
        monkeypatch.setattr(search_program, "main", lambda argv: seen.append(argv) or 0)
        assert run(["--", "daemon"]) == 0
        assert seen == [["--", "daemon"]]

    def test_serve_is_no_command(self, monkeypatch, capsys) -> None:
        """The line searches then, as it does for each word that is no command."""
        seen: list[list[str]] = []
        monkeypatch.setattr(search_program, "main", lambda argv: seen.append(argv) or 0)
        assert run(["serve"]) == 0
        assert seen == [["serve"]]
        monkeypatch.undo()
        with pytest.raises(SystemExit):
            run(["--help"])
        assert " serve " not in capsys.readouterr().out

    def test_the_command_line_of_the_process_is_the_default(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(sys, "argv", ["ish", "complete", "ty", str(project)])
        assert run() == 0
        assert capsys.readouterr().out == "type:"


class TestVersion:
    """The version alone skips the parser of the line, and says the same."""

    @pytest.mark.parametrize("word", ["--version", "-V"])
    def test_it_prints_what_the_search_program_prints(
        self, word: str, project: Path, capsys
    ) -> None:
        path = updates.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked": time.time(), "latest": "99.0.0"}))
        assert run([word]) == 0
        alone = capsys.readouterr()
        with pytest.raises(SystemExit) as stopped:
            search_program.main([word])
        assert stopped.value.code == 0
        assert alone == capsys.readouterr()
        assert "99.0.0" in alone.out

    def test_a_failure_is_one_line_as_in_the_search_program(
        self, monkeypatch, capsys
    ) -> None:
        def broken() -> str:
            raise RuntimeError("no version")

        monkeypatch.setattr(installed, "version", broken)
        assert run(["--version"]) == 1
        alone = capsys.readouterr()
        assert alone.err == "ish: no version\n"
        assert search_program.main(["--version"]) == 1
        assert capsys.readouterr() == alone


def _loaded(code: str) -> set[str]:
    """Return the ish modules a fresh interpreter holds after *code*.

    Read the last line only, because *code* may print before it.
    """
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys\n{code}\n"
            "print(*sorted(m for m in sys.modules if m.startswith('ish')))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(done.stdout.splitlines()[-1].split())


class TestWhatACommandImports:
    """Hold each program to its own imports. Interpreter start is the cost."""

    def test_the_entry_point_imports_no_program(self) -> None:
        assert _loaded("import ish.interfaces.cli") == {
            "ish",
            "ish.interfaces",
            "ish.interfaces.cli",
        }

    def test_ish_complete_imports_what_ish_complete_imports(self) -> None:
        through_ish = _loaded(
            "import io, contextlib\n"
            "from ish.interfaces.cli import run\n"
            "with contextlib.redirect_stdout(io.StringIO()):\n"
            "    run(['complete', 'ty'])"
        )
        alone = _loaded(
            "import io, contextlib\n"
            "from ish.interfaces.cli.complete import main\n"
            "with contextlib.redirect_stdout(io.StringIO()):\n"
            "    main(['ty'])"
        )
        assert through_ish == alone
        assert "ish.interfaces.cli.main" not in through_ish

    @pytest.mark.parametrize("word", ["ty", "type:d", "under:s", "label:x"])
    def test_ish_complete_builds_no_composition_for_a_word_with_no_language(
        self, word: str
    ) -> None:
        loaded = _loaded(
            "import io, contextlib\n"
            "from ish.interfaces.cli.complete import main\n"
            "with contextlib.redirect_stdout(io.StringIO()):\n"
            f"    main([{word!r}])"
        )
        assert "ish.bootstrap" not in loaded

    def test_ish_complete_builds_the_composition_for_a_language(self) -> None:
        loaded = _loaded(
            "import io, contextlib\n"
            "from ish.interfaces.cli.complete import main\n"
            "with contextlib.redirect_stdout(io.StringIO()):\n"
            "    main(['lang:py'])"
        )
        assert "ish.bootstrap" in loaded

    def test_a_search_imports_no_server_and_no_remote_client(self) -> None:
        loaded = _loaded(
            "from ish.interfaces.cli import run\n"
            "try:\n"
            "    run(['search', 'query', '--version'])\n"
            "except SystemExit:\n"
            "    pass"
        )
        assert "ish.interfaces.cli.main" in loaded
        apart = (
            "ish.interfaces.mcp",
            "ish.interfaces.daemon",
            "ish.interfaces.cli.remote",
            "ish.interfaces.python.remote",
            "ish.adapters.chunk_source",
            "ish.adapters.authenticator",
            "ish.adapters.channel",
            "ish.application.ports.authenticator",
            "ish.application.ports.channel",
            "ish.application.chat",
            "ish.interfaces.cli.chat",
        )
        assert not [name for name in loaded if name.startswith(apart)]
        assert "ish.interfaces.cli.complete" not in loaded

    def test_a_search_with_a_server_set_imports_no_remote_client(self) -> None:
        loaded = _loaded(
            "import os\n"
            "os.environ['ISH_REMOTE'] = 'http://127.0.0.1:9/mcp'\n"
            "from ish.interfaces.cli import run\n"
            "try:\n"
            "    run(['search', 'query', '--version'])\n"
            "except SystemExit:\n"
            "    pass"
        )
        apart = ("ish.interfaces.cli.remote", "ish.adapters.chunk_source")
        assert not [name for name in loaded if name.startswith(apart)]

    @pytest.mark.parametrize(
        "words", [["search", "load config"], ["list", "types"]], ids=" ".join
    )
    def test_a_read_of_an_index_imports_only_what_it_uses(
        self, project: Path, monkeypatch, words: list[str]
    ) -> None:
        """A search and a listing load no parser, no model, and no picker."""

        class Fake:
            model_name = "fake"

            def embed_documents(self, texts):
                return [[1.0, 0.0] for _ in texts]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())
        assert run(["index", str(project), "--here"]) == 0
        loaded = _loaded(
            "from ish import bootstrap\n"
            "class Fake:\n"
            "    model_name = 'fake'\n"
            "    def embed_query(self, text):\n"
            "        return [1.0, 0.0]\n"
            "bootstrap.build_embedder = lambda settings: Fake()\n"
            "from ish.interfaces.cli import run\n"
            f"assert run({[*words, str(project)]!r}) == 0"
        )
        assert "ish.adapters.vector_store.sqlite.reader" in loaded
        backends = {
            build.__module__
            for build in (
                *(language.build for language in PARSERS.values()),
                *LANGUAGE_MODELS.values(),
            )
        }
        assert len(backends) == len(PARSERS) + len(LANGUAGE_MODELS)
        assert not loaded & backends
        apart = (
            "ish.adapters.language_model.",
            "ish.adapters.parser._ooxml",
            "ish.adapters.parser._tree_sitter",
            "ish.adapters.parser._structured",
            "ish.adapters.parser.asciidoc",
            "ish.adapters.parser.pdf",
            "ish.adapters.service_manager.launchd",
            "ish.adapters.service_manager.task_scheduler",
            "ish.application.answer",
            "ish.application.asking",
            "ish.application.candidates",
            "ish.application.grounding",
            "ish.application.ports.chunk_source",
            "ish.application.ports.indexer",
            "ish.application.ports.language_model",
            "ish.application.sources",
            "ish.interfaces.cli.actions",
            "ish.interfaces.places",
            "ish.interfaces.processes",
            "ish.interfaces.refresher",
            "ish.interfaces.vocabulary",
        )
        assert not [name for name in loaded if name.startswith(apart)]

    @pytest.mark.parametrize("word", ["--version", "-V"])
    def test_the_version_alone_imports_no_search(self, word: str) -> None:
        """A shell prompt and an editor ask for the version again and again."""
        loaded = _loaded(
            f"from ish.interfaces.cli import run\nassert run([{word!r}]) == 0"
        )
        assert "ish.interfaces.cli.version" in loaded
        apart = (
            "ish.bootstrap",
            "ish.adapters",
            "ish.interfaces.cli.main",
            "ish.interfaces.cli.args",
            "ish.interfaces.python",
        )
        assert not [name for name in loaded if name.startswith(apart)]

    def test_a_local_mcp_server_imports_no_remote_client(self) -> None:
        loaded = _loaded(
            "import io, os, sys\n"
            "os.environ['ISH_REMOTE'] = 'http://127.0.0.1:9/mcp'\n"
            "sys.stdin = io.StringIO('')\n"
            "from ish.interfaces.cli import run\n"
            "run(['mcp'])"
        )
        assert "ish.interfaces.mcp.server" in loaded
        apart = (
            "ish.interfaces.mcp.remote",
            "ish.interfaces.python.remote",
            "ish.adapters.chunk_source",
        )
        assert not [name for name in loaded if name.startswith(apart)]

    def test_ish_remote_imports_no_server_and_no_picker(self) -> None:
        loaded = _loaded(
            "import io, contextlib\n"
            "from ish.interfaces.cli import run\n"
            "with contextlib.redirect_stderr(io.StringIO()):\n"
            "    run(['remote', 'search', 'query'])"
        )
        assert "ish.interfaces.cli.remote" in loaded
        apart = ("ish.interfaces.mcp", "ish.interfaces.daemon", "ish.interfaces.tui")
        assert not [name for name in loaded if name.startswith(apart)]

    def test_the_places_of_a_program_import_no_client_and_no_window(self) -> None:
        loaded = _loaded("import ish.interfaces.cli.opening")
        apart = (
            "ish.interfaces.python.remote",
            "ish.interfaces.tui",
            "ish.interfaces.gui",
            "ish.adapters.chunk_source",
        )
        assert not [name for name in loaded if name.startswith(apart)]

    def test_the_chat_of_a_server_loads_no_numpy_before_a_switch(
        self, tmp_path
    ) -> None:
        """A chat that stays on the server never pays for the index of a tree."""
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import io, os, sys\n"
                "os.environ['ISH_REMOTE'] = 'http://127.0.0.1:9/mcp'\n"
                "os.environ['ISH_MCP_TOKEN'] = 'a-token'\n"
                "from ish.interfaces.cli import run\n"
                "from ish.interfaces.python.remote import RemoteIsh\n"
                "RemoteIsh.prepare = lambda self, brief=False: None\n"
                "sys.stdin = io.StringIO('/tree\\n')\n"
                "assert run(['remote', 'chat']) == 0\n"
                "assert 'numpy' not in sys.modules\n"
                "assert 'textual' not in sys.modules\n",
            ],
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )
        assert done.returncode == 0, done.stderr
        assert "127.0.0.1:9  Team server" in done.stdout


class TestCtrlCStopsQuietly:
    """Ctrl-C during a long walk printed a traceback of 30 lines.

    A KeyboardInterrupt is no Exception, so it passed every handler of the
    search program and reached the interpreter.
    """

    @pytest.mark.parametrize("line", [["query"], ["remote", "search", "q"]])
    def test_the_program_stops_with_one_line(self, line, monkeypatch, capsys) -> None:
        from ish.interfaces.cli import STOPPED, main, remote, run

        def stopped(words):
            raise KeyboardInterrupt

        monkeypatch.setattr(main, "main", stopped)
        monkeypatch.setattr(remote, "main", stopped)
        assert run(line) == STOPPED == 130
        assert capsys.readouterr().err == "ish: stopped\n"

    def test_a_terminal_gets_the_busy_line_cleared_first(
        self, monkeypatch, capsys
    ) -> None:
        import sys

        from ish.interfaces.cli import main, run

        def stopped(words):
            raise KeyboardInterrupt

        monkeypatch.setattr(main, "main", stopped)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        run(["query"])
        assert capsys.readouterr().err == "\r\033[2Kish: stopped\n"


class TestTheGuiStaysOutOfASearch:
    """A search pays for no window library. Interpreter start is its cost."""

    def test_a_search_imports_no_window_library(self) -> None:
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "from ish.interfaces.cli import run\n"
                "try:\n"
                "    run(['search', 'query', '--version'])\n"
                "except SystemExit:\n"
                "    pass\n"
                "heavy = ('nicegui', 'tomlkit', 'webview', 'markdown2', "
                "'ish.interfaces.gui')\n"
                "print(*sorted(m for m in sys.modules if m.startswith(heavy)))",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert done.stdout.splitlines()[-1] == ""

    def test_a_search_imports_no_pdf_library(self) -> None:
        """pypdfium2 and the machinery of docling load only to read a PDF."""
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "from ish.interfaces.cli import run\n"
                "try:\n"
                "    run(['search', 'query', '--version'])\n"
                "except SystemExit:\n"
                "    pass\n"
                "import ish.adapters.parser\n"
                "heavy = ('pypdfium2', 'docling', 'torch', "
                "'ish.adapters.parser.pdf._')\n"
                "print(*sorted(m for m in sys.modules if m.startswith(heavy)))",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert done.stdout.splitlines()[-1] == ""

    @pytest.mark.parametrize("named", [(), ("--extensions", "ish-wiki")])
    def test_only_a_search_with_an_extension_reads_the_packages(
        self, tmp_path: Path, named: tuple[str, ...]
    ) -> None:
        """importlib.metadata takes 22 ms to import, and few people need it."""
        from tests.unit.packages import PARSER, write_package

        write_package(
            tmp_path / "site",
            "ish-wiki",
            {"ish.parsers": {"wikitext": "ish_wiki_parser:WikitextParser"}},
            {"ish_wiki_parser": PARSER},
        )
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "Watchdog.wiki").write_text("The watchdog resets the board.\n")
        (tree / "one.py").write_text("def one():\n    pass\n")
        line = ["search", "watchdog", str(tree), "--no-cache", *named]
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                f"sys.path.append({str(tmp_path / 'site')!r})\n"
                "from ish import bootstrap\n"
                "from ish.interfaces.cli import run\n"
                "class Fake:\n"
                "    model_name = 'fake'\n"
                "    def embed_documents(self, texts):\n"
                "        return [[1.0, 0.0] for _ in texts]\n"
                "    def embed_query(self, text):\n"
                "        return [1.0, 0.0]\n"
                "bootstrap.build_embedder = lambda settings: Fake()\n"
                f"assert run({line!r}) == 0\n"
                "print('importlib.metadata' in sys.modules)",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        *results, loaded = done.stdout.splitlines()
        assert loaded == str(bool(named))
        assert any("one.py" in line for line in results)
        assert any("Watchdog.wiki" in line for line in results) == bool(named)

    def test_gui_runs_the_gui_program(self, monkeypatch) -> None:
        from ish.interfaces.cli import gui

        seen: list[list[str]] = []
        monkeypatch.setattr(gui, "main", lambda argv: seen.append(argv) or 0)
        assert run(["gui", "src", "--browser"]) == 0
        assert seen == [["src", "--browser"]]

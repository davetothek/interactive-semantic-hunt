"""Test which process refreshes an index that a person asked for, and what it says.

The daemon of each test is a ``LocalDaemon``, which runs the real loop.
"""

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.application import refresh as refresh_module
from ish.application.division import IndexLeft
from ish.application.freshness import newer_division
from ish.application.ports.daemon import Absence, DaemonState, NoDaemon
from ish.application.ports.embedder import EmbedderFailed, ModelUnavailable
from ish.application.ports.vector_store import StoreBusy
from ish.application.progress import WAIT, Progress
from ish.application.refresh import NotRefreshed
from ish.interfaces.cli import run
from ish.interfaces.python.api import Ish
from ish.settings import Settings, load_settings, user_config_path
from tests.aged import daemon_of_the_test
from tests.config_files import of_the_user
from tests.local_daemon import LocalDaemon
from tests.paused_refresh import StubEmbedder
from tests.unit.application.fake_source import FakeSource

NEVER = NoDaemon(Absence.NEVER)
LOST = NoDaemon(Absence.LOST, {"pid": "42"})
ELSEWHERE = NoDaemon(Absence.ELSEWHERE, {"index": "/a", "own": "/b"})
SILENT = NoDaemon(Absence.SILENT, {"pid": "42", "seconds": "5"})


@pytest.fixture(autouse=True)
def stub(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: StubEmbedder())
    monkeypatch.setattr(refresh_module, "_LEFT_OUT", {})


@pytest.fixture()
def local() -> LocalDaemon:
    """Give the daemon that each program of the test gets."""
    daemon = bootstrap.build_daemon()
    assert isinstance(daemon, LocalDaemon)
    return daemon


def write(tree: Path, name: str) -> None:
    tree.mkdir(parents=True, exist_ok=True)
    (tree / f"{name}.py").write_text(f"def {name}():\n    return 1\n")


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    """A tree with one indexed chunk, and one that a refresh finds."""
    root = (tmp_path / "proj").resolve()
    write(root, "first")
    with Ish(root) as ish:
        assert ish.index() == 1
    write(root, "second")
    return root


def index_of(tree: Path) -> Path:
    return bootstrap.catalog(Settings()).path_for(tree)


def spoil(tree: Path) -> None:
    """Give *tree* a config that no refresh can read."""
    (tree / "ish.toml").write_text("max_chunks = [")


class TestWithNoDaemon:
    @pytest.mark.parametrize("line", [["index"], ["--refresh"], ["--refresh", "first"]])
    def test_the_line_ends_and_names_the_other_way(
        self, tree: Path, local: LocalDaemon, capsys, line: Sequence[str]
    ) -> None:
        local.absent = NEVER
        assert run([*line, str(tree)]) == 1
        shown = capsys.readouterr()
        assert shown.out == ""
        assert shown.err.count('the option daemon is "never"') == 1
        assert f"To index in this process, run: ish index --here {tree}" in shown.err
        with Ish(tree) as ish:
            assert ish.held() == 1

    def test_one_that_died_twice_names_its_log(
        self, tree: Path, local: LocalDaemon
    ) -> None:
        local.absent = LOST
        with Ish(tree) as ish, pytest.raises(NotRefreshed) as said:
            ish.index()
        assert "(process 42) closed the connection" in str(said.value)
        assert str(bootstrap.daemon_log_file()) in str(said.value)
        assert said.value.__cause__ is LOST


class TestInThisProcess:
    def test_a_daemon_that_answers_refuses_it(
        self, tree: Path, local: LocalDaemon, capsys
    ) -> None:
        local.runs(DaemonState("1", 42, tree, 0.0, "person", tree, None))
        assert run(["index", "--here", str(tree)]) == 1
        said = f"The ish daemon writes the indexes. Run: ish index {tree}"
        assert said in capsys.readouterr().err
        with Ish(tree) as ish:
            assert ish.held() == 1

    @pytest.mark.parametrize("absent", [NEVER, SILENT, ELSEWHERE])
    def test_any_other_state_of_the_daemon_allows_it(
        self, tree: Path, local: LocalDaemon, capsys, absent: NoDaemon
    ) -> None:
        local.absent = absent
        assert run(["index", "--here", str(tree)]) == 0
        assert f"The index of {tree} holds 2 chunks." in capsys.readouterr().err

    def test_a_file_that_stays_locked_is_an_error(
        self, tree: Path, monkeypatch
    ) -> None:
        def locked(*_given, **_named) -> None:
            raise StoreBusy("Another program holds the file.")

        monkeypatch.setattr(bootstrap, "refresh_indexes", locked)
        with Ish(tree) as ish, pytest.raises(StoreBusy, match="holds the file"):
            ish.index(here=True)

    @pytest.mark.parametrize("line", [["--here"], []], ids=["here", "daemon"])
    def test_reindex_reads_every_file_again(
        self, tree: Path, monkeypatch, line: Sequence[str]
    ) -> None:
        assert run(["index", str(tree)]) == 0
        asked: list[str] = []

        class Embeds(StubEmbedder):
            def embed_documents(self, texts):
                asked.extend(texts)
                return super().embed_documents(texts)

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Embeds())
        parsed: list[str] = []
        parse = bootstrap.Scan.parse_file
        monkeypatch.setattr(
            bootstrap.Scan,
            "parse_file",
            lambda scan, path: parsed.append(path.name) or parse(scan, path),
        )
        assert run(["index", *line, str(tree)]) == 0
        assert parsed == []
        assert run(["index", *line, "--reindex", str(tree)]) == 0
        assert sorted(parsed) == ["first.py", "second.py"]


@pytest.mark.parametrize("here", [False, True])
def test_the_reindex_of_the_settings_counts_too(
    tree: Path, monkeypatch, here: bool
) -> None:
    """A script can give the option in a ``Settings`` object, with no flag."""
    parsed: list[str] = []
    parse = bootstrap.Scan.parse_file
    monkeypatch.setattr(
        bootstrap.Scan,
        "parse_file",
        lambda scan, path: parsed.append(path.name) or parse(scan, path),
    )
    with Ish(tree, settings=Settings(reindex=True)) as ish:
        ish.index(here=here)
    assert sorted(parsed) == ["first.py", "second.py"]


@pytest.mark.parametrize("here", [False, True])
def test_an_open_session_reads_what_the_refresh_wrote(tree: Path, here: bool) -> None:
    with Ish(tree) as ish:
        assert len(ish.chunks()) == 1
        write(tree, "third")
        assert ish.index(here=here) == 3
        assert len(ish.chunks()) == 3


@pytest.mark.parametrize("line", [["--here"], []], ids=["here", "daemon"])
class TestAPathThatIsNoTreeOfItsOwn:
    @pytest.mark.parametrize("flag", [True, False], ids=["flag", "file"])
    def test_a_folder_gets_the_index_that_its_search_reads(
        self, tmp_path: Path, tree: Path, capsys, line: Sequence[str], flag: bool
    ) -> None:
        """With no ``federate``, a search reads no index below the folder."""
        write(tmp_path, "top")
        if not flag:
            user_config_path().parent.mkdir(parents=True, exist_ok=True)
            user_config_path().write_text("federate = false\n")
        own = [*line, *["--no-federate"] * flag, str(tmp_path)]
        assert run(["index", *own]) == 0
        assert f"The index of {tmp_path} holds 3 chunks." in capsys.readouterr().err
        with Ish(tree) as ish:
            assert ish.held() == 2

    def test_a_folder_of_indexes_gets_none(
        self, tmp_path: Path, tree: Path, line: Sequence[str]
    ) -> None:
        write(tmp_path, "top")
        assert run(["index", *line, str(tmp_path)]) == 0
        assert not index_of(tmp_path).exists()

    def test_a_file_gets_an_index(
        self, tmp_path: Path, capsys, line: Sequence[str]
    ) -> None:
        """A search of the file names this command."""
        write(tmp_path / "loose", "alone")
        path = tmp_path / "loose" / "alone.py"
        assert run(["alone", str(path)]) == 1
        assert f"Run ish index {path} to make one." in capsys.readouterr().err
        assert run(["index", *line, str(path)]) == 0
        assert f"The index of {path} holds 1 chunk." in capsys.readouterr().err

    def test_a_file_in_an_indexed_tree_gets_none(
        self, tree: Path, capsys, line: Sequence[str]
    ) -> None:
        path = tree / "first.py"
        assert run(["index", *line, str(path)]) == 0
        assert f"The index of {tree} holds 2 chunks." in capsys.readouterr().err
        assert not index_of(path).exists()


class TestAnIndexThatStaysAsItIs:
    @pytest.mark.parametrize("line", [["index"], ["index", "--here"]])
    def test_the_reason_reaches_the_person_once(
        self, tree: Path, capsys, line: Sequence[str]
    ) -> None:
        spoil(tree)
        assert run([*line, str(tree)]) == 1
        said = capsys.readouterr().err
        assert "max_chunks" in said or "ish.toml" in said
        assert len(said.splitlines()) == 1

    @pytest.mark.parametrize("here", [False, True])
    def test_another_tree_is_a_warning(
        self, tmp_path: Path, tree: Path, caplog, here: bool
    ) -> None:
        other = (tmp_path / "other").resolve()
        write(other, "alone")
        with Ish(other) as ish:
            ish.index()
        spoil(other)
        steps: list[Progress] = []
        with Ish(tmp_path, federate=True, refresh=True) as ish:
            ish.index(steps.append, here=here)
        warned = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert [f"Cannot refresh {other}: " in r.getMessage() for r in warned] == [True]
        assert {step.tree for step in steps if step.tree} == {tree, other}
        with Ish(tree) as ish:
            assert ish.held() == 2

    def test_a_failure_after_a_refresh_is_a_new_warning(
        self, tmp_path: Path, tree: Path, caplog
    ) -> None:
        """A window lives for days, so the person fixes a config meanwhile."""
        other = (tmp_path / "other").resolve()
        write(other, "alone")
        with Ish(other) as ish:
            ish.index()
        with Ish(tmp_path) as ish:
            for _again in range(2):
                spoil(other)
                ish.index()
                ish.index()
                (other / "ish.toml").unlink()
                ish.index()
        said = [m for m in caplog.messages if f"Cannot refresh {other}: " in m]
        assert len(said) == 2

    @pytest.mark.parametrize("error", [EmbedderFailed, ModelUnavailable])
    @pytest.mark.parametrize("line", [["index", "--here"], ["index"]])
    def test_a_model_that_does_not_answer_names_the_restart(
        self, tree: Path, monkeypatch, capsys, line: Sequence[str], error
    ) -> None:
        """The daemon kept a wrong ``OLLAMA_HOST`` that the person had corrected."""

        class Down(StubEmbedder):
            def embed_documents(self, texts):
                raise error("Cannot reach Ollama.")

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Down())
        assert run([*line, str(tree)]) == 1
        said = capsys.readouterr().err
        assert "Cannot reach Ollama." in said
        assert ("run: ish daemon restart" in said) is ("--here" not in line)

    @pytest.fixture()
    def source(self, monkeypatch) -> FakeSource:
        """The server of ``specs``, a tree that the config of the user names."""
        source = FakeSource({"a.py": b"def a():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        of_the_user(Settings(sources=("specs=svn://svn.example.invalid/hw",)))
        return source

    def test_a_server_that_does_not_answer_names_the_restart(
        self, tree: Path, source: FakeSource, caplog
    ) -> None:
        source.down = True
        with Ish(tree) as ish:
            assert ish.index() == 2
        (said,) = [m for m in caplog.messages if "ish daemon restart" in m]
        assert said.startswith(f"Cannot refresh {source.url}: ")

    def test_another_failure_of_a_server_tree_does_not(
        self, tree: Path, source: FakeSource, monkeypatch, caplog
    ) -> None:
        """A restart takes no index back that a newer ish divided."""
        with monkeypatch.context() as newer:
            newer.setattr(bootstrap, "CHUNKING_VERSION", "99")
            with Ish(tree) as ish:
                ish.index()
        with Ish(tree) as ish, pytest.raises(IndexLeft):
            ish.index()
        (root,) = bootstrap.source_roots(load_settings(projects=False))
        said = newer_division(root, on_a_server=True)
        assert said in caplog.messages
        assert "ish daemon restart" not in caplog.text

    def test_a_search_goes_on_after_a_refresh_that_failed(
        self, tmp_path: Path, tree: Path, capsys, monkeypatch
    ) -> None:
        """A line that only lists files ends with 1, because its refresh failed."""

        def failing(self, on_progress=None):
            raise NotRefreshed("Cannot refresh it.")

        monkeypatch.setattr(Ish, "index", failing)
        assert run(["--refresh", "first", str(tree)]) == 0
        shown = capsys.readouterr()
        assert "first.py" in shown.out
        assert shown.err.count("Cannot refresh it.") == 1
        assert run(["--refresh", str(tree)]) == 1
        assert "first.py" in capsys.readouterr().out


class TestAnIndexThatAnotherProgramWrites:
    @pytest.fixture(autouse=True)
    def held(self, tree: Path, monkeypatch) -> None:
        build = bootstrap.refresh_index

        def refused(settings, tree, *given, **named):
            if self.refusals:
                raise StoreBusy(self.refusals.pop())
            return build(settings, tree, *given, **named)

        self.refusals = ["Another ish refreshes it."]
        monkeypatch.setattr(bootstrap, "refresh_index", refused)
        monkeypatch.setattr(refresh_module, "FIRST_LOOK_SECONDS", 0.0)

    def test_a_person_waits_and_hears_why(self, tree: Path, caplog) -> None:
        with Ish(tree) as ish:
            assert ish.index() == 2
        said = "Another ish refreshes it. Waiting until it ends."
        assert [r.getMessage() for r in caplog.records].count(said) == 1

    def test_a_window_does_not_wait(self, tree: Path) -> None:
        steps: list[Progress] = []
        with Ish(tree) as ish:
            with pytest.raises(StoreBusy, match="Another ish refreshes it."):
                ish.index(wait=False)
            assert ish.held() == 1
            assert ish.index(steps.append, wait=False) == 2
        assert steps[0] == Progress(WAIT)


class TestWhatTheDaemonDoesNotTake:
    def test_an_address_on_the_line_is_named(
        self, tree: Path, monkeypatch, capsys
    ) -> None:
        assert run(["index", "--ollama-host", "gpu.example:1", str(tree)]) == 0
        said = capsys.readouterr().err
        assert "--ollama-host does not reach the ish daemon. Set ollama_host in" in said
        assert str(user_config_path()) in said
        # The next line of this process repeats nothing.
        monkeypatch.setenv("ISH_OLLAMA_HOST", "gpu.example:1")
        assert run(["index", str(tree)]) == 0
        assert "does not reach" not in capsys.readouterr().err

    def test_a_rule_of_the_index_is_named_when_the_refresh_fails(
        self, tree: Path, local: LocalDaemon, caplog
    ) -> None:
        local.absent = NEVER
        with Ish(tree, max_chunks=7) as ish, pytest.raises(NotRefreshed):
            ish.index()
        assert "The keyword max_chunks does not change a stored index" in caplog.text

    def test_a_keyword_is_named(self, tree: Path, caplog) -> None:
        with Ish(tree, ollama_host="gpu.example:1") as ish:
            ish.index()
        assert "The keyword ollama_host does not reach the ish daemon" in caplog.text

    def test_the_process_of_the_person_takes_it(self, tree: Path, capsys) -> None:
        line = ["index", "--here", "--ollama-host", "gpu.example:1", str(tree)]
        assert run(line) == 0
        assert "does not reach" not in capsys.readouterr().err

    def test_a_value_of_the_config_file_is_no_news(self, tree: Path, capsys) -> None:
        of_the_user(Settings(ollama_host="gpu.example:1"))
        assert run(["index", str(tree)]) == 0
        assert "does not reach" not in capsys.readouterr().err


def test_an_older_service_is_named(tree: Path, local: LocalDaemon, capsys) -> None:
    local.old_service = "0.1.0"
    assert run(["index", str(tree)]) == 0
    assert "The service starts ish 0.1.0" in capsys.readouterr().err


class TestForget:
    """The daemon would build the index again, or keep a file that is gone."""

    @pytest.fixture()
    def ended(self, local: LocalDaemon, monkeypatch) -> list[Path]:
        """Return the trees whose use in the daemon ended, as it goes."""
        ended: list[Path] = []
        local.runs()
        monkeypatch.setattr(local, "unwatch", ended.extend)
        return ended

    @pytest.mark.parametrize("folder", ["", "sub", ".."])
    @pytest.mark.parametrize("own", [False, True])
    def test_a_path_that_the_daemon_keeps_stays(
        self, tree: Path, ended, folder: str, own: bool
    ) -> None:
        """``sub`` of the list is a folder inside the tree, which holds its files."""
        (tree / "sub").mkdir()
        watched = tree / "sub" if folder == "sub" else tree
        bootstrap.build_watch_list().add(watched)
        asked = tree / folder if folder == ".." and not own else tree
        with Ish(asked) as ish, pytest.raises(StoreBusy) as said:
            ish.forget_own() if own else ish.forget()
        assert str(said.value) == f"ish watches {watched}. Run: ish unwatch {watched}"
        assert index_of(tree).exists()
        assert ended == []

    def test_a_path_that_waits_for_its_first_index_stays(
        self, tmp_path: Path, tree: Path, ended
    ) -> None:
        """The daemon builds an index there, and none can stay below the folder."""
        new = tmp_path / "new"
        new.mkdir()
        bootstrap.build_watch_list().add(new)
        with Ish(tmp_path) as ish, pytest.raises(StoreBusy, match="ish unwatch"):
            ish.forget()
        assert index_of(tree).exists()
        assert ended == []
        with Ish(tree) as ish:
            ish.forget()
        assert ended == [tree]

    def test_the_command_says_so(self, tree: Path, capsys) -> None:
        bootstrap.build_watch_list().add(tree)
        assert run(["--forget", str(tree)]) == 1
        assert f"Run: ish unwatch {tree}" in capsys.readouterr().err

    def test_the_use_ends_before_the_files_go(
        self, tmp_path: Path, tree: Path, local: LocalDaemon, monkeypatch
    ) -> None:
        write(tmp_path / "elsewhere", "alone")
        bootstrap.build_watch_list().add(tmp_path / "elsewhere")
        local.runs()
        used: list[tuple[list[Path], bool]] = []
        monkeypatch.setattr(
            local,
            "unwatch",
            lambda trees: used.append((list(trees), index_of(tree).exists())),
        )
        with Ish(tree) as ish:
            ish.forget()
        assert used == [([tree], True)]
        assert not index_of(tree).exists()

    def test_a_tree_with_no_index_asks_nobody(self, tmp_path: Path, ended) -> None:
        with Ish(tmp_path) as ish, pytest.raises(LookupError):
            ish.forget()
        assert ended == []


def test_a_stop_says_that_the_daemon_goes_on(tree: Path, monkeypatch, capsys) -> None:
    from ish.interfaces.cli import main as program

    def stop(line, step) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(program.ProgressLine, "show", stop)
    assert run(["index", str(tree)]) == 130
    said = "ish: The ish daemon goes on. See: ish daemon status\n"
    assert capsys.readouterr().err.endswith(said)


def test_a_request_for_the_tree_of_no_source_says_so_and_asks_nobody() -> None:
    """The user file does not name the source, so no refresh reads its server."""
    tree = bootstrap.tree_base(Settings()) / "specs"
    tree.mkdir(parents=True)
    with Ish(tree) as ish, pytest.raises(NotRefreshed, match="does not name"):
        ish.ask_index()
    assert daemon_of_the_test().asked == []

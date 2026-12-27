"""Test the checks of ish doctor and the Health view."""

import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ish import bootstrap
from ish.application.freshness import no_index
from ish.application.ports.service_manager import ServiceState
from ish.interfaces import doctor, heartbeat, processes
from ish.interfaces import install as installs
from ish.settings import Settings
from tests.index_files import listing, new_files


class Embedder:
    model_name = "nomic-embed-text"

    def __init__(self, fail: str = "") -> None:
        self.fail = fail

    def embed_query(self, text: str) -> list[float]:
        if self.fail:
            raise RuntimeError(self.fail)
        return [0.0]


class FakeEmbedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


class Session:
    def __init__(self, chunks: int = 3, fail: str = "", missing: str = "") -> None:
        self.settings = Settings()
        self.chunks = chunks
        self.fail = fail
        self.missing = missing

    def status(self) -> dict[str, object]:
        if self.fail:
            raise RuntimeError(self.fail)
        return {"chunks": self.chunks, "files": 1, "missing": self.missing or None}

    def unread(self) -> str | None:
        return None


class Remote:
    host = "docs.example.invalid"

    def __init__(self, version: str = "") -> None:
        self.version = version

    def read(self, tool: str, arguments: dict) -> str:
        return "Index for /srv"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch) -> Path:
    """Give the user config directory and the runtime directory to the test."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    return tmp_path


class TestConfig:
    def test_no_file_uses_the_defaults(self, home: Path) -> None:
        (check,) = doctor.check_config(home)
        assert check.level == doctor.INFO

    def test_a_file_that_reads_is_ok(self, home: Path) -> None:
        path = home / "config" / "ish" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text("tui_limit = 20\n")
        (check,) = doctor.check_config(home)
        assert check.level == doctor.OK

    def test_a_key_no_option_has_is_named(self, home: Path) -> None:
        """An older ish warned about each key a newer one added, on every run."""
        path = home / "config" / "ish" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text("gui_remote = true\ntui_limit = 20\n")
        (check,) = doctor.check_config(home)
        assert check.level == doctor.WARN
        assert "gui_remote" in check.detail

    def test_a_file_that_is_not_toml_fails(self, home: Path) -> None:
        (home / "ish.toml").write_text("= x")
        checks = doctor.check_config(home)
        assert [c.level for c in checks] == [doctor.FAIL, doctor.FAIL]

    def test_a_value_an_option_cannot_hold_fails(self, home: Path) -> None:
        (home / "ish.toml").write_text("tui_limit = 'many'\n")
        checks = doctor.check_config(home)
        assert checks[-1].level == doctor.FAIL
        assert "tui_limit" in checks[-1].detail


class TestEmbedder:
    def test_an_embedder_that_answers_is_ok_with_its_time(self) -> None:
        seen: list[Settings] = []
        clock = iter([1.0, 1.25])

        def build(settings: Settings) -> Embedder:
            seen.append(settings)
            return Embedder()

        (check,) = doctor.check_embedder(Settings(), build, lambda: next(clock))
        assert check.level == doctor.OK
        assert check.detail == "nomic-embed-text answers a query in 250 ms."
        assert seen[0].ollama_pull is False

    def test_the_address_of_a_daemon_shows_no_secret(self) -> None:
        backend = Embedder()
        backend.host = "http://bob:hunter2@gpu.example:1/ollama?key=hunter2"
        (check,) = doctor.check_embedder(Settings(), lambda _s: backend, lambda: 1.0)
        assert check.detail == (
            "nomic-embed-text at http://gpu.example:1/ollama answers a query in 0 ms."
        )
        (check,) = doctor.check_language_model(
            Settings(language_model="ollama"), lambda _s: backend
        )
        assert check.detail == (
            "ollama: nomic-embed-text at http://gpu.example:1/ollama"
        )

    def test_an_embedder_that_cannot_answer_fails(self) -> None:
        (check,) = doctor.check_embedder(
            Settings(), lambda _s: Embedder("connection refused")
        )
        assert check.level == doctor.FAIL
        assert "connection refused" in check.detail


class TestExtensions:
    NAMED = Settings(extensions=("ish-wiki",))

    def test_no_package_gives_no_line(self) -> None:
        assert doctor.check_extensions(Settings()) == []

    def test_a_package_says_what_it_gives(self, packages) -> None:
        packages.install_wiki()
        (check,) = doctor.check_extensions(self.NAMED)
        assert check == doctor.Check(
            "Extensions",
            doctor.OK,
            "ish-wiki gives the language wikitext and the source kind wiki.",
        )

    def test_a_package_that_is_not_installed_warns(self, packages) -> None:
        (check,) = doctor.check_extensions(self.NAMED)
        assert check.level == doctor.WARN
        assert "'ish-wiki', which is not installed" in check.detail

    def test_a_package_that_gives_nothing_warns(self, packages) -> None:
        packages.install("ish-wiki", {"other": {"x": "x:y"}})
        (check,) = doctor.check_extensions(self.NAMED)
        assert check.level == doctor.WARN
        assert "gives no parser and no file source" in check.detail

    def test_a_part_that_does_not_load_is_named_beside_the_rest(self, packages) -> None:
        packages.install(
            "ish-wiki",
            {
                "ish.parsers": {"w": "ish_gone:x"},
                "ish.file_sources": {"wiki": "ish_gone:x", "page": "ish_gone:x"},
            },
        )
        settings = replace(self.NAMED, sources=("specs=wiki://h/hw", "here=/srv"))
        given, parser, source = doctor.check_extensions(settings)
        assert given.detail == "ish-wiki gives the source kind page."
        assert (parser.level, source.level) == (doctor.WARN, doctor.WARN)
        assert "The parser in ish-wiki (ish_gone:x) failed to load" in parser.detail
        assert "The source in ish-wiki (ish_gone:x) failed to load" in source.detail

    def test_a_missing_package_of_a_source_hides_no_line(self, packages) -> None:
        """The URL names a kind that ish does not know, because of that package."""
        packages.install_wiki()
        settings = Settings(
            extensions=("ish-gone", "ish-wiki"),
            sources=("specs=page+https://h/hw", "hb=wiki+https://h/hb"),
        )
        missing, given = doctor.check_extensions(settings)
        assert missing.level == doctor.WARN
        assert "'ish-gone', which is not installed" in missing.detail
        assert given.level == doctor.OK
        assert "ish_wiki_source" in sys.modules

    def test_what_an_earlier_package_gives_is_a_problem(self, packages) -> None:
        packages.install_wiki()
        packages.install(
            "ish-second",
            {
                "ish.parsers": {"w": "ish_wiki_parser:WikitextParser"},
                "ish.file_sources": {"wiki": "ish_wiki_source:WikiSource"},
            },
        )
        first, language, kind = doctor.check_extensions(
            Settings(extensions=("ish-wiki", "ish-second"))
        )
        assert first.level == doctor.OK
        assert (language.level, kind.level) == (doctor.WARN, doctor.WARN)
        assert language.detail == (
            "ish-second gives the language 'wikitext', which ish-wiki already "
            "gives. ish uses the first."
        )
        assert "the source kind 'wiki', which ish-wiki already gives" in kind.detail


class TestLanguageModel:
    def test_none_set_is_said(self) -> None:
        (check,) = doctor.check_language_model(Settings(language_model=""))
        assert check.level == doctor.INFO

    def test_a_model_that_builds_is_ok(self) -> None:
        class Model:
            model_name = "sonnet"

        settings = Settings(language_model="claude-cli")
        (check,) = doctor.check_language_model(settings, lambda _s: Model())
        assert check == doctor.Check("Language model", doctor.OK, "claude-cli: sonnet")

    def test_a_model_that_cannot_run_fails(self) -> None:
        def refuse(_settings: Settings) -> Any:
            raise RuntimeError("The claude-cli backend needs claude on PATH.")

        settings = Settings(language_model="claude-cli")
        (check,) = doctor.check_language_model(settings, refuse)
        assert check.level == doctor.FAIL
        assert "PATH" in check.detail


class TestIndex:
    def test_an_index_that_holds_chunks_is_ok(self) -> None:
        (check,) = doctor.check_index(Path("/fw"), Session(3))
        assert check.level == doctor.OK
        assert "3 chunks in 1 files" in check.detail

    def test_no_index_says_how_to_build_one(self) -> None:
        missing = no_index(Path("/fw"))
        (check,) = doctor.check_index(Path("/fw"), Session(0, missing=missing))
        assert check.level == doctor.WARN
        assert check.detail == missing

    def test_an_empty_index_says_it_holds_no_chunk(self) -> None:
        (check,) = doctor.check_index(Path("/fw"), Session(0))
        assert check.level == doctor.WARN
        assert check.detail == "/fw: the index holds no chunk."

    def test_an_index_that_cannot_be_read_fails(self) -> None:
        (check,) = doctor.check_index(Path("/fw"), Session(fail="locked"))
        assert check.level == doctor.FAIL


class TestServers:
    def status(self, **changes: Any) -> heartbeat.Status:
        return replace(
            heartbeat.Status(tree=Path("/fw"), pid=7, updated=1000.0), **changes
        )

    def test_no_server_says_how_to_start_one(self) -> None:
        (check,) = doctor.check_servers(lambda: [], lambda: 1000.0)
        assert check.level == doctor.INFO
        assert check.detail.startswith("No ish-daemon runs.")

    def test_a_daemon_that_keeps_no_path_is_named(self) -> None:
        """It writes no status file."""
        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        (check,) = doctor.check_servers(lambda: [])
        lock.free()
        assert check.level == doctor.INFO
        # The files of a daemon with another runtime directory do not show here.
        assert check.detail.startswith("An ish-daemon runs, and ish finds no status")
        assert check.fix == "To see each path of the list, run: ish watch"

    def test_each_live_server_says_what_it_does(self) -> None:
        live = [
            self.status(refreshing="embedding", last_finished=1000.0 - 40),
            self.status(pid=8, last_finished=1000.0 - 600),
            self.status(pid=9, last_finished=1000.0 - 7200),
            self.status(pid=10),
            self.status(pid=11, updated=0.0),
        ]
        checks = doctor.check_servers(lambda: live, lambda: 1000.0, lambda _t: 5)
        assert [c.detail for c in checks] == [
            "ish-daemon 7: /fw, embedding, last refresh 40 s ago",
            "ish-daemon 8: /fw, waiting, last refresh 10 min ago",
            "ish-daemon 9: /fw, waiting, last refresh 2 h ago",
            "ish-daemon 10: /fw, waiting",
        ]

    def test_a_server_whose_last_round_left_an_index_out_says_so(self) -> None:
        """Its clients leave the refresh to it, and see no error."""
        live = [
            self.status(last_finished=960.0, last_round=990.0, incomplete=True),
            self.status(pid=8, last_round=990.0, incomplete=True),
            # The other index of this one has a longer interval.
            self.status(pid=9, last_finished=960.0, last_round=990.0),
        ]
        checks = doctor.check_servers(lambda: live, lambda: 1000.0, lambda _t: 5)
        said = "Its last round did not refresh each index."
        assert [(c.level, c.detail) for c in checks] == [
            (doctor.INFO, f"ish-daemon 7: /fw, waiting, last refresh 40 s ago. {said}"),
            (doctor.INFO, f"ish-daemon 8: /fw, waiting. {said}"),
            (doctor.OK, "ish-daemon 9: /fw, waiting, last refresh 40 s ago"),
        ]
        assert "Read the log of the daemon." in checks[0].fix

    def test_a_tree_with_no_chunk_after_a_refresh_warns(self) -> None:
        """ish-daemon refreshed a tree to nothing for days, and read as ok."""
        live = [
            self.status(tree=Path("/empty"), last_finished=990.0),
            self.status(pid=8, tree=Path("/full"), last_finished=990.0),
        ]
        counts = {Path("/empty"): 0, Path("/full"): 12}
        checks = doctor.check_servers(lambda: live, lambda: 1000.0, counts.__getitem__)
        assert [c.level for c in checks] == [doctor.WARN, doctor.OK]
        assert checks[0].detail == (
            "ish-daemon 7: /empty holds no chunk after its last refresh."
        )
        assert "ish list chunks /empty" in checks[0].fix

    def test_a_tree_not_yet_refreshed_is_not_judged(self) -> None:
        asked: list[Path] = []

        def held(tree: Path) -> int:
            asked.append(tree)
            return 0

        live = [
            self.status(),
            self.status(pid=8, refreshing="embedding", last_finished=990.0),
        ]
        checks = doctor.check_servers(lambda: live, lambda: 1000.0, held)
        assert [c.level for c in checks] == [doctor.OK, doctor.OK]
        assert asked == []

    def test_the_count_reads_the_stored_index_of_the_tree(
        self, home: Path, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        tree = tmp_path / "tree"
        tree.mkdir()
        assert doctor._held(tree) == 0

    def test_the_count_of_a_tree_with_no_index_writes_no_file(
        self, home: Path, tmp_path: Path, monkeypatch
    ) -> None:
        """The check left an empty index of 68 KB in the data directory."""
        data = tmp_path / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def f():\n    pass\n")
        before = listing(data)
        doctor._held(tree)
        assert new_files(data, before) == set()

    def test_the_index_check_of_a_tree_with_no_index_writes_no_file(
        self, home: Path, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.interfaces.python.api import Ish

        data = tmp_path / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def f():\n    pass\n")
        before = listing(data)
        with Ish(tree, settings=Settings(git=False)) as session:
            (check,) = doctor.check_index(tree, session)
        assert check.detail == no_index(tree)
        assert new_files(data, before) == set()

    def test_an_indexed_place_beside_the_tree_is_not_its_index(
        self, home: Path, tmp_path: Path, monkeypatch
    ) -> None:
        """The check said "1 chunks in 1 files" and counted the chunk of a place."""
        from ish import bootstrap
        from ish.interfaces.python.api import Ish

        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: FakeEmbedder())
        data = tmp_path / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        place = tmp_path / "place"
        place.mkdir()
        (place / "p.py").write_text("def penguin():\n    pass\n")
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.py").write_text("def walrus():\n    pass\n")
        settings = Settings(git=False, sources=(f"pl={place}",))
        with Ish(place, settings=settings) as indexed:
            assert indexed.index() == 1
        before = listing(data)
        with Ish(tree, settings=settings) as session:
            (check,) = doctor.check_index(tree, session)
        assert check.level == doctor.WARN
        assert check.detail == no_index(tree)
        assert new_files(data, before) == set()

    def test_the_statuses_of_the_runtime_directory_are_the_default(
        self, home: Path
    ) -> None:
        (check,) = doctor.check_servers()
        assert check.level == doctor.INFO


class TestMcpServers:
    """Verify the listing of the ish-mcp processes of the user.

    One machine held seven, from 3 to 16 days old, and nothing showed them.
    """

    @staticmethod
    def server(**changes: Any) -> processes.McpProcess:
        made = processes.McpProcess(
            pid=200,
            host="claude",
            host_pid=120,
            age=600.0,
            rss=88 * 2**20,
            cpu=4.97,
            tree=Path("/fw"),
        )
        return replace(made, **changes)

    def test_a_platform_with_no_listing_says_so(self) -> None:
        (check,) = doctor.check_mcp(lambda: None)
        assert check.level == doctor.INFO
        assert "only on Linux and macOS" in check.detail

    def test_no_server_is_said(self) -> None:
        (check,) = doctor.check_mcp(lambda: [])
        assert (check.level, check.detail) == (doctor.INFO, "No ish-mcp runs.")

    def test_each_server_names_its_host_its_age_and_its_memory(self) -> None:
        listed = [
            self.server(),
            self.server(pid=201, age=16 * 86400, cpu=None, tree=None),
            self.server(pid=202, http=True, host="systemd", host_pid=1),
        ]
        checks = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert [(c.level, c.detail) for c in checks] == [
            (
                doctor.OK,
                "ish-mcp 200 of claude, 10 min old, 88 MB, 5.0 s of CPU, in /fw",
            ),
            (doctor.OK, "ish-mcp 201 of claude, 16 d old, 88 MB"),
            (
                doctor.OK,
                "ish-mcp 202 over HTTP, 10 min old, 88 MB, 5.0 s of CPU, in /fw",
            ),
        ]

    def test_a_server_whose_host_is_gone_warns(self) -> None:
        listed = [self.server(host="systemd", host_pid=1)]
        (check,) = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert check.level == doctor.WARN
        assert check.detail.endswith("Its host is gone.")
        assert check.fix == "Run: kill 200"

    def test_a_host_with_no_name_is_said(self) -> None:
        listed = [self.server(host="", host_pid=999)]
        (check,) = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert check.detail.startswith("ish-mcp 200 of no host,")

    def test_servers_of_one_tree_with_no_keeper_suggest_the_service(
        self, tmp_path: Path
    ) -> None:
        listed = [self.server(tree=tmp_path, pid=p) for p in (200, 201, 203)]
        checks = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert checks[-1] == doctor.Check(
            doctor.MCP,
            doctor.INFO,
            f"3 ish-mcp read {tmp_path}, and no ish-daemon keeps it, so each of "
            "them refreshes it.",
            f"Run: ish watch {tmp_path}, then ish install service",
        )

    def test_servers_of_a_kept_tree_suggest_nothing(self, tmp_path: Path) -> None:
        listed = [self.server(tree=tmp_path), self.server(pid=201, tree=tmp_path)]
        checks = doctor.check_mcp(lambda: listed, lambda _tree: True)
        assert len(checks) == 2

    def test_servers_over_http_and_of_other_trees_suggest_nothing(self) -> None:
        listed = [
            self.server(),
            self.server(pid=201, tree=Path("/other")),
            self.server(pid=202, http=True),
        ]
        checks = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert len(checks) == 3

    def test_a_host_of_another_user_gets_no_kill(self) -> None:
        listed = [self.server(host=processes.UNKNOWN, host_pid=4242)]
        (check,) = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert check.level == doctor.OK
        assert check.detail.startswith("ish-mcp 200 of unknown,")
        assert "kill" not in check.fix

    def test_a_tree_that_is_not_utf8_is_shown(self, tmp_path: Path) -> None:
        """A name of surrogates broke the terminal and the window."""
        import os

        odd = Path(os.fsdecode(bytes(tmp_path) + b"/tr\xffee"))
        odd.mkdir()
        listed = [self.server(tree=odd), self.server(pid=201, tree=odd)]
        checks = doctor.check_mcp(lambda: listed, lambda _tree: False)
        for check in checks:
            (check.detail + check.fix).encode("utf-8")
        assert checks[0].detail.endswith("tr\ufffdee")
        assert "ish watch" in checks[-1].fix
        assert str(tmp_path) not in checks[-1].fix

    def test_a_tree_with_a_space_is_quoted(self, tmp_path: Path) -> None:
        spaced = tmp_path / "my tree"
        spaced.mkdir()
        listed = [self.server(tree=spaced), self.server(pid=201, tree=spaced)]
        checks = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert checks[-1].fix == (
            f"Run: ish watch '{spaced}', then ish install service"
        )

    def test_a_deleted_tree_gets_no_hint(self, tmp_path: Path) -> None:
        gone = tmp_path / "gone (deleted)"
        listed = [self.server(tree=gone), self.server(pid=201, tree=gone)]
        checks = doctor.check_mcp(lambda: listed, lambda _tree: False)
        assert len(checks) == 2

    def test_a_tree_no_server_keeps_is_not_kept(
        self, home: Path, tmp_path: Path
    ) -> None:
        assert doctor._kept(tmp_path) is False

    def test_a_tree_a_server_keeps_is_kept(self, home: Path, tmp_path: Path) -> None:
        import time

        heartbeat.write(
            heartbeat.status_for(tmp_path),
            heartbeat.Status(tree=tmp_path.resolve(), pid=7, updated=time.time()),
        )
        assert doctor._kept(tmp_path) is True


class TestRemote:
    def test_no_server_is_said(self) -> None:
        (check,) = doctor.check_remote(Settings())
        assert check.level == doctor.INFO

    def test_a_server_of_the_same_version_is_ok(self, monkeypatch) -> None:
        monkeypatch.setattr(doctor, "version", lambda: "0.17.0")
        settings = Settings(remote="https://docs.example.invalid/mcp")
        (check,) = doctor.check_remote(settings, lambda _s: Remote("0.17.0"))
        assert check.level == doctor.OK

    def test_a_server_of_another_version_warns(self, monkeypatch) -> None:
        monkeypatch.setattr(doctor, "version", lambda: "0.17.0")
        settings = Settings(remote="https://docs.example.invalid/mcp")
        (check,) = doctor.check_remote(settings, lambda _s: Remote("0.16.2"))
        assert check.level == doctor.WARN
        assert "0.16.2" in check.detail

    def test_a_server_that_does_not_answer_says_how_to_sign_in(self) -> None:
        def refuse(_settings: Settings) -> Remote:
            raise RuntimeError("401")

        settings = Settings(remote="https://docs.example.invalid/mcp")
        (check,) = doctor.check_remote(settings, refuse)
        assert check.level == doctor.FAIL
        assert "ish remote login" in check.fix

    def test_the_client_of_the_server_is_built_from_the_settings(
        self, monkeypatch
    ) -> None:
        from ish.interfaces.python import remote

        monkeypatch.setattr(remote, "RemoteIsh", lambda settings: Remote("x"))
        settings = Settings(remote="https://docs.example.invalid/mcp")
        assert doctor._remote_session(settings).version == "x"


class TestService:
    class Manager:
        def __init__(self, state=None, fail: str = "") -> None:
            self._state = state
            self.fail = fail

        def state(self):
            if self.fail:
                raise RuntimeError(self.fail)
            return self._state

    @pytest.mark.parametrize(
        ("state", "level"),
        [
            ((True, True, True), doctor.OK),
            ((True, True, False), doctor.WARN),
            ((False, False, False), doctor.INFO),
        ],
    )
    def test_the_service_and_its_trees(self, home: Path, state, level) -> None:
        (check,) = doctor.check_service(self.Manager(ServiceState(*state)))
        assert check.level == level
        assert "watch_trees" in check.detail or check.level == doctor.INFO

    def test_a_disabled_service_says_how_to_enable_it(self, home: Path) -> None:
        (check,) = doctor.check_service(self.Manager(ServiceState(True, False, True)))
        assert check.level == doctor.WARN
        assert check.fix == "Run: ish install service"

    def test_trees_in_watch_trees_are_counted(self, home: Path, monkeypatch) -> None:
        from ish.interfaces import service as services

        monkeypatch.setattr(services, "watched", lambda: [Path("/a"), Path("/b")])
        (check,) = doctor.check_service(self.Manager(ServiceState(True, True, True)))
        assert "2 paths in watch_trees" in check.detail

    def test_a_service_that_cannot_be_read_warns(self, home: Path) -> None:
        (check,) = doctor.check_service(self.Manager(fail="no systemctl"))
        assert check.level == doctor.WARN

    def test_the_manager_of_this_system_is_the_default(
        self, home: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            bootstrap,
            "build_service_manager",
            lambda: self.Manager(ServiceState(False, False, False)),
        )
        (check,) = doctor.check_service()
        assert check.level == doctor.INFO


class TestReport:
    def test_every_check_runs_in_order(self, home: Path, monkeypatch) -> None:
        monkeypatch.setattr(
            doctor, "check_embedder", lambda s: [doctor.Check("E", doctor.OK, "e")]
        )
        monkeypatch.setattr(
            doctor,
            "check_language_model",
            lambda s: [doctor.Check("L", doctor.OK, "l")],
        )
        monkeypatch.setattr(
            doctor, "check_service", lambda: [doctor.Check("S", doctor.OK, "s")]
        )
        # The clients of the machine that runs the test are not its subject.
        monkeypatch.setattr(
            doctor, "check_clients", lambda: [doctor.Check("C", doctor.OK, "c")]
        )
        # So are the ish-mcp processes of the machine.
        monkeypatch.setattr(
            doctor, "check_mcp", lambda: [doctor.Check("M", doctor.OK, "m")]
        )
        report = doctor.run(home, Session())
        assert [c.area for c in report] == [
            "ish",
            "Config",
            "E",
            "L",
            "Index",
            "Servers",
            "M",
            "S",
            "C",
            "Remote",
        ]

    def test_a_check_that_breaks_fails_and_the_next_one_runs(self) -> None:
        def broken() -> list[doctor.Check]:
            raise RuntimeError("boom")

        report = doctor.run(
            Path("/fw"),
            Session(),
            checks={
                "embedder": broken,
                "x": lambda: [doctor.Check("X", doctor.OK, "")],
            },
        )
        assert report[0] == doctor.Check(
            "Embedder", doctor.FAIL, "The check failed: boom"
        )
        assert report[1].area == "X"

    def test_the_worst_level_of_a_report(self) -> None:
        def check(level: str) -> doctor.Check:
            return doctor.Check("a", level, "")

        assert doctor.worst([check(doctor.OK), check(doctor.WARN)]) == doctor.WARN
        assert doctor.worst([check(doctor.FAIL), check(doctor.INFO)]) == doctor.FAIL
        assert doctor.worst([]) == doctor.INFO

    def test_the_version_of_a_source_tree_is_unknown(self, monkeypatch) -> None:
        import importlib.metadata

        def missing(_name: str) -> str:
            raise importlib.metadata.PackageNotFoundError

        monkeypatch.setattr(importlib.metadata, "version", missing)
        assert doctor.version() == "unknown"


class Client:
    def __init__(self, name: str, state: installs.State) -> None:
        self.name = name
        self._state = state

    def state(self) -> installs.State:
        return self._state


class TestClients:
    """An update of ish left an older Neovim client, and nothing said so."""

    def test_a_copy_that_is_not_current_says_how_to_renew_it(self) -> None:
        report = doctor.check_clients(
            [
                Client("completion", installs.State(True, "/data/zsh")),
                Client("nvim", installs.State(True, "/data/nvim", current=False)),
                Client("vscode", installs.State(True, "version 0.2.0")),
                Client("emacs", installs.State(True, "/data/emacs")),
            ]
        )
        assert [(check.area, check.level) for check in report] == [
            ("Completion", doctor.OK),
            ("Neovim", doctor.WARN),
            ("VS Code", doctor.OK),
            ("emacs", doctor.OK),
        ]
        assert report[0].detail == "Installed: /data/zsh."
        assert report[1].fix == "Run: ish install nvim"
        assert report[2].detail == "Installed: version 0.2.0."

    def test_a_completion_the_shell_does_not_read_is_a_warning(self) -> None:
        """The completion read as installed in a folder that zsh never reads."""
        state = installs.State(
            True, "/data/zsh", unused="zsh does not read that folder"
        )
        (check,) = doctor.check_clients([Client("completion", state)])
        assert check.level == doctor.WARN
        assert check.detail == (
            "Installed in /data/zsh, but zsh does not read that folder."
        )
        assert check.fix == "Run: ish install completion, and do what it says"

    def test_a_client_that_is_not_installed_gives_no_line(self) -> None:
        assert doctor.check_clients([Client("nvim", installs.State(False))]) == []

    def test_the_clients_of_this_machine_are_the_default(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        monkeypatch.setenv("SHELL", "/bin/zsh")
        monkeypatch.delenv("NVIM_APPNAME", raising=False)
        # The plugin of Claude Code on this machine is not the subject.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))

        def no_program(*_words, **_options):
            raise FileNotFoundError("no zsh and no code in a test")

        # The check must start neither the zsh nor the VS Code of this machine.
        monkeypatch.setattr(installs.subprocess, "run", no_program)
        monkeypatch.setattr(installs.shutil, "which", lambda _name: None)
        assert doctor.check_clients() == []
        installs.Nvim().install()
        (check,) = doctor.check_clients()
        assert (check.area, check.level) == ("Neovim", doctor.OK)


class TestVersion:
    """The report names the version, and a newer one when it is out."""

    def test_no_update_gives_the_version_alone(self) -> None:
        asked: list[bool] = []

        def find(enabled: bool):
            asked.append(enabled)
            return None

        report = doctor.check_version(Settings(check_updates=False), find)
        assert [c.level for c in report] == [doctor.INFO]
        assert asked == [False]

    def test_a_newer_ish_warns_with_the_fix(self) -> None:
        from ish.interfaces.updates import Update

        found = Update("0.17.0", "0.18.0", ("pipx", "upgrade", "x"))
        report = doctor.check_version(Settings(), lambda _on: found)
        assert report[1] == doctor.Check(
            "ish",
            doctor.WARN,
            "ish 0.18.0 is out, and this is 0.17.0.",
            "Run: ish update",
            doctor.UPDATE,
        )

    def test_a_pinned_ish_has_no_repair(self) -> None:
        """ish update leaves a pin, so a button would do nothing."""
        from ish.interfaces.updates import Update

        found = Update("0.17.0", "0.18.0", ("uv", "tool", "x"), pinned="==0.17.0")
        assert doctor.check_version(Settings(), lambda _on: found)[1].repair == ()

    def test_an_ish_of_an_unknown_tool_has_no_repair(self) -> None:
        from ish.interfaces.updates import Update

        found = Update("0.17.0", "0.18.0")
        assert doctor.check_version(Settings(), lambda _on: found)[1].repair == ()

    def test_the_default_asks_the_update_module(self) -> None:
        # The conftest leaves PyPI silent, so no update is found.
        assert len(doctor.check_version(Settings())) == 1


class TestRepair:
    """The Health view could say what was wrong, and could not fix it."""

    def test_each_fix_of_one_command_names_its_repair(
        self, home: Path, monkeypatch
    ) -> None:
        (embedder,) = doctor.check_embedder(Settings(), lambda _s: Embedder("no"))
        (empty,) = doctor.check_index(Path("/fw"), Session(0))
        (broken,) = doctor.check_index(Path("/fw"), Session(fail="locked"))
        (disabled,) = doctor.check_service(
            TestService.Manager(ServiceState(True, False, True))
        )
        (stopped,) = doctor.check_service(
            TestService.Manager(ServiceState(True, True, False))
        )
        (old,) = doctor.check_clients(
            [Client("nvim", installs.State(True, "/data/nvim", current=False))]
        )
        assert embedder.repair == ("setup", "embedding")
        assert empty.repair == broken.repair == ("index", "/fw")
        assert disabled.repair == ("install", "service")
        assert stopped.repair == ()
        assert stopped.fix == "Run: ish watch PATH, then ish service start"
        monkeypatch.setenv("ISH_WATCH_TREES", str(home))
        (stopped,) = doctor.check_service(
            TestService.Manager(ServiceState(True, True, False))
        )
        assert stopped.repair == ("service", "start")
        assert old.repair == ("install", "nvim")

    def test_a_fix_that_needs_a_person_has_no_repair(self, home: Path) -> None:
        """A sign-in asks for a password, and an answer needs consent."""
        state = installs.State(True, "/data/zsh", unused="zsh does not read it")
        (unused,) = doctor.check_clients([Client("completion", state)])
        (model,) = doctor.check_language_model(Settings())
        (remote,) = doctor.check_remote(
            Settings(remote="https://ish.example.com/mcp"),
            lambda _s: (_ for _ in ()).throw(RuntimeError("401")),
        )
        assert unused.repair == model.repair == remote.repair == ()

    def test_it_runs_ish_with_this_interpreter_and_no_input(self) -> None:
        import subprocess
        import sys

        seen: list[tuple[list[str], dict]] = []

        def run(command, **options):
            seen.append((command, options))
            return subprocess.CompletedProcess(command, 0)

        assert doctor.repair(("index", "/fw"), run) is True
        command, options = seen[0]
        assert command[0] == sys.executable
        assert command[-2:] == ["index", "/fw"]
        assert options["stdin"] == subprocess.DEVNULL

    def test_a_command_that_fails_is_false(self) -> None:
        import subprocess

        assert (
            doctor.repair(("update",), lambda c, **o: subprocess.CompletedProcess(c, 1))
            is False
        )

    def test_a_command_that_cannot_start_is_false(self) -> None:
        def run(command, **options):
            raise OSError("no interpreter")

        assert doctor.repair(("update",), run) is False

    def test_the_command_runs_the_line_of_ish(self, tmp_path: Path) -> None:
        """The command is the real one, so a typo in it cannot pass."""
        assert doctor.repair(("--version",)) is True


class TestSeveralServers:
    LAB = "https://lab.example.invalid/mcp"
    DOCS = "https://docs.example.invalid/mcp"

    def test_each_server_has_a_check_that_names_it(self) -> None:
        def connect(settings: Settings) -> Remote:
            if settings.remote == self.LAB:
                raise RuntimeError("401")
            return Remote(doctor.version())

        settings = Settings(remotes=(f"lab={self.LAB}", f"docs={self.DOCS}"))
        lab, docs = doctor.check_remote(settings, connect)
        assert (lab.level, docs.level) == (doctor.FAIL, doctor.OK)
        assert lab.detail.startswith("lab: ")
        assert lab.fix == "Sign in with: ish remote login --url lab"

    def test_a_remote_that_is_no_url_is_checked_too(self) -> None:
        def refuse(_settings: Settings) -> Remote:
            raise RuntimeError("not an http or https URL")

        (check,) = doctor.check_remote(Settings(remote="lab"), refuse)
        assert check.level == doctor.FAIL

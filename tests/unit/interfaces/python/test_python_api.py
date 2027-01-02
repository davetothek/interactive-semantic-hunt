"""Test the Python API, which wires the same use cases the CLI wires."""

from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application import stored
from ish.application.freshness import HEARD_SECONDS, no_index
from ish.application.ports.channel import DaemonRecord, Unreachable
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.ports.language_model import LanguageModelError
from ish.application.progress import Progress
from ish.domain.chunk import Chunk
from ish.interfaces import setup as setups
from ish.interfaces.python import api
from ish.interfaces.python.api import Ish
from ish.settings import Settings, load_settings
from tests.aged import daemon_of_the_test
from tests.config_files import of_the_user
from tests.local_daemon import LocalDaemon


@pytest.fixture(autouse=True)
def unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer with no check of the claims and no challenge.

    The tests of this module pin how an answer searches, reads, and
    reports. The check and the challenge add turns of their own, and
    ``tests/unit/interfaces/python/test_checks.py`` covers them.
    """
    monkeypatch.setattr(api, "checks", lambda *args, **named: {})


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "app.py").write_text("def parse_config():\n    return 1\n")
    (tmp_path / "docs" / "guide.md").write_text("# Guide\n\nHow to configure it.\n")
    (tmp_path / "tests" / "test_app.py").write_text("def test_parse():\n    pass\n")
    return tmp_path


@pytest.fixture()
def offline(monkeypatch) -> None:
    """Replace the embedder so no model or daemon is needed."""
    from ish import bootstrap

    class Fake:
        model_name = "fake"

        def embed_documents(self, texts):
            return [[float(len(t)), 1.0] for t in texts]

        def embed_query(self, text):
            return [float(len(text)), 1.0]

    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Fake())


def _ish(project: Path) -> Ish:
    return Ish(project, settings=Settings(no_cache=True, git=False))


class TestLifetime:
    def test_path_is_resolved(self, project: Path) -> None:
        assert _ish(project).path == project.resolve()

    def test_context_manager_closes(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            ish.index()
            assert ish._search is not None
        assert ish._search is None

    def test_reopens_after_close(self, project: Path, offline) -> None:
        ish = _ish(project)
        ish.index()
        ish.close()
        assert ish.index() > 0

    def test_overrides_apply(self, project: Path) -> None:
        assert Ish(project, settings=Settings(), limit=42).settings.limit == 42

    def test_repr_names_the_path(self, project: Path) -> None:
        assert str(project.resolve()) in repr(_ish(project))


class TestReading:
    def test_index_reports_a_count(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            assert ish.index() > 0

    def test_search_never_builds_a_language_model(
        self, project: Path, offline, monkeypatch
    ) -> None:
        """A search sends no text anywhere but the embedder."""

        def refuse(settings, **_):
            raise AssertionError("a search built a language model")

        monkeypatch.setattr(bootstrap, "build_language_model", refuse)
        settings = Settings(
            no_cache=True,
            git=False,
            language_model="stub",
            allowed_language_models=("stub",),
        )
        with Ish(project, settings=settings) as ish:
            assert ish.search("configure", limit=3)

    def test_search_returns_ranked_pairs(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            results = ish.search("configure", limit=3)
            assert results
            assert all(isinstance(score, float) for _chunk, score in results)

    def test_chunks_lists_everything(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            ish.index()
            assert len(ish.chunks()) == ish.index()

    def test_a_filter_narrows_the_listing(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            ish.index()
            assert all(c.language == "markdown" for c in ish.chunks(lang=["markdown"]))

    def test_a_type_filter_narrows_the_listing(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            ish.index()
            names = {c.path.name for c in ish.chunks(type=["doc"])}
            assert names == {"guide.md"}

    def test_a_filter_in_the_query_wins(self, project: Path, offline) -> None:
        """A word typed into the query beats the argument."""
        with _ish(project) as ish:
            ish.index()
            results = ish.search("type:doc configure", limit=5, type=["code"])
            assert all(c.path.name == "guide.md" for c, _ in results)

    def test_a_language_alias_is_accepted(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            ish.index()
            assert ish.chunks(lang=["md"]) == ish.chunks(lang=["markdown"])


class TestIndex:
    def test_reads_what_the_refresh_wrote(
        self, project: Path, offline, monkeypatch
    ) -> None:
        """The session holds the index open while the daemon writes it."""
        monkeypatch.setenv("XDG_DATA_HOME", str(project / ".data"))
        ish = Ish(project, settings=Settings(git=False))
        ish.index()
        assert ish._search is not None

        (project / "late.py").write_text("def late():\n    pass\n")
        held, said = ish.held(), []
        assert ish.index(said.append) == held + 1
        assert said and all(isinstance(step, Progress) for step in said)


class TestAParentOfTwoTrees:
    """A folder with no index of its own, above two trees that have one each."""

    @pytest.fixture()
    def parent(self, tmp_path: Path, offline, monkeypatch) -> Path:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        root = tmp_path / "parent"
        for name in ("a", "b"):
            (root / name).mkdir(parents=True)
            (root / name / f"{name}.py").write_text(f"def {name}():\n    pass\n")
            with Ish(root / name, settings=Settings(git=False)) as tree:
                tree.index()
        return root.resolve()

    def test_a_search_of_it_warns_of_nothing(self, parent: Path, caplog) -> None:
        with Ish(parent, settings=Settings(git=False)) as ish:
            with caplog.at_level("WARNING"):
                assert ish.search("a")
        assert caplog.text == ""

    def test_the_status_of_it_warns_of_nothing(self, parent: Path, caplog) -> None:
        """ish doctor reads the status, and printed a warning above its report."""
        from ish.interfaces import doctor

        with Ish(parent, settings=Settings(git=False)) as ish:
            with caplog.at_level("WARNING"):
                checks = doctor.check_index(parent, ish)
        assert caplog.text == ""
        assert checks[0].detail == f"{parent}: 2 chunks in 2 files."

    def test_index_refreshes_each_tree_and_waits_for_each(
        self, parent: Path, caplog
    ) -> None:
        """The count was the one from before the refresh."""
        for name in ("a", "b"):
            (parent / name / "late.py").write_text("def late():\n    pass\n")
        settings = Settings(git=False, refresh=True)
        with Ish(parent, settings=settings) as ish, caplog.at_level("WARNING"):
            assert ish.index() == 4
        assert caplog.text == ""


class TestSharedSession:
    """Verify the behavior every interface relies on the session for."""

    def test_the_index_is_brought_up_to_date_once(
        self, project: Path, offline, monkeypatch
    ) -> None:
        """A resident interface must not walk the tree for every question."""
        with _ish(project) as ish:
            counted: list[int] = []
            original = ish._use_case.build_index
            monkeypatch.setattr(
                ish._use_case,
                "build_index",
                lambda path, on_progress=None, *, wait=False: (
                    counted.append(1) or original(path)
                ),
            )
            ish.search("configure")
            ish.search("configure")
            ish.chunks()
            assert counted == [1]
            ish.index()
            assert counted == [1, 1]

    def test_a_query_of_only_filters_is_refused(self, project: Path, offline) -> None:
        with _ish(project) as ish, pytest.raises(ValueError, match="only filters"):
            ish.search("lang:python type:code")

    def test_filters_rank_query_then_argument_then_configuration(
        self, project: Path
    ) -> None:
        ish = Ish(project, settings=Settings(no_cache=True, git=False, type=("test",)))
        assert ish.filters_of().type == ("test",)
        assert ish.filters_of(type=["doc"]).type == ("doc",)
        assert ish.filters_of("type:code x", type=["doc"]).type == ("code",)

    def test_a_filter_word_alone_lists_what_it_allows(
        self, project: Path, offline
    ) -> None:
        with _ish(project) as ish:
            assert {c.language for c in ish.chunks("lang:markdown")} == {"markdown"}

    def test_scan_reads_the_tree_without_a_backend(self, project: Path) -> None:
        """A listing must not need an embedding model."""
        ish = _ish(project)
        names = {c.path.name for c in ish.scan()}
        assert names == {"app.py", "guide.md", "test_app.py"}
        assert ish._search is None

    def test_scan_applies_the_result_filter(self, project: Path) -> None:
        assert {c.path.name for c in _ish(project).scan(type=["doc"])} == {"guide.md"}

    def test_a_scan_of_one_folder_parses_no_other_file(
        self, project: Path, monkeypatch
    ) -> None:
        """A list of the chunks of one file parsed the whole tree first."""
        from ish.application.scan import Scan

        (project / "deep").mkdir()
        (project / "deep" / "one.md").write_text("# One\n\nText.\n")
        parsed: list[str] = []
        real = Scan.parse_file
        monkeypatch.setattr(
            Scan,
            "parse_file",
            lambda self, path: parsed.append(path.name) or real(self, path),
        )
        found = _ish(project).scan(under="deep/")
        assert [c.path.name for c in found] == ["one.md"]
        assert parsed == ["one.md"]


class TestListing:
    """A listing names each source, label, and type, with its chunks."""

    @pytest.fixture()
    def settings(self, project: Path) -> Settings:
        return Settings(
            no_cache=True,
            git=False,
            sources=(f"app:board,fw={project}",),
            path_labels=("guides=app/docs",),
            path_types=("manual=app/docs/*.md",),
            type_patterns=("bench:/bench/",),
        )

    def test_types_come_built_in_first_with_their_counts(
        self, project: Path, settings: Settings, offline
    ) -> None:
        with Ish(project, settings=settings) as ish:
            found = {e["name"]: e["chunks"] for e in ish.listing("types")}
        assert list(found) == ["code", "doc", "test", "config", "bench", "manual"]
        assert found["manual"] == 1
        assert found["doc"] == found["config"] == found["bench"] == 0

    def test_the_entries_are_the_listing_of_what_is_there(
        self, project: Path, settings: Settings, offline
    ) -> None:
        with Ish(project, settings=settings) as ish:
            before = ish.entries("types")
            assert not any(entry["chunks"] for entry in before)
            listed = ish.listing("types")
            assert ish.entries("types") == listed != before

    def test_labels_come_from_sources_and_globs(
        self, project: Path, settings: Settings, offline
    ) -> None:
        with Ish(project, settings=settings) as ish:
            found = ish.listing("labels")
        guides = {"name": "guides", "chunks": 1}
        assert [e["name"] for e in found] == ["board", "fw", "guides"]
        assert guides in found
        assert found[0]["chunks"] == found[1]["chunks"] == 3

    def test_a_source_gives_where_it_is_and_its_count(
        self, project: Path, settings: Settings, offline
    ) -> None:
        with Ish(project, settings=settings) as ish:
            [found] = ish.listing("sources")
        assert found == {
            "name": "app",
            "about": "",
            "server": "disk",
            "where": str(project),
            "revision": "",
            "labels": ["board", "fw"],
            "chunks": 3,
        }

    def test_a_source_on_a_server_gives_its_address_with_no_secret(
        self, project: Path, offline
    ) -> None:
        """The listing gave a model the token that a person wrote in the URL."""
        entry = "specs=https://secret@git.example.invalid/specs.git?secret=main"
        settings = Settings(no_cache=True, git=False, sources=(entry,))
        with Ish(project, settings=settings) as ish:
            [found] = ish.listing("sources")
        assert found["where"] == "https://git.example.invalid/specs.git"
        assert (found["server"], found["revision"]) == ("git", "main")

    def test_a_filter_narrows_the_count(
        self, project: Path, settings: Settings, offline
    ) -> None:
        with Ish(project, settings=settings) as ish:
            found = {e["name"]: e["chunks"] for e in ish.listing("labels", "type:code")}
        assert found == {"fw": 1, "board": 1}

    def test_a_filter_leaves_out_what_holds_nothing(
        self, project: Path, settings: Settings, offline
    ) -> None:
        """A filtered listing named every other label with a count of 0."""
        with Ish(project, settings=settings) as ish, ish.refresh_pending():
            whole = ish.listing("labels")
            narrowed = ish.listing("labels", type=["code"])
        assert {e["name"] for e in whole} == {"board", "fw", "guides"}
        assert all(e["chunks"] == 0 for e in whole)
        assert narrowed == []

    def test_a_listing_during_the_first_fill_refreshes_nothing(
        self, project: Path, settings: Settings, offline
    ) -> None:
        with Ish(project, settings=settings) as ish, ish.refresh_pending():
            found = ish.listing("types")
            assert ish._indexed is False
        assert sum(int(str(e["chunks"])) for e in found) == 0

    def test_another_kind_is_refused(self, project: Path) -> None:
        with pytest.raises(ValueError, match="Cannot list 'chunks'"):
            _ish(project).listing("chunks")


class TestHiddenTypes:
    """A hidden type stays out of a search, and a listing of types counts it."""

    @pytest.fixture()
    def ish(self, project: Path, offline):
        settings = Settings(no_cache=True, git=False, hidden_types=("doc",))
        with Ish(project, settings=settings) as ish:
            yield ish

    def test_a_search_leaves_it_out(self, ish: Ish) -> None:
        names = {m.chunk.path.name for m in ish.search("configure", 10)}
        assert "guide.md" not in names
        assert names

    def test_a_type_word_shows_it(self, ish: Ish) -> None:
        names = {m.chunk.path.name for m in ish.search("configure type:doc", 10)}
        assert names == {"guide.md"}

    def test_a_listing_of_chunks_leaves_it_out(self, ish: Ish) -> None:
        assert "guide.md" not in {c.path.name for c in ish.chunks()}

    def test_a_listing_of_types_counts_it(self, ish: Ish) -> None:
        found = {e["name"]: e["chunks"] for e in ish.listing("types")}
        assert found["doc"] == 1


class TestANameInAHiddenType:
    """A search for a name missed the one table that defines it, of a hidden type."""

    @pytest.fixture()
    def found(self, project: Path, offline):
        (project / "docs" / "pumps.adoc").write_text(
            '== Pumps\n\n[cols="1,2"]\n|===\n|PUMP_MAX |The top speed\n'
            "|VALVE_MIN |The least flow\n|===\n"
        )
        settings = Settings(no_cache=True, git=False, hidden_types=("doc",))

        with Ish(project, settings=settings) as ish:
            yield lambda query, **given: [
                match.chunk.path.name for match in ish.search(query, 10, **given)
            ]

    @pytest.mark.parametrize("query", ["PUMP_MAX", "what does PUMP_MAX limit"])
    def test_the_table_that_defines_the_name_is_found(self, found, query) -> None:
        assert "pumps.adoc" in found(query)

    def test_the_rest_of_the_hidden_type_stays_out(self, found) -> None:
        assert "guide.md" not in found("what does PUMP_MAX limit")

    @pytest.mark.parametrize("query", ["the top speed", "PUMP_MIN"])
    def test_a_query_with_no_name_of_a_row_shows_none(self, found, query) -> None:
        assert "pumps.adoc" not in found(query)

    def test_a_filter_of_the_call_holds_for_it(self, found) -> None:
        assert "pumps.adoc" not in found("PUMP_MAX", under="/src")
        assert "pumps.adoc" not in found("PUMP_MAX type:code")
        assert "pumps.adoc" in found("PUMP_MAX", under="/docs")


class TestStatus:
    def test_status_counts_what_is_indexed(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            ish.index()
            status = ish.status()
            assert status["path"] == project.resolve()
            assert status["chunks"] > 0
            assert status["files"] == 3
            assert set(status["languages"]) == {"python", "markdown"}
            assert set(status["types"]) == {"code", "doc", "test"}

    def test_status_counts_the_files_that_yielded_nothing(
        self, project: Path, offline
    ) -> None:
        """A file of attribute definitions looks indexed and holds nothing."""
        (project / "docs" / "attrs.adoc").write_text(":project: Widget\n")
        with _ish(project) as ish:
            ish.index()
            status = ish.status()
            assert status["files"] == 3
            assert status["empty_files"] == 1

    def test_status_lists_the_grepable_paths(self, project: Path, offline) -> None:
        settings = Settings(no_cache=True, git=False, grepable=("/gen/=tables",))
        with Ish(project, settings=settings) as ish:
            assert ish.status()["grepable"] == [{"path": "/gen/", "holds": "tables"}]

    def test_status_reads_and_does_not_build(self, project: Path, offline) -> None:
        """A status call that indexed first held the caller for the whole run."""
        with _ish(project) as ish:
            status = ish.status()
            assert status["chunks"] == 0
            assert ish._indexed is False

    def test_the_counts_add_up(self, project: Path, offline) -> None:
        """Every chunk falls into exactly one type."""
        with _ish(project) as ish:
            ish.index()
            status = ish.status()
            assert sum(status["types"].values()) == status["chunks"]
            assert sum(status["languages"].values()) == status["chunks"]


class TestCompleting:
    """Verify the session finishes a filter word, so every picker binds one function."""

    def test_a_key_is_finished(self, project: Path) -> None:
        assert _ish(project).complete("state machine ty") == "state machine type:"

    def test_a_subtree_of_the_session_path_is_offered(self, project: Path) -> None:
        assert _ish(project).candidates("under:/") == ["/docs/", "/src/", "/tests/"]

    def test_one_answer_offers_no_candidates(self, project: Path) -> None:
        assert _ish(project).candidates("type:d") == []

    def test_the_values_of_a_filter_key_are_every_name_that_it_takes(
        self, project: Path
    ) -> None:
        ish = _ish(project)
        assert ish.values("under:") == ["/docs/", "/src/", "/tests/"]
        assert {"code", "doc"} < set(ish.values("type:"))
        assert ish.values("typo:") == []

    def test_every_value_of_a_filter_is_named(self, project: Path) -> None:
        """A single value is one too, and ``candidates()`` leaves it out."""
        ish = _ish(project)
        assert ish.values("type:") == ["code", "config", "doc", "test"]
        assert ish.values("walrus") == []


class TestReadingWhatIsStored:
    """Verify a stored read never brings the index up to date.

    A picker lists and searches what the index held before its refresh
    runs, so the read must cost no scan and no embedding.
    """

    def test_a_listing_during_the_first_fill_is_empty(self, project: Path) -> None:
        ish = _ish(project)
        try:
            with ish.refresh_pending():
                assert ish.chunks() == []
            assert ish._indexed is False
        finally:
            ish.close()

    def test_a_search_during_the_first_fill_does_not_index(
        self, project: Path, offline
    ) -> None:
        ish = _ish(project)
        try:
            with ish.refresh_pending():
                assert ish.search("parse") == []
            assert ish._indexed is False
        finally:
            ish.close()

    def test_a_stored_read_sees_what_an_earlier_refresh_wrote(
        self, project: Path, offline
    ) -> None:
        ish = _ish(project)
        try:
            ish.index()
            held = ish.chunks()
            assert held == ish.chunks()
            assert ish.search("parse") == ish.search("parse")
        finally:
            ish.close()


class TestWarmUp:
    def test_warm_asks_the_backend_and_indexes_nothing(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.search import Search

        asked: list[str] = []
        monkeypatch.setattr(Search, "warm", lambda self: asked.append("warm"))
        ish = _ish(project)
        try:
            ish.warm()
            assert asked == ["warm"]
            assert ish._indexed is False
        finally:
            ish.close()


class TestAStoredIndex:
    """Verify that the daemon alone refreshes an index on the disk."""

    def test_a_refresh_asks_the_daemon(self, project: Path, offline) -> None:
        with Ish(project, settings=Settings(git=False)) as ish:
            held = ish.index()
        local = bootstrap.build_daemon()
        local.asked.clear()
        with Ish(project, settings=Settings(git=False)) as ish:
            assert ish.refresh() == held > 0
        assert local.asked == [[project]]

    def test_held_counts_without_refreshing(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            assert ish.held() == 0
            assert ish._indexed is False
            ish.index()
            assert ish.held() == ish.index()

    def test_git_is_asked_once(self, project: Path, offline, monkeypatch) -> None:
        """A process start per question would put git in front of every keystroke."""
        asked: list[Path] = []
        monkeypatch.setattr(
            bootstrap,
            "repository_identity",
            lambda root: asked.append(root) or (None, None),
        )
        with _ish(project) as ish:
            ish.index()
            ish.search("configure")
            ish.status()
            ish.scan()
        assert asked == [project.resolve()]


class TestAnIndexInMemoryBesideADaemon:
    """A session with no cache left its index to a daemon that cannot fill it.

    The index is in the memory of the session, and a daemon writes the
    stored index alone. The session held no chunk and found nothing.
    """

    @pytest.fixture()
    def kept(self, project: Path, offline) -> Path:
        """Return a tree whose stored index the daemon builds now."""
        tree, daemon = project.resolve(), daemon_of_the_test()
        daemon.runs()
        daemon.says[tree] = TreeState(tree, Phase.REFRESHING)
        return tree

    def test_only_a_stored_index_waits_for_it(self, kept: Path) -> None:
        said = Ish(kept, settings=Settings(git=False)).no_index()
        assert said == no_index(kept, building=True)
        with _ish(kept) as ish:
            assert ish.no_index() is None

    def test_a_question_reads_the_tree(self, kept: Path) -> None:
        with _ish(kept) as ish:
            assert ish.search("configure")
            assert ish.held() > 0

    def test_index_asks_no_daemon(self, kept: Path) -> None:
        with _ish(kept) as ish:
            assert ish.index() > 0
        assert daemon_of_the_test().asked == []

    def test_index_brings_it_up_to_date_and_stores_nothing(
        self, kept: Path, tmp_path: Path, monkeypatch
    ) -> None:
        """A stored index below the tree is no part of the index in memory."""
        data = tmp_path / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        below = kept / "below"
        below.mkdir()
        (below / "part.py").write_text("def part():\n    pass\n")
        with Ish(below, settings=Settings(git=False)) as stored:
            # The server of the parent reaches this tree, so build it directly.
            # An open index keeps its log files, which the listing below compares.
            with closing(
                bootstrap.build_search(stored.settings, below, create=True)
            ) as search:
                search.build_index(below)
        files = sorted(data.rglob("*"))
        daemon_of_the_test().asked.clear()
        with _ish(kept) as ish:
            held = ish.index()
            (kept / "late.py").write_text("def late():\n    pass\n")
            assert ish.index() == ish.held() == held + 1
        assert sorted(data.rglob("*")) == files
        assert daemon_of_the_test().asked == []


class TestAsk:
    """Ish.ask searches the way Ish.search does, then lets a model answer."""

    class Model:
        model_name = "fake-model"

        def __init__(self) -> None:
            self.sources: list = []

        def answer(self, question, sources, conversation=""):
            from ish.application.ports.language_model import Passage, Reply

            self.sources = list(sources)
            return Reply(passages=(Passage("Yes.", ("1",)),), covered=True)

        def step(
            self, question, sources, *_given, on_block=None, conversation="", **_rest
        ):
            # A model that asks for no further search answers at once.
            named = {"conversation": conversation}
            if on_block is not None:
                named["on_block"] = on_block
            return self.answer(question, sources, **named)

    def test_the_model_is_built_once_on_the_first_question(
        self, project: Path, offline, monkeypatch
    ) -> None:
        built: list[object] = []
        model = self.Model()

        def build(settings, **_):
            built.append(settings)
            return model

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        with _ish(project) as ish:
            assert built == []
            first = ish.ask("how to configure")
            ish.ask("again")
        assert len(built) == 1
        assert first.covered and first.model == "fake-model"
        assert first.parts[0].cites == (first.sources[0],)

    def test_a_model_that_is_set_later_answers(
        self, project: Path, offline, monkeypatch
    ) -> None:
        """The setup of the window sets a model while the session is open."""
        built: list[str] = []

        def build(settings, **_):
            built.append(settings.language_model)
            if not settings.language_model:
                raise LanguageModelError("No language model is set.")
            return self.Model()

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        # The backend has a default model for the rerank, which needs its command.
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        with _ish(project) as ish:
            with pytest.raises(LanguageModelError):
                ish.ask("how to configure")
            written = Settings(
                language_model="claude-cli", allowed_language_models=("claude-cli",)
            )
            ish.settings = setups.with_answers(ish.settings, written)
            assert ish.ask("how to configure").covered
        assert built == ["", "claude-cli"]

    def test_filters_narrow_what_the_model_reads(
        self, project: Path, offline, monkeypatch
    ) -> None:
        model = self.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        with _ish(project) as ish:
            ish.ask("configure", type=["doc"])
        assert model.sources
        assert all("guide.md" in s.title for s in model.sources)

    def test_a_filter_typed_into_the_question_applies(
        self, project: Path, offline, monkeypatch
    ) -> None:
        model = self.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        with _ish(project) as ish:
            ish.ask("lang:python configure")
        assert model.sources
        assert all(".py:" in s.title for s in model.sources)

    def test_at_most_ask_limit_chunks_are_read(
        self, project: Path, offline, monkeypatch
    ) -> None:

        for n in range(Settings().ask_chunks + 3):
            (project / "src" / f"m{n}.py").write_text(f"def f{n}():\n    pass\n")
        model = self.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        with _ish(project) as ish:
            ish.ask("function")
        assert len(model.sources) == Settings().ask_chunks

    def test_the_setting_says_how_many_chunks_are_read(
        self, project: Path, offline, monkeypatch
    ) -> None:
        for n in range(6):
            (project / "src" / f"m{n}.py").write_text(f"def f{n}():\n    pass\n")
        model = self.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        chosen = Settings(no_cache=True, git=False, ask_chunks=3)
        with Ish(project, settings=chosen) as ish:
            ish.ask("function")
        assert len(model.sources) == 3


class TestLink:
    def test_a_link_uses_the_base_and_this_tree(self, project: Path) -> None:
        from ish.domain.chunk import Chunk

        settings = Settings(
            no_cache=True, git=False, link_base="https://docs.example.com"
        )
        chunk = Chunk(
            project.resolve() / "docs" / "guide.md",
            "t",
            "document",
            "markdown",
            "Guide",
            1,
            3,
        )
        with Ish(project, settings=settings) as ish:
            assert ish.link(chunk) == "https://docs.example.com/docs/guide.md#L1-3"
            assert ish.link(chunk) == ish.link(chunk)

    def test_without_a_base_a_link_is_a_file_uri(self, project: Path) -> None:
        from ish.domain.chunk import Chunk

        chunk = Chunk(
            project.resolve() / "a.md", "t", "document", "markdown", None, 2, 4
        )
        with _ish(project) as ish:
            assert ish.link(chunk).startswith("file://")
            assert ish.link(chunk).endswith("/a.md#L2-4")


class TestAskWithRerank:
    def test_a_rerank_model_widens_the_search_and_picks_ten(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import Passage, Reply, Selection

        for n in range(Settings().ask_chunks + 5):
            (project / "src" / f"m{n}.py").write_text(f"def f{n}():\n    pass\n")
        shown: list[int] = []

        class Model:
            model_name = "m"

            def answer(self, question, sources, conversation=""):
                return Reply(passages=(Passage("ok", ("1",)),), covered=True)

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

            def select(self, question, candidates, limit):
                shown.append(len(candidates))
                return Selection(ids=tuple(c.id for c in candidates)[:limit])

        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Model())
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: Model())
        settings = Settings(no_cache=True, git=False, rerank_candidates=14)
        with Ish(project, settings=settings) as ish:
            answer = ish.ask("function")
        assert shown == [14]
        assert len(answer.sources) == Settings().ask_chunks


class TestAskTurns:
    def test_ask_turns_reach_the_use_case(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import Passage, Reply

        class Agent:
            model_name = "agent"
            turns_seen: list[int] = []

            def step(self, question, sources, searched, turns_left, conversation=""):
                self.turns_seen.append(turns_left)
                return Reply(passages=(Passage("ok", ("1",)),), covered=True)

        agent = Agent()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: agent)
        settings = Settings(no_cache=True, git=False, ask_turns=2)
        with Ish(project, settings=settings) as ish:
            assert ish.ask("configure").turns == 1
        assert agent.turns_seen == [2]

    def test_a_question_overrides_the_turns_of_the_settings(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import Passage, Reply

        class Agent:
            model_name = "agent"
            turns_seen: list[int] = []

            def step(self, question, sources, searched, turns_left, conversation=""):
                self.turns_seen.append(turns_left)
                return Reply(passages=(Passage("ok", ("1",)),), covered=True)

            def answer(self, question, sources, conversation=""):
                self.turns_seen.append(-1)
                return Reply(passages=(Passage("ok", ("1",)),), covered=True)

        agent = Agent()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: agent)
        settings = Settings(no_cache=True, git=False, ask_turns=2)
        with Ish(project, settings=settings) as ish:
            ish.ask("configure", turns=4)
            ish.ask("configure", turns=0)
        # Four turns left on the first question, and none asked for on the
        # second, which answers from the first search.
        assert agent.turns_seen == [4, -1]


class TestKindOf:
    def test_a_chunk_is_sorted_the_way_the_type_filter_sorts_it(
        self, project: Path
    ) -> None:
        from ish.domain.chunk import Chunk

        def chunk(rel: str, language: str) -> Chunk:
            return Chunk(project.resolve() / rel, "t", "k", language, None, 1, 2)

        with _ish(project) as ish:
            assert ish.kind_of(chunk("docs/guide.md", "markdown")) == "doc"
            assert ish.kind_of(chunk("tests/test_app.py", "python")) == "test"
            assert ish.kind_of(chunk("src/app.py", "python")) == "code"


class TestAskBrief:
    def test_brief_and_full_answers_use_their_own_models(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import Passage, Reply

        built: list[bool] = []

        class Model:
            def __init__(self, brief: bool) -> None:
                self.model_name = "brief" if brief else "full"

            def answer(self, question, sources, conversation=""):
                return Reply(passages=(Passage("ok", ("1",)),), covered=True)

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

        def build(settings, *, brief=False, **_):
            built.append(brief)
            return Model(brief)

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        with _ish(project) as ish:
            assert ish.ask("configure", brief=True).model == "brief"
            assert ish.ask("configure").model == "full"
            assert ish.ask("configure", brief=True).model == "brief"
        assert built == [True, False]


class TestSources:
    """Ish.sources searches the way Ish.search does, and reads each chunk."""

    def test_each_chunk_carries_its_text_in_rank_order(
        self, project: Path, offline
    ) -> None:
        with _ish(project) as ish:
            ranked = [chunk for chunk, _ in ish.search("configure")]
            found = ish.sources("configure")
        assert [entry.chunk for entry in found.chunks] == ranked
        texts = {entry.chunk.path.name: entry.text for entry in found.chunks}
        assert "def parse_config():" in texts["app.py"]
        assert "How to configure it." in texts["guide.md"]

    def test_no_language_model_is_built(
        self, project: Path, offline, monkeypatch
    ) -> None:
        def refuse(settings, **_):
            raise AssertionError("sources must not build a language model")

        monkeypatch.setattr(bootstrap, "build_language_model", refuse)
        monkeypatch.setattr(bootstrap, "build_reranker", refuse)
        with _ish(project) as ish:
            assert ish.sources("configure").chunks

    def test_the_limit_and_the_filters_narrow_the_chunks(
        self, project: Path, offline
    ) -> None:
        with _ish(project) as ish:
            assert len(ish.sources("configure", 1).chunks) == 1
            docs = ish.sources("configure", type=["doc"])
            typed = ish.sources("lang:python configure")
        assert [entry.chunk.path.name for entry in docs.chunks] == ["guide.md"]
        assert {entry.chunk.language for entry in typed.chunks} == {"python"}

    def test_a_term_takes_its_meaning_from_another_file_of_the_tree(
        self, project: Path, offline
    ) -> None:
        (project / "docs" / "terms.md").write_text(
            "# Terms\n\n| AGC | Automatic Gain Control |\n"
        )
        (project / "src" / "gain.py").write_text(
            'def gain():\n    """Run the AGC loop."""\n'
        )
        with _ish(project) as ish:
            ish.index()
            ish.warm_reader()
            found = ish.sources("gain loop", lang=["python"])
        assert [(t.short, t.meaning, t.chunk.path.name) for t in found.terms] == [
            ("AGC", "Automatic Gain Control", "terms.md")
        ]


class TestWarmReader:
    """A server parses its files before the first question, once.

    An AsciiDoc file with large includes takes seconds to parse, and an
    answer parsed every file it read again. On a 4-vCPU server reading
    the chunks of one answer took 8 to 20 s.
    """

    class Model:
        model_name = "fake-model"

        def answer(self, question, sources, conversation=""):
            from ish.application.ports.language_model import Passage, Reply

            return Reply(passages=(Passage("Yes.", ("1",)),), covered=True)

        def step(
            self, question, sources, *_given, on_block=None, conversation="", **_rest
        ):
            # A model that asks for no further search answers at once.
            named = {"conversation": conversation}
            if on_block is not None:
                named["on_block"] = on_block
            return self.answer(question, sources, **named)

    @pytest.fixture()
    def parses(self, monkeypatch) -> list[str]:
        """Count each file a parser reads, from the moment it is asked."""
        seen: list[str] = []
        real = bootstrap.build_parsers

        def counting(settings, files=None, **options):
            parsers = real(settings, files, **options)
            for parser in parsers:
                parse = parser.parse

                def counted(path, source, parse=parse):
                    seen.append(path.name)
                    return parse(path, source)

                parser.parse = counted
            return parsers

        monkeypatch.setattr(bootstrap, "build_parsers", counting)
        return seen

    def test_every_file_is_parsed_once_and_an_answer_parses_none(
        self, project: Path, offline, parses, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            bootstrap, "build_language_model", lambda s, **_: self.Model()
        )
        with _ish(project) as ish:
            ish.index()
            parses.clear()
            assert ish.warm_reader() == 3
            assert sorted(parses) == ["app.py", "guide.md", "test_app.py"]
            parses.clear()
            ish.ask("how to configure")
            ish.ask("parse the config")
            assert parses == []

    def test_ask_files_bounds_the_files_parsed(
        self, project: Path, offline, parses
    ) -> None:
        settings = Settings(no_cache=True, git=False, ask_files=2)
        with Ish(project, settings=settings) as ish:
            ish.index()
            assert len(ish.warm_reader_plan()) == 2

    def test_the_plan_reads_what_is_stored(self, project: Path, offline) -> None:
        with _ish(project) as ish:
            assert ish.warm_reader_plan() == []

    def test_a_question_goes_before_the_warm_up(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A question waited for minutes behind the reads of a warm-up."""
        from ish.domain.chunk import Chunk

        calls: list[tuple[str, str]] = []

        class Reader:
            def __call__(self, chunk: Chunk) -> str:
                calls.append(("question", chunk.symbol))
                return chunk.symbol

            def idle(self, chunk: Chunk) -> str:
                calls.append(("warm-up", chunk.symbol))
                return chunk.symbol

        monkeypatch.setattr(
            bootstrap,
            "build_reader",
            lambda *_given: Reader(),
        )
        plan = [Chunk(tmp_path / "a.md", "", "section", "markdown", "a", 1, 1)]
        asked = Chunk(tmp_path / "b.md", "", "section", "markdown", "b", 1, 1)
        with Ish(tmp_path, settings=Settings(no_cache=True, git=False)) as ish:
            assert ish.warm_reader(plan) == 1
            assert ish.text_of(asked) == "b"
        assert calls == [("warm-up", "a"), ("question", "b")]


class TestStored:
    """Say whether a stored index reaches a tree, and open none to say it."""

    def _settings(self, cache: Path) -> Settings:
        return Settings(git=False, cache_dir=str(cache))

    def test_a_tree_with_no_index_has_none_and_gets_no_file(
        self, project: Path, tmp_path_factory
    ) -> None:
        cache = tmp_path_factory.mktemp("idx")
        assert Ish(project, settings=self._settings(cache)).stored() is False
        assert list(cache.iterdir()) == []

    def test_the_index_of_the_tree(
        self, project: Path, tmp_path_factory, offline
    ) -> None:
        cache = tmp_path_factory.mktemp("idx")
        with Ish(project, settings=self._settings(cache)) as ish:
            ish.index()
        assert Ish(project, settings=self._settings(cache)).stored() is True

    def test_an_index_below_the_tree(
        self, project: Path, tmp_path_factory, offline
    ) -> None:
        cache = tmp_path_factory.mktemp("idx")
        with Ish(project / "src", settings=self._settings(cache)) as ish:
            ish.index()
        assert Ish(project, settings=self._settings(cache)).stored() is True

    def test_an_index_above_the_tree(
        self, project: Path, tmp_path_factory, offline
    ) -> None:
        cache = tmp_path_factory.mktemp("idx")
        with Ish(project, settings=self._settings(cache)) as ish:
            ish.index()
        assert Ish(project / "docs", settings=self._settings(cache)).stored() is True

    def test_an_index_in_memory_is_never_stored(self, project: Path) -> None:
        assert _ish(project).stored() is False


class TestAChatReading:
    """A chat tells an answer which queries to run, and what to read."""

    def _model(self, monkeypatch) -> "TestAsk.Model":
        model = TestAsk.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        return model

    def test_the_queries_run_in_place_of_the_question(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.chat import Reading

        model = self._model(monkeypatch)
        ran: list[str] = []
        with _ish(project) as ish:
            search = ish.search
            monkeypatch.setattr(
                ish,
                "search",
                lambda text, *a, **k: ran.append(text) or search(text, *a, **k),
            )
            ish.ask(
                "the history and the question", reading=Reading(("parse", "configure"))
            )
        assert ran == ["parse", "configure"]
        assert model.sources

    def test_only_reads_those_chunks_and_searches_nothing(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.chat import Reading

        model = self._model(monkeypatch)
        with _ish(project) as ish:
            guide = next(c for c in ish.scan() if c.language == "markdown")

            def refuse(*_a, **_k):
                raise AssertionError("an answer of /more searched")

            monkeypatch.setattr(ish, "search", refuse)
            answer = ish.ask("why", reading=Reading(only=(guide,)))
        assert len(model.sources) == 1
        assert answer.sources == (guide,)

    def test_prepare_builds_the_model_before_any_question(
        self, project: Path, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import LanguageModelError

        with pytest.raises(LanguageModelError, match="language_model"):
            _ish(project).prepare()
        model = self._model(monkeypatch)
        ish = _ish(project)
        ish.prepare(brief=True)
        assert ish._models[True] is model


class TestQueryFor:
    """A chat asks the session for the search query of a follow-up."""

    class Writer:
        def __init__(self, name: str) -> None:
            self.model_name = name
            self.asked: list[tuple[str, str]] = []

        def query(self, question, history):
            from ish.application.ports.language_model import Query

            self.asked.append((question, history))
            return Query(f"{self.model_name}: {question}", input_tokens=9)

        def title(self, turn):
            from ish.application.ports.language_model import Title

            self.asked.append(("title", turn))
            return Title(f"{self.model_name} title", input_tokens=9)

    def test_the_rerank_model_writes_it(self, project: Path, monkeypatch) -> None:
        answer, rerank = self.Writer("answer"), self.Writer("rerank")
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: answer)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: rerank)
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            assert ish.query_for("and it?", "Q: a") == "rerank: and it?"
        assert (rerank.asked, answer.asked) == ([("and it?", "Q: a")], [])

    def test_the_answer_model_writes_it_with_no_rerank_model(
        self, project: Path, monkeypatch
    ) -> None:
        answer = self.Writer("answer")
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: answer)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            assert ish.query_for("and it?", "Q: a") == "answer: and it?"


class TestTheTitleOfAChat:
    """The rerank model alone writes the title of a chat, in one call."""

    @staticmethod
    def _turn():
        from ish.application.answer import Answer
        from ish.application.chat import Turn

        return Turn("why?", Answer(parts=(), covered=False, sources=()), "why?", True)

    def test_the_rerank_model_writes_it(self, project: Path, monkeypatch) -> None:
        answer, rerank = TestQueryFor.Writer("answer"), TestQueryFor.Writer("rerank")
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: answer)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: rerank)
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            ish.prepare(brief=True)
            assert ish.title(self._turn()) == "rerank title"
            # A brief chat builds no full answer model for its title.
            assert list(ish._models) == [True]
        assert answer.asked == []
        assert rerank.asked == [("title", "Q: why?\nA: The sources do not cover it.")]

    def test_the_title_has_a_rerank_model_of_its_own(
        self, project: Path, monkeypatch
    ) -> None:
        """The thread of a title shared the rerank instance that claude-cli changes."""
        built: list[TestQueryFor.Writer] = []

        def build(settings):
            built.append(TestQueryFor.Writer(f"rerank{len(built)}"))
            return built[-1]

        answer = TestQueryFor.Writer("answer")
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: answer)
        monkeypatch.setattr(bootstrap, "build_reranker", build)
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            ish.prepare()
            assert ish.title(self._turn()) == "rerank1 title"
            assert ish.title(self._turn()) == "rerank1 title"
        assert [w.model_name for w in built] == ["rerank0", "rerank1"]
        assert built[0].asked == []

    def test_no_rerank_model_writes_none(self, project: Path, monkeypatch) -> None:
        answer = TestQueryFor.Writer("answer")
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: answer)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            assert ish.title(self._turn()) == ""
        assert answer.asked == []


class TestAChatChoosesAModel:
    """/model answers with a model that the settings already name, and no other."""

    @staticmethod
    def _models(monkeypatch, rerank: str | None = "haiku") -> list[tuple[str, bool]]:
        built: list[tuple[str, bool]] = []

        def build(settings, *, brief=False, tree=None):
            model = TestAsk.Model()
            model.model_name = settings.answer_model or "sonnet"
            built.append((model.model_name, brief))
            return model

        reranker = None
        if rerank is not None:
            reranker = TestAsk.Model()
            reranker.model_name = rerank
        monkeypatch.setattr(bootstrap, "build_language_model", build)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: reranker)
        return built

    def test_the_choices_are_the_answer_and_the_rerank_model(
        self, project: Path, monkeypatch
    ) -> None:
        self._models(monkeypatch)
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            assert ish.models() == ("sonnet", "haiku")

    def test_one_model_is_one_choice(self, project: Path, monkeypatch) -> None:
        self._models(monkeypatch, rerank="sonnet")
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            assert ish.models() == ("sonnet",)
        self._models(monkeypatch, rerank=None)
        with Ish(project, settings=Settings(no_cache=True, git=False)) as ish:
            assert ish.models() == ("sonnet",)

    def test_a_chosen_model_writes_the_answer_and_is_built_once(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.chat import Reading
        from ish.application.ports.language_model import Selection

        class Chooser:
            model_name = "haiku"

            def select(self, question, candidates, limit):
                return Selection(ids=("1",))

        built = self._models(monkeypatch)
        monkeypatch.setattr(bootstrap, "build_reranker", lambda s: Chooser())
        with _ish(project) as ish:
            reading = Reading(("configure",), model="haiku")
            first = ish.ask("how to configure", reading=reading, brief=True)
            ish.ask("again", reading=reading, brief=True)
            default = ish.ask(
                "how to configure", reading=Reading(("configure",), model="sonnet")
            )
        assert (first.model, default.model) == ("haiku", "sonnet")
        assert built == [("sonnet", True), ("haiku", True), ("sonnet", False)]

    def test_a_model_the_settings_do_not_name_is_never_built(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.chat import Reading
        from ish.application.ports.language_model import LanguageModelError

        built = self._models(monkeypatch, rerank=None)
        with _ish(project) as ish:
            with pytest.raises(LanguageModelError, match="opus is no model"):
                ish.ask("why", reading=Reading(("why",), model="opus"))
        assert built == [("sonnet", False)]


class TestEachQuestionIsAConversation:
    """A question asked again gets a fresh answer, not the session of the first."""

    def test_two_questions_name_two_conversations(
        self, project: Path, offline, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import Passage, Reply

        named: list[str] = []

        class Model:
            model_name = "fake-model"

            def answer(self, question, sources, conversation=""):
                named.append(conversation)
                return Reply(passages=(Passage("Yes.", ("1",)),), covered=True)

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Model())
        with _ish(project) as ish:
            ish.ask("function")
            ish.ask("function")
        assert len(named) == 2 and all(named) and named[0] != named[1]


class TestTextOf:
    """Verify the session gives the text of a chunk as the index parsed it."""

    def test_the_text_comes_from_the_reader_answers_share(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.domain.chunk import Chunk

        asked: list[Chunk] = []

        def reader(chunk: Chunk) -> str:
            asked.append(chunk)
            return "slide one"

        monkeypatch.setattr(bootstrap, "build_reader", lambda *_given: reader)
        slide = Chunk(tmp_path / "deck.pptx", "", "slide", "pptx", "s", 1, 1)
        with Ish(tmp_path, settings=Settings(no_cache=True, git=False)) as session:
            assert session.text_of(slide) == "slide one"
            assert session.text_of(slide) == "slide one"
        assert asked == [slide, slide]


class TestFiles:
    """Verify the session reads its files through one object, with each tree in it."""

    def test_the_files_are_built_once_from_the_trees_option(self, tmp_path) -> None:
        settings = of_the_user(
            Settings(
                sources=("specs=svn://svn.example.invalid/hw",),
                cache_dir=str(tmp_path / "ix"),
            )
        )
        ish = Ish(tmp_path, settings=settings)
        files = ish.files
        assert ish.files is files
        assert files.roots == ((tmp_path / "ix").resolve() / "trees" / "specs",)
        assert files.url_of(files.roots[0]) == "svn://svn.example.invalid/hw"


class TestFoldersOfTrees:
    """Verify a folder of tree names narrows a search, as a directory does."""

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch):
        from tests.unit.interfaces.tree_world import make_folders

        return make_folders(tmp_path, monkeypatch)

    @staticmethod
    def found(ish: Ish, **filters) -> set[str]:
        return {c.path.name for c, _score in ish.search("watchdog", **filters)}

    def test_a_search_of_the_disk_reads_every_tree(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert {"fw.py", "hwe_spec.md", "sys_spec.md"} <= self.found(ish)

    def test_a_search_of_a_folder_reads_its_trees_alone(self, world) -> None:
        folder = bootstrap.locate(world.settings, Path("hwe"))
        assert folder == world.base / "hwe"
        with Ish(folder, settings=world.settings) as ish:
            assert self.found(ish) == {"fw.py", "hwe_spec.md"}
            indexes = ish.status()["indexes"]
        assert indexes == [world.base / "hwe/fw", world.base / "hwe/specs"]

    def test_a_search_of_a_folder_asks_git_nothing(self, world, monkeypatch):
        def refused(root):
            raise AssertionError(f"git asked about {root}")

        monkeypatch.setattr(bootstrap, "repository_identity", refused)
        with Ish(world.base / "hwe", settings=world.settings) as ish:
            assert ish.identity == (None, None)
            assert ish.refresh() == ish.held()

    def test_a_scan_of_a_folder_reads_the_indexes(self, world) -> None:
        with Ish(world.base / "sys", settings=world.settings) as ish:
            assert {c.path.name for c in ish.scan()} == {"sys_spec.md"}

    @pytest.mark.parametrize(
        ("under", "names"),
        [
            ("^/hwe/", {"fw.py", "hwe_spec.md"}),
            ("^/hwe/fw/", {"fw.py"}),
            ("^/hwe/specs/,/sys/specs/", {"hwe_spec.md", "sys_spec.md"}),
            ("hwe/specs,sys/specs/**", {"hwe_spec.md", "sys_spec.md"}),
            # A directory names the top of the path, not a step inside it.
            ("/specs/", set()),
        ],
    )
    def test_under_matches_the_path_a_person_sees(self, world, under, names):
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, under=under) == names

    def test_under_never_matches_the_root_on_this_machine(self, world) -> None:
        hidden = world.base.as_posix()
        with Ish(world.project, settings=world.settings) as ish:
            assert not self.found(ish, under=hidden)
            assert {c.path.name for c in ish.chunks(under=hidden)} == set()

    def test_a_path_shows_the_folder(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            spec = next(c for c in ish.chunks() if c.path.name == "sys_spec.md")
            assert ish.files.name_of(spec.path) == "sys/specs/sys_spec.md"


class TestLabels:
    """Verify `label` narrows a search to the sources with those labels."""

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch):
        from tests.unit.interfaces.tree_world import make_folders

        world = make_folders(tmp_path, monkeypatch, place=True)
        labels = {
            "hwe/fw": "hwe,code",
            "hwe/specs": "hwe,specs",
            "sys/specs": "sys,specs",
            "hwe/local": "hwe,disk",
        }
        # Label the sources only after they are indexed. A label is read at
        # query time, so a search needs no new index for it.
        entries = tuple(
            entry.replace("=", f":{labels[entry.split('=')[0]]}=", 1)
            for entry in world.settings.sources
        )
        inner = f"inner:nested={world.place / 'src'}"
        world.settings = of_the_user(Settings(git=False, sources=(*entries, inner)))
        return world

    @staticmethod
    def found(ish: Ish, *label: str) -> set[str]:
        hits = ish.search("watchdog", limit=100, label=label)
        return {c.path.name for c, _score in hits}

    def test_one_label(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, "specs") == {"hwe_spec.md", "sys_spec.md"}

    def test_a_comma_takes_either_label(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, "code,sys") == {"fw.py", "sys_spec.md"}

    def test_two_labels_take_a_source_with_both(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, "hwe", "specs") == {"hwe_spec.md"}

    def test_a_label_takes_a_directory_on_the_disk(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, "disk") == {"local.py", "top.py"}

    def test_the_labels_of_nested_sources_stack(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, "nested", "disk") == {"local.py"}
            local = world.place / "src" / "local.py"
            assert ish.files.name_of(local) == "inner/local.py"

    def test_a_directory_with_no_entry_has_no_label(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert "one.py" in self.found(ish)
            labels = "hwe,sys,specs,code,disk,nested"
            assert "one.py" not in self.found(ish, labels)

    def test_a_label_in_the_query_narrows(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            hits = ish.search("label:sys watchdog", limit=100)
            assert {c.path.name for c, _score in hits} == {"sys_spec.md"}

    @pytest.mark.parametrize(
        ("label", "gone"),
        [
            (("-specs",), {"hwe_spec.md", "sys_spec.md"}),
            (("-specs,-code",), {"hwe_spec.md", "sys_spec.md", "fw.py"}),
            (("-specs", "-code"), {"hwe_spec.md", "sys_spec.md", "fw.py"}),
            (("-nested",), {"local.py"}),
            (("-",), set()),
        ],
    )
    def test_a_label_left_out(self, world, label, gone: set[str]) -> None:
        """A file with no label passes, such as one of the tree itself."""
        with Ish(world.project, settings=world.settings) as ish:
            whole = self.found(ish)
            assert "one.py" in whole
            assert whole - self.found(ish, *label) == gone

    def test_a_label_kept_and_one_left_out(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, "hwe,-specs") == {"fw.py", "local.py", "top.py"}
            hits = ish.search("label:hwe,-specs label:-disk watchdog", limit=100)
            assert {c.path.name for c, _score in hits} == {"fw.py"}

    def test_a_label_of_the_settings_is_left_out(self, world) -> None:
        settings = replace(world.settings, label=("-specs",))
        with Ish(world.project, settings=settings) as ish:
            assert "one.py" in self.found(ish)
            assert not {"hwe_spec.md", "sys_spec.md"} & self.found(ish)
            assert self.found(ish, "sys") == set()

    def test_each_listing_leaves_the_label_out(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            found = {e["name"] for e in ish.listing("labels", label=["-specs"])}
            assert found == {"hwe", "code", "disk", "nested"}
            sources = {e["name"] for e in ish.listing("sources", "label:-specs")}
            assert sources == {"hwe/fw", "hwe/local", "inner"}
            chunks = ish.chunks(label=["-specs"])
            assert "sys_spec.md" not in {c.path.name for c in chunks}


class TestAFilterOfACallReadsInsideTheTree:
    """A filter of a call read the whole tree of an index above the tree.

    A search of a tree that the index of a tree above it holds reads that
    index, narrowed to the tree. A call with ``lang``, ``under``,
    ``type``, or ``label``, or a session with ``hidden_types``, took the
    narrowing away, and gave the chunks of the whole tree above.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path, monkeypatch, offline) -> Path:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        parent = tmp_path / "parent"
        (parent / "proj" / "a").mkdir(parents=True)
        (parent / "proj" / "a" / "one.py").write_text("def watchdog():\n    pass\n")
        (parent / "private").mkdir()
        (parent / "private" / "secret.md").write_text("# Secret\n\nThe watchdog.\n")
        bootstrap.refresh_indexes(Settings(git=False), parent, create=True)
        return (parent / "proj").resolve()

    @pytest.mark.parametrize(
        "filters",
        [
            {},
            {"lang": ["markdown"]},
            {"under": "a"},
            {"type": ["doc"]},
            {"label": ["notes"]},
        ],
    )
    def test_a_filter_reads_the_tree_alone(self, tree, filters) -> None:
        settings = Settings(git=False, path_labels=("notes=**",))
        with Ish(tree, settings=settings) as session:
            found = session.search("watchdog", limit=20, **filters)
            listed = session.chunks(**filters)
        paths = {c.path for c, _ in found} | {c.path for c in listed}
        assert all(tree in path.parents for path in paths)

    def test_hidden_types_read_the_tree_alone(self, tree) -> None:
        settings = Settings(git=False, hidden_types=("test",))
        with Ish(tree, settings=settings) as session:
            found = session.search("watchdog", limit=20)
            status = session.status()
        assert [c.path for c, _ in found] == [tree / "a" / "one.py"]
        assert (status["chunks"], status["files"], status["empty_files"]) == (1, 1, 0)


class TestASourceIndexedAfterTheFirstSearch:
    """Verify a session reads an index another process made after it opened.

    A server that answered before a new source had an index searched
    without it until a restart.
    """

    NEW = "swe/new"

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch):
        from ish.adapters import file_source
        from tests.unit.application.fake_source import FakeSource
        from tests.unit.interfaces.tree_world import make_folders

        world = make_folders(tmp_path, monkeypatch)
        known = file_source.FILE_SOURCES["svn"]
        new = FakeSource({"swe_spec.md": b"# Watchdog\n\nThe swe watchdog.\n"})
        url = f"https://svn.example.invalid/{self.NEW}"
        monkeypatch.setitem(
            file_source.FILE_SOURCES,
            "svn",
            lambda u, rev: new if u == url else known(u, rev),
        )
        entries = (*world.settings.sources, f"{self.NEW}=svn+{url}=7")
        world.settings = of_the_user(Settings(git=False, sources=entries))
        return world

    @staticmethod
    def found(ish: Ish) -> set[str]:
        return {c.path.name for c, _score in ish.search("watchdog", limit=100)}

    def test_a_new_index_joins_the_next_search(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert "swe_spec.md" not in self.found(ish)
            bootstrap.refresh_indexes(world.settings, world.project, create=True)
            assert "swe_spec.md" in self.found(ish)
            assert world.base / self.NEW in ish.status()["indexes"]

    def test_a_search_in_flight_keeps_its_indexes_open(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            before = ish._use_case
            bootstrap.refresh_indexes(world.settings, world.project, create=True)
            assert ish._use_case is not before
            # Another thread may still search with the one it started on.
            assert before.held() > 0
        with pytest.raises(Exception):  # noqa: B017, PT011 - any closed store
            before.held()

    def test_no_new_index_keeps_the_search(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            before = ish._use_case
            assert ish._use_case is before


class TestPlaces:
    """Verify a directory with a name reads as a source of the folder it names."""

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch):
        from tests.unit.interfaces.tree_world import make_folders

        return make_folders(tmp_path, monkeypatch, place=True)

    @staticmethod
    def found(ish: Ish, **filters) -> set[str]:
        hits = ish.search("watchdog", limit=100, **filters)
        return {c.path.name for c, _score in hits}

    def test_a_search_of_any_tree_reads_the_place(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert {"local.py", "one.py", "fw.py"} <= self.found(ish)
            assert world.place in ish.status()["indexes"]

    def test_a_folder_holds_the_place_and_the_trees_on_a_server(self, world):
        folder = bootstrap.locate(world.settings, Path("hwe/"))
        assert folder is not None
        with Ish(folder, settings=world.settings) as ish:
            assert self.found(ish) == {"fw.py", "hwe_spec.md", "local.py", "top.py"}

    def test_under_matches_the_name_of_the_place(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert self.found(ish, under="^/hwe/local/src/") == {"local.py"}
            assert self.found(ish, under="^/hwe/") == {
                "fw.py",
                "hwe_spec.md",
                "local.py",
                "top.py",
            }

    def test_a_name_in_the_place_is_its_directory(self, world) -> None:
        located = bootstrap.locate(world.settings, Path("hwe/local/src"))
        assert located == world.place / "src"

    def test_a_search_of_a_part_of_the_place_stays_in_that_part(self, world):
        """The place holds the path asked about, so it does not join whole."""
        with Ish(world.place / "src", settings=world.settings) as ish:
            found = self.found(ish)
        assert "local.py" in found
        assert "top.py" not in found
        assert "fw.py" in found

    def test_a_file_of_the_place_shows_its_name(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            chunk = next(c for c in ish.chunks() if c.path.name == "local.py")
            assert ish.files.name_of(chunk.path) == "hwe/local/src/local.py"
            assert chunk.path == world.place / "src" / "local.py"

    def test_a_refresh_visits_the_place_after_the_tree(self, world) -> None:
        refreshed = bootstrap.refresh_indexes(
            world.settings, world.project, create=True
        )
        assert refreshed[:2] == [world.project.resolve(), world.place]
        assert set(refreshed[2:]) == {
            world.base / n for n in ("hwe/fw", "hwe/specs", "sys/specs")
        }

    def test_a_refresh_of_a_folder_visits_its_sources_alone(self, world) -> None:
        refreshed = bootstrap.refresh_indexes(
            world.settings, world.base / "hwe", create=True
        )
        assert sorted(refreshed) == sorted(
            [world.base / "hwe/fw", world.base / "hwe/specs", world.place]
        )

    def test_a_place_that_is_gone_is_left_out_with_a_warning(
        self, world, caplog
    ) -> None:
        import shutil

        assert world.place is not None
        shutil.rmtree(world.place)
        with caplog.at_level("WARNING"):
            refreshed = bootstrap.refresh_indexes(
                world.settings, world.project, create=True
            )
        assert world.place not in refreshed
        assert f"Cannot refresh {world.place}: it is not a directory." in caplog.text

    def test_a_folder_with_nothing_stored_warns_and_finds_nothing(
        self, world, caplog
    ) -> None:

        settings = replace(
            world.settings,
            sources=(
                *world.settings.sources,
                "swe/new=svn+https://svn.example.invalid/hwe/fw=7",
            ),
        )
        of_the_user(settings)
        with (
            caplog.at_level("WARNING"),
            Ish(world.base / "swe", settings=settings) as ish,
        ):
            assert self.found(ish) == set()
        assert "has no index yet. Run ish --refresh" in caplog.text


class TestATreeOnAServer:
    """Verify a session reads a tree on a server as it reads the disk."""

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch):
        from tests.unit.interfaces.tree_world import make_world

        return make_world(tmp_path, monkeypatch)

    def test_a_session_in_the_tree_asks_no_server(self, world) -> None:
        listed = world.source.listed
        with Ish(world.root / "docs", settings=world.settings) as ish:
            assert ish.refresh() == ish.held()
            found = {c.path.name for c, _score in ish.search("watchdog")}
        assert world.source.listed == listed
        assert found == {"spec.py", "guide.md"}
        with Ish(world.root / "docs", settings=world.settings) as ish:
            ish.index()
        assert world.source.listed == listed + 1

    def test_a_scan_of_the_tree_reads_the_index_and_asks_no_server(self, world) -> None:
        listed = world.source.listed
        with Ish(world.root, settings=world.settings) as ish:
            found = {c.path.name for c in ish.scan()}
            python = {c.path.name for c in ish.scan(lang=["python"])}
        assert world.source.listed == listed
        assert found == {"spec.py", "guide.md"}
        assert python == {"spec.py"}

    def test_a_warm_up_asks_for_the_indexed_versions_in_one_list(self, world):
        """A server took seconds for each file a warm-up asked for alone."""
        world.source.prepared.clear()
        world.source.stamps.clear()
        with Ish(world.project, settings=world.settings) as ish:
            assert ish.warm_reader() >= 2
        (names,) = world.source.prepared
        assert sorted(names) == ["docs/guide.md", "docs/spec.py"]
        (stamps,) = world.source.stamps
        assert set(stamps) == {"docs/guide.md", "docs/spec.py"}

    def test_a_session_in_the_tree_asks_git_nothing(self, world, monkeypatch):
        def refused(root):
            raise AssertionError(f"git asked about {root}")

        monkeypatch.setattr(bootstrap, "repository_identity", refused)
        with Ish(world.root / "docs", settings=world.settings) as ish:
            assert ish.identity == (None, None)

    @pytest.mark.parametrize(
        ("inside", "ref"),
        [
            (False, "specs/docs/spec.py:1"),
            (True, "docs/spec.py:1"),
        ],
    )
    def test_a_citation_of_the_tree_reads_its_lines(self, world, inside, ref) -> None:
        path = world.root if inside else world.project
        with Ish(path, settings=world.settings) as ish:
            found = ish.cited_lines(ref)
        assert found is not None
        assert found[1] == "def watchdog():\n"
        assert found[0].path == world.root / "docs" / "spec.py"

    @pytest.mark.parametrize("federate", [True, False])
    def test_the_status_names_the_trees_the_search_reads(self, world, federate):
        """A status that names a tree the search leaves out reads as more."""

        settings = replace(world.settings, federate=federate)
        with Ish(world.project, settings=settings) as ish:
            indexes = ish.status()["indexes"]
            assert isinstance(indexes, list)
            named = world.root in indexes
            found = {c.path.name for c, _score in ish.search("watchdog")}
        assert named == federate
        assert ("spec.py" in found) == federate

    def test_a_citation_of_no_tree_reads_nothing(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            assert ish.cited_lines("other/docs/spec.py:1") is None

    def test_a_commit_before_the_refresh_leaves_the_text_as_indexed(
        self, world, caplog
    ) -> None:
        """The text read for a chunk is the text the chunk was made from.

        A server that lost that version gives the newest, with a warning.
        """
        from tests.unit.interfaces.tree_world import WATCHDOG

        world.source.put("docs/spec.py", b"# a new first line\n" + WATCHDOG)
        with Ish(world.project, settings=world.settings) as ish:
            spec = next(c for c in ish.chunks() if c.path.name == "spec.py")
            assert ish.text_of(spec) == WATCHDOG.decode()
            cited = ish.cited_lines("specs/docs/spec.py:1")
            assert cited is not None
            assert cited[1] == "def watchdog():\n"
        world.source.forget()
        with Ish(world.project, settings=world.settings) as ish:
            cited = ish.cited_lines("specs/docs/spec.py:1")
        assert cited is not None
        assert cited[1] == "# a new first line\n"
        assert "as the index holds it" in caplog.text

    def test_a_file_that_waits_to_be_read_again_reads_the_newest(
        self, world, caplog
    ) -> None:
        """A file stored under STALE holds no version. Asking for one wastes a read."""
        import sqlite3

        from tests.unit.interfaces.tree_world import WATCHDOG

        with Ish(world.project, settings=world.settings) as ish:
            ish.index()
        world.source.put("docs/spec.py", b"# a new first line\n" + WATCHDOG)
        for index in bootstrap.index_dir(world.settings).glob("*.db"):
            with sqlite3.connect(index) as db:
                db.execute(
                    "UPDATE files SET mtime_ns = -1, size = -1 WHERE path LIKE ?",
                    ("%/docs/spec.py",),
                )
        world.source.reads.clear()
        with Ish(world.project, settings=world.settings) as ish:
            cited = ish.cited_lines("specs/docs/spec.py:1")
        assert cited is not None
        assert cited[1] == "# a new first line\n"
        assert world.source.reads == ["docs/spec.py"]
        assert "as the index holds it" not in caplog.text

    def test_the_status_names_the_index_of_the_tree(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            ish.index()
            assert world.root in ish.status()["indexes"]
        with Ish(world.root, settings=world.settings) as ish:
            assert ish.status()["indexes"] == [world.root]

    def test_a_chunk_of_the_tree_links_to_its_page(self, world) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            spec = next(
                c for c, _ in ish.search("watchdog") if c.path.name == "spec.py"
            )
            assert ish.link(spec) == (
                "https://svn.example.invalid/hw/trunk/docs/spec.py?p=7"
            )


class TestAReadBuildsNoIndex:
    """A reading method writes no file for a tree with no index.

    Every method opened the store of the tree, and opening a store made
    its file: ``ish doctor`` left an empty index of 68 KB behind it.
    """

    @pytest.fixture()
    def ish(self, project: Path, tmp_path_factory, offline):
        cache = tmp_path_factory.mktemp("idx")
        made = Ish(project, settings=Settings(git=False, cache_dir=str(cache)))
        made.cache = cache  # type: ignore[attr-defined]
        yield made
        made.close()

    @staticmethod
    def files(cache: Path) -> list[str]:
        return sorted(str(p.relative_to(cache)) for p in cache.rglob("*"))

    @pytest.mark.parametrize(
        "read",
        [
            lambda ish: ish.status(),
            lambda ish: ish.held(),
            lambda ish: ish.chunks(),
            lambda ish: ish.chunks(),
            lambda ish: ish.listing("types"),
            lambda ish: ish.listing("sources"),
            lambda ish: ish.search("configure"),
            lambda ish: ish.search("configure"),
            lambda ish: ish.complete("type:d"),
            lambda ish: ish.candidates("type:d"),
            lambda ish: ish.warm(),
            lambda ish: ish.refresh(),
            lambda ish: ish.stored(),
            lambda ish: ish.no_index(),
            lambda ish: ish.warm_reader_plan(),
        ],
    )
    def test_the_index_directory_is_unchanged(self, ish: Ish, read) -> None:
        before = self.files(ish.cache)
        read(ish)
        assert self.files(ish.cache) == before

    def test_a_search_finds_nothing(self, ish: Ish) -> None:
        assert ish.search("configure") == []

    def test_the_shared_text_names_the_command(self, ish: Ish, project) -> None:
        from ish.application.freshness import no_index

        assert ish.no_index() == no_index(project.resolve())

    def test_index_builds_it(self, ish: Ish) -> None:
        assert ish.index() > 0
        assert list(ish.cache.glob("*.db"))
        assert ish.no_index() is None

    def test_index_after_a_read_builds_it(self, ish: Ish) -> None:
        assert ish.search("configure") == []
        assert ish.index() > 0
        assert ish.search("configure")

    def test_index_in_this_process_builds_it(self, ish: Ish) -> None:
        assert ish.index(here=True) > 0
        assert ish.no_index() is None

    def test_a_refresh_brings_a_stored_index_up_to_date(self, ish: Ish) -> None:
        ish.index()
        assert ish.refresh() > 0

    def test_a_run_in_memory_always_has_an_index(self, project: Path) -> None:
        assert _ish(project).no_index() is None

    def test_a_source_beside_the_tree_is_not_its_index(
        self, ish: Ish, monkeypatch
    ) -> None:
        """A place beside the tree made every tree read as indexed."""
        monkeypatch.setattr(
            stored, "sources_beside", lambda *args, **kw: {Path("/s"): Path("/s.db")}
        )
        assert ish.no_index() is not None
        assert ish.reads_beside() is True

    def test_no_source_is_read_beside_a_tree_alone(self, ish: Ish) -> None:
        assert ish.reads_beside() is False

    def test_a_run_in_memory_reads_nothing_beside(self, project: Path) -> None:
        assert _ish(project).reads_beside() is False

    @pytest.mark.parametrize("phase", [Phase.WAITING, Phase.REFRESHING])
    def test_a_tree_that_the_daemon_builds_says_so(
        self, ish: Ish, phase: Phase
    ) -> None:
        """The text asked for a second build while the daemon ran the first."""
        daemon = daemon_of_the_test()
        daemon.runs()
        # The index of a path of the watch list holds each folder in it.
        for tree in (ish.path, ish.path.parent):
            daemon.says = {tree: TreeState(tree, phase)}
            assert ish.no_index() == no_index(ish.path, building=True)
        assert "The ish daemon builds it now." in (ish.no_index() or "")
        assert daemon.asked == []

    def test_a_tree_on_a_server_names_the_command_that_asks_the_server(self) -> None:
        """Only a refresh reads such a tree, so ``ish index`` cannot take it."""
        of_the_user(Settings(sources=("specs=svn://svn.example.invalid/hw",)))
        (root,) = bootstrap.source_roots(load_settings(projects=False))
        root.mkdir(parents=True, exist_ok=True)
        with Ish(root) as ish:
            said = ish.no_index() or ""
        assert said == no_index(root, on_a_server=True)
        assert f"ish --refresh {root}" in said

    def test_a_tree_that_the_daemon_does_not_build_says_what_to_run(
        self, ish: Ish, monkeypatch
    ) -> None:
        """The text said that the daemon builds it, and no program did."""
        daemon = daemon_of_the_test()
        assert ish.no_index() == no_index(ish.path)
        assert not daemon.starts
        daemon.runs()
        above, beside = ish.path.parent, ish.path.with_name("beside")
        failed = Problem(ProblemKind.CRASH)
        for state in (
            TreeState(beside, Phase.REFRESHING),
            TreeState(ish.path / "src", Phase.REFRESHING),
            TreeState(ish.path, problem=failed),
            # An index above that is there does not hold this folder.
            TreeState(above, Phase.REFRESHING, checked=1.0),
        ):
            daemon.says = {state.tree: state}
            assert ish.no_index() == no_index(ish.path)
        # The daemon builds the index of the checkout above, and not of this one.
        daemon.says = {above: TreeState(above, Phase.REFRESHING)}
        git = ish.path / ".git"
        monkeypatch.setattr(bootstrap, "repository_identity", lambda root: (git, root))
        assert ish.no_index() == no_index(ish.path)

    def test_a_daemon_that_starts_is_asked_at_once(self, ish: Ish) -> None:
        """Only one that gives no answer gets a rest."""
        assert ish.no_index() == no_index(ish.path)
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says = {ish.path: TreeState(ish.path, Phase.REFRESHING)}
        assert ish.no_index() == no_index(ish.path, building=True)

    def test_a_daemon_that_no_program_can_call_is_not_asked(
        self, ish: Ish, monkeypatch
    ) -> None:
        """Each search waited 5 s for a socket that never comes."""
        record = DaemonRecord("a", 42, "1", "/venv", Path("/d"), 5.5, "person")
        found = [replace(record, obstacle="long"), record]
        monkeypatch.setattr(bootstrap, "read_daemon", lambda: found[0])
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says = {ish.path: TreeState(ish.path, Phase.REFRESHING)}
        assert ish.no_index() == no_index(ish.path)
        # The daemon tries again, and writes a record with no obstacle.
        found.pop(0)
        assert ish.no_index() == no_index(ish.path, building=True)

    def test_a_record_that_nobody_can_read_ends_no_search(
        self, ish: Ish, monkeypatch
    ) -> None:
        def read() -> DaemonRecord:
            raise Unreachable("denied", Path("/d/daemon.json"))

        monkeypatch.setattr(bootstrap, "read_daemon", read)
        assert ish.no_index() == no_index(ish.path)
        daemon = daemon_of_the_test()
        daemon.runs()
        daemon.says = {ish.path: TreeState(ish.path, Phase.REFRESHING)}
        assert ish.no_index() == no_index(ish.path, building=True)

    def test_a_daemon_that_does_not_answer_is_not_asked_again_at_once(
        self, ish: Ish, monkeypatch
    ) -> None:
        """A window asks each second, and each call waited for its timeout."""
        calls: list[int] = []
        now = [1000.0]
        monkeypatch.setattr(api.time, "time", lambda: now[0])

        def build(*_given, **_more):
            calls.append(1)
            daemon = LocalDaemon()
            daemon.absent = NoDaemon(Absence.SILENT)
            return daemon

        monkeypatch.setattr(bootstrap, "build_daemon", build)
        assert ish.no_index() == ish.no_index() == no_index(ish.path)
        assert len(calls) == 1
        now[0] += HEARD_SECONDS
        assert ish.no_index() == no_index(ish.path)
        assert len(calls) == 2


class TestATreeBesideAnIndexedPlace:
    """The session reports the tree itself, apart from an indexed place beside it.

    status() and held() counted the chunk of the place as the index of
    the tree, so index_status and doctor said the tree was indexed.
    """

    @pytest.fixture()
    def world(self, tmp_path: Path, offline):
        place = tmp_path / "place"
        place.mkdir()
        (place / "p.py").write_text("def penguin():\n    return 1\n")
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "w.py").write_text("def walrus():\n    return 1\n")
        cache = tmp_path / "idx"
        settings = of_the_user(
            Settings(git=False, cache_dir=str(cache), sources=(f"pl={place}",))
        )
        with Ish(place, settings=settings) as indexed:
            assert indexed.index() == 1
        session = Ish(tree, settings=settings)
        yield session
        session.close()

    def test_status_counts_nothing_for_the_tree(self, world: Ish) -> None:
        from ish.application.freshness import no_index

        status = world.status()
        assert status["chunks"] == 0
        assert status["files"] == 0
        assert status["empty_files"] == 0
        assert status["languages"] == {}
        assert status["missing"] == no_index(world.path)
        assert status["beside"] == {"chunks": 1, "files": 1}

    def test_held_counts_nothing_for_the_tree(self, world: Ish) -> None:
        assert world.held() == 0

    def test_the_reach_is_partial(self, world: Ish) -> None:
        reach = world.reach()
        assert reach.partial is True
        assert reach.empty is False

    def test_a_search_still_reads_the_place(self, world: Ish) -> None:
        assert [chunk.symbol for chunk, _ in world.search("penguin")] == ["penguin"]

    def test_an_indexed_tree_has_a_full_reach(self, world: Ish) -> None:
        world.index()
        reach = world.reach()
        assert reach.missing is None
        assert reach.partial is reach.empty is False
        status = world.status()
        assert status["missing"] is None
        assert status["beside"] == {}

    def test_a_tree_alone_reaches_nothing(self, project: Path, tmp_path) -> None:
        settings = Settings(git=False, cache_dir=str(tmp_path / "idx"))
        with Ish(project, settings=settings) as ish:
            assert ish.reach().empty is True
            assert ish.status()["beside"] == {}


class TestTheWholeFileAServerGives:
    """``read_file`` gave files that no result names, through ``whole_file``.

    A file with no chunk, a document as text, and a link out of the tree
    each reached a client.
    """

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        from tests.unit.adapters.parser.ooxml_files import docx, para

        tree = tmp_path / "tree"
        (tree / "docs").mkdir(parents=True)
        (tree / "docs" / "boot.md").write_text("# Boot\n\nThe chip starts.\n")
        # Module-level code alone: the index reads it and finds no chunk.
        (tree / "consts.py").write_text("TOKEN = 'ZERO_CHUNK_SECRET'\n")
        (tree / "spec.docx").write_bytes(docx(para("The watchdog resets the chip.")))
        (tmp_path / "out.md").write_text("# Out\n\nOUTSIDE_SECRET\n")
        (tree / "outside.md").symlink_to(tmp_path / "out.md")
        (tree / "inside.md").symlink_to(tree / "docs" / "boot.md")
        return tree

    @pytest.fixture()
    def ish(self, tree: Path, offline) -> Iterator[Ish]:
        # With git off, the index follows a link, out of the tree too.
        with Ish(tree, settings=Settings(no_cache=True, git=False)) as made:
            made.index()
            yield made

    def test_a_text_file_comes_whole(self, ish: Ish) -> None:
        whole = ish.whole_file("docs/boot.md")
        assert whole.text == "# Boot\n\nThe chip starts.\n"

    def test_a_file_with_no_chunk_is_refused(self, ish: Ish, tree: Path) -> None:
        assert tree / "consts.py" in ish._use_case.indexed_paths()
        assert tree / "consts.py" not in ish._use_case.chunk_paths()
        whole = ish.whole_file("consts.py")
        assert (whole.text, whole.reason) == (
            None,
            "The index holds no file consts.py.",
        )

    def test_a_document_is_refused(self, ish: Ish, tree: Path) -> None:
        assert tree / "spec.docx" in ish._use_case.chunk_paths()
        whole = ish.whole_file("spec.docx")
        assert (whole.text, whole.reason) == (
            None,
            "spec.docx is a document that is not text.",
        )

    def test_a_link_out_of_the_tree_is_refused(self, ish: Ish, tree: Path) -> None:
        assert tree / "outside.md" in ish._use_case.chunk_paths()
        whole = ish.whole_file("outside.md")
        assert whole.text is None
        assert whole.reason == "The index holds no file outside.md."

    def test_a_link_to_a_file_of_the_tree_comes_whole(self, ish: Ish) -> None:
        assert ish.whole_file("inside.md").text == "# Boot\n\nThe chip starts.\n"


class TestTheWholeFileOfAChunk:
    """The window shows the whole file of a result, as Open would open it."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        from tests.unit.adapters.parser.ooxml_files import docx, para

        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "boot.md").write_text("# Boot\n\nThe chip starts.\n")
        (tree / "spec.docx").write_bytes(docx(para("The watchdog resets the chip.")))
        return tree

    @pytest.fixture()
    def ish(self, tree: Path, offline) -> Iterator[Ish]:
        with Ish(tree, settings=Settings(no_cache=True)) as made:
            yield made

    def test_a_text_file_comes_whole(self, ish: Ish, tree: Path) -> None:
        found = ish.whole(
            Chunk(tree / "boot.md", "", "section", "markdown", "Boot", 3, 3)
        )
        assert found.text == "# Boot\n\nThe chip starts.\n"
        assert not found.document

    def test_a_document_gives_no_text_and_says_so(self, ish: Ish, tree: Path) -> None:
        found = ish.whole(
            Chunk(tree / "spec.docx", "", "section", "docx", "Spec", 1, 1)
        )
        assert found.text is None
        assert found.document
        assert found.reason == "spec.docx is a document that is not text."

    def test_a_file_that_is_gone_gives_the_reason(self, ish: Ish, tree: Path) -> None:
        found = ish.whole(Chunk(tree / "gone.md", "", "section", "markdown", "x", 1, 1))
        assert found.text is None
        assert not found.document
        assert found.reason.startswith("Cannot read gone.md")


class TestOpening:
    """Verify where a source opens: its file here, or a copy of a server's text."""

    @pytest.fixture()
    def world(self, tmp_path: Path, monkeypatch):
        from tests.unit.interfaces.tree_world import make_world

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        return make_world(tmp_path, monkeypatch)

    @staticmethod
    def guide(ish: Ish):
        return next(c for c in ish.chunks() if c.path.name == "guide.md")

    def test_a_chunk_of_a_tree_on_a_server_opens_a_copy_of_its_text(
        self, world, tmp_path: Path
    ) -> None:
        with Ish(world.project, settings=world.settings) as ish:
            found = ish.opening(self.guide(ish))
        assert found.file is not None
        assert found.file.parent == tmp_path / "run" / "ish" / "open"
        assert "The watchdog resets the chip." in found.file.read_text()

    def test_a_chunk_of_a_tree_on_a_server_opens_the_text_a_window_read(
        self, world, tmp_path: Path
    ) -> None:
        """Open read the source from the server again, on the loop of the window.

        A window gives the text it read again for a kept chat. The
        session read the text once more and ignored it, so the text that
        opened was not the text that the window showed.
        """
        with Ish(world.project, settings=world.settings) as ish:
            chunk = self.guide(ish)
            del world.source.files["docs/guide.md"]
            world.source.history.clear()
            found = ish.opening(chunk, "the lines the window read")
        assert found.file is not None
        assert found.file.read_text() == "the lines the window read"

    def test_a_chunk_whose_text_cannot_be_read_opens_nothing(
        self, world, tmp_path: Path
    ) -> None:
        from ish.interfaces.copies import NO_TEXT

        with Ish(world.project, settings=world.settings) as ish:
            chunk = self.guide(ish)
            del world.source.files["docs/guide.md"]
            world.source.history.clear()
            found = ish.opening(chunk)
        assert found.file is None
        # The reason the whole file did not open follows.
        assert found.missing.startswith(f"{NO_TEXT} Cannot read specs/docs/guide.md: ")
        copies = tmp_path / "run" / "ish" / "open"
        assert not copies.exists() or not any(
            "no text came" in p.read_text() for p in copies.iterdir()
        )

    BOOT = b"# Boot\n\nThe chip starts.\n\n## Watchdog\n\nThe watchdog resets it.\n"

    def _watchdog(self, world) -> Ish:
        """Put a file of two sections in the tree, and index it again."""
        world.source.put("docs/boot.md", self.BOOT)
        bootstrap.refresh_indexes(world.settings, world.project, create=True)
        return Ish(world.project, settings=world.settings)

    @staticmethod
    def watchdog(ish: Ish):
        return next(
            c for c in ish.chunks() if c.path.name == "boot.md" and c.start_line > 1
        )

    def test_a_chunk_of_a_git_or_svn_tree_opens_its_whole_file_at_its_line(
        self, world, tmp_path: Path
    ) -> None:
        """A source of a tree on a server opened as a copy of its chunk alone."""
        with self._watchdog(world) as ish:
            chunk = self.watchdog(ish)
            found = ish.opening(chunk)
        assert found.file is not None
        assert found.file.read_bytes() == self.BOOT
        assert (found.line, found.note) == (chunk.start_line, "")
        assert chunk.start_line == 5
        assert found.file.suffix == ".md"
        assert "-5-" not in found.file.name

    def test_a_kept_source_of_a_git_or_svn_tree_opens_its_whole_file(
        self, world
    ) -> None:
        from ish.domain.chunk import Chunk
        from ish.interfaces.conversation import kept_opening, read_kept

        with self._watchdog(world) as ish:
            held = self.watchdog(ish)
            # A kept chat names a path and lines alone.
            kept = Chunk(held.path, "", "", "", None, held.start_line, held.end_line)
            found = kept_opening(ish, read_kept(ish, kept, since=0.0))
        assert found.file is not None
        assert found.file.read_bytes() == self.BOOT
        assert found.line == 5

    def test_a_file_over_the_limit_opens_its_chunk_and_says_so(
        self, world, monkeypatch
    ) -> None:
        from ish.application import preview

        with self._watchdog(world) as ish:
            chunk = self.watchdog(ish)
            monkeypatch.setattr(preview, "MAX_WHOLE_BYTES", 10)
            found = ish.opening(chunk)
        assert found.file is not None
        assert found.file.read_text() == "## Watchdog\n\nThe watchdog resets it.\n"
        assert found.line == 1
        assert found.note == (
            "Only lines 5-7 of boot.md open. specs/docs/boot.md holds "
            f"{len(self.BOOT)} bytes, more than the 10 that open whole."
        )

    def test_a_tree_here_with_a_base_url_opens_its_file(
        self, project: Path, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.domain.chunk import Chunk

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        settings = Settings(
            no_cache=True, git=False, link_base="https://docs.example.com"
        )
        path = project.resolve() / "docs" / "guide.md"
        chunk = Chunk(path, "", "section", "markdown", "Guide", 2, 4)
        with Ish(project, settings=settings) as ish:
            assert ish.link(chunk).startswith("https://")
            found = ish.opening(chunk)
        assert (found.file, found.line) == (path, 2)
        assert not (tmp_path / "run" / "ish" / "open").exists()

    def test_open_of_the_line_chat_starts_the_editor_on_the_copy(
        self, world, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.interfaces.cli.chat import converse

        monkeypatch.setenv("EDITOR", "vi")
        monkeypatch.delenv("VISUAL", raising=False)
        import subprocess

        ran: list = []
        real = subprocess.run

        def run(argv, **named):
            # Record the editor alone, and let any other program run.
            if argv[0] != "vi":
                return real(argv, **named)
            ran.append(argv)

        monkeypatch.setattr(subprocess, "run", run)
        typed = ["why", "/open 1"]

        def read_line(prompt: str) -> str:
            if not typed:
                raise EOFError
            return typed.pop(0)

        with Ish(world.project, settings=world.settings) as ish:
            guide = self.guide(ish)
            answer = Answer(
                parts=(AnswerPart("It resets the chip.", (guide,)),),
                covered=True,
                sources=(guide,),
            )
            monkeypatch.setattr(ish, "prepare", lambda brief=False: None)
            monkeypatch.setattr(ish, "ask", lambda question, **named: answer)
            monkeypatch.setattr(ish, "chat_store", lambda: None)
            converse(ish, brief=True, report=lambda t, s: None, read_line=read_line)
        ((editor, line, copy),) = ran
        assert editor == "vi"
        assert Path(copy).parent == tmp_path / "run" / "ish" / "open"
        assert "The watchdog resets the chip." in Path(copy).read_text()


class TestTheSessionMarksTheRefresh:
    """A question during a refresh on a thread reads what is stored.

    ``ish chat`` waited minutes for a refresh before it showed the chat.
    A question asked while the refresh runs must neither wait for it nor
    run a second refresh beside it.
    """

    def test_a_question_fills_nothing_once_a_refresh_is_marked(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        ish = _ish(tmp_path)
        refreshed: list[int] = []
        monkeypatch.setattr(Ish, "refresh", lambda self, *a: refreshed.append(1))
        with ish.refresh_pending():
            assert ish.refreshing
            ish._fill()
        assert not ish.refreshing
        # The caller refreshes the session on a thread of its own, also
        # after this refresh.
        ish._fill()
        assert refreshed == []

    def test_an_unmarked_session_in_memory_fills_on_the_first_question(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        ish = _ish(tmp_path)
        refreshed: list[int] = []
        monkeypatch.setattr(Ish, "refresh", lambda self, *a: refreshed.append(1))
        ish._fill()
        assert refreshed == [1]

    def test_the_reach_says_that_a_refresh_runs(self, tmp_path: Path) -> None:
        from ish.application.freshness import REFRESHING

        ish = _ish(tmp_path)
        assert ish.reach().note is None
        with ish.refresh_pending():
            reach = ish.reach()
            assert reach.stale
            assert reach.note == REFRESHING
            assert reach.missing is None
        assert ish.reach() == api.Reach()

    def test_a_tree_with_no_index_names_that_first(self) -> None:
        assert api.Reach("no index", stale=True, failed="x").note == "no index"

    def test_an_index_that_no_read_opens_comes_before_the_refresh(self) -> None:
        from ish.application.freshness import REFRESHING, not_refreshed

        assert api.Reach(unread="left").note == "left"
        assert api.Reach(unread="left", stale=True).note == f"left {REFRESHING}"
        failed = api.Reach(unread="left", failed="disk full.")
        assert failed.note == f"left {not_refreshed('disk full')}"
        # The refresh failed for that very index, so one text says it.
        assert api.Reach(unread="left", failed="left").note == "left"
        assert api.Reach("no index", True, unread="left").gaps == "no index left"
        assert api.Reach(stale=True, failed="x").gaps is None
        # An index that this ish must not write is no failed refresh.
        kept = api.Reach(unread="newer", left="leave it")
        assert kept.note == kept.notice == "newer leave it"
        assert kept.gaps == "newer"
        assert api.Reach(left="leave it", stale=True).note == REFRESHING


class TestAQuestionAfterAFailedRefresh:
    """A question after a failed refresh does not refresh in line.

    The mark ended with the failure, and the next question refreshed the
    tree on its way, which took minutes again.
    """

    def test_a_question_after_a_failed_refresh_does_not_refresh_in_line(
        self, project: Path, monkeypatch
    ) -> None:
        from ish.application.freshness import not_refreshed

        class Down:
            model_name = "fake"

            def embed_documents(self, texts):
                raise RuntimeError("embedder down")

            def embed_query(self, text):
                return [1.0, 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Down())
        ish = _ish(project)
        with pytest.raises(RuntimeError), ish.refresh_pending():
            ish.refresh()
        reach = ish.reach()
        assert reach.failed == "embedder down"
        assert reach.note == not_refreshed("embedder down")
        refreshed: list[int] = []
        monkeypatch.setattr(Ish, "refresh", lambda self, *a: refreshed.append(1))
        ish.search("configure", 3)
        assert refreshed == []

    def test_an_index_tries_again_and_clears_the_failure(
        self, project: Path, offline
    ) -> None:
        ish = _ish(project)
        with pytest.raises(ValueError), ish.refresh_pending():
            raise ValueError
        # An error with no text is named by its type.
        assert ish.reach().failed == "ValueError"
        ish.index()
        assert ish.reach().failed is None
        assert ish.reach().note is None


class TestTheOrderOfASearch:
    """A stored index holds no text, so a search reads its best candidates."""

    @pytest.fixture()
    def stored_tree(self, project: Path, monkeypatch) -> Path:
        class Same:
            model_name = "same"

            def embed_documents(self, texts):
                return [[1.0, 1.0] for _ in texts]

            def embed_query(self, text):
                return [1.0, 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Same())
        (project / "src" / "b.py").write_text("def save():\n    retry = 1\n")
        bootstrap.refresh_indexes(Settings(git=False), project, create=True)
        return project

    def test_the_text_and_the_type_of_a_chunk_decide(self, stored_tree: Path) -> None:
        with closing(Ish(stored_tree, settings=Settings(git=False))) as ish:
            found = [m.chunk.path.name for m in ish.search("when to retry", 10)]
        assert found[0] == "b.py"
        assert found[-1] == "test_app.py"

    def test_vectors_alone_keep_the_order_of_the_index(self, stored_tree: Path) -> None:
        with closing(Ish(stored_tree, settings=Settings(git=False))) as ish:
            every = [m.chunk for m in ish.search("when to retry", 10, hybrid=False)]
            assert [c.path.name for c in every][0] != "b.py"

    def test_code_stands_above_what_a_rule_of_the_tree_calls_a_test(
        self, project: Path, monkeypatch
    ) -> None:
        (project / "src" / "odd.py").write_text("def one():\n    retry = 1\n")
        (project / "src" / "zz.py").write_text("def two():\n    pass\n")

        class Near:
            model_name = "near"

            def embed_documents(self, texts):
                return [[1.0, 0.0 if "one" in text else 0.2] for text in texts]

            def embed_query(self, text):
                return [1.0, 0.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Near())
        options = Settings(git=False, type_patterns=("test:/odd",))
        bootstrap.refresh_indexes(options, project, create=True)
        with closing(Ish(project, settings=options)) as ish:
            found = [m.chunk.path.name for m in ish.search("a thing to do", 10)]
        assert found.index("zz.py") < found.index("odd.py")

    def test_the_bytes_of_a_document_are_never_read(
        self, project: Path, monkeypatch
    ) -> None:
        from tests.unit.adapters.parser.ooxml_files import docx, para

        class Same:
            model_name = "same"

            def embed_documents(self, texts):
                return [[1.0, 1.0] for _ in texts]

            def embed_query(self, text):
                return [1.0, 1.0]

        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Same())
        (project / "spec.docx").write_bytes(docx(para("The timer resets the board.")))
        bootstrap.refresh_indexes(Settings(git=False), project, create=True)
        with closing(Ish(project, settings=Settings(git=False))) as ish:
            read: list[str] = []
            real = ish.files.read_bytes

            def reads(path, most=None):
                read.append(path.name)
                return real(path, most)

            monkeypatch.setattr(ish.files, "read_bytes", reads)
            found = [m.chunk.path.name for m in ish.search("when to retry", 10)]
        assert "spec.docx" in found
        assert "app.py" in read
        assert "spec.docx" not in read


class TestAWebPage:
    """A result of a wiki opened as a copy of the text that ish read."""

    @staticmethod
    def chunk(ish: Ish, name: str = "Flash the board (12345).md"):
        return next(c for c in ish.chunks() if c.path.name == name)

    def test_the_page_opens_and_nothing_reads_the_text(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from ish.interfaces.copies import Opening
        from tests.unit.interfaces.tree_world import PAGE, make_wiki

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        world = make_wiki(tmp_path, monkeypatch)
        with Ish(world.project, settings=world.settings) as ish:
            chunk = self.chunk(ish)
            world.source.reads.clear()
            assert ish.link(chunk) == ish.page_of(chunk) == PAGE
            assert ish.opening(chunk) == Opening(address=PAGE)
            assert world.source.reads == []
            # The preview and the source view show the text that ish read.
            assert "Hold the boot button." in ish.preview(chunk)
            assert "Kick it." in str(ish.whole(chunk).text)

    def test_a_file_with_no_page_opens_a_copy(self, tmp_path, monkeypatch) -> None:
        from tests.unit.interfaces.tree_world import make_wiki

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        world = make_wiki(tmp_path, monkeypatch)
        with Ish(world.project, settings=world.settings) as ish:
            chunk = self.chunk(ish, "guide.md")
            assert ish.page_of(chunk) == ""
            assert ish.opening(chunk).file is not None

    def test_a_source_that_says_nothing_opens_a_copy(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A git host shows a page of each file too, and no result opens there."""
        from tests.unit.interfaces.tree_world import make_world

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        world = make_world(tmp_path, monkeypatch, link="https://web.example.com/{path}")
        with Ish(world.project, settings=world.settings) as ish:
            chunk = self.chunk(ish, "guide.md")
            assert ish.link(chunk) == "https://web.example.com/docs/guide.md"
            assert ish.page_of(chunk) == ""
            assert ish.opening(chunk).file is not None

    def test_a_source_with_no_address_is_not_asked(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The question can import a package, and with no address it is needless."""
        from tests.unit.interfaces.tree_world import WikiSource, make_wiki

        world = make_wiki(tmp_path, monkeypatch, link="")
        asked: list[str] = []

        def answer(_source: WikiSource) -> bool:
            asked.append("web_original")
            return True

        monkeypatch.setattr(WikiSource, "web_original", property(answer))
        settings = replace(world.settings, link_base="https://docs.example.com")
        with Ish(world.project, settings=settings) as ish:
            assert ish.page_of(self.chunk(ish)).startswith("https://wiki.example.com/")
            assert asked == ["web_original"]
        monkeypatch.setattr(bootstrap, "page_template", lambda *_given: "")
        with Ish(world.project, settings=settings) as ish:
            assert ish.page_of(self.chunk(ish)) == ""
            assert asked == ["web_original"]

    def test_a_whole_file_brings_its_page(self, tmp_path: Path, monkeypatch) -> None:
        from tests.unit.interfaces.tree_world import PAGE, PAGE_FILE, make_wiki

        world = make_wiki(tmp_path, monkeypatch)
        with Ish(world.project, settings=world.settings) as ish:
            assert ish.whole_file(f"specs/{PAGE_FILE}").page == PAGE
            assert ish.whole_file("specs/docs/guide.md").page == ""

    def test_a_kept_source_opens_its_page(self, tmp_path: Path, monkeypatch) -> None:
        from ish.interfaces.conversation import kept_opening, read_kept
        from ish.interfaces.copies import Opening
        from tests.unit.interfaces.tree_world import PAGE, make_wiki

        world = make_wiki(tmp_path, monkeypatch)
        with Ish(world.project, settings=world.settings) as ish:
            held = self.chunk(ish)
            # A kept chat names a path and lines alone.
            kept = Chunk(held.path, "", "", "", None, held.start_line, held.end_line)
            found = kept_opening(ish, read_kept(ish, kept, since=0.0))
        assert found == Opening(address=PAGE)

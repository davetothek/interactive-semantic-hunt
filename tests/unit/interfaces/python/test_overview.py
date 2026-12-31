"""Test what both sessions say of a whole tree: what they count, and what they read."""

import json
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.application.answer import Answer
from ish.application.chat import Chat
from ish.application.filters import Filters
from ish.application.ports.chunk_source import (
    MAX_SOURCES,
    MAX_UNDER_CHARS,
    ChunkSourceError,
    ChunkText,
    Sources,
    SourceTooOld,
)
from ish.application.ports.language_model import Passage, Reply
from ish.domain.chunk import Chunk
from ish.interfaces.python import api
from ish.interfaces.python.api import Ish
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.application.fake_source import FakeSource

QUESTION = "What does this tree do?"


@pytest.fixture(autouse=True)
def unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer with no check of the claims, which has tests of its own."""
    monkeypatch.setattr(api, "checks", lambda *args, **named: {})


class Model:
    """Say one sentence of each source, and record what it read."""

    model_name = "writer"

    def __init__(self) -> None:
        self.questions: list[str] = []
        self.titles: list[list[str]] = []
        self.texts: list[list[str]] = []

    def answer(self, question, sources, conversation=""):
        self.questions.append(question)
        self.titles.append([source.title for source in sources])
        self.texts.append([source.text for source in sources])
        said = [Passage(f"About {source.id}.", (source.id,)) for source in sources]
        return Reply(tuple(said), covered=True)

    def step(self, question, sources, *_given, conversation="", **_rest):
        return self.answer(question, sources)


@pytest.fixture()
def model(monkeypatch: pytest.MonkeyPatch) -> Model:
    made = Model()
    monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: made)
    monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
    return made


def rows(answer: Answer) -> list[tuple[str, ...]]:
    """Return the cells of each row of the table that ish wrote."""
    assert answer.own is not None
    return [row.cells for row in answer.own.rows]


class _Embedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


@pytest.fixture()
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())


def write(root: Path, files: Mapping[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


REPOSITORY = {
    "README.md": "# The board\n\nThe tools of the board.\n",
    "src/a.py": "def one():\n    pass\n\n\ndef two():\n    pass\n",
    "src/deep/b.py": "def three():\n    pass\n",
    "docs/README.md": "# Docs\n\nThe manual.\n",
    "docs/guide/start.md": "# Start\n\nPress the button.\n",
    "tests/test_a.py": "def test_one():\n    pass\n",
}


@pytest.fixture()
def repository(tmp_path: Path, offline: None) -> Path:
    return write(tmp_path / "board", REPOSITORY)


def in_memory(**changes: Any) -> Settings:
    return Settings(no_cache=True, git=False, **changes)


class TestATreeWithNoSource:
    def test_its_folders_are_the_parts(self, repository: Path, model: Model) -> None:
        settings = in_memory(about="The tools of the team.")
        with Ish(repository, settings=settings) as ish:
            answer = ish.ask(QUESTION)
            counted = len(ish.chunks(under="src"))
        assert rows(answer) == [
            ("`src/`", str(counted)),
            ("`docs/`", "2"),
            ("`tests/`", "1"),
            ("other files", "1"),
        ]
        assert counted == 3
        assert answer.own is not None
        assert [part.text for part in answer.own.parts] == ["The tools of the team."]

    def test_the_model_reads_the_page_of_the_tree_and_of_a_folder(
        self, repository: Path, model: Model
    ) -> None:
        with Ish(repository, settings=in_memory()) as ish:
            answer = ish.ask(QUESTION)
        root = repository.resolve()
        assert [chunk.path for chunk in answer.sources] == [
            root / "README.md",
            root / "docs/README.md",
        ]
        assert "The tools of the board." in model.texts[0][0]
        assert [title.split(": ")[0] for title in model.titles[0]] == [
            "doc, front page of the whole tree",
            "doc, front page of `docs/`",
        ]

    def test_a_brief_answer_is_asked_for_as_one(
        self, repository: Path, model: Model
    ) -> None:
        with Ish(repository, settings=in_memory()) as ish:
            ish.ask(QUESTION, brief=True)
            ish.ask(QUESTION)
        assert ["in summary" in question for question in model.questions] == [
            True,
            True,
        ]
        assert model.questions[0] != model.questions[1]

    def test_a_filter_shows_the_parts_that_pass(
        self, repository: Path, model: Model
    ) -> None:
        with Ish(repository, settings=in_memory()) as ish:
            answer = ish.ask(f"{QUESTION} under:docs/guide")
        assert rows(answer) == [("`docs/`", "1")]
        assert answer.own is not None
        assert answer.own.columns[-1] == "Chunks that match"
        # The front page of docs is outside of what the person asked for.
        assert model.questions == []

    @pytest.mark.parametrize("how", ["call", "settings", "question"])
    def test_each_way_to_narrow_counts(
        self, repository: Path, model: Model, how: str
    ) -> None:
        settings = in_memory(type=("code",) if how == "settings" else ())
        given = {"type": ("code",)} if how == "call" else {}
        asked = f"{QUESTION} type:code" if how == "question" else QUESTION
        with Ish(repository, settings=settings) as ish:
            answer = ish.ask(asked, **given)
        assert rows(answer) == [("`src/`", "3")]
        assert model.questions == []

    def test_a_count_holds_the_hidden_types(
        self, repository: Path, model: Model
    ) -> None:
        settings = in_memory(hidden_types=("test",))
        with Ish(repository, settings=settings) as ish:
            assert ("`tests/`", "1") in rows(ish.ask(QUESTION))

    def test_another_question_counts_nothing(
        self, repository: Path, model: Model, monkeypatch
    ) -> None:
        with Ish(repository, settings=in_memory()) as ish:
            ish.index()

            def refuse(keep=None):
                raise AssertionError("the chunks were counted")

            monkeypatch.setattr(ish._use_case, "all_chunks", refuse)
            assert ish.ask("what does this tree walker do").own is None


TREES = {
    "ish-wiki": {"Home.md": "# Home\n\nThe pages of the team.\n"},
    "docs": {
        # A page below the top describes a folder, and not the source.
        "spec/README.md": "# Specifications\n\nWhat the board does.\n",
        "spec/boot/boot.md": "# Boot\n\nIt starts.\n",
    },
    "firmware": {
        "README.md": "# Firmware\n\nThe code of the board.\n",
        "src/main.py": "def main():\n    pass\n",
    },
    "kit/tools": {"index.md": "# Tools\n\nThe scripts.\n"},
}


@dataclass
class Named:
    """A project beside trees on a server, all indexed."""

    project: Path
    settings: Settings

    def root(self, name: str) -> Path:
        return bootstrap.tree_base(self.settings) / name


@pytest.fixture()
def named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offline: None) -> Named:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    held = {
        f"https://svn.example.invalid/{name}": FakeSource(
            {path: text.encode() for path, text in files.items()}
        )
        for name, files in TREES.items()
    }
    held["https://svn.example.invalid/new"] = FakeSource()
    monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: held[url])
    project = write(tmp_path / "proj", {"a/one.py": "def one():\n    pass\n"})
    settings = of_the_user(
        Settings(
            git=False,
            sources=tuple(
                f"{name}:hw=svn+https://svn.example.invalid/{name}=7" for name in TREES
            ),
            source_about=(
                "ish-wiki=The pages of the team.",
                "docs=The specifications.",
                "firmware=The code of the board.",
            ),
        )
    )
    bootstrap.refresh_indexes(settings, project, create=True)
    return Named(project, settings)


class TestATreeBesideSources:
    def test_each_source_and_each_folder_is_a_part(
        self, named: Named, model: Model
    ) -> None:
        with Ish(named.project, settings=named.settings) as ish:
            answer = ish.ask(QUESTION)
            entries = ish.entries("sources")
        assert rows(answer) == [
            ("`ish-wiki`", "The pages of the team.", "1"),
            ("`docs`", "The specifications.", "2"),
            ("`firmware`", "The code of the board.", "2"),
            ("`kit/tools`", "Labels: hw", "1"),
            ("`a/`", "", "1"),
        ]
        assert [row[2] for row in rows(answer)[:4]] == [
            str(entry["chunks"]) for entry in entries
        ]

    def test_the_model_reads_the_page_at_the_top_of_every_source(
        self, named: Named, model: Model
    ) -> None:
        with Ish(named.project, settings=named.settings) as ish:
            answer = ish.ask(QUESTION)
            read = [ish.files.name_of(chunk.path) for chunk in answer.sources]
        assert read == [
            "ish-wiki/Home.md",
            "firmware/README.md",
            "kit/tools/index.md",
        ]
        assert [title.split(": ")[0] for title in model.titles[0]] == [
            "doc, front page of `ish-wiki`",
            "doc, front page of `firmware`",
            "doc, front page of `kit/tools`",
        ]
        assert "svn.example.invalid" not in model.questions[0]

    def test_a_label_keeps_the_sources_that_have_it(
        self, named: Named, model: Model
    ) -> None:
        with Ish(named.project, settings=named.settings) as ish:
            answer = ish.ask(QUESTION, label=("hw",))
        assert [row[0] for row in rows(answer)] == [f"`{name}`" for name in TREES]

    def test_a_source_by_itself_gives_its_folders(
        self, named: Named, model: Model
    ) -> None:
        with Ish(named.root("docs"), settings=named.settings) as ish:
            answer = ish.ask(QUESTION)
        assert rows(answer) == [("`spec/`", "2")]
        assert [chunk.path.name for chunk in answer.sources] == ["README.md"]

    def test_a_directory_of_a_source_gives_what_is_below_it(
        self, named: Named, model: Model
    ) -> None:
        with Ish(named.root("docs") / "spec", settings=named.settings) as ish:
            answer = ish.ask(QUESTION)
        assert rows(answer) == [("`boot/`", "1"), ("other files", "1")]
        assert [chunk.path.name for chunk in answer.sources] == ["README.md"]

    def test_a_folder_of_names_gives_the_sources_in_it(
        self, named: Named, model: Model
    ) -> None:
        with Ish(named.root("kit"), settings=named.settings) as ish:
            answer = ish.ask(QUESTION)
        assert rows(answer) == [("`kit/tools`", "Labels: hw", "1")]
        assert [chunk.path.name for chunk in answer.sources] == ["index.md"]

    def test_a_session_that_reads_no_source_names_none(
        self, named: Named, model: Model
    ) -> None:
        settings = replace(named.settings, federate=False)
        with Ish(named.project, settings=settings) as ish:
            assert rows(ish.ask(QUESTION)) == [("`a/`", "1")]

    def test_a_source_that_is_not_indexed_shows_that_it_holds_nothing(
        self, named: Named, model: Model
    ) -> None:
        settings = of_the_user(
            replace(
                named.settings,
                sources=(
                    *named.settings.sources,
                    "new=svn+https://svn.example.invalid/new",
                ),
            )
        )
        with Ish(named.project, settings=settings) as ish:
            assert ("`new`", "", "0") in rows(ish.ask(QUESTION))
            narrowed = ish.ask(f"{QUESTION} type:doc,code")
        assert "`new`" not in [row[0] for row in rows(narrowed)]

    @pytest.mark.parametrize(
        ("opened", "sentence"),
        [
            ("docs", ["The specifications."]),
            ("docs/spec", ["The specifications."]),
            ("kit/tools", []),
            ("kit", []),
        ],
    )
    def test_the_sentence_is_that_of_the_source_that_is_open(
        self, named: Named, model: Model, opened: str, sentence: list[str]
    ) -> None:
        """A source showed the sentence of the tree of the working directory."""
        settings = of_the_user(replace(named.settings, about="All of the project."))
        with Ish(named.root(opened), settings=settings) as ish:
            assert about(ish.ask(QUESTION)) == sentence
        with Ish(named.project, settings=settings) as ish:
            assert about(ish.ask(QUESTION)) == ["All of the project."]


@pytest.fixture()
def places(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Settings:
    """Return the settings of a tree with directories that have a name.

    ``manual`` is inside of the tree, whose index holds its chunks. ``specs``
    and ``kit`` are beside it, with an index of their own, and ``inner`` is in
    ``specs``. ``new`` has no index.
    """
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    write(
        tmp_path,
        {
            "specs/README.md": "# Specifications\n\nWhat it does.\n",
            "specs/boot/boot.md": "# Boot\n\nIt starts.\n",
            "specs/inner/one.md": "# One\n\nThe first.\n",
            "kit/index.md": "# Tools\n\nThe scripts.\n",
            "new/a.md": "# New\n\nNot read.\n",
        },
    )
    held = tmp_path.resolve()
    settings = Settings(
        git=False,
        about="All of the project.",
        source_about=("manual=The manual.", "specs=The specifications."),
        sources=(
            f"manual={held}/board/docs",
            f"specs={held}/specs",
            f"inner={held}/specs/inner",
            f"kit={held}/kit",
            f"new={held}/new",
        ),
    )
    # A refresh also builds the index of each source that has a name.
    indexed = tuple(s for s in settings.sources if not s.startswith(("inner", "new")))
    bootstrap.refresh_indexes(
        of_the_user(replace(settings, sources=indexed)), repository, create=True
    )
    return of_the_user(settings)


def about(answer: Answer) -> list[str]:
    """Return the sentence above the table that ish wrote."""
    assert answer.own is not None
    return [part.text for part in answer.own.parts]


class TestADirectoryWithAName:
    """A row said 0 for a source that a search of the path never reads."""

    SPECS = ("`specs`", "The specifications.", "2")
    INNER = ("`inner`", "", "1")
    KIT = ("`kit`", "", "1")
    NEW = ("`new`", "", "0")

    @pytest.mark.parametrize(
        ("opened", "sentence", "shown"),
        [
            # The tree above a source.
            (
                "board",
                ["All of the project."],
                [
                    ("`manual`", "The manual.", "2"),
                    SPECS,
                    INNER,
                    KIT,
                    NEW,
                    ("`src/`", "", "3"),
                    ("`tests/`", "", "1"),
                    ("other files", "", "1"),
                ],
            ),
            # A directory of the tree, which leaves the source out.
            (
                "board/src",
                ["All of the project."],
                [SPECS, INNER, KIT, NEW]
                + [("`deep/`", "", "1"), ("other files", "", "2")],
            ),
            # The source by itself.
            (
                "board/docs",
                ["The manual."],
                [SPECS, INNER, KIT, NEW]
                + [("`guide/`", "", "1"), ("other files", "", "1")],
            ),
            # The source by itself, with another source inside of it.
            (
                "specs",
                ["The specifications."],
                [INNER[::2], KIT[::2], NEW[::2]]
                + [("`boot/`", "1"), ("other files", "1")],
            ),
            # A directory of the source.
            (
                "specs/boot",
                ["The specifications."],
                [KIT[::2], NEW[::2], ("other files", "1")],
            ),
            # A source with no sentence, inside of one that has one.
            ("specs/inner", [], [KIT[::2], NEW[::2], ("other files", "1")]),
        ],
    )
    def test_the_table_agrees_with_the_list_of_the_sources(
        self,
        places: Settings,
        model: Model,
        tmp_path: Path,
        opened: str,
        sentence: list[str],
        shown: list[tuple[str, ...]],
    ) -> None:
        with Ish(tmp_path / opened, settings=places) as ish:
            answer = ish.ask(QUESTION)
            listed = {f"`{e['name']}`": e["chunks"] for e in ish.entries("sources")}
            total = len(ish.chunks())
        assert (about(answer), rows(answer)) == (sentence, shown)
        for name, *_what, count in rows(answer):
            assert int(count) == listed.get(name, int(count))
        assert sum(int(row[-1]) for row in rows(answer)) == total

    def test_the_front_page_of_the_source_that_is_open_is_read(
        self, places: Settings, model: Model, tmp_path: Path
    ) -> None:
        with Ish(tmp_path / "board/docs", settings=places) as ish:
            ish.ask(QUESTION)
        pages = [title.split(": ")[0].split(", ")[1] for title in model.titles[0]]
        assert pages == [
            "front page of the whole tree",
            "front page of `specs`",
            "front page of `kit`",
        ]

    def test_an_index_in_memory_reads_no_source_beside_the_tree(
        self, places: Settings, model: Model, tmp_path: Path
    ) -> None:
        settings = of_the_user(replace(places, no_cache=True))
        with Ish(tmp_path / "board", settings=settings) as ish:
            assert [row[0] for row in rows(ish.ask(QUESTION))] == [
                "`manual`",
                "`src/`",
                "`tests/`",
                "other files",
            ]


def test_a_tree_with_no_index_beside_sources_gives_no_table(
    places: Settings, model: Model, tmp_path: Path, monkeypatch
) -> None:
    """The answer was covered, with a table of zeros. The CLI and MCP refuse it."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "empty"))
    with Ish(tmp_path / "board", settings=places) as ish:
        assert ish.reach().empty
        answer = ish.ask(QUESTION)
    assert (answer.covered, answer.blocks, model.questions) == (False, (), [])


@pytest.mark.parametrize(("git", "shown"), [(False, []), (True, ["`manual`"])])
def test_a_repository_inside_the_tree_is_a_source_that_can_have_an_index(
    repository: Path, model: Model, tmp_path: Path, monkeypatch, git: bool, shown
) -> None:
    """The table of a folder beside it had no row for a source with no index.

    git lists no file of the inner repository, so the index of the tree holds
    none, and a search reads the source once it has an index. With ``git`` off,
    that index holds its files.
    """
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    manual = repository.resolve() / "docs"
    for top in (repository, manual):
        subprocess.run(["git", "-C", str(top), "init", "-q"], check=True)
    bootstrap.refresh_indexes(of_the_user(Settings(git=git)), repository, create=True)
    settings = of_the_user(Settings(git=git, sources=(f"manual={manual}",)))
    with Ish(repository / "src", settings=settings) as ish:
        named = [row for row in rows(ish.ask(QUESTION)) if row[0] == "`manual`"]
    assert named == [(name, "0") for name in shown]


def test_a_directory_with_a_name_counts_as_the_source_alone(
    repository: Path, model: Model, tmp_path: Path, monkeypatch
) -> None:
    """A file of a named directory in the tree is in one part, not in two."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    manual = repository.resolve() / "docs"
    settings = of_the_user(Settings(git=False, sources=(f"manual={manual}",)))
    bootstrap.refresh_indexes(settings, repository, create=True)
    with Ish(repository, settings=settings) as ish:
        assert rows(ish.ask(QUESTION)) == [
            ("`manual`", "2"),
            ("`src/`", "3"),
            ("`tests/`", "1"),
            ("other files", "1"),
        ]


ABOUT = {
    "about": "All of the team.",
    "chunks": 1_300,
    "types": {"doc": 1_250, "code": 50},
    "labels": {},
    "sources": [
        {
            "name": "ish-wiki",
            "about": "The pages of the team.",
            "server": "git",
            "where": "https://git.example.invalid/wiki",
            "revision": "main",
            "labels": [],
            "chunks": 1_200,
        },
        {"name": "docs", "about": "The specifications.", "labels": [], "chunks": 60},
        {"name": "firmware", "about": "", "labels": ["hw"], "chunks": 30},
    ],
}
PAGES = ("ish-wiki/Home.md", "docs/README.md", "firmware/src/README.md", "README.md")


@dataclass
class Server:
    """A server that says what it holds, and searches at or under a path."""

    about: Any = field(default_factory=lambda: json.loads(json.dumps(ABOUT)))
    entries: dict[str, Any] = field(default_factory=dict)
    host: str = "docs.example.invalid"
    version: str = "1.2.3"
    # Whether its ``about`` takes no filter, as that of an older release.
    older: bool = False

    def __post_init__(self) -> None:
        self.reads: list[tuple[str, dict]] = []
        self.calls: list[tuple[str, str, tuple[str, ...]]] = []

    def read(self, tool: str, arguments: Mapping[str, Any]) -> str:
        if self.older and tool == "about" and arguments:
            raise SourceTooOld("docs.example.invalid cannot filter about by under.")
        self.reads.append((tool, dict(arguments)))
        if tool == "list":
            return json.dumps({"entries": self.entries[arguments["kind"]]})
        if isinstance(self.about, Exception):
            raise self.about
        return json.dumps(self.about)

    def sources(self, query, limit, *, lang=(), under="", type=(), label=()):
        assert len(under) <= MAX_UNDER_CHARS
        assert limit <= MAX_SOURCES
        places = [part.strip("/") for part in under.split(",")]
        self.calls.append((query, places[0], tuple(type)))
        found = [
            ChunkText(
                Chunk(Path(page), "", "section", "markdown", page, 1, 3),
                0.5,
                f"Text of {page}.",
            )
            for page in PAGES
            if any(f"{page}/".startswith(f"{p}/") for p in places) or not under
        ]
        return Sources(tuple(found), ())

    def link(self, chunk: Chunk) -> str:
        return ""

    def credit_of(self, path: Path) -> str:
        return ""

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"


@pytest.fixture()
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    made = Server()
    monkeypatch.setattr(bootstrap, "build_chunk_source", lambda settings: made)
    return made


def remote() -> RemoteIsh:
    return RemoteIsh(Settings(remote="https://docs.example.invalid/mcp"))


class TestAServer:
    """A server of several sources read as the one whose README ranked first."""

    def test_the_table_names_every_source(self, server: Server, model: Model) -> None:
        answer = remote().ask(QUESTION)
        assert rows(answer) == [
            ("`ish-wiki`", "The pages of the team.", "1,200"),
            ("`docs`", "The specifications.", "60"),
            ("`firmware`", "Labels: hw", "30"),
            ("other files", "", "10"),
        ]
        assert answer.own is not None
        assert [part.text for part in answer.own.parts] == ["All of the team."]
        assert server.reads == [("about", {})]

    def test_the_model_reads_the_page_of_every_part(
        self, server: Server, model: Model
    ) -> None:
        answer = remote().ask(QUESTION)
        assert [chunk.path.as_posix() for chunk in answer.sources] == [
            "README.md",
            "ish-wiki/Home.md",
            "docs/README.md",
        ]
        # One request for all of them, and none for the page below the top.
        assert len(server.calls) == 1
        assert model.texts[0][1] == "Text of ish-wiki/Home.md."

    def test_where_a_source_is_reaches_no_model_and_no_reader(
        self, server: Server, model: Model
    ) -> None:
        answer = remote().ask(QUESTION)
        assert "git.example.invalid" not in model.questions[0]
        assert "git.example.invalid" not in str(answer.blocks)

    def test_a_server_with_no_source_shows_its_types(
        self, server: Server, model: Model
    ) -> None:
        del server.about["sources"]
        answer = remote().ask(QUESTION)
        assert answer.own is not None
        assert answer.own.columns == ("Type", "Chunks")
        assert rows(answer) == [("doc", "1,250"), ("code", "50")]
        assert [chunk.path.as_posix() for chunk in answer.sources] == ["README.md"]

    @pytest.mark.parametrize("how", ["call", "question"])
    def test_a_filter_travels_with_the_one_count(
        self, server: Server, model: Model, how: str
    ) -> None:
        """A server with a filter counted three times, for 46 s of an answer."""
        server.about["sources"] = [
            {"name": "docs", "about": "The specifications.", "chunks": 7}
        ]
        server.about |= {"chunks": 7, "types": {"doc": 7}}
        if how == "call":
            answer = remote().ask(QUESTION, type=("doc",), under="docs")
        else:
            answer = remote().ask(f"{QUESTION} type:doc under:docs")
        assert server.reads == [("about", {"under": "docs", "type": ["doc"]})]
        self._shows_the_docs_alone(answer)

    @pytest.mark.parametrize("filtered", [True, False])
    def test_an_older_server_counts_in_its_listings(
        self, server: Server, model: Model, filtered: bool
    ) -> None:
        """Its ``about`` takes no filter, or counts nothing for these chunks."""
        server.entries = {
            "sources": [
                {"name": "docs", "about": "The specifications.", "chunks": 7},
                {"name": "firmware", "chunks": 0},
            ],
            "types": [{"name": "doc", "chunks": 7}],
        }
        given = {"under": "docs", "type": ["doc"]}
        if filtered:
            server.older = True
            asked = [("about", {})]
        else:
            server.about = {"about": "All of the team.", "chunks": 0}
            asked = [("about", given)]
        answer = remote().ask(QUESTION, type=("doc",), under="docs")
        assert server.reads == [
            *asked,
            ("list", {"kind": "sources", **given}),
            ("list", {"kind": "types", **given}),
        ]
        self._shows_the_docs_alone(answer)

    def test_no_count_of_an_older_server_escapes_the_filter(
        self, server: Server, model: Model
    ) -> None:
        """Its ``about`` counts every source, and the filter leaves each one out."""
        server.older = True
        server.entries = {
            "sources": [{"name": "docs", "chunks": 0}],
            "types": [{"name": "doc", "chunks": 4}],
            "labels": [],
        }
        told = remote().about(under="notes")
        assert told["about"] == "All of the team."
        assert (told["chunks"], told["types"], told["labels"]) == (4, {"doc": 4}, {})
        assert [entry["chunks"] for entry in told["sources"]] == [0]
        server.entries["sources"] = []
        assert "sources" not in remote().about(under="notes")
        assert rows(remote().ask(QUESTION, under="notes")) == [("doc", "4")]

    @staticmethod
    def _shows_the_docs_alone(answer: Answer) -> None:
        assert rows(answer) == [("`docs`", "The specifications.", "7")]
        assert answer.own is not None
        assert answer.own.columns[-1] == "Chunks that match"
        assert [chunk.path.as_posix() for chunk in answer.sources] == ["docs/README.md"]

    def test_the_sources_beside_a_tree_with_no_index_count(
        self, server: Server, model: Model
    ) -> None:
        """``about`` counts the tree alone, and gives no source of such a tree."""
        server.about = {"about": "All of the team.", "chunks": 0}
        server.entries = {
            "sources": [{"name": "docs", "chunks": 60}, {"name": "new", "chunks": 0}],
            "types": [{"name": "doc", "chunks": 60}],
        }
        answer = remote().ask(QUESTION)
        assert rows(answer) == [("`docs`", "60"), ("`new`", "0")]
        assert answer.own is not None
        assert answer.own.columns[-1] == "Chunks"
        assert [arguments for _tool, arguments in server.reads] == [
            {},
            {"kind": "sources"},
            {"kind": "types"},
        ]

    def test_a_filter_of_this_machine_stays_here(
        self, server: Server, model: Model
    ) -> None:
        settings = Settings(remote="https://docs.example.invalid/mcp", type=("code",))
        RemoteIsh(settings).ask(QUESTION)
        assert server.reads == [("about", {})]

    def test_the_words_of_the_server_are_cleaned(
        self, server: Server, model: Model
    ) -> None:
        server.about["about"] = "All\x1b[2J\nof it"
        server.about["sources"][0]["about"] = "The\x07 pages"
        answer = remote().ask(QUESTION)
        assert answer.own is not None
        shown = [answer.own.parts[0].text, *(c for row in rows(answer) for c in row)]
        assert all(text.isprintable() for text in shown)

    def test_words_of_another_shape_are_left_out(
        self, server: Server, model: Model
    ) -> None:
        server.about["about"] = ["All"]
        server.about["sources"][1] |= {"about": 7, "labels": "hw"}
        answer = remote().ask(QUESTION)
        assert answer.own is not None
        assert answer.own.parts == ()
        assert rows(answer)[1] == ("`docs`", "", "60")

    @pytest.mark.parametrize(
        "about",
        [
            ChunkSourceError("docs.example.invalid has no tool 'about'."),
            {**ABOUT, "sources": "docs"},
            {**ABOUT, "sources": [{"name": "docs", "chunks": "many"}]},
            {**ABOUT, "types": ["doc"]},
            {**ABOUT, "types": {"doc": "many"}},
        ],
    )
    def test_a_server_that_does_not_say_answers_from_a_search(
        self, server: Server, model: Model, about: Any, caplog
    ) -> None:
        server.about = about
        answer = remote().ask(QUESTION)
        assert answer.own is None
        assert server.calls == [(QUESTION, "", ())]
        assert "docs.example.invalid" in caplog.text

    def test_a_later_question_of_a_chat_gets_the_table(
        self, server: Server, model: Model
    ) -> None:
        session = remote()
        chat = Chat(
            lambda asked, reading, brief: session.ask(
                asked, brief=brief, reading=reading
            )
        )
        assert chat.ask("how does it start").answer.own is None
        turn = chat.ask(QUESTION)
        assert len(rows(turn.answer)) == 4
        assert [reason.slot for reason in chat.why()] == ["front page"] * 3
        full = chat.more()
        assert model.titles[-1] == model.titles[-2]
        assert full.answer.own == turn.answer.own
        assert full.answer.sources == turn.answer.sources
        assert server.reads == [("about", {})]


class TestAPinOfAServerChat:
    """The table alone reads no source, and the session let go of every text."""

    @staticmethod
    def _chat(session: RemoteIsh) -> Chat:
        return Chat(
            lambda asked, reading, brief: session.ask(
                asked, brief=brief, reading=reading
            )
        )

    @pytest.mark.parametrize("more", [False, True])
    def test_it_is_read_after_a_table_alone(
        self, server: Server, model: Model, monkeypatch, more: bool
    ) -> None:
        chat = self._chat(remote())
        pin = chat.ask("how does it start").answer.sources[0]
        chat.pin(pin)
        monkeypatch.setitem(globals(), "PAGES", ("docs/other.md",))
        overview = chat.ask(QUESTION)
        assert (overview.answer.sources, len(overview.answer.blocks)) == ((), 1)
        if more:
            assert chat.more().answer.sources == ()
        for question in ("and the reset", "and after that"):
            turn = chat.ask(question)
            assert pin in turn.answer.sources
            assert turn.unread == ()
        assert f"Text of {pin.path.as_posix()}." in model.texts[-1]

    def test_a_text_that_no_answer_and_no_pin_reads_is_let_go(
        self, server: Server, model: Model, monkeypatch
    ) -> None:
        session = remote()
        chat = self._chat(session)
        first = chat.ask("how does it start").answer.sources
        chat.pin(first[0])
        monkeypatch.setitem(globals(), "PAGES", ("docs/other.md",))
        chat.ask(QUESTION)
        session.ask("another question of the session")
        assert session.text_of(first[1]) is None


@pytest.mark.parametrize("earlier", ["how does it start label:hw", "how does it start"])
def test_the_pages_and_the_count_read_under_the_same_labels(
    server: Server, model: Model, monkeypatch, earlier: str
) -> None:
    """A label of an earlier question narrowed the pages, and not the count."""
    labels: list[tuple[str, tuple[str, ...]]] = []
    found = server.sources

    def sources(query, limit, *, label=(), **given):
        labels.append((query, tuple(label)))
        return found(query, limit, label=label, **given)

    monkeypatch.setattr(server, "sources", sources)
    session = remote()

    def ask(asked: str, reading, brief: bool) -> Answer:
        return session.ask(asked, brief=brief, reading=reading, **reading.narrowed({}))

    chat = Chat(ask)
    chat.ask(earlier)
    labels.clear()
    chat.ask(QUESTION)
    assert (labels, server.reads) == ([(QUESTION, ())], [("about", {})])
    server.entries = {
        "sources": [{"name": "docs", "chunks": 7}],
        "types": [{"name": "doc", "chunks": 7}],
    }
    labels.clear()
    chat.narrow("label", "hw")
    chat.ask(f"{QUESTION} label:board")
    assert [given for _query, given in labels] == [("hw", "board")]
    assert server.reads[-1][1]["label"] == ["hw", "board"]


def test_the_filters_of_a_chat_reach_the_count(server: Server, model: Model) -> None:
    server.about = {
        "chunks": 7,
        "sources": [{"name": "docs", "chunks": 7}],
        "types": {"doc": 7},
    }
    session = remote()

    def ask(asked: str, reading, brief: bool) -> Answer:
        return session.ask(asked, brief=brief, reading=reading, **reading.narrowed({}))

    chat = Chat(ask, filters=Filters(under="docs"))
    assert rows(chat.ask(QUESTION).answer) == [("`docs`", "7")]
    assert server.reads == [("about", {"under": "docs"})]

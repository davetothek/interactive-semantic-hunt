"""Test what both sessions say for ``/about``: the doc that is shown, and the counts."""

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ish import bootstrap
from ish.application.about import About, NoSuchPart
from ish.application.answer import Answer
from ish.application.ports.chunk_source import ChunkSourceError, SourceTooOld
from ish.application.ports.language_model import Reply
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.interfaces.python.remote import RemoteIsh
from ish.interfaces.python.session import Session
from ish.settings import Settings
from tests.config_files import of_the_user

QUESTION = "What does this tree do?"


class _Embedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


class _Model:
    model_name = "writer"

    def answer(self, question, sources, conversation=""):
        return Reply((), covered=True)

    def step(self, question, sources, *_given, conversation="", **_rest):
        return self.answer(question, sources)


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())
    monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: _Model())
    monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)


FILES = {
    "tree/.ish/about.md": "# Product\n\nAll of the product.\n\nThe long text.\n",
    "tree/.ish/about/board.md": "# Boards\n\nEach board.\n\nMore of the boards.\n",
    "tree/.ish/about/board/SYS.md": "# SYS\n\nThe system board.\n\nMore of SYS.\n",
    "tree/.ish/about/docs/boot.md": "How it boots.\n",
    "tree/.ish/about/src.md": "# Source\n\nThe tools.\n",
    "tree/src/a.py": "def one():\n    pass\n",
    "tree/src/gen/b.py": "def two():\n    pass\n",
    "tree/lib/c.py": "def three():\n    pass\n",
    "tree/team.md": "# Team\n\nFour people.\n",
    "docs/.ish/about.md": "# Docs\n\nThe specifications.\n\nMore of the docs.\n",
    "docs/boot/boot.md": "# Boot\n\nIt starts.\n",
    "docs/README.md": "# Read\n\nStart here.\n",
    "sys/README.md": "# SYS\n\nThe parts.\n",
    "hw/README.md": "# HW\n\nThe parts.\n",
    "hw/pins.py": "def pins():\n    pass\n",
}


@pytest.fixture()
def top(tmp_path: Path) -> Path:
    held = tmp_path.resolve()
    for name, text in FILES.items():
        (held / name).parent.mkdir(parents=True, exist_ok=True)
        (held / name).write_text(text)
    return held


@pytest.fixture()
def settings(top: Path) -> Settings:
    found = of_the_user(
        Settings(
            git=False,
            about="The sentence of the tree.",
            source_about=("docs=The sentence of docs.", "board/HW=The hardware."),
            sources=(
                f"docs={top}/docs",
                f"board/SYS:board={top}/sys",
                f"board/HW:board={top}/hw",
            ),
        )
    )
    bootstrap.refresh_indexes(found, top / "tree", create=True)
    return found


@pytest.fixture(params=["here", "server"])
def session(request, top: Path, settings: Settings, monkeypatch):
    """Return a session of the tree, and one of a server that serves the tree."""
    if request.param == "here":
        with Ish(top / "tree", settings=settings) as ish:
            yield ish
        return
    served = IshTools(settings, top / "tree", over_http=True)
    monkeypatch.setattr(bootstrap, "build_chunk_source", lambda _: Wire(served))
    yield RemoteIsh(Settings(remote="https://docs.example.invalid/mcp"))
    served.close()


class Wire:
    """Call the tools of a server, as an MCP client does, with no network."""

    host = "docs.example.invalid"
    version = "1.2.3"

    def __init__(self, served: IshTools, lacks: tuple[str, ...] = ()) -> None:
        self.tools = {tool.name: tool for tool in served.tools()}
        self.lacks = lacks
        self.reads: list[tuple[str, dict]] = []

    def read(self, tool: str, arguments: Mapping[str, Any]) -> str:
        if tool == "about" and set(self.lacks) & set(arguments):
            raise SourceTooOld(f"{self.host} is too old.")
        self.reads.append((tool, dict(arguments)))
        try:
            return str(self.tools[tool].handler(arguments))
        except ValueError as exc:
            raise ChunkSourceError(f"{self.host} said: {exc}") from exc

    def sources(self, *_args: Any, **_given: Any):
        from ish.application.ports.chunk_source import Sources

        return Sources((), ())


def counts(about: About) -> dict[str, tuple[str, int]]:
    """Return what the table says of each part, and its chunks."""
    parts = (*about.held.sources, *about.held.folders)
    return {part.name: (part.about, part.chunks) for part in parts}


def first_line(about: About) -> str:
    return about.doc.text.split("\n")[0]


class TestAbout:
    def test_both_sessions_keep_the_contract(self, session) -> None:
        assert isinstance(session, Session)

    def test_the_whole_tree(self, session) -> None:
        about = session.described()

        assert about.doc.text.endswith("The long text.")
        assert about.of == ""
        assert about.held.about == "All of the product."
        assert counts(about) == {
            "docs": ("The specifications.", 2),
            "board/SYS": ("The system board.", 1),
            "board/HW": ("The hardware.", 2),
            "src/": ("The tools.", 2),
            "lib/": ("", 1),
        }
        assert about.held.other == 1
        assert [(g.name, g.about, g.chunks) for g in about.groups] == [
            ("board/", "Each board.", 3)
        ]

    @pytest.mark.parametrize("how", ["call", "typed"])
    def test_a_label_of_one_group_reads_the_doc_of_the_group(
        self, session, how: str
    ) -> None:
        if how == "call":
            about = session.described(label=("board",))
        else:
            about = session.described("label:board")

        assert (about.of, first_line(about)) == ("board", "# Boards")
        assert about.held.about == "All of the product."
        assert about.held.narrowed
        assert list(counts(about)) == ["board/SYS", "board/HW"]

    def test_a_filter_word_wins_over_the_filter_of_the_chat(self, session) -> None:
        about = session.described("under:docs", label=(), under="src")

        assert (about.of, first_line(about)) == ("docs", "# Docs")

    @pytest.mark.parametrize(
        ("narrowing", "of"),
        [
            ({"under": "board/SYS"}, "board/SYS"),
            ({"under": "docs"}, "docs"),
            ({"under": "src/gen"}, "src"),
            ({"lang": ("python",), "label": ("board",)}, "board"),
            ({"type": ("doc",)}, ""),
            ({"under": "none"}, ""),
        ],
    )
    def test_each_filter_chooses_the_doc(self, session, narrowing, of: str) -> None:
        about = session.described(**narrowing)

        assert about.of == of
        assert bool(about.doc) == bool(of)

    @pytest.mark.parametrize(
        ("name", "title", "sentence", "parts"),
        [
            (
                "docs",
                "# Docs",
                "The specifications.",
                {"boot/": ("How it boots.", 1)},
            ),
            ("docs/boot", "How it boots.", "How it boots.", {}),
            (
                "board",
                "# Boards",
                "Each board.",
                {
                    "board/SYS": ("The system board.", 1),
                    "board/HW": ("The hardware.", 2),
                },
            ),
            ("board/SYS", "# SYS", "The system board.", {}),
            ("board/HW", "", "The hardware.", {}),
            (" /src/ ", "# Source", "The tools.", {"gen/": ("", 1)}),
            ("lib", "", "", {}),
        ],
    )
    def test_a_name_opens_that_part(
        self, session, name: str, title: str, sentence: str, parts
    ) -> None:
        about = session.described(name)

        assert about.name == name.strip(" /")
        assert first_line(about) == title
        assert about.held.about == sentence
        assert counts(about) == parts

    def test_a_name_with_a_filter_counts_what_passes(self, session) -> None:
        about = session.described("docs", type=("code",))

        assert first_line(about) == "# Docs"
        assert (counts(about), about.held.other) == ({}, 0)
        assert about.held.narrowed
        # Each chunk of the folder is left out, and the folder is still there.
        assert session.described("lib type:doc").name == "lib"

    def test_an_unknown_name_says_which_there_are(self, session) -> None:
        with pytest.raises(NoSuchPart) as raised:
            session.described("dcos", label=("board",))

        assert str(raised.value) == (
            "There is no part `dcos` here. The parts are: "
            "`board/`, `docs`, `board/SYS`, `board/HW`, `src/`, `lib/`."
        )

    def test_an_answer_about_the_tree_opens_with_the_summary(self, session) -> None:
        assert opening(session.ask(QUESTION)) == ["All of the product."]
        narrowed = session.ask(QUESTION, label=("board",))
        assert opening(narrowed) == ["Each board."]
        assert narrowed.own is not None
        assert [row.cells[:2] for row in narrowed.own.rows] == [
            ("`board/SYS`", "The system board."),
            ("`board/HW`", "The hardware."),
        ]

    def test_no_search_finds_a_doc(self, session) -> None:
        listed = session.entries("types")

        assert sum(entry["chunks"] for entry in listed) == 9


def opening(answer: Answer) -> list[str]:
    assert answer.own is not None
    return [part.text for part in answer.own.parts]


class TestTheTreeOfThisMachine:
    @pytest.mark.parametrize(
        ("opened", "title", "sentence"),
        [
            ("tree/src", "# Source", "The tools."),
            ("docs", "# Docs", "The specifications."),
            ("docs/boot", "", "The sentence of docs."),
            ("tree/lib", "", "The sentence of the tree."),
        ],
    )
    def test_a_place_that_was_opened_reads_its_doc(
        self, top: Path, settings: Settings, opened: str, title: str, sentence: str
    ) -> None:
        with Ish(top / opened, settings=settings) as ish:
            about = ish.described()
            named = {
                e["name"]: (e["about"], e["chunks"]) for e in ish.entries("sources")
            }

        assert (first_line(about), about.held.about) == (title, sentence)
        # The table and the list of the sources agree.
        for part in about.held.sources:
            assert named[part.name] == (part.about, part.chunks)

    def test_a_name_in_a_source_is_that_of_its_folder(
        self, top: Path, settings: Settings
    ) -> None:
        with Ish(top / "docs", settings=settings) as ish:
            assert ish.described("boot").name == "docs/boot"
            assert ish.described("docs").name == "docs"
            assert ish.described("board/SYS").name == "board/SYS"

    def test_a_filter_of_the_settings_counts_as_any_other(
        self, top: Path, settings: Settings
    ) -> None:
        chosen = of_the_user(replace(settings, label=("board",)))
        with Ish(top / "tree", settings=chosen) as ish:
            assert ish.described().of == "board"

    def test_a_source_in_a_folder_of_the_tree_is_a_part_of_the_folder(
        self, top: Path, settings: Settings
    ) -> None:
        inner = of_the_user(
            replace(settings, sources=(f"generator={top}/tree/src/gen",))
        )
        with Ish(top / "tree", settings=inner) as ish:
            about = ish.described("src")

        assert counts(about) == {"generator": ("", 1)}
        assert about.held.other == 1

    def test_a_tree_with_no_index_says_what_its_doc_says(
        self, top: Path, settings: Settings
    ) -> None:
        alone = of_the_user(Settings(git=False))
        with Ish(top / "tree/src/gen", settings=alone) as ish:
            assert not ish.described().doc
        (top / "new").mkdir()
        (top / "new/.ish").mkdir()
        (top / "new/.ish/about.md").write_text("Not read yet.\n")
        with Ish(top / "new", settings=alone) as ish:
            about, listed = ish.about()
        assert about.doc.text == "Not read yet."
        assert listed["sources"] == []


class TestAnOlderServer:
    @pytest.fixture()
    def older(self, request, top: Path, settings: Settings, monkeypatch):
        served = IshTools(settings, top / "tree", over_http=True)
        wire = Wire(served, lacks=request.param)
        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda _: wire)
        yield RemoteIsh(Settings(remote="https://docs.example.invalid/mcp"))
        served.close()

    @pytest.mark.parametrize(
        "older",
        [("query",), ("query", "lang", "under", "type")],
        indirect=True,
        ids=["no-name", "no-filter"],
    )
    def test_a_name_counts_from_the_list_of_the_sources(self, older) -> None:
        about = older.described("docs")
        assert (about.name, about.doc.text) == ("docs", "")
        assert counts(about) == {"docs": ("The specifications.", 2)}

        about = older.described("board", lang=("python",))
        assert counts(about) == {"board/HW": ("The hardware.", 1)}

        about = older.described("board/SYS type:code")
        assert (about.name, counts(about)) == ("board/SYS", {})

        with pytest.raises(NoSuchPart, match="no part `dcos` here. The parts are"):
            older.described("dcos")

        # An agent asks the server itself, and learns that it is too old.
        with pytest.raises(SourceTooOld):
            older.about("docs")


class TestTheReplyOfAServer:
    """A server can send any text and any shape."""

    @pytest.fixture()
    def told(self, monkeypatch) -> dict[str, Any]:
        told: dict[str, Any] = {
            "about": "All.",
            "chunks": 9,
            "types": {"doc": 9},
            "sources": [{"name": "docs", "chunks": 4}],
        }

        class Source:
            host = "docs.example.invalid"

            def read(self, tool: str, arguments: Mapping[str, Any]) -> str:
                return json.dumps(told)

        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda _: Source())
        return told

    def described(self) -> About:
        return RemoteIsh(
            Settings(remote="https://docs.example.invalid/mcp")
        ).described()

    def test_a_doc_is_cleaned_and_bounded_again(self, told) -> None:
        told |= {"doc": "\x1b[2J" + "words\n" * 9_000, "doc_of": "docs"}

        about = self.described()

        assert about.of == "docs"
        assert about.doc.cut
        assert "\x1b" not in about.doc.text
        assert len(about.doc.text) <= 16_000
        told |= {"doc": "short", "doc_cut": True}
        assert self.described().doc.cut

    def test_the_folders_that_it_leaves_out_are_counted(self, told) -> None:
        told |= {
            "folders": [{"name": "src/", "chunks": 2}],
            "more_folders": {"count": 3, "chunks": 2},
        }

        held = self.described().held

        assert (held.more, held.other) == ((3, 2), 1)
        assert held.folders[0].under == "/src"

    @pytest.mark.parametrize(
        "sent",
        [
            {"doc": ["x"], "doc_of": 4, "doc_cut": "yes"},
            {"more_folders": {"count": "many"}},
            {"more_folders": 7},
        ],
    )
    def test_a_value_of_another_shape_is_left_out(self, told, sent) -> None:
        told |= sent

        about = self.described()

        assert (about.doc.text, about.of, about.held.more) == ("", "", (0, 0))

    @pytest.mark.parametrize("sent", [{"groups": "x"}, {"folders": [{"name": 1}]}])
    def test_a_list_of_another_shape_fails(self, told, sent) -> None:
        told |= sent

        with pytest.raises(ChunkSourceError):
            self.described()

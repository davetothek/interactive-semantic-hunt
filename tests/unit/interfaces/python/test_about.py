"""Test what both sessions say for ``/about``: the doc that is shown, and the counts."""

import contextlib
import json
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ish import bootstrap
from ish.adapters.vector_store.sqlite._checked import checked_file, write_checked
from ish.application.about import About, Docs, NoSuchPart
from ish.application.answer import Answer
from ish.application.ports.chunk_source import ChunkSourceError, SourceTooOld
from ish.application.ports.language_model import Reply
from ish.interfaces.format import format_about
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
    # No index run reads this tree.
    "new/.ish/about.md": "Not read yet.\n",
    "new/.ish/about/board.md": "Each board.\n",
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
    # An age in minutes stays the same from one call of a test to the next.
    checked(found, {top / name: 600 for name in ("tree", "docs", "sys", "hw")})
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


HOUR = 3600


def checked(settings: Settings, ages: Mapping[Path, float | None]) -> None:
    """Make the last check of the index of each tree in *ages* that many seconds old."""
    for entry in bootstrap.catalog(settings).entries():
        if entry.tree not in ages:
            continue
        age = ages[entry.tree]
        if age is None:
            checked_file(entry.path).unlink()
        else:
            write_checked(entry.path, time.time() - age)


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

    @pytest.mark.parametrize(
        ("line", "narrowing", "age"),
        [
            # The index checked longest ago counts.
            ("", {}, "3 h ago"),
            ("docs", {}, "3 h ago"),
            ("docs/boot", {}, "3 h ago"),
            ("", {"type": ("code",)}, "2 h ago"),
            ("", {"label": ("board",)}, "2 h ago"),
            ("board/SYS", {}, "0 s ago"),
            ("src", {}, "10 min ago"),
            ("", {"under": "lib"}, "10 min ago"),
            ("src", {"type": ("doc",)}, ""),
            ("", {"label": ("none",)}, ""),
        ],
    )
    def test_the_age_is_that_of_the_indexes_that_give_the_chunks(
        self, session, top: Path, settings: Settings, line, narrowing, age
    ) -> None:
        checked(settings, {top / "docs": 3 * HOUR})
        # A check in the future is 0 s old, also when this test is slow.
        checked(settings, {top / "hw": 2 * HOUR, top / "sys": -HOUR})

        assert session.described(line, **narrowing).checked == age

    def test_an_index_with_no_check_on_record_says_so(
        self, session, top: Path, settings: Settings
    ) -> None:
        checked(settings, {top / "docs": None})

        assert session.described().checked == "not on record"
        assert session.described("src").checked == "10 min ago"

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
            ("./src", "# Source", "The tools.", {"gen/": ("", 1)}),
            ("src//.", "# Source", "The tools.", {"gen/": ("", 1)}),
            ("lib", "", "", {}),
        ],
    )
    def test_a_name_opens_that_part(
        self, session, name: str, title: str, sentence: str, parts
    ) -> None:
        about = session.described(name)

        assert about.name == name.strip(" ./")
        assert first_line(about) == title
        assert about.held.about == sentence
        assert counts(about) == parts

    def test_a_name_of_no_step_is_the_whole_tree(self, session) -> None:
        for name in (".", "./", "/"):
            about = session.described(name)
            assert about.name == ""
            assert format_about(about) == format_about(session.described())

    @pytest.mark.parametrize("name", ["a/" * 15_000, "a" * 30_000])
    def test_a_long_name_costs_no_more_than_a_short_one(
        self, session, monkeypatch, name: str
    ) -> None:
        """A name of 16,000 steps held the server for hours."""
        made: list[str] = []
        spot = Docs._spot

        def spotted(docs: Docs, name: str) -> tuple[Path, Path]:
            made.append(name)
            return spot(docs, name)

        monkeypatch.setattr(Docs, "_spot", spotted)
        with pytest.raises(NoSuchPart, match="There is no part"):
            session.described(name)

        assert made
        assert max(map(len, made)) < 20

    @pytest.mark.parametrize(
        ("name", "kinds"),
        [
            ("lib", {"code": 1}),
            ("docs/boot", {"doc": 1}),
            ("board/HW", {"doc": 1, "code": 1}),
            ("board/HW type:code", {"code": 1}),
        ],
    )
    def test_a_part_with_no_part_below_it_gives_its_types(
        self, session, name: str, kinds: dict[str, int]
    ) -> None:
        held = session.described(name).held

        assert (held.sources, held.folders, held.other) == ((), (), 0)
        assert {kind: count for kind, count in held.types if count} == kinds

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


LINES = [
    "",
    "docs",
    "docs/",
    "docs/boot",
    "boot",
    "board",
    "board/",
    "board/SYS",
    "src",
    "src/gen",
    "lib",
    "type:doc",
    "label:board",
    "under:docs",
    "docs type:code",
    "lib type:doc",
]


class TestTheSameFromAServer:
    """A server counted a source twice, and left the groups of some trees out."""

    @staticmethod
    def said(session: Session, line: str) -> str:
        """Return what ``/about`` shows for *line*, or why it shows nothing."""
        try:
            return format_about(session.described(line))
        except NoSuchPart as exc:
            return str(exc)

    @pytest.fixture()
    def both(self, request, top: Path, settings: Settings, monkeypatch):
        """Return the sessions of one place: here, and from a server that runs there."""
        place = top / request.param
        # Each index has an age of its own, which no second changes.
        checked(settings, {top / "docs": 3 * HOUR})
        checked(settings, {top / "hw": 2 * HOUR, top / "sys": 5 * HOUR})
        served = IshTools(settings, place, over_http=True)
        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda _: Wire(served))
        with Ish(place, settings=settings) as here:
            yield here, RemoteIsh(Settings(remote="https://docs.example.invalid/mcp"))
        served.close()

    @pytest.mark.parametrize("both", ["tree", "docs", "hw", "new"], indirect=True)
    @pytest.mark.parametrize("line", ["", "type:doc", "label:board", "docs", "board"])
    def test_the_rows_add_up_to_the_chunks(self, both, line: str) -> None:
        here, server = both
        kept = sum(entry["chunks"] for entry in here.about(line)[1]["types"])
        assert kept > 0

        for session in (here, server):
            held = session.described(line).held
            rows = (*held.sources, *held.folders)
            assert sum(part.chunks for part in rows) + held.other == kept

    @pytest.mark.parametrize(
        "both", ["tree", "docs", "docs/boot", "hw", "new"], indirect=True
    )
    def test_each_line_shows_the_same(self, both) -> None:
        here, server = both

        shown = {line: self.said(server, line) for line in LINES}

        assert shown == {line: self.said(here, line) for line in LINES}

    @pytest.mark.parametrize("both", ["docs"], indirect=True)
    def test_a_source_that_was_opened_is_counted_once(self, both) -> None:
        for session in both:
            held = session.described().held

            assert [(part.name, part.under) for part in held.folders] == [
                ("boot/", "/docs/boot")
            ]
            assert [part.name for part in held.sources] == ["board/SYS", "board/HW"]
            assert (held.root, held.other) == ("/docs", 1)

        # An older client reads no folder, and its rows add up too.
        told = both[1].about()
        named = sum(entry["chunks"] for entry in told["sources"])
        assert (told["part"], told["chunks"], named) == ("docs", 5, 5)

    def test_a_source_with_the_start_of_the_name_of_the_place_keeps_its_row(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The client took ``docs`` for the source where ``docs-old`` runs."""
        for name in ("docs", "docs-old"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "a.md").write_text("# A\n\nThe words.\n")
        settings = of_the_user(
            Settings(
                git=False,
                sources=(f"docs={tmp_path}/docs", f"docs-old={tmp_path}/docs-old"),
            )
        )
        place = tmp_path / "docs-old"
        bootstrap.refresh_indexes(settings, place, create=True)
        served = IshTools(settings, place, over_http=True)
        monkeypatch.setattr(bootstrap, "build_chunk_source", lambda _: Wire(served))
        remote = RemoteIsh(Settings(remote="https://docs.example.invalid/mcp"))

        held = remote.described().held

        assert [(part.name, part.chunks) for part in held.sources] == [("docs", 1)]
        assert held.other == 1
        served.close()

    @pytest.mark.parametrize("both", ["new"], indirect=True)
    def test_a_tree_with_an_index_of_its_sources_alone_names_its_groups(
        self, both
    ) -> None:
        for session in both:
            about = session.described()

            assert about.doc.text == "Not read yet."
            assert [(group.name, group.chunks) for group in about.groups] == [
                ("board/", 3)
            ]


class TestAFolderWithTheNameOfASource:
    @pytest.fixture()
    def named(self, top: Path) -> Settings:
        """Return settings where a tree and a source each have a folder ``docs``."""
        for name, text in {
            "tree/docs/.ish/about.md": "The plans of the tree.\n",
            "tree/docs/plan.md": "# Plan\n\nThe plan.\n",
            "firmware/docs/notes.md": "# Notes\n\nThe notes.\n",
            "firmware/main.py": "def main():\n    pass\n",
        }.items():
            (top / name).parent.mkdir(parents=True, exist_ok=True)
            (top / name).write_text(text)
        settings = of_the_user(
            Settings(
                git=False, sources=(f"docs={top}/docs", f"firmware={top}/firmware")
            )
        )
        bootstrap.refresh_indexes(settings, top / "tree", create=True)
        return settings

    @pytest.fixture(params=["here", "server"])
    def opened(self, request, top: Path, named: Settings, monkeypatch):
        """Return what opens a place, here or from a server that runs there."""
        with contextlib.ExitStack() as stack:

            def opens(place: str) -> Session:
                if request.param == "here":
                    return stack.enter_context(Ish(top / place, settings=named))
                served = IshTools(named, top / place, over_http=True)
                stack.callback(served.close)
                monkeypatch.setattr(
                    bootstrap, "build_chunk_source", lambda _: Wire(served)
                )
                return RemoteIsh(Settings(remote="https://docs.example.invalid/mcp"))

            yield opens

    def test_each_row_shows_its_own_doc(self, opened) -> None:
        about = opened("tree").described()

        assert counts(about)["docs"] == ("The specifications.", 2)
        assert counts(about)["docs/"] == ("The plans of the tree.", 1)

    def test_a_slash_at_the_end_opens_the_folder(self, opened) -> None:
        session = opened("tree")

        about = session.described("docs/")
        assert (about.name, about.of) == ("docs/", "docs/")
        assert about.doc.text == "The plans of the tree."
        assert sum(count for _kind, count in about.held.types) == 1
        assert (about.held.root, about.held.sources) == ("/docs", ())
        # The name alone is that of the source, and so is a slash with no folder.
        assert first_line(session.described("docs")) == "# Docs"
        assert session.described("docs/boot/").name == "docs/boot"
        assert session.described("firmware/").name == "firmware"
        # A filter that leaves out each chunk of the folder leaves the folder.
        assert session.described("docs/ type:code").name == "docs/"

    @pytest.mark.parametrize("narrowing", ["", "type:code", "label:none"])
    def test_a_filter_does_not_change_which_part_a_name_is(
        self, opened, narrowing: str
    ) -> None:
        """A filter left no chunk in the folder, so the name went to the source."""
        about = opened("firmware").described(f"docs {narrowing}")

        assert (about.name, about.doc.text) == ("firmware/docs", "")

    def test_a_filter_that_passes_the_folder_alone_shows_its_doc(self, opened) -> None:
        about = opened("tree").described(lang=("markdown",), under="docs/plan.md")

        assert counts(about) == {"docs/": ("The plans of the tree.", 1)}
        assert about.doc.text == "The plans of the tree."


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

    def test_a_tree_of_files_alone_gives_its_types(self, top: Path) -> None:
        alone = of_the_user(Settings(git=False))
        bootstrap.refresh_indexes(alone, top / "hw", create=True)
        with Ish(top / "hw", settings=alone) as ish:
            held = ish.described().held

        assert (held.folders, held.other) == ((), 0)
        assert {kind: n for kind, n in held.types if n} == {"code": 1, "doc": 1}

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
        assert format_about(about).startswith("The specifications.\n\n| Part ")

        about = older.described("board", lang=("python",))
        assert counts(about) == {"board/HW": ("The hardware.", 1)}

        about = older.described("board/SYS type:code")
        assert (about.name, counts(about)) == ("board/SYS", {})

        with pytest.raises(NoSuchPart, match="no part `dcos` here. The parts are"):
            older.described("dcos")

    @pytest.mark.parametrize(
        "older",
        [("query",), ("query", "lang", "under", "type")],
        indirect=True,
        ids=["no-name", "no-filter"],
    )
    def test_the_tool_says_the_same_of_a_name(self, older) -> None:
        """The docs say that a call can name a source of such a server."""
        told = older.about("docs")
        (docs,) = told["sources"]
        assert (told["part"], told["chunks"]) == ("docs", 2)
        assert docs["about"] == told["about"] == "The specifications."

        assert older.about("board/", lang=("python",))["chunks"] == 1
        assert older.about("board/SYS type:code")["chunks"] == 0

        # An unknown name gives the error beside the whole tree, as a new server does.
        told = older.about("dcos")
        assert told["error"].startswith("There is no part `dcos` here. The parts are")
        assert (told["about"], told["chunks"]) == ("All of the product.", 9)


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
        assert (held.root, held.folders[0].under) == ("", "/src")
        # A server can run in a source.
        told |= {"part": "docs/boot"}
        held = self.described().held
        assert (held.root, held.folders[0].under) == ("/docs/boot", "/docs/boot/src")

    @pytest.mark.parametrize(
        "sent",
        [
            {"doc": ["x"], "doc_of": 4, "doc_cut": "yes", "part": 7, "note": ["x"]},
            {"more_folders": {"count": "many"}},
            {"more_folders": 7},
        ],
    )
    def test_a_value_of_another_shape_is_left_out(self, told, sent) -> None:
        told |= sent

        about = self.described()

        assert (about.doc.text, about.of, about.held.more) == ("", "", (0, 0))
        assert about.note is None

    @pytest.mark.parametrize("chunks", [9, 0])
    def test_what_its_counts_leave_out_is_the_note(self, told, chunks: int) -> None:
        told |= {"chunks": chunks, "note": "A newer ish wrote the index of docs."}
        told["entries"] = []

        assert self.described().note == "A newer ish wrote the index of docs."

    @pytest.mark.parametrize("sent", [{"groups": "x"}, {"folders": [{"name": 1}]}])
    def test_a_list_of_another_shape_fails(self, told, sent) -> None:
        told |= sent

        with pytest.raises(ChunkSourceError):
            self.described()

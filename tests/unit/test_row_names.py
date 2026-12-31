"""Test that the exact name of a row of a table finds the table.

A vector that stands for sixty similar names tells them badly apart, and the
symbol of a table is the name of its file. So these tests run the real parsers,
stores, and order through the session, with vectors that say nothing.
"""

import hashlib
import itertools
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from ish import bootstrap
from ish.domain.chunk import Chunk
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user

PARTS = (
    ("PUMP", "VALVE", "TANK", "MOTOR", "FILTER", "SENSOR"),
    ("SPEED", "FLOW", "LEVEL", "HEAT", "LOAD"),
    ("MAX", "MIN", "STEP", "LIMIT", "OFFSET"),
)
NAMES = ["_".join(parts) for parts in itertools.product(*PARTS)]
HEAD = '[cols="1,1,3", options="header"]\n|===\n|Name |Format |Description\n\n'


class BlindEmbedder:
    """Give each text a vector that says nothing of it, and count the texts."""

    model_name = "blind"

    def __init__(self) -> None:
        self.texts = 0

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.texts += len(texts)
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        return [byte / 255 for byte in digest[:8]]


@pytest.fixture(autouse=True)
def embedder(monkeypatch: pytest.MonkeyPatch) -> BlindEmbedder:
    made = BlindEmbedder()
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: made)
    return made


def row(name: str) -> str:
    """Return a row with one cell a line, inside its tag."""
    return (
        f"// tag::{name}[]\n|{name}\n|u8.0\n"
        f"|The value of the part, in its own unit\n// end::{name}[]\n"
    )


@pytest.fixture()
def manual(tmp_path: Path) -> Path:
    """The manual of a plant: chapters of prose, and tables of settings."""
    tree = tmp_path / "manual"
    tree.mkdir()
    for number in range(40):
        (tree / f"chapter{number}.adoc").write_text(
            f"= Chapter {number}\n\nTurn the pump at the speed of step {number}.\n"
        )
    for at in range(0, len(NAMES), 50):
        rows = "".join(map(row, NAMES[at : at + 50]))
        (tree / f"settings{at}.adoc").write_text(
            f"= Settings {at}\n\nThe settings.\n\n{HEAD}{rows}|===\n"
        )
    return tree


def change(tree: Path, statement: str) -> None:
    """Run *statement* on the index of *tree*, as another program can."""
    index = sqlite3.connect(bootstrap.catalog(Settings()).path_for(tree))
    with index:
        index.execute(statement)
    index.close()


def holds(chunk: Chunk, name: str) -> bool:
    """Return True when the lines of *chunk* hold the row of *name*."""
    lines = chunk.path.read_text().split("\n")[chunk.start_line - 1 : chunk.end_line]
    return f"|{name}" in lines


def place_of(name: str, query: str, session: Ish) -> int:
    """Return the place of the first result for *query* with the row, or 0."""
    found = session.search(query, 10)
    places = (at for at, match in enumerate(found, 1) if holds(match.chunk, name))
    return next(places, 0)


class TestTheNameOfARowFindsItsTable:
    """3 of 40 names of a real table found their row among the first 5 results."""

    @pytest.mark.parametrize("cache", [True, False], ids=["sqlite", "memory"])
    def test_the_name_alone_finds_it_first(self, manual: Path, cache: bool) -> None:
        with Ish(manual, settings=Settings(git=False, no_cache=not cache)) as session:
            session.index()
            places = [place_of(name, name, session) for name in NAMES[::7]]
        assert places == [1] * len(places)

    @pytest.mark.parametrize("cache", [True, False], ids=["sqlite", "memory"])
    def test_the_name_in_a_sentence_finds_it_near_the_top(
        self, manual: Path, cache: bool
    ) -> None:
        with Ish(manual, settings=Settings(git=False, no_cache=not cache)) as session:
            session.index()
            query = "what happens when {} is too high"
            places = [place_of(n, query.format(n), session) for n in NAMES[::7]]
        assert set(places) <= {1, 2}

    def test_three_copies_of_the_table_all_come_first(self, manual: Path) -> None:
        for copy in ("small", "large"):
            (manual / copy).mkdir()
            (manual / copy / "settings.adoc").write_text(
                (manual / "settings50.adoc").read_text()
            )
        name = NAMES[60]
        with Ish(manual, settings=Settings(git=False)) as session:
            session.index()
            alone = [m.chunk for m in session.search(name, 10)]
            among = [m.chunk for m in session.search(f"is {name} the limit", 10)]
        assert [holds(chunk, name) for chunk in alone[:4]] == [True, True, True, False]
        assert [at for at, c in enumerate(among, 1) if holds(c, name)][:3] == [2, 4, 6]

    def test_a_filter_and_a_tree_below_hold(self, manual: Path) -> None:
        (manual / "tests").mkdir()
        (manual / "tests" / "settings.adoc").write_text(
            (manual / "settings0.adoc").read_text()
        )
        with Ish(manual, settings=Settings(git=False)) as session:
            session.index()
            found = session.search(NAMES[3], 5, type=["test"])
        assert {m.chunk.path.parent.name for m in found} == {"tests"}
        assert holds(found[0].chunk, NAMES[3])


class TestAQueryWithNoSuchName:
    def test_the_order_is_the_one_of_an_index_with_no_rows(self, manual: Path) -> None:
        queries = [
            "how do I turn the pump",
            "PUMP_SPEED",
            "the PUMP_SPEED_MAXIMUM of the plant",
            "settings50",
            "Chapter 7",
        ]
        with Ish(manual, settings=Settings(git=False)) as session:
            session.index()
            assert session.search(NAMES[0], 1)[0].chunk.path.name == "settings0.adoc"
            with_them = [list(session.search(query, 50)) for query in queries]
            change(manual, "DELETE FROM row_names")
            assert not holds(session.search(NAMES[0], 1)[0].chunk, NAMES[0])
            assert [list(session.search(query, 50)) for query in queries] == with_them


class TestAWordThatOnlyHoldsAName:
    """Twelve release notes have a row ``pump_speed``, and one file has that name."""

    @pytest.fixture()
    def plant(self, tmp_path: Path) -> Path:
        tree = tmp_path / "plant"
        (tree / "src").mkdir(parents=True)
        (tree / "src" / "pump_speed.py").write_text(
            "class Pump:\n    def pump_speed(self):\n        return 3\n"
        )
        for number in range(12):
            (tree / f"release{number}.md").write_text(
                f"# Release {number}\n\n| Setting | Default |\n|---|---|\n"
                f"| `pump_speed` | {number} |\n"
            )
        return tree

    @pytest.mark.parametrize(
        "query",
        [
            "pump_speed.py",
            "src/pump_speed.py",
            "`src/pump_speed`",
            "Pump.pump_speed",
            "Pump::pump_speed",
            "what does pump_speed.py do",
            "who calls Pump.pump_speed here",
        ],
    )
    def test_no_row_moves(self, plant: Path, query: str) -> None:
        with Ish(plant, settings=Settings(git=False)) as session:
            session.index()
            found = list(session.search(query, 10))
            change(plant, "DELETE FROM row_names")
            assert list(session.search(query, 10)) == found

    def test_the_name_itself_finds_the_rows(self, plant: Path) -> None:
        with Ish(plant, settings=Settings(git=False)) as session:
            session.index()
            found = [m.chunk.path.suffix for m in session.search("`pump_speed`?", 10)]
        assert found == [".py", *[".md"] * 9]


class TestAServerOverHttp:
    """The index of a tree above the served folder knows names from outside of it.

    An include can bring a table of a file that the server does not serve into a
    chunk of a file that it serves. The place of that chunk then tells a client
    whether the file has a row of a name.
    """

    CLOSED = NAMES[:20]
    OPEN = NAMES[20:40]
    SPARE = NAMES[40:60]

    @pytest.fixture()
    def plant(self, tmp_path: Path) -> Path:
        tree = tmp_path / "plant"
        for folder in ("manual", "closed", "spares"):
            (tree / folder).mkdir(parents=True)
        (tree / "closed" / "rows.adoc").write_text("".join(map(row, self.CLOSED)))
        (tree / "manual" / "closed.adoc").write_text(
            f"= Closed\n\nText.\n\n{HEAD}include::../closed/rows.adoc[]\n|===\n"
        )
        (tree / "manual" / "open.adoc").write_text(
            f"= Open\n\nText.\n\n{HEAD}{''.join(map(row, self.OPEN))}|===\n"
        )
        (tree / "spares" / "spare.adoc").write_text(
            f"= Spare\n\nText.\n\n{HEAD}{''.join(map(row, self.SPARE))}|===\n"
        )
        for number in range(30):
            (tree / "manual" / f"chapter{number}.adoc").write_text(
                f"= Chapter {number}\n\nTurn the pump {number} times.\n"
            )
        return tree

    @pytest.fixture()
    def serve(self) -> Iterator[Callable[[Path, Settings], IshTools]]:
        """Serve a folder over HTTP until the test ends."""
        made: list[IshTools] = []

        def start(root: Path, settings: Settings) -> IshTools:
            made.append(IshTools(settings, root, over_http=True))
            return made[-1]

        yield start
        for tools in made:
            tools.close()

    def replies(self, tools: IshTools, names: Sequence[str], **given) -> list[str]:
        """Return the reply to a search for each of *names*."""
        return [tools.search({"query": name, "limit": 5, **given}) for name in names]

    def firsts(self, tools: IshTools, names: Sequence[str], file: str, **given) -> int:
        """Return for how many of *names* the first result is in *file*."""
        replies = self.replies(tools, names, **given)
        return sum(file in reply.partition("\n")[0] for reply in replies)

    def test_a_folder_below_the_tree_of_the_index_gives_no_row(
        self, plant: Path, serve
    ) -> None:
        settings = Settings(git=False)
        with Ish(plant, settings=settings) as session:
            session.index()
        # A session of the user reads the same index, and finds the rows.
        with Ish(plant / "manual", settings=settings) as session:
            places = [session.search(name, 1)[0].chunk.path for name in self.CLOSED]
        assert {path.name for path in places} == {"closed.adoc"}

        tools = serve(plant / "manual", settings)
        names = [*self.CLOSED, *self.OPEN]
        replies = self.replies(tools, names)
        assert "closed.adoc" in "".join(replies)
        change(plant, "DELETE FROM row_names")
        assert self.replies(tools, names) == replies

    @pytest.mark.parametrize("path", [None, "manual"])
    def test_the_tree_of_the_index_keeps_its_rows(
        self, plant: Path, serve, path: str | None
    ) -> None:
        settings = Settings(git=False)
        with Ish(plant, settings=settings) as session:
            session.index()
        tools = serve(plant, settings)
        given = {} if path is None else {"path": str(plant / path)}
        assert self.firsts(tools, self.OPEN, "open.adoc", **given) == 20
        assert self.firsts(tools, self.CLOSED, "closed.adoc", **given) == 20

    @pytest.fixture()
    def spares(self, plant: Path, tmp_path: Path) -> Settings:
        """Move the spares out of the plant, and name them as a source with an index."""
        place = tmp_path / "spares"
        (plant / "spares").rename(place)
        settings = of_the_user(Settings(git=False, sources=(f"spares={place}",)))
        with Ish(place, settings=settings) as session:
            session.index()
        return settings

    def test_a_source_beside_a_served_tree_keeps_its_rows(
        self, plant: Path, tmp_path: Path, serve, spares: Settings
    ) -> None:
        with Ish(plant / "manual", settings=spares) as session:
            session.index()
        tools = serve(plant / "manual", spares)
        assert self.firsts(tools, self.OPEN, "open.adoc") == 20
        assert self.firsts(tools, self.SPARE, "spare.adoc") == 20

    def test_a_source_beside_a_folder_below_the_tree_of_the_index(
        self, plant: Path, tmp_path: Path, serve, spares: Settings
    ) -> None:
        """One search looks up a name in each index that it reads, or in none."""
        with Ish(plant, settings=spares) as session:
            session.index()
        tools = serve(plant / "manual", spares)
        # A search of the place reads the index of the place alone.
        given = {"path": str(tmp_path / "spares")}
        assert self.firsts(tools, self.SPARE, "spare.adoc", **given) == 20
        replies = self.replies(tools, self.SPARE)
        assert "spare.adoc" in "".join(replies)
        change(tmp_path / "spares", "DELETE FROM row_names")
        change(plant, "DELETE FROM row_names")
        assert self.replies(tools, self.SPARE) == replies


class TestAnIndexOfToday:
    def test_a_refresh_adds_the_rows_and_embeds_nothing(
        self, manual: Path, embedder: BlindEmbedder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An index of the release before has no table of rows, and a lower stamp."""
        settings = Settings(git=False)
        with monkeypatch.context() as before, Ish(manual, settings=settings) as session:
            before.setattr(bootstrap, "CHUNKING_VERSION", "15")
            session.index()
        change(manual, "DROP TABLE row_names")
        embedder.texts = 0

        with Ish(manual, settings=settings) as session:
            session.index()
            assert embedder.texts == 0
            assert place_of(NAMES[0], NAMES[0], session) == 1

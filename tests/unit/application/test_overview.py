"""Test what ish says of a whole tree: the question, the table, the front pages."""

from pathlib import Path

import pytest

from ish.application.answer import AnswerBlock, AnswerRow
from ish.application.overview import (
    MAX_FOLDERS,
    MAX_REQUESTS,
    PAGE_CHUNKS,
    READ_CHUNKS,
    Contents,
    Part,
    asks_for_overview,
    front_pages,
    table,
    told,
)
from ish.domain.chunk import Chunk
from ish.domain.match import Match


class TestTheQuestion:
    @pytest.mark.parametrize(
        "question",
        [
            "What does this tree do?",
            "what does this tree do",
            "WHAT DOES THIS TREE HOLD?",
            "what does this repository contain?",
            "what does the repo do?",
            "what is in this repo?",
            "what's in this project",
            "what\u2019s in this server?",
            "what is inside this index?",
            "what is this repository about?",
            "what is this project for?",
            "what is this code base?",
            "What is the purpose of this repository?",
            "give me an overview of this tree",
            "Can you give me a short overview of this tree, please?",
            "show me a summary of the project",
            "overview of this repo",
            "describe this repository",
            "please summarize this tree.",
            "explain the codebase",
            "tell me about this project",
            "tell me what this tree does",
            "tell me what is in this server",
            "  what   does this\ntree do ?! ",
            "what does this tree do? type:doc under:docs/",
        ],
    )
    def test_a_question_about_the_whole_tree(self, question: str) -> None:
        assert asks_for_overview(question)

    @pytest.mark.parametrize(
        "question",
        [
            "",
            "type:doc",
            "what does this tree walker do",
            "what does the tree view do",
            "what does the tree do",
            "what does the server do",
            "what does the index hold",
            "what is in this function",
            "what is in this file",
            "what does this project use for logging",
            "what does this repo do on a push",
            "what does this tree do and how does it start",
            "how does this project start",
            "what does this do",
            "where in this tree is the parser",
            "give me an overview of this parser",
            "describe this tree walker",
            "tell me about this project manager",
            "This is a chat.\n\nQ: hello\nA: hi\n\nQuestion: what does this tree do?",
        ],
    )
    def test_a_question_about_something_in_it(self, question: str) -> None:
        assert not asks_for_overview(question)


WIKI = Part("ish-wiki", 12_345, "The pages of the team.", under="/ish-wiki")
DOCS = Part("docs", 800, "The specifications.", under="/docs")
FIRMWARE = Part("firmware", 90, "The code of the board.", under="/firmware")


def folders(count: int) -> tuple[Part, ...]:
    """Return *count* folders, the largest first."""
    return tuple(
        Part(f"f{n:02}/", 100 - n, under=f"/f{n:02}") for n in range(1, count + 1)
    )


class TestTheTable:
    def test_each_source_says_what_it_holds_and_how_much(self) -> None:
        block = table(Contents("All of the team.", (WIKI, DOCS, FIRMWARE)))
        assert block is not None
        assert (block.kind, block.own) == ("table", True)
        assert [part.text for part in block.parts] == ["All of the team."]
        assert block.columns == ("Part", "What it holds", "Chunks")
        assert [row.cells for row in block.rows] == [
            ("`ish-wiki`", "The pages of the team.", "12,345"),
            ("`docs`", "The specifications.", "800"),
            ("`firmware`", "The code of the board.", "90"),
        ]
        assert all(row.cites == () and row.basis == "" for row in block.rows)

    def test_a_source_with_no_sentence_shows_its_labels(self) -> None:
        block = table(Contents(sources=(Part("docs", 1, labels=("specs", "hw")), WIKI)))
        assert block is not None
        assert block.rows[0].cells[1] == "Labels: specs, hw"

    def test_folders_have_no_column_that_is_empty(self) -> None:
        block = table(Contents(folders=folders(2)))
        assert block is not None
        assert block.parts == ()
        assert block.columns == ("Part", "Chunks")
        assert [row.cells for row in block.rows] == [("`f01/`", "99"), ("`f02/`", "98")]

    def test_the_last_row_counts_the_folders_it_leaves_out(self) -> None:
        block = table(Contents(folders=folders(MAX_FOLDERS + 3), other=4))
        assert block is not None
        assert len(block.rows) == MAX_FOLDERS + 2
        assert block.rows[-2].cells == ("other files", "4")
        assert block.rows[-1].cells == ("3 more folders", str(87 + 86 + 85))

    def test_one_folder_too_many_shows_as_itself(self) -> None:
        """A row that says "1 more folder" takes the place of that folder."""
        block = table(Contents(folders=folders(MAX_FOLDERS + 1)))
        assert block is not None
        assert block.rows[-1].cells == ("`f13/`", "87")

    def test_a_tree_with_sources_and_folders_shows_both(self) -> None:
        block = table(Contents(sources=(WIKI,), folders=folders(1), other=2))
        assert block is not None
        assert [row.cells for row in block.rows] == [
            ("`ish-wiki`", "The pages of the team.", "12,345"),
            ("`f01/`", "", "99"),
            ("other files", "", "2"),
        ]

    def test_a_narrowed_count_says_that_it_is_one(self) -> None:
        block = table(Contents(sources=(WIKI,), narrowed=True))
        assert block is not None
        assert block.columns[-1] == "Chunks that match"

    def test_a_server_with_no_source_shows_its_types(self) -> None:
        block = table(
            Contents("All.", types=(("code", 7), ("doc", 1_200), ("test", 0)))
        )
        assert block is not None
        assert block.columns == ("Type", "Chunks")
        assert [row.cells for row in block.rows] == [("doc", "1,200"), ("code", "7")]

    def test_the_types_give_way_to_a_part(self) -> None:
        block = table(Contents(sources=(WIKI,), types=(("code", 7),)))
        assert block is not None
        assert block.columns[0] == "Part"

    @pytest.mark.parametrize("held", [Contents(), Contents("All of the team.")])
    def test_nothing_counted_is_no_table(self, held: Contents) -> None:
        assert table(held) is None

    def test_the_words_of_a_server_are_cleaned(self) -> None:
        bad = Part("do`cs\x1b[2J", 1, "see\nhttps://me:secret@wiki.example.com/a")
        block = table(Contents("A\x1b]0;x\x07 tree", (bad,)))
        assert block is not None
        text = " ".join((block.parts[0].text, *block.rows[0].cells))
        assert text.isprintable()
        assert "secret" not in text
        assert "do'cs" in text


class TestWhatTheModelReads:
    def test_it_reads_each_row_and_the_sentence(self) -> None:
        block = table(Contents("All of the team.", (WIKI, DOCS), other=3))
        assert block is not None
        text = told(block)
        assert "All of the team." in text
        assert "`ish-wiki` | The pages of the team. | 12,345" in text
        assert "Part | What it holds | Chunks" in text
        assert "other files | - | 3" in text

    def test_it_knows_that_the_reader_sees_the_table(self) -> None:
        text = told(AnswerBlock("table", rows=(AnswerRow(("`a`", "1")),), own=True))
        assert "already sees" in text
        assert "Do not repeat" in text
        assert "do not cite" in text
        assert "which tree" in text


def page(path: str, line: int = 1) -> Match:
    return Match(
        Chunk(Path(path), "", "section", "markdown", path, line, line + 2), 0.5
    )


class Search:
    """A search narrowed to a part, which records what each request asked for."""

    def __init__(self, *found: Match) -> None:
        self.held = found
        self.asked: list[tuple[str, ...]] = []

    def __call__(self, under: str, count: int) -> list[Match]:
        names = tuple(under.split(","))
        self.asked.append(names)
        return [
            match
            for match in self.held
            if any(f"/{match.chunk.path}/".startswith(f"{name}/") for name in names)
        ][:count]

    @property
    def parts(self) -> list[str]:
        """Return the directory that each request named."""
        return [names[0].removesuffix("/README.md") for names in self.asked]


def paths(found: list[Match]) -> list[str]:
    return [match.chunk.path.as_posix() for match in found]


class TestTheFrontPages:
    def test_each_part_gives_its_own_and_not_the_best_ranked(self) -> None:
        search = Search(
            page("docs/README.md", 9),
            page("docs/README.md"),
            page("docs/deep.md"),
            page("ish-wiki/Home.md"),
            page("firmware/index.adoc"),
        )
        found = front_pages(Contents(sources=(WIKI, DOCS, FIRMWARE)), search)
        # Each part has its first piece before a part has a second.
        assert paths(found) == [
            "ish-wiki/Home.md",
            "docs/README.md",
            "firmware/index.adoc",
            "docs/README.md",
        ]
        assert [match.chunk.start_line for match in found] == [1, 1, 1, 9]
        assert search.parts == ["/ish-wiki", "/docs", "/firmware"]

    def test_a_readme_comes_before_an_index_and_one_page_is_enough(self) -> None:
        search = Search(page("docs/index.md"), page("docs/README.md"))
        found = front_pages(Contents(sources=(DOCS,)), search)
        assert paths(found) == ["docs/README.md"]

    def test_a_long_page_gives_its_start(self) -> None:
        lines = [page("docs/README.md", 10 * n + 1) for n in reversed(range(9))]
        found = front_pages(Contents(sources=(DOCS,)), Search(*lines))
        assert [m.chunk.start_line for m in found] == [
            10 * n + 1 for n in range(PAGE_CHUNKS)
        ]

    def test_a_source_with_no_page_at_its_top_gives_the_shallowest(self) -> None:
        search = Search(
            page("docs/a/b/README.md"), page("docs/a/readme.adoc"), page("docs/a/x.md")
        )
        found = front_pages(Contents(sources=(DOCS,)), search)
        assert paths(found) == ["docs/a/readme.adoc"]
        assert search.asked[-1] == ("/docs",)

    def test_a_folder_is_asked_once(self) -> None:
        search = Search(page("f01/deep/README.md"))
        assert front_pages(Contents(folders=folders(1)), search) == []
        assert len(search.asked) == 1

    def test_the_files_beside_the_folders_give_the_page_of_the_tree(self) -> None:
        search = Search(page("README.md"), page("f01/README.md"))
        found = front_pages(Contents(folders=folders(1), other=3), search)
        assert paths(found) == ["README.md", "f01/README.md"]
        assert search.asked[0][0] == "/README.md"

    def test_a_tree_inside_a_source_names_its_own_page(self) -> None:
        search = Search(page("docs/spec/README.md"))
        held = Contents(other=3, root="/docs/spec")
        assert paths(front_pages(held, search)) == ["docs/spec/README.md"]

    def test_a_server_with_no_source_gives_the_page_of_its_tree(self) -> None:
        search = Search(page("README.md"), page("a/README.md"))
        found = front_pages(Contents(types=(("doc", 2),)), search)
        assert paths(found) == ["README.md"]
        assert len(search.asked) == 1

    def test_the_requests_are_bounded(self) -> None:
        many = tuple(Part(f"s{n}", 1, under=f"/s{n}") for n in range(40))
        search = Search()
        assert front_pages(Contents(sources=many), search) == []
        assert len(search.asked) == MAX_REQUESTS

    def test_a_first_request_of_a_part_comes_before_a_second_of_another(self) -> None:
        many = tuple(Part(f"s{n}", 1, under=f"/s{n}") for n in range(40))
        search = Search(*(page(f"s{n}/deep/README.md") for n in range(12)))
        front_pages(Contents(sources=many), search)
        first = [names for names in search.asked if len(names) > 1]
        assert search.asked[: len(first)] == first
        assert len(first) == 12

    def test_what_the_model_reads_is_bounded(self) -> None:
        many = tuple(Part(f"s{n}", 1, under=f"/s{n}") for n in range(12))
        lines = [page(f"s{n}/README.md", line) for n in range(12) for line in (1, 5, 9)]
        found = front_pages(Contents(sources=many), Search(*lines))
        assert len(found) == READ_CHUNKS
        assert len(set(paths(found))) == 12

    def test_a_name_that_the_filter_cannot_take_is_left_out(self) -> None:
        held = Contents(sources=(Part("a,b", 1, under="/a,b"), DOCS))
        search = Search(page("docs/README.md"))
        assert paths(front_pages(held, search)) == ["docs/README.md"]
        assert search.parts == ["/docs"]

    def test_a_filter_of_the_person_names_the_places(self) -> None:
        """A page outside of what a person asked for is no part of the answer."""
        search = Search(page("docs/README.md"), page("docs/api/README.md"))
        held = Contents(folders=folders(1), under="docs/api/,^/f01", narrowed=True)
        assert paths(front_pages(held, search)) == ["docs/api/README.md"]
        assert search.parts[:2] == ["/docs/api", "/f01"]

    def test_a_filter_that_names_the_root_narrows_nothing(self) -> None:
        search = Search(page("docs/README.md"))
        held = Contents(sources=(DOCS,), under="/", narrowed=True)
        assert paths(front_pages(held, search)) == ["docs/README.md"]
